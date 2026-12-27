"""البطاقة 006 في المختبر: البوت يسجّل تفاعل المالك (👍/👎) على رسائل الإشارات — ولا يغيّر الإرسال."""
import json

import pytest

import config
import db
import telegram_bot as tg
import telegram_commands as tc


class Resp:
    def __init__(self, status, body):
        self.status_code, self._body, self.text = status, body, str(body)

    def json(self):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


# ─── الإرسال: نفس الطلب، والمرجع يُقرأ من الرد ─────────────────────────────────

def test_send_with_id_returns_ref_and_send_keeps_its_bool(monkeypatch):
    calls = []
    ok_body = {"ok": True, "result": {"message_id": 42, "date": 1789048225, "chat": {"id": -1001, "type": "supergroup"}}}
    monkeypatch.setattr(tg.requests, "post", lambda url, json, timeout: (calls.append((url, json)), Resp(200, ok_body))[1])

    assert tg.send_with_id("نص", "T", "-1001") == (True, {"chat_id": -1001, "message_id": 42, "date": 1789048225})
    assert tg.send("نص", "T", "-1001") is True
    assert calls[0] == calls[1] == ("https://api.telegram.org/botT/sendMessage", {"chat_id": "-1001", "text": "نص"})


def test_unreadable_reply_still_counts_as_sent(monkeypatch):
    monkeypatch.setattr(tg.requests, "post", lambda url, json, timeout: Resp(200, ValueError("not json")))
    assert tg.send_with_id("نص", "T", "c") == (True, None)
    assert tg.send("نص", "T", "c") is True


def test_http_error_is_not_sent(monkeypatch):
    monkeypatch.setattr(tg.requests, "post", lambda url, json, timeout: Resp(400, {"ok": False}))
    assert tg.send_with_id("نص", "T", "c") == (False, None)
    assert tg.send("نص", "T", "c") is False


# ─── المستمع: يطلب التفاعلات من تيليجرام ─────────────────────────────────────

def test_get_updates_asks_for_reactions(monkeypatch):
    seen = {}

    def get(url, params, timeout):
        seen.update(params)
        return Resp(200, {"ok": True, "result": []})
    monkeypatch.setattr(tc.requests, "get", get)
    tc._get_updates("T", offset=5)
    assert json.loads(seen["allowed_updates"]) == ["message", "message_reaction"] and seen["offset"] == 5


# ─── التفاعل: المالك فقط، في محادثة الإشارات فقط ─────────────────────────────

OWNER, CHAT = 777, -1001


def reaction(user=OWNER, chat=CHAT, new=("👍",), old=(), update_id=9, anonymous=False):
    mr = {"chat": {"id": chat, "type": "supergroup"}, "message_id": 42, "date": 1789048285,
          "new_reaction": [{"type": "emoji", "emoji": e} for e in new],
          "old_reaction": [{"type": "emoji", "emoji": e} for e in old]}
    if anonymous:
        mr["actor_chat"] = {"id": chat, "type": "supergroup"}
    else:
        mr["user"] = {"id": user, "is_bot": False, "first_name": "x"}
    return {"update_id": update_id, "message_reaction": mr}


@pytest.fixture
def rec(monkeypatch):
    rows = []
    monkeypatch.setattr(db, "tg_record_reaction", lambda payload: (rows.append(payload), "created")[1])
    monkeypatch.setattr(config, "TELEGRAM_OWNER_ID", str(OWNER))
    monkeypatch.setattr(config, "TELEGRAM_CHAT_ID", str(CHAT))
    return rows


def test_owner_reaction_is_recorded_with_telegram_time(rec):
    assert tc.handle_reaction(reaction(new=("👎",), old=("👍",))) == "recorded"
    assert rec == [{"update_id": 9, "chat_id": CHAT, "message_id": 42, "user_id": OWNER,
                    "new_emojis": ["👎"], "old_emojis": ["👍"], "reacted_at": "2026-09-10T13:51:25Z"}]


def test_removal_is_recorded_as_empty(rec):
    assert tc.handle_reaction(reaction(new=(), old=("👍",))) == "recorded"
    assert rec[0]["new_emojis"] == [] and rec[0]["old_emojis"] == ["👍"]


def test_custom_emoji_is_kept_as_its_type(rec):
    upd = reaction()
    upd["message_reaction"]["new_reaction"] = [{"type": "custom_emoji", "custom_emoji_id": "5"}]
    assert tc.handle_reaction(upd) == "recorded" and rec[0]["new_emojis"] == ["<custom_emoji>"]


def test_other_people_are_not_recorded(rec):
    assert tc.handle_reaction(reaction(user=555)) == "not_owner"
    assert tc.handle_reaction(reaction(anonymous=True)) == "not_owner"      # مجهول (actor_chat): ما نعرف مين
    assert rec == []


def test_other_chats_are_not_recorded(rec):
    assert tc.handle_reaction(reaction(chat=-2002)) == "other_chat" and rec == []


def test_without_owner_id_nothing_is_recorded(rec, monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_OWNER_ID", "")
    assert tc.handle_reaction(reaction()) == "no_owner" and rec == []


def test_non_numeric_chat_setting_still_records_owner(rec, monkeypatch):
    monkeypatch.setattr(config, "TELEGRAM_CHAT_ID", "@my_channel")
    assert tc.handle_reaction(reaction()) == "recorded" and len(rec) == 1


def test_malformed_update_is_ignored(rec):
    assert tc.handle_reaction({"update_id": 1, "message_reaction": {"chat": {"id": CHAT}}}) == "invalid" and rec == []


def test_duplicate_delivery_is_reported(monkeypatch, rec):
    monkeypatch.setattr(db, "tg_record_reaction", lambda payload: "duplicate")
    assert tc.handle_reaction(reaction()) == "duplicate"


def test_myid_replies_with_user_and_chat(monkeypatch):
    out = []
    monkeypatch.setattr(tc, "_reply", lambda token, chat_id, text: out.append((chat_id, text)))
    tc._cmd_myid("T", CHAT, msg={"from": {"id": OWNER}, "chat": {"id": CHAT, "type": "supergroup"}})
    (chat_id, text), = out
    assert chat_id == CHAT and str(OWNER) in text and f"{CHAT} (supergroup)" in text
