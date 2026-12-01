"""O monitor_panel: ordenação, filtros, estado do painel e `/settings`."""

import sys
import threading
import unicodedata
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gitlab_fixtures import (
    LOGGING,
    Client,
    IsolatedRoot,
    RowSamples,
    listing_mock,
    patch_in,
    row,
    thread_notes,
)

import monitor_gitlab
import monitor_io
import monitor_panel
import monitor_report
import monitor_table


def linhas_do_gitlab():
    """Três MRs, de datas, likes e pipelines diferentes, já no formato da tabela."""
    brutas = [
        row(1, likes=2, author="ana.lima", created="2026-10-01T10:00:00.000Z",
            pipeline={"id": 1, "status": "success"}),
        row(2, likes=9, author="bruno.souza", created="2026-10-02T10:00:00.000Z",
            pipeline={"id": 2, "status": "failed"}),
        row(3, likes=5, author="ana.lima", created="2026-10-03T10:00:00.000Z"),
    ]
    return [monitor_report.report_row(item, []) for item in brutas]


class ArrangeTests(unittest.TestCase):
    def setUp(self):
        self.linhas = linhas_do_gitlab()

    def numeros(self, linhas):
        return [linha["mr"].split("#")[1].split()[0] for linha in linhas]

    def test_padrao_e_o_mais_novo_primeiro(self):
        self.assertEqual(self.numeros(monitor_panel.arrange(self.linhas)), ["3", "2", "1"])

    def test_cada_ordenacao_segue_o_seu_sentido_natural(self):
        esperado = {"likes": ["2", "3", "1"], "pipeline": ["2", "1", "3"]}
        for chave, ordem in esperado.items():
            with self.subTest(chave):
                self.assertEqual(
                    self.numeros(monitor_panel.arrange(self.linhas, chave)), ordem)

    def test_o_sentido_oposto_inverte_e_o_natural_nao(self):
        natural = self.numeros(monitor_panel.arrange(self.linhas, "likes", direction="desc"))
        inverso = self.numeros(monitor_panel.arrange(self.linhas, "likes", direction="asc"))
        self.assertEqual(natural, ["2", "3", "1"])
        self.assertEqual(inverso, ["1", "3", "2"])

    def test_recent_invertido_vai_do_mais_antigo_ao_mais_novo(self):
        self.assertEqual(
            self.numeros(monitor_panel.arrange(self.linhas, "recent", direction="asc")),
            ["1", "2", "3"])

    def test_sentido_desconhecido_vale_o_natural(self):
        self.assertEqual(
            self.numeros(monitor_panel.arrange(self.linhas, "likes", direction="x")),
            self.numeros(monitor_panel.arrange(self.linhas, "likes")))

    def test_ordenacao_desconhecida_mantem_a_base_por_data(self):
        self.assertEqual(
            self.numeros(monitor_panel.arrange(self.linhas, "nao-existe")), ["3", "2", "1"])

    def test_filtra_por_autor_e_por_pipeline_incluindo_sem_pipeline(self):
        self.assertEqual(
            self.numeros(monitor_panel.arrange(self.linhas, authors=["ana.lima"])), ["3", "1"])
        self.assertEqual(
            self.numeros(monitor_panel.arrange(self.linhas, pipelines=[monitor_panel.NO_PIPELINE])),
            ["3"])
        self.assertEqual(
            self.numeros(monitor_panel.arrange(self.linhas, pipelines=["failed", "success"])),
            ["2", "1"])

    def test_revisao_e_ou_e_ignora_valor_desconhecido(self):
        self.linhas[0]["assigned_to_me"] = True
        self.linhas[1]["reviewing_mine"] = True
        for linha in self.linhas[2:]:
            linha["assigned_to_me"] = linha["reviewing_mine"] = False
        achadas = monitor_panel.arrange(self.linhas, review=["assigned", "reviewing"])
        self.assertEqual(self.numeros(achadas), ["2", "1"])
        self.assertEqual(len(monitor_panel.arrange(self.linhas, review=["x"])), 3)
        self.assertEqual(len(monitor_panel.arrange(self.linhas, review=[])), 3)

    def test_filter_options_saem_das_linhas_e_o_sem_pipeline_tem_valor_proprio(self):
        opcoes = monitor_panel.filter_options(self.linhas)
        self.assertEqual([item["value"] for item in opcoes["authors"]],
                         ["ana.lima", "bruno.souza"])
        valores = [item["value"] for item in opcoes["pipelines"]]
        self.assertEqual(valores[0], "failed")
        self.assertIn(monitor_panel.NO_PIPELINE, valores)


class MarkChangesTests(unittest.TestCase):
    def test_mr_novo_nao_marca_nada_e_campo_diferente_marca(self):
        antes = linhas_do_gitlab()
        depois = linhas_do_gitlab()
        depois[1]["likes"] = antes[1]["likes"] + "!"
        depois.append(dict(depois[0], url="https://gitlab.example/novo"))
        monitor_panel.mark_changes(depois, antes)
        self.assertEqual(depois[1]["changed"], frozenset({"likes"}))
        self.assertEqual(depois[0]["changed"], frozenset())
        self.assertEqual(depois[3]["changed"], frozenset())

    def test_sem_passagem_anterior_nada_e_marcado(self):
        linhas = monitor_panel.mark_changes(linhas_do_gitlab(), None)
        self.assertTrue(all(linha["changed"] == frozenset() for linha in linhas))


class EmptyMessageTests(unittest.TestCase):
    def test_tres_situacoes_distintas(self):
        self.assertEqual(monitor_panel.empty_message(False, False)["key"], "loading")
        self.assertEqual(monitor_panel.empty_message(True, True)["key"], "empty-filter")
        self.assertEqual(monitor_panel.empty_message(True, False)["key"], "empty-target")


class PanelSnapshotTests(unittest.TestCase):
    def test_meta_traz_a_versao_do_monitor_e_o_vocabulario_do_contrato(self):
        state = monitor_panel.panel_state(["g/p"], 5)
        data = monitor_panel.panel_snapshot(state, 0)
        self.assertEqual(data["meta"]["version"], monitor_io.VERSION)
        self.assertEqual([item["value"] for item in data["sorts"]],
                         [item.key for item in monitor_panel.SORTS])
        self.assertEqual(data["emptyMessage"]["key"], "loading")
        self.assertEqual(data["poll"], monitor_panel.POLL_SECONDS)

    def test_o_id_do_evento_nao_chega_ao_painel_e_since_filtra(self):
        state = monitor_panel.panel_state(["g/p"], 5)
        state["events"] = [{"id": 1, "kind": "opened"}, {"id": 2, "kind": "likes"}]
        eventos = monitor_panel.panel_snapshot(state, 1)["events"]
        self.assertEqual(eventos, [{"kind": "likes"}])


class ApplySettingsTests(unittest.TestCase):
    def aplicar(self, payload, state=None):
        state = state or monitor_panel.panel_state(["g/a"], 5)
        wake = threading.Event()
        with patch.object(monitor_panel, "log"):
            monitor_panel.apply_settings(state, payload, "https://gitlab.example", wake)
        return state, wake

    def recusa(self, payload):
        with self.assertRaises(monitor_panel.SettingsError) as contexto:
            self.aplicar(payload)
        return contexto.exception.code

    def test_aceita_grava_acorda_e_zera_o_que_era_do_alvo_antigo(self):
        state = monitor_panel.panel_state(["g/a"], 5)
        state["rows"], state["events"] = [{"x": 1}], [{"id": 1}]
        state, wake = self.aplicar({"projects": ["g/b", "g/b"], "interval": "2"}, state)
        self.assertEqual((state["targets"], state["interval"]), (["g%2Fb"], 2.0))
        self.assertEqual((state["rows"], state["events"]), ([], []))
        self.assertTrue(wake.is_set())

    def test_mesmo_alvo_preserva_as_linhas(self):
        state = monitor_panel.panel_state(["g%2Fa"], 5)
        state["rows"] = [{"x": 1}]
        state, _ = self.aplicar({"projects": ["g/a"], "interval": "9"}, state)
        self.assertEqual(state["rows"], [{"x": 1}])

    def test_recusas_trazem_o_codigo(self):
        casos = [
            ({"projects": [], "interval": "5"}, "no-targets"),
            ({"projects": "g/a", "interval": "5"}, "no-targets"),
            ({"projects": [" "], "interval": "5"}, "invalid-target"),
            ({"projects": [3], "interval": "5"}, "invalid-target"),
            ({"projects": [f"g/p{n}" for n in range(monitor_gitlab.MAX_TARGETS + 1)],
              "interval": "5"}, "too-many-targets"),
            ({"projects": ["g/a"], "interval": "abc"}, "invalid-interval"),
            ({"projects": ["g/a"], "interval": "0"}, "interval-not-positive"),
            ({"projects": ["g/a"], "interval": "inf"}, "interval-not-positive"),
        ]
        for payload, codigo in casos:
            with self.subTest(payload=payload):
                self.assertEqual(self.recusa(payload), codigo)


class SearchFilterTests(unittest.TestCase):
    """A busca por texto da barra de filtros, do lado do backend."""

    def linha(self, iid, title, author="ana.lima"):
        return monitor_report.report_row(
            {"iid": iid, "state": "opened", "upvotes": 0,
             "created_at": "2026-10-19T10:00:00Z", "title": title,
             "author": {"username": author},
             "head_pipeline": {"id": iid, "status": "success"},
             "web_url": f"https://gitlab.example/g/backend/-/merge_requests/{iid}"}, [])

    def setUp(self):
        self.linhas = [
            self.linha(1, "feat: login"),
            self.linha(2, "feat: envio de documentos", "bruno.souza"),
            self.linha(3, "feat: revisão do painel", "bruno.souza"),
        ]

    def nomes(self, linhas):
        return [linha["mr"] for linha in linhas]

    def test_busca_casa_em_qualquer_parte_do_titulo(self):
        achados = self.nomes(monitor_panel.arrange(self.linhas, search="envio"))
        self.assertEqual(len(achados), 1)
        self.assertIn("envio de documentos", achados[0])

    def test_busca_ignora_acento_e_caixa(self):
        achados = self.nomes(monitor_panel.arrange(self.linhas, search="REVISAO"))
        self.assertEqual(len(achados), 1)
        self.assertIn("revisão", achados[0])

    def test_busca_casa_no_autor(self):
        self.assertEqual(len(monitor_panel.arrange(self.linhas, search="ana.lima")), 1)

    def test_busca_casa_no_numero_do_mr(self):
        achados = self.nomes(monitor_panel.arrange(self.linhas, search="#2"))
        self.assertEqual(len(achados), 1)
        self.assertIn("#2", achados[0])

    def test_termo_em_branco_nao_filtra(self):
        self.assertEqual(len(monitor_panel.arrange(self.linhas, search="   ")), len(self.linhas))
        self.assertEqual(len(monitor_panel.arrange(self.linhas, search="")), len(self.linhas))

    def test_termo_e_texto_literal_nao_padrao_de_busca(self):
        # ".*" casaria com tudo num regex; aqui é só texto, e não casa com nada.
        self.assertEqual(monitor_panel.arrange(self.linhas, search=".*"), [])

    def test_titulo_em_nfc_casa_com_termo_em_nfd(self):
        # "revisão" composto no título, decomposto no termo.
        termo = unicodedata.normalize("NFD", "revisão")
        self.assertEqual(len(monitor_panel.arrange(self.linhas, search=termo)), 1)

    def test_a_busca_nao_atrapalha_os_outros_filtros(self):
        achados = monitor_panel.arrange(self.linhas, authors=["bruno.souza"], search="envio")
        self.assertEqual(len(achados), 1)
        self.assertEqual(monitor_panel.arrange(self.linhas, authors=["ana.lima"], search="envio"), [])

    def test_normalize_term_tira_acento_e_caixa(self):
        self.assertEqual(monitor_panel.normalize_term("Revisão"), "revisao")
        self.assertEqual(monitor_panel.normalize_term("  ÁÉÍ  "), "aei")
        self.assertEqual(monitor_panel.normalize_term(None), "")



class PanelTests(RowSamples, IsolatedRoot, unittest.TestCase):
    # `mr`, `sample` e `review_sample` vêm do RowSamples (tests/gitlab_fixtures.py).
    threads = staticmethod(thread_notes)
    rows = None

    def setUp(self):
        self.isolar_root()
        self.rows = [monitor_report.report_row(
            {"iid": 199, "state": "opened", "upvotes": 2, "created_at": "2026-10-19T10:00:00Z",
             "title": 'cadastro & <script>alert("x")</script>',
             "author": {"username": "geovana.medeiros"},
             "head_pipeline": {"id": 1, "status": "failed"},
             "web_url": "https://gitlab.example/g/poc-sdd-backend/-/merge_requests/199"}, [])]

    def test_serialized_cells_carry_raw_values(self):
        # O rótulo continua (é o do terminal e o fallback); ao lado dele vai o
        # valor cru, para o painel reformatar no idioma ativo.
        discussoes = self.threads(["ana.lima", "bia.sa"], resolved=True)
        row = monitor_report.report_row(
            {"iid": 5, "state": "opened", "upvotes": 0, "title": "t",
             "created_at": "2026-10-19T10:00:00Z", "updated_at": "2026-11-01T08:30:00Z",
             "author": {"username": "carla.dias"}, "mergeable": True, "conflicts": False,
             "head_pipeline": {"id": 1, "status": "failed"},
             "web_url": "https://gitlab.example/g/poc-sdd-backend/-/merge_requests/5"},
            discussoes)
        cells = monitor_report.serialize_row(row)["cells"]
        self.assertEqual(cells["pipeline"]["status"], "failed")
        self.assertEqual(cells["threads"]["resolved"], 2)
        self.assertEqual(cells["threads"]["total"], 2)
        self.assertEqual(cells["openers"]["names"], ["ana.lima", "bia.sa"])
        self.assertIs(cells["mergeable"]["value"], True)
        self.assertIs(cells["conflicts"]["value"], False)
        self.assertTrue(cells["updated_label"]["iso"].startswith("2026-11-01"))
        self.assertTrue(cells["created_label"]["iso"].startswith("2026-10-19"))
        self.assertEqual(cells["threads"]["label"], row["threads"])
        # Sem pipeline, sem data e sem threads: valores crus vazios, não inventados.
        vazia = monitor_report.serialize_row(self.rows[0])["cells"]
        self.assertIsNone(vazia["updated_label"]["iso"])
        self.assertEqual(vazia["threads"]["total"], 0)
        self.assertIsNone(vazia["mergeable"]["value"])

    def test_serialize_row_passes_raw_text_without_escaping_it(self):
        # O escape de HTML era feito em render_fragment()/render_html(), que
        # não existem mais: quem renderiza a página agora é o Angular, cujo
        # binding de template já escapa texto interpolado. O backend só
        # precisa devolver o texto/URL crus em JSON, sem HTML embutido.
        payload = monitor_report.serialize_row(self.rows[0])["cells"]
        self.assertIn('<script>alert("x")</script>', payload["mr"]["label"])
        self.assertEqual(payload["mr"]["url"],
                         "https://gitlab.example/g/poc-sdd-backend/-/merge_requests/199")
        self.assertNotIn("&lt;", payload["mr"]["label"])

    def test_data_route_polls_in_seconds_not_in_the_server_minutes_cycle(self):
        snapshot = monitor_panel.panel_snapshot(monitor_panel.panel_state(["g%2Fp"], 15), 0)
        # A página busca em segundos, não no ciclo de minutos do servidor.
        self.assertEqual(snapshot["poll"], monitor_panel.POLL_SECONDS)
        self.assertLessEqual(snapshot["poll"], 30)


    def linha(self, iid=1, likes=0, status=None, discussoes=()):
        return monitor_report.report_row(
            self.mr(iid, "backend", f"titulo {iid}", "ana.lima", likes, status=status),
            list(discussoes))

    def test_only_the_fields_that_changed_are_marked(self):
        anterior = [self.linha(likes=1, status="running",
                               discussoes=self.threads(["ana.lima"], resolved=False))]
        atual = [self.linha(likes=3, status="running",
                            discussoes=self.threads(["ana.lima"], resolved=False))]
        monitor_panel.mark_changes(atual, anterior)
        self.assertEqual(atual[0]["changed"], frozenset({"likes"}))

        atual = [self.linha(likes=1, status="success",
                            discussoes=self.threads(["ana.lima"], resolved=False))]
        monitor_panel.mark_changes(atual, anterior)
        self.assertEqual(atual[0]["changed"], frozenset({"pipeline"}))

        # Thread resolvida muda a célula de threads, não a de quem abriu.
        atual = [self.linha(likes=1, status="running",
                            discussoes=self.threads(["ana.lima"], resolved=True))]
        monitor_panel.mark_changes(atual, anterior)
        self.assertEqual(atual[0]["changed"], frozenset({"threads"}))

        # Thread nova de outra pessoa muda as duas.
        atual = [self.linha(likes=1, status="running",
                            discussoes=self.threads(["ana.lima", "bia.sa"], resolved=False))]
        monitor_panel.mark_changes(atual, anterior)
        self.assertEqual(atual[0]["changed"], frozenset({"threads", "openers"}))

    def test_nothing_is_marked_without_a_previous_pass_or_without_changes(self):
        atual = [self.linha(likes=2)]
        monitor_panel.mark_changes(atual, None)
        self.assertEqual(atual[0]["changed"], frozenset())
        # MR que ainda não existia na passagem anterior também não é marcado.
        monitor_panel.mark_changes(atual, [self.linha(iid=99, likes=0)])
        self.assertEqual(atual[0]["changed"], frozenset())
        igual = [self.linha(likes=2)]
        monitor_panel.mark_changes(igual, [self.linha(likes=2)])
        self.assertEqual(igual[0]["changed"], frozenset())

    def test_changed_field_names_only_the_tracked_fields_that_moved(self):
        # O wrapper visual da marca (<span class="cell">) agora é do Angular
        # (app-changed-mark/mr-table.html, com teste próprio em
        # frontend/src/app/features/mr-table/mr-table.spec.ts); aqui só
        # importa que o backend aponte exatamente os campos certos.
        atual = [self.linha(likes=3, status="failed")]
        monitor_panel.mark_changes(atual, [self.linha(likes=1, status="failed")])
        self.assertEqual(monitor_report.serialize_row(atual[0])["changed"], ["likes"])

    def test_terminal_table_ignores_the_changed_field(self):
        atual = [self.linha(likes=3)]
        monitor_panel.mark_changes(atual, [self.linha(likes=1)])
        # A marca de alteração é só do painel web; a tabela do terminal usa
        # render_table(), que nunca leu o campo "changed".
        self.assertNotIn("changed", monitor_table.render_table(atual, monitor_report.REPORT_COLUMNS, links=False))

    def test_first_load_says_it_is_loading_instead_of_reporting_an_empty_target(self):
        # A primeira consulta leva segundos; dizer "nenhum MR" nesse intervalo
        # faz a página parecer quebrada logo na primeira execução.
        estado = monitor_panel.panel_state(["g%2Fp"], 15)
        carregando = monitor_panel.panel_snapshot(estado, 0)
        self.assertEqual(carregando["emptyMessage"],
                         {"key": "loading", "label": monitor_panel.LOADING_MESSAGE})
        self.assertFalse(carregando["collected"])
        # Depois da consulta, aí sim o alvo pode estar realmente vazio.
        estado["updated"] = datetime.now().astimezone()
        vazio = monitor_panel.panel_snapshot(estado, 0)
        self.assertEqual(vazio["emptyMessage"],
                         {"key": "empty-target", "label": monitor_panel.EMPTY_TARGET_MESSAGE})
        self.assertTrue(vazio["collected"])

    def test_each_empty_state_has_its_own_message(self):
        estado = monitor_panel.panel_state(["g%2Fp"], 15)
        self.assertEqual(monitor_panel.panel_snapshot(estado, 0)["emptyMessage"],
                         {"key": "loading", "label": monitor_panel.LOADING_MESSAGE})
        estado["updated"] = datetime.now().astimezone()
        self.assertEqual(monitor_panel.panel_snapshot(estado, 0)["emptyMessage"],
                         {"key": "empty-target", "label": monitor_panel.EMPTY_TARGET_MESSAGE})
        estado["rows"] = self.rows
        cheio = monitor_panel.panel_snapshot(estado, 0)
        self.assertIsNone(cheio["emptyMessage"])
        self.assertEqual(cheio["rows"][0]["cells"]["mr"]["label"], self.rows[0]["mr"])
        filtrado = monitor_panel.panel_snapshot(estado, 0, authors=["ninguem"])
        self.assertEqual(filtrado["emptyMessage"],
                         {"key": "empty-filter", "label": monitor_panel.EMPTY_FILTER_MESSAGE})

    def test_likes_highlight_comes_from_the_panel_preference(self):
        # Quem olha o painel escolhe a partir de quantos likes o selo
        # destaca; zero desliga. Quem decide o tom continua sendo o backend.
        linha = self.linha(likes=3)
        self.assertEqual(monitor_report.serialize_row(linha, 0)["cells"]["likes"]["tone"], None)
        self.assertEqual(monitor_report.serialize_row(linha, 3)["cells"]["likes"]["tone"], "strong")
        self.assertEqual(monitor_report.serialize_row(linha, 4)["cells"]["likes"]["tone"], None)

    def test_cada_linha_leva_os_fatos_crus_para_o_painel(self):
        # O painel precisa do número, não do rótulo: "2 👍" não dá para comparar.
        mr = self.mr(5, "backend", "Draft: ajusta algo", "ana.lima", 3, status="failed",
                     created="2026-10-01T10:00:00.000Z", updated="2026-10-02T10:00:00.000Z")
        mr.update(mergeable=True, conflicts=False)
        discussoes = self.threads(["bia", "caio"], resolved=False) + self.threads(["bia"])
        fatos = monitor_report.serialize_row(monitor_report.report_row(mr, discussoes, mine=True))["facts"]
        self.assertEqual(fatos, {
            "likes": 3, "unresolved": 2, "participants": 2, "mergeable": True,
            "conflicts": False, "pipeline": "failed", "author": "ana.lima",
            "mine": True, "involved": True, "draft": True, "ageHours": fatos["ageHours"],
            "idleHours": fatos["idleHours"], "assignedToMe": False,
            "reviewingMine": False, "myReviewState": "", "assignees": 0, "reviewers": 0})
        self.assertGreaterEqual(fatos["idleHours"], 0)
        self.assertGreaterEqual(fatos["ageHours"], fatos["idleHours"])
        self.assertIsInstance(fatos["ageHours"], int)

    def test_involved_cobre_autor_participante_e_curtida_mas_nao_estranho(self):
        # "involved" é "é meu ou participo": o autor quase nunca consegue curtir
        # o próprio MR, então só o 👍 (mine) deixaria os MRs dele de fora.
        def envolvida(autor, discussoes=(), mine=False, me="ana.lima"):
            mr = self.mr(1, "backend", "um", autor, 0)
            linha = monitor_report.report_row(mr, list(discussoes), mine, me=me)
            return linha["involved"], linha["mine"]
        self.assertEqual(envolvida("ana.lima"), (True, False))
        self.assertEqual(envolvida("bia", self.threads(["ana.lima"])), (True, False))
        self.assertEqual(envolvida("bia", mine=True), (True, True))
        self.assertEqual(envolvida("bia", self.threads(["caio"])), (False, False))
        self.assertEqual(envolvida("bia", me=None), (False, False))

    def test_involved_chega_aos_facts_e_ao_evento(self):
        mr = self.mr(1, "backend", "um", "ana.lima", 0)
        linha = monitor_report.report_row(mr, [], False, me="ana.lima")
        self.assertTrue(monitor_report.serialize_row(linha)["facts"]["involved"])
        self.assertFalse(monitor_report.serialize_row(linha)["facts"]["mine"])
        # Autora é a própria usuária e ninguém curtiu: envolvida sem "mine".
        previous = {"1": {"1": monitor_report.snapshot(row(1, author="ana.lima"), [])}}
        novo = row(1, author="ana.lima", likes=2)
        _, events = monitor_report.collect(Client([novo], [novo], me="ana.lima"), ["1"], previous)
        self.assertEqual(events[0]["involved"], True)
        self.assertEqual(events[0]["mine"], False)

    def test_facts_draft_ignores_case_and_only_looks_at_the_start_of_the_title(self):
        def draft(titulo):
            linha = monitor_report.report_row(self.mr(1, "backend", titulo, "ana.lima", 0), [])
            return monitor_report.serialize_row(linha)["facts"]["draft"]
        self.assertTrue(draft("wip: em andamento"))
        self.assertTrue(draft("DRAFT: em andamento"))
        self.assertFalse(draft("remove o draft: do título"))

    def test_facts_without_pipeline_or_dates_do_not_invent_values(self):
        mr = self.mr(1, "backend", "um", "ana.lima", 0, created=None)
        fatos = monitor_report.serialize_row(monitor_report.report_row(mr, []))["facts"]
        self.assertEqual(fatos["pipeline"], "")
        self.assertIsNone(fatos["mergeable"])
        self.assertIsNone(fatos["conflicts"])
        # Data ilegível não vira "parado há milhões de horas".
        self.assertEqual((fatos["ageHours"], fatos["idleHours"]), (0, 0))

    # --- assignees e revisores ------------------------------------------------

    def review_row(self, assignees=(), reviewers=(), me=None):
        mr = self.mr(1, "backend", "um", "caio", 0)
        mr.update(assignees=list(assignees), reviewers=list(reviewers))
        return monitor_report.report_row(mr, [], me=me)


    def test_review_column_shows_assignees_and_reviewers(self):
        row = self.review_row(["ana.lima"], [("bia.sa", "unreviewed")])
        self.assertEqual(row["review"], "ana.lima · bia.sa")

    def test_review_column_names_a_person_once(self):
        row = self.review_row(["ana.lima"], [("ana.lima", "unreviewed")])
        self.assertEqual(row["review"], "ana.lima")

    def test_review_column_is_dash_without_assignee_or_reviewer(self):
        self.assertEqual(self.review_row()["review"], "—")

    def test_review_cell_ships_the_label_and_the_raw_facts(self):
        row = self.review_row(["ana.lima"], [("bia.sa", "requested_changes")], me="bia.sa")
        cell = monitor_report.serialize_row(row)["cells"]["review"]
        self.assertEqual(cell["label"], "ana.lima · bia.sa")
        self.assertEqual(cell["tone"], "danger")
        # Uma pessoa por linha no painel: a lista crua, não o rótulo partido.
        self.assertEqual(cell["names"], ["ana.lima", "bia.sa"])
        self.assertEqual(cell["assignees"], ["ana.lima"])
        self.assertEqual(cell["reviewers"], [{"username": "bia.sa", "state": "requested_changes"}])
        self.assertEqual(cell["state"], "requested_changes")

    def test_review_tone_only_follows_my_own_state(self):
        def tone(state, me="bia.sa"):
            return self.review_row([], [("bia.sa", state)], me=me)["review_tone"]
        self.assertEqual(tone("unreviewed"), "warning")
        self.assertEqual(tone("requested_changes"), "danger")
        self.assertEqual(tone("approved"), "success")
        self.assertEqual(tone("reviewed"), "success")
        self.assertIsNone(tone("review_started"))
        # Outra pessoa pendente não é pendência minha.
        self.assertIsNone(tone("unreviewed", me="ana.lima"))
        self.assertIsNone(self.review_row(["bia.sa"], [], me="bia.sa")["review_tone"])

    def test_review_label_has_no_glyph_for_the_terminal_or_the_web(self):
        label = self.review_row(["ana.lima"], [("bia.sa", "unreviewed")])["review"]
        self.assertTrue(all(ord(char) < 0x2000 or char == "·" for char in label))

    def test_facts_report_my_review_state(self):
        row = self.review_row(["ana.lima"], [("ana.lima", "requested_changes")], me="ana.lima")
        facts = monitor_report.serialize_row(row)["facts"]
        self.assertTrue(facts["assignedToMe"])
        self.assertTrue(facts["reviewingMine"])
        self.assertEqual(facts["myReviewState"], "requested_changes")
        self.assertEqual((facts["assignees"], facts["reviewers"]), (1, 1))

    def test_facts_are_neutral_when_fields_are_missing(self):
        # GraphQL que não devolve assignees/reviewers (campo ausente ou null).
        mr = self.mr(1, "backend", "um", "caio", 0)
        mr.update(assignees=None, reviewers=None)
        facts = monitor_report.serialize_row(monitor_report.report_row(mr, [], me="ana.lima"))["facts"]
        self.assertFalse(facts["assignedToMe"])
        self.assertFalse(facts["reviewingMine"])
        self.assertEqual(facts["myReviewState"], "")
        self.assertEqual((facts["assignees"], facts["reviewers"]), (0, 0))
        bare = self.mr(2, "backend", "dois", "caio", 0)
        self.assertEqual(monitor_report.report_row(bare, [], me="ana.lima")["review"], "—")

    def test_facts_without_me_are_never_mine(self):
        row = self.review_row(["ana.lima"], [("ana.lima", "unreviewed")], me=None)
        facts = monitor_report.serialize_row(row)["facts"]
        self.assertEqual((facts["assignedToMe"], facts["reviewingMine"], facts["myReviewState"]),
                         (False, False, ""))


    def test_review_filter_keeps_only_mine(self):
        rows = self.review_sample()
        def names(*review):
            return [row["mr"][-1] for row in monitor_panel.arrange(rows, review=list(review))]
        self.assertEqual(names("assigned"), ["1"])
        self.assertEqual(names("reviewing"), ["2"])

    def test_review_filter_with_several_values_keeps_rows_matching_any(self):
        rows = self.review_sample()
        def names(*review):
            return [row["mr"][-1] for row in monitor_panel.arrange(rows, review=list(review))]
        self.assertEqual(sorted(names("assigned", "reviewing")), ["1", "2"])
        # Valor desconhecido na lista é ignorado; só os conhecidos filtram.
        self.assertEqual(names("qualquer", "assigned"), ["1"])
        self.assertEqual(len(monitor_panel.arrange(rows, review=[])), 4)

    def test_unassigned_filter_is_for_nobody(self):
        rows = self.review_sample()
        self.assertEqual([row["mr"][-1] for row in monitor_panel.arrange(rows, review=["unassigned"])],
                         ["4"])

    def test_unknown_review_filter_value_is_ignored(self):
        rows = self.review_sample()
        self.assertEqual(monitor_panel.arrange(rows, review=["qualquer"]), monitor_panel.arrange(rows))


    def review_events(self, before, after, me="ana.lima"):
        first = row(1, **before)
        second = row(1, **after)
        client = Client([first], [first], me=me)
        previous, _, _, _ = monitor_report.scan(client, ["1"])
        client = Client([second], [second], me=me)
        return monitor_report.scan(client, ["1"], previous)[1]

    def test_event_when_i_become_reviewer(self):
        events = self.review_events({}, {"reviewers": [("ana.lima", "unreviewed")]})
        self.assertEqual([e["kind"] for e in events], ["review"])
        self.assertEqual(events[0]["text"].count("\n"), 2)
        self.assertEqual(events[0]["mine"], False)
        self.assertIn("involved", events[0])

    def test_event_when_i_become_assignee_or_leave(self):
        self.assertEqual([e["kind"] for e in self.review_events({}, {"assignees": ["ana.lima"]})],
                         ["review"])
        self.assertEqual([e["kind"] for e in self.review_events({"assignees": ["ana.lima"]}, {})],
                         ["review"])

    def test_no_event_when_someone_else_becomes_reviewer(self):
        self.assertEqual(
            self.review_events({}, {"reviewers": [("bia.sa", "unreviewed")]}), [])
        self.assertEqual(self.review_events({}, {"assignees": ["bia.sa"]}), [])


    def test_no_event_when_my_review_state_alone_changes(self):
        events = self.review_events({"reviewers": [("ana.lima", "unreviewed")]},
                                    {"reviewers": [("ana.lima", "approved")]})
        self.assertEqual(events, [])

    def test_review_cell_is_marked_when_the_people_change(self):
        before = self.review_row(["ana.lima"], [], me="ana.lima")
        before["url"] = "u"
        after = self.review_row(["ana.lima"], [("bia.sa", "unreviewed")], me="ana.lima")
        after["url"] = "u"
        marked = monitor_panel.mark_changes([after], [before])
        self.assertIn("review", marked[0]["changed"])

    def test_columns_carry_the_cell_kind_and_the_width_weight(self):
        # O painel desenha cada célula pelo "cell" da coluna e distribui a
        # largura pelo "weight": nenhum dos dois pode viver duplicado no
        # frontend, senão uma coluna nova exigiria mexer nos dois lados.
        estado = monitor_panel.panel_state(["g%2Fp"], 15)
        colunas = {item["key"]: item for item in monitor_panel.panel_snapshot(estado, 0)["columns"]}
        self.assertEqual(colunas["mr"]["cell"], "link")
        self.assertEqual(colunas["pipeline"]["cell"], "badge")
        self.assertEqual(colunas["updated_label"]["cell"], "time")
        self.assertEqual(colunas["likes"]["cell"], "likes")
        self.assertEqual(colunas["author"]["cell"], "text")
        # MR é a coluna mais pesada, e por boa margem: é a única que carrega
        # título de MR, texto longo que no painel precisa de mais de duas
        # colunas comuns para não quebrar em três linhas.
        pesos = [item["weight"] for key, item in colunas.items() if key != "mr"]
        self.assertGreater(colunas["mr"]["weight"], 2 * max(pesos))

    def test_first_pass_fills_the_table_without_emitting_events(self):
        # report e painel: a primeira passagem já devolve as linhas e nenhum
        # evento; a comparação começa da segunda em diante.
        rows = {"1": self.mr(1, "backend", "um", "ana.lima", 1)}
        client = Mock()
        listing_mock(client, rows)
        snapshots, events, linhas, _ = monitor_report.scan(client, ["g%2Fp"], None)
        self.assertEqual(events, [])
        self.assertEqual([linha["mr"] for linha in linhas], ["BE #1 um"])
        self.assertEqual([linha["mr"] for linha in monitor_report.report(client, ["g%2Fp"])[0]], ["BE #1 um"])
        # Segunda passagem, agora com referência: a mudança vira evento.
        rows["1"] = self.mr(1, "backend", "um", "ana.lima", 4)
        _, segunda, linhas, _ = monitor_report.scan(client, ["g%2Fp"], snapshots)
        self.assertEqual(len(linhas), 1)
        self.assertTrue(any("LIKES 1 → 4" in evento["text"] for evento in segunda))

    def test_own_like_is_marked_beside_the_count(self):
        def linha(mine):
            return monitor_report.report_row(self.mr(1, "backend", "um", "ana.lima", 3), [], mine)
        self.assertEqual(linha(True)["likes"], f"3 \N{THUMBS UP SIGN} {monitor_report.MINE_MARK}")
        self.assertEqual(linha(False)["likes"], "3 \N{THUMBS UP SIGN}")
        # serialize_row expõe "mine" como booleano à parte (o Angular decide
        # como marcar, ver app-mr-table): aqui só confere que o dado chega.
        self.assertTrue(monitor_report.serialize_row(linha(True))["cells"]["likes"]["mine"])
        self.assertFalse(monitor_report.serialize_row(linha(False))["cells"]["likes"]["mine"])

    def test_own_like_mark_keeps_the_terminal_columns_aligned(self):
        # Um sinal estreito, de uma coluna: a tabela não pode desalinhar nem
        # estourar a largura reservada aos likes.
        self.assertEqual(monitor_table.text_width(monitor_report.MINE_MARK), 1)
        rows = [monitor_report.report_row(self.mr(1, "backend", "um", "ana.lima", 12), [], True),
                monitor_report.report_row(self.mr(2, "frontend", "dois", "ana.lima", 0), [], False)]
        table = monitor_table.render_table(rows, monitor_report.REPORT_COLUMNS, links=False)
        self.assertEqual(len({monitor_table.text_width(line) for line in table.splitlines()}), 1)
        largura = {column.key: column.width for column in monitor_report.REPORT_COLUMNS}["likes"]
        self.assertLessEqual(monitor_table.text_width(rows[0]["likes"]), largura)


    def test_sort_keys_are_english(self):
        self.assertEqual([item.key for item in monitor_panel.SORTS],
                         ["recent", "updated", "likes", "mr", "author",
                          "threads", "participants", "pipeline"])

    def test_no_pipeline_filter_value_is_english(self):
        self.assertEqual(monitor_panel.NO_PIPELINE, "no-pipeline")

    def test_default_order_is_newest_first(self):
        rows = monitor_panel.arrange(self.sample())
        self.assertEqual([row["mr"] for row in rows],
                         ["FE #2 titulo 2", "FE #3 titulo 3", "BE #1 titulo 1"])

    def test_each_sort_option_orders_as_named(self):
        rows = self.sample()
        expected = {
            "likes": ["FE #2 titulo 2", "FE #3 titulo 3", "BE #1 titulo 1"],
            "mr": ["BE #1 titulo 1", "FE #2 titulo 2", "FE #3 titulo 3"],
            "author": ["FE #3 titulo 3", "BE #1 titulo 1", "FE #2 titulo 2"],
            # Duas não resolvidas, depois uma, depois nenhuma.
            "threads": ["BE #1 titulo 1", "FE #3 titulo 3", "FE #2 titulo 2"],
            # failed primeiro, success depois, sem pipeline por último.
            "pipeline": ["BE #1 titulo 1", "FE #2 titulo 2", "FE #3 titulo 3"],
        }
        for sort, order in expected.items():
            with self.subTest(sort=sort):
                self.assertEqual([row["mr"] for row in monitor_panel.arrange(rows, sort)], order)

    def test_every_sort_can_be_asked_the_other_way_round(self):
        # Clicar de novo no cabeçalho inverte: cada ordenação tem de saber
        # sair ao contrário, inclusive a que não tem chave própria ("recent").
        rows = self.sample()
        for item in monitor_panel.SORTS:
            with self.subTest(sort=item.key):
                # A chave já vem no sentido natural (crescente), então pedir o
                # outro sentido tem de deixá-la decrescente.
                chave = item.order or (lambda row: -row["created"].timestamp())
                outro = "asc" if item.direction == "desc" else "desc"
                self.assertEqual(
                    [row["mr"] for row in monitor_panel.arrange(rows, item.key, direction=item.direction)],
                    [row["mr"] for row in monitor_panel.arrange(rows, item.key)])
                valores = [chave(row) for row in
                           monitor_panel.arrange(rows, item.key, direction=outro)]
                self.assertEqual(valores, sorted(valores, reverse=True))

    def test_unknown_direction_is_the_natural_one(self):
        rows = self.sample()
        natural = [row["mr"] for row in monitor_panel.arrange(rows, "likes")]
        for direction in ("", "qualquer", "ASC", None):
            with self.subTest(direction=direction):
                self.assertEqual([row["mr"] for row in
                                  monitor_panel.arrange(rows, "likes", direction=direction)],
                                 natural)

    def test_inverted_sort_still_breaks_ties_by_the_newest(self):
        # O desempate é a data, do mais novo ao mais antigo, nos DOIS sentidos:
        # inverter a ordenação não pode virar o critério de desempate junto.
        rows = [monitor_report.report_row(self.mr(iid, "backend", "t", "ana.lima", 1, created=created), [])
                for iid, created in ((1, "2026-10-01T10:00:00Z"), (2, "2026-10-20T10:00:00Z"))]
        rows.sort(key=lambda row: row["created"], reverse=True)
        self.assertEqual([row["mr"] for row in monitor_panel.arrange(rows, "likes", direction="asc")],
                         ["BE #2 t", "BE #1 t"])

    def test_sort_labels_name_the_column_not_a_direction(self):
        # O sentido é escolhido no cabeçalho, então o rótulo não promete um.
        self.assertEqual([item.label for item in monitor_panel.SORTS],
                         ["Criado", "Atualizado", "Likes", "MR", "Autor",
                          "Threads", "Participantes", "Pipeline"])

    def test_sorts_tie_break_by_date(self):
        # Mesmo número de likes: a data decide, mais recente em cima.
        rows = [monitor_report.report_row(self.mr(iid, "backend", "t", "ana.lima", 1, created=created), [])
                for iid, created in ((1, "2026-10-01T10:00:00Z"), (2, "2026-10-20T10:00:00Z"))]
        rows.sort(key=lambda row: row["created"], reverse=True)
        self.assertEqual([row["mr"] for row in monitor_panel.arrange(rows, "likes")],
                         ["BE #2 t", "BE #1 t"])

    def test_every_declared_sort_is_offered_and_accepted(self):
        rows = self.sample()
        for item in monitor_panel.SORTS:
            with self.subTest(sort=item.key):
                self.assertEqual(len(monitor_panel.arrange(rows, item.key)), 3)
        snapshot_sorts = {item["value"]: item["label"] for item in
                          monitor_panel.panel_snapshot(monitor_panel.panel_state(["g%2Fp"], 15), 0)["sorts"]}
        for item in monitor_panel.SORTS:
            self.assertEqual(snapshot_sorts[item.key], item.label)

    def test_every_sort_points_at_a_column_that_exists(self):
        # É o que deixa a seta aparecer no cabeçalho certo e o clique no
        # cabeçalho escolher a ordenação correspondente: uma ordenação
        # apontando para coluna inexistente sumiria em silêncio.
        colunas = {column.key for column in monitor_report.REPORT_COLUMNS}
        for item in monitor_panel.SORTS:
            with self.subTest(sort=item.key):
                self.assertIn(item.column, colunas)
                self.assertIn(item.direction, ("asc", "desc"))

    def test_sorts_carry_the_column_and_direction_to_the_panel(self):
        estado = monitor_panel.panel_state(["g%2Fp"], 15)
        ordens = {item["value"]: item for item in monitor_panel.panel_snapshot(estado, 0)["sorts"]}
        self.assertEqual(ordens["likes"]["column"], "likes")
        self.assertEqual(ordens["likes"]["direction"], "desc")
        self.assertEqual(ordens["mr"]["column"], "mr")
        self.assertEqual(ordens["mr"]["direction"], "asc")

    def test_filters_narrow_by_author_and_pipeline(self):
        rows = self.sample()
        self.assertEqual([row["mr"] for row in monitor_panel.arrange(rows, authors=["ana.lima"])],
                         ["FE #3 titulo 3", "BE #1 titulo 1"])
        self.assertEqual([row["mr"] for row in monitor_panel.arrange(rows, pipelines=["failed"])],
                         ["BE #1 titulo 1"])
        # MR sem pipeline tem opção própria, em vez de sumir do filtro.
        self.assertEqual(
            [row["mr"] for row in monitor_panel.arrange(rows, pipelines=[monitor_panel.NO_PIPELINE])],
            ["FE #3 titulo 3"])
        self.assertEqual(monitor_panel.arrange(rows, authors=["ninguem"]), [])

    def test_filter_options_come_from_all_rows_and_are_labelled(self):
        options = monitor_panel.filter_options(self.sample())
        self.assertEqual([item["value"] for item in options["authors"]], ["ana.lima", "bia.sa"])
        values = [item["value"] for item in options["pipelines"]]
        self.assertEqual(values, ["failed", "success", monitor_panel.NO_PIPELINE])
        labels = {item["value"]: item["label"] for item in options["pipelines"]}
        self.assertEqual(labels[monitor_panel.NO_PIPELINE], "sem pipeline")
        self.assertIn("falhou", labels["failed"])


    def test_created_column_comes_right_before_the_age_column(self):
        # A idade (oculta por padrão) fecha a lista; Criado fica logo antes dela.
        self.assertEqual(monitor_report.REPORT_COLUMNS[-1].key, "age_label")
        criada = monitor_report.REPORT_COLUMNS[-2]
        self.assertEqual((criada.key, criada.label), ("created_label", "Criado"))
        # Atualizado em fica imediatamente à esquerda de Criado em.
        penultima = monitor_report.REPORT_COLUMNS[-3]
        self.assertEqual((penultima.key, penultima.label), ("updated_label", "Atualizado"))
        self.assertEqual(monitor_report.REPORT_COLUMNS[-4].key, "pipeline")
        row = monitor_report.report_row(
            self.mr(1, "backend", "t", "ana.lima", 0, created="2026-10-19T17:45:00Z"), [])
        self.assertEqual(row["created_label"], "19/10/2026")
        self.assertEqual(monitor_report.serialize_row(row)["cells"]["created_label"]["label"],
                         "19/10/2026")
        semdata = monitor_report.report_row(self.mr(1, "backend", "t", "ana.lima", 0, created=None), [])
        self.assertEqual(semdata["created_label"], "—")

    def test_coluna_de_idade_existe_e_e_relativa(self):
        coluna = {c.key: c for c in monitor_report.REPORT_COLUMNS}["age_label"]
        # Célula de tempo, como o "Atualizado": o painel reformata o relativo
        # no idioma ativo a partir do iso, e o rótulo do Python é a reserva.
        self.assertEqual(coluna.cell, "time")
        agora = datetime.now(timezone.utc)
        nove_dias = (agora - timedelta(days=9, hours=1)).isoformat()
        row = monitor_report.report_row(
            self.mr(1, "backend", "t", "ana.lima", 0, created=nove_dias), [])
        self.assertEqual(row["age_label"], "há 9 dias")
        celula = monitor_report.serialize_row(row)["cells"]["age_label"]
        self.assertEqual(celula["label"], "há 9 dias")
        self.assertEqual(celula["iso"], row["created"].isoformat())
        self.assertEqual(celula["title"], row["created_title"])
        # Sem data de criação não há iso nem título: o rótulo se vira sozinho.
        semdata = monitor_report.serialize_row(
            monitor_report.report_row(self.mr(1, "backend", "t", "ana.lima", 0, created=None), []))
        self.assertEqual(semdata["cells"]["age_label"]["iso"], None)
        self.assertEqual(semdata["cells"]["age_label"]["title"], None)

    def test_idade_nao_ganha_ordenacao_propria(self):
        self.assertNotIn("age", [item.key for item in monitor_panel.SORTS])
        self.assertNotIn("age_label", [item.column for item in monitor_panel.SORTS])




    def test_updated_label_is_relative_like_the_gitlab_page(self):
        # "updated 3 hours ago" da própria página do GitLab, só que em pt-BR;
        # a hora exata do relógio real não importa, só a distância até agora.
        agora = datetime.now(timezone.utc)
        duas_horas_atras = (agora - timedelta(hours=2)).isoformat()
        row = monitor_report.report_row(
            self.mr(1, "backend", "t", "ana.lima", 0, updated=duas_horas_atras), [])
        self.assertEqual(row["updated_label"], "há 2 horas")
        payload = monitor_report.serialize_row(row)["cells"]["updated_label"]
        self.assertEqual(payload["label"], "há 2 horas")
        self.assertIsNotNone(payload["title"])
        # updated=None no fabricador espelha o created (mesma conveniência de
        # created=None); "sem dado nenhum" é um updated_at ausente de verdade.
        sem_dado = dict(self.mr(1, "backend", "t", "ana.lima", 0), updated_at=None)
        semdata = monitor_report.report_row(sem_dado, [])
        self.assertEqual(semdata["updated_label"], "—")
        self.assertIsNone(
            monitor_report.serialize_row(semdata)["cells"]["updated_label"]["title"])

    def test_relative_time_matches_gitlab_granularity(self):
        base = datetime(2026, 10, 29, 12, 0, tzinfo=timezone.utc)
        casos = [
            (0, "agora mesmo"), (59, "agora mesmo"),
            (60, "há 1 minuto"), (120, "há 2 minutos"), (3599, "há 59 minutos"),
            (3600, "há 1 hora"), (7200, "há 2 horas"), (86399, "há 23 horas"),
            (86400, "há 1 dia"), (172800, "há 2 dias"),
            (30 * 86400, "há 1 mês"), (60 * 86400, "há 2 meses"),
            (365 * 86400, "há 1 ano"), (2 * 365 * 86400, "há 2 anos"),
        ]
        for segundos, esperado in casos:
            with self.subTest(segundos=segundos):
                momento = base - timedelta(seconds=segundos)
                self.assertEqual(monitor_report.relative_time(momento, now=base), esperado)
        self.assertEqual(monitor_report.relative_time(monitor_report.EPOCH, now=base), "—")


    def test_apply_settings_aceita_lista_e_descarta_duplicatas(self):
        state = monitor_panel.panel_state(["antigo%2Fp"], 15)
        with patch_in("log", LOGGING):
            monitor_panel.apply_settings(state, {"projects": ["g/p", "g/p", "groups/g"],
                                           "interval": "5"},
                                   "https://gitlab.example/api/v4", threading.Event())
        self.assertEqual(state["targets"], ["g%2Fp", "groups/g"])
        self.assertEqual(state["interval"], 5)

    def test_apply_settings_aceita_a_forma_canonica_que_projects_devolve(self):
        """O painel devolve o `value` de /projects; ele tem de voltar igual."""
        state = monitor_panel.panel_state(["antigo%2Fp"], 15)
        with patch_in("log", LOGGING):
            monitor_panel.apply_settings(state,
                                   {"projects": ["g%2Fp", "groups/g%2Fsub"],
                                    "interval": "5"},
                                   "https://gitlab.example/api/v4", threading.Event())
        self.assertEqual(state["targets"], ["g%2Fp", "groups/g%2Fsub"])

    def test_apply_settings_recusa_lista_vazia(self):
        state = monitor_panel.panel_state(["antigo%2Fp"], 15)
        with self.assertRaisesRegex(ValueError, "at least one"):
            monitor_panel.apply_settings(state, {"projects": [], "interval": "5"},
                                   "https://gitlab.example/api/v4", threading.Event())

    def test_apply_settings_recusa_mais_que_o_teto(self):
        state = monitor_panel.panel_state(["antigo%2Fp"], 15)
        with self.assertRaisesRegex(ValueError, "at most 20") as recusa:
            monitor_panel.apply_settings(state, {"projects": [f"g/p{n}" for n in range(21)],
                                           "interval": "5"},
                                   "https://gitlab.example/api/v4", threading.Event())
        self.assertEqual(recusa.exception.code, "too-many-targets")

    def test_meta_traz_os_alvos_sem_escape(self):
        snapshot = monitor_panel.panel_snapshot(monitor_panel.panel_state(["g%2Fp", "groups/g"], 15), 0)
        self.assertEqual(snapshot["meta"]["projects"], ["g/p", "groups/g"])
        self.assertNotIn("project", snapshot["meta"])

    def test_meta_traz_a_lista_de_alvos_que_falharam(self):
        snapshot = monitor_panel.panel_snapshot(monitor_panel.panel_state(["g%2Fp", "groups/g"], 15), 0)
        self.assertEqual(snapshot["meta"]["failed"], [])

    def test_meta_traz_tambem_a_forma_canonica_dos_alvos(self):
        # O rótulo não volta a ser alvo: é por estes valores que o painel
        # reconcilia a escolha guardada com o que o monitor de fato consulta.
        snapshot = monitor_panel.panel_snapshot(monitor_panel.panel_state(["g%2Fp", "groups/g"], 15), 0)
        self.assertEqual(snapshot["meta"]["targets"], ["g%2Fp", "groups/g"])

    def test_meta_esquece_a_falha_de_um_alvo_que_saiu_da_lista(self):
        state = monitor_panel.panel_state(["g%2Fp", "groups/g"], 15)
        state["failed"] = ["groups/g"]
        with patch_in("log", LOGGING):
            monitor_panel.apply_settings(state, {"projects": ["g/p"], "interval": "5"},
                                         "https://gitlab.example/api/v4", threading.Event())
        self.assertEqual(monitor_panel.panel_snapshot(state, 0)["meta"]["failed"], [])

    def test_apply_settings_recusa_projects_que_nao_e_lista(self):
        for projects in ("g/p", {"a": 1}, None, 3):
            with self.subTest(projects=projects):
                state = monitor_panel.panel_state(["antigo%2Fp"], 15)
                with self.assertRaisesRegex(ValueError, "at least one"):
                    monitor_panel.apply_settings(state, {"projects": projects, "interval": "5"},
                                           "https://gitlab.example/api/v4", threading.Event())
                self.assertEqual(state["targets"], ["antigo%2Fp"])

    def test_apply_settings_recusa_entrada_que_nao_e_texto_ou_esta_em_branco(self):
        for projects in ([1], ["g/p", None], ["g/p", "   "], [""]):
            with self.subTest(projects=projects):
                state = monitor_panel.panel_state(["antigo%2Fp"], 15)
                with self.assertRaisesRegex(ValueError, "non-empty string"):
                    monitor_panel.apply_settings(state, {"projects": projects, "interval": "5"},
                                           "https://gitlab.example/api/v4", threading.Event())
                self.assertEqual(state["targets"], ["antigo%2Fp"])


    def test_data_route_delivers_only_events_newer_than_since(self):
        state = monitor_panel.panel_state(["g%2Fp"], 15)
        state["events"] = [{"id": 1, "kind": "likes", "text": "um"},
                           {"id": 2, "kind": "left", "text": "dois"}]
        state["sequence"] = 2
        # O evento sai inteiro, só sem o id interno da sequência.
        self.assertEqual(monitor_panel.panel_snapshot(state, 0)["events"],
                         [{"kind": "likes", "text": "um"}, {"kind": "left", "text": "dois"}])
        self.assertEqual(monitor_panel.panel_snapshot(state, 1)["events"],
                         [{"kind": "left", "text": "dois"}])
        self.assertEqual(monitor_panel.panel_snapshot(state, 2)["events"], [])

    # A UI e o fluxo de permissão de notificação (caixa marcada por padrão,
    # pedido só após um gesto, aviso represado até a permissão chegar, limite
    # de notificações simultâneas, linha de dica própria) agora vivem no
    # Angular — ver frontend/src/app/services/notifications.spec.ts.





if __name__ == "__main__":
    unittest.main()
