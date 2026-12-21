#!/usr/bin/env python3
"""Build the Make blueprints for the OvO courier bot: Scenario A (courier bot, fixed) and
Scenario C (admin bot).

Single sources of truth:
  src/stores.json                  -> store list (PLZ matching + region list in the prompt)
  src/system-prompt.template.txt   -> system prompt ([[REGIONS]] is filled in from stores.json)

Outputs (repository root):
  system-prompt.txt                -> final prompt, as it is embedded in the blueprint
  scenario-a-fixed.blueprint.json  -> importable Make blueprint, courier bot
  scenario-c-admin.blueprint.json  -> importable Make blueprint, admin bot

Run:  python3 tools/build.py
"""
import json
import re
import sys
from collections import OrderedDict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"

# --- IDs of the existing Make resources (section 12 of the original spec) -------------
CFG = {
    "hook_id": 4336894,              # Telegram webhook of the courier bot: None = add it in Make (module 1)
    "datastore_id": 237010,        # "OvO Data Store"
    "conn_courier_bot": 14184643,  # Telegram connection of @OvOKurierOnbordBot
    "conn_admin_bot": 14184666,    # Telegram connection of @OvOOnbordAdminBot (team notifications)
    "conn_gemini": 14184626,       # Google Gemini AI connection
    "admin_hook_id": 4336859,        # Telegram webhook of the admin bot: None = choose/create it in Make
    "team_chat_id": "-5203903912",  # group OvO_ondording_admin
    "model": "gemini-3.8-flash",
    "fallback_model": "gemini-3.5-flash-lite",  # used when the main model fails (e.g. 503 high demand)
    "thinking_level": "low",       # Gemini 3.x: low = quick answers; "" = model default
    "history_keep_chars": 2500,    # old history kept per candidate (1 MB data store limit!)
    "user_text_keep_chars": 500,   # max. characters of one candidate message stored in history
    "zone": "eu1.make.com",
}

# Make-documented filter operators used here (developers.make.com: "text:startwith", "exist").
ALLOWED_OPERATORS = {
    "exist", "notexist", "text:equal", "text:notequal",
    "text:startwith", "text:notstartwith", "number:greater", "boolean:equal",
}

# Required data store fields that Make does not default when a blueprint omits them
# (without them the module fails with "Missing value of required parameter").
UPSERT = {"upsert": True, "overwriteArrays": False}

# Regex literals verified to work on Make. Others (e.g. with [...] classes) are accepted
# when the scenario is saved but make every run fail ("Cannot initialize the scenario").
SAFE_REGEX = {"/\\D/g"}

# --- IML building blocks ---------------------------------------------------------------
# Module IDs:  1 trigger · 2 GetRecord · 10 ParseJSON (AI answer)
DIGITS = "replace(1.message.text; /\\D/g; emptystring)"
DET_PLZ = f"if(length({DIGITS}) = 5; {DIGITS}; emptystring)"          # 5-digit PLZ in this message
EFF_PLZ = f"ifempty({DET_PLZ}; 2.plz)"                                 # this message's PLZ, else stored
SOURCE_START = ('if(contains(lower(1.message.text); "indeed"); "Indeed"; '
                'if(contains(lower(1.message.text); "stepstone"); "Stepstone"; ifempty(2.source; "Direkt")))')
SOURCE_NEW = ('if(contains(lower(1.message.text); "indeed"); "Indeed"; '
              'if(contains(lower(1.message.text); "stepstone"); "Stepstone"; "Direkt"))')
REG_ID_START = ('ifempty(trim(replace(replace(replace(replace(replace(1.message.text; "/start"; emptystring); '
                '"indeed_"; emptystring); "indeed"; emptystring); "stepstone_"; emptystring); '
                '"stepstone"; emptystring)); 2.registration_id)')
REG_STATUS_START = ('if(contains(lower(1.message.text); "indeed"); '
                    'ifempty(2.registration_status; "form_completed_unverified"); 2.registration_status)')
FINAL_STAGE = 'ifempty(10.stage; ifempty(2.stage; "awaiting_plz"))'
AI_PLZ = "if(length(replace(10.plz; /\\D/g; emptystring)) = 5; replace(10.plz; /\\D/g; emptystring); emptystring)"
FINAL_PLZ = f"ifempty({AI_PLZ}; ifempty(2.plz; {DET_PLZ}))"
KEEP = CFG["history_keep_chars"]
OLD_HISTORY = f"substring(2.history; max(0; length(2.history) - {KEEP}); length(2.history))"
USER_TEXT = f"substring(1.message.text; 0; {CFG['user_text_keep_chars']})"
GREETING_LINE1 = ('if(2.record_type = "candidate"; "Willkommen zurück!"; '
                  'if(contains(lower(1.message.text); "indeed"); '
                  '"Hallo! Vielen Dank für Ihre Registrierung bei Online-vor-Ort."; '
                  '"Hallo und herzlich willkommen bei Online-vor-Ort! Ich beantworte gerne Ihre Fragen zur '
                  'Tätigkeit als Kurier und begleite Sie durch die nächsten Schritte."))')
GREETING_LINE2 = ('if(length(2.plz) = 5; "Wie kann ich Ihnen weiterhelfen?"; '
                  '"Damit wir passende Liefermöglichkeiten für Sie finden können, teilen Sie uns bitte '
                  'Ihre Postleitzahl mit.")')
GREETING = "{{" + GREETING_LINE1 + "}}\n\n{{" + GREETING_LINE2 + "}}"

STAGE_LABELS = OrderedDict([
    ("store_selection", "📍 Kandidat hat eine Postleitzahl angegeben, passende Standorte wurden vorgeschlagen."),
    ("registration", "🏪 Kandidat hat einen Standort gewählt, Registrierungslink wurde gesendet."),
    ("app_setup", "📝 Kandidat ist bei der App-Installation (Registrierung laut Kandidat erledigt, nicht technisch geprüft)."),
    ("availability", "📱 Kandidat meldet: Kurier-App installiert (Aussage des Kandidaten)."),
    ("handover", "🚗 Kandidat ist bereit für eine Probelieferung. Bitte Termin bestätigen."),
    ("no_store", "⚠️ Kein passender Standort für die PLZ. Bitte prüfen."),
    ("not_interested", "👋 Kandidat hat kein Interesse (mehr)."),
])


def bool_from_ai(ai_field, old_field):
    return f'if(10.{ai_field} = "yes"; true; if(10.{ai_field} = "no"; false; 2.{old_field}))'


def load_stores():
    stores = json.loads((SRC / "stores.json").read_text(encoding="utf-8"))
    for s in stores:
        for k in ("name", "street", "plz", "city"):
            v = s[k]
            if any(c in v for c in '";{}') or not v.strip():
                sys.exit(f"stores.json: forbidden character or empty value in {s}")
        if not re.fullmatch(r"\d{5}", s["plz"]):
            sys.exit(f"stores.json: invalid PLZ in {s}")
    return stores


def matched_stores_expr(stores, plz_expr):
    groups = OrderedDict()
    for s in sorted(stores, key=lambda s: (s["plz"], s["name"])):
        groups.setdefault(s["plz"][:2], []).append(f'{s["name"]}, {s["street"]}, {s["plz"]} {s["city"]}')
    args = []
    for prefix, items in groups.items():
        args += [f'"{prefix}"', '"' + " • ".join(items) + '"']
    return (f"if(length({plz_expr}) = 5; switch(substring({plz_expr}; 0; 2); "
            + "; ".join(args) + '; "NONE"); "NO_PLZ_KNOWN")')


def regions_line(stores):
    seen = []
    for s in stores:
        city = s["city"].replace("Baden-Baden-Lichtental", "Baden-Baden")
        if city not in seen:
            seen.append(city)
    return ", ".join(seen)


# --- module constructors -----------------------------------------------------------------
def pos(x, y):
    return {"designer": {"x": x, "y": y}}


def ignore(mid, x, y):
    return {"id": mid, "module": "builtin:Ignore", "version": 1, "parameters": {}, "mapper": None,
            "metadata": pos(x, y)}


def tg_send(mid, conn, chat_id, text, x, y, flt=None, onerror=None):
    m = {"id": mid, "module": "telegram:SendReplyMessage", "version": 1,
         "parameters": {"__IMTCONN__": conn},
         "mapper": {"chatId": chat_id, "text": text},
         "metadata": pos(x, y)}
    if flt:
        m["filter"] = flt
    if onerror:
        m["onerror"] = onerror
    return m


def flt(name, *or_groups):
    return {"name": name, "conditions": [list(g) for g in or_groups]}


def cond(a, o, b=None):
    c = {"a": a, "o": o}
    if b is not None:
        c["b"] = b
    return c


FRESH = cond("{{1.update_id}}", "number:greater", "{{ifempty(2.last_update_id; 0)}}")


CANDIDATE_FIELDS = ["record_type", "telegram_chat_id", "telegram_user_id", "first_name", "last_name",
                    "phone", "email", "source", "registration_id", "registration_status", "plz",
                    "matched_stores", "selected_store", "store_confirmed", "app_installed", "availability",
                    "test_drive_status", "stage", "history", "last_update_id", "last_contact_at",
                    "needs_human_support", "human_reason"]


def gemini_generation_config():
    cfg = {"temperature": 0.3, "maxOutputTokens": 2048, "responseMimeType": "application/json"}
    if CFG.get("thinking_level"):
        cfg["thinkingConfig"] = {"thinking_level": CFG["thinking_level"]}
    return cfg


def record_data(src, overrides, base=None):
    """Map every candidate field; anything not overridden keeps its stored value ({src}.*).
    That way it does not matter whether 'Update a record' clears unmapped fields."""
    base = base or {}
    data = OrderedDict()
    for f in CANDIDATE_FIELDS:
        if f in overrides:
            data[f] = overrides[f]
        elif f in base:
            data[f] = base[f]
        else:
            data[f] = "{{" + f"{src}.{f}" + "}}"
    return data


def candidate_data(overrides):
    """Scenario A: stored values come from module 2; Telegram fields from the current message."""
    base = {
        "record_type": "candidate",
        "telegram_chat_id": "{{1.message.chat.id}}",
        "telegram_user_id": "{{1.message.from.id}}",
        "first_name": "{{1.message.from.first_name}}",
        "last_name": "{{1.message.from.last_name}}",
        "last_update_id": "{{1.update_id}}",
        "last_contact_at": "{{now}}",
    }
    return record_data(2, overrides, base)


FALLBACK_IDS = {9: 33, 10: 34, 11: 35, 12: 36, 13: 37}


def fallback_chain(chain, courier, chat):
    """Copy of the AI chain (modules 9-13) with new IDs, references and the fallback model."""
    def renum(obj):
        if isinstance(obj, str):
            obj = re.sub(r"(?<![\w.])9\.candidates", "33.candidates", obj)
            return re.sub(r"(?<![\w.])10\.(?=[a-z_])", "34.", obj)  # module refs only (10.reply), not "# 10. DATA"
        if isinstance(obj, dict):
            return {k: renum(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [renum(v) for v in obj]
        return obj
    out = []
    for m in chain:
        c = {k: (renum(v) if k in ("mapper", "filter") else v) for k, v in m.items() if k != "onerror"}
        c["id"] = FALLBACK_IDS[m["id"]]
        x, y = m["metadata"]["designer"]["x"], m["metadata"]["designer"]["y"]
        c["metadata"] = pos(x, y + 1200)
        out.append(c)
    gem, parse, send, upd, notify = out
    gem.pop("filter", None)
    gem["mapper"] = dict(gem["mapper"], model=CFG["fallback_model"])
    # Both models busy: Break stores the run as an incomplete execution and Make retries it
    # every minute (5 times), so the candidate gets the answer late instead of an apology.
    # Needs "dlq": True (store incomplete executions) in the scenario settings.
    gem["onerror"] = [{"id": 38, "module": "builtin:Break", "version": 1, "parameters": {},
                       "mapper": {"retry": True, "count": 5, "interval": 1}, "metadata": pos(900, 2700)}]
    parse["onerror"] = [tg_send(40, courier, chat,
                                "Entschuldigung, ich konnte Ihre Nachricht gerade nicht richtig verarbeiten. "
                                "Könnten Sie sie bitte noch einmal senden?", 1200, 3000),
                        ignore(41, 1500, 3000)]
    send["onerror"] = [ignore(42, 1500, 3300)]
    upd["onerror"] = [ignore(43, 1800, 2700)]
    notify["onerror"] = [ignore(44, 2100, 2700)]
    return out


def build(stores, prompt):
    ds = {"datastore": CFG["datastore_id"]}
    team = CFG["team_chat_id"]
    courier, admin = CFG["conn_courier_bot"], CFG["conn_admin_bot"]
    chat = "{{1.message.chat.id}}"
    # Data store keys must be text: a key mapped as {{1.message.chat.id}} is saved as a number,
    # and "Get a record" (which always looks up text) then never finds the record.
    key = "{{toString(1.message.chat.id)}}"
    matched_now = matched_stores_expr(stores, EFF_PLZ)

    state_msg = "\n".join([
        "CANDIDATE STATE (stored data, authoritative):",
        'source: {{ifempty(2.source; "unbekannt")}}',
        'stage: {{ifempty(2.stage; "awaiting_plz")}}',
        'stored_plz: {{ifempty(2.plz; "unknown")}}',
        'plz_in_this_message (auto-detected 5-digit number): {{ifempty(' + DET_PLZ + '; "none")}}',
        "MATCHED_STORES: {{" + matched_now + "}}",
        'selected_store: {{ifempty(2.selected_store; "none")}}',
        "store_confirmed: {{2.store_confirmed}}",
        'registration_status: {{ifempty(2.registration_status; "unknown")}}',
        "app_installed: {{2.app_installed}}",
        'availability: {{ifempty(2.availability; "unknown")}}',
        'test_drive_status: {{ifempty(2.test_drive_status; "none")}}',
        "needs_human_support: {{2.needs_human_support}}",
        "candidate_first_name (Telegram profile): {{1.message.from.first_name}}",
        "",
        'RECENT CONVERSATION (oldest first, "Bot" = you):',
        '{{ifempty(2.history; "(no previous messages)")}}',
    ])

    # Route 1: create the record for a new candidate (routes run in order, so it exists for routes 2-4)
    r1 = [{
        "id": 4, "module": "datastore:AddRecord", "version": 1, "parameters": ds,
        "filter": flt("Neuer Kandidat (kein Datensatz)", [cond("{{2.record_type}}", "notexist")]),
        "mapper": {"key": key, "overwrite": False, "data": OrderedDict([
            ("record_type", "candidate"),
            ("telegram_chat_id", chat),
            ("telegram_user_id", "{{1.message.from.id}}"),
            ("first_name", "{{1.message.from.first_name}}"),
            ("last_name", "{{1.message.from.last_name}}"),
            ("source", "{{" + SOURCE_NEW + "}}"),
            ("stage", "awaiting_plz"),
            ("history", ""),
            ("last_update_id", "0"),
            ("last_contact_at", "{{now}}"),
            ("needs_human_support", False),
        ])},
        "metadata": pos(900, -300),
        "onerror": [ignore(21, 900, -600)],
    }]

    # Route 2: /start (welcome, source, registration token, notify team about new candidates)
    r2 = [
        tg_send(5, courier, chat, GREETING, 900, 0,
                flt("/start", [cond("{{1.message.text}}", "text:startwith", "/start"), FRESH]),
                [ignore(22, 900, 300)]),
        {"id": 6, "module": "datastore:UpdateRecord", "version": 1, "parameters": ds,
         "mapper": {"key": key, **UPSERT, "data": candidate_data({
             "source": "{{" + SOURCE_START + "}}",
             "registration_id": "{{" + REG_ID_START + "}}",
             "registration_status": "{{" + REG_STATUS_START + "}}",
             "stage": '{{ifempty(2.stage; "awaiting_plz")}}',
             "history": "{{" + OLD_HISTORY + "}}\nKandidat: /start\nBot: " + GREETING,
         })},
         "metadata": pos(1200, 0), "onerror": [ignore(23, 1200, 300)]},
        tg_send(7, admin, team,
                "🆕 Neuer Kandidat hat den Kurier-Bot gestartet.\n"
                "Quelle: {{" + SOURCE_START + "}}\n"
                "Vorname: {{1.message.from.first_name}}\n"
                "Telegram-ID: {{1.message.chat.id}}\n"
                "Bitte Registrierung und weitere Schritte prüfen, sofern erforderlich.\n"
                "Admin-Bot (privat): /candidate {{1.message.chat.id}}",
                1500, 0, flt("Nur neue Kandidaten", [cond("{{2.record_type}}", "notexist")]),
                [ignore(24, 1500, 300)]),
    ]

    # Route 3: photo, voice, sticker, document, ...
    r3 = [tg_send(8, courier, chat,
                  "Bitte senden Sie Ihre Frage kurz als Text, damit ich Ihnen weiterhelfen kann.",
                  900, 600,
                  flt("Keine Textnachricht", [cond("{{1.message.text}}", "notexist"), FRESH]),
                  [ignore(25, 900, 900)])]

    # Route 4: normal text message -> AI (JSON) -> reply -> save state -> notify team
    notify_text = (
        '{{if(10.needs_human = "yes"; "🙋 Manuelle Unterstützung erforderlich."; switch(10.stage; '
        + "; ".join(f'"{k}"; "{v}"' for k, v in STAGE_LABELS.items())
        + '; "ℹ️ Statusänderung beim Kandidaten."))}}\n'
        "Vorname: {{1.message.from.first_name}} · Telegram-ID: {{1.message.chat.id}}\n"
        'Quelle: {{ifempty(2.source; "unbekannt")}} · Stufe: {{' + FINAL_STAGE + "}}\n"
        'PLZ: {{ifempty(' + FINAL_PLZ + '; "–")}}\n'
        'Standort: {{ifempty(10.selected_store; ifempty(2.selected_store; "–"))}}\n'
        'Verfügbarkeit: {{ifempty(10.availability; ifempty(2.availability; "–"))}}\n'
        'Telefon: {{ifempty(10.phone; ifempty(2.phone; "–"))}}\n'
        'Grund: {{ifempty(10.human_reason; "–")}}\n'
        "Hinweis: Angaben stammen vom Kandidaten und sind nicht technisch geprüft.\n"
        "Admin-Bot (privat): /candidate {{1.message.chat.id}}"
    )
    r4 = [
        {"id": 9, "module": "gemini-ai:createACompletionGeminiPro", "version": 1,
         "parameters": {"__IMTCONN__": CFG["conn_gemini"]},
         "filter": flt("Textnachricht", [cond("{{1.message.text}}", "exist"),
                                         cond("{{1.message.text}}", "text:notstartwith", "/start"), FRESH]),
         "mapper": {"model": CFG["model"],
                    "system_instruction": {"parts": [{"text": prompt}, {"text": state_msg}]},
                    "contents": [{"role": "user", "parts": [{"type": "text", "text": "{{1.message.text}}"}]}],
                    "generationConfig": gemini_generation_config()},
         "metadata": pos(900, 1200),
         "onerror": None},  # filled below: same chain on the fallback model
        {"id": 10, "module": "json:ParseJSON", "version": 1, "parameters": {"type": ""},
         "mapper": {"json": '{{trim(replace(replace(9.candidates[1].content.parts[1].text; "```json"; emptystring); "```"; emptystring))}}'},
         "metadata": pos(1200, 1200),
         "onerror": [tg_send(28, courier, chat,
                             "Entschuldigung, ich konnte Ihre Nachricht gerade nicht richtig verarbeiten. "
                             "Könnten Sie sie bitte noch einmal senden?", 1200, 1800),
                     ignore(29, 1500, 1800)]},
        tg_send(11, courier, chat, "{{10.reply}}", 1500, 1200, onerror=[ignore(30, 1500, 2100)]),
        {"id": 12, "module": "datastore:UpdateRecord", "version": 1, "parameters": ds,
         "mapper": {"key": key, **UPSERT, "data": candidate_data({
             "phone": "{{ifempty(10.phone; 2.phone)}}",
             "registration_status": ('{{if(2.registration_status = "reported_done"; 2.registration_status; '
                                     'ifempty(10.registration_status; 2.registration_status))}}'),
             "plz": "{{" + FINAL_PLZ + "}}",
             "selected_store": "{{ifempty(10.selected_store; 2.selected_store)}}",
             "store_confirmed": "{{" + bool_from_ai("store_confirmed", "store_confirmed") + "}}",
             "app_installed": "{{" + bool_from_ai("app_installed", "app_installed") + "}}",
             "availability": "{{ifempty(10.availability; 2.availability)}}",
             "test_drive_status": ('{{if(' + FINAL_STAGE + ' = "handover"; '
                                   'ifempty(2.test_drive_status; "angefragt"); 2.test_drive_status)}}'),
             "stage": "{{" + FINAL_STAGE + "}}",
             "needs_human_support": '{{if(10.needs_human = "yes"; true; 2.needs_human_support)}}',
             "human_reason": '{{if(10.needs_human = "yes"; 10.human_reason; 2.human_reason)}}',
             "history": ("{{" + OLD_HISTORY + "}}\nKandidat: {{" + USER_TEXT + "}}\nBot: {{10.reply}}"),
         })},
         "metadata": pos(1800, 1200), "onerror": [ignore(31, 1800, 1500)]},
        tg_send(13, admin, team, notify_text, 2100, 1200,
                flt("Stufe geändert oder Hilfe nötig",
                    [cond("{{" + FINAL_STAGE + "}}", "text:notequal", "{{2.stage}}"),
                     cond("{{" + FINAL_STAGE + "}}", "text:notequal", "awaiting_plz")],
                    [cond("{{10.needs_human}}", "text:equal", "yes")]),
                [ignore(32, 2100, 1500)]),
    ]

    # Fallback: if the main model fails (e.g. 503 "high demand"), run the same chain once more
    # on CFG["fallback_model"]; if that fails too, Make retries the run every minute (Break).
    r4[0]["onerror"] = fallback_chain(r4, courier, chat)

    flow = [
        {"id": 1, "module": "telegram:WatchUpdates", "version": 1, "mapper": {},
         "parameters": ({"__IMTHOOK__": CFG["hook_id"]} if CFG["hook_id"] else {}), "metadata": pos(0, 0)},
        {"id": 2, "module": "datastore:GetRecord", "version": 1, "parameters": ds,
         "filter": flt("Private Nachricht", [cond("{{1.message.chat.type}}", "text:equal", "private")]),
         "mapper": {"key": key, "returnWrapped": False}, "metadata": pos(300, 0), "onerror": [ignore(20, 300, 300)]},
        {"id": 3, "module": "builtin:BasicRouter", "version": 1, "mapper": None, "metadata": pos(600, 0),
         "routes": [{"flow": r1}, {"flow": r2}, {"flow": r3}, {"flow": r4}]},
    ]
    return {
        "name": "OvO - Kurier Bot (Scenario A, fixed)",
        "flow": flow,
        "metadata": {
            "instant": True,
            "version": 1,
            "scenario": {"roundtrips": 1, "maxErrors": 3, "autoCommit": True, "autoCommitTriggerLast": True,
                         "sequential": True, "confidential": False, "dataloss": False, "dlq": True,
                         "freshVariables": False},
            "designer": {"orphans": []},
            "zone": CFG["zone"],
        },
    }


# --- Scenario C: admin bot ------------------------------------------------------------------
# Module IDs:  1 trigger · 4 GetRecord admin_<user id> · 9 GetRecord candidate · 20/23 search
# No regular expressions here: Make accepts replace(...; /regex/; ...) when the scenario is
# saved, but a regex inside a filter makes every run fail with "Cannot initialize the scenario".
C_ARGS = "trim(substring(1.message.text; length(first(split(1.message.text; space))); length(1.message.text)))"  # text after the command word
C_ARG1 = f"first(split({C_ARGS}; space))"                                         # first argument (Telegram ID)
C_REST = f"trim(substring({C_ARGS}; length({C_ARG1}); length({C_ARGS})))"          # everything after it
HELP_CMDS = ["/help", "/start"]
SINGLE_CMDS = ["/status", "/candidate", "/history", "/done", "/termin"]
LIST_CMDS = ["/pending", "/testdrive"]
STAGES_DE = OrderedDict([
    ("awaiting_plz", "wartet auf PLZ"),
    ("store_selection", "PLZ angegeben, wählt Standort"),
    ("registration", "Standort gewählt, Registrierung offen"),
    ("app_setup", "Registrierung gemeldet, App-Installation offen"),
    ("availability", "App installiert, Verfügbarkeit offen"),
    ("handover", "bereit für Probelieferung"),
    ("no_store", "kein passender Standort"),
    ("not_interested", "kein Interesse"),
])
HELP_TEXT = (
    "🛠 OvO Kurier-Admin: Befehle\n"
    "/pending: Kandidaten, die Hilfe vom Team brauchen\n"
    "/testdrive: Kandidaten, die auf einen Probetermin warten\n"
    "/status <Telegram-ID>: aktuelle Stufe\n"
    "/candidate <Telegram-ID>: alle gespeicherten Daten\n"
    "/history <Telegram-ID>: Gesprächsverlauf\n"
    "/done <Telegram-ID>: Fall erledigt, Hilfe-Markierung entfernen\n"
    "/termin <Telegram-ID> <Datum, Uhrzeit, Standort>: Probelieferung bestätigen. "
    "Der Kandidat bekommt automatisch eine Nachricht.\n\n"
    "Die Telegram-ID steht in jeder Team-Benachrichtigung."
)


def field(src, name, search=False):
    """Search results may nest fields under 'data' - accept both shapes."""
    return f"ifempty({src}.data.{name}; {src}.{name})" if search else f"{src}.{name}"


def stage_de(expr):
    return ("switch(" + expr + "; " + "; ".join(f'"{k}"; "{v}"' for k, v in STAGES_DE.items())
            + f'; ifempty({expr}; "unbekannt"))')


def yes_no(expr):
    return f'if({expr} = true; "ja"; if({expr} = false; "nein"; "unbekannt"))'


def build_c():
    ds = {"datastore": CFG["datastore_id"]}
    admin, courier, team = CFG["conn_admin_bot"], CFG["conn_courier_bot"], CFG["team_chat_id"]
    chat = "{{1.message.chat.id}}"
    text = "{{1.message.text}}"
    auth = cond("{{4.record_type}}", "text:equal", "admin")
    arg1 = "{{" + C_ARG1 + "}}"
    rest = "{{" + C_REST + "}}"
    is_candidate = cond("{{9.record_type}}", "text:equal", "candidate")

    def search_list(sid, aid, send_id, x, y, cmd, ds_filter, row, title, empty, footer):
        return [
            {"id": sid, "module": "datastore:SearchRecord", "version": 1,
             "parameters": {**ds, "limit": 25, "continueWhenNoRes": False},
             "filter": flt(cmd, [auth, cond(text, "text:startwith", cmd)]),
             "mapper": {"filter": ds_filter},
             "metadata": pos(x, y), "onerror": [ignore(sid + 40, x, y + 300)]},
            {"id": aid, "module": "util:TextAggregator", "version": 1,
             "parameters": {"feeder": sid, "rowSeparator": "\n"},
             "mapper": {"value": row}, "metadata": pos(x + 300, y),
             "onerror": [ignore(aid + 40, x + 300, y + 300)]},
            tg_send(send_id, admin, chat,
                    f"{title}\n{{{{ifempty({aid}.text; \"{empty}\")}}}}\n\n{footer}",
                    x + 600, y, onerror=[ignore(send_id + 40, x + 600, y + 300)]),
        ]

    s = lambda n: field(20, n, search=True)
    pending = search_list(
        20, 21, 22, 1200, 1500, "/pending",
        [[{"a": "needs_human_support", "o": "boolean:equal", "b": "true"}]],
        "• {{" + s("first_name") + "}} · {{" + stage_de(s("stage")) + "}} · "
        "{{ifempty(" + s("human_reason") + '; "ohne Grund")}} · Tel. {{ifempty(' + s("phone") + '; "–")}} · '
        "ID {{ifempty(20.key; " + s("telegram_chat_id") + ")}}",
        "🙋 Offene Fälle (max. 25):", "Keine offenen Fälle. 🎉",
        "Fall erledigt? /done <Telegram-ID>")
    s = lambda n: field(23, n, search=True)
    testdrive = search_list(
        23, 24, 25, 1200, 2100, "/testdrive",
        [[{"a": "stage", "o": "text:equal", "b": "handover"},
          {"a": "test_drive_status", "o": "text:equal", "b": "angefragt"}]],
        "• {{" + s("first_name") + '}} · {{ifempty(' + s("selected_store") + '; "Standort offen")}} · '
        "{{ifempty(" + s("availability") + '; "Verfügbarkeit offen")}} · '
        "ID {{ifempty(23.key; " + s("telegram_chat_id") + ")}}",
        "🚗 Warten auf einen Probetermin (max. 25):", "Niemand wartet gerade.",
        "Termin bestätigen: /termin <Telegram-ID> <Datum, Uhrzeit, Standort>")

    last_contact = '{{formatDate(9.last_contact_at; "DD.MM.YYYY HH:mm"; "Europe/Berlin")}}'
    single = [
        {"id": 9, "module": "datastore:GetRecord", "version": 1, "parameters": ds,
         "filter": flt("Befehl mit Telegram-ID",
                       *[[auth, cond(text, "text:startwith", c), cond(arg1, "exist")] for c in SINGLE_CMDS]),
         "mapper": {"key": arg1, "returnWrapped": False}, "metadata": pos(1200, 300), "onerror": [ignore(45, 1200, 600)]},
        {"id": 10, "module": "builtin:BasicRouter", "version": 1, "mapper": None, "metadata": pos(1500, 300),
         "routes": [
             {"flow": [tg_send(11, admin, chat, "❓ Kein Kandidat mit der Telegram-ID " + arg1 + " gefunden.",
                               1800, -300, flt("Nicht gefunden", [cond("{{9.record_type}}", "text:notequal",
                                                                         "candidate")]),
                               [ignore(46, 1800, -150)])]},
             {"flow": [tg_send(12, admin, chat,
                               "👤 {{9.first_name}} {{9.last_name}} · Telegram-ID " + arg1 + "\n"
                               "Stufe: {{" + stage_de("9.stage") + "}}\n"
                               "Hilfe nötig: {{" + yes_no("9.needs_human_support") + "}}\n"
                               'Grund: {{ifempty(9.human_reason; "–")}}\n'
                               "Letzter Kontakt: " + last_contact + "\n"
                               "Mehr: /candidate " + arg1 + " · /history " + arg1,
                               1800, 0, flt("/status", [is_candidate, cond(text, "text:startwith", "/status")]),
                               [ignore(47, 1800, 150)])]},
             {"flow": [tg_send(13, admin, chat,
                               "👤 {{9.first_name}} {{9.last_name}} · Telegram-ID " + arg1 + "\n"
                               'Quelle: {{ifempty(9.source; "–")}} · Registrierungs-ID: '
                               '{{ifempty(9.registration_id; "–")}}\n'
                               "Stufe: {{" + stage_de("9.stage") + "}}\n"
                               'PLZ: {{ifempty(9.plz; "–")}}\n'
                               'Standort: {{ifempty(9.selected_store; "–")}} · bestätigt: {{'
                               + yes_no("9.store_confirmed") + "}}\n"
                               'Registrierung: {{ifempty(9.registration_status; "–")}} · App installiert: {{'
                               + yes_no("9.app_installed") + "}}\n"
                               'Verfügbarkeit: {{ifempty(9.availability; "–")}}\n'
                               'Probelieferung: {{ifempty(9.test_drive_status; "–")}}\n'
                               'Telefon: {{ifempty(9.phone; "–")}} · E-Mail: {{ifempty(9.email; "–")}}\n'
                               "Hilfe nötig: {{" + yes_no("9.needs_human_support") + "}} · Grund: "
                               '{{ifempty(9.human_reason; "–")}}\n'
                               "Letzter Kontakt: " + last_contact + "\n"
                               "Angaben stammen vom Kandidaten und sind nicht technisch geprüft.",
                               1800, 300, flt("/candidate", [is_candidate, cond(text, "text:startwith",
                                                                                "/candidate")]),
                               [ignore(48, 1800, 450)])]},
             {"flow": [tg_send(14, admin, chat,
                               "🗂 Verlauf {{9.first_name}} (ID " + arg1 + "), neueste Nachrichten unten:\n"
                               "{{ifempty(substring(9.history; max(0; length(9.history) - 3500); "
                               'length(9.history)); "(kein Verlauf gespeichert)")}}',
                               1800, 600, flt("/history", [is_candidate, cond(text, "text:startwith", "/history")]),
                               [ignore(49, 1800, 750)])]},
             {"flow": [
                 {"id": 15, "module": "datastore:UpdateRecord", "version": 1, "parameters": ds,
                  "filter": flt("/done", [is_candidate, cond(text, "text:startwith", "/done")]),
                  "mapper": {"key": arg1, **UPSERT, "data": record_data(9, {"needs_human_support": False,
                                                                  "human_reason": ""})},
                  "metadata": pos(1800, 900), "onerror": [ignore(50, 1800, 1050)]},
                 tg_send(16, admin, chat,
                         "✅ Erledigt: Hilfe-Markierung für {{9.first_name}} (ID " + arg1 + ") entfernt.",
                         2100, 900, onerror=[ignore(51, 2100, 1050)]),
             ]},
             {"flow": [
                 {"id": 17, "module": "datastore:UpdateRecord", "version": 1, "parameters": ds,
                  "filter": flt("/termin", [is_candidate, cond(text, "text:startwith", "/termin"),
                                            cond(rest, "exist")]),
                  "mapper": {"key": arg1, **UPSERT, "data": record_data(9, {
                      "test_drive_status": "bestätigt: " + rest,
                      "history": ("{{substring(9.history; max(0; length(9.history) - "
                                  + str(CFG["history_keep_chars"]) + "); length(9.history))}}"
                                  "\nTeam: Probelieferung bestätigt: " + rest),
                  })},
                  "metadata": pos(1800, 1200), "onerror": [ignore(52, 1800, 1350)]},
                 tg_send(18, courier, "{{ifempty(9.telegram_chat_id; " + C_ARG1 + ")}}",
                         "Gute Nachrichten! Ihre Probelieferung ist bestätigt: " + rest + "\n\n"
                         "Bei Fragen antworten Sie einfach hier im Chat.",
                         2100, 1200,
                         onerror=[tg_send(53, admin, chat,
                                          "⚠️ Termin gespeichert, aber die Nachricht an den Kandidaten konnte "
                                          "nicht zugestellt werden (Bot evtl. blockiert). Bitte anders "
                                          "kontaktieren.", 2100, 1350),
                                  ignore(54, 2400, 1350)]),
                 tg_send(19, admin, chat,
                         "✅ Probelieferung für {{9.first_name}} eingetragen und dem Kandidaten mitgeteilt: "
                         + rest, 2400, 1200, onerror=[ignore(55, 2400, 1500)]),
             ]},
         ]},
    ]

    help_groups = [[auth, cond(text, "text:startwith", c)] for c in HELP_CMDS]
    help_groups.append([auth] + [cond(text, "text:notstartwith", c)
                                 for c in HELP_CMDS + SINGLE_CMDS + LIST_CMDS])
    help_groups += [[auth, cond(text, "text:startwith", c), cond(arg1, "notexist")] for c in SINGLE_CMDS]
    help_groups.append([auth, cond(text, "text:startwith", "/termin"), cond(rest, "notexist")])

    private = [
        {"id": 4, "module": "datastore:GetRecord", "version": 1, "parameters": ds,
         "filter": flt("Private Textnachricht", [cond("{{1.message.chat.type}}", "text:equal", "private"),
                                                 cond(text, "exist")]),
         "mapper": {"key": "admin_{{1.message.from.id}}", "returnWrapped": False}, "metadata": pos(600, 300),
         "onerror": [ignore(41, 600, 600)]},
        {"id": 5, "module": "builtin:BasicRouter", "version": 1, "mapper": None, "metadata": pos(900, 300),
         "routes": [
             {"flow": [
                 tg_send(6, admin, chat,
                         "⛔ Kein Zugriff. Dieser Bot ist nur für das OvO-Team.\n"
                         "Ihre Telegram-ID: {{1.message.from.id}}\n"
                         "Wenn Sie zum Team gehören, geben Sie diese ID bitte an die verantwortliche Person weiter.",
                         1200, -600, flt("Nicht freigeschaltet",
                                         [cond("{{4.record_type}}", "text:notequal", "admin")]),
                         [ignore(42, 1200, -450)]),
                 tg_send(7, admin, team,
                         "⚠️ Abgelehnter Zugriff auf den Admin-Bot\n"
                         "Name: {{1.message.from.first_name}} {{1.message.from.last_name}} · "
                         '@{{ifempty(1.message.from.username; "–")}}\n'
                         "Telegram-ID: {{1.message.from.id}}\n"
                         "Nachricht: {{substring(1.message.text; 0; 60)}}\n"
                         "Freischalten: im Data Store den Datensatz admin_{{1.message.from.id}} "
                         "mit record_type = admin anlegen.",
                         1500, -600, onerror=[ignore(43, 1500, -450)]),
             ]},
             {"flow": [tg_send(8, admin, chat, HELP_TEXT, 1200, 0, flt("Hilfe / unbekannter Befehl", *help_groups),
                               [ignore(44, 1200, 150)])]},
             {"flow": single},
             {"flow": pending},
             {"flow": testdrive},
         ]},
    ]

    trigger_params = {"__IMTHOOK__": CFG["admin_hook_id"]} if CFG["admin_hook_id"] else {}
    flow = [
        {"id": 1, "module": "telegram:WatchUpdates", "version": 1, "mapper": {},
         "parameters": trigger_params, "metadata": pos(0, 0)},
        {"id": 2, "module": "builtin:BasicRouter", "version": 1, "mapper": None, "metadata": pos(300, 0),
         "routes": [
             {"flow": [tg_send(3, admin, chat,
                               "🔒 Kandidatendaten gebe ich nur im privaten Chat heraus. "
                               "Bitte schreiben Sie mir direkt.",
                               600, -300, flt("Befehl in einer Gruppe",
                                              [cond("{{1.message.chat.type}}", "text:notequal", "private"),
                                               cond(text, "text:startwith", "/")]),
                               [ignore(40, 600, -150)])]},
             {"flow": private},
         ]},
    ]
    return {
        "name": "OvO - Admin Bot (Scenario C)",
        "flow": flow,
        "metadata": {
            "instant": True,
            "version": 1,
            "scenario": {"roundtrips": 1, "maxErrors": 3, "autoCommit": True, "autoCommitTriggerLast": True,
                         "sequential": True, "confidential": False, "dataloss": False, "dlq": False,
                         "freshVariables": False},
            "designer": {"orphans": []},
            "zone": CFG["zone"],
        },
    }


# --- lint ---------------------------------------------------------------------------------
def iter_modules(flow, ancestors=()):
    """Yield (module, ids visible to it) for every module incl. routes and error handlers."""
    seen = list(ancestors)
    for m in flow:
        yield m, tuple(seen)
        if m.get("onerror"):  # an error route is a flow of its own
            yield from iter_modules(m["onerror"], tuple(seen) + (m["id"],))
        for r in m.get("routes", []) or []:
            yield from iter_modules(r["flow"], tuple(seen) + (m["id"],))
        seen.append(m["id"])


def strings_in(obj):
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from strings_in(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from strings_in(v)


def check_expression(expr, where):
    errors = []
    depth, in_str, in_rx, escaped, prev = 0, False, False, False, ""
    for ch in expr:
        if in_str:
            if ch == '"':
                in_str = False
            elif ch in ";{}":
                errors.append(f"{where}: '{ch}' inside a string literal")
        elif in_rx:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == "/":
                in_rx = False
        elif ch == '"':
            in_str = True
        elif ch == "/" and prev in ("(", ";", " ") and not in_str:
            in_rx = True
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                errors.append(f"{where}: unbalanced ')'")
        if ch != " ":
            prev = ch
    if in_str or in_rx or depth:
        errors.append(f"{where}: unterminated string/regex or unbalanced parentheses: {expr[:80]}...")
    return errors


def lint(bp, prompt):
    errors, ids = [], []
    if "{{" in prompt or "}}" in prompt:
        errors.append("system prompt contains '{{' or '}}' (Make would evaluate it)")
    for m, visible in iter_modules(bp["flow"]):
        ids.append(m["id"])
        texts = list(strings_in(m.get("mapper"))) + list(strings_in(m.get("filter")))
        if m["module"].startswith("gemini"):
            texts = texts[:]  # prompt is checked above; still scan the state message & user message
        for t in texts:
            if t.count("{{") != t.count("}}"):
                errors.append(f"module {m['id']}: unbalanced '{{{{' / '}}}}'")
            for expr in re.findall(r"\{\{(.*?)\}\}", t, flags=re.S):
                errors += check_expression(expr, f"module {m['id']}")
                for rx in re.findall(r'(?:^|[(; ])(/[^/"]+/[gimsuy]*)(?=\s*[;)])', expr):
                    if rx not in SAFE_REGEX:
                        errors.append(f"module {m['id']}: untested regex {rx} (may break Make's scenario initialization)")
                for ref in re.findall(r"(?<![\w.\"])(\d+)\.[A-Za-z_]", expr):
                    if int(ref) not in visible:
                        errors.append(f"module {m['id']}: references module {ref}, which does not run before it")
        groups = list((m.get("filter") or {}).get("conditions", []))
        groups += list((m.get("mapper") or {}).get("filter", []) if isinstance(m.get("mapper"), dict) else [])
        for group in groups:
            for c in group:
                if c["o"] not in ALLOWED_OPERATORS:
                    errors.append(f"module {m['id']}: unknown filter operator {c['o']}")
    dupes = {i for i in ids if ids.count(i) > 1}
    if dupes:
        errors.append(f"duplicate module ids: {sorted(dupes)}")
    return errors


def main():
    stores = load_stores()
    template = (SRC / "system-prompt.template.txt").read_text(encoding="utf-8")
    prompt = template.replace("[[REGIONS]]", regions_line(stores)).strip()
    outputs = [("scenario-a-fixed.blueprint.json", build(stores, prompt)),
               ("scenario-c-admin.blueprint.json", build_c())]
    failed = False
    for name, bp in outputs:
        text = json.dumps(bp, ensure_ascii=False, indent=2)
        json.loads(text)  # round trip
        errors = lint(bp, prompt)
        if errors:
            failed = True
            print(f"LINT FAILED ({name}):\n  " + "\n  ".join(errors))
            continue
        (ROOT / name).write_text(text + "\n", encoding="utf-8")
        n = sum(1 for _ in iter_modules(bp["flow"]))
        print(f"OK: {name} ({n} modules)")
    if failed:
        sys.exit(1)
    (ROOT / "system-prompt.txt").write_text(prompt + "\n", encoding="utf-8")
    print(f"OK: system-prompt.txt ({len(prompt)} chars, {len(stores)} stores)")


if __name__ == "__main__":
    main()
