"""O domínio do monitor: o snapshot de um MR, a varredura dos alvos e o relatório.

Tudo o que transforma o que o GitLab devolveu em linhas, eventos e histórico:
`scan` é a passagem única que o terminal, o modo `monitorar` e o painel partilham,
e `serialize_row` descreve cada linha como `/data` a entrega. Depende só de
`monitor_io`, `monitor_gitlab` e `monitor_text`; a CLI e o painel dependem dele.
"""

import collections
import hashlib
import json
import re
from datetime import datetime, timezone
from urllib.parse import unquote, urlsplit

from monitor_gitlab import RateLimited, graphql_discussions, graphql_row
from monitor_io import ROOT, log, notify
from monitor_text import translate


def snapshot(row, discussions, mine=False, involved=False, reviewing=False):
    pipeline = row["head_pipeline"]
    return {
        "title": row["title"], "url": row["web_url"], "likes": row["upvotes"],
        # Autoria e "meu" ficam no snapshot para o evento de um MR que saiu da
        # lista ainda dizer de quem era, sem outra consulta ao GitLab.
        "author": (row.get("author") or {}).get("username", "—"), "mine": mine,
        "involved": involved,
        # Se EU sou assignee ou revisora: é o que dispara o evento "review".
        "reviewing": reviewing,
        "pipeline": None if pipeline is None else {
            "id": pipeline["id"], "status": pipeline["status"],
        },
        "discussions": {d["id"]: discussion_snapshot(d) for d in discussions},
    }


def discussion_snapshot(discussion):
    notes = discussion["notes"]
    resolvable = any(note.get("resolvable") for note in notes)
    resolved = bool(notes[0].get("resolved")) if resolvable and notes else None
    return {"notes_count": len(notes), "resolved": resolved}


def pipeline_label(value):
    return "sem pipeline" if value is None else f'#{value["id"]} {value["status"]}'


# width é a largura da coluna na tabela de terminal; cell e weight descrevem
# a mesma coluna no painel web (que tipo de célula desenhar e quanto da
# largura ela recebe). Ficam aqui, e não no frontend, para que a lista de
# colunas tenha um dono só — o painel apenas desenha o que /data descreve.
Column = collections.namedtuple("Column", "key label width cell weight")

REPORT_COLUMNS = (Column("likes", "Likes", 8, "likes", 10),
                  Column("mr", "MR", 54, "link", 50),
                  Column("author", "Autor", 18, "text", 18),
                  Column("threads", "Threads", 15, "badge", 13),
                  Column("openers", "Participantes", 30, "text", 20),
                  Column("review", "Revisão", 24, "people", 16),
                  Column("mergeable", "Mergeável", 15, "badge", 13),
                  Column("conflicts", "Conflitos", 15, "badge", 13),
                  Column("pipeline", "Pipeline", 16, "badge", 13),
                  Column("updated_label", "Atualizado", 13, "time", 18),
                  Column("created_label", "Criado", 12, "text", 14),
                  Column("age_label", "Idade", 13, "time", 12))

# O painel de detalhe de uma linha, descrito como as colunas: o backend diz
# quais seções existem, em que ordem e de que tipo; o painel só as desenha.
# band separa quem ("people") do que ("work"); kind diz a forma do payload:
# "people-state" (pessoas, com estado quando há), "counts" (rótulo e número) e
# "facts" (par chave/valor). O texto de cada seção nasce no catálogo do
# frontend: serialize_row() só leva valores crus.
Section = collections.namedtuple("Section", "key label kind band")

DETAIL_SECTIONS = (Section("review", "Dados", "people-state", "people"),
                   Section("involvement", "Envolvimento", "people-state", "people"),
                   Section("conversation", "Conversa", "counts", "work"),
                   Section("state", "Estado", "facts", "work"))

# Só emoji de largura leste-asiática W: os de largura ambígua são desenhados
# com duas colunas por muitos terminais e desalinhariam a tabela.
PIPELINE_STATUS = {
    "success": "\N{WHITE HEAVY CHECK MARK} sucesso",
    "failed": "\N{CROSS MARK} falhou",
    "running": "\N{ANTICLOCKWISE DOWNWARDS AND UPWARDS OPEN CIRCLE ARROWS} rodando",
    "created": "\N{HOURGLASS WITH FLOWING SAND} criada",
    "preparing": "\N{HOURGLASS WITH FLOWING SAND} preparando",
    "pending": "\N{HOURGLASS WITH FLOWING SAND} pendente",
    "waiting_for_resource": "\N{HOURGLASS WITH FLOWING SAND} aguardando",
    "canceled": "\N{MEDIUM WHITE CIRCLE} cancelada",
    "canceling": "\N{MEDIUM WHITE CIRCLE} cancelando",
    "skipped": "\N{BLACK RIGHT-POINTING DOUBLE TRIANGLE} pulada",
    "manual": "\N{RAISED HAND} manual",
    "scheduled": "\N{ALARM CLOCK} agendada",
}


# A partir de quantos 👍 o MR ganha destaque visual na tabela.
LIKES_HIGHLIGHT = 2

# Marca o MR cujos likes incluem o seu. Um sinal estreito, e não um emoji: de
# largura previsível em uma coluna, sem desalinhar a tabela do terminal.
MINE_MARK = "\N{CHECK MARK}"

# Tom semântico por intenção, conforme o guia de feedback.
PIPELINE_TONES = {"success": "success", "failed": "danger", "running": "info",
                  "created": "warning", "preparing": "warning", "pending": "warning",
                  "waiting_for_resource": "warning"}

# mergeable/conflicts vêm da GraphQL (ver GitLab.track); ausentes em dados
# de teste mais antigos, daí o rótulo de "desconhecido" para None.
UNKNOWN_LABEL = "— desconhecido"
MERGEABLE_LABEL = {True: "\N{WHITE HEAVY CHECK MARK} mergeável", False: "\N{CROSS MARK} bloqueado"}
CONFLICT_LABEL = {True: "\N{CROSS MARK} conflito", False: "\N{WHITE HEAVY CHECK MARK} sem conflito"}


def repository_path(web_url):
    """`grupo/projeto`, como o GitLab o escreve na URL. O rótulo curto (BE/FE)
    cabe na coluna MR; aqui, no detalhe, vale o caminho inteiro — com vários
    alvos monitorados, a abreviação não diz de qual grupo a linha veio."""
    return unquote(urlsplit(web_url).path.split("/-/", 1)[0]).strip("/")


def project_label(web_url):
    """BE/FE para os repositórios do time; nome curto para qualquer outro."""
    name = urlsplit(web_url).path.split("/-/", 1)[0].strip("/").rsplit("/", 1)[-1]
    for suffix, label in (("-backend", "BE"), ("-frontend", "FE")):
        if name.endswith(suffix):
            return label
    return name


ThreadSummary = collections.namedtuple(
    "ThreadSummary", "threads resolved comments openers responders open_threads")


def thread_summary(discussions, skip_self_only=None):
    """Separa o que o GitLab chama de discussão em três coisas: thread (tem nota
    resolvível), comentário avulso (não tem) e nota de sistema (label, assignee,
    branch), que não conta nem como participação.

    openers: quem abriu cada thread. responders: quem respondeu nela ou deixou
    comentário avulso, sem repetir e sem quem já abriu alguma. open_threads: uma
    entrada {"username", "notes", "replies"} por thread não resolvida, na ordem
    da API — `replies` são as OUTRAS pessoas que escreveram nela, sem repetir.
    Quem abriu não entra ali nem quando volta para comentar sozinho: uma thread
    só com notas de quem a abriu continua sem resposta, e é essa diferença que
    `notes` sozinho não diz.

    skip_self_only: usuário cujas threads "sozinhas" (só notas dele mesmo,
    ninguém mais participou) não contam — pensado para quando o usuário é o
    autor do MR e comenta com ele mesmo. Essa thread sai de todos os números
    de thread, mas o autor dela continua participante."""
    total = resolved = comments = 0
    openers, responders, open_threads = [], [], []
    for discussion in discussions:
        todas = discussion["notes"]
        notes = [note for note in todas if not note.get("system")]
        if not notes:
            continue  # só nota de sistema: ruído
        authors = [note["author"]["username"] for note in notes]
        resolvable = any(note.get("resolvable") for note in todas)
        if resolvable and skip_self_only and set(authors) == {skip_self_only}:
            responders.append(skip_self_only)
            continue
        if not resolvable:
            comments += 1
            responders.extend(authors)
            continue
        total += 1
        openers.append(authors[0])
        responders.extend(authors[1:])
        if todas[0].get("resolved"):
            resolved += 1
        else:
            respostas = [name for name in dict.fromkeys(authors[1:]) if name != authors[0]]
            open_threads.append({"username": authors[0], "notes": len(notes),
                                 "replies": respostas})
    openers = list(dict.fromkeys(openers))
    responders = [name for name in dict.fromkeys(responders) if name not in openers]
    return ThreadSummary(total, resolved, comments, openers, responders, open_threads)


def pipeline_status(pipeline):
    """Status da pipeline do MR; estado desconhecido aparece como veio da API."""
    if pipeline is None:
        return "— sem pipeline"
    return PIPELINE_STATUS.get(pipeline["status"], f'\N{BULLET} {pipeline["status"]}')


EPOCH = datetime.min.replace(tzinfo=timezone.utc)


def created_at(value):
    """ISO 8601 do GitLab; data ausente ou ilegível vai para o fim da lista."""
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError):
        return EPOCH


# Limiar, singular e plural de cada unidade, da mais larga para a mais
# estreita: a primeira que caiba na diferença decide a unidade exibida,
# como o GitLab faz na própria página ("3 hours ago", "23 minutes ago").
RELATIVE_UNITS = (
    (365 * 86400, "ano", "anos"), (30 * 86400, "mês", "meses"),
    (86400, "dia", "dias"), (3600, "hora", "horas"), (60, "minuto", "minutos"),
)


def relative_time(moment, now=None):
    """"3 hours ago", "23 minutes ago": mesma granularidade da página do GitLab.

    now é parâmetro só para teste determinístico; na operação normal é
    sempre o instante da própria consulta, recalculado a cada ciclo.
    """
    if moment <= EPOCH:
        return "—"
    seconds = ((now or datetime.now(timezone.utc)) - moment).total_seconds()
    if seconds < 60:
        return "agora mesmo"
    for duration, singular, plural in RELATIVE_UNITS:
        amount = int(seconds // duration)
        if amount >= 1:
            return f"há {amount} {singular if amount == 1 else plural}"
    return "agora mesmo"  # inalcançável: minuto já cobriu segundos >= 60


# O GitLab considera rascunho o título que começa assim, sem diferenciar caixa.
DRAFT_TITLE = re.compile(r"^\s*(draft|wip):", re.IGNORECASE)


# Tom da célula "review" pelo MEU estado de revisão; os demais ficam neutros.
REVIEW_TONES = {"unreviewed": "warning", "requested_changes": "danger",
                "approved": "success", "reviewed": "success"}


def report_row(row, discussions, mine=False, me=None, likes_highlight=LIKES_HIGHLIGHT):
    author = (row.get("author") or {}).get("username", "—")
    # Só ignora thread "comigo mesma sozinha" no MEU próprio MR: como
    # revisora, minhas threads nos MRs de outra pessoa continuam contando.
    summary = thread_summary(
        discussions, skip_self_only=me if me and me == author else None)
    total, resolved, comments = summary.threads, summary.resolved, summary.comments
    # A coluna Participantes (e o fato `participants`) responde "alguém de fora
    # olhou?": o autor comentando no próprio MR não conta, então sai daqui.
    # O detalhe (`thread_openers`/`thread_responders`, abaixo) responde "quem
    # está nesta conversa?" e MANTÉM o autor de propósito: openThreads pode
    # listá-lo, e o painel não pode mostrar um nome em Conversa e escondê-lo
    # em Envolvimento.
    openers = [name for name in summary.openers + summary.responders if name != author]
    # "Envolvida" é mais largo que "curti": o GitLab em geral não deixa curtir
    # o próprio MR, então só o 👍 calaria justamente os MRs de quem olha.
    involved = bool(mine or (me and (me == author or me in openers)))
    # `openers` já tira o autor, então "participei" no MR alheio é estar nele.
    created = created_at(row.get("created_at"))
    updated = created_at(row.get("updated_at"))
    mergeable = row.get("mergeable")
    conflicts = row.get("conflicts")
    # Campo ausente ou null é lista vazia, o caminho comum na GraphQL.
    assignees = list(row.get("assignees") or [])
    reviewers = list(row.get("reviewers") or [])
    my_review_state = next((state for name, state in reviewers if me and name == me), "")
    # Uma pessoa que é assignee e revisora aparece uma vez só no rótulo.
    people = list(dict.fromkeys(assignees + [name for name, _ in reviewers]))
    return {
        "likes": f'{row["upvotes"]} \N{THUMBS UP SIGN}' + (f" {MINE_MARK}" if mine else ""),
        "mine": mine,
        "involved": involved,
        # Quem reagiu com 👍, pelo awardEmoji da mesma consulta; mostrado
        # abaixo da contagem no painel web, sem chamada extra ao GitLab.
        "likers": list(row.get("likers") or []),
        "mr": f'{project_label(row["web_url"])} #{row["iid"]} {row["title"]}',
        # Campos que o monitoramento não exigia: ausência não derruba o ciclo.
        "author": (row.get("author") or {}).get("username", "—"),
        "threads": f"{resolved}/{total} resolvidas" if total else "sem threads",
        # Contagem crua e lista de nomes: o painel monta o texto no idioma
        # ativo, e o rótulo acima continua sendo o do terminal.
        "threads_resolved": resolved,
        "threads_total": total,
        "comments": comments,
        # Crus, só para o detalhe da linha: quem abriu thread, quem respondeu
        # ou comentou, e as threads em aberto. Não viram `facts`.
        "thread_openers": list(summary.openers),
        "thread_responders": list(summary.responders),
        "open_threads": list(summary.open_threads),
        "reactions": [dict(item) for item in row.get("reactions") or []],
        "pipeline_url": row.get("pipeline_path"),
        "openers_names": list(openers),
        "openers": ", ".join(openers) or "—",
        # Rótulo do terminal; os valores crus vão ao lado para o painel.
        "review": " · ".join(people) or "—",
        # A mesma lista do rótulo, crua: no painel cada pessoa ocupa uma
        # linha, e juntar nomes num texto só obrigaria a tela a parti-lo.
        "review_names": people,
        "repository": repository_path(row["web_url"]),
        "assignees_names": assignees,
        "reviewers_list": reviewers,
        "assigned_to_me": bool(me and me in assignees),
        "reviewing_mine": bool(me and any(name == me for name, _ in reviewers)),
        "my_review_state": my_review_state,
        "review_tone": REVIEW_TONES.get(my_review_state),
        "mergeable": MERGEABLE_LABEL.get(mergeable, UNKNOWN_LABEL),
        # Valores crus (o rótulo "—" não diz quantos são nem se é rascunho):
        # alimentam os "facts" que o painel compara em vez de ler o texto.
        "participants": len(openers),
        "mergeable_value": mergeable,
        "conflicts_value": conflicts,
        "draft": bool(DRAFT_TITLE.match(row.get("title") or "")),
        # Mesmo tom do pipeline "success": mesclável é o estado bom, não neutro.
        "mergeable_tone": "success" if mergeable is True else "danger" if mergeable is False else None,
        "conflicts": CONFLICT_LABEL.get(conflicts, UNKNOWN_LABEL),
        "conflicts_tone": "danger" if conflicts else None,
        "pipeline": pipeline_status(row["head_pipeline"]),
        # Tons: o HTML os desenha como selo e o terminal como cor (monitor_table).
        "pipeline_tone": PIPELINE_TONES.get((row["head_pipeline"] or {}).get("status")),
        "threads_tone": ("success" if total and resolved == total
                         else "warning" if total else None),
        # Dois ou mais 👍: destaque, para o MR pronto saltar aos olhos. O
        # limite vem por parâmetro, como em serialize_row; zero desliga.
        "likes_tone": ("strong" if likes_highlight and row["upvotes"] >= likes_highlight
                       else None),
        "url": row["web_url"],
        # Carrega o fato até a linha: quem avisa é o painel (meta.truncated) e
        # o terminal (uma linha por ciclo), e os dois leem a linha pronta.
        "threads_truncated": bool(row.get("threads_truncated")),
        "created": created,
        "created_label": f"{created:%d/%m/%Y}" if created > EPOCH else "—",
        "created_title": f"{created:%d/%m/%Y %H:%M}" if created > EPOCH else "",
        # A mesma helper do "atualizado", aplicada à criação.
        "age_label": relative_time(created),
        # Relativo, como a própria página do GitLab mostra ("3 hours ago");
        # a data e hora exatas ficam só no título do elemento, na web.
        "updated": updated,
        "updated_label": relative_time(updated),
        "updated_title": f"{updated:%d/%m/%Y %H:%M}" if updated > EPOCH else "",
        # Valores crus, usados só para ordenar e filtrar no painel.
        "upvotes": row["upvotes"],
        "unresolved": total - resolved,
        "status": (row["head_pipeline"] or {}).get("status") or "",
    }


def report(client, targets, likes_highlight=LIKES_HIGHLIGHT):
    """Uma única passagem pelos MRs abertos, sem histórico e sem notificação.

    Devolve (linhas, alvos que não responderam): sem o segundo, a tabela de um
    ciclo parcial encolheria em silêncio."""
    _, _, rows, failed = scan(client, targets, likes_highlight=likes_highlight)
    return rows, failed


def drawable_row(row, likes_highlight=LIKES_HIGHLIGHT):
    """A linha de report_row() com os `facts` que só serialize_row() monta.

    render_table lê `row[coluna]` e `row["<coluna>_tone"]` (report_row) e as
    regras de destaque leem `row["facts"]` (serialize_row); nenhuma das duas
    formas serve sozinha, e sem os facts toda regra deixaria de casar, calada."""
    return {**row, "facts": serialize_row(row, likes_highlight)["facts"]}


# O `text` do evento é o do painel (e do mock e das jornadas) e continua em
# inglês; cada chave abaixo o escreve a partir de `params`. O terminal não o usa:
# traduz a mesma chave pelo catálogo (event_line).
EVENT_TEXTS = {
    "event.opened": "NEW MR OPENED",
    "event.left-merged": "MERGED",
    "event.left-closed": "CLOSED",
    "event.left-other": "LEFT THE OPEN LIST ({state})",
    "event.likes": "LIKES {before} → {after}",
    "event.review-requested": "REVIEW REQUESTED FROM YOU",
    "event.review-removed": "NO LONGER ASSIGNED TO YOU FOR REVIEW",
    "event.pipeline": "PIPELINE {before} → {after}",
    "event.discussions": "DISCUSSIONS {before} → {after}",
    "event.threads-resolved": "{count} DISCUSSION(S) RESOLVED",
    "event.threads-reopened": "{count} DISCUSSION(S) REOPENED",
    "event.threads-replied": "{count} DISCUSSION(S) WITH NEW REPLY",
}


def discussion_changes(old, new):
    """Mudanças de discussão como [(chave do catálogo, params)]."""
    # Identifica discussões pelo id: as que só existem de um lado já são
    # cobertas pela diferença de quantidade, não geram evento duplicado.
    changes = []
    if len(old) != len(new):
        changes.append(("event.discussions", {"before": len(old), "after": len(new)}))
    resolved = reopened = replied = 0
    for discussion_id, current in new.items():
        previous = old.get(discussion_id)
        if previous is None:
            continue
        if previous["resolved"] != current["resolved"]:
            if current["resolved"]:
                resolved += 1
            else:
                reopened += 1
        if current["notes_count"] > previous["notes_count"]:
            replied += 1
    for key, count in (("event.threads-resolved", resolved), ("event.threads-reopened", reopened),
                       ("event.threads-replied", replied)):
        if count:
            changes.append((key, {"count": count}))
    return changes


def scan_target(client, project, previous, likes_highlight=LIKES_HIGHLIGHT):
    """Uma passagem por um único alvo: snapshots, eventos e linhas da tabela.

    `previous` são os snapshots deste alvo (ou None na primeira passagem).
    """
    current, removed, rows, rows_by_key = {}, {}, [], {}
    # Um único GraphQL por ciclo: MRs, pipeline, threads (com quem abriu),
    # likes próprios e usuário atual juntos. Ver GitLab.track.
    _, por_chave, mine, me = client.track(project)
    for key, node in por_chave.items():
        row = graphql_row(node, client.web_root)
        discussions = graphql_discussions(node)
        table_row = report_row(row, discussions, key in mine, me=me,
                               likes_highlight=likes_highlight)
        current[key] = snapshot(row, discussions, key in mine, table_row["involved"],
                                table_row["assigned_to_me"] or table_row["reviewing_mine"])
        rows.append(table_row)
        rows_by_key[key] = table_row
    # Confirma saídas individualmente; 403/404 nunca significam "mesclado".
    # A listagem já filtra por "opened": o que sumiu de um ciclo para o
    # outro é o único caso que ainda precisa de confirmação por MR.
    for iid in (previous or {}).keys() - current.keys():
        row = client.detail(project, iid)
        if row["state"] == "opened":
            # O REST não diz nada sobre a minha revisão: herda o que já havia
            # (e, se não havia nada, também não afirma nada).
            current[iid] = snapshot(row, client.discussions(project, iid))
            if "reviewing" in previous[iid]:
                current[iid]["reviewing"] = previous[iid]["reviewing"]
            else:
                del current[iid]["reviewing"]
        else:
            removed[iid] = row["state"]
    # Mais recentes primeiro; o rótulo só desempata datas idênticas.
    rows.sort(key=lambda item: item["mr"])
    rows.sort(key=lambda item: item["created"], reverse=True)
    events = []
    if previous is None:
        return current, events, rows
    for iid in sorted(current.keys() | previous.keys(), key=lambda key: tuple(map(int, key.split(":")))):
        new, old = current.get(iid), previous.get(iid)
        row = new or old
        # A chave de grupo é "project_id:iid"; só o número do MR é exibido,
        # já que a URL do evento identifica o projeto sem ambiguidade.
        header = f'!{iid.split(":")[-1]} — {row["title"]}'
        # O tipo é o que o painel filtra; a chave e os valores são o que o
        # terminal traduz, e o texto em inglês continua sendo o do painel.
        changes = []
        if old is None:
            changes.append(("opened", "event.opened", {}))
        elif new is None:
            state = removed[iid]
            if state in ("merged", "closed"):
                changes.append(("left", f"event.left-{state}", {}))
            else:
                changes.append(("left", "event.left-other", {"state": state}))
        else:
            if old["likes"] != new["likes"]:
                changes.append(("likes", "event.likes", {"before": old["likes"], "after": new["likes"]}))
            # Snapshot anterior à existência do campo (histórico em disco) não
            # diz nada sobre a minha revisão: sem comparação, sem aviso falso.
            if "reviewing" in old and old["reviewing"] != new.get("reviewing", old["reviewing"]):
                changes.append(("review", "event.review-requested" if new["reviewing"]
                                else "event.review-removed", {}))
            if old["pipeline"] != new["pipeline"]:
                changes.append(("pipeline", "event.pipeline", {
                    "before": pipeline_label(old["pipeline"]), "after": pipeline_label(new["pipeline"])}))
            changes.extend(("threads", key, params) for key, params in
                           discussion_changes(old["discussions"], new["discussions"]))
        # Os fatos crus do MR, para quem avalia regra sobre o evento. Só existem
        # para MR com linha na tabela (não para o que saiu), e são montados uma
        # vez por MR, não uma por evento: todos os eventos dele partilham o dict.
        extra = {}
        if changes and iid in rows_by_key:
            extra["facts"] = serialize_row(rows_by_key[iid], likes_highlight)["facts"]
        for kind, key, params in changes:
            # Uma informação por linha: identificação, mudança e link.
            change = EVENT_TEXTS[key].format(**params)
            events.append({
                "kind": kind, "text": f'{header}\n{change}\n{row["url"]}',
                "key": key, "params": params,
                "mr": iid, "title": row["title"], "author": row.get("author", "—"),
                "url": row["url"], "likes": row["likes"], "mine": row.get("mine", False),
                "involved": row.get("involved", False),
                "draft": bool(DRAFT_TITLE.match(row["title"] or "")),
                **extra,
            })
    return current, events, rows


def scan(client, targets, previous=None, likes_highlight=LIKES_HIGHLIGHT):
    """Uma passagem por todos os alvos: {alvo: snapshots}, eventos, linhas e falhas.

    A chave de um MR (`iid` ou `project_id:iid`) só é única dentro do alvo, por
    isso o snapshot é aninhado por alvo e cada um é comparado com o próprio
    anterior. Monitoramento e painéis partilham esta função para que a tabela e
    os eventos venham do mesmo conjunto de requisições, sem consultar duas vezes.
    """
    current, events, rows, seen, failures = {}, [], [], set(), []
    for target in targets:
        before = (previous or {}).get(target)
        try:
            snapshots, target_events, target_rows = scan_target(client, target, before, likes_highlight)
        except (RuntimeError, KeyError, TypeError) as exc:
            # Um alvo com falha não derruba os outros: mantém a referência
            # anterior e não contribui com linhas nem eventos neste ciclo.
            failures.append((target, exc))
            if before is not None:
                current[target] = before
            continue
        current[target] = snapshots
        # O mesmo MR pode aparecer em dois alvos (projeto e grupo que o contém):
        # vale a primeira ocorrência, na ordem dos alvos. A URL de linhas e de
        # eventos já vistos em alvos anteriores vale para os dois, porque um MR
        # que saiu da lista (merged/closed) emite evento sem ter linha.
        rows.extend(item for item in target_rows if item["url"] not in seen)
        events.extend(item for item in target_events if item["url"] not in seen)
        seen.update(item["url"] for item in target_rows)
        seen.update(item["url"] for item in target_events)
    if failures and len(failures) == len(targets):
        # Nada foi coletado: quem chamou precisa saber, como com um alvo só.
        # O terminal diz de quais alvos foi: a exceção guarda a lista inteira.
        # Prefere a que sabe a espera: um 429 só chega ao laço se for ELA a
        # levantada, e o 429 costuma valer para o token, não para um alvo.
        last = next((exc for _, exc in failures if isinstance(exc, RateLimited)),
                    failures[-1][1])
        last.failed_targets = [target for target, _ in failures]
        raise last from None
    for target, exc in failures:
        log(str(exc) if isinstance(exc, RuntimeError)
            else f"Unexpected response from GitLab for {unquote(target)}; previous snapshot preserved.")
    # O teto de 100 discussões por MR não pode passar em silêncio: sem esta
    # linha, a contagem de threads sai errada e nada no terminal o diz.
    truncated = [row["mr"] for row in rows if row.get("threads_truncated")]
    if truncated:
        log("GitLab returned more than 100 discussions for these MRs; their thread "
            "counts are incomplete: " + ", ".join(truncated))
    # Mais recentes primeiro, sobre a união; o rótulo só desempata datas idênticas.
    rows.sort(key=lambda item: item["mr"])
    rows.sort(key=lambda item: item["created"], reverse=True)
    return current, events, rows, [target for target, _ in failures]


def next_wait(base, rate_limit_wait):
    """Espera até a próxima consulta, em segundos.

    O `Retry-After` de um 429 é PISO, nunca teto: ele adia a volta seguinte,
    mas não pode adiantá-la para antes do intervalo que a pessoa pediu. Os
    dois laços (modo monitorar e painel web) usam esta conta, para não
    divergirem no primeiro ajuste. Mora aqui, e não em um dos dois, para que o
    laço do servidor e o da CLI dependam do domínio, e não um do outro. A CLI
    já importa o servidor e poderia ter tomado a conta de lá: foi escolha de
    colocação, não impossibilidade.
    """
    return max(base, rate_limit_wait) if rate_limit_wait else base


def count_snapshots(snapshots):
    """Quantos MRs há num snapshot aninhado por alvo."""
    return sum(len(item) for item in snapshots.values())


def collect(client, targets, previous):
    current, events, _, _ = scan(client, targets, previous)
    return current, events


def history_path(base, targets, prefix=""):
    """O arquivo de referência de um conjunto de alvos.

    Ordenar deixa a chave independente da ordem dos alvos; "\n" não aparece em
    caminho de projeto. O `prefix` separa os modos: o `monitorar` usa o nome nu,
    e o painel web usa `panel-`, para um não ler a referência do outro.
    """
    key = hashlib.sha256((f"{base}/" + "\n".join(sorted(targets))).encode()).hexdigest()[:24]
    return ROOT / "gitlab-history" / f"{prefix}{key}.json"


def panel_history_path(base, targets):
    """O arquivo do painel web, separado do `monitorar` pelo prefixo."""
    return history_path(base, targets, "panel-")


def load_reference(path):
    """Os snapshots guardados, ou None quando não dá para aproveitá-los.

    Diferente do `monitorar`, aqui nada derruba o processo: o painel web sobe
    do mesmo jeito e recomeça a referência. Arquivo recusado vira uma linha de
    log — some em silêncio seria pior que começar do zero sem avisar.
    """
    if not path.exists():
        return None
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        log(f"Could not read the panel reference at {path}: {exc}. Starting a new one.")
        return None
    if (not isinstance(stored, dict) or stored.get("version") != 3
            or not isinstance(stored.get("targets"), dict)
            or not valid_snapshots(stored["targets"])):
        log(f"Incompatible panel reference at {path}; starting a new one. "
            "Nothing was overwritten until the next successful pass.")
        return None
    return stored["targets"]


def valid_snapshots(targets):
    """True quando cada alvo guarda um dicionário de chaves "<iid>" ou "<a>:<b>".

    A validação vai até a CHAVE porque `scan_target` faz `int()` nela: uma
    chave fora do formato, num arquivo editado à mão ou escrito por uma versão
    futura, levantaria ValueError dentro da thread do painel.
    """
    for snapshots in targets.values():
        if not isinstance(snapshots, dict):
            return False
        for key in snapshots:
            if not isinstance(key, str) or not all(part.isdecimal() for part in key.split(":")):
                return False
    return True


def web_label(text):
    """O mesmo rótulo sem o glifo da frente.

    Na tabela do terminal o emoji é o único recurso visual disponível, mas no
    painel o selo já diz o estado pela cor do tom semântico: repetir o glifo
    ali seria ícone como texto, que o Design System não aceita."""
    primeiro, _, resto = str(text).partition(" ")
    return resto if resto and not any(c.isalnum() for c in primeiro) else text


def hours_since(moment, now):
    """Horas inteiras desde `moment`; data desconhecida (EPOCH) vira 0, para
    não ser lida como "parado há milhões de horas" por uma regra de destaque."""
    if moment <= EPOCH:
        return 0
    return max(0, int((now - moment).total_seconds() // 3600))


def detail_payloads(row, now):
    """{chave de DETAIL_SECTIONS: payload} só com valores crus, sem frase pronta.

    A poda é o que segura o tamanho de /data, que carrega o detalhe de todas as
    linhas a cada ciclo: seção sem conteúdo não é emitida. Zero, lista vazia,
    None e False não contam como conteúdo, com uma exceção: `mergeable` False
    ("não pode mesclar") é informação, não ausência, e só o None é ausência."""
    payloads = {
        # O repositório existe sempre, então a seção "Dados" nunca é podada:
        # é o único item dela que não depende de haver gente no MR.
        "review": {"repository": row["repository"],
                   "assignees": list(row["assignees_names"]),
                   "reviewers": [{"username": name, "state": state}
                                 for name, state in row["reviewers_list"]]},
        "involvement": {"likers": list(row.get("likers") or []),
                        "reactions": [dict(item) for item in row["reactions"]],
                        "openers": list(row["thread_openers"]),
                        "responders": list(row["thread_responders"])},
        "conversation": {"threads": row["threads_total"],
                         "resolved": row["threads_resolved"],
                         "comments": row["comments"],
                         "openThreads": [dict(item) for item in row["open_threads"]]},
        "state": {"pipelineStatus": row["status"] or None,
                  "pipelineUrl": row["pipeline_url"],
                  "mergeable": row["mergeable_value"],
                  "conflicts": row["conflicts_value"],
                  "draft": row["draft"],
                  "ageHours": hours_since(row["created"], now),
                  "idleHours": hours_since(row["updated"], now)},
    }
    return {key: payload for key, payload in payloads.items()
            if any((value is not None) if name == "mergeable" else bool(value)
                   for name, value in payload.items())}


def serialize_row(row, likes_highlight=LIKES_HIGHLIGHT):
    """Linha pronta para JSON: uma célula por chave de REPORT_COLUMNS, já
    formatada por report_row() (texto e tom semântico). O painel desenha cada
    célula pelo "cell" da coluna, sem saber o que cada chave significa.

    likes_highlight é a preferência de quem está olhando o painel: a partir de
    quantos likes o selo ganha destaque. Zero desliga o destaque. Vem por
    parâmetro, e não do frontend decidindo sozinho, para o tom de uma célula
    continuar tendo um dono só."""
    likes_tone = "strong" if likes_highlight and row["upvotes"] >= likes_highlight else None
    now = datetime.now(timezone.utc)
    details = detail_payloads(row, now)
    payload = {
        "cells": {
            "mr": {"label": row["mr"], "url": row["url"]},
            "author": {"label": row["author"]},
            # O ícone vem daqui, e não do painel, pelo mesmo motivo do rótulo
            # e do tom: a coluna é descrita em um lugar só.
            "likes": {"label": str(row["upvotes"]), "tone": likes_tone,
                      "icon": "likes", "mine": bool(row.get("mine")),
                      "likers": list(row.get("likers") or [])},
            "threads": {"label": row["threads"], "tone": row.get("threads_tone"),
                        "icon": "threads", "resolved": row["threads_resolved"],
                        "total": row["threads_total"]},
            "openers": {"label": row["openers"], "names": row["openers_names"]},
            "review": {"label": row["review"], "tone": row.get("review_tone"),
                       "names": list(row["review_names"]),
                       "assignees": list(row["assignees_names"]),
                       "reviewers": [{"username": name, "state": state}
                                     for name, state in row["reviewers_list"]],
                       "state": row["my_review_state"]},
            "mergeable": {"label": web_label(row["mergeable"]), "tone": row.get("mergeable_tone"),
                          "value": row["mergeable_value"]},
            "conflicts": {"label": web_label(row["conflicts"]), "tone": row.get("conflicts_tone"),
                          "value": row["conflicts_value"]},
            "pipeline": {"label": web_label(row["pipeline"]), "tone": row.get("pipeline_tone"),
                         "status": row["status"]},
            # Data ausente ("—") não tem ISO: o painel mantém o rótulo.
            "updated_label": {"label": row["updated_label"],
                              "title": row.get("updated_title") or None,
                              "iso": row["updated"].isoformat() if row["updated"] > EPOCH else None},
            "created_label": {"label": row["created_label"],
                              "iso": row["created"].isoformat() if row["created"] > EPOCH else None},
            "age_label": {"label": row["age_label"],
                          "title": row.get("created_title") or None,
                          "iso": row["created"].isoformat() if row["created"] > EPOCH else None},
        },
        # Chaves de TRACKED_FIELDS que mudaram desde a última coleta.
        "changed": sorted(row.get("changed") or ()),
        # Os números e estados crus, que o texto das células não permite
        # comparar ("2 👍" não é 2). As horas saem daqui, e não da coleta,
        # para não envelhecerem entre uma consulta e outra do painel.
        "facts": {
            "likes": row["upvotes"],
            "unresolved": row["unresolved"],
            "participants": row["participants"],
            "mergeable": row["mergeable_value"],
            "conflicts": row["conflicts_value"],
            "pipeline": row["status"],
            "author": row["author"],
            "mine": bool(row.get("mine")),
            "involved": bool(row.get("involved")),
            # myReviewState é o enum do GitLab, cru, em minúsculas; só os quatro
            # valores nomeados em REVIEW_TONES ganham tom.
            "assignedToMe": row["assigned_to_me"],
            "reviewingMine": row["reviewing_mine"],
            "myReviewState": row["my_review_state"],
            "assignees": len(row["assignees_names"]),
            "reviewers": len(row["reviewers_list"]),
            "draft": row["draft"],
            "ageHours": hours_since(row["created"], now),
            "idleHours": hours_since(row["updated"], now),
        },
    }
    # Sem nenhuma seção, a chave não existe: a linha não paga o que não tem.
    if details:
        payload["details"] = details
    return payload


def event_header(event):
    """A linha de identificação: `!iid — título`, sem o id do projeto."""
    return f'!{str(event["mr"]).split(":")[-1]} — {event["title"]}'


def event_line(event, language):
    """As três linhas do terminal para um evento: identificação, mudança traduzida e link.

    Sem `key` (histórico, dublês antigos) ou com `language` None, vale o `text`
    em inglês, que é o do painel."""
    key = event.get("key")
    if language is None or not key:
        return event["text"]
    return "\n".join((event_header(event),
                      translate(key, language, **event.get("params", {})), event["url"]))


def event_blocks(events, language):
    """Um bloco por MR: um cabeçalho, uma linha por mudança e o link, na ordem em
    que o MR apareceu. Evento sem chave não se agrupa e sai como o `text`."""
    blocks, groups = [], {}
    for event in events:
        if language is None or not event.get("key"):
            blocks.append(event_line(event, language))
            continue
        group = groups.get(event["url"])
        if group is None:
            group = groups[event["url"]] = {"head": event_header(event), "url": event["url"], "lines": []}
            blocks.append(group)
        group["lines"].append(translate(event["key"], language, **event.get("params", {})))
    return ["\n".join((block["head"], *block["lines"], block["url"])) if isinstance(block, dict)
            else block for block in blocks]


def announce(events, notifications=True, language="pt", gate=None):
    """Imprime e notifica os eventos da passagem já feita; devolve quantos o gate silenciou.

    O gate filtra ANTES de imprimir e de notificar. A espera de cada MR só
    começa depois que a notificação foi entregue: lote não entregue volta no
    ciclo seguinte, em vez de gastar a espera sem ter avisado ninguém. Os eventos
    ficam no terminal mesmo sem notificação do sistema (`notifications` False)."""
    shown = gate.filter(events) if gate is not None else list(events)
    blocks = event_blocks(shown, language)
    for block in blocks:
        log(block)
    if shown and notifications and notify("GitLab: MR updates", "\n\n".join(blocks)) and gate is not None:
        gate.mark_notified(shown)
    return len(events) - len(shown)
