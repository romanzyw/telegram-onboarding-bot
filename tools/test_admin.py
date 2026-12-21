#!/usr/bin/env python3
"""Logic tests for Scenario C (admin bot), plus the hand-off between Scenario A and C
through the shared data store.

Run:  python3 tools/test_admin.py
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from iml import Sim, to_text  # noqa: E402
from build import CFG  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
A = json.loads((ROOT / "scenario-a-fixed.blueprint.json").read_text(encoding="utf-8"))
C = json.loads((ROOT / "scenario-c-admin.blueprint.json").read_text(encoding="utf-8"))
ADMIN_CONN, COURIER_CONN = CFG["conn_admin_bot"], CFG["conn_courier_bot"]
TEAM = "TEAM_CHAT_ID_HIER_EINTRAGEN"
RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))


def update(text=None, user=777, chat_type="private", update_id=9000, first="Lena", username="lena_ovo"):
    m = {"message_id": 1, "chat": {"id": user if chat_type == "private" else -1001, "type": chat_type},
         "from": {"id": user, "first_name": first, "last_name": "Team", "username": username}, "date": 0}
    if text is not None:
        m["text"] = text
    return {"update_id": update_id, "message": m}


def store():
    return {
        "admin_777": {"record_type": "admin", "first_name": "Lena"},
        "store_01": {"record_type": "store", "store_name": "EDEKA Buch", "store_plz": "65795"},
        "555": {"record_type": "candidate", "telegram_chat_id": "555", "first_name": "Anna", "last_name": "Muster",
                "source": "Indeed", "plz": "65549", "stage": "handover", "selected_store": "REWE Funk",
                "availability": "Mo-Fr ab 17 Uhr", "test_drive_status": "angefragt", "phone": "0171 2345678",
                "needs_human_support": True, "human_reason": "Rückruf gewünscht ab 18 Uhr",
                "history": "Bot: Hallo!\nKandidat: 65549", "last_update_id": "1200",
                "last_contact_at": "2026-12-16T16:30:00.000Z", "store_confirmed": True, "app_installed": True},
        "556": {"record_type": "candidate", "telegram_chat_id": "556", "first_name": "Ben", "stage": "store_selection",
                "plz": "89073", "needs_human_support": False, "history": "", "last_update_id": "10"},
    }


def c(text, **kw):
    shape = kw.pop("shape", "nested")
    db = kw.pop("db", None) or store()
    return Sim(C, db, search_shape=shape).run(update(text, **kw)), db


# --- access control --------------------------------------------------------------------
s, _ = c("/status 555", user=999, first="Fremd", username="fremd")
check("unknown user: no candidate data, gets own ID", [x["id"] for x in s.sent] == [6, 7]
      and "999" in s.text_of(6) and "Anna" not in s.text_of(6), s.sent)
check("unknown user: attempt is logged in the team group",
      s.sent[1]["chat"] == TEAM and "admin_999" in s.text_of(7))
check("unknown user: the candidate record is never read", 9 not in s.ran, s.ran)
s, _ = c("/status 555", chat_type="supergroup")
check("command in the group: privacy notice, no data", [x["id"] for x in s.sent] == [3]
      and "privaten Chat" in s.text_of(3), s.sent)
s, _ = c("Hallo zusammen", chat_type="supergroup")
check("normal group chatter: ignored", s.sent == [], s.sent)
s, _ = c(None)
check("sticker/photo to the admin bot: ignored", s.sent == [], s.sent)
s, _ = c("/status 555", user=999, db={**store(), "admin_999": {"record_type": "candidate"}})
check("a record named admin_<id> that is not record_type 'admin' grants nothing", 9 not in s.ran)

# --- help -------------------------------------------------------------------------------
for cmd in ("/help", "/start", "/foo", "Hallo", "/status", "/termin 555"):
    s, _ = c(cmd)
    check(f"'{cmd}' -> help text only", [x["id"] for x in s.sent] == [8] and "/pending" in s.text_of(8),
          [x["id"] for x in s.sent])

# --- single candidate ----------------------------------------------------------------------
s, _ = c("/status 555")
t = s.text_of(12)
check("/status: name, German stage, help flag, reason, last contact",
      "Anna Muster" in t and "bereit für Probelieferung" in t and "Hilfe nötig: ja" in t
      and "Rückruf" in t and "16.12.2026 16:30" in t, t)
check("/status: only one answer", [x["id"] for x in s.sent] == [12])
s, _ = c("/status 12345")
check("/status unknown ID: 'nicht gefunden'", [x["id"] for x in s.sent] == [11] and "12345" in s.text_of(11))
s, _ = c("/candidate 555")
t = s.text_of(13)
check("/candidate: full data, booleans readable, no history",
      all(x in t for x in ("PLZ: 65549", "REWE Funk", "bestätigt: ja", "App installiert: ja", "Mo-Fr ab 17 Uhr",
                           "0171 2345678", "Indeed")) and "Kandidat: 65549" not in t, t)
s, _ = c("/candidate 556")
check("/candidate: missing values shown as '–' / 'unbekannt'",
      "Telefon: –" in s.text_of(13) and "App installiert: unbekannt" in s.text_of(13), s.text_of(13))
s, _ = c("/history 555")
check("/history: shows the stored conversation", "Kandidat: 65549" in s.text_of(14))
s, _ = c("/history 556")
check("/history: empty history handled", "(kein Verlauf gespeichert)" in s.text_of(14))

s, db = c("/done 555")
rec = db["555"]
check("/done: help flag and reason cleared", rec["needs_human_support"] is False and rec["human_reason"] == "")
check("/done: everything else kept (stage, PLZ, history, dedup id)",
      rec["stage"] == "handover" and rec["plz"] == "65549" and rec["history"].startswith("Bot: Hallo!")
      and to_text(rec["last_update_id"]) == "1200" and rec["phone"] == "0171 2345678", rec)
check("/done: confirmation to the admin", "entfernt" in s.text_of(16))

s, db = c("/termin 555 Fr 18.12., 10 Uhr, REWE Funk Runkel")
rec = db["555"]
check("/termin: status saved as 'bestätigt: ...'", rec["test_drive_status"] == "bestätigt: Fr 18.12., 10 Uhr, REWE Funk Runkel",
      rec["test_drive_status"])
check("/termin: appended to the candidate's history as a Team line",
      rec["history"].endswith("Team: Probelieferung bestätigt: Fr 18.12., 10 Uhr, REWE Funk Runkel"))
msg = next(x for x in s.sent if x["id"] == 18)
check("/termin: candidate gets the message from the COURIER bot",
      msg["conn"] == COURIER_CONN and msg["chat"] == "555" and "Fr 18.12., 10 Uhr" in msg["text"], msg)
check("/termin: admin gets a confirmation", "eingetragen" in s.text_of(19))
s, db = c("/termin 12345 morgen 9 Uhr")
check("/termin unknown ID: nothing written, nothing sent to anyone else",
      "12345" not in db and [x["id"] for x in s.sent] == [11], s.sent)

# --- lists ------------------------------------------------------------------------------------
for shape in ("nested", "flat"):
    s, _ = c("/pending", shape=shape)
    t = s.text_of(22)
    check(f"/pending ({shape} search output): flagged candidate with reason, phone, ID",
          "Anna" in t and "Rückruf" in t and "0171 2345678" in t and "ID 555" in t and "Ben" not in t, t)
    s, _ = c("/testdrive", shape=shape)
    t = s.text_of(25)
    check(f"/testdrive ({shape}): waiting candidate with store and availability",
          "Anna" in t and "REWE Funk" in t and "Mo-Fr ab 17 Uhr" in t and "ID 555" in t and "Ben" not in t, t)
db = store()
db["555"]["needs_human_support"] = False
db["555"]["test_drive_status"] = "bestätigt: Fr 10 Uhr"
s, _ = c("/pending", db=db)
check("/pending with no open cases", "Keine offenen Fälle" in s.text_of(22), s.text_of(22))
s, _ = c("/testdrive", db=db)
check("/testdrive after /termin: candidate no longer listed", "Niemand wartet" in s.text_of(25), s.text_of(25))
check("store and admin records never appear in lists", all("EDEKA Buch" not in x["text"] for x in s.sent))

# --- A <-> C hand-off through the shared data store ----------------------------------------------
db = {"admin_777": {"record_type": "admin"}}
cand = lambda text, uid: {"update_id": uid, "message": {"message_id": 1, "chat": {"id": 555, "type": "private"},
                                                       "from": {"id": 555, "first_name": "Anna"}, "text": text}}
Sim(A, db).run(cand("/start indeed_tok123", 1))
ai = {"reply": "Gerne, wir rufen Sie an.", "stage": "app_setup", "plz": "", "selected_store": "",
      "store_confirmed": "", "registration_status": "", "app_installed": "", "availability": "",
      "phone": "0171 2345678", "needs_human": "yes", "human_reason": "Rückruf gewünscht ab 18 Uhr"}
sa = Sim(A, db, ai=ai).run(cand("Bitte rufen Sie mich an: 0171 2345678", 2))
check("A saves the help reason (new field human_reason)", db["555"]["human_reason"] == "Rückruf gewünscht ab 18 Uhr")
check("A's team notification points to the admin bot", "/candidate 555" in sa.text_of(13))
s, _ = c("/pending", db=db)
check("C /pending shows what A flagged", "Rückruf gewünscht ab 18 Uhr" in s.text_of(22), s.text_of(22))
c("/done 555", db=db)
c("/termin 555 Fr 10 Uhr", db=db)
ai2 = dict(ai, reply="Ihre Probelieferung ist am Fr 10 Uhr.", stage="app_setup", phone="", needs_human="",
           human_reason="")
sa = Sim(A, db, ai=ai2).run(cand("Wann ist meine Probefahrt?", 3))
state = [m for m in sa.sent]  # A ran; check what the AI was given
from iml import render  # noqa: E402
state_msg = render(A["flow"][2]["routes"][3]["flow"][0]["mapper"]["system_instruction"]["parts"][1]["text"], sa.ctx)
check("after C /termin, A's AI sees the confirmed trial and the Team line",
      "test_drive_status: bestätigt: Fr 10 Uhr" in state_msg and "Team: Probelieferung bestätigt" in state_msg,
      state_msg[-400:])
check("after C /done, A does not re-flag the candidate on a normal message",
      db["555"]["needs_human_support"] is False and db["555"]["human_reason"] == "")
check("candidate's token from /start kept through all updates", db["555"]["registration_id"] == "tok123",
      db["555"].get("registration_id"))

failed = [x for x in RESULTS if not x[1]]
for name, ok, detail in RESULTS:
    print(("PASS " if ok else "FAIL ") + name + ("" if ok else f"\n     -> {detail}"))
print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
sys.exit(1 if failed else 0)
