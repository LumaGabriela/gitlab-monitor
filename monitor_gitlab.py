"""O monitor_gitlab: credenciais do .env e o cliente HTTP do GitLab (REST e GraphQL).

Segundo nível do grafo de módulos: importa só `monitor_io`, nunca a CLI
(`gitlab_monitor`). Os adaptadores `graphql_*` descrevem o nó do GraphQL no
formato que o resto do monitor consome.
"""

import json
import re
import shlex
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.error import HTTPError, URLError
from urllib.parse import quote, unquote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from monitor_io import log


def read_env(path, keys):
    """Aceita export, aspas e comentários; nunca expande variáveis ou comandos."""
    values = {}
    pattern = re.compile(r"^\s*(?:export\s+)?(" + "|".join(keys) + r")\s*=\s*(.*)$")
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        match = pattern.match(line)
        if not match:
            continue
        key, raw = match.groups()
        if raw.startswith(("'", '"')):
            try:
                parts = shlex.split(raw, comments=True)
            except ValueError:
                raise ValueError(f"Invalid value for {key} in .env.") from None
            if len(parts) != 1:
                raise ValueError(f"Invalid value for {key} in .env.")
            values[key] = parts[0]
        else:
            values[key] = re.split(r"\s+#", raw, maxsplit=1)[0].strip()
    return values


def credentials(path):
    values = read_env(path, ("GITLAB_API_URL", "GITLAB_TOKEN"))
    if not all(values.get(key) for key in ("GITLAB_API_URL", "GITLAB_TOKEN")):
        raise ValueError("Set GITLAB_API_URL and GITLAB_TOKEN in the .env file.")
    base = values["GITLAB_API_URL"].rstrip("/")
    url = urlsplit(base)
    if url.scheme != "https" or not url.netloc or url.username or url.password or url.query or url.fragment:
        raise ValueError("GITLAB_API_URL must be an HTTPS URL, without credentials or a query string.")
    if not base.endswith("/api/v4"):
        base += "/api/v4"
    return base, values["GITLAB_TOKEN"]


def project_path(value, base):
    if "://" in value:
        url, api = urlsplit(value), urlsplit(base)
        if url.scheme != "https" or url.netloc != api.netloc or url.username:
            raise ValueError("The project link must belong to the GitLab instance set in .env.")
        prefix = api.path.removesuffix("/api/v4")
        if not url.path.startswith(prefix + "/"):
            raise ValueError("Link outside the GitLab instance path.")
        relative = unquote(url.path[len(prefix):]).strip("/")
        if relative.startswith("groups/"):
            match = re.fullmatch(r"groups/(.+)/-/merge_requests", relative)
            if not match or any(part in ("", ".", "..", "-") for part in match[1].split("/")):
                raise ValueError("Group URL must end in /-/merge_requests/.")
            return "groups/" + quote(match[1], safe="")
        value = relative.split("/-/", 1)[0]
    value = value.strip("/").removesuffix(".git")
    # Forma canônica de grupo, a mesma que o monitor imprime e que o painel
    # devolve no formulário: precisa voltar a ser aceita sem virar projeto.
    if value.startswith("groups/"):
        group = value[len("groups/"):].strip("/")
        if not group or any(part in ("", ".", "..", "-") for part in group.split("/")):
            raise ValueError("Provide the group as groups/path or via the MRs URL.")
        return "groups/" + quote(group, safe="")
    if not value or (not value.isdigit() and "/" not in value):
        raise ValueError("Provide the link, group/project path, or numeric project ID.")
    return quote(value, safe="")

# Quantos alvos o monitor aceita de uma vez, na linha de comando e no painel.
# Mora aqui porque é o limite da forma canônica que `project_path` define.
MAX_TARGETS = 20


def canonical_target(item):
    """O item guardado já na forma canônica (a que project_path devolve)?"""
    if not isinstance(item, str) or not item or "\n" in item:
        return False
    try:
        return project_path(unquote(item), "") == item
    except ValueError:
        return False


# Espera padrão quando o 429 não diz quanto esperar, e teto da que ele disser:
# um `Retry-After` absurdo (ou uma data mal formada que escapasse da validação)
# não pode deixar o monitor mudo por horas.
RATE_LIMIT_FALLBACK = 60
RATE_LIMIT_MAX = 600


def retry_delay(header, now=None):
    """Segundos a esperar, a partir do `Retry-After` de um HTTP 429.

    A RFC 9110 permite as duas formas, segundos inteiros OU data HTTP, e um
    `int()` cru derrubaria o ciclo na segunda. Valor ausente, ilegível,
    negativo ou data já passada caem em RATE_LIMIT_FALLBACK; acima do teto,
    vale RATE_LIMIT_MAX.
    """
    text = (header or "").strip()
    if not text:
        return RATE_LIMIT_FALLBACK
    # isdecimal(), e não isdigit(): "²" é dígito para o segundo e int() o
    # recusa, e o ValueError daí subia até matar a thread do painel.
    if text.isdecimal():
        return min(int(text), RATE_LIMIT_MAX)
    try:
        moment = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return RATE_LIMIT_FALLBACK
    if moment is None:
        return RATE_LIMIT_FALLBACK
    if moment.tzinfo is None:
        # Data HTTP sem fuso é GMT por definição; sem isto a subtração explode.
        moment = moment.replace(tzinfo=timezone.utc)
    seconds = int((moment - (now or datetime.now(timezone.utc))).total_seconds())
    if seconds <= 0:
        return RATE_LIMIT_FALLBACK
    return min(seconds, RATE_LIMIT_MAX)


class RateLimited(RuntimeError):
    """HTTP 429 com a espera que o GitLab pediu, já validada, em segundos.

    Herda de RuntimeError de propósito: todo `except RuntimeError` que já
    existia continua pegando o 429 como pegava, e só quem quer a espera
    precisa conhecer este tipo.
    """

    def __init__(self, message, retry_after):
        super().__init__(message)
        self.retry_after = retry_after


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Impede encaminhar o token a outro destino via redirecionamento.
        return None


class GitLab:
    def __init__(self, base, token):
        self.base = base
        self.token = token
        self.opener = build_opener(NoRedirect())
        # Raiz web (sem "/api/v4"): serve tanto o GraphQL quanto os webPath
        # relativos que ele devolve, que a REST sempre mandava já absolutos.
        self.web_root = base.rsplit("/api/v4", 1)[0]
        self._namespace_cache = {}

    @staticmethod
    def _failure(exc):
        """A falha a levantar para um HTTPError, sem corpo, headers nem token.

        O 429 vira RateLimited, que carrega a espera pedida; o resto continua
        sendo a RuntimeError de sempre.
        """
        if exc.code == 429:
            # `headers` pode vir None num HTTPError montado à mão.
            return RateLimited("GitLab rate limit reached; previous state preserved.",
                               retry_delay((exc.headers or {}).get("Retry-After")))
        return RuntimeError(f"GitLab returned HTTP {exc.code}; previous state preserved.")

    def get(self, path, **params):
        url = self.base + path
        if params:
            url += "?" + urlencode(params)
        request = Request(url, headers={"PRIVATE-TOKEN": self.token, "Accept": "application/json"})
        try:
            with self.opener.open(request, timeout=30) as response:
                return json.load(response), response.headers
        except HTTPError as exc:
            # Não inclui corpo de resposta, headers ou credenciais na mensagem.
            raise self._failure(exc) from None
        except (URLError, TimeoutError, OSError):
            raise RuntimeError("Connection to GitLab failed; previous state preserved.") from None

    def pages(self, path, **params):
        page = 1
        while True:
            batch, headers = self.get(path, per_page=100, page=page, **params)
            if not isinstance(batch, list):
                raise ValueError("Unexpected response while listing from GitLab.")
            yield from batch
            next_page = headers.get("X-Next-Page")
            if next_page:
                following = int(next_page)
                if following <= page:
                    raise ValueError("Invalid pagination in GitLab's response.")
                page = following
            elif next_page is not None or len(batch) < 100:
                return
            else:
                page += 1

    def memberships(self):
        """Projetos e grupos do dono do token, na forma que o painel devolve.

        `value` é a forma canônica de `project_path`, a que o POST /settings
        aceita de volta. Grupos primeiro; dentro de cada tipo, pelo `label`.
        """
        groups = sorted(
            ({"value": "groups/" + quote(row["full_path"], safe=""),
              "label": row["full_path"], "kind": "group"}
             for row in self.pages("/groups", min_access_level=10)),
            key=lambda item: item["label"])
        projects = sorted(
            ({"value": quote(row["path_with_namespace"], safe=""),
              "label": row["path_with_namespace"], "kind": "project"}
             for row in self.pages("/projects", membership="true", simple="true", archived="false")),
            key=lambda item: item["label"])
        return groups + projects

    def target(self, project, iid):
        # project_id e iid vêm da resposta do GitLab: escapa antes de montar o
        # path, para que a resposta não escolha o endpoint que recebe o token.
        # No modo projeto, project já vem escapado de project_path.
        if project.startswith("groups/"):
            project, iid = (quote(part, safe="") for part in iid.split(":", 1))
        else:
            iid = quote(str(iid), safe="")
        return f"/projects/{project}/merge_requests/{iid}"

    def detail(self, project, iid):
        row, _ = self.get(self.target(project, iid))
        return row

    def discussions(self, project, iid):
        return list(self.pages(self.target(project, iid) + "/discussions"))

    def graphql(self, operation, query, variables):
        # Mesmo endereço base da REST, um nível acima: /api/v4 → /api/graphql.
        url = self.web_root + "/api/graphql"
        payload = json.dumps({"operationName": operation, "query": query,
                             "variables": variables}).encode("utf-8")
        request = Request(url, data=payload, headers={
            "PRIVATE-TOKEN": self.token, "Content-Type": "application/json",
            "Accept": "application/json"})
        try:
            with self.opener.open(request, timeout=30) as response:
                body = json.load(response)
        except HTTPError as exc:
            raise self._failure(exc) from None
        except (URLError, TimeoutError, OSError):
            raise RuntimeError("Connection to GitLab failed; previous state preserved.") from None
        if body.get("errors"):
            # Não repete a query nem variáveis na mensagem: evita vazar o
            # alvo (e, em tese, filtros) em logs externos.
            raise RuntimeError("GitLab rejected the GraphQL query; previous state preserved.")
        return body["data"]

    def namespace(self, project):
        """("group"|"project", caminho completo sem escape) para a GraphQL.

        Resolvido uma vez por alvo e guardado: um ID numérico de projeto
        exige 1 chamada REST para descobrir o caminho (fullPath), já que a
        GraphQL só aceita grupo/projeto pelo caminho, nunca pelo ID simples.
        """
        if project not in self._namespace_cache:
            if project.startswith("groups/"):
                self._namespace_cache[project] = ("group", unquote(project[len("groups/"):]))
            else:
                path = unquote(project)
                if path.isdigit():
                    row, _ = self.get(f"/projects/{path}")
                    path = row["path_with_namespace"]
                self._namespace_cache[project] = ("project", path)
        return self._namespace_cache[project]

    def track(self, project):
        """MRs abertos do alvo, com pipeline, threads e likes — 1 requisição.

        Troca os antigos N+1 (listagem + 1 detail/discussions por MR + 1
        pipelines por projeto) por uma única consulta GraphQL: o mesmo
        mecanismo que a própria página de MRs do GitLab usa, com threads
        aninhadas para também trazer quem abriu cada uma (a página não
        precisa disso, mas o campo existe e cabe na mesma consulta).

        Devolve (nós, chave → nó, curtidos): nós na ordem da API, um dict
        pela chave que o resto do script usa ("project_id:iid" em grupo,
        só o iid em projeto) e o conjunto de chaves que o dono do token
        curtiu. Limite de 100 threads por MR e 100 MRs por página: acima
        disso, a tabela fica incompleta nesta passagem — caso extremo não
        visto em uso real, documentado no README em vez de resolvido com
        paginação aninhada.
        """
        kind, path = self.namespace(project)
        is_group = kind == "group"
        scope_filter = "includeSubgroups: true, " if is_group else ""
        query_template = f"""
            query acompanhamento($fullPath: ID!, $pageSize: Int, $reaction: String, $after: String) {{
              target: {kind}(fullPath: $fullPath) {{
                id
                mergeRequests(state: opened, {scope_filter}first: $pageSize, after: $after) {{
                  pageInfo {{ hasNextPage endCursor }}
                  nodes {{
                    iid
                    title
                    createdAt
                    updatedAt
                    upvotes
                    webPath
                    @@MERGEABLE@@
                    conflicts
                    author {{ username }}
                    headPipeline {{ id status path }}
                    project {{ id }}
                    assignees {{ nodes {{ username }} }}
                    reviewers {{ nodes {{ username mergeRequestInteraction {{ reviewState }} }} }}
                    awardEmoji(first: 100) {{
                      nodes {{
                        name
                        user {{ username }}
                      }}
                    }}
                    discussions(first: 100) {{
                      pageInfo {{ hasNextPage }}
                      nodes {{
                        id
                        resolvable
                        resolved
                        notes(first: 100) {{ nodes {{ author {{ username }} system resolvable }} }}
                      }}
                    }}
                  }}
                }}
              }}
              liked: {kind}(fullPath: $fullPath) {{
                mergeRequests(state: opened, {scope_filter}myReactionEmoji: $reaction, first: $pageSize) {{
                  nodes {{ iid project {{ id }} }}
                }}
              }}
              eu: currentUser {{ username }}
            }}
        """
        nos, mine, me, cursor = [], set(), None, None
        query = query_template.replace("@@MERGEABLE@@", "mergeable")
        while True:
            variables = {"fullPath": path, "pageSize": 100, "reaction": "thumbsup",
                         "after": cursor}
            try:
                dados = self.graphql("acompanhamento", query, variables)
            except RuntimeError as exc:
                # `mergeable` é calculado por MR no servidor, e um MR com a
                # verificação travada ("checking") derruba a consulta inteira
                # com HTTP 500. Refaz sem o campo: o MR defeituoso não pode
                # apagar do painel todos os outros do alvo. O valor fica
                # desconhecido (None) até o GitLab concluir a verificação.
                if "mergeable" not in query or "HTTP 500" not in str(exc):
                    raise
                log(f"GitLab failed to compute 'mergeable' for {unquote(project)}; "
                    "retrying without it (column shows unknown).")
                query = query_template.replace("@@MERGEABLE@@", "")
                dados = self.graphql("acompanhamento", query, variables)
            batch = dados["target"]["mergeRequests"]
            nos.extend(batch["nodes"])
            if cursor is None:
                for item in dados["liked"]["mergeRequests"]["nodes"]:
                    mine.add(self._chave(item, is_group))
                # Quem sou eu, pela mesma consulta: usado para não contar como
                # "thread" uma discussão onde só eu mesma comentei, no meu
                # próprio MR (ver report_row/thread_summary).
                me = (dados.get("eu") or {}).get("username")
            if not batch["pageInfo"]["hasNextPage"]:
                break
            cursor = batch["pageInfo"]["endCursor"]
        por_chave = {self._chave(no, is_group): no for no in nos}
        return nos, por_chave, mine, me

    @staticmethod
    def _chave(node, is_group):
        if not is_group:
            return str(node["iid"])
        projeto = node["project"]["id"].rsplit("/", 1)[-1]
        return f'{projeto}:{node["iid"]}'


def graphql_row(node, web_root):
    """Nó do GraphQL.track() no formato que snapshot()/report_row() esperam.

    O mesmo formato que a REST já usava: author/head_pipeline como dict,
    web_url absoluta (o GraphQL só devolve o caminho), status em minúsculas
    (o GraphQL devolve o enum em maiúsculas, ex. "SUCCESS").
    """
    pipeline = node["headPipeline"]
    # "thumbsup" é a mesma reação que upvotes conta; outros emojis (❤️, 🎉...)
    # não são "like" para o monitor: ficam fora de likers e vão para reactions.
    likers = [item["user"]["username"] for item in node["awardEmoji"]["nodes"]
              if item["name"] == "thumbsup" and item.get("user")]
    path = (pipeline or {}).get("path")
    return {
        "iid": node["iid"], "title": node["title"], "upvotes": node["upvotes"],
        "created_at": node["createdAt"], "updated_at": node["updatedAt"],
        "author": node["author"] or {},
        "web_url": web_root + node["webPath"],
        "head_pipeline": None if pipeline is None else {
            "id": pipeline["id"], "status": pipeline["status"].lower()},
        "mergeable": node.get("mergeable"), "conflicts": node["conflicts"],
        # Teto de 100 discussões por MR: acima disso a contagem de threads
        # fica incompleta nesta passagem. O campo pode faltar (histórico e
        # dublês anteriores ao pageInfo), e aí não há truncamento a afirmar.
        "threads_truncated": bool((node["discussions"].get("pageInfo") or {}).get("hasNextPage")),
        "likers": likers,
        "reactions": graphql_reactions(node),
        "pipeline_path": web_root + path if path else None,
        "assignees": graphql_assignees(node),
        "reviewers": graphql_reviewers(node),
    }


def graphql_reactions(node):
    """Reações além do 👍, [{"name", "users"}] por contagem decrescente e,
    no empate, por nome. Reação de usuário removido (sem user) é ignorada."""
    grouped = {}
    for item in node["awardEmoji"]["nodes"]:
        if item["name"] != "thumbsup" and item.get("user"):
            grouped.setdefault(item["name"], []).append(item["user"]["username"])
    return [{"name": name, "users": users} for name, users in
            sorted(grouped.items(), key=lambda pair: (-len(pair[1]), pair[0]))]


def graphql_assignees(node):
    """Usernames dos assignees; campo ausente ou null vira lista vazia."""
    return [item["username"] for item in (node.get("assignees") or {}).get("nodes") or []]


def graphql_reviewers(node):
    """[(username, estado)] com o estado em minúsculas (ex. "requested_changes").

    O GraphQL costuma omitir o campo, e a interação pode vir nula: nos dois
    casos o revisor continua na lista e o estado é "" (desconhecido)."""
    return [(item["username"],
             ((item.get("mergeRequestInteraction") or {}).get("reviewState") or "").lower())
            for item in (node.get("reviewers") or {}).get("nodes") or []]


def graphql_discussions(node):
    """Threads do nó no formato que thread_summary()/discussion_snapshot() esperam.

    resolvable/resolved vêm por discussão no GraphQL; o formato REST original
    os trazia por nota. Replicamos essas duas chaves só na primeira nota (o
    bastante para o que discussion_snapshot()/thread_summary() leem), mas
    mantemos TODAS as notas — não só a primeira — para que thread_summary()
    enxergue também quem respondeu ou deixou um comentário avulso, não só
    quem abriu a thread.
    """
    discussoes = []
    for discussion in node["discussions"]["nodes"]:
        brutas = discussion["notes"]["nodes"]
        # `system` e `resolvable` por nota: é o que separa thread, comentário
        # avulso e nota de sistema. A nota de sistema FICA na lista de propósito
        # — discussion_snapshot() a conta, e tirá-la aqui faria a primeira coleta
        # depois da mudança ver o número de discussões diferente do histórico e
        # disparar aviso falso. Quem a descarta é thread_summary().
        notas = [{"author": nota["author"] or {"username": "—"},
                  "system": bool(nota.get("system")),
                  "resolvable": bool(nota.get("resolvable"))} for nota in brutas]
        if not notas:
            notas = [{"author": {"username": "—"}, "system": False, "resolvable": False}]
        notas[0] = {**notas[0], "resolvable": discussion["resolvable"],
                   "resolved": discussion["resolved"]}
        discussoes.append({"id": discussion["id"], "notes": notas})
    return discussoes
