"""O servidor do painel: os estáticos do build Angular, as rotas e a volta de coleta.

Fica no topo dos módulos do monitor: importa o painel, o domínio e as
preferências, e nada importa daqui além da CLI (`gitlab_monitor`), que só o
chama. O Python não monta HTML: quem desenha a página é o Angular, e as rotas
entregam JSON e os arquivos do build tal como `ng build` os gera.
"""

import json
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from monitor_io import ROOT, log, save
from monitor_panel import (
    DIRECTIONS,
    SORT_KEYS,
    apply_settings,
    mark_changes,
    panel_snapshot,
    panel_state,
)
from monitor_preferences import (
    PREFERENCES_FILE,
    PREFERENCES_MAX_BYTES,
    USER_DATA_DIR,
    inject_first_paint,
    load_preferences,
    parse_json_strict,
    store_preferences,
)
from monitor_report import LIKES_HIGHLIGHT, announce, load_reference, next_wait, panel_history_path, scan

# Build do Angular (ng build); ver frontend/angular.json (outputPath). O Python só serve os arquivos estáticos gerados,
# nunca monta HTML para o painel: quem renderiza a página é o Angular.
FRONTEND_DIST = Path(__file__).resolve().parent / "frontend" / "dist" / "gitlab-monitor" / "browser"

FRONTEND_MIME = {
    ".html": "text/html", ".js": "text/javascript", ".mjs": "text/javascript",
    ".css": "text/css", ".json": "application/json", ".svg": "image/svg+xml",
    ".ico": "image/x-icon", ".png": "image/png", ".woff": "font/woff",
    ".woff2": "font/woff2", ".map": "application/json", ".txt": "text/plain",
}


def frontend_asset(path):
    """Arquivo do build Angular para `path`; None se não existir ou se o
    caminho tentar escapar de FRONTEND_DIST (ex.: "../../.env")."""
    try:
        target = (FRONTEND_DIST / path.lstrip("/")).resolve()
    except (OSError, ValueError):
        return None
    if target != FRONTEND_DIST and FRONTEND_DIST not in target.parents:
        return None
    return target if target.is_file() else None


def page_fallback(path):
    """Alvo servido para `path`: o arquivo do build, ou o index.html quando o
    caminho é uma rota do Angular (ex.: /settings). Recarregar uma página
    não pode dar 404; já um arquivo que falta (último segmento com ponto,
    como /assets/i18n/xx.json) continua sendo 404."""
    target = frontend_asset(path)
    if target is None and "." not in path.rsplit("/", 1)[-1]:
        return frontend_asset("/index.html")
    return target


def panel_handler(state, base, wake, client=None):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def reply(self, status, payload, kind="application/json"):
            body = (payload if isinstance(payload, bytes)
                    else json.dumps(payload, ensure_ascii=False).encode("utf-8"))
            self.send_response(status)
            self.send_header("Content-Type", f"{kind}; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if self.close_connection:
                self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(body)

        def same_origin(self):
            # Sem CORS e com Origin conferido, outra página não altera o alvo.
            origin = self.headers.get("Origin")
            return origin is None or urlsplit(origin).netloc == self.headers.get("Host")

        def do_GET(self):
            path, _, query = self.path.partition("?")
            if path == "/data":
                params = parse_qs(query)
                since = params.get("since", ["0"])[0]
                sort = params.get("sort", ["recent"])[0]
                direction = params.get("direction", [""])[0]
                likes = params.get("likes", [""])[0]
                self.reply(200, panel_snapshot(
                    state, int(since) if since.isdigit() else 0,
                    sort if sort in SORT_KEYS else "recent",
                    params.get("author", []), params.get("pipeline", []),
                    int(likes) if likes.isdigit() else LIKES_HIGHLIGHT,
                    params.get("review", []),
                    direction if direction in DIRECTIONS else "",
                    params.get("search", [""])[0]))
                return
            if path == "/projects":
                if client is None:
                    self.reply(503, {"error": "Listing unavailable."})
                    return
                try:
                    self.reply(200, {"targets": client.memberships()})
                except RuntimeError as exc:
                    # A mensagem é a do cliente, que nunca carrega o token.
                    self.reply(502, {"error": str(exc)})
                except (ValueError, KeyError, TypeError):
                    # Resposta fora do formato (uma linha que não é dict levanta
                    # TypeError): texto fixo, sem eco do conteúdo.
                    self.reply(502, {"error": "Unexpected response from GitLab."})
                return
            if path == "/preferences":
                self.reply(200, {**load_preferences(),
                                 "file": (USER_DATA_DIR.relative_to(ROOT) / PREFERENCES_FILE.name).as_posix()})
                return
            # Página e assets: build do Angular (frontend/), servido tal como
            # `ng build` o gera. Quem monta a página é o Angular, não o Python.
            target = page_fallback("/index.html" if path in ("", "/") else path)
            if target is None:
                self.send_error(404)
                return
            content = target.read_bytes()
            if target == frontend_asset("/index.html"):
                content = inject_first_paint(content, load_preferences()["preferences"])
            self.reply(200, content,
                       FRONTEND_MIME.get(target.suffix, "application/octet-stream"))

        def do_POST(self):
            path = self.path.split("?", 1)[0]
            if path not in ("/settings", "/refresh", "/preferences"):
                self.send_error(404)
                return
            if not self.same_origin():
                self.reply(403, {"error": "Origin not allowed."})
                return
            if "application/json" not in (self.headers.get("Content-Type") or ""):
                self.reply(415, {"error": "Send JSON."})
                return
            if path == "/refresh":
                # Consulta manual: encurta a espera do ciclo em curso, sem
                # tocar no alvo nem abrir uma segunda coleta em paralelo.
                wake.set()
                self.reply(200, {"ok": True})
                return
            length = int(self.headers.get("Content-Length") or 0)
            limit = PREFERENCES_MAX_BYTES if path == "/preferences" else 4096
            if length > limit:
                # O corpo não é aceito: fechar evita que o excedente vire a próxima
                # requisição. Descarta até 1 MiB antes, para o fechamento não virar
                # um reset no cliente que ainda está enviando.
                self.rfile.read(min(length, 1 << 20))
                self.close_connection = True
                self.reply(413, {"error": "Request too large."})
                return
            try:
                text = self.rfile.read(length).decode("utf-8")
                payload = (parse_json_strict(text) if path == "/preferences"
                           else json.loads(text))
                if path == "/preferences":
                    try:
                        document = store_preferences(payload)
                    except OSError as exc:
                        log(f"Could not save preferences ({type(exc).__name__}).")
                        self.reply(500, {"error": "Could not save preferences."})
                        return
                    self.reply(200, document)
                    return
                apply_settings(state, payload, base, wake)
            except (ValueError, AttributeError, TypeError, RecursionError) as exc:
                # O `code`, quando há, deixa o painel escolher o texto no
                # catálogo em vez de mostrar inglês cru numa tela pt-BR.
                self.reply(400, {"error": str(exc) or "Invalid values.",
                                 "code": getattr(exc, "code", "")})
                return
            self.reply(200, {"ok": True})

        def log_message(self, *args):
            # O acesso do próprio navegador não interessa no terminal.
            pass

    return Handler


# Quanto o painel espera, ao sair, pela volta em andamento.
PANEL_SHUTDOWN_WAIT = 5


def serve_panel(client, targets, interval, port, base=""):
    """Serve a tabela só em 127.0.0.1; o token nunca entra na página.

    Este modo não usa o notificador do sistema: quem avisa é o navegador, pela
    caixa da página, e dois avisos para o mesmo evento seriam ruído. Os eventos
    continuam saindo no terminal.
    """
    state = panel_state(targets, interval)
    wake = threading.Event()
    stop = threading.Event()

    def refresh():
        # A referência vem do disco, para um reinício não transformar tudo em
        # novidade. Sem lock e sem apagar ao sair: o arquivo tem prefixo
        # próprio, então o painel continua convivendo com um monitor.
        scanning, shown = list(targets), None
        previous = load_reference(panel_history_path(base, scanning))
        rate_limit_wait = None
        while True:
            with state["lock"]:
                # Cópia: mutar a lista do estado não muda o que este ciclo varre.
                current, seconds = list(state["targets"]), max(1, int(state["interval"] * 60))
            if current != scanning:
                # Lista nova (comparada por valor) troca de arquivo: a
                # referência passa a ser a do conjunto novo, se houver uma. O
                # `shown` recomeça — as linhas em tela são de outro conjunto.
                scanning, shown = current, None
                previous = load_reference(panel_history_path(base, scanning))
            try:
                snapshots, events, rows, failed = scan(client, scanning, previous)
                previous = snapshots
                try:
                    save(panel_history_path(base, scanning),
                         {"version": 3, "checked_at": datetime.now().astimezone().isoformat(),
                          "targets": snapshots})
                except OSError as exc:
                    # Gravação é conveniência: perder a referência do disco
                    # custa um reinício barulhento, não o ciclo em andamento.
                    log(f"Could not save the panel reference: {exc}.")
                mark_changes(rows, shown)
                shown = rows
                with state["lock"]:
                    if state["targets"] == scanning:
                        state["rows"], state["error"] = rows, None
                        # Ciclo parcial: as linhas do alvo que falhou não vêm, e
                        # quem olha o painel precisa saber disso.
                        state["failed"] = list(failed)
                        state["updated"] = datetime.now().astimezone()
                        for event in events:
                            state["sequence"] += 1
                            state["events"].append({"id": state["sequence"], **event})
                        del state["events"][:-50]
                log(f"Panel updated: {len(rows)} open MR(s)."
                    if not events else
                    f"Panel updated: {len(rows)} open MR(s). "
                    f"{len(events)} change(s).")
                # O modo web não muda: o terminal dele segue com o texto de sempre.
                announce(events, notifications=False, language=None)
            except (RuntimeError, KeyError, TypeError, ValueError, OSError) as exc:
                # ValueError e OSError entram porque a referência agora vem do
                # disco: sem eles a thread morreria calada, e o painel ficaria
                # verde mostrando para sempre a última coleta boa.
                message = (str(exc) if isinstance(exc, RuntimeError)
                           else "Unexpected response from GitLab; previous table preserved.")
                with state["lock"]:
                    state["error"] = message
                    state["failed"] = list(scanning)
                log(message)
                rate_limit_wait = getattr(exc, "retry_after", None)
            # wake encurta a espera quando o painel troca de alvo ou intervalo.
            if stop.wait(0):
                return
            # Piso do Retry-After, como no modo monitorar: um 429 adia a volta
            # seguinte, e só ela — a verificação manual (wake) segue valendo.
            wake.wait(next_wait(seconds, rate_limit_wait))
            rate_limit_wait = None
            wake.clear()
            if stop.wait(0):
                return

    worker = threading.Thread(target=refresh, daemon=True)
    worker.start()
    server = ThreadingHTTPServer(("127.0.0.1", port), panel_handler(state, base, wake, client))
    log(f"Panel at http://127.0.0.1:{server.server_port}/ "
        f"(updates every {interval:g} minute(s)). Ctrl+C to stop.")
    log("Changes are logged here in the terminal and, on screen, through the "
        "browser: the page ships with notifications on and asks for permission "
        "the first time.")
    try:
        server.serve_forever()
    finally:
        stop.set()
        wake.set()
        # Espera a volta em andamento terminar antes de sair: a referência é
        # gravada dentro dela, e encerrar no meio só rende um erro de
        # gravação no log. Limitado, porque uma consulta travada não pode
        # segurar o Ctrl+C para sempre.
        worker.join(PANEL_SHUTDOWN_WAIT)
        server.server_close()
