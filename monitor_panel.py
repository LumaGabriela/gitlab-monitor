"""Apresentação das linhas: ordenação, filtros, estado do painel e `/settings`.

Serve as duas superfícies: o terminal (`render_report`) e o painel web
(`panel_snapshot`) montam as linhas com o mesmo `arrange`. Depende do domínio
(`monitor_report`) e não conhece a CLI nem o servidor HTTP.
"""

import collections
import math
import threading
import unicodedata
from urllib.parse import unquote

from monitor_gitlab import MAX_TARGETS, canonical_target, project_path
from monitor_io import VERSION, log
from monitor_report import (
    DETAIL_SECTIONS,
    LIKES_HIGHLIGHT,
    REPORT_COLUMNS,
    drawable_row,
    pipeline_status,
    serialize_row,
)
from monitor_table import render_table, summary_line

# Ordenações oferecidas na barra da tabela. A lista já vem por data decrescente,
# e a ordenação do Python é estável: cada critério abaixo desempata por data.
# column e direction ligam a ordenação à coluna que ela ordena: é o que
# deixa a seta aparecer no cabeçalho certo, e o clique no cabeçalho escolher
# a ordenação correspondente. Ficam aqui, e não no painel, pelo mesmo motivo
# do rótulo e do peso — a lista de colunas tem um dono só.
Sort = collections.namedtuple("Sort", "key label order column direction")

# O rótulo nomeia a COLUNA, não um sentido: quem escolhe o sentido é quem
# olha, clicando de novo no cabeçalho. "Mais likes" mentiria metade do tempo.
# `direction` continua sendo o sentido natural, o que vale sem ninguém pedir
# outro, e `order` é a chave nesse sentido — invertê-lo é reordenar com
# reverse=True, nunca negar a chave de novo.
SORTS = (
    Sort("recent", "Criado", None, "created_label", "desc"),
    Sort("updated", "Atualizado",
         lambda row: -row["updated"].timestamp(), "updated_label", "desc"),
    Sort("likes", "Likes", lambda row: -row["upvotes"], "likes", "desc"),
    Sort("mr", "MR", lambda row: row["mr"].casefold(), "mr", "asc"),
    Sort("author", "Autor", lambda row: row["author"].casefold(), "author", "asc"),
    Sort("threads", "Threads", lambda row: -row["unresolved"],
         "threads", "desc"),
    Sort("participants", "Participantes", lambda row: row["openers"].casefold(),
         "openers", "asc"),
    Sort("pipeline", "Pipeline",
         lambda row: PIPELINE_ORDER.get(row["status"], 50), "pipeline", "asc"),
)

SORT_KEYS = {item.key: item for item in SORTS}

# Os dois sentidos que a consulta aceita; qualquer outro valor é o natural.
DIRECTIONS = ("asc", "desc")

# Ordem útil, não alfabética: o que exige ação primeiro.
PIPELINE_ORDER = {"failed": 0, "canceled": 1, "canceling": 1, "manual": 2, "running": 3,
                  "pending": 4, "created": 4, "preparing": 4, "waiting_for_resource": 4,
                  "scheduled": 5, "skipped": 6, "success": 7, "": 8}

NO_PIPELINE = "no-pipeline"


def filter_options(rows):
    """Opções vindas das linhas atuais, para não oferecer filtro vazio."""
    authors = sorted({row["author"] for row in rows}, key=str.casefold)
    statuses = sorted({row["status"] for row in rows},
                      key=lambda status: PIPELINE_ORDER.get(status, 50))
    return {
        "authors": [{"value": author, "label": author} for author in authors],
        "pipelines": [{"value": status or NO_PIPELINE,
                       "label": pipeline_status({"status": status}) if status
                       else "sem pipeline"}
                      for status in statuses],
    }


REVIEW_FILTERS = {
    "assigned": lambda row: row["assigned_to_me"],
    "reviewing": lambda row: row["reviewing_mine"],
    # Sem ninguém: nem assignee, nem revisor.
    "unassigned": lambda row: not row["assignees_names"] and not row["reviewers_list"],
}


def normalize_term(text):
    """O texto sem acento e em minúsculas, para comparar busca com rótulo.

    NFD separa a marca do caractere, e descartar a marca combinante ("Mn")
    deixa "revisão" e "revisao" iguais.

    O `normalizar()` de `frontend/mock/monitor-mock.mjs` repete esta regra
    (`\\p{Mn}`), pelo motivo do ADR 0007: são duas superfícies, e o Python não
    importa JavaScript. **Não** é a regra do `normalizeTerm` de
    `shared/ui/select/option-filter.ts`, que descarta `\\p{Diacritic}` — as duas
    classes não coincidem (U+00B4 é Diacritic e não Mn; U+20DD é o contrário).
    Aquele filtra uma lista no navegador; este decide o que `/data` devolve,
    e é só este que vale para a busca.
    """
    decomposed = unicodedata.normalize("NFD", (text or "").strip())
    return "".join(mark for mark in decomposed
                   if unicodedata.category(mark) != "Mn").lower()


def arrange(rows, sort="recent", authors=(), pipelines=(), review=(), direction="", search=""):
    """Filtra e ordena as linhas já coletadas; nenhuma consulta nova ao GitLab.

    authors/pipelines: listas de valores aceitos (vazia = sem filtro nesse
    campo); uma linha passa se o seu valor estiver em QUALQUER uma delas.
    review: lista de assigned, reviewing e/ou unassigned; a linha passa se
    satisfizer QUALQUER um (OU). Valor desconhecido é ignorado; lista vazia, ou
    só de desconhecidos, não filtra.
    direction: "asc" ou "desc"; diferente do sentido natural da ordenação, ela
    sai invertida. Qualquer outro valor é o sentido natural.
    search: texto livre, comparado sem acento e sem caixa contra o rótulo do MR
    (que já traz projeto, número e título) e contra o autor. É `in` sobre
    string, comparação LITERAL: um termo com ".*" procura esses dois
    caracteres, e não casa com tudo."""
    keeps = [REVIEW_FILTERS[value] for value in review if value in REVIEW_FILTERS]
    term = normalize_term(search)
    chosen = [row for row in rows
              if (not authors or row["author"] in authors)
              and (not pipelines or (row["status"] or NO_PIPELINE) in pipelines)
              and (not keeps or any(keep(row) for keep in keeps))
              and (not term or term in normalize_term(f"{row['mr']} {row['author']}"))]
    # A data é a base, não uma suposição sobre a ordem recebida: como a
    # ordenação do Python é estável, ela vira o desempate de todo critério.
    chosen.sort(key=lambda row: row["created"], reverse=True)
    item = SORT_KEYS.get(sort)
    if item is None:
        return chosen
    # A ordenação do Python é estável também com reverse=True: o empate
    # continua saindo do mais novo para o mais antigo nos dois sentidos.
    invert = direction in DIRECTIONS and direction != item.direction
    if item.order:
        chosen.sort(key=item.order, reverse=invert)
    elif invert:
        # "recent" não tem chave própria: o sentido natural já é a base.
        chosen.sort(key=lambda row: row["created"])
    return chosen


# Campos marcados na tabela quando mudam de uma passagem para a seguinte.
TRACKED_FIELDS = ("likes", "threads", "openers", "review", "pipeline")


def mark_changes(rows, previous):
    """Compara com as linhas da passagem anterior, não com o snapshot.

    O snapshot guardado não tem quem abriu cada thread; as linhas da tabela
    têm tudo que a página mostra, então a comparação sai exata e o formato
    do histórico em disco fica intocado.
    """
    before = {row["url"]: row for row in previous or ()}
    for row in rows:
        earlier = before.get(row["url"])
        # MR novo não tem o que comparar: nenhuma célula é marcada.
        row["changed"] = frozenset(
            field for field in TRACKED_FIELDS
            if earlier is not None and row[field] != earlier[field])
    return rows


LOADING_MESSAGE = "Consultando o GitLab…"
EMPTY_TARGET_MESSAGE = "Nenhum MR aberto para este alvo."
EMPTY_FILTER_MESSAGE = "Nenhum MR corresponde aos filtros."


def empty_message(collected, filtered):
    """Três situações distintas; dizer a errada faz a página parecer quebrada."""
    if not collected:
        return {"key": "loading", "label": LOADING_MESSAGE}
    if filtered:
        return {"key": "empty-filter", "label": EMPTY_FILTER_MESSAGE}
    return {"key": "empty-target", "label": EMPTY_TARGET_MESSAGE}


# De quanto em quanto tempo a página busca o que o servidor já tem.
POLL_SECONDS = 10


def panel_state(targets, interval):
    return {"lock": threading.Lock(), "targets": list(targets), "interval": interval,
            "rows": [], "updated": None, "error": None, "events": [], "sequence": 0,
            # Alvos que não responderam no último ciclo; o painel avisa.
            "failed": []}


def panel_snapshot(state, since, sort="recent", authors=(), pipelines=(),
                   likes_highlight=LIKES_HIGHLIGHT, review=(), direction="", search=""):
    with state["lock"]:
        rows, targets, updated = state["rows"], list(state["targets"]), state["updated"]
        failed = [target for target in state["failed"] if target in targets]
        interval = state["interval"]
        # O id só serve ao `since`; o painel recebe o evento sem ele.
        events = [{key: value for key, value in item.items() if key != "id"}
                  for item in state["events"] if item["id"] > since]
        sequence = state["sequence"]
        error = state["error"]
    chosen = arrange(rows, sort, authors, pipelines, review, direction, search)
    collected = updated is not None
    return {
        "rows": [serialize_row(item, likes_highlight) for item in chosen],
        "collected": collected,
        "emptyMessage": None if chosen else empty_message(collected, bool(rows)),
        # Colunas e ordenações saem do backend para o frontend não duplicar
        # os rótulos: REPORT_COLUMNS/SORTS continuam a fonte única.
        "columns": [{"key": column.key, "label": column.label, "cell": column.cell,
                     "weight": column.weight} for column in REPORT_COLUMNS],
        "detailSections": [{"key": section.key, "label": section.label,
                            "kind": section.kind, "band": section.band}
                           for section in DETAIL_SECTIONS],
        "sorts": [{"value": item.key, "label": item.label, "column": item.column,
                   "direction": item.direction} for item in SORTS],
        "meta": {"version": VERSION,
                 "projects": [unquote(target) for target in targets],
                 # O rótulo acima não volta a ser alvo: o `unquote` desfaz o
                 # escape, e é a forma canônica que o POST /settings aceita de
                 # volta. É com ela que o painel reconcilia a escolha guardada.
                 "targets": targets,
                 # Alvos que falharam no último ciclo, em rótulo: as linhas
                 # deles faltam na tabela.
                 "failed": [unquote(target) for target in failed],
                 # MRs cuja contagem de threads está incompleta (mais de 100
                 # discussões). Sai de `rows`, e não de `chosen`: a contagem
                 # errada não deixa de ser errada porque um filtro escondeu a
                 # linha.
                 "truncated": [row["mr"] for row in rows if row.get("threads_truncated")],
                 "interval": interval, "shown": len(chosen),
                 "total": len(rows), "updated": updated.isoformat() if updated else None},
        # As opções saem de todas as linhas, não das filtradas: filtrar por um
        # autor não pode apagar os demais da lista de escolhas.
        "filters": filter_options(rows),
        "error": error,
        "events": events,
        "sequence": sequence,
        # Carimbo da última coleta: é por ele que a página sabe que a consulta
        # manual terminou, em vez de adivinhar pelo tempo.
        "updated": updated.isoformat() if updated else None,
        # Consulta local e barata: a página não fica esperando o ciclo
        # do servidor para mostrar o que já foi coletado.
        "poll": POLL_SECONDS,
    }


class SettingsError(ValueError):
    """Recusa do POST /settings, com um `code` ao lado da mensagem.

    A mensagem é inglês de servidor e o painel é traduzido: quem decide o
    texto na tela é o catálogo, pelo `code`, e a mensagem daqui fica como
    reserva — a mesma regra dos rótulos de coluna.
    """

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def apply_settings(state, payload, base, wake):
    """Validação igual à da linha de comando; nada é gravado no .env."""
    projects = payload.get("projects")
    interval = str(payload.get("interval", "")).strip()
    if not isinstance(projects, list) or not projects:
        raise SettingsError("no-targets", "Provide at least one project or group.")
    targets = []
    for value in projects:
        if not isinstance(value, str) or not value.strip():
            raise SettingsError("invalid-target", "Each project must be a non-empty string.")
        value = value.strip()
        # O painel devolve o `value` de /projects (e o `meta.targets` de /data),
        # que já é a forma canônica, escapada. Escapá-la de novo quebraria tudo:
        # "g%2Fp" não tem mais barra e seria recusado, e "groups/g%2Fsub" viraria
        # "groups/g%252Fsub", um alvo que não existe.
        if canonical_target(value):
            target = value
        else:
            try:
                target = project_path(value, base)
            except ValueError as exc:
                raise SettingsError("invalid-target", str(exc)) from None
        # Duplicata some, e a ordem escolhida se mantém.
        if target not in targets:
            targets.append(target)
    if len(targets) > MAX_TARGETS:
        raise SettingsError("too-many-targets",
                            f"Choose at most {MAX_TARGETS} projects or groups.")
    try:
        minutes = float(interval)
    except ValueError:
        raise SettingsError("invalid-interval", "Interval must be a number of minutes.") from None
    if not math.isfinite(minutes) or minutes <= 0:
        raise SettingsError("interval-not-positive",
                            "Interval must be a positive, finite number.")
    with state["lock"]:
        changed = targets != state["targets"]
        state["targets"], state["interval"] = targets, minutes
        if changed:
            state["rows"], state["updated"], state["events"] = [], None, []
            state["failed"] = []
    log(f"Panel: {len(targets)} target(s) every {minutes:g} minute(s), "
        "this run only.")
    wake.set()


def render_report(rows, settings, failed=(), width=None, links=None):
    """O relatório do terminal: linha de resumo e tabela, como o painel as mostra.

    Filtra e ordena com o que `settings` resolveu e repassa colunas, cor e
    regras de destaque ao desenho. Sem linhas, só o resumo."""
    chosen = arrange(rows, settings.sort, settings.authors, settings.pipelines,
                     settings.review, settings.direction or "")
    summary = summary_line(rows, settings.language, shown=len(chosen), failed=failed)
    if not chosen:
        return summary
    table = render_table([drawable_row(row, settings.likes_highlight) for row in chosen],
                         REPORT_COLUMNS, width=width, links=links,
                         hidden_columns=settings.hidden_columns,
                         column_order=settings.column_order, color=settings.color,
                         row_rules=settings.row_rules)
    return f"{summary}\n{table}"
