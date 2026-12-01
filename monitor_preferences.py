"""O arquivo de preferências: validação, primeira pintura, leitura e gravação.

Um arquivo só (`user-data/preferences.json`), ignorado pelo git. O backend valida
a casca; o conteúdo de cada chave é validado por quem a usa, no painel. Depende
de `monitor_io` (disco e log) e de `monitor_gitlab` (a forma canônica de um alvo e o
teto de alvos, que `preferred_targets` aplica); não conhece a CLI.
"""

import json
import math
import re
import threading
from datetime import datetime
from html import escape

from monitor_gitlab import MAX_TARGETS, canonical_target
from monitor_io import ROOT, log, save

# Preferências do painel: um arquivo só, ignorado pelo git, dono de tudo o que
# o painel guarda. O backend valida a casca; o conteúdo de cada chave é
# validado por quem o usa, no painel — exceto as de primeira pintura.
USER_DATA_DIR = ROOT / "user-data"
PREFERENCES_FILE = USER_DATA_DIR / "preferences.json"
PREFERENCES_VERSION = 1
PREFERENCES_MAX_BYTES = 262144
PREFERENCE_KEYS = ("theme", "language", "textSize", "density", "hiddenColumns",
                   "columnOrder", "likesHighlight", "filters", "rowRules",
                   "multiHighlight", "notifyRules", "presets",
                   "monitoredProjects", "interval")
# Estas quatro vão para o HTML: só valor de lista fechada.
FIRST_PAINT_CHOICES = {
    "theme": ("auto", "light", "dark"),
    "language": ("pt", "en"),
    "textSize": ("sm", "md", "lg"),
    "density": ("comfortable", "compact"),
}
PREFERENCES_LOCK = threading.Lock()

# De quantos em quantos minutos o painel coleta, se ninguém escolheu.
DEFAULT_INTERVAL = 15


def preferred_targets(preferences):
    """(alvos, intervalo) guardados nas preferências, ou ([], padrão).

    O arquivo é editável à mão: valor inválido faz a preferência inteira cair
    no padrão, nunca numa meia lista."""
    raw = preferences.get("monitoredProjects")
    targets = []
    if (isinstance(raw, list) and len(raw) <= MAX_TARGETS
            and all(canonical_target(item) for item in raw)):
        targets = list(dict.fromkeys(raw))
    interval = preferences.get("interval")
    try:
        # Inteiro enorme (10**400) estoura no float; cai no padrão como os demais.
        valid = (not isinstance(interval, bool) and isinstance(interval, (int, float))
                 and math.isfinite(float(interval)) and interval > 0)
    except OverflowError:
        valid = False
    return targets, float(interval) if valid else float(DEFAULT_INTERVAL)


def string_list(value, allowed=None):
    """Itens de texto não vazios, sem repetição e na ordem; o que não é lista
    vira (). Item inválido sai sozinho, sem derrubar os válidos."""
    if not isinstance(value, list):
        return ()
    kept = (item for item in value
            if isinstance(item, str) and item and (allowed is None or item in allowed))
    return tuple(dict.fromkeys(kept))


HTML_OPEN_TAG = re.compile(rb"<html\b[^>]*>", re.IGNORECASE)
FIRST_PAINT_ATTRIBUTES = (("theme", "data-theme-choice"), ("language", "data-language"),
                          ("textSize", "data-text-size"), ("density", "data-density"))
HTML_LANGUAGES = {"pt": "pt-BR", "en": "en"}


def inject_first_paint(html, preferences):
    """Escreve no <html> as preferências de primeira pintura, para o script do
    index.html aplicá-las antes de qualquer pintura. Só valor da lista fechada
    entra (reaplicada aqui, sem confiar em quem chama); sem nenhum válido, o
    HTML volta intacto. Atributos que não são nossos (ex.: do build) ficam."""
    if not isinstance(preferences, dict):
        return html
    written = []
    for key, attribute in FIRST_PAINT_ATTRIBUTES:
        value = preferences.get(key)
        if isinstance(value, str) and value in FIRST_PAINT_CHOICES[key]:
            written.append((key, attribute, value))
    match = HTML_OPEN_TAG.search(html)
    if not written or match is None:
        return html
    ours = {attribute for _, attribute, _ in written}
    language = next((v for k, _, v in written if k == "language"), None)
    kept = []
    lang = None
    attributes = re.findall(
        r"""([^\s=/>]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'>]+)))?""",
        match.group(0)[len(b"<html"):-1].decode("utf-8", "replace"))
    for name, double, single, bare in attributes:
        value = double or single or bare
        if name.lower() == "lang":
            lang = value
        elif name.lower() not in ours:
            kept.append(f' {name}="{escape(value, quote=True)}"' if (double or single or bare)
                        else f" {name}")
    if language is not None:
        lang = HTML_LANGUAGES[language]
    parts = ["<html"]
    if lang is not None:
        parts.append(f' lang="{escape(lang, quote=True)}"')
    parts += [f' {attribute}="{value}"' for _, attribute, value in written]
    parts += kept
    parts.append(">")
    tag = "".join(parts).encode("utf-8")
    return html[:match.start()] + tag + html[match.end():]


def clean_preferences(raw):
    """Só as chaves conhecidas; nas de primeira pintura, só valor da lista."""
    if not isinstance(raw, dict):
        raise ValueError("Preferences must be an object.")
    cleaned = {}
    for key in PREFERENCE_KEYS:
        if key not in raw:
            continue
        choices = FIRST_PAINT_CHOICES.get(key)
        if choices is not None and not (
                isinstance(raw[key], str) and raw[key] in choices):
            continue
        cleaned[key] = raw[key]
    return cleaned


def set_preferences_aside(path):
    """Renomeia o arquivo que não se conseguiu ler; nunca o sobrescreve."""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = path.with_name(f"{path.stem}.corrupt-{stamp}{path.suffix}")
    attempt = 0
    while target.exists():
        attempt += 1
        target = path.with_name(f"{path.stem}.corrupt-{stamp}-{attempt}{path.suffix}")
    path.replace(target)
    log(f"Unreadable preferences moved to {target.name}; using defaults.")


def reject_json_constant(name):
    raise ValueError(f"Non-finite number not allowed: {name}")


def parse_json_strict(text):
    """JSON sem NaN/Infinity, que o navegador não consegue ler de volta."""
    return json.loads(text, parse_constant=reject_json_constant)


def load_preferences(path=None):
    path = PREFERENCES_FILE if path is None else path
    empty = {"version": PREFERENCES_VERSION, "preferences": {}}
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return empty
    except OSError as exc:
        log(f"Could not read preferences ({type(exc).__name__}); using defaults.")
        return empty
    try:
        document = parse_json_strict(raw.decode("utf-8"))
        if (not isinstance(document, dict)
                or document.get("version") != PREFERENCES_VERSION):
            raise ValueError("Unsupported preferences document.")
        return {"version": PREFERENCES_VERSION,
                "preferences": clean_preferences(document.get("preferences"))}
    except (ValueError, RecursionError):
        try:
            set_preferences_aside(path)
        except OSError as exc:
            log(f"Could not move preferences aside ({type(exc).__name__}).")
        return empty


def store_preferences(payload, path=None):
    path = PREFERENCES_FILE if path is None else path
    if (not isinstance(payload, dict)
            or payload.get("version") != PREFERENCES_VERSION
            or not isinstance(payload.get("preferences"), dict)):
        raise ValueError("Invalid preferences document.")
    document = {"version": PREFERENCES_VERSION,
                "preferences": clean_preferences(payload["preferences"])}
    json.dumps(document, allow_nan=False)
    with PREFERENCES_LOCK:
        save(path, document)
    return document
