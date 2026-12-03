"""O monitor_report: snapshot, varredura dos alvos, linhas, eventos e histórico."""

import copy
import sys
import tempfile
import unicodedata
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gitlab_fixtures import (
    Client,
    MultiClient,
    _discussao,
    _folhas,
    _linha_cheia,
    _linha_do_detalhe,
    discussao_bruta,
    no_graphql,
    row,
)

import monitor_gitlab
import monitor_io
import monitor_report
import monitor_table


class ThreadSummaryTests(unittest.TestCase):
    def test_thread_summary_separa_os_tres_tipos(self):
        discussoes = [
            _discussao(resolvable=True, autores=["bruno"]),
            _discussao(resolvable=False, autores=["carla"]),
            _discussao(resolvable=False, autores=["dani"], system=True),
        ]
        resumo = monitor_report.thread_summary(discussoes)
        self.assertEqual(resumo.threads, 1)
        self.assertEqual(resumo.comments, 1)
        self.assertEqual(resumo.openers, ["bruno"])
        self.assertEqual(resumo.responders, ["carla"])

    def test_nota_de_sistema_nao_conta_como_participante(self):
        discussoes = [_discussao(resolvable=False, autores=["dani"], system=True)]
        resumo = monitor_report.thread_summary(discussoes)
        self.assertEqual(resumo.openers, [])
        self.assertEqual(resumo.responders, [])
        self.assertEqual(resumo.comments, 0)

    def test_quem_responde_thread_nao_vira_opener(self):
        discussoes = [_discussao(resolvable=True, autores=["bruno", "carla"])]
        resumo = monitor_report.thread_summary(discussoes)
        self.assertEqual(resumo.openers, ["bruno"])
        self.assertEqual(resumo.responders, ["carla"])
        self.assertEqual(resumo.open_threads,
                         [{"username": "bruno", "notes": 2, "replies": ["carla"]}])

    def test_nota_de_sistema_nao_conta_nota_de_thread_aberta(self):
        discussoes = [_discussao(resolvable=True, autores=["bruno", "dani"], system_em=[1])]
        self.assertEqual(monitor_report.thread_summary(discussoes).open_threads,
                         [{"username": "bruno", "notes": 1, "replies": []}])

    def test_thread_em_que_so_quem_abriu_escreveu_nao_tem_resposta(self):
        """Duas notas, uma pessoa só: a thread continua sem resposta. É o que
        separa "ninguém respondeu" de "tem mais de uma nota"."""
        discussoes = [_discussao(resolvable=True, autores=["bruno", "bruno"])]
        self.assertEqual(monitor_report.thread_summary(discussoes).open_threads,
                         [{"username": "bruno", "notes": 2, "replies": []}])

    def test_quem_responde_duas_vezes_aparece_uma(self):
        discussoes = [_discussao(resolvable=True, autores=["bruno", "carla", "carla", "dani"])]
        self.assertEqual(monitor_report.thread_summary(discussoes).open_threads,
                         [{"username": "bruno", "notes": 4, "replies": ["carla", "dani"]}])

    def test_thread_resolvida_nao_entra_em_open_threads(self):
        discussoes = [_discussao(resolvable=True, autores=["bruno"], resolved=True)]
        resumo = monitor_report.thread_summary(discussoes)
        self.assertEqual((resumo.threads, resumo.resolved), (1, 1))
        self.assertEqual(resumo.open_threads, [])

    def test_quem_abre_uma_thread_e_responde_outra_so_e_opener(self):
        discussoes = [_discussao(resolvable=True, autores=["bruno", "carla"]),
                      _discussao(resolvable=True, autores=["carla"])]
        resumo = monitor_report.thread_summary(discussoes)
        self.assertEqual(resumo.openers, ["bruno", "carla"])
        self.assertEqual(resumo.responders, [])

    def test_thread_so_do_proprio_autor_sai_dos_numeros_de_thread(self):
        discussoes = [_discussao(resolvable=True, autores=["ana"])]
        resumo = monitor_report.thread_summary(discussoes, skip_self_only="ana")
        self.assertEqual((resumo.threads, resumo.comments, resumo.open_threads),
                         (0, 0, []))
        self.assertEqual(resumo.responders, ["ana"])



    def test_nota_de_sistema_continua_no_snapshot(self):
        """Tirá-la do snapshot faria discussion_changes ver len(old) != len(new)
        na primeira coleta depois da mudança, e disparar evento falso."""
        no = no_graphql(discussoes=[discussao_bruta(system=True, autores=["dani"])])
        discussoes = monitor_gitlab.graphql_discussions(no)
        self.assertEqual(len(discussoes), 1)
        self.assertEqual(len(discussoes[0]["notes"]), 1)
        self.assertTrue(discussoes[0]["notes"][0]["system"])
        self.assertEqual(monitor_report.discussion_snapshot(discussoes[0])["notes_count"], 1)

    def test_report_row_nao_chama_de_envolvido_quem_so_mexeu_em_label(self):
        discussoes = [_discussao(resolvable=False, autores=["eu"], system=True)]
        linha = monitor_report.report_row(row(1), discussoes, me="eu")
        self.assertFalse(linha["involved"])
        self.assertEqual(linha["comments"], 0)

    def test_report_row_expoe_comentarios_e_participantes(self):
        discussoes = [_discussao(resolvable=True, autores=["bruno"]),
                      _discussao(resolvable=False, autores=["carla"])]
        linha = monitor_report.report_row(row(1), discussoes)
        self.assertEqual(linha["comments"], 1)
        self.assertEqual(linha["openers_names"], ["bruno", "carla"])


class ScanRateLimitedTests(unittest.TestCase):
    def test_scan_prefere_o_rate_limited_quando_todos_os_alvos_falham(self):
        # A espera só chega ao laço se a exceção levantada for a que a carrega.
        falhas = [RuntimeError("alvo um caiu"),
                  monitor_gitlab.RateLimited("rate limit", 120),
                  RuntimeError("alvo três caiu")]
        with patch.object(monitor_report, "scan_target", side_effect=falhas), \
             patch.object(monitor_report, "log"):
            with self.assertRaises(monitor_gitlab.RateLimited) as caso:
                monitor_report.scan(object(), ["a", "b", "c"])
        self.assertEqual(caso.exception.retry_after, 120)
        self.assertEqual(caso.exception.failed_targets, ["a", "b", "c"])


class ScanTests(unittest.TestCase):
    """Varredura dos alvos, eventos e o que eles carregam."""

    def test_scan_une_as_linhas_de_cada_alvo(self):
        client = MultiClient({"a%2Fum": [row(1)], "b%2Fdois": [row(2)]})
        current, events, rows, failed = monitor_report.scan(client, ["a%2Fum", "b%2Fdois"])
        self.assertEqual(sorted(current), ["a%2Fum", "b%2Fdois"])
        self.assertEqual(len(rows), 2)
        self.assertEqual(events, [])
        self.assertEqual(failed, [])

    def test_scan_compara_cada_alvo_com_o_proprio_anterior(self):
        # Um like a mais só no segundo alvo gera um evento, não dois.
        alvos = ["a%2Fum", "b%2Fdois"]
        antes = MultiClient({"a%2Fum": [row(1)], "b%2Fdois": [row(2)]})
        previous, _, _, _ = monitor_report.scan(antes, alvos)
        depois = MultiClient({"a%2Fum": [row(1)], "b%2Fdois": [row(2, likes=1)]})
        _, events, _, _ = monitor_report.scan(depois, alvos, previous)
        self.assertEqual([event["kind"] for event in events], ["likes"])

    def test_scan_mantem_os_outros_alvos_quando_um_falha(self):
        # O alvo que levanta RuntimeError não derruba o ciclo: as linhas do outro
        # continuam, e o alvo que falhou preserva o snapshot anterior.
        alvos = ["a%2Fum", "b%2Fdois"]
        previous, _, _, _ = monitor_report.scan(
            MultiClient({"a%2Fum": [row(1)], "b%2Fdois": [row(2)]}), alvos)
        client = MultiClient({"a%2Fum": [row(1)]}, failing={"b%2Fdois"})
        with patch.object(monitor_report, "log") as log:
            current, events, rows, failed = monitor_report.scan(client, alvos, previous)
        # Qual linha voltou importa: len(rows) == 1 também passaria com o alvo
        # errado respondendo.
        self.assertEqual([item["url"] for item in rows], [row(1)["web_url"]])
        self.assertEqual(events, [])
        self.assertEqual(current["b%2Fdois"], previous["b%2Fdois"])
        # A falha é do ciclo, não do alvo que respondeu: quem chama precisa
        # saber que a tabela saiu incompleta.
        self.assertEqual(failed, ["b%2Fdois"])
        log.assert_called_once()

    def test_scan_deixa_de_fora_o_alvo_que_falha_sem_anterior(self):
        client = MultiClient({"a%2Fum": [row(1)]}, failing={"b%2Fdois"})
        with patch.object(monitor_report, "log"):
            current, _, rows, failed = monitor_report.scan(client, ["a%2Fum", "b%2Fdois"])
        self.assertEqual(list(current), ["a%2Fum"])
        self.assertEqual([item["url"] for item in rows], [row(1)["web_url"]])
        self.assertEqual(failed, ["b%2Fdois"])

    def test_scan_um_mr_que_sai_dos_dois_alvos_gera_um_evento_left(self):
        alvos = ["a%2Fum", "groups/a"]
        previous, _, _, _ = monitor_report.scan(
            MultiClient({"a%2Fum": [row(1)], "groups/a": [row(1)]}), alvos)
        client = MultiClient({"a%2Fum": [], "groups/a": []})
        _, events, rows, _ = monitor_report.scan(client, alvos, previous)
        self.assertEqual(rows, [])
        self.assertEqual([event["kind"] for event in events], ["left"])

    def test_evento_de_likes_traz_os_facts_da_linha_do_mr(self):
        alvos = ["a%2Fum"]
        previous, _, _, _ = monitor_report.scan(MultiClient({"a%2Fum": [row(1)]}), alvos)
        client = MultiClient({"a%2Fum": [row(1, likes=3)]})
        _, events, rows, _ = monitor_report.scan(client, alvos, previous)
        self.assertEqual([event["kind"] for event in events], ["likes"])
        self.assertEqual(events[0]["facts"], monitor_report.serialize_row(rows[0])["facts"])
        self.assertEqual(events[0]["facts"]["likes"], 3)

    def test_eventos_do_mesmo_mr_partilham_os_mesmos_facts(self):
        alvos = ["a%2Fum"]
        previous, _, _, _ = monitor_report.scan(MultiClient({"a%2Fum": [row(1)]}), alvos)
        novo = row(1, likes=2, pipeline={"id": 9, "status": "failed"})
        _, events, _, _ = monitor_report.scan(MultiClient({"a%2Fum": [novo]}), alvos, previous)
        self.assertEqual([event["kind"] for event in events], ["likes", "pipeline"])
        self.assertEqual(events[0]["facts"], events[1]["facts"])
        self.assertEqual(events[1]["facts"]["pipeline"], "failed")

    def test_evento_de_mr_que_saiu_nao_traz_facts(self):
        # Sem linha na tabela não há o que serializar; o campo é opcional.
        alvos = ["a%2Fum"]
        previous, _, _, _ = monitor_report.scan(MultiClient({"a%2Fum": [row(1)]}), alvos)
        _, events, _, _ = monitor_report.scan(MultiClient({"a%2Fum": []}), alvos, previous)
        self.assertEqual([event["kind"] for event in events], ["left"])
        self.assertNotIn("facts", events[0])

    def test_count_snapshots_conta_os_mrs_e_nao_os_alvos(self):
        self.assertEqual(monitor_report.count_snapshots({"a": {"1": {}, "2": {}}, "b": {"1": {}}, "c": {}}), 3)

    def test_scan_levanta_quando_o_unico_alvo_falha(self):
        client = MultiClient({}, failing={"a%2Fum"})
        with self.assertRaisesRegex(RuntimeError, "HTTP 500"):
            monitor_report.scan(client, ["a%2Fum"])

    def test_scan_levanta_quando_todos_os_alvos_falham(self):
        client = MultiClient({}, failing={"a%2Fum", "b%2Fdois"})
        with self.assertRaises(RuntimeError):
            monitor_report.scan(client, ["a%2Fum", "b%2Fdois"])

    def test_scan_sem_alvos_nao_e_erro(self):
        self.assertEqual(monitor_report.scan(MultiClient({}), []), ({}, [], [], []))

    def test_scan_nao_duplica_mr_presente_em_dois_alvos(self):
        # O mesmo MR visto pelo projeto e pelo grupo que o contém: uma linha só,
        # identificada pela URL, e um evento só.
        alvos = ["a%2Fum", "groups/a"]
        previous, _, _, _ = monitor_report.scan(
            MultiClient({"a%2Fum": [row(1)], "groups/a": [row(1)]}), alvos)
        client = MultiClient({"a%2Fum": [row(1, likes=1)], "groups/a": [row(1, likes=1)]})
        _, events, rows, _ = monitor_report.scan(client, alvos, previous)
        self.assertEqual(len(rows), 1)
        self.assertEqual([event["kind"] for event in events], ["likes"])

    def test_initial_and_unchanged_are_quiet(self):
        client = Client([row(1)], [row(1)])
        baseline, events = monitor_report.collect(client, ["1"], None)
        self.assertEqual(events, [])
        self.assertEqual(monitor_report.collect(client, ["1"], baseline), (baseline, []))

    def test_same_total_still_detects_entry_and_exit(self):
        previous = {"1": {"1": monitor_report.snapshot(row(1), [])}}
        current, events = monitor_report.collect(Client([row(2)], [row(1, "merged"), row(2)]), ["1"], previous)
        self.assertEqual(len(current["1"]), len(previous["1"]))
        self.assertIn("MERGED", events[0]["text"])
        self.assertIn("NEW MR OPENED", events[1]["text"])

    def test_likes_and_pipeline_status_or_identity(self):
        old = row(1, likes=2, pipeline={"id": 10, "status": "running"})
        previous = {"1": {"1": monitor_report.snapshot(old, [])}}
        for pipeline in ({"id": 10, "status": "failed"}, {"id": 11, "status": "running"}, None):
            with self.subTest(pipeline=pipeline):
                new = row(1, likes=1, pipeline=pipeline)
                _, events = monitor_report.collect(Client([new], [new]), ["1"], previous)
                self.assertEqual(len(events), 2)
                self.assertIn("LIKES 2 → 1", events[0]["text"])
                self.assertIn("PIPELINE", events[1]["text"])

    def test_failed_detail_preserves_baseline(self):
        previous = {"1": {"1": monitor_report.snapshot(row(1), [])}}
        original = copy.deepcopy(previous)
        client = Client([], [])
        with patch.object(client, "detail", side_effect=RuntimeError("HTTP 403")):
            with self.assertRaises(RuntimeError):
                monitor_report.collect(client, ["1"], previous)
        self.assertEqual(previous, original)

    def test_race_between_listing_and_a_later_close_self_corrects_next_cycle(self):
        # scan() confia no "opened" que a própria listagem já filtrou, em vez
        # de checar o estado de novo por MR (isso custava 1 detail a mais por
        # MR a cada ciclo). Uma mudança entre a listagem e o fim do ciclo,
        # rara e de milissegundos, aparece com um ciclo de atraso: a listagem
        # seguinte já não traz mais o MR, e o loop de saída confirma o estado.
        previous = {"1": {"1": monitor_report.snapshot(row(1), [])}}
        client = Client([row(1)], [row(1, "closed")])
        current, events = monitor_report.collect(client, ["1"], previous)
        self.assertEqual(current, previous)
        self.assertEqual(events, [])
        client.rows = {}
        current, events = monitor_report.collect(client, ["1"], current)
        self.assertEqual(current, {"1": {}})
        self.assertIn("CLOSED", events[0]["text"])

    def test_pagination_gap_self_heals_via_the_exit_check(self):
        # Um MR que a listagem desta passagem não trouxe (paginação, latência)
        # ainda é confirmado individualmente antes de contar como saída.
        previous = {"1": {"1": monitor_report.snapshot(row(1), [])}}
        current, events = monitor_report.collect(Client([], [row(1)]), ["1"], previous)
        self.assertEqual(current, previous)
        self.assertEqual(events, [])

    def test_evento_diz_que_tipo_de_mudanca_foi(self):
        # O painel filtra por tipo: "LIKES 1 → 2" como texto solto não serve.
        previous = {"1": {"1": monitor_report.snapshot(row(1, likes=1), [])}}
        novo = row(1, likes=2)
        _, events = monitor_report.collect(Client([novo], [novo]), ["1"], previous)
        self.assertEqual([item["kind"] for item in events], ["likes"])
        self.assertEqual(events[0]["likes"], 2)
        self.assertIn("LIKES 1 → 2", events[0]["text"])

    def test_evento_carrega_os_campos_do_mr(self):
        previous = {"1": {"1": monitor_report.snapshot(row(1, author="bia"), [], mine=True)}}
        novo = dict(row(1, author="bia", pipeline={"id": 9, "status": "failed"}),
                    title="Draft: MR 1")
        _, events = monitor_report.collect(Client([novo], [novo]), ["1"], previous)
        evento = events[0]
        self.assertEqual(evento["kind"], "pipeline")
        self.assertEqual((evento["mr"], evento["title"], evento["author"]),
                         ("1", "Draft: MR 1", "bia"))
        self.assertEqual(evento["url"], "https://gitlab.example/g/p/-/merge_requests/1")
        self.assertTrue(evento["draft"])

    def test_cada_tipo_de_mudanca_tem_o_seu_kind(self):
        previous = {"1": {"1": monitor_report.snapshot(row(1), []),
                          "2": monitor_report.snapshot(row(2, author="caio"), [], mine=True)}}
        novo = row(1, likes=1, pipeline={"id": 3, "status": "running"})
        client = Client([novo, row(3)], [novo, row(2, "merged"), row(3)])
        _, events = monitor_report.collect(client, ["1"], previous)
        self.assertEqual(sorted(item["kind"] for item in events), ["left", "likes", "opened", "pipeline"])
        # O MR que saiu da lista ainda diz de quem era e se era meu.
        saiu = next(item for item in events if item["kind"] == "left")
        self.assertEqual((saiu["author"], saiu["mine"]), ("caio", True))

    def test_mudanca_de_threads_vira_kind_threads(self):
        discussao = {"id": "d1", "notes": [{"resolvable": True, "resolved": False}]}
        previous = {"1": {"1": monitor_report.snapshot(row(1), [discussao])}}
        _, events = monitor_report.collect(Client([row(1)], [row(1)]), ["1"], previous)
        self.assertEqual([item["kind"] for item in events], ["threads"])
        self.assertIn("DISCUSSIONS 1 → 0", events[0]["text"])

    def test_events_are_one_item_per_line(self):
        changed = row(1, likes=2, pipeline={"id": 9, "status": "success"})
        client = Client([changed], [changed])
        _, events = monitor_report.collect(client, ["1"], {"1": {"1": monitor_report.snapshot(row(1), [])}})
        self.assertEqual(len(events), 2)
        for event in events:
            identification, change, url = event["text"].splitlines()
            self.assertEqual(identification, "!1 — MR 1")
            self.assertTrue(change)
            self.assertEqual(url, "https://gitlab.example/g/p/-/merge_requests/1")

    def test_no_event_for_a_snapshot_written_before_the_field_existed(self):
        first = row(1, reviewers=[("ana.lima", "unreviewed")])
        previous, _, _, _ = monitor_report.scan(Client([first], [first], me="ana.lima"), ["1"])
        del previous["1"]["1"]["reviewing"]
        events = monitor_report.scan(Client([first], [first], me="ana.lima"), ["1"], previous)[1]
        self.assertEqual(events, [])

    def test_detail_fallback_carries_my_review_state_forward(self):
        involved = row(1, reviewers=[("ana.lima", "unreviewed")])
        previous, _, _, _ = monitor_report.scan(Client([involved], [involved], me="ana.lima"), ["1"])
        # MR some da listagem mas segue aberto no REST: nada mudou para mim.
        current, events, _, _ = monitor_report.scan(Client([], [involved], me="ana.lima"), ["1"], previous)
        self.assertTrue(current["1"]["1"]["reviewing"])
        self.assertEqual(events, [])
        # E sem o campo no histórico, o REST também não inventa um.
        del previous["1"]["1"]["reviewing"]
        current, events, _, _ = monitor_report.scan(Client([], [involved], me="ana.lima"), ["1"], previous)
        self.assertNotIn("reviewing", current["1"]["1"])
        self.assertEqual(events, [])

    def test_web_mode_still_logs_the_events_in_the_terminal(self):
        with patch.object(monitor_report, "notify") as notify, patch.object(monitor_report, "log") as log:
            monitor_report.announce([{"kind": "left", "text": "!1 — um\nMESCLADO\nhttps://gitlab.example/1"}],
                             notifications=False)
        log.assert_called_once()
        self.assertIn("MESCLADO", log.call_args.args[0])
        notify.assert_not_called()


class RelatorioDoDominioTests(unittest.TestCase):
    """Linhas, tons, detalhe e eventos como o domínio os monta."""

    def test_project_label_falls_back_to_the_repository_name(self):
        self.assertEqual(monitor_report.project_label("https://g.example/a/b/outro-repo/-/merge_requests/1"),
                         "outro-repo")

    def test_pipeline_status_covers_absent_and_unknown_states(self):
        self.assertEqual(monitor_report.pipeline_status(None), "— sem pipeline")
        self.assertEqual(monitor_report.pipeline_status({"id": 1, "status": "success"}),
                         "\N{WHITE HEAVY CHECK MARK} sucesso")
        self.assertEqual(monitor_report.pipeline_status({"id": 1, "status": "failed"}),
                         "\N{CROSS MARK} falhou")
        # Estado novo do GitLab aparece como veio, em vez de sumir da tabela.
        self.assertEqual(monitor_report.pipeline_status({"id": 1, "status": "inedito"}),
                         "\N{BULLET} inedito")

    def test_every_pipeline_emoji_has_unambiguous_width(self):
        # Emoji de largura ambígua desalinha a tabela em boa parte dos
        # terminais; esta regra vale para qualquer estado acrescentado depois.
        for status, label in monitor_report.PIPELINE_STATUS.items():
            with self.subTest(status=status):
                emoji = label.split(" ")[0]
                self.assertTrue(all(unicodedata.east_asian_width(c) in "WF" for c in emoji), emoji)
                self.assertEqual(monitor_table.text_width(emoji), 2)

    def test_details_traz_as_quatro_secoes_com_valores_crus(self):
        detalhe = monitor_report.serialize_row(_linha_cheia())["details"]
        self.assertEqual(sorted(detalhe), ["conversation", "involvement", "review", "state"])
        self.assertEqual(detalhe["review"]["reviewers"],
                         [{"username": "bruno.costa", "state": "requested_changes"}])
        self.assertEqual(detalhe["review"]["assignees"], ["ana.lima"])
        self.assertEqual(detalhe["review"]["repository"], "g/poc-sdd-backend")
        self.assertEqual(detalhe["conversation"]["comments"], 4)
        self.assertEqual(detalhe["conversation"]["threads"], 2)
        self.assertEqual(detalhe["conversation"]["resolved"], 1)
        self.assertEqual(detalhe["conversation"]["openThreads"],
                         [{"username": "bruno.costa", "notes": 2, "replies": ["ana.lima"]}])
        self.assertEqual(detalhe["involvement"], {
            "likers": ["bruno.costa", "carla.dias"],
            "reactions": [{"name": "heart", "users": ["dani.reis"]}],
            "openers": ["bruno.costa", "carla.dias"],
            "responders": ["ana.lima", "dani.reis"]})
        estado = detalhe["state"]
        self.assertEqual(estado["pipelineStatus"], "failed")
        self.assertEqual(estado["pipelineUrl"], "https://gitlab.example/g/p/-/pipelines/1")
        self.assertIs(estado["mergeable"], False)
        self.assertIs(estado["conflicts"], True)
        self.assertIs(estado["draft"], True)
        self.assertGreater(estado["ageHours"], 0)

    def test_details_so_tem_valor_cru(self):
        """O texto nasce no catálogo: toda folha de details é número, booleano,
        nulo ou identificador cru (username, status, nome de reação)."""
        for secao in monitor_report.serialize_row(_linha_cheia())["details"].values():
            for valor in _folhas(secao):
                self.assertIsInstance(valor, (int, bool, str, type(None)))
                if isinstance(valor, str):
                    self.assertNotIn(" ", valor.strip())

    def test_secao_vazia_nao_e_emitida(self):
        detalhe = monitor_report.serialize_row(
            monitor_report.report_row(_linha_do_detalhe(likers=["ana.lima"]), []))["details"]
        self.assertNotIn("conversation", detalhe)
        self.assertEqual(sorted(detalhe), ["involvement", "review"])

    def test_dados_fica_so_com_o_repositorio_quando_nao_ha_ninguem(self):
        """A seção virou "Dados": o repositório é dela e existe sempre, então
        ela não é podada por falta de responsável ou de revisor."""
        detalhe = monitor_report.serialize_row(
            monitor_report.report_row(_linha_do_detalhe(likers=["ana.lima"]), []))["details"]
        self.assertEqual(detalhe["review"], {"repository": "g/poc-sdd-backend",
                                             "assignees": [], "reviewers": []})

    def test_linha_sem_nada_traz_so_os_dados(self):
        linha = monitor_report.serialize_row(monitor_report.report_row(_linha_do_detalhe(), []))
        self.assertEqual(sorted(linha["details"]), ["review"])

    def test_estado_sem_pipeline_nao_traz_link(self):
        linha = monitor_report.report_row(_linha_do_detalhe(mergeable=True), [])
        estado = monitor_report.serialize_row(linha)["details"]["state"]
        self.assertIsNone(estado["pipelineUrl"])
        self.assertIsNone(estado["pipelineStatus"])

    def test_autora_aparece_no_detalhe_mas_nao_na_coluna_participantes(self):
        """De propósito: Participantes pergunta "alguém de fora olhou?" e tira
        a autora; o detalhe pergunta "quem está na conversa?" e a mantém, como
        openThreads também faz."""
        linha = _linha_cheia()
        self.assertEqual(linha["openers_names"], ["bruno.costa", "carla.dias", "dani.reis"])
        self.assertNotIn("ana.lima", linha["openers_names"])
        detalhe = monitor_report.serialize_row(linha)["details"]
        self.assertIn("ana.lima", detalhe["involvement"]["responders"])

    def test_mergeavel_sozinho_mantem_a_secao_de_estado(self):
        linha = monitor_report.report_row(_linha_do_detalhe(mergeable=True), [])
        self.assertIs(monitor_report.serialize_row(linha)["details"]["state"]["mergeable"], True)

    def test_nao_mergeavel_sozinho_mantem_a_secao_de_estado(self):
        linha = monitor_report.report_row(_linha_do_detalhe(mergeable=False), [])
        self.assertIs(monitor_report.serialize_row(linha)["details"]["state"]["mergeable"], False)

    def test_details_nao_vira_fato_de_regra(self):
        facts = monitor_report.serialize_row(_linha_cheia())["facts"]
        for chave in ("comments", "reactions", "openThreads", "details"):
            self.assertNotIn(chave, facts)

    def test_tone_follows_the_pipeline_status_semantics(self):
        cases = (("failed", "danger"), ("success", "success"),
                 ("running", "info"), ("pending", "warning"))
        for status, expected in cases:
            with self.subTest(status=status):
                row = monitor_report.report_row(
                    {"iid": 1, "state": "opened", "upvotes": 0, "title": "t",
                     "created_at": "2026-10-19T10:00:00Z", "author": {"username": "ana.lima"},
                     "head_pipeline": {"id": 1, "status": status},
                     "web_url": "https://gitlab.example/g/poc-sdd-backend/-/merge_requests/1"}, [])
                self.assertEqual(
                    monitor_report.serialize_row(row)["cells"]["pipeline"]["tone"], expected)
        # Estado sem tom definido cai no badge neutro.
        neutral = monitor_report.report_row(
            {"iid": 1, "state": "opened", "upvotes": 0, "title": "t",
             "created_at": "2026-10-19T10:00:00Z", "author": {"username": "ana.lima"},
             "head_pipeline": {"id": 1, "status": "manual"},
             "web_url": "https://gitlab.example/g/poc-sdd-backend/-/merge_requests/1"}, [])
        self.assertIsNone(neutral["pipeline_tone"])

    def test_threads_tone_follows_resolution(self):
        def notes(resolved):
            return [{"id": 1, "notes": [{"resolvable": True, "resolved": resolved,
                                         "author": {"username": "ana.lima"}}]}]
        base = {"iid": 1, "state": "opened", "upvotes": 0, "title": "t",
                "created_at": "2026-10-19T10:00:00Z", "author": {"username": "ana.lima"},
                "head_pipeline": None,
                "web_url": "https://gitlab.example/g/poc-sdd-backend/-/merge_requests/1"}
        self.assertEqual(monitor_report.report_row(base, notes(True))["threads_tone"], "success")
        self.assertEqual(monitor_report.report_row(base, notes(False))["threads_tone"], "warning")
        self.assertIsNone(monitor_report.report_row(base, [])["threads_tone"])

    def test_review_column_follows_openers_and_lists_people(self):
        keys = [column.key for column in monitor_report.REPORT_COLUMNS]
        self.assertEqual(keys[keys.index("openers") + 1], "review")
        column = monitor_report.REPORT_COLUMNS[keys.index("review")]
        self.assertEqual((column.label, column.width, column.cell, column.weight),
                         ("Revisão", 24, "people", 16))

    def test_likes_get_a_highlight_from_two_upvotes_on(self):
        def tone(likes):
            return monitor_report.report_row(
                {"iid": 1, "state": "opened", "upvotes": likes, "title": "t",
                 "created_at": "2026-10-19T10:00:00Z", "author": {"username": "ana.lima"},
                 "head_pipeline": None,
                 "web_url": "https://gitlab.example/g/poc-sdd-backend/-/merge_requests/1"}, [])
        self.assertIsNone(tone(0)["likes_tone"])
        self.assertIsNone(tone(monitor_report.LIKES_HIGHLIGHT - 1)["likes_tone"])
        self.assertEqual(tone(monitor_report.LIKES_HIGHLIGHT)["likes_tone"], "strong")
        self.assertEqual(tone(monitor_report.LIKES_HIGHLIGHT + 5)["likes_tone"], "strong")
        self.assertEqual(monitor_report.serialize_row(tone(2))["cells"]["likes"]["tone"], "strong")
        self.assertIsNone(monitor_report.serialize_row(tone(1))["cells"]["likes"]["tone"])

    def test_likers_are_listed_in_the_serialized_likes_field(self):
        base = {"iid": 1, "state": "opened", "upvotes": 2, "title": "t",
                "created_at": "2026-10-19T10:00:00Z", "author": {"username": "ana.lima"},
                "head_pipeline": None,
                "web_url": "https://gitlab.example/g/poc-sdd-backend/-/merge_requests/1"}
        com_likers = monitor_report.report_row(dict(base, likers=["bia.sa", "cris.me"]), [])
        self.assertEqual(monitor_report.serialize_row(com_likers)["cells"]["likes"]["likers"],
                         ["bia.sa", "cris.me"])
        sem_likers = monitor_report.report_row(base, [])
        self.assertEqual(monitor_report.serialize_row(sem_likers)["cells"]["likes"]["likers"], [])

    def test_mergeable_and_conflicts_columns_show_badges_with_tones(self):
        base = {"iid": 1, "state": "opened", "upvotes": 0, "title": "t",
                "created_at": "2026-10-19T10:00:00Z", "author": {"username": "ana.lima"},
                "head_pipeline": None,
                "web_url": "https://gitlab.example/g/poc-sdd-backend/-/merge_requests/1"}
        bloqueado = monitor_report.report_row(dict(base, mergeable=False, conflicts=True), [])
        self.assertIn("bloqueado", bloqueado["mergeable"])
        self.assertEqual(bloqueado["mergeable_tone"], "danger")
        self.assertIn("conflito", bloqueado["conflicts"])
        self.assertEqual(bloqueado["conflicts_tone"], "danger")
        livre = monitor_report.report_row(dict(base, mergeable=True, conflicts=False), [])
        self.assertIn("mergeável", livre["mergeable"])
        # Mesmo tom do pipeline "success": mesclável é o estado bom.
        self.assertEqual(livre["mergeable_tone"], "success")
        self.assertIn("sem conflito", livre["conflicts"])
        self.assertIsNone(livre["conflicts_tone"])
        desconhecido = monitor_report.report_row(base, [])
        self.assertEqual(desconhecido["mergeable"], monitor_report.UNKNOWN_LABEL)
        self.assertEqual(desconhecido["conflicts"], monitor_report.UNKNOWN_LABEL)
        payload = monitor_report.serialize_row(bloqueado)["cells"]
        self.assertEqual(payload["mergeable"]["tone"], "danger")
        self.assertEqual(payload["conflicts"]["tone"], "danger")
        # No painel o selo já diz o estado pela cor: o glifo da tabela do
        # terminal não vai junto, senão seria ícone escrito como texto.
        self.assertEqual(payload["mergeable"]["label"], "bloqueado")
        self.assertEqual(payload["conflicts"]["label"], "conflito")

    def test_discussion_changes_devolve_chave_e_valores(self):
        antes = {"a": {"notes_count": 1, "resolved": False}, "b": {"notes_count": 1, "resolved": True},
                 "c": {"notes_count": 1, "resolved": False}}
        depois = {"a": {"notes_count": 1, "resolved": True}, "b": {"notes_count": 1, "resolved": False},
                  "c": {"notes_count": 2, "resolved": False}, "d": {"notes_count": 1, "resolved": False}}
        self.assertEqual(monitor_report.discussion_changes(antes, depois), [
            ("event.discussions", {"before": 3, "after": 4}),
            ("event.threads-resolved", {"count": 1}),
            ("event.threads-reopened", {"count": 1}),
            ("event.threads-replied", {"count": 1})])

    def test_evento_sem_chave_cai_no_text(self):
        # Histórico e dublês antigos: sem `key` não há o que traduzir.
        self.assertEqual(monitor_report.event_line({"kind": "left", "text": "A\nB\nC"}, "pt"), "A\nB\nC")


class ReferenciaTests(unittest.TestCase):
    """O histórico em disco: o caminho de cada conjunto de alvos e a leitura recusada."""

    BASE = "https://gitlab.example/api/v4"

    def setUp(self):
        pasta = tempfile.TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        self.raiz = Path(pasta.name)
        remendo = patch.object(monitor_report, "ROOT", self.raiz)
        remendo.start()
        self.addCleanup(remendo.stop)

    def referencia(self, alvos, conteudo):
        caminho = monitor_report.panel_history_path(self.BASE, alvos)
        monitor_io.save(caminho, {"version": 3, "checked_at": "2026-12-02T10:00:00",
                                  "targets": conteudo})
        return caminho

    def test_prefixo_separa_o_painel_do_monitor(self):
        caminho = monitor_report.panel_history_path(self.BASE, ["a", "b"])
        self.assertTrue(caminho.name.startswith("panel-"))

    def test_a_chave_nao_depende_da_ordem_dos_alvos(self):
        self.assertEqual(monitor_report.panel_history_path(self.BASE, ["a", "b"]),
                         monitor_report.panel_history_path(self.BASE, ["b", "a"]))

    def test_alvos_diferentes_dao_arquivos_diferentes(self):
        self.assertNotEqual(monitor_report.panel_history_path(self.BASE, ["a"]),
                            monitor_report.panel_history_path(self.BASE, ["b"]))

    def test_referencia_valida_volta_inteira(self):
        caminho = self.referencia(["a"], {"a": {"7": {"likes": 2}}})
        self.assertEqual(monitor_report.load_reference(caminho), {"a": {"7": {"likes": 2}}})

    def test_arquivo_ausente_volta_none(self):
        self.assertIsNone(monitor_report.load_reference(self.raiz / "nao-existe.json"))

    def test_json_quebrado_volta_none_sem_levantar(self):
        caminho = self.raiz / "quebrado.json"
        caminho.write_text("{", encoding="utf-8")
        with patch.object(monitor_report, "log"):
            self.assertIsNone(monitor_report.load_reference(caminho))

    def test_versao_antiga_volta_none_e_registra(self):
        caminho = self.raiz / "velho.json"
        monitor_io.save(caminho, {"version": 2, "targets": {}})
        with patch.object(monitor_report, "log") as registro:
            self.assertIsNone(monitor_report.load_reference(caminho))
        self.assertTrue(registro.called)

    def test_referencia_com_chave_fora_do_formato_e_recusada(self):
        # Um arquivo editado à mão, ou de uma versão futura, não pode derrubar
        # a thread do painel: load_reference recusa e a referência recomeça.
        caminho = self.raiz / "estranho.json"
        monitor_io.save(caminho, {"version": 3, "targets": {"g%2Fp": {"abc": {}}}})
        with patch.object(monitor_report, "log"):
            self.assertIsNone(monitor_report.load_reference(caminho))

    def test_referencia_com_alvo_que_nao_e_dicionario_e_recusada(self):
        caminho = self.raiz / "lista.json"
        monitor_io.save(caminho, {"version": 3, "targets": {"g%2Fp": ["1"]}})
        with patch.object(monitor_report, "log"):
            self.assertIsNone(monitor_report.load_reference(caminho))

    def test_referencia_valida_continua_passando(self):
        caminho = self.raiz / "boa.json"
        monitor_io.save(caminho, {"version": 3, "targets": {"g%2Fp": {"7": {"likes": 1}}}})
        self.assertEqual(monitor_report.load_reference(caminho), {"g%2Fp": {"7": {"likes": 1}}})
