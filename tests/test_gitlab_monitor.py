"""Na pasta do monitor: python3 -B -m unittest discover -s tests."""

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import unittest
from contextlib import redirect_stdout
from datetime import datetime
from io import StringIO
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gitlab_fixtures import (
    LOGGING,
    REPORTING,
    Client,
    IsolatedRoot,
    MultiClient,
    RecordingClient,
    RowSamples,
    graphql_response,
    listing_mock,
    merge_request,
    patch_in,
    rest_row_to_graphql_node,
    row,
    thread_notes,
)

import gitlab_monitor as monitor
import monitor_gitlab
import monitor_io
import monitor_panel
import monitor_preferences
import monitor_report
import monitor_table
import monitor_web


def setUpModule():
    # Nenhum teste lê (nem põe de lado) o user-data/preferences.json de quem roda.
    global _prefs_dir, _prefs_patch
    _prefs_dir = tempfile.mkdtemp()
    _prefs_patch = patch.object(monitor_preferences, "PREFERENCES_FILE", Path(_prefs_dir) / "preferences.json")
    _prefs_patch.start()


def tearDownModule():
    _prefs_patch.stop()
    shutil.rmtree(_prefs_dir, True)


class MonitorTests(unittest.TestCase):
    def test_relocated_script_reads_own_env_from_another_working_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            folder = parent / "gitlab-monitor"
            folder.mkdir()
            script = folder / "gitlab_monitor.py"
            script.write_text(Path(monitor.__file__).read_text(encoding="utf-8"), encoding="utf-8")
            # O ROOT nasce em monitor_io: os módulos irmãos viajam com o script.
            for sibling in Path(monitor.__file__).parent.glob("monitor_*.py"):
                (folder / sibling.name).write_text(sibling.read_text(encoding="utf-8"), encoding="utf-8")
            (folder / ".env").write_text(
                "GITLAB_API_URL=https://gitlab.example\nGITLAB_TOKEN=fake-local-token\n", encoding="utf-8")
            # O arquivo da pasta pai não deve substituir a configuração própria.
            (parent / ".env").write_text("GITLAB_API_URL=invalid\n", encoding="utf-8")
            elsewhere = parent / "elsewhere"
            elsewhere.mkdir()
            spec = importlib.util.spec_from_file_location("relocated_monitor", script)
            relocated = importlib.util.module_from_spec(spec)
            original_cwd = Path.cwd()
            # Os irmãos já importados (da raiz do repositório) não podem ser
            # reaproveitados: o `import` do script movido tem de achar os da pasta dele.
            with patch.dict(sys.modules), patch.object(sys, "path", [str(folder), *sys.path]):
                for name in [name for name in sys.modules if name.startswith("monitor_")]:
                    del sys.modules[name]
                spec.loader.exec_module(relocated)
                try:
                    os.chdir(elsewhere)
                    argv = [str(script), "g/p", "--once", "--no-notify", "--keep-history", "true"]
                    with patch.object(relocated.sys, "argv", argv), \
                         patch.object(relocated, "GitLab") as gitlab, \
                         patch.object(relocated, "collect", return_value=({}, [])), \
                         patch.object(relocated, "log"):
                        self.assertEqual(relocated.main(), 0)
                        gitlab.assert_called_once_with("https://gitlab.example/api/v4", "fake-local-token")
                finally:
                    os.chdir(original_cwd)
            self.assertEqual(relocated.ROOT, folder.resolve())
            self.assertEqual(len(list((folder / "gitlab-history").glob("*.json"))), 1)
            self.assertFalse((parent / "gitlab-history").exists())

    def run_once_in(self, folder):
        """Roda `main --once --keep-history true` com ROOT em `folder`, sem rede.
        Devolve (código de saída, mensagens de log)."""
        (folder / ".env").write_text(
            "GITLAB_API_URL=https://gitlab.example\nGITLAB_TOKEN=fake-local-token\n", encoding="utf-8")
        with patch_in("ROOT", REPORTING, folder), \
             patch.object(monitor.sys, "argv", ["gitlab_monitor.py", "a/um", "--once", "--no-notify",
                                                "--keep-history", "true"]), \
             patch.object(monitor, "GitLab"), patch_in("log", LOGGING) as log, \
             patch.object(monitor, "collect", return_value=({"a%2Fum": {"1": {}}}, [])):
            code = monitor.main()
        return code, [call.args[0] for call in log.call_args_list]

    def test_historico_grava_a_versao_3_por_alvo(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            self.assertEqual(self.run_once_in(folder)[0], 0)
            (path,) = (folder / "gitlab-history").glob("*.json")
            stored = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(stored["version"], 3)
            self.assertEqual(list(stored["targets"]), ["a%2Fum"])
            self.assertNotIn("mrs", stored)

    def test_historico_da_versao_2_e_recusado_com_instrucao(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            self.run_once_in(folder)
            (path,) = (folder / "gitlab-history").glob("*.json")
            antigo = json.dumps({"version": 2, "checked_at": "x", "mrs": {"a%2Fum": {"1": {}}}})
            path.write_text(antigo, encoding="utf-8")
            code, messages = self.run_once_in(folder)
            self.assertEqual(code, 1)
            # Recusado, nunca sobrescrito.
            self.assertEqual(path.read_text(encoding="utf-8"), antigo)
            # A instrução específica chega a quem roda, em vez de virar a
            # mensagem genérica do except de topo.
            self.assertTrue(any("Incompatible state file from an earlier version" in message
                                and "move it aside" in message for message in messages))

    ENV_SEM_ALVO = ("GITLAB_API_URL=https://gitlab.example\nGITLAB_TOKEN=fake\n"
                    "PROJECT=g/env-proj\nINTERVAL=3\n")

    def run_web(self, extra, preferences):
        """Roda `main` em modo web, capturando o que chegaria ao servidor."""
        captured = {}
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / ".env").write_text(self.ENV_SEM_ALVO, encoding="utf-8")
            with patch_in("ROOT", REPORTING, Path(directory)), \
                 patch.object(monitor.sys, "argv", ["monitor", "--mode", "web", *extra]), \
                 patch.object(monitor, "GitLab"), patch_in("log", LOGGING), \
                 patch.object(monitor, "load_preferences",
                              return_value={"version": 1, "preferences": preferences}), \
                 patch.object(monitor, "serve_panel",
                              side_effect=lambda client, targets, interval, port, base="":
                              captured.update(targets=targets, interval=interval)):
                self.assertEqual(monitor.main(), 0)
        return captured

    def test_env_defaults_nao_existe_mais(self):
        self.assertFalse(hasattr(monitor, "env_defaults"))

    def test_modo_terminal_sem_alvo_sugere_o_modo_web(self):
        # Quem atualiza vinha do .env, em que PROJECT bastava: a saída precisa
        # dizer as duas formas de seguir.
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / ".env").write_text(self.ENV_SEM_ALVO, encoding="utf-8")
            stderr = StringIO()
            with patch_in("ROOT", REPORTING, Path(directory)), \
                 patch.object(monitor.sys, "argv", ["monitor", "--mode", "monitorar"]), \
                 patch.object(monitor, "GitLab"), patch_in("log", LOGGING), \
                 patch.object(monitor.sys, "stderr", stderr):
                with self.assertRaises(SystemExit):
                    monitor.main()
            self.assertIn("--mode web", stderr.getvalue())

    def test_modo_terminal_sem_alvo_e_erro_e_ignora_o_env(self):
        # PROJECT e INTERVAL no .env não valem mais: sem posicional, é erro.
        for mode in ("monitorar", "relatorio", "painel"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory:
                (Path(directory) / ".env").write_text(self.ENV_SEM_ALVO, encoding="utf-8")
                stderr = StringIO()
                with patch_in("ROOT", REPORTING, Path(directory)), \
                     patch.object(monitor.sys, "argv", ["monitor", "--mode", mode]), \
                     patch.object(monitor, "GitLab") as gitlab, patch_in("log", LOGGING), \
                     patch.object(monitor, "collect", return_value=({}, [])), \
                     patch.object(monitor, "scan", return_value=({}, [], [], [])), \
                     patch.object(monitor, "report", return_value=([], [])), \
                     patch.object(monitor.time, "sleep", side_effect=KeyboardInterrupt), \
                     patch("builtins.print"), patch.object(monitor.sys, "stderr", stderr):
                    with self.assertRaises(SystemExit) as raised:
                        monitor.main()
                self.assertEqual(raised.exception.code, 2)
                self.assertNotIn("PROJECT", stderr.getvalue())
                self.assertNotIn("INTERVAL", stderr.getvalue())
                gitlab.assert_not_called()

    def test_modo_terminal_sem_interval_usa_o_padrao_e_ignora_o_env(self):
        for extra, interval in (([], 15), (["--interval", "7"], 7)):
            with self.subTest(extra=extra), tempfile.TemporaryDirectory() as directory:
                (Path(directory) / ".env").write_text(self.ENV_SEM_ALVO, encoding="utf-8")
                logs = []
                with patch_in("ROOT", REPORTING, Path(directory)), \
                     patch.object(monitor.sys, "argv", ["monitor", "g/cli", *extra, "--once", "--no-notify"]), \
                     patch.object(monitor, "GitLab"), patch.object(monitor, "collect", return_value=({}, [])), \
                     patch_in("log", LOGGING, side_effect=logs.append):
                    self.assertEqual(monitor.main(), 0)
                self.assertIn(f"Monitorando g/cli a cada {interval:g} min", logs[0])

    def test_modo_web_sem_posicional_usa_as_preferencias(self):
        captured = self.run_web([], {"monitoredProjects": ["g%2Fp"], "interval": 4})
        self.assertEqual(captured["targets"], ["g%2Fp"])
        self.assertEqual(captured["interval"], 4)

    def test_modo_web_sem_posicional_e_sem_preferencia_abre_vazio(self):
        captured = self.run_web([], {})
        self.assertEqual(captured["targets"], [])
        self.assertEqual(captured["interval"], 15)

    def test_modo_web_posicional_vence_o_arquivo(self):
        prefs = {"monitoredProjects": ["g%2Fp"], "interval": 4}
        captured = self.run_web(["g/cli"], prefs)
        self.assertEqual(captured["targets"], ["g%2Fcli"])
        self.assertEqual(captured["interval"], 4)
        captured = self.run_web(["g/cli", "--interval", "9"], prefs)
        self.assertEqual(captured["interval"], 9)


    def test_data_entrega_os_facts_do_evento_sem_o_id_interno(self):
        alvos = ["a%2Fum"]
        previous, _, _, _ = monitor_report.scan(MultiClient({"a%2Fum": [row(1)]}), alvos)
        _, events, _, _ = monitor_report.scan(MultiClient({"a%2Fum": [row(1, likes=1)]}), alvos, previous)
        estado = monitor_panel.panel_state(["a%2Fum"], 15)
        estado["updated"] = datetime.now().astimezone()
        estado["sequence"] = 1
        estado["events"] = [{"id": 1, **events[0]}]
        evento = monitor_panel.panel_snapshot(estado, 0)["events"][0]
        self.assertNotIn("id", evento)
        self.assertEqual(evento["facts"], events[0]["facts"])


    def test_group_merge_requests_key_by_project_and_iid(self):
        client = monitor.GitLab("https://gitlab.example/api/v4", "fake")
        first = rest_row_to_graphql_node(dict(row(1), project_id=10))
        second = rest_row_to_graphql_node(dict(row(1), project_id=20))
        with patch.object(client, "graphql", return_value=graphql_response([first, second])) as graphql:
            current, events = monitor_report.collect(client, ["groups/g"], None)
        self.assertEqual(set(current["groups/g"]), {"10:1", "20:1"})
        self.assertEqual(events, [])
        self.assertEqual(graphql.call_args.args[2]["fullPath"], "g")

    def test_group_compares_and_confirms_missing_mr_in_own_project(self):
        client = monitor.GitLab("https://gitlab.example/api/v4", "fake")
        previous = {"groups/g": {"10:1": monitor_report.snapshot(row(1), []),
                                 "20:1": monitor_report.snapshot(row(1), [])}}
        changed = rest_row_to_graphql_node(dict(row(1, likes=2), project_id=10))
        with patch.object(client, "graphql", return_value=graphql_response([changed])), \
             patch.object(client, "detail", return_value=row(1, "merged")) as detail:
            current, events = monitor_report.collect(client, ["groups/g"], previous)
        self.assertEqual(set(current["groups/g"]), {"10:1"})
        # O id do projeto sai do texto; a URL é o que distingue os dois MRs.
        self.assertNotIn("Projeto", events[0]["text"] + events[1]["text"])
        self.assertEqual(events[0]["text"].splitlines(), [
            "!1 — MR 1", "LIKES 0 → 2", "https://gitlab.example/g/p/-/merge_requests/1"])
        self.assertEqual(events[1]["text"].splitlines()[:2], ["!1 — MR 1", "MERGED"])
        # O MR que sumiu da listagem (20:1) é confirmado individualmente.
        self.assertEqual(detail.call_args.args, ("groups/g", "20:1"))


    def test_notification_separates_events_with_a_blank_line(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / ".env").write_text(
                "GITLAB_API_URL=https://gitlab.example\nGITLAB_TOKEN=fake\n", encoding="utf-8")
            textos = ["!1 — MR 1\nMESCLADO\nhttps://gitlab.example/1",
                      "!2 — MR 2\nLIKES 0 → 2\nhttps://gitlab.example/2"]
            events = [{"kind": "left", "text": texto} for texto in textos]
            with patch_in("ROOT", REPORTING, Path(directory)), \
                 patch.object(monitor.sys, "argv", ["monitor", "g/p", "--once"]), \
                 patch.object(monitor, "GitLab"), patch_in("log", LOGGING), \
                 patch.object(monitor, "collect", side_effect=[({"1": {}}, []), ({"1": {}}, events)]), \
                 patch.object(monitor.time, "sleep"), patch_in("notify", REPORTING) as notify:
                monitor.main()
                monitor.main()
        self.assertEqual(notify.call_args.args[1], "\n\n".join(textos))
        self.assertIn("MESCLADO\nhttps://gitlab.example/1\n\n!2 — MR 2", notify.call_args.args[1])


class ReportTests(unittest.TestCase):
    mr = staticmethod(merge_request)
    threads = staticmethod(thread_notes)

    def test_o_limite_de_likes_da_preferencia_decide_o_destaque(self):
        com_6 = self.mr(7, "frontend", "t", "ana.lima", 6)
        com_1 = self.mr(8, "frontend", "t", "ana.lima", 1)
        # Zero desliga o destaque, mesmo com muitos likes.
        self.assertIsNone(monitor_report.report_row(com_6, [], likes_highlight=0)["likes_tone"])
        # Limite acima da contagem não destaca.
        self.assertIsNone(monitor_report.report_row(com_6, [], likes_highlight=7)["likes_tone"])
        # Contagem no limite, ou acima dele, destaca.
        self.assertEqual(monitor_report.report_row(com_6, [], likes_highlight=6)["likes_tone"], "strong")
        self.assertEqual(monitor_report.report_row(com_6, [], likes_highlight=5)["likes_tone"], "strong")
        # O padrão continua sendo a constante do módulo.
        self.assertEqual(monitor_report.report_row(com_6, [])["likes_tone"], "strong")
        self.assertIsNone(monitor_report.report_row(com_1, [])["likes_tone"])

    def test_report_row_summarizes_threads_authors_and_project(self):
        row = monitor_report.report_row(
            self.mr(199, "backend", "feat(#ANT-8951): cadastro", "geovana.medeiros", 2),
            self.threads(["heloysa.uchoa", "luma.silva", "heloysa.uchoa"]))
        self.assertEqual(row["likes"], "2 \N{THUMBS UP SIGN}")
        self.assertEqual(row["mr"], "BE #199 feat(#ANT-8951): cadastro")
        self.assertEqual(row["author"], "geovana.medeiros")
        self.assertEqual(row["threads"], "3/3 resolvidas")
        # Nome de usuário completo, sem repetir quem abriu mais de uma thread.
        self.assertEqual(row["openers"], "heloysa.uchoa, luma.silva")

    def test_report_row_counts_loose_comments_as_participants_not_threads(self):
        loose = [{"id": 1, "notes": [{"resolvable": False, "author": {"username": "bia.sa"}}]}]
        row = monitor_report.report_row(self.mr(7, "frontend", "t", "ana.lima", 0), loose)
        self.assertEqual(row["mr"], "FE #7 t")
        self.assertEqual(row["threads"], "sem threads")
        # Comentário avulso não conta como thread, mas quem comentou entra
        # nos participantes.
        self.assertEqual(row["openers"], "bia.sa")

    def test_report_row_excludes_the_mr_author_from_participants(self):
        thread = [{"id": 1, "notes": [
            {"resolvable": True, "resolved": False, "author": {"username": "ana.lima"}},
            {"author": {"username": "bia.sa"}},
        ]}]
        row = monitor_report.report_row(self.mr(7, "frontend", "t", "ana.lima", 0), thread)
        # ana.lima é a autora do MR: comentar no próprio MR não conta como
        # participação de outra pessoa.
        self.assertEqual(row["openers"], "bia.sa")

    def test_report_row_skips_self_only_threads_on_my_own_mr(self):
        thread = [{"id": 1, "notes": [
            {"resolvable": True, "resolved": False, "author": {"username": "ana.lima"}},
        ]}]
        row = monitor_report.report_row(self.mr(7, "frontend", "t", "ana.lima", 0), thread,
                                 me="ana.lima")
        # No meu próprio MR, uma thread onde só eu comentei (nota solta, sem
        # revisor) não entra na contagem.
        self.assertEqual(row["threads"], "sem threads")

    def test_report_row_still_counts_my_own_threads_as_a_reviewer(self):
        thread = [{"id": 1, "notes": [
            {"resolvable": True, "resolved": False, "author": {"username": "ana.lima"}},
        ]}]
        row = monitor_report.report_row(self.mr(7, "frontend", "t", "bia.sa", 0), thread,
                                 me="ana.lima")
        # O MR é de bia.sa: minha thread como revisora continua contando.
        self.assertEqual(row["threads"], "0/1 resolvidas")

    def test_report_row_still_counts_threads_with_someone_else_on_my_own_mr(self):
        thread = [{"id": 1, "notes": [
            {"resolvable": True, "resolved": False, "author": {"username": "ana.lima"}},
            {"author": {"username": "bia.sa"}},
        ]}]
        row = monitor_report.report_row(self.mr(7, "frontend", "t", "ana.lima", 0), thread,
                                 me="ana.lima")
        # bia.sa participou: não é "só eu mesma", então ainda conta.
        self.assertEqual(row["threads"], "0/1 resolvidas")

    def test_report_row_includes_repliers_as_participants(self):
        thread = [{"id": 1, "notes": [
            {"resolvable": True, "resolved": False, "author": {"username": "heloysa.uchoa"}},
            {"author": {"username": "luma.silva"}},
        ]}]
        row = monitor_report.report_row(self.mr(7, "frontend", "t", "ana.lima", 0), thread)
        self.assertEqual(row["threads"], "0/1 resolvidas")
        # Quem abriu a thread E quem respondeu, não só o primeiro.
        self.assertEqual(row["openers"], "heloysa.uchoa, luma.silva")


    def test_report_sorts_by_creation_date_not_likes(self):
        # O mais curtido é o mais antigo: a ordem segue a data, não os likes.
        # Um MR mesclado não entra aqui: a própria listagem já filtra por
        # "opened" no servidor, e scan() não confere o estado de novo por MR
        # (ver test_race_between_listing_and_a_later_close_self_corrects_next_cycle).
        rows = {"1": self.mr(1, "backend", "antigo", "ana.lima", 9,
                             created="2026-09-01T10:00:00.000Z"),
                "2": self.mr(2, "frontend", "recente", "bia.sa", 0,
                             created="2026-10-19T10:00:00.000Z"),
                "3": self.mr(3, "frontend", "do meio", "cris.me", 3,
                             created="2026-10-02T10:00:00.000Z")}
        client = Mock()
        listing_mock(client, rows)
        report = monitor_report.report(client, ["groups/g"])[0]
        self.assertEqual([row["mr"] for row in report],
                         ["FE #2 recente", "FE #3 do meio", "BE #1 antigo"])

    def test_report_tolerates_missing_or_invalid_creation_date(self):
        rows = {"1": self.mr(1, "backend", "sem data", "ana.lima", 0, created=None),
                "2": self.mr(2, "frontend", "com data", "bia.sa", 0,
                             created="2026-10-19T10:00:00.000Z")}
        client = Mock()
        listing_mock(client, rows)
        report = monitor_report.report(client, ["groups/g"])[0]
        self.assertEqual([row["mr"] for row in report], ["FE #2 com data", "BE #1 sem data"])

    def test_table_lines_share_the_same_display_width(self):
        rows = [monitor_report.report_row(self.mr(199, "backend", "titulo bem longo " * 6, "geovana.medeiros", 2),
                                   self.threads(["heloysa.uchoa"])),
                monitor_report.report_row(self.mr(7, "frontend", "curto", "ana.lima", 0), [])]
        table = monitor_table.render_table(rows, monitor_report.REPORT_COLUMNS, links=False)
        self.assertEqual(len({monitor_table.text_width(line) for line in table.splitlines()}), 1)
        self.assertIn("Participantes", table)
        self.assertIn("Pipeline", table)
        self.assertIn("BE #199", table)


    def test_table_stays_aligned_with_every_pipeline_state(self):
        states = [*monitor_report.PIPELINE_STATUS, None, "estado-novo"]
        rows = [monitor_report.report_row(
            self.mr(index, "backend", f"titulo {state}", "ana.lima", index, status=state), [])
            for index, state in enumerate(states)]
        table = monitor_table.render_table(rows, monitor_report.REPORT_COLUMNS, links=False)
        self.assertEqual(len({monitor_table.text_width(line) for line in table.splitlines()}), 1)

    def test_mr_column_is_a_link_and_links_do_not_change_the_layout(self):
        rows = [monitor_report.report_row(
            self.mr(199, "backend", "titulo que ocupa mais de uma linha " * 3,
                    "geovana.medeiros", 2, status="running"),
            self.threads(["heloysa.uchoa"]))]
        url = rows[0]["url"]
        plain = monitor_table.render_table(rows, monitor_report.REPORT_COLUMNS, links=False)
        linked = monitor_table.render_table(rows, monitor_report.REPORT_COLUMNS, links=True)
        self.assertNotIn("\033]8;;", plain)
        # Cada linha da célula MR vira âncora para o mesmo MR, inclusive as
        # geradas pela quebra do título.
        limits = {column.key: column.width for column in monitor_report.REPORT_COLUMNS}
        expected = len(textwrap.wrap(rows[0]["mr"], limits["mr"]))
        self.assertGreater(expected, 1)
        self.assertEqual(linked.count(f"\033]8;;{url}\033\\"), expected)
        # Removidos os códigos, o desenho é idêntico ao da versão sem link.
        self.assertEqual(re.sub("\033\\]8;;[^\033]*\033\\\\", "", linked), plain)
        self.assertEqual(len({monitor_table.text_width(line) for line in plain.splitlines()}), 1)

    def test_links_are_disabled_when_output_is_not_a_terminal(self):
        rows = [monitor_report.report_row(self.mr(1, "backend", "um", "ana.lima", 0), [])]
        with patch.object(monitor.sys, "stdout", StringIO()):
            self.assertNotIn("\033]8;;", monitor_table.render_table(rows, monitor_report.REPORT_COLUMNS))

    def test_mode_prompt_defaults_to_monitoring_and_rejects_invalid_input(self):
        with patch.object(monitor.sys.stdin, "isatty", return_value=False):
            self.assertEqual(monitor.choose_mode(), "monitorar")
        for answers, expected in ((["1"], "monitorar"), ([""], "monitorar"), (["2"], "relatorio"),
                                  (["3"], "painel"), (["4"], "web"), (["9", "2"], "relatorio")):
            with self.subTest(answers=answers), \
                 patch.object(monitor.sys.stdin, "isatty", return_value=True), \
                 patch("builtins.input", side_effect=answers), patch("builtins.print"):
                self.assertEqual(monitor.choose_mode(), expected)

    def test_report_mode_does_not_lock_notify_or_write_history(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / ".env").write_text(
                "GITLAB_API_URL=https://gitlab.example\nGITLAB_TOKEN=fake\n", encoding="utf-8")
            built = [monitor_report.report_row(self.mr(1, "backend", "um", "ana.lima", 1), [])]
            with patch_in("ROOT", REPORTING, Path(directory)), \
                 patch.object(monitor.sys, "argv", ["monitor", "g/p", "--mode", "relatorio"]), \
                 patch.object(monitor, "GitLab"), patch_in("log", LOGGING), \
                 patch.object(monitor, "report", return_value=(built, [])) as report, \
                 patch.object(monitor, "acquire_lock") as lock, \
                 patch_in("notify", REPORTING) as notify, \
                 patch.object(monitor, "collect") as collect, patch("builtins.print"):
                self.assertEqual(monitor.main(), 0)
            report.assert_called_once()
            lock.assert_not_called()
            notify.assert_not_called()
            collect.assert_not_called()
            self.assertFalse((Path(directory) / "gitlab-history").exists())


class DetalheDaLinhaTests(unittest.TestCase):
    """O detalhe por linha de /data: só valor cru, podado por seção."""


    def test_meta_informa_a_versao_do_monitor(self):
        state = monitor_panel.panel_state(["grupo%2Fprojeto"], 15)
        self.assertEqual(monitor_panel.panel_snapshot(state, 0)["meta"]["version"], monitor.VERSION)

    def test_version_sai_sem_env_nem_alvo(self):
        # O argparse escreve a versão em stdout antes de sair: capturar evita
        # que ela apareça no meio da saída da suíte.
        with self.assertRaises(SystemExit) as saida, redirect_stdout(StringIO()) as escrito:
            monitor.build_parser().parse_args(["--version"])
        self.assertEqual(saida.exception.code, 0)
        self.assertIn(monitor.VERSION, escrito.getvalue())

    def test_panel_snapshot_descreve_as_secoes(self):
        state = {"lock": threading.Lock(), "rows": [], "targets": [], "failed": [],
                 "updated": None, "interval": 10, "events": [], "sequence": 0,
                 "error": None}
        secoes = monitor_panel.panel_snapshot(state, 0)["detailSections"]
        self.assertEqual([item["key"] for item in secoes],
                         ["review", "involvement", "conversation", "state"])
        self.assertEqual([item["band"] for item in secoes],
                         ["people", "people", "work", "work"])
        self.assertEqual([item["kind"] for item in secoes],
                         ["people-state", "people-state", "counts", "facts"])
        self.assertTrue(all(item["label"] for item in secoes))


class ModoPainelDaCliTests(RowSamples, IsolatedRoot, unittest.TestCase):
    """O `main` em modo painel: o que a CLI faz com o que o painel entrega."""
    rows = None

    def setUp(self):
        self.isolar_root()
        self.rows = [monitor_report.report_row(
            {"iid": 199, "state": "opened", "upvotes": 2, "created_at": "2026-10-19T10:00:00Z",
             "title": 'cadastro & <script>alert("x")</script>',
             "author": {"username": "geovana.medeiros"},
             "head_pipeline": {"id": 1, "status": "failed"},
             "web_url": "https://gitlab.example/g/poc-sdd-backend/-/merge_requests/199"}, [])]

    def test_panel_notifies_changes_without_touching_history_or_lock(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / ".env").write_text(
                "GITLAB_API_URL=https://gitlab.example\nGITLAB_TOKEN=fake\n", encoding="utf-8")
            printed = []
            events = [{"kind": "left", "text": "!199 — um\nMESCLADO\nhttps://gitlab.example/199"}]
            passes = [({"199": {}}, [], self.rows, []),          # referência inicial, sem evento
                      ({"199": {"x": 1}}, events, self.rows, [])]  # mudança detectada
            with patch_in("ROOT", REPORTING, Path(directory)), \
                 patch.object(monitor.sys, "argv", ["monitor", "g/p", "--mode", "painel"]), \
                 patch.object(monitor, "GitLab"), patch_in("log", LOGGING), \
                 patch.object(monitor, "scan", side_effect=passes) as scan, \
                 patch.object(monitor, "acquire_lock") as lock, \
                 patch_in("notify", REPORTING) as notify, \
                 patch.object(monitor.time, "sleep", side_effect=[None, KeyboardInterrupt]), \
                 patch("builtins.print", side_effect=lambda *a, **k: printed.append(a)):
                self.assertEqual(monitor.main(), 0)
            # A referência da passagem anterior é reaproveitada na seguinte.
            self.assertEqual([call.args[2] for call in scan.call_args_list],
                             [None, {"199": {}}])
            notify.assert_called_once()
            self.assertIn("MESCLADO", notify.call_args.args[1])
            lock.assert_not_called()
            self.assertFalse((Path(directory) / "gitlab-history").exists())
            self.assertTrue(any("BE #199" in str(call) for call in printed))

    def test_panel_respects_no_notify(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / ".env").write_text(
                "GITLAB_API_URL=https://gitlab.example\nGITLAB_TOKEN=fake\n", encoding="utf-8")
            passes = [({"1": {}}, [{"kind": "left", "text": "evento"}], self.rows, [])]
            with patch_in("ROOT", REPORTING, Path(directory)), \
                 patch.object(monitor.sys, "argv",
                              ["monitor", "g/p", "--mode", "painel", "--no-notify"]), \
                 patch.object(monitor, "GitLab"), patch_in("log", LOGGING), \
                 patch.object(monitor, "scan", side_effect=passes), \
                 patch_in("notify", REPORTING) as notify, \
                 patch.object(monitor.time, "sleep", side_effect=KeyboardInterrupt), \
                 patch("builtins.print"):
                self.assertEqual(monitor.main(), 0)
            notify.assert_not_called()


class NotificationTests(unittest.TestCase):
    def test_notification_test_never_loads_credentials_or_calls_gitlab(self):
        for result in (True, False):
            with self.subTest(result=result), patch.object(monitor.sys, "argv", ["monitor", "--test-notify"]), \
                 patch_in("notify", REPORTING, return_value=result), \
                 patch.object(monitor, "credentials") as credentials, patch.object(monitor, "GitLab") as gitlab:
                self.assertEqual(monitor.main(), 0 if result else 1)
                credentials.assert_not_called()
                gitlab.assert_not_called()

    def test_monitor_continues_polling_after_notification_failure(self):
        for platform in ("win32", "linux"):
            with self.subTest(platform=platform), tempfile.TemporaryDirectory() as directory, \
                 patch_in("ROOT", REPORTING, Path(directory)), \
                 patch.object(monitor.sys, "platform", platform), \
                 patch.object(monitor.sys, "argv", ["monitor", "g/p"]), \
                 patch.object(monitor, "credentials", return_value=("https://gitlab.example/api/v4", "fake")), \
                 patch.object(monitor, "acquire_lock"), patch.object(monitor, "GitLab"), \
                 patch_in("log", LOGGING), patch.object(monitor_io, "log"), \
                 patch.object(monitor_io.shutil, "which", return_value="helper"), \
                 patch.object(monitor_io.subprocess, "run",
                              side_effect=subprocess.CalledProcessError(
                                  1, "helper", stderr=b"unavailable")) as run, \
                 patch.object(monitor, "collect", side_effect=[
                     ({"1": {}}, []),
                     ({"1": {"changed": True}}, [{"kind": "left", "text": "Evento"}]),
                     ({"1": {"changed": True}}, [])]) as collect, \
                 patch.object(monitor.time, "sleep", side_effect=[None, None, KeyboardInterrupt]):
                self.assertEqual(monitor.main(), 0)
                self.assertEqual(collect.call_count, 3)
                self.assertEqual(run.call_count, 1)
                self.assertEqual(collect.call_args.args[2], {"1": {"changed": True}})


class PreferenciasDeTerminalTests(unittest.TestCase):
    def settings(self, argv=(), preferences=None, env=None, tty=False):
        args = monitor.build_parser().parse_args(list(argv))
        with patch.object(monitor.sys.stdout, "isatty", return_value=tty), \
             patch.dict(monitor.os.environ, env or {}, clear=False):
            return monitor.terminal_settings(args, preferences or {})

    def test_flag_vence_o_arquivo(self):
        found = self.settings(["--sort", "likes", "--direction", "asc", "--language", "en",
                               "--author", "ana", "--pipeline", "failed", "--review", "assigned",
                               "--interval", "3"],
                              {"filters": {"sort": "author", "direction": "desc",
                                           "author": ["bia"], "pipeline": ["success"],
                                           "review": ["reviewing"]},
                               "language": "pt", "interval": 30})
        self.assertEqual(found.sort, "likes")
        self.assertEqual(found.direction, "asc")
        self.assertEqual(found.language, "en")
        self.assertEqual(found.authors, ("ana",))
        self.assertEqual(found.pipelines, ("failed",))
        self.assertEqual(found.review, ("assigned",))
        self.assertEqual(found.interval, 3.0)

    def test_a_precedencia_vale_campo_a_campo(self):
        # Só --sort vem da linha de comando; o resto continua vindo do arquivo.
        found = self.settings(["--sort", "likes"],
                              {"filters": {"sort": "author", "direction": "desc",
                                           "author": ["bia"]}, "likesHighlight": 5})
        self.assertEqual(found.sort, "likes")
        self.assertEqual(found.direction, "desc")
        self.assertEqual(found.authors, ("bia",))
        self.assertEqual(found.likes_highlight, 5)

    def test_arquivo_vence_o_padrao(self):
        found = self.settings(preferences={
            "filters": {"sort": "author", "direction": "desc", "author": ["bia"],
                        "pipeline": ["failed", monitor_panel.NO_PIPELINE], "review": ["reviewing"]},
            "hiddenColumns": ["likes"], "columnOrder": ["mr", "author"],
            "likesHighlight": 7, "language": "en", "interval": 5,
            "rowRules": [{"field": "likes", "operator": "gte", "tone": "danger",
                          "value": "3", "enabled": True}],
            "notifyRules": {"minLikes": 2}})
        self.assertEqual((found.sort, found.direction), ("author", "desc"))
        self.assertEqual(found.authors, ("bia",))
        self.assertEqual(found.pipelines, ("failed", monitor_panel.NO_PIPELINE))
        self.assertEqual(found.review, ("reviewing",))
        self.assertEqual(found.hidden_columns, ("likes",))
        self.assertEqual(found.column_order, ("mr", "author"))
        self.assertEqual(found.likes_highlight, 7)
        self.assertEqual(found.language, "en")
        self.assertEqual(found.interval, 5.0)
        self.assertEqual(len(found.row_rules), 1)
        self.assertEqual(found.notify_rules["minLikes"], 2)

    def test_sem_flag_e_sem_arquivo_vale_o_padrao(self):
        found = self.settings()
        self.assertEqual(found.targets, [])
        self.assertEqual(found.interval, float(monitor_preferences.DEFAULT_INTERVAL))
        self.assertEqual(found.sort, monitor_panel.SORTS[0].key)
        self.assertIsNone(found.direction)
        self.assertEqual((found.authors, found.pipelines, found.review), ((), (), ()))
        self.assertEqual((found.hidden_columns, found.column_order), (("age_label",), ()))
        self.assertEqual(found.likes_highlight, 0)
        self.assertEqual(found.row_rules, [])
        self.assertEqual(found.language, "pt")

    def test_no_prefs_ignora_o_arquivo_inteiro(self):
        found = self.settings(["--no-prefs"], {
            "monitoredProjects": ["g%2Fp"], "interval": 2, "language": "en",
            "likesHighlight": 9, "hiddenColumns": ["likes"],
            "filters": {"sort": "author", "direction": "desc", "author": ["bia"]}})
        self.assertEqual(found.targets, [])
        self.assertEqual(found.interval, float(monitor_preferences.DEFAULT_INTERVAL))
        self.assertEqual(found.sort, monitor_panel.SORTS[0].key)
        self.assertIsNone(found.direction)
        self.assertEqual(found.authors, ())
        self.assertEqual(found.language, "pt")
        self.assertEqual(found.likes_highlight, 0)
        self.assertEqual(found.hidden_columns, ("age_label",))

    def test_no_prefs_ainda_aceita_as_flags(self):
        found = self.settings(["--no-prefs", "--sort", "likes", "g/p"],
                              {"filters": {"sort": "author"}})
        self.assertEqual(found.sort, "likes")
        self.assertEqual(found.targets, ["g%2Fp"])

    def test_sort_desconhecido_no_arquivo_cai_no_primeiro(self):
        found = self.settings(preferences={"filters": {"sort": "extinto"}})
        self.assertEqual(found.sort, monitor_panel.SORTS[0].key)

    def test_direction_fora_de_asc_desc_e_o_natural(self):
        for value in ("up", "", None, 3, ["asc"]):
            with self.subTest(value=value):
                self.assertIsNone(
                    self.settings(preferences={"filters": {"direction": value}}).direction)

    def test_review_desconhecido_e_descartado_sem_derrubar_os_validos(self):
        found = self.settings(preferences={
            "filters": {"review": ["assigned", "extinto", 3, "unassigned"]}})
        self.assertEqual(found.review, ("assigned", "unassigned"))

    def test_campo_invalido_nao_derruba_os_vizinhos(self):
        found = self.settings(preferences={
            "filters": {"sort": 5, "author": "ana", "pipeline": ["failed", 7]},
            "likesHighlight": -1, "language": "fr", "hiddenColumns": "likes",
            "columnOrder": ["mr", 3, "mr", "author"], "interval": "x"})
        self.assertEqual(found.sort, monitor_panel.SORTS[0].key)
        self.assertEqual(found.authors, ())
        self.assertEqual(found.pipelines, ("failed",))
        self.assertEqual(found.likes_highlight, 0)
        self.assertEqual(found.language, "pt")
        self.assertEqual(found.hidden_columns, ("age_label",))
        self.assertEqual(found.column_order, ("mr", "author"))
        self.assertEqual(found.interval, float(monitor_preferences.DEFAULT_INTERVAL))

    def test_likes_highlight_e_inteiro_nao_negativo(self):
        for value, expected in ((0, 0), (4, 4), (-2, 0), (True, 0), (2.5, 0), ("3", 0)):
            with self.subTest(value=value):
                self.assertEqual(
                    self.settings(preferences={"likesHighlight": value}).likes_highlight,
                    expected)

    def test_alvos_vem_do_arquivo_quando_nao_ha_posicional_nem_flag(self):
        found = self.settings(preferences={"monitoredProjects": ["g%2Fp", "g%2Fq"]})
        self.assertEqual(found.targets, ["g%2Fp", "g%2Fq"])

    def test_alvos_do_arquivo_sao_tudo_ou_nada(self):
        found = self.settings(preferences={"monitoredProjects": ["g%2Fp", ""],
                                           "filters": {"sort": "likes"}})
        self.assertEqual(found.targets, [])
        self.assertEqual(found.sort, "likes")

    def test_posicional_e_project_vencem_os_alvos_do_arquivo(self):
        prefs = {"monitoredProjects": ["arquivo%2Fp"]}
        self.assertEqual(self.settings(["g/p"], prefs).targets, ["g%2Fp"])
        self.assertEqual(self.settings(["--project", "g/q"], prefs).targets, ["g%2Fq"])
        self.assertEqual(self.settings(["g/p", "--project", "g/q", "--project", "g/p"],
                                       prefs).targets, ["g%2Fp", "g%2Fq"])

    def test_project_repetido_acumula_ate_o_MAX_TARGETS(self):
        argv = [item for number in range(monitor_gitlab.MAX_TARGETS)
                for item in ("--project", f"g/p{number}")]
        self.assertEqual(len(self.settings(argv).targets), monitor_gitlab.MAX_TARGETS)

    def test_acima_do_MAX_TARGETS_e_erro_de_linha_de_comando(self):
        argv = [item for number in range(monitor_gitlab.MAX_TARGETS + 1)
                for item in ("--project", f"g/p{number}")]
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / ".env").write_text(
                "GITLAB_API_URL=https://gitlab.example\nGITLAB_TOKEN=fake\n", encoding="utf-8")
            stderr = StringIO()
            with patch_in("ROOT", REPORTING, Path(directory)), \
                 patch.object(monitor.sys, "argv", ["monitor", "--mode", "relatorio", *argv]), \
                 patch.object(monitor, "GitLab") as gitlab, patch_in("log", LOGGING), \
                 patch.object(monitor.sys, "stderr", stderr):
                with self.assertRaises(SystemExit) as raised:
                    monitor.main()
        self.assertEqual(raised.exception.code, 2)
        self.assertIn(str(monitor_gitlab.MAX_TARGETS), stderr.getvalue())
        gitlab.assert_not_called()

    def test_modo_terminal_sem_alvo_e_sem_preferencia_continua_sendo_erro(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / ".env").write_text(
                "GITLAB_API_URL=https://gitlab.example\nGITLAB_TOKEN=fake\n", encoding="utf-8")
            with patch_in("ROOT", REPORTING, Path(directory)), \
                 patch.object(monitor.sys, "argv", ["monitor", "--mode", "relatorio"]), \
                 patch.object(monitor, "GitLab"), patch_in("log", LOGGING), \
                 patch.object(monitor.sys, "stderr", StringIO()):
                with self.assertRaises(SystemExit) as raised:
                    monitor.main()
        self.assertEqual(raised.exception.code, 2)

    def test_modo_terminal_usa_os_alvos_guardados_pelo_painel(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / ".env").write_text(
                "GITLAB_API_URL=https://gitlab.example\nGITLAB_TOKEN=fake\n", encoding="utf-8")
            monitor_preferences.PREFERENCES_FILE.write_text(json.dumps(
                {"version": 1, "preferences": {"monitoredProjects": ["g%2Fp", "g%2Fq"]}}),
                encoding="utf-8")
            self.addCleanup(monitor_preferences.PREFERENCES_FILE.unlink)
            with patch_in("ROOT", REPORTING, Path(directory)), \
                 patch.object(monitor.sys, "argv", ["monitor", "--mode", "relatorio"]), \
                 patch.object(monitor, "GitLab"), patch_in("log", LOGGING), \
                 patch.object(monitor, "report", return_value=([], [])) as report, \
                 patch("builtins.print"):
                self.assertEqual(monitor.main(), 0)
        self.assertEqual(report.call_args.args[1], ["g%2Fp", "g%2Fq"])

    def test_cor_segue_o_terminal_e_o_NO_COLOR(self):
        env = {k: v for k, v in monitor.os.environ.items() if k != "NO_COLOR"}
        with patch.dict(monitor.os.environ, env, clear=True):
            self.assertTrue(self.settings(tty=True).color)
            self.assertFalse(self.settings(tty=False).color)
            self.assertFalse(self.settings(tty=True, env={"NO_COLOR": "1"}).color)

    def test_color_e_no_color_forcam_a_cor(self):
        env = {k: v for k, v in monitor.os.environ.items() if k != "NO_COLOR"}
        with patch.dict(monitor.os.environ, env, clear=True):
            self.assertTrue(self.settings(["--color"], tty=False).color)
            self.assertTrue(self.settings(["--color"], tty=True, env={"NO_COLOR": "1"}).color)
            self.assertFalse(self.settings(["--no-color"], tty=True).color)

    def test_flag_invalida_e_recusada_pelo_parser(self):
        for argv in (["--sort", "extinto"], ["--direction", "up"],
                     ["--review", "extinto"], ["--language", "fr"]):
            with self.subTest(argv=argv), patch.object(monitor.sys, "stderr", StringIO()):
                with self.assertRaises(SystemExit):
                    monitor.build_parser().parse_args(argv)

    # Foco de revisão 1: preferência ruim nunca derruba nem cala o modo terminal.
    def test_preferences_ilegivel_nao_derruba_o_modo_terminal(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / ".env").write_text(
                "GITLAB_API_URL=https://gitlab.example\nGITLAB_TOKEN=fake\n", encoding="utf-8")
            monitor_preferences.PREFERENCES_FILE.write_text("{ isto não é json", encoding="utf-8")
            built = [monitor_report.report_row(
                {"iid": 1, "state": "opened", "title": "um", "web_url": "https://g/1",
                 "upvotes": 0, "head_pipeline": None, "author": {"username": "ana.lima"},
                 "created_at": "2026-10-01T10:00:00.000Z",
                 "updated_at": "2026-10-01T10:00:00.000Z", "project_id": 1,
                 "mergeable": True, "conflicts": False, "likers": [],
                 "assignees": [], "reviewers": []}, [])]
            printed = []
            with patch_in("ROOT", REPORTING, Path(directory)), \
                 patch.object(monitor.sys, "argv", ["monitor", "g/p", "--mode", "relatorio"]), \
                 patch.object(monitor, "GitLab"), patch_in("log", LOGGING), \
                 patch.object(monitor_preferences, "log"), \
                 patch.object(monitor, "report", return_value=(built, [])), \
                 patch("builtins.print", side_effect=lambda *a, **k: printed.append(a)):
                self.assertEqual(monitor.main(), 0)
            self.assertTrue(any("ana.lima" in str(call) for call in printed))
            # O arquivo ruim foi posto de lado, não apagado.
            self.assertTrue(list(monitor_preferences.PREFERENCES_FILE.parent.glob("preferences.corrupt-*")))
            for leftover in monitor_preferences.PREFERENCES_FILE.parent.glob("preferences.corrupt-*"):
                self.addCleanup(leftover.unlink)

    def test_preferences_de_versao_desconhecida_nao_derruba_o_modo_terminal(self):
        monitor_preferences.PREFERENCES_FILE.write_text(
            json.dumps({"version": 99, "preferences": {"language": "en"}}), encoding="utf-8")
        self.addCleanup(monitor_preferences.PREFERENCES_FILE.unlink, missing_ok=True)
        with patch.object(monitor_preferences, "log"):
            document = monitor_preferences.load_preferences()
        found = monitor.terminal_settings(
            monitor.build_parser().parse_args([]), document["preferences"])
        self.assertEqual(found.language, "pt")
        for leftover in monitor_preferences.PREFERENCES_FILE.parent.glob("preferences.corrupt-*"):
            self.addCleanup(leftover.unlink)

    def test_preferences_ausente_usa_os_padroes(self):
        self.assertFalse(monitor_preferences.PREFERENCES_FILE.exists())
        document = monitor_preferences.load_preferences()
        found = monitor.terminal_settings(
            monitor.build_parser().parse_args([]), document["preferences"])
        self.assertEqual(found.sort, monitor_panel.SORTS[0].key)
        self.assertEqual(found.targets, [])

    def test_preferencias_que_nao_sao_objeto_nao_derrubam(self):
        for garbage in (None, [], "x", 3):
            with self.subTest(garbage=garbage):
                found = monitor.terminal_settings(
                    monitor.build_parser().parse_args([]), garbage)
                self.assertEqual(found.language, "pt")

    def test_arquivo_sem_a_chave_tambem_semeia_a_oculta(self):
        """Quem já usa a ferramenta tem preferences.json sem hiddenColumns:
        sem isto, a coluna nova apareceria sozinha, no painel e no terminal."""
        for guardado in ({}, {"hiddenColumns": "nao-e-lista"}, {"hiddenColumns": None}):
            self.assertEqual(monitor.hidden_columns(guardado), ["age_label"])

    def test_oculta_escolhida_a_mao_e_respeitada(self):
        self.assertEqual(monitor.hidden_columns({"hiddenColumns": []}), [])
        self.assertEqual(monitor.hidden_columns({"hiddenColumns": ["author"]}), ["author"])

    def test_quem_ja_escolheu_ocultas_a_mao_ve_a_coluna_nova(self):
        # O contrato: a semente DEFAULT_HIDDEN_COLUMNS só vale quando a chave
        # está ausente ou inválida. Lista salva é respeitada como está — e por
        # isso quem já tinha hiddenColumns vê a Idade aparecer sozinha, como o
        # README avisa. A semente abaixo é o outro lado do mesmo contrato.
        args = monitor.build_parser().parse_args([])
        found = monitor.terminal_settings(args, {"hiddenColumns": ["author"]})
        self.assertEqual(found.hidden_columns, ("author",))
        semente = monitor.terminal_settings(args, {})
        self.assertEqual(semente.hidden_columns, ("age_label",))


class RelatorioDoTerminalTests(unittest.TestCase):
    """O que `relatorio` desenha, de report_row() até o texto impresso."""

    def settings(self, preferences, argv=()):
        args = monitor.build_parser().parse_args(list(argv))
        with patch.object(monitor.sys.stdout, "isatty", return_value=False):
            return monitor.terminal_settings(args, preferences)

    def linhas(self):
        quente = monitor_report.report_row(merge_request(1, "backend", "quente", "ana.lima", 6, status="failed"), [])
        frio = monitor_report.report_row(merge_request(2, "backend", "frio", "bia.souza", 0, status="success"), [])
        return [quente, frio]

    def test_regra_de_destaque_casa_com_linha_real_de_report_row(self):
        # O fato `likes` é o número de upvotes; a célula "likes" é o texto "6 👍".
        # Se o `facts` não chegasse à linha, nenhuma regra casaria, em silêncio.
        settings = self.settings({"rowRules": [{"field": "likes", "operator": "gte",
                                                "tone": "danger", "value": "3",
                                                "enabled": True}]})
        desenho = monitor_panel.render_report(self.linhas(), settings, width=200, links=False)
        marcados = [linha for linha in desenho.splitlines() if monitor_table.ROW_MARKS["danger"] in linha]
        self.assertEqual(len(marcados), 1)
        self.assertIn("quente", marcados[0])

    def test_a_linha_desenhavel_traz_os_facts_e_mantem_o_resto(self):
        linha = monitor_report.drawable_row(self.linhas()[0])
        self.assertEqual(linha["facts"]["likes"], 6)
        self.assertEqual(linha["facts"]["pipeline"], "failed")
        self.assertIn("quente", linha["mr"])
        self.assertEqual(linha["pipeline_tone"], "danger")

    def test_ordenacao_filtro_e_resumo_vem_das_preferencias(self):
        settings = self.settings({"filters": {"sort": "likes", "author": ["bia.souza"]}})
        desenho = monitor_panel.render_report(self.linhas(), settings, width=200, links=False)
        primeira, *resto = desenho.splitlines()
        self.assertEqual(primeira, "2 aberto(s) · mostrando 1 de 2 · 1 com pipeline falha")
        self.assertIn("frio", desenho)
        self.assertNotIn("quente", desenho)

    def test_ordenacao_da_preferencia_muda_a_ordem_das_linhas(self):
        mais_novo = monitor_report.report_row(merge_request(3, "backend", "novo", "ana.lima", 0,
                                                     created="2026-10-05T10:00:00.000Z"), [])
        rows = [*self.linhas(), mais_novo]
        por_likes = monitor_panel.render_report(rows, self.settings({"filters": {"sort": "likes"}}),
                                          width=200, links=False)
        self.assertLess(por_likes.index("quente"), por_likes.index("novo"))
        # --sort da linha de comando vence o arquivo; "recent" põe o mais novo antes.
        recentes = monitor_panel.render_report(rows, self.settings({"filters": {"sort": "likes"}},
                                                             ["--sort", "recent"]),
                                         width=200, links=False)
        self.assertLess(recentes.index("novo"), recentes.index("quente"))

    def test_coluna_oculta_e_ordem_chegam_ao_desenho(self):
        settings = self.settings({"hiddenColumns": ["pipeline"], "columnOrder": ["author", "mr"]})
        cabecalho = monitor_panel.render_report(self.linhas(), settings, width=200,
                                          links=False).splitlines()[2]
        self.assertNotIn("Pipeline", cabecalho)
        self.assertLess(cabecalho.index("Autor"), cabecalho.index("MR"))

    def test_cor_chega_ao_desenho_e_sem_cor_nao_ha_escape(self):
        com = monitor_panel.render_report(self.linhas(), self.settings({}, ["--color"]),
                                    width=200, links=False)
        sem = monitor_panel.render_report(self.linhas(), self.settings({}), width=200, links=False)
        self.assertIn("\033[", com)
        self.assertNotIn("\033", sem)

    def test_idioma_chega_ao_resumo(self):
        desenho = monitor_panel.render_report(self.linhas(), self.settings({"language": "en"}),
                                        width=200, links=False)
        self.assertTrue(desenho.startswith("2 open · 1 with a failed pipeline"))

    def test_o_limite_de_likes_chega_a_report_row_pela_coleta(self):
        client = Client([row(1, likes=6)], [])
        settings = self.settings({"likesHighlight": 7})
        self.assertIsNone(monitor_report.report(client, ["1"], settings.likes_highlight)[0][0]["likes_tone"])
        client = Client([row(1, likes=6)], [])
        self.assertEqual(monitor_report.report(client, ["1"], 5)[0][0]["likes_tone"], "strong")

    def test_lista_vazia_imprime_so_o_resumo(self):
        self.assertEqual(monitor_panel.render_report([], self.settings({})), "0 aberto(s)")


class EventosDoTerminalTests(unittest.TestCase):
    """O `text` do evento é do painel e não muda; `key` e `params` são do terminal."""

    URL = "https://gitlab.example/g/p/-/merge_requests/{}"

    def eventos(self, previous_rows, current_rows, details=(), me=None, reviewing=False):
        before = {str(item["iid"]): monitor_report.snapshot(item, [], reviewing=reviewing)
                  for item in previous_rows}
        client = Client(current_rows, [*current_rows, *details], me=me)
        return monitor_report.collect(client, ["1"], {"1": before})[1]

    def test_o_text_do_evento_continua_identico_ao_de_hoje(self):
        # O painel o recebe por /data e o mock e as jornadas o repetem: nenhuma
        # reescrita do terminal pode tocar nesse campo. Um evento cujo text
        # passasse a sair do catálogo (pt) reprovaria aqui.
        casos = {
            "opened": (self.eventos([row(1)], [row(1), row(2)]), 0,
                       f"!2 — MR 2\nNEW MR OPENED\n{self.URL.format(2)}"),
            "merged": (self.eventos([row(1), row(2)], [row(1)], [row(2, "merged")]), 0,
                       f"!2 — MR 2\nMERGED\n{self.URL.format(2)}"),
            "closed": (self.eventos([row(1), row(2)], [row(1)], [row(2, "closed")]), 0,
                       f"!2 — MR 2\nCLOSED\n{self.URL.format(2)}"),
            "locked": (self.eventos([row(1), row(2)], [row(1)], [row(2, "locked")]), 0,
                       f"!2 — MR 2\nLEFT THE OPEN LIST (locked)\n{self.URL.format(2)}"),
            "likes": (self.eventos([row(1)], [row(1, likes=3)]), 0,
                      f"!1 — MR 1\nLIKES 0 → 3\n{self.URL.format(1)}"),
            "pipeline": (self.eventos([row(1)], [row(1, pipeline={"id": 9, "status": "success"})]), 0,
                         f"!1 — MR 1\nPIPELINE sem pipeline → #9 success\n{self.URL.format(1)}"),
            "review": (self.eventos([row(1)], [row(1, reviewers=[("ana.lima", "unreviewed")])],
                                    me="ana.lima"), 0,
                       f"!1 — MR 1\nREVIEW REQUESTED FROM YOU\n{self.URL.format(1)}"),
            "threads": (monitor_report.collect(Client([row(1)], [row(1)]), ["1"], {"1": {"1": monitor_report.snapshot(
                row(1), [{"id": "d1", "notes": [{"resolvable": True, "resolved": False}]}])}})[1], 0,
                        f"!1 — MR 1\nDISCUSSIONS 1 → 0\n{self.URL.format(1)}"),
        }
        for nome, (events, position, esperado) in casos.items():
            with self.subTest(nome=nome):
                self.assertEqual(events[position]["text"], esperado)


    def test_cada_evento_traz_a_chave_e_os_valores_de_interpolacao(self):
        # Se `params` faltasse um marcador, a linha do terminal sairia "{before}".
        casos = {
            "opened": (self.eventos([row(1)], [row(1), row(2)]), ("event.opened", {})),
            "merged": (self.eventos([row(1), row(2)], [row(1)], [row(2, "merged")]),
                       ("event.left-merged", {})),
            "closed": (self.eventos([row(1), row(2)], [row(1)], [row(2, "closed")]),
                       ("event.left-closed", {})),
            "locked": (self.eventos([row(1), row(2)], [row(1)], [row(2, "locked")]),
                       ("event.left-other", {"state": "locked"})),
            "likes": (self.eventos([row(1)], [row(1, likes=3)]),
                      ("event.likes", {"before": 0, "after": 3})),
            "pipeline": (self.eventos([row(1)], [row(1, pipeline={"id": 9, "status": "success"})]),
                         ("event.pipeline", {"before": "sem pipeline", "after": "#9 success"})),
            "review": (self.eventos([row(1)], [row(1, reviewers=[("ana.lima", "unreviewed")])],
                                    me="ana.lima"), ("event.review-requested", {})),
            "retirada": (self.eventos([row(1, reviewers=[("ana.lima", "unreviewed")])], [row(1)],
                                      me="ana.lima", reviewing=True), ("event.review-removed", {})),
        }
        for nome, (events, esperado) in casos.items():
            with self.subTest(nome=nome):
                self.assertEqual((events[0]["key"], events[0]["params"]), esperado)

    def evento(self, **extra):
        base = {"kind": "likes", "key": "event.likes", "params": {"before": 0, "after": 2},
                "text": "!1 — MR 1\nLIKES 0 → 2\nhttps://gitlab.example/1",
                "mr": "1", "title": "MR 1", "author": "ana.lima", "url": "https://gitlab.example/1",
                "likes": 2, "mine": False, "involved": True, "draft": False}
        return {**base, **extra}

    def test_a_linha_do_terminal_sai_no_idioma_escolhido(self):
        aberto = self.evento(kind="opened", key="event.opened", params={})
        self.assertEqual(monitor_report.event_line(aberto, "pt"),
                         "!1 — MR 1\nnovo MR aberto\nhttps://gitlab.example/1")
        self.assertEqual(monitor_report.event_line(aberto, "en"),
                         "!1 — MR 1\nnew MR opened\nhttps://gitlab.example/1")


    def announced(self, events, notify_result=True, gate=None, notifications=True):
        with patch_in("log", LOGGING) as log, \
             patch_in("notify", REPORTING, return_value=notify_result) as notify:
            muted = monitor_report.announce(events, notifications, "pt", gate)
        return [call.args[0] for call in log.call_args_list], notify, muted

    def test_eventos_do_mesmo_mr_saem_sob_um_cabecalho_so(self):
        eventos = [self.evento(),
                   self.evento(kind="pipeline", key="event.pipeline",
                               params={"before": "sem pipeline", "after": "#9 success"}),
                   self.evento(mr="2", title="MR 2", url="https://gitlab.example/2")]
        logs, notify, _ = self.announced(eventos)
        self.assertEqual(logs[0], "!1 — MR 1\nlikes 0 → 2\npipeline sem pipeline → #9 success\n"
                                  "https://gitlab.example/1")
        self.assertEqual(logs[1], "!2 — MR 2\nlikes 0 → 2\nhttps://gitlab.example/2")
        self.assertEqual(notify.call_args.args[1], "\n\n".join(logs))
        self.assertEqual(logs[0].count("!1 — MR 1"), 1)

    def gate(self, rules):
        return monitor.NotifyGate(monitor.parse_notify_rules(rules))

    def test_o_gate_de_aviso_corta_o_que_as_regras_barram(self):
        # O corte é ANTES de imprimir: quem o fizesse depois ainda mostraria tudo.
        poucos, muitos = self.evento(likes=1), self.evento(mr="2", title="MR 2", likes=5,
                                                           url="https://gitlab.example/2")
        logs, _, muted = self.announced([poucos, muitos], gate=self.gate({"minLikes": 3}))
        self.assertEqual(len(logs), 1)
        self.assertIn("MR 2", logs[0])
        self.assertEqual(muted, 1)

    def test_evento_barrado_nao_vai_para_a_notificacao_do_sistema(self):
        poucos, muitos = self.evento(likes=1), self.evento(mr="2", title="MR 2", likes=5,
                                                           url="https://gitlab.example/2")
        _, notify, _ = self.announced([poucos, muitos], gate=self.gate({"minLikes": 3}))
        notify.assert_called_once()
        self.assertNotIn("MR 1", notify.call_args.args[1])
        self.assertIn("MR 2", notify.call_args.args[1])

    def test_lote_inteiro_barrado_nao_notifica(self):
        _, notify, muted = self.announced([self.evento(likes=1)], gate=self.gate({"minLikes": 3}))
        notify.assert_not_called()
        self.assertEqual(muted, 1)

    def test_a_espera_so_comeca_depois_do_aviso_entregue(self):
        # Mesma razão do painel: lote não entregue volta no ciclo seguinte.
        regras = {"cooldownMinutes": 30}
        nao_entregue = self.gate(regras)
        self.announced([self.evento()], notify_result=False, gate=nao_entregue)
        logs, notify, muted = self.announced([self.evento()], gate=nao_entregue)
        self.assertEqual((len(logs), muted), (1, 0))
        notify.assert_called_once()
        # Entregue, a espera passa a valer e o segundo aviso do mesmo MR é cortado.
        entregue = self.gate(regras)
        self.announced([self.evento()], notify_result=True, gate=entregue)
        logs, notify, muted = self.announced([self.evento()], gate=entregue)
        self.assertEqual((logs, muted), ([], 1))
        notify.assert_not_called()

    def test_sem_notificacao_a_espera_nao_comeca(self):
        gate = self.gate({"cooldownMinutes": 30})
        self.announced([self.evento()], gate=gate, notifications=False)
        logs, _, muted = self.announced([self.evento()], gate=gate, notifications=False)
        self.assertEqual((len(logs), muted), (1, 0))


class ModosDeTerminalTests(unittest.TestCase):
    ENV = "GITLAB_API_URL=https://gitlab.example\nGITLAB_TOKEN=fake\n"

    def settings(self, argv=(), preferences=None):
        args = monitor.build_parser().parse_args(list(argv))
        with patch.object(monitor.sys.stdout, "isatty", return_value=False):
            return monitor.terminal_settings(args, preferences or {})

    def run_panel(self, client, settings, cycles=1):
        # Tabela e log na mesma peça: aqui o que importa é o que a pessoa vê
        # na janela, e ela vê os dois fluxos juntos.
        out = StringIO()
        with patch.object(monitor.sys, "stdout", out), \
             patch.object(monitor.sys, "stderr", out), \
             patch.object(monitor.time, "sleep", side_effect=[None] * (cycles - 1) + [KeyboardInterrupt]):
            with self.assertRaises(KeyboardInterrupt):
                monitor.show_panel(client, settings, notifications=False)
        return out.getvalue()

    def multi(self, failing=()):
        return RecordingClient({"a%2Fum": [row(1, likes=2)], "a%2Fdois": [row(2, author="bia")]}, failing)

    def run_main(self, folder, argv, client, sleeps=(KeyboardInterrupt,), preferences=None):
        (folder / ".env").write_text(self.ENV, encoding="utf-8")
        logs = []
        if preferences is not None:
            monitor_preferences.PREFERENCES_FILE.write_text(json.dumps({"version": 1, "preferences": preferences}),
                                                encoding="utf-8")
            self.addCleanup(monitor_preferences.PREFERENCES_FILE.unlink, True)
        with patch_in("ROOT", REPORTING, folder), \
             patch.object(monitor.sys, "argv", ["monitor", *argv]), \
             patch.object(monitor, "GitLab", return_value=client), \
             patch_in("log", LOGGING, side_effect=logs.append), \
             patch_in("notify", REPORTING, return_value=True) as notify, \
             patch.object(monitor.time, "sleep", side_effect=list(sleeps)), \
             patch("builtins.print"):
            code = monitor.main()
        return code, logs, notify

    def test_painel_acompanha_os_alvos_das_preferencias(self):
        # Sem posicional, os alvos guardados pelo painel web valem no terminal.
        settings = self.settings([], {"monitoredProjects": ["a%2Fum", "a%2Fdois"]})
        client = self.multi()
        out = self.run_panel(client, settings)
        self.assertEqual(client.tracked, ["a%2Fum", "a%2Fdois"])
        self.assertIn("2 aberto(s)", out)

    def test_painel_aplica_as_preferencias_de_ordem_e_filtro(self):
        settings = self.settings(["a/um", "--project", "a/dois"],
                                 {"filters": {"author": ["bia"]}})
        out = self.run_panel(self.multi(), settings)
        self.assertIn("mostrando 1 de 2", out)
        self.assertIn("bia", out)
        self.assertNotIn("ana.lima", out)

    def test_painel_nao_emite_escape_sem_terminal(self):
        out = self.run_panel(self.multi(), self.settings(["a/um"]))
        self.assertNotIn("\033", out)

    def test_monitorar_acompanha_varios_alvos(self):
        client = self.multi()
        with tempfile.TemporaryDirectory() as directory:
            code, logs, _ = self.run_main(Path(directory), ["a/um", "--project", "a/dois", "--mode", "monitorar",
                                                           "--once", "--no-notify", "--keep-history", "true"], client)
            (path,) = (Path(directory) / "gitlab-history").glob("*.json")
            stored = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(code, 0)
        self.assertEqual(sorted(stored["targets"]), ["a%2Fdois", "a%2Fum"])
        self.assertEqual(client.tracked, ["a%2Fum", "a%2Fdois"])
        self.assertIn("Monitorando a/um, a/dois", logs[0])
        self.assertIn("Referência salva (2 MR(s))", logs[1])

    def test_monitorar_usa_os_alvos_das_preferencias(self):
        client = self.multi()
        with tempfile.TemporaryDirectory() as directory:
            self.run_main(Path(directory), ["--mode", "monitorar", "--once", "--no-notify"], client,
                          preferences={"monitoredProjects": ["a%2Fum", "a%2Fdois"]})
        self.assertEqual(client.tracked, ["a%2Fum", "a%2Fdois"])

    def test_a_chave_do_historico_nao_depende_da_ordem_dos_alvos(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            for order in (["a/um", "--project", "a/dois"], ["a/dois", "--project", "a/um"]):
                self.run_main(folder, [*order, "--mode", "monitorar", "--once", "--no-notify",
                                       "--keep-history", "true"], self.multi())
            self.assertEqual(len(list((folder / "gitlab-history").glob("*.json"))), 1)

    def cycle_with(self, events, rules, notify_results=(True,)):
        """Dois ciclos de `monitorar`: a referência e depois `events`."""
        baseline = ({"a%2Fum": {"1": {}}}, [])
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / ".env").write_text(self.ENV, encoding="utf-8")
            logs = []
            with patch_in("ROOT", REPORTING, Path(directory)), \
                 patch.object(monitor.sys, "argv", ["monitor", "a/um", "--mode", "monitorar"]), \
                 patch.object(monitor, "GitLab"), patch_in("log", LOGGING, side_effect=logs.append), \
                 patch.object(monitor, "load_preferences",
                              return_value={"version": 1, "preferences": {"notifyRules": rules}}), \
                 patch.object(monitor, "collect", side_effect=[baseline, ({"a%2Fum": {"1": {}, "2": {}}}, events)]), \
                 patch_in("notify", REPORTING, side_effect=list(notify_results)) as notify, \
                 patch.object(monitor.time, "sleep", side_effect=[None, KeyboardInterrupt]):
                monitor.main()
        return logs, notify

    def test_o_resumo_do_ciclo_diz_quantos_foram_silenciados(self):
        eventos = [EventosDoTerminalTests.evento(EventosDoTerminalTests(), likes=1),
                   EventosDoTerminalTests.evento(EventosDoTerminalTests(), likes=9, mr="2", title="MR 2",
                                                 url="https://gitlab.example/2")]
        logs, notify = self.cycle_with(eventos, {"minLikes": 3})
        texto = "\n".join(logs)
        self.assertIn("1 aviso(s) silenciado(s) pelas regras", texto)
        self.assertIn("MR 2", texto)
        self.assertNotIn("!1 — MR 1", texto)
        self.assertIn("1 → 2: 2 mudança(s)", texto)
        self.assertNotIn("MR 1", notify.call_args.args[1])

    def test_monitorar_so_marca_a_espera_depois_de_entregar(self):
        eventos = [EventosDoTerminalTests.evento(EventosDoTerminalTests())]
        # Três ciclos com o mesmo evento: o aviso não entregue (False) não gasta a espera.
        baseline = ({"a%2Fum": {"1": {}}}, [])
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / ".env").write_text(self.ENV, encoding="utf-8")
            with patch_in("ROOT", REPORTING, Path(directory)), \
                 patch.object(monitor.sys, "argv", ["monitor", "a/um", "--mode", "monitorar"]), \
                 patch.object(monitor, "GitLab"), patch_in("log", LOGGING), \
                 patch.object(monitor, "load_preferences", return_value={
                     "version": 1, "preferences": {"notifyRules": {"cooldownMinutes": 30}}}), \
                 patch.object(monitor, "collect", side_effect=[baseline, (baseline[0], eventos),
                                                               (baseline[0], eventos), (baseline[0], eventos)]), \
                 patch_in("notify", REPORTING, side_effect=[False, True]) as notify, \
                 patch.object(monitor.time, "sleep", side_effect=[None, None, None, KeyboardInterrupt]):
                monitor.main()
        # 1º falhou (volta), 2º entregue, 3º cortado pela espera.
        self.assertEqual(notify.call_count, 2)

    def test_report_expoe_os_alvos_que_nao_responderam(self):
        with patch_in("log", LOGGING):
            rows, failed = monitor_report.report(self.multi(failing=["a%2Fdois"]), ["a%2Fum", "a%2Fdois"])
        self.assertEqual([item["author"] for item in rows], ["ana.lima"])
        self.assertEqual(failed, ["a%2Fdois"])

    def test_relatorio_diz_de_que_alvo_faltam_linhas(self):
        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / ".env").write_text(self.ENV, encoding="utf-8")
            printed = []
            with patch_in("ROOT", REPORTING, Path(directory)), \
                 patch.object(monitor.sys, "argv", ["monitor", "a/um", "--project", "a/dois", "--mode", "relatorio"]), \
                 patch.object(monitor, "GitLab", return_value=self.multi(failing=["a%2Fdois"])), \
                 patch_in("log", LOGGING), \
                 patch("builtins.print", side_effect=lambda *a, **k: printed.append(a[0])):
                self.assertEqual(monitor.main(), 0)
        self.assertIn("sem resposta de: a/dois", printed[0])

    # Foco de revisão 5
    def test_quando_um_alvo_falha_o_resumo_nomeia_o_que_faltou(self):
        out = self.run_panel(self.multi(failing=["a%2Fdois"]), self.settings(["a/um", "--project", "a/dois"]))
        self.assertIn("1 aberto(s)", out)
        self.assertIn("sem resposta de: a/dois", out)
        self.assertIn("ana.lima", out)

    def test_quando_todos_os_alvos_falham_o_ciclo_diz_de_quais(self):
        client = self.multi(failing=["a%2Fum", "a%2Fdois"])
        out = self.run_panel(client, self.settings(["a/um", "--project", "a/dois"]))
        self.assertIn("sem resposta de: a/um, a/dois", out)
        with tempfile.TemporaryDirectory() as directory:
            code, logs, _ = self.run_main(Path(directory), ["a/um", "--project", "a/dois", "--mode", "monitorar",
                                                           "--no-notify"], client)
        self.assertIn("sem resposta de: a/um, a/dois", "\n".join(logs))

    def test_a_ordenacao_o_sentido_e_os_filtros_chegam_ao_arranjo(self):
        # Direção, pipelines e revisão são três posições vizinhas de `arrange`:
        # trocar duas, ou omitir uma, passaria despercebido sem este teste.
        settings = self.settings(["--sort", "likes", "--direction", "asc", "--author", "ana.lima",
                                  "--pipeline", "failed", "--review", "assigned"])
        rows = [monitor_report.report_row(merge_request(1, "backend", "um", "ana.lima", 1), [])]
        with patch.object(monitor_panel, "arrange", wraps=monitor_panel.arrange) as arrange:
            monitor_panel.render_report(rows, settings)
        self.assertEqual(arrange.call_args.args,
                         (rows, "likes", ("ana.lima",), ("failed",), ("assigned",), "asc"))


if __name__ == "__main__":
    unittest.main()


class RateLimitWaitTests(unittest.TestCase):
    """A espera do 429 é PISO, nunca teto: nunca consulta mais do que o intervalo."""

    rows = []

    def run_monitor(self, argv, collect_effects, sleeps):
        esperas = []

        def sleep(seconds):
            esperas.append(seconds)
            if len(esperas) >= sleeps:
                raise KeyboardInterrupt
            return None

        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / ".env").write_text(
                "GITLAB_API_URL=https://gitlab.example\nGITLAB_TOKEN=fake\n", encoding="utf-8")
            with patch_in("ROOT", REPORTING, Path(directory)), \
                 patch.object(monitor.sys, "argv", ["monitor", *argv]), \
                 patch.object(monitor, "GitLab"), patch_in("log", LOGGING), \
                 patch.object(monitor, "acquire_lock"), \
                 patch.object(monitor, "collect", side_effect=collect_effects), \
                 patch_in("notify", REPORTING), \
                 patch.object(monitor.time, "sleep", side_effect=sleep), \
                 patch("builtins.print"):
                monitor.main()
        return esperas

    def test_429_estende_a_espera_quando_o_intervalo_e_menor(self):
        # --interval 0.5 são 30s; o GitLab pediu 120.
        esperas = self.run_monitor(
            ["g/p", "--mode", "monitorar", "--interval", "0.5", "--no-notify"],
            [monitor_gitlab.RateLimited("rate limit", 120)], sleeps=1)
        self.assertEqual(esperas, [120])

    def test_429_nao_encurta_a_espera_quando_o_intervalo_e_maior(self):
        # --interval 15 são 900s; 60 do servidor não pode acelerar a consulta.
        esperas = self.run_monitor(
            ["g/p", "--mode", "monitorar", "--interval", "15", "--no-notify"],
            [monitor_gitlab.RateLimited("rate limit", 60)], sleeps=1)
        self.assertGreater(esperas[0], 800)

    def test_a_volta_seguinte_ao_429_usa_o_intervalo_normal(self):
        esperas = self.run_monitor(
            ["g/p", "--mode", "monitorar", "--interval", "0.5", "--no-notify"],
            [monitor_gitlab.RateLimited("rate limit", 120), ({"1": {}}, [])], sleeps=2)
        self.assertEqual(esperas[0], 120)
        self.assertLessEqual(esperas[1], 30)


class NextWaitTests(unittest.TestCase):
    def test_sem_429_vale_o_intervalo(self):
        self.assertEqual(monitor_report.next_wait(900, None), 900)
        self.assertEqual(monitor_report.next_wait(900, 0), 900)

    def test_com_429_maior_vale_o_429(self):
        self.assertEqual(monitor_report.next_wait(30, 120), 120)

    def test_com_429_menor_continua_valendo_o_intervalo(self):
        self.assertEqual(monitor_report.next_wait(900, 60), 900)


class ThreadsTruncatedTests(unittest.TestCase):
    """O teto de 100 discussões por MR existe; o que não pode é ser mudo."""

    def node(self, has_next, iid=7, title="feat: importação"):
        base = rest_row_to_graphql_node(row(iid))
        base["title"] = title
        base["discussions"] = {"pageInfo": {"hasNextPage": has_next}, "nodes": []}
        return base

    def linha(self, has_next, iid=7, title="feat: importação"):
        return monitor_report.report_row(
            monitor_gitlab.graphql_row(self.node(has_next, iid, title), "https://gitlab.example"), [])


    def test_data_lista_os_mrs_truncados_na_meta(self):
        estado = monitor_panel.panel_state(["g%2Fp"], 15)
        estado["updated"] = monitor.datetime.now().astimezone()
        estado["rows"] = [self.linha(True, 7), self.linha(False, 8, "feat: outro")]
        meta = monitor_panel.panel_snapshot(estado, 0)["meta"]
        self.assertEqual(meta["truncated"], [estado["rows"][0]["mr"]])
        # O rótulo é o mesmo que a tabela mostra, não um número solto.
        self.assertIn("feat: importação", meta["truncated"][0])

    def test_meta_truncated_e_vazia_sem_truncamento(self):
        estado = monitor_panel.panel_state(["g%2Fp"], 15)
        estado["updated"] = monitor.datetime.now().astimezone()
        estado["rows"] = [self.linha(False, 8)]
        self.assertEqual(monitor_panel.panel_snapshot(estado, 0)["meta"]["truncated"], [])

    def test_mr_truncado_escondido_por_filtro_continua_na_meta(self):
        # A contagem errada não deixa de ser errada porque a linha saiu da tela.
        estado = monitor_panel.panel_state(["g%2Fp"], 15)
        estado["updated"] = monitor.datetime.now().astimezone()
        estado["rows"] = [self.linha(True, 7)]
        snapshot = monitor_panel.panel_snapshot(estado, 0, authors=["ninguem"])
        self.assertEqual(snapshot["rows"], [])
        self.assertEqual(len(snapshot["meta"]["truncated"]), 1)

    def test_o_terminal_registra_uma_linha_com_os_mrs_truncados(self):
        client = Client([row(7)], [])
        registros = []
        with patch.object(client, "track", return_value=(
                [self.node(True)], {"7": self.node(True)}, set(), None)), \
             patch_in("log", LOGGING, side_effect=registros.append):
            monitor_report.scan(client, ["g%2Fp"])
        truncados = [item for item in registros if "100 discussion" in item]
        self.assertEqual(len(truncados), 1)
        self.assertIn("feat: importação", truncados[0])


class JsonFormatTests(unittest.TestCase):
    """`--format json` existe para um script ler a passagem sem raspar texto."""

    def linha(self, iid=1, title="feat: importação", likes=2):
        return monitor_report.report_row(
            {"iid": iid, "state": "opened", "upvotes": likes,
             "created_at": "2026-10-19T10:00:00Z", "title": title,
             "author": {"username": "geovana.medeiros"},
             "head_pipeline": {"id": 1, "status": "success"},
             "web_url": f"https://gitlab.example/g/p/-/merge_requests/{iid}"}, [])

    def test_relatorio_json_traz_as_linhas_serializadas(self):
        linhas = [self.linha(1), self.linha(2)]
        saida = json.loads(monitor.json_report(linhas, [], 2))
        self.assertEqual([item["cells"]["mr"]["label"].split()[1] for item in saida["rows"]],
                         ["#1", "#2"])

    def test_relatorio_json_lista_os_alvos_que_falharam(self):
        saida = json.loads(monitor.json_report([], ["grupo/projeto"], 2))
        self.assertEqual(saida["failed"], ["grupo/projeto"])
        self.assertEqual(saida["rows"], [])

    def test_relatorio_json_carimba_a_hora(self):
        saida = json.loads(monitor.json_report([], [], 2))
        # Só precisa ser ISO legível por quem consome.
        self.assertIsInstance(datetime.fromisoformat(saida["generated_at"]), datetime)

    def test_titulo_com_aspas_e_controle_sai_em_json_valido(self):
        # serialize_row não higieniza o título (só log() o faz): o caractere
        # chega cru ao json.dumps, que o escapa. O valor volta inteiro.
        bruto = 'feat: "a" \\ b \x07 c'
        saida = json.loads(monitor.json_report([self.linha(title=bruto)], [], 2))
        self.assertIn(bruto, saida["rows"][0]["cells"]["mr"]["label"])

    def test_a_saida_json_e_uma_linha_so(self):
        # Saída de máquina é uma peça por linha, não um documento indentado.
        self.assertNotIn("\n", monitor.json_report([self.linha()], [], 2))

    def test_o_destaque_de_likes_chega_a_serializacao(self):
        com = json.loads(monitor.json_report([self.linha(likes=5)], [], 2))
        sem = json.loads(monitor.json_report([self.linha(likes=5)], [], 0))
        self.assertNotEqual(com["rows"][0]["cells"]["likes"]["tone"],
                            sem["rows"][0]["cells"]["likes"]["tone"])

    def test_json_de_eventos_conta_os_silenciados(self):
        eventos = [{"kind": "likes", "text": "x", "mr": "p:1"}]
        saida = json.loads(monitor.json_events(eventos, muted=3))
        self.assertEqual(saida["events"], eventos)
        self.assertEqual(saida["changes"], 1)
        self.assertEqual(saida["muted"], 3)
        self.assertIsInstance(datetime.fromisoformat(saida["generated_at"]), datetime)

    def test_formato_padrao_e_texto(self):
        self.assertEqual(monitor.build_parser().parse_args(["g/p"]).format, "text")

    def recusa(self, *argumentos):
        """Roda `main()` com estes argumentos e devolve o texto do erro."""
        erro = StringIO()
        with patch.object(monitor.sys, "argv", ["gitlab_monitor.py", *argumentos]), \
             patch.object(sys, "stderr", erro):
            with self.assertRaises(SystemExit):
                monitor.main()
        return erro.getvalue()

    def test_formato_json_no_modo_web_e_recusado(self):
        self.assertIn("--format json", self.recusa("g/p", "--mode", "web", "--format", "json"))

    def test_formato_json_no_painel_do_terminal_e_recusado(self):
        self.assertIn("--format json", self.recusa("g/p", "--mode", "painel", "--format", "json"))

    def test_formato_json_em_monitorar_sem_once_e_recusado(self):
        self.assertIn("--format json",
                      self.recusa("g/p", "--mode", "monitorar", "--format", "json"))


class JsonOnceTests(unittest.TestCase):
    """`--once --format json` precisa imprimir a peça, e só ela, no stdout."""

    def rodar(self, eventos):
        pasta = tempfile.TemporaryDirectory()
        self.addCleanup(pasta.cleanup)
        raiz = Path(pasta.name)
        (raiz / ".env").write_text(
            "GITLAB_API_URL=https://gitlab.example\nGITLAB_TOKEN=fake-local-token\n",
            encoding="utf-8")
        saida, erro = StringIO(), StringIO()
        # `log` NÃO é dublado de propósito: é ele que contaminava o stdout, e
        # dublá-lo faria o teste afirmar uma pureza que o comando não tem.
        with patch_in("ROOT", REPORTING, raiz), \
             patch.object(monitor.sys, "argv",
                          ["gitlab_monitor.py", "a/um", "--mode", "monitorar", "--once",
                           "--no-notify", "--no-prefs", "--format", "json"]), \
             patch.object(monitor, "GitLab"), \
             patch.object(monitor_report, "scan",
                          return_value=({"a%2Fum": {"1": {}}}, eventos, [], [])), \
             patch.object(monitor.sys, "stdout", saida), \
             patch.object(monitor.sys, "stderr", erro):
            codigo = monitor.main()
        self.erro = erro.getvalue()
        return codigo, saida.getvalue()

    def test_imprime_so_a_linha_de_json(self):
        evento = {"kind": "likes", "text": "x", "mr": "a/um:1", "title": "t",
                  "author": "g", "url": "https://gitlab.example", "likes": 2,
                  "mine": False, "involved": False, "draft": False}
        codigo, texto = self.rodar([evento])
        self.assertEqual(codigo, 0)
        self.assertEqual(len(texto.strip().splitlines()), 1)
        self.assertEqual(json.loads(texto)["events"], [evento])

    def test_o_diagnostico_vai_para_o_stderr(self):
        # O comando tem de poder ser canalizado para o `jq`: tudo que não é a
        # peça de JSON sai pelo stderr.
        _, texto = self.rodar([])
        self.assertEqual(len(texto.strip().splitlines()), 1)
        json.loads(texto)
        self.assertIn("a/um", self.erro)

    def test_passagem_sem_evento_tambem_imprime(self):
        # "Nada mudou" é uma resposta, e quem consome precisa dela.
        codigo, texto = self.rodar([])
        self.assertEqual(codigo, 0)
        self.assertEqual(json.loads(texto)["changes"], 0)


class ReviewFixTests(IsolatedRoot, unittest.TestCase):
    """O que a revisão da branch encontrou, pinado para não voltar."""

    def setUp(self):
        self.raiz = self.isolar_root()


    def test_valueerror_no_ciclo_do_painel_vira_erro_na_tela(self):
        """A thread não morre calada: o painel precisa dizer que parou."""
        pronto, caixa, voltas = threading.Event(), {}, {"n": 0}
        real = monitor_panel.panel_state

        def fabricar(*args, **options):
            caixa["estado"] = real(*args, **options)
            return caixa["estado"]

        def varredura(*args, **options):
            voltas["n"] += 1
            if voltas["n"] > 1:
                pronto.set()
                return {}, [], [], []
            raise ValueError("chave fora do formato")

        class Server:
            def __init__(self, address, handler):
                self.server_port = address[1]

            def serve_forever(self):
                pronto.wait(5)
                raise KeyboardInterrupt

            def server_close(self):
                pass

        with patch.object(monitor_web, "ThreadingHTTPServer", Server), \
             patch.object(monitor_web, "panel_state", side_effect=fabricar), \
             patch.object(monitor_web, "scan", side_effect=varredura), \
             patch.object(monitor_web, "next_wait", return_value=0.01), \
             patch_in("log", LOGGING):
            with self.assertRaises(KeyboardInterrupt):
                monitor_web.serve_panel(Mock(), ["g%2Fp"], 15, 8765, "https://g/api/v4")

        # Deu a segunda volta: a thread sobreviveu ao ValueError.
        self.assertGreater(voltas["n"], 1)
