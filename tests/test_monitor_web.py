"""O servidor do painel: estáticos, rotas, a volta de coleta e o fechamento."""

import copy
import json
import shutil
import sys
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gitlab_fixtures import (
    LOGGING,
    REPORTING,
    IsolatedRoot,
    RowSamples,
    fake_gitlab,
    patch_in,
)

import gitlab_monitor as monitor
import monitor_gitlab
import monitor_io
import monitor_panel
import monitor_preferences
import monitor_report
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


def served_path(path):
    """Caminho, relativo ao build, que o servidor serviria para `path`;
    None quando ele responderia 404. Sem subir servidor HTTP."""
    target = monitor_web.page_fallback(path)
    return None if target is None else target.relative_to(monitor_web.FRONTEND_DIST).as_posix()


class WebTests(RowSamples, IsolatedRoot, unittest.TestCase):
    rows = None

    def setUp(self):
        self.isolar_root()
        self.rows = [monitor_report.report_row(
            {"iid": 199, "state": "opened", "upvotes": 2, "created_at": "2026-10-19T10:00:00Z",
             "title": 'cadastro & <script>alert("x")</script>',
             "author": {"username": "geovana.medeiros"},
             "head_pipeline": {"id": 1, "status": "failed"},
             "web_url": "https://gitlab.example/g/poc-sdd-backend/-/merge_requests/199"}, [])]

    def test_data_route_reads_the_review_parameter(self):
        state = monitor_panel.panel_state(["g%2Fp"], 15)
        state["rows"] = self.review_sample()
        state["updated"] = monitor.datetime.now().astimezone()
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            monitor_web.panel_handler(state, "https://gitlab.example/api/v4", threading.Event()))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            host, port = server.server_address
            def fetch(query):
                connection = HTTPConnection(host, port, timeout=5)
                connection.request("GET", "/data?" + query)
                payload = json.loads(connection.getresponse().read().decode("utf-8"))
                connection.close()
                return payload
            self.assertEqual(len(fetch("since=0&review=assigned")["rows"]), 1)
            self.assertEqual(len(fetch("since=0&review=reviewing")["rows"]), 1)
            self.assertEqual(len(fetch("since=0&review=unassigned")["rows"]), 1)
            self.assertEqual(len(fetch("since=0&review=qualquer")["rows"]), 4)
            self.assertEqual(
                len(fetch("since=0&review=assigned&review=reviewing")["rows"]), 2)
        finally:
            server.shutdown()
            server.server_close()

    def test_data_route_applies_sort_and_filter_from_the_query(self):
        state = monitor_panel.panel_state(["g%2Fp"], 15)
        state["rows"] = self.sample()
        state["updated"] = monitor.datetime.now().astimezone()
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            monitor_web.panel_handler(state, "https://gitlab.example/api/v4", threading.Event()))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            host, port = server.server_address
            def fetch(query):
                connection = HTTPConnection(host, port, timeout=5)
                connection.request("GET", "/data?" + query)
                payload = json.loads(connection.getresponse().read().decode("utf-8"))
                connection.close()
                return payload
            todos = fetch("since=0")
            self.assertEqual(len(todos["rows"]), 3)
            self.assertEqual(todos["meta"]["shown"], 3)
            self.assertEqual(todos["meta"]["total"], 3)
            filtrado = fetch("since=0&author=ana.lima")
            self.assertEqual(len(filtrado["rows"]), 2)
            self.assertEqual((filtrado["meta"]["shown"], filtrado["meta"]["total"]), (2, 3))
            # Filtro não encolhe as opções oferecidas.
            self.assertEqual(len(filtrado["filters"]["authors"]), 2)
            # Ordenação desconhecida não derruba a rota: cai no padrão.
            self.assertEqual(fetch("since=0&sort=inventado")["rows"],
                             fetch("since=0&sort=recent")["rows"])
            # O valor guardado pela versão anterior também cai no padrão.
            self.assertEqual(fetch("since=0&sort=recente")["rows"],
                             fetch("since=0&sort=recent")["rows"])
            vazio = fetch("since=0&author=ninguem")
            self.assertEqual(vazio["emptyMessage"],
                             {"key": "empty-filter", "label": "Nenhum MR corresponde aos filtros."})
            # Multi-seleção: query string repetida soma os dois autores, não
            # restringe à interseção.
            dois_autores = fetch("since=0&author=ana.lima&author=bia.sa")
            self.assertEqual(len(dois_autores["rows"]), 3)
            dois_pipelines = fetch("since=0&pipeline=failed&pipeline=success")
            self.assertEqual(len(dois_pipelines["rows"]), 2)
            # O sentido pedido chega ao arrange: sem isso, a seta do cabeçalho
            # troca na tela e a lista volta igual, que é como a falha aparece.
            natural = [row["cells"]["mr"]["label"] for row in fetch("since=0&sort=mr")["rows"]]
            invertida = [row["cells"]["mr"]["label"]
                         for row in fetch("since=0&sort=mr&direction=desc")["rows"]]
            self.assertEqual(invertida, list(reversed(natural)))
            # O sentido natural de "mr" é asc: pedi-lo não muda nada.
            self.assertEqual([row["cells"]["mr"]["label"]
                              for row in fetch("since=0&sort=mr&direction=asc")["rows"]],
                             natural)
            # Sentido que não existe cai no natural, em vez de derrubar a rota.
            self.assertEqual([row["cells"]["mr"]["label"]
                              for row in fetch("since=0&sort=mr&direction=inventado")["rows"]],
                             natural)
        finally:
            server.shutdown()
            server.server_close()

    @unittest.skipUnless((monitor_web.FRONTEND_DIST / "index.html").is_file(),
                        "requer o build do frontend (make front-build)")
    def test_caminho_de_pagina_cai_no_index_do_build(self):
        # /settings não é arquivo: recarregar a página não pode dar 404.
        self.assertEqual(served_path("/settings"), "index.html")

    @unittest.skipUnless((monitor_web.FRONTEND_DIST / "index.html").is_file(),
                        "requer o build do frontend (make front-build)")
    def test_caminho_de_arquivo_inexistente_continua_404(self):
        self.assertIsNone(served_path("/assets/i18n/xx.json"))

    @unittest.skipUnless((monitor_web.FRONTEND_DIST / "index.html").is_file(),
                        "requer o build do frontend (make front-build)")
    def test_server_serves_the_build_and_page_routes(self):
        state = monitor_panel.panel_state(["g%2Fp"], 15)
        state["rows"] = self.rows
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            monitor_web.panel_handler(state, "https://gitlab.example/api/v4", threading.Event()))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            host, port = server.server_address[0], server.server_address[1]
            # "/" e "/index.html" servem o build do Angular (frontend/dist/...);
            # quem monta a página com os dados é o Angular, consumindo /data.
            for path in ("/", "/index.html"):
                with self.subTest(path=path):
                    connection = HTTPConnection(host, port, timeout=5)
                    connection.request("GET", path)
                    response = connection.getresponse()
                    self.assertEqual(response.status, 200)
                    self.assertIn("<app-root>", response.read().decode("utf-8"))
                    connection.close()
            connection = HTTPConnection(host, port, timeout=5)
            connection.request("GET", "/data")
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            self.assertIn("BE #199", response.read().decode("utf-8"))
            connection.close()
            # "/../gitlab_monitor.py" tenta escapar de FRONTEND_DIST: bloqueado.
            # "/outra" não tem ponto: é rota do Angular, então cai no index.
            connection = HTTPConnection(host, port, timeout=5)
            connection.request("GET", "/outra")
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            self.assertIn("<app-root>", response.read().decode("utf-8"))
            connection.close()
            for path in ("/assets/i18n/xx.json", "/../gitlab_monitor.py"):
                with self.subTest(path=path):
                    connection = HTTPConnection(host, port, timeout=5)
                    connection.request("GET", path)
                    response = connection.getresponse()
                    self.assertEqual(response.status, 404)
                    connection.close()
        finally:
            server.shutdown()
            server.server_close()

    def settings_request(self, state, payload, headers=None, body=None,
                         path="/settings", wake=None):
        base = "https://gitlab.example/api/v4"
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            monitor_web.panel_handler(state, base, wake or threading.Event()))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            host, port = server.server_address
            connection = HTTPConnection(host, port, timeout=5)
            data = body if body is not None else json.dumps(payload)
            connection.request("POST", path, body=data,
                               headers=headers or {"Content-Type": "application/json"})
            response = connection.getresponse()
            texto = response.read().decode("utf-8")
            # 404 vem do BaseHTTPRequestHandler, em HTML: devolve o texto cru.
            try:
                corpo = json.loads(texto)
            except ValueError:
                corpo = texto
            result = (response.status, corpo)
            connection.close()
            return result
        finally:
            server.shutdown()
            server.server_close()

    def test_refresh_wakes_the_cycle_without_touching_the_target(self):
        # Consulta manual: encurta a espera do laço, não abre coleta própria.
        state = monitor_panel.panel_state(["alvo%2Fp"], 15)
        wake = threading.Event()
        status, data = self.settings_request(state, {}, path="/refresh", wake=wake)
        self.assertEqual((status, data), (200, {"ok": True}))
        self.assertTrue(wake.is_set())
        # O alvo e o intervalo seguem intactos: o botão só adianta o ciclo.
        self.assertEqual((state["targets"], state["interval"]), (["alvo%2Fp"], 15))

    def test_refresh_refuses_cross_origin_and_non_json_requests(self):
        state = monitor_panel.panel_state(["alvo%2Fp"], 15)
        wake = threading.Event()
        foreign, _ = self.settings_request(
            state, {}, headers={"Content-Type": "application/json",
                                "Origin": "http://evil.example"},
            path="/refresh", wake=wake)
        form, _ = self.settings_request(
            state, {}, headers={"Content-Type": "application/x-www-form-urlencoded"},
            path="/refresh", wake=wake)
        self.assertEqual((foreign, form), (403, 415))
        # Recusada, a requisição não pode ter adiantado o ciclo.
        self.assertFalse(wake.is_set())

    def test_unknown_post_paths_stay_unhandled(self):
        state = monitor_panel.panel_state(["alvo%2Fp"], 15)
        status, _ = self.settings_request(state, {}, path="/qualquer")
        self.assertEqual(status, 404)

    def test_settings_override_env_values_only_in_memory(self):
        state = monitor_panel.panel_state(["antigo%2Fprojeto"], 15)
        with patch_in("log", LOGGING):
            status, _ = self.settings_request(
                state, {"projects": ["novo/projeto"], "interval": "3"})
        self.assertEqual(status, 200)
        self.assertEqual(state["targets"], ["novo%2Fprojeto"])
        self.assertEqual(state["interval"], 3)
        # Trocar de alvo zera a referência para não comparar projetos diferentes.
        self.assertEqual((state["rows"], state["updated"], state["events"]), ([], None, []))

    def test_settings_do_not_write_to_the_env_file(self):
        with tempfile.TemporaryDirectory() as directory:
            env = Path(directory) / ".env"
            original = "GITLAB_API_URL=https://gitlab.example\nGITLAB_TOKEN=fake\nPROJECT=antigo/p\nINTERVAL=15\n"
            env.write_text(original, encoding="utf-8")
            state = monitor_panel.panel_state(["antigo%2Fp"], 15)
            with patch_in("ROOT", REPORTING, Path(directory)), patch_in("log", LOGGING):
                self.settings_request(state, {"projects": ["novo/p"], "interval": "2"})
            self.assertEqual(env.read_text(encoding="utf-8"), original)

    def test_settings_reject_invalid_values_and_keep_the_previous_target(self):
        cases = ({"projects": [], "interval": "5"},
                 {"projects": ["sem-barra-nem-id"], "interval": "5"},
                 {"projects": ["g/p"], "interval": "zero"},
                 {"projects": ["g/p"], "interval": "0"},
                 {"projects": ["g/p"], "interval": "-4"},
                 {"projects": ["https://outro.example/g/p"], "interval": "5"})
        for payload in cases:
            with self.subTest(payload=payload):
                state = monitor_panel.panel_state(["antigo%2Fp"], 15)
                with patch_in("log", LOGGING):
                    status, data = self.settings_request(state, payload)
                self.assertEqual(status, 400)
                self.assertTrue(data["error"])
                # O painel é pt-BR: é pelo code que ele escolhe o texto.
                self.assertIn(data["code"], ("no-targets", "invalid-target",
                                             "invalid-interval", "interval-not-positive"))
                self.assertEqual((state["targets"], state["interval"]), (["antigo%2Fp"], 15))

    def test_serve_panel_varre_uma_copia_da_lista_do_estado(self):
        # Mutar no lugar a lista guardada no estado não pode mudar o que o
        # ciclo já recebeu para varrer.
        calls, box, done = [], {}, threading.Event()
        original = monitor_panel.panel_state

        def capture(targets, interval):
            box["state"] = original(targets, interval)
            return box["state"]

        def scan(client, targets, previous):
            calls.append(targets)
            with box["state"]["lock"]:
                if len(calls) == 1:
                    box["state"]["targets"] = ["g%2Fq"]  # alvo novo: o ciclo o adota
                elif len(calls) == 2:
                    box["state"]["targets"].append("mutada")  # no lugar, sem trocar a lista
            if len(calls) == 3:
                done.set()
            return ({}, [], [], [])

        class Server:
            def __init__(self, address, handler):
                self.server_port = address[1]

            def serve_forever(self):
                done.wait(8)
                raise KeyboardInterrupt

            def server_close(self):
                pass

        with patch.object(monitor_web, "ThreadingHTTPServer", Server), \
             patch.object(monitor_web, "panel_handler"), patch.object(monitor_web, "announce"), \
             patch.object(monitor_web, "panel_state", side_effect=capture), \
             patch.object(monitor_web, "scan", side_effect=scan), patch_in("log", LOGGING):
            with self.assertRaises(KeyboardInterrupt):
                monitor_web.serve_panel(Mock(), ["g%2Fp"], 0.001, 8765)
        self.assertEqual(calls[1], ["g%2Fq"])

    def test_serve_panel_compara_alvos_por_valor_e_copia_a_lista(self):
        # Uma lista nova com o mesmo conteúdo não recomeça a referência, e
        # mutar a lista do estado não muda o que o ciclo em curso varre.
        calls, box, done = [], {}, threading.Event()
        original = monitor_panel.panel_state

        def capture(targets, interval):
            box["state"] = original(targets, interval)
            return box["state"]

        def scan(client, targets, previous):
            calls.append((targets, previous))
            if len(calls) == 1:
                with box["state"]["lock"]:
                    box["state"]["targets"] = ["g%2Fp"]  # mesmo valor, outra identidade
            elif len(calls) == 2:
                done.set()
            return ({"g%2Fp": {"1": {}}}, [], [], [])

        class Server:
            def __init__(self, address, handler):
                self.server_port = address[1]

            def serve_forever(self):
                done.wait(5)
                raise KeyboardInterrupt

            def server_close(self):
                pass

        with patch.object(monitor_web, "ThreadingHTTPServer", Server), \
             patch.object(monitor_web, "panel_handler"), patch.object(monitor_web, "announce"), \
             patch.object(monitor_web, "panel_state", side_effect=capture), \
             patch.object(monitor_web, "scan", side_effect=scan), patch_in("log", LOGGING):
            with self.assertRaises(KeyboardInterrupt):
                monitor_web.serve_panel(Mock(), ["g%2Fp"], 0.001, 8765)
        self.assertEqual(calls[0][1], None)
        # Mesmo conteúdo em outra lista: a referência da primeira passagem segue.
        self.assertEqual(calls[1][1], {"g%2Fp": {"1": {}}})

    def test_serve_panel_carimba_no_estado_o_alvo_que_falhou(self):
        # Ciclo parcial: o painel continua "ok" (as linhas que vieram valem),
        # mas precisa dizer de quais alvos as linhas estão faltando.
        box, done = {}, threading.Event()
        original = monitor_panel.panel_state

        def capture(targets, interval):
            box["state"] = original(targets, interval)
            return box["state"]

        voltas = {"n": 0}

        def scan(client, targets, previous):
            # Solta a thread principal só na passagem seguinte: soltar na
            # entrada desta deixava o teste conferir o estado antes de o ciclo
            # o escrever, e a corrida só aparecia sob carga.
            voltas["n"] += 1
            if voltas["n"] > 1:
                done.set()
            return ({"g%2Fp": {"1": {}}}, [], [], ["groups/g"])

        class Server:
            def __init__(self, address, handler):
                self.server_port = address[1]

            def serve_forever(self):
                done.wait(5)
                raise KeyboardInterrupt

            def server_close(self):
                pass

        with patch.object(monitor_web, "ThreadingHTTPServer", Server), \
             patch.object(monitor_web, "panel_handler"), patch.object(monitor_web, "announce"), \
             patch.object(monitor_web, "panel_state", side_effect=capture), \
             patch.object(monitor_web, "scan", side_effect=scan), patch_in("log", LOGGING):
            with self.assertRaises(KeyboardInterrupt):
                monitor_web.serve_panel(Mock(), ["g%2Fp", "groups/g"], 0.001, 8765)
        state = box["state"]
        self.assertEqual(state["failed"], ["groups/g"])
        self.assertIsNone(state["error"])
        snapshot = monitor_panel.panel_snapshot(state, 0)
        self.assertEqual(snapshot["meta"]["failed"], ["groups/g"])

    def test_settings_refuse_cross_origin_and_non_json_requests(self):
        state = monitor_panel.panel_state(["antigo%2Fp"], 15)
        with patch_in("log", LOGGING):
            foreign, _ = self.settings_request(
                state, {"projects": ["g/p"], "interval": "5"},
                headers={"Content-Type": "application/json", "Origin": "https://malicioso.example"})
            form, _ = self.settings_request(
                state, None, headers={"Content-Type": "application/x-www-form-urlencoded"},
                body="projects=g/p&interval=5")
        self.assertEqual((foreign, form), (403, 415))
        self.assertEqual(state["targets"], ["antigo%2Fp"])

    def test_web_mode_never_uses_the_system_notifier(self):
        avisos = []
        pronto = threading.Event()

        class Server:
            def __init__(self, address, handler):
                self.server_port = address[1]

            def serve_forever(self):
                pronto.wait(5)
                raise KeyboardInterrupt

            def server_close(self):
                pass

        def registrar(events, notifications=True, language="pt", gate=None):
            avisos.append(notifications)
            pronto.set()

        with patch.object(monitor_web, "ThreadingHTTPServer", Server), \
             patch.object(monitor_web, "announce", side_effect=registrar), \
             patch.object(monitor_web, "scan", return_value=({}, [{"kind": "left", "text": "evento"}], [], [])), \
             patch_in("notify", REPORTING) as notify, patch_in("log", LOGGING):
            with self.assertRaises(KeyboardInterrupt):
                monitor_web.serve_panel(Mock(), ["g%2Fp"], 15, 8765)
        # Quem avisa na tela é o navegador; o notificador do sistema fica fora.
        self.assertTrue(avisos)
        self.assertNotIn(True, avisos)
        notify.assert_not_called()

    def test_serve_panel_passes_its_client_to_the_handler(self):
        # Sem o client, GET /projects responderia 503 no painel real.
        client = Mock()

        class Server:
            def __init__(self, address, handler):
                self.server_port = address[1]

            def serve_forever(self):
                raise KeyboardInterrupt

            def server_close(self):
                pass

        with patch.object(monitor_web, "ThreadingHTTPServer", Server), \
             patch.object(monitor_web, "panel_handler") as handler, \
             patch.object(monitor_web, "scan", return_value=({}, [], [], [])), \
             patch_in("log", LOGGING):
            with self.assertRaises(KeyboardInterrupt):
                monitor_web.serve_panel(client, ["g%2Fp"], 15, 8765)
        self.assertIs(handler.call_args.args[3], client)

    def test_server_binds_only_to_loopback(self):
        captured = {}

        class Server:
            def __init__(self, address, handler):
                captured["address"] = address
                self.server_port = address[1]

            def serve_forever(self):
                raise KeyboardInterrupt

            def server_close(self):
                pass

        with patch.object(monitor_web, "ThreadingHTTPServer", Server), \
             patch.object(monitor_web, "scan", return_value=({}, [], [], [])), patch_in("log", LOGGING):
            with self.assertRaises(KeyboardInterrupt):
                monitor_web.serve_panel(Mock(), ["g%2Fp"], 15, 8765)
        self.assertEqual(captured["address"], ("127.0.0.1", 8765))


class PreferencesRouteTests(unittest.TestCase):

    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.file = self.dir / "preferences.json"
        patcher = patch.object(monitor_preferences, "PREFERENCES_FILE", self.file)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(shutil.rmtree, self.dir, True)

    def http(self, method, path, payload=None, headers=None, body=None, client=None):
        state = monitor_panel.panel_state(["alvo%2Fp"], 15)
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            monitor_web.panel_handler(state, "https://gitlab.example/api/v4",
                                  threading.Event(), client))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            host, port = server.server_address
            connection = HTTPConnection(host, port, timeout=5)
            data = body if body is not None else (
                json.dumps(payload) if payload is not None else None)
            connection.request(method, path, body=data, headers=headers or {})
            response = connection.getresponse()
            text = response.read().decode("utf-8")
            try:
                parsed = json.loads(text)
            except ValueError:
                parsed = text
            connection.close()
            return response.status, parsed
        finally:
            server.shutdown()
            server.server_close()

    def test_post_rejects_nan_and_infinity_with_400(self):
        headers = {"Content-Type": "application/json"}
        for literal in ("NaN", "Infinity", "-Infinity"):
            status, data = self.http(
                "POST", "/preferences", headers=headers,
                body='{"version": 1, "preferences": {"rowRules": [%s]}}' % literal)
            self.assertEqual(status, 400)
            self.assertIn("error", data)
        self.assertFalse(self.file.exists())

    def test_get_projects_com_resposta_malformada_responde_502(self):
        client = fake_gitlab(projects=[{"sem_caminho": 1}])
        status, body = self.http("GET", "/projects", client=client)
        self.assertEqual(status, 502)
        self.assertEqual(list(body), ["error"])

    def test_get_projects_com_linha_que_nao_e_dict_responde_502(self):
        # `row["full_path"]` levanta TypeError, não KeyError: sem ele na tupla
        # do except, a resposta morria no meio.
        client = fake_gitlab(groups=["texto"])
        status, body = self.http("GET", "/projects", client=client)
        self.assertEqual(status, 502)
        self.assertEqual(list(body), ["error"])

    def test_get_projects_devolve_a_lista(self):
        client = fake_gitlab(projects=[{"path_with_namespace": "g/b"}],
                                  groups=[{"full_path": "g"}])
        status, body = self.http("GET", "/projects", client=client)
        self.assertEqual(status, 200)
        self.assertEqual(body["targets"][0]["kind"], "group")

    def test_get_projects_sem_cliente_responde_503(self):
        status, body = self.http("GET", "/projects")
        self.assertEqual((status, body), (503, {"error": "Listing unavailable."}))

    def test_get_projects_com_falha_de_rede_responde_502_sem_vazar_o_token(self):
        message = "Connection to GitLab failed; previous state preserved."
        status, body = self.http("GET", "/projects", client=fake_gitlab(error=message))
        self.assertEqual((status, body), (502, {"error": message}))
        self.assertNotIn("token-de-teste", json.dumps(body))

    def test_post_deeply_nested_body_is_400(self):
        status, _ = self.http("POST", "/preferences",
                              headers={"Content-Type": "application/json"},
                              body="[" * 100000)
        self.assertEqual(status, 400)

    def test_oversized_post_closes_the_connection(self):
        state = monitor_panel.panel_state(["alvo%2Fp"], 15)
        server = ThreadingHTTPServer(
            ("127.0.0.1", 0),
            monitor_web.panel_handler(state, "https://gitlab.example/api/v4", threading.Event()))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            host, port = server.server_address
            connection = HTTPConnection(host, port, timeout=5)
            connection.request("POST", "/preferences",
                               body="x" * (monitor_preferences.PREFERENCES_MAX_BYTES + 1),
                               headers={"Content-Type": "application/json"})
            response = connection.getresponse()
            response.read()
            self.assertEqual(response.status, 413)
            self.assertEqual(response.getheader("Connection"), "close")
            connection.close()
        finally:
            server.shutdown()
            server.server_close()

    def test_post_preferences_reports_a_write_failure(self):
        with patch.object(monitor_preferences, "save", side_effect=OSError("disk full")), \
                patch_in("log", LOGGING) as log:
            status, data = self.http(
                "POST", "/preferences", {"version": 1, "preferences": {"theme": "dark"}},
                headers={"Content-Type": "application/json"})
        self.assertEqual(status, 500)
        self.assertIn("error", data)
        self.assertNotIn("disk full", json.dumps(data))
        self.assertIn("OSError", log.call_args.args[0])

    def test_get_and_post_preferences_over_http(self):
        status, _ = self.http(
            "POST", "/preferences", {"version": 1, "preferences": {"density": "compact"}},
            headers={"Content-Type": "application/json"})
        self.assertEqual(status, 200)
        status, data = self.http("GET", "/preferences")
        self.assertEqual(status, 200)
        self.assertEqual(data["version"], 1)
        self.assertEqual(data["preferences"], {"density": "compact"})
        self.assertEqual(data["file"], "user-data/preferences.json")

    def test_post_preferences_guards(self):
        json_header = {"Content-Type": "application/json"}
        valid = {"version": 1, "preferences": {"theme": "dark"}}
        foreign, _ = self.http("POST", "/preferences", valid, headers={
            **json_header, "Origin": "http://evil.example"})
        plain, _ = self.http("POST", "/preferences", valid,
                             headers={"Content-Type": "text/plain"})
        big, _ = self.http("POST", "/preferences", headers=json_header,
                           body="x" * (monitor_preferences.PREFERENCES_MAX_BYTES + 1))
        bad, data = self.http("POST", "/preferences", {"version": 9}, headers=json_header)
        self.assertEqual((foreign, plain, big, bad), (403, 415, 413, 400))
        self.assertIn("error", data)
        self.assertFalse(self.file.exists())

    @unittest.skipUnless((monitor_web.FRONTEND_DIST / "index.html").is_file(), "sem build")
    def test_served_index_carries_the_saved_theme(self):
        monitor_preferences.store_preferences({"version": 1, "preferences": {"theme": "dark"}})
        status, body = self.http("GET", "/settings")
        self.assertEqual(status, 200)
        self.assertIn('data-theme-choice="dark"', body)


class PanelRateLimitTests(IsolatedRoot, unittest.TestCase):
    def setUp(self):
        self.isolar_root()

    def test_painel_web_adia_a_volta_seguinte_depois_de_um_429(self):
        esperas, pronto = [], threading.Event()

        def espera(base, rate_limit_wait):
            esperas.append((base, rate_limit_wait))
            if len(esperas) >= 2:
                pronto.set()
            # Curta, não zero: o laço roda até o `stop` chegar, e zero aqui
            # seria espera ocupada enquanto a thread principal encerra.
            return 0.01

        class Server:
            def __init__(self, address, handler):
                self.server_port = address[1]

            def serve_forever(self):
                # Segura a thread principal até o refresh dar as duas voltas.
                pronto.wait(5)
                raise KeyboardInterrupt

            def server_close(self):
                pass

        # As duas voltas que o teste observa e, depois delas, voltas vazias até
        # o `stop` chegar: uma lista que se esgota mataria a thread com
        # StopIteration e sujaria a saída do teste.
        passes = [monitor_gitlab.RateLimited("rate limit", 120)]

        def varredura(*args, **options):
            if passes:
                falha = passes.pop()
                raise falha
            return {}, [], [], []

        with patch.object(monitor_web, "ThreadingHTTPServer", Server), \
             patch.object(monitor_web, "scan", side_effect=varredura), \
             patch.object(monitor_web, "next_wait", side_effect=espera), \
             patch_in("log", LOGGING):
            with self.assertRaises(KeyboardInterrupt):
                monitor_web.serve_panel(Mock(), ["g%2Fp"], 15, 8765)

        # Primeira volta: falhou com 429, e a espera leva os 120 pedidos.
        self.assertEqual(esperas[0], (900, 120))
        # Segunda: deu certo, e a espera volta a ser só o intervalo.
        self.assertEqual(esperas[1], (900, None))


class PanelReferenceTests(IsolatedRoot, unittest.TestCase):
    """O painel web perdia a referência ao reiniciar: tudo virava novidade."""

    BASE = "https://gitlab.example/api/v4"

    def setUp(self):
        self.raiz = self.isolar_root()

    def referencia(self, alvos, conteudo):
        caminho = monitor_report.panel_history_path(self.BASE, alvos)
        monitor_io.save(caminho, {"version": 3, "checked_at": "2026-12-02T10:00:00",
                                  "targets": conteudo})
        return caminho


    # --- O ciclo do painel ---------------------------------------------

    def rodar(self, alvos, varredura, voltas=1):
        """Roda `serve_panel` até `voltas` passagens, e devolve o estado."""
        pronto, estado = threading.Event(), {}
        contagem = {"n": 0}

        def contar(*args, **options):
            contagem["n"] += 1
            # Solta a thread principal só quando a passagem SEGUINTE começa:
            # soltar ao fim da última deixaria a gravação dela correndo contra
            # o encerramento, e o teste mediria a corrida, não o código.
            if contagem["n"] > voltas:
                pronto.set()
            return varredura(estado["atual"], *args, **options)

        # A função real, presa antes do patch: chamar monitor_panel.panel_state aqui
        # dentro chamaria o dublê de novo.
        real = monitor_panel.panel_state

        def fabricar(*args, **options):
            estado["atual"] = real(*args, **options)
            return estado["atual"]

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
             patch.object(monitor_web, "scan", side_effect=contar), \
             patch.object(monitor_web, "next_wait", return_value=0.01), \
             patch_in("log", LOGGING):
            with self.assertRaises(KeyboardInterrupt):
                monitor_web.serve_panel(Mock(), alvos, 15, 8765, self.BASE)
        return estado["atual"]

    def test_primeiro_ciclo_compara_contra_a_referencia_do_disco(self):
        guardado = {"g%2Fp": {"7": {"likes": 1}}}
        self.referencia(["g%2Fp"], guardado)
        vistos = []

        def varredura(estado, client, alvos, anterior=None, *args, **options):
            vistos.append(copy.deepcopy(anterior))
            return {}, [], [], []

        self.rodar(["g%2Fp"], varredura)
        self.assertEqual(vistos[0], guardado)

    def test_sem_arquivo_o_primeiro_ciclo_so_fotografa(self):
        vistos = []

        def varredura(estado, client, alvos, anterior=None, *args, **options):
            vistos.append(anterior)
            return {}, [], [], []

        self.rodar(["g%2Fp"], varredura)
        self.assertIsNone(vistos[0])

    def test_ciclo_bem_sucedido_grava_a_referencia(self):
        novo = {"g%2Fp": {"7": {"likes": 3}}}

        def varredura(estado, client, alvos, anterior=None, *args, **options):
            return copy.deepcopy(novo), [], [], []

        self.rodar(["g%2Fp"], varredura)
        caminho = monitor_report.panel_history_path(self.BASE, ["g%2Fp"])
        gravado = json.loads(caminho.read_text(encoding="utf-8"))
        self.assertEqual(gravado["version"], 3)
        self.assertEqual(gravado["targets"], novo)
        self.assertIn("checked_at", gravado)

    def test_troca_de_alvo_le_o_arquivo_do_conjunto_novo(self):
        do_outro = {"g%2Fq": {"9": {"likes": 5}}}
        self.referencia(["g%2Fq"], do_outro)
        vistos = []

        def varredura(estado, client, alvos, anterior=None, *args, **options):
            vistos.append((list(alvos), copy.deepcopy(anterior)))
            # Depois da primeira passagem, o painel troca de alvo.
            with estado["lock"]:
                estado["targets"] = ["g%2Fq"]
            return {}, [], [], []

        self.rodar(["g%2Fp"], varredura, voltas=2)
        self.assertEqual(vistos[1][0], ["g%2Fq"])
        self.assertEqual(vistos[1][1], do_outro)

    def test_falha_ao_gravar_nao_derruba_o_ciclo(self):
        def varredura(estado, client, alvos, anterior=None, *args, **options):
            return {"g%2Fp": {}}, [], [], []

        with patch.object(monitor_web, "save", side_effect=OSError("disco cheio")):
            estado = self.rodar(["g%2Fp"], varredura, voltas=2)
        # O ciclo seguiu: o erro de gravação não virou erro de coleta.
        self.assertIsNone(estado["error"])
