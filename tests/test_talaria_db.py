"""دوال تالاريا في db.py — بمحاكاة requests (لا شبكة)."""
import db


class _Resp:
    def __init__(self, status, body=None, text=""):
        self.status_code, self._body, self.text = status, body, text

    def json(self):
        if self._body is None:
            raise ValueError("no body")
        return self._body


def _configure(monkeypatch):
    monkeypatch.setattr(db, "SUPABASE_URL", "https://x.supabase.co")
    monkeypatch.setattr(db, "SUPABASE_KEY", "k")


def test_insert_event_created_duplicate_and_error(monkeypatch):
    _configure(monkeypatch)
    sent = {}

    def fake_post(url, headers=None, json=None, timeout=None):
        sent["url"], sent["json"], sent["prefer"] = url, json, headers.get("Prefer")
        return _Resp(201, body=[{"id": 5}])

    monkeypatch.setattr(db.requests, "post", fake_post)
    payload = {"symbol": "TSLA", "session_date": "2026-09-10", "setup": "4.1", "direction": "call", "state": "new"}
    assert db.talaria_insert_event(payload) == (5, "created")
    assert sent["url"].endswith("/rest/v1/talaria_events") and sent["json"] == payload
    assert sent["prefer"] == "return=representation"
    # المفتاح الفريد (symbol, session_date, setup, direction) → 409 = سُجّلت من قبل
    monkeypatch.setattr(db.requests, "post", lambda *a, **k: _Resp(409, text="duplicate key"))
    assert db.talaria_insert_event(payload) == (None, "duplicate")
    monkeypatch.setattr(db.requests, "post", lambda *a, **k: _Resp(500, text="boom"))
    assert db.talaria_insert_event(payload) == (None, "error")

    def boom(*a, **k):
        raise RuntimeError("network")

    monkeypatch.setattr(db.requests, "post", boom)
    assert db.talaria_insert_event(payload) == (None, "error")


def test_update_event_is_conditional_on_state(monkeypatch):
    _configure(monkeypatch)
    calls = {}

    def fake_patch(url, headers=None, json=None, timeout=None):
        calls["url"], calls["json"] = url, json
        return _Resp(200, body=[{"id": 9}])

    monkeypatch.setattr(db.requests, "patch", fake_patch)
    assert db.talaria_update_event(9, {"state": "sent", "signal_id": 3}, expect_state="new") is True
    assert calls["url"].endswith("/rest/v1/talaria_events?id=eq.9&state=eq.new")
    assert calls["json"]["state"] == "sent" and calls["json"]["updated_at"].endswith("Z")
    monkeypatch.setattr(db.requests, "patch", lambda *a, **k: _Resp(200, body=[]))      # الحالة تحرّكت
    assert db.talaria_update_event(9, {"state": "shadow"}, expect_state="new") is False
    monkeypatch.setattr(db.requests, "patch", lambda *a, **k: _Resp(400, text="bad"))
    assert db.talaria_update_event(9, {"state": "shadow"}) is False
    assert db.talaria_update_event(9, {}) is False


def test_get_events_filters(monkeypatch):
    _configure(monkeypatch)
    seen = {}

    def fake_get(url, headers=None, timeout=None):
        seen["url"] = url
        return _Resp(206, body=[{"id": 1}])

    monkeypatch.setattr(db.requests, "get", fake_get)
    assert db.talaria_get_events(since_date="2026-09-04", states=["sent", "shadow"], settled=False) == [{"id": 1}]
    assert "session_date=gte.2026-09-04" in seen["url"] and "state=in.(sent,shadow)" in seen["url"]
    assert "settled=is.false" in seen["url"] and "order=id.asc" in seen["url"]
    db.talaria_get_events(session_date="2026-09-10", settled=True)
    assert "session_date=eq.2026-09-10" in seen["url"] and "settled=is.true" in seen["url"]
    monkeypatch.setattr(db.requests, "get", lambda *a, **k: _Resp(500, text="x"))
    assert db.talaria_get_events() == []


def test_save_talaria_signal_uses_existing_columns_and_is_filled(monkeypatch):
    _configure(monkeypatch)
    sent = {}

    def fake_post(url, headers=None, json=None, timeout=None):
        sent["url"], sent["json"] = url, json
        return _Resp(201, body=[{"id": 42}])

    monkeypatch.setattr(db.requests, "post", fake_post)
    sid = db.save_talaria_signal({"symbol": "TSLA", "direction": "call", "entry_price": 102.85,
                                  "entry_type": "TLR 4.1", "stop_price": 101.5, "target1": 103.5, "target2": 105.0})
    assert sid == 42 and sent["url"].endswith("/rest/v1/signals")
    row = sent["json"]
    assert row["entry_filled"] is True and row["status"] == "open" and row["is_manual"] is False
    assert row["entry_time"].endswith("Z") and row["entry_type"] == "TLR 4.1"
    monkeypatch.setattr(db.requests, "post", lambda *a, **k: _Resp(400, text="bad column"))
    assert db.save_talaria_signal({"symbol": "TSLA"}) is None


def test_ready_and_signals_by_ids(monkeypatch):
    _configure(monkeypatch)
    seen = {}

    def fake_get(url, headers=None, timeout=None):
        seen["url"] = url
        return _Resp(200, body=[{"id": 3}, {"id": 8}])

    monkeypatch.setattr(db.requests, "get", fake_get)
    assert db.talaria_ready() is True and seen["url"].endswith("/rest/v1/talaria_events?select=id&limit=1")
    assert db.get_signals_by_ids([3, 8]) == [{"id": 3}, {"id": 8}] and "id=in.(3,8)" in seen["url"]
    assert db.get_signals_by_ids([]) == []
    monkeypatch.setattr(db.requests, "get", lambda *a, **k: _Resp(404, text="relation does not exist"))
    assert db.talaria_ready() is False


def test_config_read_tells_missing_from_failed(monkeypatch):
    _configure(monkeypatch)
    monkeypatch.setattr(db.requests, "get", lambda *a, **k: _Resp(200, body=[{"value": "talaria"}]))
    assert db.get_config_checked("strategy") == (True, "talaria")
    monkeypatch.setattr(db.requests, "get", lambda *a, **k: _Resp(200, body=[]))
    assert db.get_config_checked("strategy") == (True, None)           # المفتاح غير موجود
    monkeypatch.setattr(db.requests, "get", lambda *a, **k: _Resp(503, text="unavailable"))
    assert db.get_config_checked("strategy") == (False, None)          # تعذّرت القراءة

    def boom(*a, **k):
        raise TimeoutError("timeout")

    monkeypatch.setattr(db.requests, "get", boom)
    assert db.get_config_checked("strategy") == (False, None)
    assert db.get_config("strategy", "legacy") == "legacy"             # القديمة ترجع الافتراضي صامتة — لذلك لا تُستخدم للمفتاح


def test_talaria_functions_noop_when_unconfigured(monkeypatch):
    monkeypatch.setattr(db, "SUPABASE_URL", "")
    monkeypatch.setattr(db, "SUPABASE_KEY", "")
    monkeypatch.setattr(db, "_get_secret", lambda k: "")
    assert db.talaria_ready() is False
    assert db.get_config_checked("strategy") == (True, None)           # بلا Supabase: الاستراتيجية القديمة حتماً
    assert db.talaria_insert_event({"x": 1}) == (None, "error")
    assert db.talaria_update_event(1, {"x": 1}) is False
    assert db.talaria_get_events() == []
    assert db.save_talaria_signal({"x": 1}) is None
    assert db.get_signals_by_ids([1]) == []
