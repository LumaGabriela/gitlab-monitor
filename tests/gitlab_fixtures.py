"""Dublês de dados compartilhados pelos testes que falam do GitLab."""

import tempfile
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import gitlab_monitor as monitor
import monitor_gitlab
import monitor_panel
import monitor_preferences
import monitor_report
import monitor_web


def row(iid, state="opened", likes=0, pipeline=None, author="ana.lima",
        created="2026-10-01T10:00:00.000Z", updated=None, project_id=1,
        mergeable=True, conflicts=False, likers=(), assignees=(), reviewers=()):
    return {"iid": iid, "state": state, "title": f"MR {iid}",
            "web_url": f"https://gitlab.example/g/p/-/merge_requests/{iid}",
            "upvotes": likes, "head_pipeline": pipeline,
            "author": {"username": author}, "created_at": created,
            "updated_at": updated or created, "project_id": project_id,
            "mergeable": mergeable, "conflicts": conflicts, "likers": list(likers),
            "assignees": list(assignees), "reviewers": list(reviewers)}


def rest_row_to_graphql_node(r, web_root="https://gitlab.example"):
    """Nó GraphQL equivalente a uma linha REST de row()/merge_request().

    Compartilhado pelos dois dublês (Client e Mock): ambos descrevem os
    mesmos dados de teste no formato antigo, e scan() agora só fala GraphQL.
    """
    pipeline = r.get("head_pipeline")
    return {
        "iid": r["iid"], "title": r["title"], "createdAt": r["created_at"],
        "updatedAt": r.get("updated_at", r["created_at"]),
        "upvotes": r["upvotes"], "webPath": r["web_url"].removeprefix(web_root),
        "author": r.get("author") or {},
        "headPipeline": None if pipeline is None else {
            "id": pipeline["id"], "status": pipeline["status"].upper()},
        "project": {"id": f'gid://gitlab/Project/{r.get("project_id", 1)}'},
        "mergeable": r.get("mergeable", True), "conflicts": r.get("conflicts", False),
        "awardEmoji": {"nodes": [{"name": "thumbsup", "user": {"username": username}}
                                 for username in r.get("likers", ())]},
        "discussions": {"nodes": []},
        "assignees": {"nodes": [{"username": name} for name in r.get("assignees", ())]},
        "reviewers": {"nodes": [
            {"username": name, "mergeRequestInteraction": {"reviewState": state.upper()}}
            for name, state in r.get("reviewers", ())]},
    }


def graphql_response(nodes, has_next=False, end_cursor=None, liked=(), me=None):
    """Formato que GitLab.graphql() devolve: dubla client.graphql em testes
    que exercitam GitLab.track() de verdade (paginação, montagem de chave)."""
    return {
        "target": {"mergeRequests": {
            "pageInfo": {"hasNextPage": has_next, "endCursor": end_cursor},
            "nodes": list(nodes),
        }},
        "liked": {"mergeRequests": {"nodes": list(liked)}},
        "eu": {"username": me} if me else None,
    }


def discussao_bruta(autores, system=False, resolvable=False, resolved=False):
    """Discussão como a GraphQL a devolve, antes de graphql_discussions()."""
    return {"id": f"d-{'-'.join(autores)}", "resolvable": resolvable, "resolved": resolved,
            "notes": {"nodes": [{"author": {"username": nome}, "system": system,
                                 "resolvable": resolvable} for nome in autores]}}

def no_graphql(discussoes):
    return {"discussions": {"nodes": list(discussoes)}}


class Client:
    """Dubla GitLab: `opened`/`details` no formato REST de row() (o que o
    loop de saída de scan() ainda consulta via detail()/discussions()), e
    `track()` fabrica o nó GraphQL equivalente a partir das mesmas
    linhas, para não duplicar um segundo conjunto de dados por teste.
    """
    def __init__(self, opened, details, liked=(), me=None):
        self.rows = {str(item["iid"]): item for item in opened}
        self.details = {str(item["iid"]): item for item in details}
        self.mine = set(liked)
        self.me = me
        self.web_root = "https://gitlab.example"

    def detail(self, project, iid):
        return self.details[iid]

    def discussions(self, project, iid):
        return []

    def track(self, project):
        nos = [rest_row_to_graphql_node(r) for r in self.rows.values()]
        por_chave = {str(r["iid"]): rest_row_to_graphql_node(r) for r in self.rows.values()}
        return nos, por_chave, set(self.mine), self.me


class MultiClient:
    """Dubla GitLab para vários alvos: cada alvo tem as próprias linhas, e os
    de `failing` levantam RuntimeError como uma falha de rede faria."""
    def __init__(self, by_target, failing=()):
        self.by_target = by_target
        self.failing = set(failing)
        self.web_root = "https://gitlab.example"

    def track(self, project):
        if project in self.failing:
            raise RuntimeError(f"HTTP 500 em {project}")
        rows = self.by_target.get(project, [])
        por_chave = {str(r["iid"]): rest_row_to_graphql_node(r) for r in rows}
        return list(por_chave.values()), por_chave, set(), None

    def detail(self, project, iid):
        return row(int(iid), "merged")

    def discussions(self, project, iid):
        return []


class RecordingClient(MultiClient):
    """MultiClient que lembra, em ordem, que alvos foram consultados."""
    def __init__(self, by_target, failing=()):
        super().__init__(by_target, failing)
        self.tracked = []

    def track(self, project):
        self.tracked.append(project)
        return super().track(project)


def _discussao(resolvable, autores, system=False, system_em=(), resolved=False):
    """Discussão já no formato de graphql_discussions(): uma nota por autor."""
    notas = [{"author": {"username": nome},
              "system": system or i in system_em, "resolvable": False}
             for i, nome in enumerate(autores)]
    notas[0] = {**notas[0], "resolvable": resolvable, "resolved": resolved}
    return {"id": f"d-{'-'.join(autores)}", "notes": notas}


def _linha_do_detalhe(**extra):
    """Linha de report_row() com o mínimo que o MR precisa; `extra` sobrescreve."""
    base = {"iid": 12, "title": "t", "upvotes": 0, "author": {"username": "ana.lima"},
            "web_url": "https://gitlab.example/g/poc-sdd-backend/-/merge_requests/12",
            "head_pipeline": None}
    return {**base, **extra}


def _linha_cheia():
    discussoes = ([_discussao(True, ["bruno.costa", "ana.lima"]),
                   _discussao(True, ["carla.dias"], resolved=True)]
                  + [_discussao(False, ["dani.reis"]) for _ in range(4)])
    return monitor_report.report_row(_linha_do_detalhe(
        upvotes=2, likers=["bruno.costa", "carla.dias"],
        reactions=[{"name": "heart", "users": ["dani.reis"]}],
        assignees=["ana.lima"], reviewers=[("bruno.costa", "requested_changes")],
        mergeable=False, conflicts=True, title="Draft: t",
        created_at="2026-10-19T10:00:00Z", updated_at="2026-10-20T10:00:00Z",
        head_pipeline={"id": 1, "status": "failed"},
        pipeline_path="https://gitlab.example/g/p/-/pipelines/1"),
        discussoes, me="ana.lima")


def _folhas(valor):
    if isinstance(valor, dict):
        for item in valor.values():
            yield from _folhas(item)
    elif isinstance(valor, list):
        for item in valor:
            yield from _folhas(item)
    else:
        yield valor


# O que o monitor escreve no terminal, notifica ou grava em ROOT passa tanto
# pela CLI quanto pelo monitor_report, e cada módulo tem a sua cópia do nome:
# um remendo só na CLI não pegaria o que a varredura e o aviso fazem. Este
# contexto remenda o mesmo dublê nos dois, para o teste não proteger só metade.
REPORTING = (monitor, monitor_report)
# O log também é escrito pelo `apply_settings`, que mora no monitor_panel, pelas
# rotas e pela volta de coleta do painel, que moram no monitor_web, pelo cliente
# do GitLab (monitor_gitlab) e pela leitura das preferências (monitor_preferences).
LOGGING = (*REPORTING, monitor_panel, monitor_web, monitor_gitlab, monitor_preferences)


class patch_in:
    """`patch.object` em vários módulos de uma vez, com o mesmo dublê.

    Serve a `with ... as dubla` e a `.start()`/`.stop()`, como o `patch`."""

    def __init__(self, name, modules, *args, **kwargs):
        self.name, self.modules, self.args, self.kwargs = name, modules, args, kwargs
        self.stack = ExitStack()

    def start(self):
        first, *others = self.modules
        dubla = self.stack.enter_context(patch.object(first, self.name, *self.args, **self.kwargs))
        for module in others:
            self.stack.enter_context(
                patch.object(module, self.name, self.args[0] if self.args else dubla))
        return dubla

    def stop(self):
        self.stack.close()

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.stop()


class IsolatedRoot:
    """Desvia ROOT para uma pasta temporária.

    O painel web grava a referência em `gitlab-history/`; sem isto, a suíte
    escreveria na pasta do repositório e um teste leria o arquivo deixado por
    outro — foi assim que três testes passaram a falhar fora de ordem.
    """

    def isolar_root(self):
        pasta = tempfile.TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        remendo = patch_in("ROOT", REPORTING, Path(pasta.name))
        remendo.start()
        self.addCleanup(remendo.stop)
        return Path(pasta.name)


def merge_request(iid, repo, title, author, likes, state="opened", status=None,
                  created="2026-10-01T10:00:00.000Z", updated=None, project_id=1):
    return {"iid": iid, "state": state, "title": title, "upvotes": likes,
            "author": {"username": author}, "created_at": created,
            "updated_at": updated or created,
            "head_pipeline": None if status is None else {"id": 1, "status": status},
            "web_url": f"https://gitlab.fpf.br/g/poc-sdd-{repo}/-/merge_requests/{iid}",
            "project_id": project_id}


class RowSamples:
    """As linhas de exemplo que o painel e o servidor usam nos testes."""

    mr = staticmethod(merge_request)

    def review_sample(self):
        def build(iid, assignees=(), reviewers=()):
            mr = self.mr(iid, "backend", f"titulo {iid}", "caio", 0,
                         created=f"2026-10-0{iid}T10:00:00Z")
            mr.update(assignees=list(assignees), reviewers=list(reviewers))
            return monitor_report.report_row(mr, [], me="ana.lima")
        return [build(1, ["ana.lima"]), build(2, [], [("ana.lima", "unreviewed")]),
                build(3, ["bia.sa"], [("caio", "unreviewed")]), build(4)]

    def sample(self):
        def build(iid, repo, author, likes, status, created, total, pending):
            notes = [{"id": index,
                      "notes": [{"resolvable": True, "resolved": index >= pending,
                                 "author": {"username": f"rev{index}.sobrenome"}}]}
                     for index in range(total)]
            return monitor_report.report_row(
                self.mr(iid, repo, f"titulo {iid}", author, likes,
                        status=status, created=created), notes)
        return [
            build(1, "backend", "ana.lima", 0, "failed", "2026-10-01T10:00:00Z", 2, 2),
            build(2, "frontend", "bia.sa", 5, "success", "2026-10-20T10:00:00Z", 3, 0),
            build(3, "frontend", "ana.lima", 2, None, "2026-10-10T10:00:00Z", 1, 1),
        ]


def thread_notes(openers, resolved=True):
    return [{"id": index, "notes": [{"resolvable": True, "resolved": resolved,
                                     "author": {"username": who}}]}
            for index, who in enumerate(openers)]


def listing_mock(client, rows):
    """Faz um client.track() Mock responder como scan() espera.

    A mesma fonte de verdade (rows) alimenta a chamada, e por side_effect:
    um teste reatribui rows["1"] entre duas passagens, e a resposta precisa
    refletir o estado atual a cada chamada.
    """
    client.web_root = "https://gitlab.fpf.br"

    def responder(project):
        nos = [rest_row_to_graphql_node(r, web_root=client.web_root) for r in rows.values()]
        por_chave = {str(r["iid"]): rest_row_to_graphql_node(r, web_root=client.web_root)
                     for r in rows.values()}
        return nos, por_chave, set(), None
    client.track.side_effect = responder


def fake_gitlab(projects=(), groups=(), error=None):
    """GitLab de mentira: só o que `memberships` consome, sem rede."""
    client = monitor_gitlab.GitLab("https://gitlab.example/api/v4", "token-de-teste")

    def pages(path, **params):
        if error:
            raise RuntimeError(error)
        return iter(projects if path.startswith("/projects") else groups)
    client.pages = pages
    return client
