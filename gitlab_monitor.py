#!/usr/bin/env python3
"""Monitors MRs via GET, with no external Python packages (Python 3.9+).

Four modes. Without --mode, the mode is asked in the terminal:
  1 - Monitoring: tracks the MRs and alerts on every change, until Ctrl+C.
  2 - Current report: queries once and prints the table of open MRs,
      with likes, author, threads, who opened the threads and the pipeline
      status. The MR column's text links to the MR.
  3 - Terminal panel: the report's table, redrawn on every interval.
  4 - Browser panel: the same table in the Angular interface, served on
      127.0.0.1. The page refreshes itself, sorts and filters the table,
      changes project and interval in Settings (valid only for this run,
      never written to .env) and can notify through the browser. The
      panel's preferences live in user-data/preferences.json.
      Requires the Angular build in frontend/dist/gitlab-monitor/browser
      (make front-build; make web builds it when missing).
The panels also alert on changes, but keep the reference in memory: they
don't use the on-disk history or the lock, so they coexist with a monitor
of the same project. Panel 3 uses the system notifier and respects
--no-notify; panel 4 doesn't use the system notifier — the browser does the
alerting, with notifications on by default on the page.
Mode 2 queries once and compares nothing.
Without an interactive terminal (make, cron, pipe), the mode is monitoring.

Usage from the monitor's folder:
     python3 gitlab_monitor.py https://gitlab.example/group/project
     python3 gitlab_monitor.py group/project --once --no-notify
     python3 gitlab_monitor.py group/project --mode relatorio
     python3 gitlab_monitor.py --mode web --port 8765
     python3 gitlab_monitor.py --mode web   # targets and interval come from the panel
Equivalent shortcuts: make monitor, make report, make panel, make web
(require .venv).

In the terminal modes (monitorar, relatorio and painel) the targets come from
the positional argument and --project, or else from the panel's preferences
(user-data/preferences.json); --no-prefs ignores the file. Each option falls
back flag -> preferences -> default; --interval is optional (15 minutes by
default). In web mode the targets and the interval are chosen on the panel
and saved in user-data/preferences.json; opening it with no targets is valid.
A positional argument given in web mode overrides the saved targets, and
--interval overrides the saved interval.

Accepted formats for PROJECTS:
  https://gitlab.example/group/project
  https://gitlab.example/group/subgroup/project
  https://gitlab.example/group/project.git
  https://gitlab.example/group/project/-/merge_requests
  group/subgroup/project
  123  (numeric project ID)
  groups/group/subgroup  (canonical group form, the same the monitor prints)

URLs must use HTTPS and the same instance as GITLAB_API_URL in .env.
Parameters after ? and fragments after # are ignored: the monitor queries
ALL open MRs of the project or group, walking through every page. Quote URLs
with parameters in the terminal to protect characters like &.

Accepted format for GROUPS (includes projects from subgroups the token can access):
  https://gitlab.fpf.br/groups/flake/siga/-/merge_requests/
For groups, the URL must end in /-/merge_requests, with an optional trailing slash.
Example: python3 gitlab_monitor.py https://gitlab.fpf.br/groups/flake/siga/-/merge_requests/
SSH links (git@gitlab.example:group/project.git) are also not supported.

Reads GITLAB_API_URL and GITLAB_TOKEN from the .env file next to this script
(without executing its contents). Likes are 👍 reactions, not approvals. Discussions are counted,
identified by id across queries and checked for resolution and new replies;
a standalone comment (without a resolvable thread) counts toward the total
but has no resolution state. The first query creates
the reference; the following ones alert on changes. Ctrl+C stops the monitor.
The reference is saved in gitlab-history/, next to .env, and by default is
deleted when the session ends — use --keep-history true to preserve it and
resume the comparison on the next run.
The computer needs to be awake and the process running to query. Intermediate
states between queries may not be observed.
Notifications require a graphical user session: osascript on macOS,
Windows PowerShell with Windows Forms on Windows, and libnotify-bin with a
notification server on the session's D-Bus on Ubuntu Desktop. Do not run with sudo.
On Windows: py -3 gitlab_monitor.py group/project --interval 15
Standalone test: python3 gitlab_monitor.py --test-notify
API: https://docs.gitlab.com/api/merge_requests/
"""

import argparse
import collections
import json
import math
import os
import sys
import time
from datetime import datetime
from urllib.parse import unquote

from monitor_gitlab import MAX_TARGETS, GitLab, credentials, project_path
from monitor_io import ROOT, VERSION, acquire_lock, log, notify, save
from monitor_panel import (
    DIRECTIONS,
    NO_PIPELINE,
    REVIEW_FILTERS,
    SORT_KEYS,
    SORTS,
    render_report,
)
from monitor_preferences import (
    DEFAULT_INTERVAL,
    load_preferences,
    preferred_targets,
    string_list,
)
from monitor_report import (
    LIKES_HIGHLIGHT,
    announce,
    collect,
    count_snapshots,
    history_path,
    next_wait,
    report,
    scan,
    serialize_row,
)
from monitor_rules import NotifyGate, parse_highlight_rules, parse_notify_rules
from monitor_text import DEFAULT_LANGUAGE, LANGUAGES, translate
from monitor_web import serve_panel

# Colunas que nascem ocultas: a semente de quem nunca escolheu. Vale também
# para o terminal, que aplica hiddenColumns por visible_columns.
DEFAULT_HIDDEN_COLUMNS = ("age_label",)

def json_report(rows, failed, likes_highlight=LIKES_HIGHLIGHT):
    """A passagem do relatório como uma linha de JSON, para um script ler.

    A modelagem é a mesma de `/data` (`serialize_row`): quem consome a rota do
    painel e quem consome esta saída leem o mesmo formato, e uma coluna nova
    aparece nas duas sem trabalho. Uma linha só, sem indentação — isto é peça
    de pipeline, não documento. `ensure_ascii=False` porque o título vem do
    GitLab em UTF-8 e escapá-lo só atrapalharia quem lê o arquivo.
    """
    return json.dumps({
        "rows": [serialize_row(row, likes_highlight) for row in rows],
        "failed": list(failed),
        "generated_at": datetime.now().astimezone().isoformat(),
    }, ensure_ascii=False)


def json_events(events, muted=0):
    """Os eventos de uma passagem `--once`, no mesmo formato que `/data` entrega.

    `muted` diz quantos o NotifyGate silenciou: sem ele, quem consome leria
    "nenhum evento" e concluiria que nada mudou, quando a filtragem é que
    escondeu a mudança.
    """
    return json.dumps({
        "events": list(events),
        "changes": len(events),
        "muted": muted,
        "generated_at": datetime.now().astimezone().isoformat(),
    }, ensure_ascii=False)


# O que o terminal usa para se comportar como o painel. Cada campo vem, nesta
# ordem, da linha de comando, do preferences.json e do padrão do código.
TerminalSettings = collections.namedtuple("TerminalSettings", (
    "targets", "interval", "sort", "direction", "authors", "pipelines", "review",
    "hidden_columns", "column_order", "likes_highlight", "row_rules", "notify_rules",
    "language", "color"))


def hidden_columns(stored):
    """Colunas ocultas: lista válida no arquivo (mesmo vazia) é escolha de
    quem usa e vale; chave ausente ou de tipo errado cai na semente, para a
    coluna nova não aparecer sozinha em quem já tinha preferências."""
    value = stored.get("hiddenColumns")
    if not isinstance(value, list):
        return list(DEFAULT_HIDDEN_COLUMNS)
    return list(string_list(value))


def terminal_settings(args, preferences, base=""):
    """Preferências do terminal: flag, depois arquivo, depois padrão, campo a campo.

    `preferences` é o conteúdo de `load_preferences()["preferences"]`; com
    `--no-prefs` ele é ignorado inteiro. Só `monitoredProjects` é tudo-ou-nada
    (como no painel); as demais chaves são lidas uma a uma, e a inválida cai no
    padrão sem afetar as vizinhas. `base` resolve link de projeto vindo da linha
    de comando. Levanta ValueError para alvo inválido ou acima de MAX_TARGETS."""
    stored = {} if args.no_prefs or not isinstance(preferences, dict) else preferences
    filters = stored.get("filters")
    if not isinstance(filters, dict):
        filters = {}
    stored_targets, stored_interval = preferred_targets(stored)

    typed = [args.project] if args.project else []
    typed += args.projects or []
    if len(typed) > MAX_TARGETS:
        raise ValueError(f"At most {MAX_TARGETS} targets are accepted.")
    targets = (list(dict.fromkeys(project_path(item, base) for item in typed))
               if typed else stored_targets)

    sort = args.sort if args.sort else filters.get("sort")
    if not isinstance(sort, str) or sort not in SORT_KEYS:
        sort = SORTS[0].key
    direction = args.direction if args.direction else filters.get("direction")
    if not isinstance(direction, str) or direction not in DIRECTIONS:
        direction = None

    likes = stored.get("likesHighlight")
    if isinstance(likes, bool) or not isinstance(likes, int) or likes < 0:
        likes = 0
    language = args.language if args.language else stored.get("language")
    if not isinstance(language, str) or language not in LANGUAGES:
        language = DEFAULT_LANGUAGE
    if args.color is not None:
        color = args.color
    else:
        color = sys.stdout.isatty() and "NO_COLOR" not in os.environ

    return TerminalSettings(
        targets=targets,
        interval=float(args.interval) if args.interval is not None
        else (stored_interval),
        sort=sort,
        direction=direction,
        authors=tuple(args.authors) if args.authors
        else string_list(filters.get("author")),
        pipelines=tuple(args.pipelines) if args.pipelines
        else string_list(filters.get("pipeline")),
        review=tuple(args.review) if args.review
        else string_list(filters.get("review"), REVIEW_FILTERS),
        hidden_columns=tuple(hidden_columns(stored)),
        column_order=string_list(stored.get("columnOrder")),
        likes_highlight=likes,
        row_rules=parse_highlight_rules(stored.get("rowRules")),
        notify_rules=parse_notify_rules(stored.get("notifyRules")),
        language=language,
        color=color)


def failure_message(exc, language):
    """O texto de uma falha de coleta; se foi de todos os alvos, diz de quais."""
    message = (str(exc) if isinstance(exc, RuntimeError)
               else "Unexpected response from GitLab; previous table preserved.")
    failed = getattr(exc, "failed_targets", ())
    if len(failed) > 1:
        message += "\n" + translate("summary.targets-failed", language,
                                    targets=", ".join(unquote(target) for target in failed))
    return message


def show_panel(client, settings, notifications=True):
    """Mesma tabela do relatório, redesenhada a cada intervalo.

    `settings` (TerminalSettings) traz os alvos, o intervalo e as preferências."""
    seconds = max(1, settings.interval * 60)
    gate = NotifyGate(settings.notify_rules)
    # Referência em memória: sem histórico em disco e sem lock.
    previous = None
    while True:
        started = time.monotonic()
        try:
            current, events, rows, failed = scan(client, settings.targets, previous,
                                                 settings.likes_highlight)
        except (RuntimeError, KeyError, TypeError) as exc:
            log(failure_message(exc, settings.language))
        else:
            if sys.stdout.isatty():
                print("\033[H\033[J", end="")
            log(translate("monitor.started", settings.language,
                          targets=", ".join(unquote(item) for item in settings.targets),
                          minutes=f"{settings.interval:g}"))
            print(render_report(rows, settings, [unquote(item) for item in failed]))
            # Os eventos ficam abaixo da tabela, até o próximo redesenho.
            muted = announce(events, notifications, settings.language, gate)
            if muted:
                log(translate("monitor.muted", settings.language, count=muted))
            previous = current
        time.sleep(max(1, seconds - (time.monotonic() - started)))


MODES = (("1", "monitorar", "Monitoring"),
         ("2", "relatorio", "Current report"),
         ("3", "painel", "Terminal panel (self-refreshing table)"),
         ("4", "web", "Browser panel (table served on localhost)"))


def choose_mode():
    """Sem terminal interativo (make, cron, pipe), segue em monitoramento."""
    if not sys.stdin.isatty():
        return "monitorar"
    print("Execution mode:")
    for number, _, description in MODES:
        print(f"  {number} - {description}")
    options = {number: name for number, name, _ in MODES}
    while True:
        try:
            answer = input("Choose [1]: ").strip() or "1"
        except EOFError:
            return "monitorar"
        if answer in options:
            return options[answer]
        numbers = list(options)
        print(f"Invalid option: type {', '.join(numbers[:-1])} or {numbers[-1]}.")


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("project", nargs="?",
                         help="Project or group URL (/-/merge_requests); project path or ID. "
                              "Required in the terminal modes; in web mode it overrides the "
                              "targets saved by the panel")
    parser.add_argument("--version", action="version", version=VERSION,
                         help="Print the monitor version and exit")
    parser.add_argument("--test-notify", action="store_true", help="Test the native notification without .env or API")
    parser.add_argument("--mode", choices=[name for _, name, _ in MODES],
                         help="monitorar tracks and alerts on every change; relatorio queries once "
                              "and prints the table; painel repeats the table in the terminal; web "
                              "serves the table on localhost. Without this option, you're prompted in the terminal")
    parser.add_argument("--port", type=int, default=8765, metavar="PORT",
                         help="Port for web mode on 127.0.0.1 (default: 8765)")
    parser.add_argument("--interval", type=float, default=None, metavar="MINUTES",
                         help="Interval in minutes (default: 15, or the one saved by the panel)")
    parser.add_argument("--once", action="store_true", help="Monitoring mode only: query once and exit")
    parser.add_argument("--format", choices=["text", "json"], default="text",
                         help="Output format: text (default) or json, one line per run. "
                              "relatorio and monitorar --once only")
    parser.add_argument("--no-notify", action="store_true",
                         help="Disable native notifications (macOS, Linux via notify-send, Windows via PowerShell); "
                              "monitorar and painel modes only")
    parser.add_argument("--keep-history", default="false", metavar="TRUE|FALSE",
                         help="Monitoring mode only: preserve this session's reference in gitlab-history/ on exit "
                              "(default: false, deleted on exit)")
    parser.add_argument("--project", dest="projects", action="append", default=[], metavar="TARGET",
                         help=f"Additional target, repeatable (up to {MAX_TARGETS} with the "
                              "positional); in the terminal modes it replaces the targets saved "
                              "by the panel")
    parser.add_argument("--sort", choices=[item.key for item in SORTS],
                         help="Sort key (default: the panel's, else recent)")
    parser.add_argument("--direction", choices=DIRECTIONS,
                         help="asc or desc; without it, the natural direction of the sort")
    parser.add_argument("--author", dest="authors", action="append", default=[], metavar="USER",
                         help="Only MRs by this author; repeatable")
    parser.add_argument("--pipeline", dest="pipelines", action="append", default=[], metavar="STATUS",
                         help=f"Only MRs with this pipeline status ({NO_PIPELINE} for none); repeatable")
    parser.add_argument("--review", action="append", default=[], choices=list(REVIEW_FILTERS),
                         help="Only MRs with this review relation to you; repeatable (any of them matches)")
    parser.add_argument("--language", choices=LANGUAGES,
                         help="Language of the terminal texts (default: the panel's, else pt)")
    parser.add_argument("--color", dest="color", action="store_true", default=None,
                         help="Force colors (default: only on a terminal without NO_COLOR)")
    parser.add_argument("--no-color", dest="color", action="store_false",
                         help="Disable colors")
    parser.add_argument("--no-prefs", action="store_true",
                         help="Ignore user-data/preferences.json in the terminal modes")
    return parser


def main():
    parser = build_parser()
    args = parser.parse_args()
    if args.test_notify:
        return 0 if notify("GitLab Monitor", "Notification test: accents, arrow → and emoji 👍.") else 1
    if args.interval is not None and (not math.isfinite(args.interval) or args.interval <= 0):
        parser.error("--interval must be a positive, finite number.")
    keep_history = args.keep_history.strip().lower()
    if keep_history not in ("true", "false"):
        parser.error("--keep-history must be TRUE or FALSE.")
    keep_history = keep_history == "true"
    mode = args.mode or choose_mode()
    # A checagem fica aqui, e não no parser: o modo pode vir do menu
    # interativo, e nesse caso `args.mode` é None quando o parser roda.
    if args.format == "json" and not (mode == "relatorio" or (mode == "monitorar" and args.once)):
        parser.error("--format json only applies to --mode relatorio and to --mode monitorar --once.")
    preferences = {}
    if mode != "web" and not args.no_prefs:
        # Arquivo ausente, ilegível ou de outra versão já volta vazio (e é posto
        # de lado, com log): preferência ruim nunca derruba nem cala o terminal.
        preferences = load_preferences()["preferences"]
    if mode != "web" and not args.project and not args.projects \
            and not preferred_targets({} if args.no_prefs else preferences)[0]:
        # Quem atualiza vem do .env, onde PROJECT bastava: a saída precisa dizer
        # as duas formas de seguir, e o painel escolhe os alvos sem posicional.
        parser.error("Provide the project on the command line, or use --mode web to choose the "
                     "targets in the panel; --test-notify needs neither.")
    interval = args.interval
    settings = None
    if mode == "web":
        saved_targets, saved_interval = preferred_targets(load_preferences()["preferences"])
        if interval is None:
            interval = saved_interval
    elif interval is None:
        interval = DEFAULT_INTERVAL
    lock = None
    try:
        base, token = credentials(ROOT / ".env")
        project = None
        if mode == "web":
            if args.project:
                try:
                    project = project_path(args.project, base)
                except ValueError as exc:
                    parser.error(str(exc))
        else:
            try:
                settings = terminal_settings(args, preferences, base)
            except ValueError as exc:
                parser.error(str(exc))
            interval = settings.interval
        client = GitLab(base, token)
        if mode == "relatorio":
            try:
                rows, failed = report(client, settings.targets, settings.likes_highlight)
            except (RuntimeError, KeyError, TypeError) as exc:
                log(str(exc) if isinstance(exc, RuntimeError) else "Unexpected response from GitLab.")
                return 1
            if args.format == "json":
                print(json_report(rows, [unquote(item) for item in failed],
                                  settings.likes_highlight))
            else:
                print(render_report(rows, settings, [unquote(item) for item in failed]))
            return 0
        if mode == "painel":
            show_panel(client, settings, not args.no_notify)
            return 0
        if mode == "web":
            # O posicional, quando informado, vence os alvos guardados.
            serve_panel(client, [project] if project else saved_targets, interval, args.port, base)
            return 0
        targets = settings.targets
        path = history_path(base, targets)
        path.parent.mkdir(parents=True, exist_ok=True)
        lock = acquire_lock(path.with_suffix(".lock"))
        previous = None
        if path.exists():
            stored = json.loads(path.read_text(encoding="utf-8"))
            if (not isinstance(stored, dict) or stored.get("version") != 3
                    or not isinstance(stored.get("targets"), dict)):
                # A instrução precisa CHEGAR a quem roda: levantar daqui a
                # trocaria pela mensagem genérica do except de topo, e quem
                # atualiza de uma versão anterior encontra este arquivo no
                # primeiro ciclo — o nome dele não muda com um alvo só.
                log(f"Incompatible state file from an earlier version: {path}. "
                    "Keep it and move it aside (or delete it) to restart the reference; "
                    "nothing was overwritten.")
                return 1
            previous = stored["targets"]
        language = settings.language
        gate = NotifyGate(settings.notify_rules)
        log(translate("monitor.started", language, targets=", ".join(unquote(item) for item in targets),
                      minutes=f"{interval:g}"))
        last_error = None
        try:
            while True:
                started = time.monotonic()
                rate_limit_wait = None
                try:
                    current, events = collect(client, targets, previous)
                    save(path, {"version": 3, "targets": current,
                                "checked_at": datetime.now().astimezone().isoformat()})
                    # Imprime, silencia pelas regras e notifica: nessa ordem. Na
                    # primeira passagem não há evento, e announce não faz nada.
                    if args.format == "json":
                        # Os eventos continuam passando pelo gate: a saída de
                        # máquina obedece às mesmas regras de aviso da tela.
                        shown = gate.filter(events)
                        print(json_events(shown, muted=len(events) - len(shown)))
                        return 0
                    muted = announce(events, not args.no_notify, language, gate)
                    if previous is None:
                        log(translate("monitor.reference-saved", language, count=count_snapshots(current)))
                    else:
                        log(translate("monitor.changes", language, before=count_snapshots(previous),
                                      after=count_snapshots(current), changes=len(events)))
                        if muted:
                            log(translate("monitor.muted", language, count=muted))
                    previous = current
                    if last_error:
                        log("Connection and comparison restored.")
                    last_error = None
                except (RuntimeError, ValueError, KeyError, TypeError, OSError) as exc:
                    message = (str(exc) if isinstance(exc, RuntimeError)
                               else "Failed to read response or save state; previous reference preserved.")
                    # Todos os alvos falharam: diz quais, em vez de só a última falha.
                    failed = getattr(exc, "failed_targets", ())
                    if len(failed) > 1:
                        message += "\n" + translate("summary.targets-failed", language,
                                                    targets=", ".join(unquote(item) for item in failed))
                    log(message)
                    if not args.no_notify and message != last_error:
                        notify("GitLab: monitor failure", message)
                    last_error = message
                    rate_limit_wait = getattr(exc, "retry_after", None)
                    if args.once:
                        return 1
                if args.once:
                    return 0
                time.sleep(next_wait(max(1, interval * 60 - (time.monotonic() - started)),
                                     rate_limit_wait))
        finally:
            if not keep_history:
                path.unlink(missing_ok=True)
    except KeyboardInterrupt:
        log("Monitor stopped.")
        return 0
    except (ValueError, KeyError, TypeError, OSError):
        log("Could not start. Check the .env file, the project, the web mode port, permissions, "
            "and the state in gitlab-history/; verify no other monitor is already running.")
        return 1
    finally:
        if lock is not None:
            lock.close()


if __name__ == "__main__":
    sys.exit(main())
