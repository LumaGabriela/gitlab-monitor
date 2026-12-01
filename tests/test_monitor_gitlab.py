"""O monitor_gitlab: credenciais do .env, cliente HTTP do GitLab e adaptadores do GraphQL."""

import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, unquote, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gitlab_fixtures import (
    discussao_bruta,
    fake_gitlab,
    graphql_response,
    no_graphql,
    rest_row_to_graphql_node,
    row,
)

import monitor_gitlab


class CredentialsTests(unittest.TestCase):
    """O .env, os links de projeto e a forma canônica dos alvos."""

    def test_credentials_paths_and_atomic_state(self):
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / ".env"
            env.write_text('export GITLAB_API_URL="https://gitlab.example/api/v4" # test\n'
                           "GITLAB_TOKEN='literal#$(do-not-execute)'\n", encoding="utf-8")
            base, token = monitor_gitlab.credentials(env)
            self.assertEqual(token, "literal#$(do-not-execute)")
            self.assertEqual(
                monitor_gitlab.project_path("https://gitlab.example/g/sub/p/-/merge_requests", base),
                "g%2Fsub%2Fp")
            with self.assertRaises(ValueError):
                monitor_gitlab.project_path("https://other.example/g/p", base)

    def test_target_survives_a_round_trip_through_the_panel_form(self):
        # O formulário devolve o alvo como o monitor o exibe. Se essa forma não
        # for aceita de volta, salvar sem editar nada troca o alvo e dá 404.
        base = "https://gitlab.example/api/v4"
        for entrada in ("https://gitlab.example/groups/flake/siga/-/merge_requests/",
                        "https://gitlab.example/flake/siga/projeto",
                        "groups/flake/siga", "flake/siga/projeto", "123"):
            with self.subTest(entrada=entrada):
                alvo = monitor_gitlab.project_path(entrada, base)
                self.assertEqual(monitor_gitlab.project_path(unquote(alvo), base), alvo)

    def test_canonical_group_path_is_not_read_as_a_project(self):
        base = "https://gitlab.example/api/v4"
        self.assertEqual(monitor_gitlab.project_path("groups/flake/siga", base), "groups/flake%2Fsiga")
        # Antes, isto virava projects/groups%2Fflake%2Fsiga e o GitLab devolvia 404.
        client = monitor_gitlab.GitLab(base, "fake")
        self.assertTrue(monitor_gitlab.project_path("groups/flake/siga", base).startswith("groups/"))
        self.assertEqual(client.target("groups/flake%2Fsiga", "12:7"),
                         "/projects/12/merge_requests/7")
        for invalido in ("groups/", "groups/..", "groups/a//b"):
            with self.subTest(invalido=invalido), self.assertRaises(ValueError):
                monitor_gitlab.project_path(invalido, base)

    def test_group_url_requires_merge_requests_suffix(self):
        base = "https://gitlab.fpf.br/api/v4"
        url = "https://gitlab.fpf.br/groups/flake/siga/-/merge_requests"
        for suffix in ("", "/", "/?sort=created_date&state=opened&first_page_size=20"):
            self.assertEqual(monitor_gitlab.project_path(url + suffix, base), "groups/flake%2Fsiga")
        for invalid in ("https://gitlab.fpf.br/groups/flake/siga", url + "/12",
                        url.replace("merge_requests", "issues")):
            with self.assertRaises(ValueError):
                monitor_gitlab.project_path(invalid, base)


class GitLabClientTests(unittest.TestCase):
    """Paginação, retry sem `mergeable`, escape de ids e as consultas do cliente."""

    def test_track_paginates_across_graphql_pages(self):
        client = monitor_gitlab.GitLab("https://gitlab.example/api/v4", "fake")
        no1, no2 = rest_row_to_graphql_node(row(1)), rest_row_to_graphql_node(row(2))
        with patch.object(client, "graphql", side_effect=[
            graphql_response([no1], has_next=True, end_cursor="C1"),
            graphql_response([no2], has_next=False),
        ]) as graphql:
            nos, por_chave, mine, _ = client.track("g%2Fp")
        self.assertEqual(set(por_chave), {"1", "2"})
        self.assertEqual(len(nos), 2)
        # A segunda página pede a partir do cursor que a primeira devolveu.
        self.assertEqual(graphql.call_args_list[1].args[2]["after"], "C1")
        self.assertIsNone(graphql.call_args_list[0].args[2]["after"])

    def test_track_retries_without_mergeable_when_gitlab_returns_500(self):
        # Um MR com a verificação de mergeabilidade travada faz o GitLab
        # responder 500 à consulta inteira do alvo; os outros MRs não somem.
        client = monitor_gitlab.GitLab("https://gitlab.example/api/v4", "fake")
        no = rest_row_to_graphql_node(row(1))
        no.pop("mergeable", None)
        with patch.object(client, "graphql", side_effect=[
            RuntimeError("GitLab returned HTTP 500; previous state preserved."),
            graphql_response([no]),
        ]) as graphql, patch.object(monitor_gitlab, "log"):
            nos, por_chave, _, _ = client.track("g%2Fp")
        self.assertEqual(set(por_chave), {"1"})
        self.assertIn("mergeable", graphql.call_args_list[0].args[1])
        self.assertNotIn("mergeable", graphql.call_args_list[1].args[1])
        self.assertIsNone(monitor_gitlab.graphql_row(no, "https://gitlab.example")["mergeable"])

    def test_track_does_not_retry_other_errors(self):
        client = monitor_gitlab.GitLab("https://gitlab.example/api/v4", "fake")
        with patch.object(client, "graphql",
                          side_effect=RuntimeError("GitLab returned HTTP 502; previous state preserved.")) as graphql:
            with self.assertRaises(RuntimeError):
                client.track("g%2Fp")
        self.assertEqual(graphql.call_count, 1)

    def test_ids_from_api_cannot_steer_the_request_path(self):
        client = monitor_gitlab.GitLab("https://gitlab.example/api/v4", "fake")
        # project já vem escapado de project_path: não pode ser escapado de novo.
        self.assertEqual(client.target("g%2Fsub%2Fp", "7"),
                         "/projects/g%2Fsub%2Fp/merge_requests/7")
        self.assertEqual(client.target("groups/flake%2Fsiga", "12:7"),
                         "/projects/12/merge_requests/7")
        # Separadores vindos da API viram %2F/%23/%3F e ficam presos no segmento.
        hostile = (("groups/flake%2Fsiga", "../../../admin/users#:7"),
                   ("groups/flake%2Fsiga", "12:../../../admin/users?x=1"),
                   ("p", "../../../admin/users#"))
        for project, iid in hostile:
            with self.subTest(iid=iid):
                path = client.target(project, iid)
                head, project_id, middle, number = path.split("/")[1:]
                self.assertEqual((head, middle), ("projects", "merge_requests"))
                for segment in (project_id, number):
                    self.assertFalse(set(segment) & set("/#?"), segment)

    def test_detail_and_discussions_escape_ids_before_sending_the_token(self):
        client = monitor_gitlab.GitLab("https://gitlab.example/api/v4", "fake")
        requests = []

        def capture(request, timeout=None):
            requests.append(request.full_url)
            raise monitor_gitlab.HTTPError(request.full_url, 404, "Not Found", {}, None)

        with patch.object(client.opener, "open", side_effect=capture):
            for call in (lambda: client.detail("groups/g", "../../x#:1"),
                         lambda: client.discussions("groups/g", "1:../../x#")):
                with self.assertRaises(RuntimeError):
                    call()
        self.assertEqual(len(requests), 2)
        for url in requests:
            parts = urlsplit(url)
            self.assertEqual((parts.scheme, parts.netloc, parts.fragment), ("https", "gitlab.example", ""))
            self.assertEqual(parts.path.split("/")[:4], ["", "api", "v4", "projects"])

    def test_track_query_asks_for_assignees_and_reviewers_without_approvals(self):
        client = monitor_gitlab.GitLab.__new__(monitor_gitlab.GitLab)
        client._namespace_cache = {"g": ("group", "g")}
        queries = []
        client.graphql = lambda name, query, variables: (
            queries.append(query) or graphql_response([]))
        client.track("g")
        self.assertEqual(len(queries), 1)
        self.assertIn("assignees { nodes { username } }", queries[0])
        self.assertIn("reviewState", queries[0])
        self.assertNotIn("approved", queries[0])

    def test_track_captures_the_current_username_from_the_same_query(self):
        client = monitor_gitlab.GitLab("https://gitlab.example/api/v4", "fake")
        with patch.object(client, "graphql",
                          return_value=graphql_response([], me="ana.lima")) as graphql:
            _, _, _, meu_usuario = client.track("g%2Fp")
        self.assertEqual(meu_usuario, "ana.lima")
        self.assertEqual(graphql.call_count, 1)

    def test_own_likes_come_from_the_liked_sub_query(self):
        # Sem usuário configurado: o filtro é resolvido pelo próprio token, e
        # as duas sub-consultas (lista e liked) viajam numa única
        # requisição GraphQL, não uma listagem extra por ciclo.
        client = monitor_gitlab.GitLab("https://gitlab.example/api/v4", "fake")
        curtido = {"iid": 1, "project": {"id": "gid://gitlab/Project/10"}}
        for alvo, caminho_esperado, chave in (("groups/g", "g", "10:1"), ("g%2Fp", "g/p", "1")):
            with self.subTest(alvo=alvo):
                with patch.object(client, "graphql",
                                  return_value=graphql_response([], liked=[curtido])) as graphql:
                    _, _, mine, _ = client.track(alvo)
                self.assertEqual(mine, {chave})
                self.assertEqual(graphql.call_count, 1)
                self.assertEqual(graphql.call_args.args[2]["fullPath"], caminho_esperado)
                self.assertEqual(graphql.call_args.args[2]["reaction"], "thumbsup")

    def test_namespace_resolves_a_numeric_project_id_once(self):
        # A GraphQL só aceita grupo/projeto pelo caminho: um ID numérico
        # exige 1 resolução REST, guardada para não repetir a cada ciclo.
        client = monitor_gitlab.GitLab("https://gitlab.example/api/v4", "fake")
        resposta = ({"path_with_namespace": "flake/siga/poc-sdd-backend"}, {})
        with patch.object(client, "get", return_value=resposta) as get:
            self.assertEqual(client.namespace("12"), ("project", "flake/siga/poc-sdd-backend"))
            self.assertEqual(client.namespace("12"), ("project", "flake/siga/poc-sdd-backend"))
        self.assertEqual(get.call_count, 1)
        self.assertEqual(get.call_args.args[0], "/projects/12")

    def test_memberships_lista_grupos_antes_de_projetos(self):
        client = fake_gitlab(
            projects=[{"path_with_namespace": "g/b"}, {"path_with_namespace": "g/a"}],
            groups=[{"full_path": "z"}, {"full_path": "g"}])
        self.assertEqual(client.memberships(), [
            {"value": "groups/g", "label": "g", "kind": "group"},
            {"value": "groups/z", "label": "z", "kind": "group"},
            {"value": "g%2Fa", "label": "g/a", "kind": "project"},
            {"value": "g%2Fb", "label": "g/b", "kind": "project"},
        ])

    def test_memberships_pede_cada_endpoint_com_uma_so_query(self):
        # Fake abaixo de `pages`: no `get`, para exercitar a URL de verdade.
        client = monitor_gitlab.GitLab("https://gitlab.example/api/v4", "token-de-teste")
        urls = []

        def get(path, **params):
            url = client.base + path
            if params:
                url += "?" + monitor_gitlab.urlencode(params)
            urls.append(url)
            return [], {}
        client.get = get
        client.memberships()
        self.assertEqual(len(urls), 2)
        for url in urls:
            self.assertEqual(url.count("?"), 1, url)
        groups, projects = (parse_qs(urlsplit(url).query) for url in urls)
        self.assertEqual(urlsplit(urls[0]).path, "/api/v4/groups")
        self.assertEqual(urlsplit(urls[1]).path, "/api/v4/projects")
        self.assertEqual(groups, {"min_access_level": ["10"], "per_page": ["100"], "page": ["1"]})
        self.assertEqual(projects, {"membership": ["true"], "simple": ["true"],
                                    "archived": ["false"], "per_page": ["100"], "page": ["1"]})

    def test_a_consulta_pede_o_pageinfo_das_discussoes(self):
        # Sem este campo na consulta o truncamento nunca chega: o aviso ficaria
        # escrito e nunca aconteceria.
        client = monitor_gitlab.GitLab("https://gitlab.example/api/v4", "fake")
        consultas = []

        def captura(operation, query, variables):
            consultas.append(query)
            return graphql_response([])

        with patch.object(client, "namespace", return_value=("project", "g/p")), \
             patch.object(client, "graphql", side_effect=captura):
            client.track("g%2Fp")
        discussoes = consultas[0].split("discussions(first: 100)")[1]
        self.assertIn("pageInfo", discussoes.split("notes")[0])
        self.assertIn("hasNextPage", discussoes.split("notes")[0])


class GraphqlAdaptersTests(unittest.TestCase):
    """Os adaptadores graphql_* e o nó que o GraphQL devolve."""

    def node(self, has_next, iid=7, title="feat: importação"):
        base = rest_row_to_graphql_node(row(iid))
        base["title"] = title
        base["discussions"] = {"pageInfo": {"hasNextPage": has_next}, "nodes": []}
        return base

    def test_graphql_row_normalizes_assignees_and_reviewers(self):
        node = rest_row_to_graphql_node(row(1, assignees=["ana.lima"],
                                            reviewers=[("bia.sa", "unreviewed")]))
        normal = monitor_gitlab.graphql_row(node, "https://gitlab.example")
        self.assertEqual(normal["assignees"], ["ana.lima"])
        self.assertEqual(normal["reviewers"], [("bia.sa", "unreviewed")])

    def test_graphql_row_treats_absent_or_null_fields_as_empty(self):
        for patch_ in ({"assignees": None, "reviewers": None}, {}):
            node = rest_row_to_graphql_node(row(1))
            node.pop("assignees"), node.pop("reviewers")
            node.update(patch_)
            normal = monitor_gitlab.graphql_row(node, "https://gitlab.example")
            self.assertEqual((normal["assignees"], normal["reviewers"]), ([], []))
        # Revisor sem interação (reviewState ausente) continua na lista.
        node = rest_row_to_graphql_node(row(1))
        node["reviewers"] = {"nodes": [{"username": "bia.sa", "mergeRequestInteraction": None}]}
        self.assertEqual(monitor_gitlab.graphql_row(node, "https://gitlab.example")["reviewers"],
                         [("bia.sa", "")])

    def test_graphql_discussions_preserva_system_e_resolvable_por_nota(self):
        no = no_graphql([discussao_bruta(autores=["bruno", "dani"], resolvable=True)])
        notas = monitor_gitlab.graphql_discussions(no)[0]["notes"]
        self.assertEqual([n["system"] for n in notas], [False, False])
        self.assertTrue(notas[0]["resolvable"])

    def test_mr_com_mais_de_100_threads_e_marcado(self):
        linha = monitor_gitlab.graphql_row(self.node(True), "https://gitlab.example")
        self.assertTrue(linha["threads_truncated"])

    def test_mr_dentro_do_teto_nao_e_marcado(self):
        linha = monitor_gitlab.graphql_row(self.node(False), "https://gitlab.example")
        self.assertFalse(linha["threads_truncated"])

    def test_no_sem_o_campo_nao_e_marcado(self):
        # Histórico e dublês antigos não conhecem o pageInfo.
        no = rest_row_to_graphql_node(row(7))
        self.assertFalse(monitor_gitlab.graphql_row(no, "https://gitlab.example")["threads_truncated"])


class ReacoesEPipelineTests(unittest.TestCase):
    """graphql_row para de descartar as reações além do 👍 e guarda o caminho
    da pipeline."""

    def no(self, reacoes=(), pipeline=None):
        node = rest_row_to_graphql_node(row(7))
        node["awardEmoji"] = {"nodes": [
            {"name": nome, "user": None if user is None else {"username": user}}
            for nome, user in reacoes]}
        node["headPipeline"] = pipeline
        return node

    def test_reacoes_agrupadas_sem_o_thumbsup(self):
        no = self.no([("thumbsup", "ana"), ("heart", "bruno"),
                      ("heart", "carla"), ("tada", "dani")])
        linha = monitor_gitlab.graphql_row(no, "https://git.example")
        self.assertEqual(linha["reactions"],
                         [{"name": "heart", "users": ["bruno", "carla"]},
                          {"name": "tada", "users": ["dani"]}])
        self.assertEqual(linha["likers"], ["ana"])

    def test_reacoes_empatadas_ordenam_por_nome(self):
        no = self.no([("tada", "ana"), ("heart", "bruno")])
        linha = monitor_gitlab.graphql_row(no, "https://git.example")
        self.assertEqual([r["name"] for r in linha["reactions"]], ["heart", "tada"])

    def test_reacao_de_usuario_removido_nao_derruba(self):
        no = self.no([("heart", None)])
        self.assertEqual(monitor_gitlab.graphql_row(no, "https://git.example")["reactions"], [])

    def test_pipeline_path_vira_url_absoluta(self):
        no = self.no(pipeline={"id": "gid://gitlab/Ci::Pipeline/8841",
                               "status": "FAILED", "path": "/g/p/-/pipelines/8841"})
        linha = monitor_gitlab.graphql_row(no, "https://git.example")
        self.assertEqual(linha["pipeline_path"], "https://git.example/g/p/-/pipelines/8841")

    def test_mr_sem_pipeline_nao_tem_caminho(self):
        linha = monitor_gitlab.graphql_row(self.no(pipeline=None), "https://git.example")
        self.assertIsNone(linha["pipeline_path"])

    def test_consulta_pede_o_caminho_da_pipeline(self):
        client = monitor_gitlab.GitLab("https://gitlab.example/api/v4", "fake")
        with patch.object(client, "graphql", return_value=graphql_response([])) as graphql:
            client.track("g%2Fp")
        self.assertIn("headPipeline { id status path }", graphql.call_args.args[1])


class RetryAfterTests(unittest.TestCase):
    """O cabeçalho `Retry-After` vem em segundos OU em data HTTP (RFC 9110)."""

    AGORA = datetime(2026, 12, 2, 10, 0, 0, tzinfo=timezone.utc)

    def test_segundos_viram_segundos(self):
        self.assertEqual(monitor_gitlab.retry_delay("30"), 30)

    def test_data_http_vira_a_espera_ate_ela(self):
        self.assertEqual(
            monitor_gitlab.retry_delay("Wed, 02 Dec 2026 10:00:45 GMT", now=self.AGORA), 45)

    def test_data_no_passado_cai_no_padrao(self):
        self.assertEqual(
            monitor_gitlab.retry_delay("Wed, 02 Dec 2026 09:00:00 GMT", now=self.AGORA),
            monitor_gitlab.RATE_LIMIT_FALLBACK)

    def test_lixo_cai_no_padrao(self):
        for valor in (None, "", "   ", "logo", "-5", "3.5s"):
            with self.subTest(valor=valor):
                self.assertEqual(monitor_gitlab.retry_delay(valor), monitor_gitlab.RATE_LIMIT_FALLBACK)

    def test_espera_absurda_e_limitada(self):
        self.assertEqual(monitor_gitlab.retry_delay("99999"), monitor_gitlab.RATE_LIMIT_MAX)
        self.assertEqual(
            monitor_gitlab.retry_delay("Wed, 02 Dec 2027 10:00:00 GMT", now=self.AGORA),
            monitor_gitlab.RATE_LIMIT_MAX)


class RateLimitedTests(unittest.TestCase):
    TOKEN = "segredo-do-token"

    def client(self):
        return monitor_gitlab.GitLab("https://gitlab.example/api/v4", self.TOKEN)

    def too_many(self, request, timeout=None):
        raise monitor_gitlab.HTTPError(request.full_url, 429, "Too Many Requests",
                                {"Retry-After": "30"}, None)

    def test_get_levanta_rate_limited_com_a_espera(self):
        client = self.client()
        with patch.object(client.opener, "open", side_effect=self.too_many):
            with self.assertRaises(monitor_gitlab.RateLimited) as caso:
                client.get("/projects")
        self.assertEqual(caso.exception.retry_after, 30)

    def test_graphql_levanta_rate_limited_com_a_espera(self):
        client = self.client()
        with patch.object(client.opener, "open", side_effect=self.too_many):
            with self.assertRaises(monitor_gitlab.RateLimited) as caso:
                client.graphql("q", "query q { x }", {})
        self.assertEqual(caso.exception.retry_after, 30)

    def test_rate_limited_continua_sendo_runtime_error(self):
        # Todo `except RuntimeError` já existente precisa continuar pegando.
        self.assertTrue(issubclass(monitor_gitlab.RateLimited, RuntimeError))

    def test_mensagem_do_429_nao_carrega_token_nem_corpo(self):
        client = self.client()
        with patch.object(client.opener, "open", side_effect=self.too_many):
            with self.assertRaises(monitor_gitlab.RateLimited) as caso:
                client.get("/projects")
        mensagem = str(caso.exception)
        self.assertNotIn(self.TOKEN, mensagem)
        self.assertNotIn("Too Many Requests", mensagem)
        self.assertIn("rate limit", mensagem)

    def test_sem_retry_after_vale_o_padrao(self):
        client = self.client()

        def sem_cabecalho(request, timeout=None):
            raise monitor_gitlab.HTTPError(request.full_url, 429, "Too Many Requests", {}, None)

        with patch.object(client.opener, "open", side_effect=sem_cabecalho):
            with self.assertRaises(monitor_gitlab.RateLimited) as caso:
                client.get("/projects")
        self.assertEqual(caso.exception.retry_after, monitor_gitlab.RATE_LIMIT_FALLBACK)

    def test_outro_http_continua_runtime_error_simples(self):
        client = self.client()

        def proibido(request, timeout=None):
            raise monitor_gitlab.HTTPError(request.full_url, 403, "Forbidden", {}, None)

        with patch.object(client.opener, "open", side_effect=proibido):
            with self.assertRaises(RuntimeError) as caso:
                client.get("/projects")
        self.assertNotIsInstance(caso.exception, monitor_gitlab.RateLimited)


class RetryAfterSemSetupTests(unittest.TestCase):
    """Bordas do `Retry-After` e do HTTPError sem headers."""

    def test_digito_que_int_recusa_cai_no_padrao(self):
        # "²" é isdigit() mas não isdecimal(): int() levanta ValueError, e o
        # ValueError subia até matar a thread do painel.
        self.assertEqual(monitor_gitlab.retry_delay("²"), monitor_gitlab.RATE_LIMIT_FALLBACK)

    def test_header_ausente_no_erro_nao_levanta(self):
        # Sem `fp` não há o que fechar, e fechar levanta: no 3.9 o HTTPError
        # herda de tempfile._TemporaryFileWrapper por addinfourl, e o close()
        # de um que nunca foi inicializado cai em KeyError: 'file'.
        erro = monitor_gitlab.HTTPError("https://g", 429, "Too Many Requests", None, None)
        falha = monitor_gitlab.GitLab._failure(erro)
        self.assertIsInstance(falha, monitor_gitlab.RateLimited)
        self.assertEqual(falha.retry_after, monitor_gitlab.RATE_LIMIT_FALLBACK)


if __name__ == "__main__":
    unittest.main()
