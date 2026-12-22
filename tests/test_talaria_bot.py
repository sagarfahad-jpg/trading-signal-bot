"""ربط تالاريا بالبوت — قاعدة بيانات وهمية في الذاكرة + محاكاة مصدر البيانات و Telegram. لا شبكة."""
import pandas as pd
import pytest

import analyzer
import config
import data_client as dc
import db
import main
import price_monitor
import talaria as T
import talaria_bot as tb
import talaria_report as tr

TZ = "America/New_York"
TODAY = "2026-09-10"


def et(s):
    return pd.Timestamp(s, tz=TZ)


def frame(rows, day=TODAY, start="09:30"):
    idx = pd.date_range(f"{day} {start}", periods=len(rows), freq="5min", tz=TZ)
    return pd.DataFrame(rows, index=idx, columns=["Open", "High", "Low", "Close"])


def history(lo=95.0, hi=105.0, green=True):
    """ست جلسات سابقة بنطاق واحد (3–4 و8–9 سبتمبر؛ عيد العمال 7 سبتمبر يُتخطى)."""
    parts = []
    for day in ("2026-09-01", "2026-09-02", "2026-09-03", "2026-09-04", "2026-09-08", "2026-09-09"):
        o, c = (lo + 0.1, hi - 0.1) if green else (hi - 0.1, lo + 0.1)
        parts.append(frame([[o, hi, o - 0.05, o + 1], [o + 1, hi - 1, lo, c - 1], [c - 1, c + 0.05, c - 2, c]], day=day))
    return pd.concat(parts)


# جلسة صاعدة كاملة: الافتتاح 102.0 فوق منتصف الأمس وشريطه، OR = 101.5–102.5، وإغلاق 9:50 فوقه
OR_UP = [[102.0, 102.5, 101.5, 102.2], [102.2, 102.4, 101.8, 102.0], [102.0, 102.3, 101.7, 102.1]]
BREAK_UP = [[102.1, 102.9, 102.0, 102.8]]


class FakeDB:
    def __init__(self):
        self.events, self.signals, self.next_id = {}, {}, 1
        self.config = {"strategy": "talaria"}
        self.ready = True
        self.written, self.signal_fields, self.event_queries = set(), set(), 0
        self.save_plan = []                 # نتائج محاولات حفظ الإشارة بالترتيب: "ok" | "fail" | "lost"
        self.clock = None                   # طابع الكتابة (UTC ISO) — None = اللحظة الثابتة للاختبارات القصيرة
        self.config_ok = True               # False = قراءة المفتاح تفشل (انقطاع Supabase)

    # ── talaria_events ──
    def insert_event(self, payload):
        key = (payload["symbol"], payload["session_date"], payload["setup"], payload["direction"])
        if any((e["symbol"], e["session_date"], e["setup"], e["direction"]) == key for e in self.events.values()):
            return None, "duplicate"
        eid, self.next_id = self.next_id, self.next_id + 1
        self.written |= set(payload)
        self.events[eid] = {"id": eid, "settled": False, "reason": None, "signal_id": None, "opt_at_eod": None,
                            "opt_at_t2": None, "opt_at_t1_after_stop": None, **payload}
        return eid, "created"

    def update_event(self, eid, fields, expect_state=None):
        e = self.events.get(eid)
        if e is None or (expect_state and e["state"] != expect_state):
            return False
        self.written |= set(fields)
        e.update(fields)
        return True

    def get_events(self, session_date=None, since_date=None, states=None, settled=None, limit=2000,
                   signal_ids=None):
        self.event_queries += 1
        out = []
        for e in self.events.values():
            if session_date and e["session_date"] != session_date:
                continue
            if since_date and e["session_date"] < since_date:
                continue
            if states and e["state"] not in states:
                continue
            if settled is not None and bool(e.get("settled")) != settled:
                continue
            if signal_ids is not None and e.get("signal_id") not in signal_ids:
                continue
            out.append(dict(e))
        return out

    # ── signals ──
    def save_signal(self, payload):
        outcome = self.save_plan.pop(0) if self.save_plan else "ok"
        if outcome == "fail":               # الطلب لم يصل
            return None
        sid, self.next_id = self.next_id, self.next_id + 1
        self.signal_fields |= set(payload)
        ts = self.clock or "2026-09-10T13:50:25Z"
        self.signals[sid] = {"id": sid, "status": "open", "entry_filled": True, "is_manual": False,
                             "created_at": ts, "entry_time": ts, **payload}
        return None if outcome == "lost" else sid      # lost: حُفظ الصف وضاع الرد

    def open_signals(self):
        return [dict(s) for s in self.signals.values() if s["status"] == "open"]

    def all_signals(self, limit=1000):
        return [dict(s) for s in self.signals.values()]

    def by_ids(self, ids):
        return [dict(self.signals[i]) for i in ids if i in self.signals]

    def has_open(self, symbol):
        return any(s["symbol"] == symbol and s["status"] == "open" for s in self.signals.values())

    def update_outcome(self, signal_id, status, outcome_price, r_multiple, exit_reason="", duration_min=None,
                       max_favorable=None, max_adverse=None, lowest_price=None, highest_price=None,
                       exit_option_price=None, option_pnl_pct=None, only_if_status=None):
        s = self.signals.get(signal_id)
        if s is None or (only_if_status and s["status"] != only_if_status):
            return False
        s.update(status=status, outcome_price=outcome_price, r_multiple=r_multiple, exit_reason=exit_reason,
                 exit_option_price=exit_option_price, option_pnl_pct=option_pnl_pct,
                 outcome_time=self.clock or "2026-09-10T14:00:00Z", max_favorable=max_favorable,
                 max_adverse=max_adverse)
        return True


@pytest.fixture
def env(monkeypatch):
    fake = FakeDB()
    monkeypatch.setattr(db, "is_configured", lambda: True)
    monkeypatch.setattr(db, "get_config", lambda k, d="": fake.config.get(k, d))
    monkeypatch.setattr(db, "get_config_checked", lambda k: (fake.config_ok, fake.config.get(k)) if fake.config_ok else (False, None))
    monkeypatch.setattr(db, "get_account_size", lambda default: 10000.0)
    monkeypatch.setattr(db, "talaria_ready", lambda: fake.ready)
    monkeypatch.setattr(db, "talaria_insert_event", fake.insert_event)
    monkeypatch.setattr(db, "talaria_update_event", fake.update_event)
    monkeypatch.setattr(db, "talaria_get_events", fake.get_events)
    monkeypatch.setattr(db, "save_talaria_signal", fake.save_signal)
    monkeypatch.setattr(db, "get_open_signals", fake.open_signals)
    monkeypatch.setattr(db, "get_all_signals", fake.all_signals)
    monkeypatch.setattr(db, "get_signals_by_ids", fake.by_ids)
    monkeypatch.setattr(db, "has_open_signal", fake.has_open)
    monkeypatch.setattr(db, "update_outcome", fake.update_outcome)
    monkeypatch.setattr(config, "WATCHLIST", ["TSLA"])
    monkeypatch.setattr(tb, "WATCHLIST_FILE", "/nonexistent/watchlist.json")     # لا يقرأ ملف الجهاز المحلي
    monkeypatch.setattr(config, "CORRELATED_GROUPS", [["QQQ", "SPY"]])
    monkeypatch.setattr(config, "TELEGRAM_TOKEN", "t")
    monkeypatch.setattr(config, "TELEGRAM_CHAT_ID", "c")

    fake.today, fake.hist, fake.prices, fake.quote, fake.sent = {}, {}, {}, 1.20, []
    fake.one_min = {}
    fake.sip, fake.sip_hist = {}, {}            # SIP المتأخر: فاضي = فشل → IEX كله (السلوك القديم)

    def get_bars(sym, interval="5m", period="2d"):
        if interval == "1m":
            return fake.one_min.get(sym, pd.DataFrame())
        if period == tb.HISTORY_PERIOD:
            return fake.hist.get(sym, history())
        parts = [fake.hist.get(sym, history())] + ([fake.today[sym]] if sym in fake.today else [])
        return pd.concat(parts)

    monkeypatch.setattr(dc, "get_bars", get_bars)
    monkeypatch.setattr(dc, "get_bars_batch", lambda syms, i="5m", p="1d": {s: get_bars(s, i, p) for s in syms})

    def get_bars_sip(syms, interval="5m", period="1d", delay_min=dc.SIP_DELAY_MIN):
        src = fake.sip_hist if period == tb.HISTORY_PERIOD else fake.sip
        return {s: src[s] for s in syms if s in src}

    monkeypatch.setattr(dc, "get_bars_sip", get_bars_sip)
    monkeypatch.setattr(dc, "get_latest_trade", lambda s: {"price": fake.prices[s]} if s in fake.prices else None)
    monkeypatch.setattr(dc, "get_latest_trades", lambda syms: {s: fake.prices[s] for s in syms if s in fake.prices})
    monkeypatch.setattr(dc, "get_option_price_by_contract", lambda *a, **k: fake.quote)
    monkeypatch.setattr(analyzer, "_get_contract",
                        lambda sym, d, px, is_scalp=False, score=0.0: ("20260910", 103.0, 1.20, 0.5, 30.0, -0.05))
    monkeypatch.setattr(analyzer, "get_vix", lambda: 17.5)
    monkeypatch.setattr(tb, "send", lambda text, token, chat: (fake.sent.append(text), True)[1])
    fake.refs = []                                  # مراجع رسائل الإشارات المحفوظة (البطاقة 006)

    def send_with_id(text, token, chat):
        fake.sent.append(text)
        return True, {"chat_id": -1001, "message_id": len(fake.sent), "date": 1789048225}

    monkeypatch.setattr(tb, "send_with_id", send_with_id)
    monkeypatch.setattr(db, "tg_record_signal_message", lambda payload: (fake.refs.append(payload), "created")[1])

    tb._last_boundary = None
    tb._cfg_cache.update(ts=0.0, strategy="unknown")
    tb._ready_cache.update(ts=0.0, ok=False)
    tb._vix_cache.update(ts=0.0, value=0.0)
    tb._last_settle = 10 ** 12          # لا تسوية تلقائية داخل _tick في الاختبارات
    tb._halt_notified_date = ""
    tb._last_warm = tb._drain_at = tb._tick_t0 = 0.0
    for d in (tb._prev_cache, tb._mfe, tb._mae, tb._hi_px, tb._lo_px, tb._ev_cache, tb._ev_miss, tb._bar1_cache,
              tb._hist_feed, tb._prev_iex_cache):
        d.clear()
    tb._sip_cache.update(boundary=None, frames={})
    tb._iex_diff_logged.clear()
    tb._seen.clear()
    monkeypatch.setattr(tb.time, "sleep", lambda s: None)
    return fake


def run_scan(fake, now, syms=("TSLA",)):
    frames = tb._fetch(list(syms), tb.TODAY_PERIOD)
    tb._scan(et(now), list(syms), frames)
    return frames


# ─── الإرسال ──────────────────────────────────────────────────────────────────

def test_new_setup_is_sent_saved_and_logged(env):
    env.today["TSLA"] = frame(OR_UP + BREAK_UP)
    env.prices["TSLA"] = 102.85
    run_scan(env, f"{TODAY} 09:50:25")

    (msg,) = env.sent
    assert "إشارة تالاريا — TSLA" in msg and "كول" in msg and "الحجم: كامل" in msg
    assert "الحالة 1 · 4.1" in msg and "IN·NORMAL·S1▲" in msg
    assert "الدخول: 102.80 (شمعة 09:45–09:50 ET)" in msg and "إغلاق شمعة" not in msg
    assert "إغلاق 5 دقائق عائد داخل الصندوق (تحت 102.50)" in msg and "وقف الكوارث" not in msg
    assert "R:R = 0.48  (المخاطرة محسوبة إلى 101.50، الضفة الثانية — مرجع لا وقف)" in msg
    assert "الهدف الأول: 103.50" in msg and "الهدف الثاني: 105.00" in msg
    assert "السهم @ 102.85" in msg and "تأخير 25 ث" in msg

    (sig,) = env.signals.values()
    assert sig["entry_type"] == "TLR 4.1" and sig["direction"] == "call" and sig["status"] == "open"
    assert sig["entry_filled"] is True and sig["confidence"] == "high"
    assert (sig["entry_price"], sig["stop_price"], sig["target1"], sig["target2"]) == (102.85, 101.5, 103.5, 105.0)
    assert (sig["strike"], sig["expiry"], sig["option_price"], sig["entry_option_price"]) == (103.0, "20260910", 1.2, 1.2)
    assert sig["contracts"] == 1 and sig["rr"] == pytest.approx(0.48, abs=0.01)

    (ev,) = env.events.values()
    assert (ev["state"], ev["setup"], ev["direction"], ev["size"], ev["label"]) == ("sent", "4.1", "call", "full", "4.1▲")
    assert ev["signal_id"] == sig["id"] and ev["lag_sec"] == 25 and ev["price_at_send"] == 102.85
    assert ev["drift_u"] == pytest.approx(0.05) and ev["minutes_from_open"] == 20
    assert (ev["day_type"], ev["bias"], ev["rr"], ev["in_day"]) == ("IN_NORMAL", 1, 1.0, True)
    assert (ev["entry_ref"], ev["stop_kind"], ev["stop_level"], ev["hard_stop"], ev["t1"], ev["t2"], ev["unit"]) == \
        (102.8, "close", 102.5, 101.5, 103.5, 105.0, 1.0)
    assert ev["hard_touch"] is False
    assert ev["or_r"] == pytest.approx(0.1) and ev["vix"] == 17.5 and ev["trigger_ts"] == "2026-09-10T13:50:00Z"


def test_setup_is_sent_once_across_cycles_and_restarts(env):
    env.today["TSLA"] = frame(OR_UP + BREAK_UP)
    env.prices["TSLA"] = 102.85
    run_scan(env, f"{TODAY} 09:50:25")
    run_scan(env, f"{TODAY} 09:50:45")
    tb._seen.clear()                              # إعادة تشغيل: الذاكرة فارغة والصف موجود
    tb._prev_cache.clear()
    run_scan(env, f"{TODAY} 09:51:05")
    assert len(env.sent) == 1 and len(env.signals) == 1 and len(env.events) == 1


def test_against_bias_is_logged_silently(env):
    env.today["TSLA"] = frame(OR_UP + [[102.1, 102.2, 101.0, 101.2]])       # كسر ▼ في يوم صاعد
    env.prices["TSLA"] = 101.2
    run_scan(env, f"{TODAY} 09:50:25")
    (ev,) = env.events.values()
    assert (ev["state"], ev["reason"], ev["direction"], ev["size"]) == ("shadow", "against_bias", "put", None)
    assert env.sent == [] and env.signals == {}


def test_half_size_on_a_day_with_no_direction(env):
    rows = [[100.3, 100.8, 99.8, 100.4], [100.4, 100.7, 100.0, 100.2], [100.2, 100.6, 100.1, 100.3],
            [100.3, 101.2, 100.2, 101.1]]                                   # الافتتاح داخل شريط الحياد
    env.today["TSLA"] = frame(rows)
    env.prices["TSLA"] = 101.15
    run_scan(env, f"{TODAY} 09:50:25")
    (sig,) = env.signals.values()
    assert sig["confidence"] == "medium" and "الحجم: نصف" in env.sent[0] and "بلا اتجاه" in env.sent[0]
    assert next(iter(env.events.values()))["size"] == "half"


def test_setup_found_after_downtime_is_stale_not_sent(env):
    env.today["TSLA"] = frame(OR_UP + BREAK_UP + [[102.8, 102.9, 102.6, 102.7]] * 2)
    env.prices["TSLA"] = 102.7
    run_scan(env, f"{TODAY} 10:00:25")            # عشر دقائق بعد إغلاق شمعة الزناد
    (ev,) = env.events.values()
    assert (ev["state"], ev["reason"]) == ("shadow", "stale") and env.sent == []


def test_blocks_paused_loss_limit_open_signal_and_passed_target(env):
    env.today["TSLA"] = frame(OR_UP + BREAK_UP)
    env.prices["TSLA"] = 102.85

    def reset():
        env.events.clear()
        env.signals.clear()
        env.sent.clear()
        tb._seen.clear()

    env.config["bot_paused"] = "1"
    run_scan(env, f"{TODAY} 09:50:25")
    assert next(iter(env.events.values()))["reason"] == "paused" and env.sent == []
    env.config["bot_paused"] = "0"

    reset()
    env.signals[900] = {"id": 900, "symbol": "NVDA", "status": "stopped", "r_multiple": -3.2,
                        "created_at": "2026-09-10T13:40:00Z", "outcome_time": "2026-09-10T13:45:00Z"}
    run_scan(env, f"{TODAY} 09:50:25")
    assert next(iter(env.events.values()))["reason"] == "loss_limit"
    assert len(env.sent) == 1 and "حد الخسارة اليومي" in env.sent[0]        # تنبيه واحد، لا إشارة

    reset()
    env.signals[901] = {"id": 901, "symbol": "TSLA", "status": "open", "entry_type": "OB Retest",
                        "created_at": "2026-09-10T13:40:00Z"}
    run_scan(env, f"{TODAY} 09:50:25")
    assert next(iter(env.events.values()))["reason"] == "open_signal" and env.sent == []

    reset()
    env.prices["TSLA"] = 103.6                    # تجاوز الهدف الأول قبل الإرسال
    run_scan(env, f"{TODAY} 09:50:25")
    ev = next(iter(env.events.values()))
    assert (ev["state"], ev["reason"], ev["price_at_send"]) == ("shadow", "target_passed", 103.6) and env.sent == []

    reset()
    env.prices["TSLA"] = 103.2                    # بقي 0.30 من مسافة 1.00 إلى الهدف: أقل من الثلث
    run_scan(env, f"{TODAY} 09:50:25")
    ev = next(iter(env.events.values()))
    assert (ev["state"], ev["reason"], ev["drift_u"]) == ("shadow", "drift", pytest.approx(0.4)) and env.sent == []

    reset()
    env.prices["TSLA"] = 103.05                   # بقي 0.45: تُرسل مع تنبيه
    run_scan(env, f"{TODAY} 09:50:25")
    assert next(iter(env.events.values()))["state"] == "sent"
    assert "⚠️ بقي إلى الهدف الأول 0.45 — 45% من مسافته" in env.sent[0]

    reset()
    env.prices.pop("TSLA")
    run_scan(env, f"{TODAY} 09:50:25")
    assert next(iter(env.events.values()))["reason"] == "no_price"


def test_correlated_symbols_send_one_per_cycle(env, monkeypatch):
    monkeypatch.setattr(config, "WATCHLIST", ["QQQ", "SPY"])
    for s in ("QQQ", "SPY"):
        env.today[s] = frame(OR_UP + BREAK_UP)
        env.prices[s] = 102.85
    run_scan(env, f"{TODAY} 09:50:25", syms=("QQQ", "SPY"))
    states = sorted((e["symbol"], e["state"], e["reason"]) for e in env.events.values())
    assert states == [("QQQ", "sent", None), ("SPY", "shadow", "correlated")]
    assert len(env.sent) == 1


def test_correlated_symbol_stays_silent_while_the_other_is_open(env, monkeypatch):
    monkeypatch.setattr(config, "WATCHLIST", ["QQQ", "SPY"])
    inside = [[102.1, 102.4, 101.9, 102.2]]
    env.today["QQQ"] = frame(OR_UP + BREAK_UP)
    env.today["SPY"] = frame(OR_UP + inside)                                # لم يكسر بعد
    env.prices.update(QQQ=102.85, SPY=102.2)
    run_scan(env, f"{TODAY} 09:50:25", syms=("QQQ", "SPY"))
    env.today["QQQ"] = frame(OR_UP + BREAK_UP + [[102.8, 102.9, 102.7, 102.8]])
    env.today["SPY"] = frame(OR_UP + inside + BREAK_UP)                     # يكسر بعد خمس دقائق
    env.prices["SPY"] = 102.85
    run_scan(env, f"{TODAY} 09:55:25", syms=("QQQ", "SPY"))
    states = sorted((e["symbol"], e["state"], e["reason"]) for e in env.events.values())
    assert states == [("QQQ", "sent", None), ("SPY", "shadow", "correlated")]
    assert len(env.sent) == 1


def test_signal_row_saved_but_reply_lost_is_found_not_duplicated(env):
    env.today["TSLA"] = frame(OR_UP + BREAK_UP)
    env.prices["TSLA"] = 102.85
    env.save_plan = ["lost"]
    run_scan(env, f"{TODAY} 09:50:25")
    (sig,) = env.signals.values()
    (ev,) = env.events.values()
    assert (ev["state"], ev["signal_id"], ev["reason"]) == ("sent", sig["id"], None) and len(env.sent) == 1


def test_signal_row_save_retries_once_then_reports(env):
    env.today["TSLA"] = frame(OR_UP + BREAK_UP)
    env.prices["TSLA"] = 102.85
    env.save_plan = ["fail"]
    run_scan(env, f"{TODAY} 09:50:25")
    assert len(env.signals) == 1 and len(env.sent) == 1
    assert next(iter(env.events.values()))["signal_id"] == next(iter(env.signals))

    env.events.clear()
    env.signals.clear()
    env.sent.clear()
    tb._seen.clear()
    env.save_plan = ["fail", "fail"]
    run_scan(env, f"{TODAY} 09:50:25")
    (ev,) = env.events.values()
    assert env.signals == {} and (ev["state"], ev["reason"], ev["signal_id"]) == ("sent", "save_failed", None)
    assert len(env.sent) == 2 and "لم تُحفظ" in env.sent[1]


def test_scalp_class_uses_three_days_of_bars_like_the_legacy_analyzer(env, monkeypatch):
    asked, got = [], {}
    real = dc.get_bars

    def spy(sym, interval="5m", period="2d"):
        asked.append((interval, period))
        return real(sym, interval, period)

    monkeypatch.setattr(dc, "get_bars", spy)
    monkeypatch.setattr(analyzer, "_get_contract", lambda sym, d, px, is_scalp=False, score=0.0:
                        (got.update(is_scalp=is_scalp, score=score), ("20260910", 103.0, 1.20, 0.5, 30.0, -0.05))[1])
    monkeypatch.setattr(analyzer, "_atr", lambda df, period=14: (got.update(bars=len(df)), 0.2)[1])
    env.today["TSLA"] = frame(OR_UP + BREAK_UP)
    env.prices["TSLA"] = 102.85
    run_scan(env, f"{TODAY} 09:50:25")
    assert ("5m", "3d") in asked and got["bars"] == 22          # 18 شمعة تاريخ + 4 اليوم، لا شموع اليوم وحدها
    assert got["is_scalp"] is True and got["score"] == 0.0      # 0.2 ÷ 102.85 = 0.19% < 0.4%
    assert next(iter(env.events.values()))["is_scalp"] is True


def test_entry_price_and_delay_are_taken_at_the_moment_of_sending(env, monkeypatch):
    env.today["TSLA"] = frame(OR_UP + BREAK_UP)
    clock = {"t": 500.0}
    monkeypatch.setattr(tb.time, "monotonic", lambda: clock["t"])
    reads = iter([102.85, 102.95, 103.6])         # قبل اختيار العقد · بعده · (محاولة ثانية) تجاوز الهدف

    monkeypatch.setattr(dc, "get_latest_trade", lambda s: {"price": next(reads)})

    def slow_contract(sym, d, px, is_scalp=False, score=0.0):
        clock["t"] += 7                           # اختيار العقد أخذ 7 ثوانٍ
        return ("20260910", 103.0, 1.20, 0.5, 30.0, -0.05)

    monkeypatch.setattr(analyzer, "_get_contract", slow_contract)
    tb._tick(et(f"{TODAY} 09:50:25"))
    (sig,) = env.signals.values()
    (ev,) = env.events.values()
    assert sig["entry_price"] == 102.95 and ev["price_at_send"] == 102.95 and ev["lag_sec"] == 32
    assert ev["sent_at"] == "2026-09-10T13:50:32Z" and "السهم @ 102.95" in env.sent[0] and "تأخير 32 ث" in env.sent[0]


def test_price_that_runs_away_while_the_contract_is_chosen_is_not_sent(env, monkeypatch):
    env.today["TSLA"] = frame(OR_UP + BREAK_UP)
    reads = iter([102.85, 103.6])                 # بعد اختيار العقد: السعر تجاوز الهدف الأول
    monkeypatch.setattr(dc, "get_latest_trade", lambda s: {"price": next(reads)})
    run_scan(env, f"{TODAY} 09:50:25")
    (ev,) = env.events.values()
    assert (ev["state"], ev["reason"], ev["price_at_send"]) == ("shadow", "target_passed", 103.6)
    assert env.sent == [] and env.signals == {}


def test_no_new_entries_after_the_cutoff(env):
    # كسر ▲ عند 10:35، ثم بعد 15:00 ذيل تحت IB-L وإغلاق داخله = فخ الجهة الثانية (حالة مؤهلة) → لا تُرسل
    quiet = [[102.0, 102.4, 101.8, 102.1]] * 9                              # 9:45 … 10:25
    drift = [[102.7, 103.0, 102.6, 102.7]] * 54                             # 10:35 … 15:00
    rows = OR_UP + quiet + [[102.1, 102.9, 102.0, 102.7]] + drift + [[102.7, 102.9, 101.4, 101.8]]
    env.today["TSLA"] = frame(rows)
    env.prices["TSLA"] = 101.8
    run_scan(env, f"{TODAY} 15:10:25")
    by = {e["setup"]: e for e in env.events.values()}
    assert (by["TRAP"]["state"], by["TRAP"]["reason"], by["TRAP"]["size"]) == ("shadow", "after_cutoff", "full")
    assert by["TRAP"]["trigger_ts"] == "2026-09-10T19:10:00Z"
    assert by["4.1"]["reason"] == "stale" and by["3.1"]["reason"] == "stale" and env.sent == []


def test_half_day_cutoff_is_an_hour_before_the_early_close(env):
    e = T.Event("OR_FAIL", 1, et("2026-11-27 12:05"), 100.0, 100.5, "4.2▲", setup="4.2", size="full")
    assert tb._block_reason(et("2026-11-27 12:05:25"), "TSLA", e, set()) == "after_cutoff"
    e.time = et("2026-11-27 12:00")
    assert tb._block_reason(et("2026-11-27 12:00:25"), "TSLA", e, set()) is None


def test_contract_cost_cap(env):
    env.today["TSLA"] = frame(OR_UP + BREAK_UP)
    env.prices["TSLA"] = 102.85
    env.config["max_contract_cost"] = "100"       # العقد 1.20 × 100 = 120 > 100
    run_scan(env, f"{TODAY} 09:50:25")
    assert next(iter(env.events.values()))["reason"] == "contract_cost" and env.sent == []


def test_tick_scans_once_per_five_minute_boundary(env):
    env.today["TSLA"] = frame(OR_UP + BREAK_UP)
    env.prices["TSLA"] = 102.85
    tb._tick(et(f"{TODAY} 09:50:10"))             # قبل انتهاء المهلة: لا مسح
    assert env.events == {}
    tb._tick(et(f"{TODAY} 09:50:25"))
    assert len(env.sent) == 1 and tb._last_boundary == et(f"{TODAY} 09:50")
    tb._tick(et(f"{TODAY} 09:50:45"))             # الحدّ نفسه: لا مسح ثانٍ
    env.today["TSLA"] = frame(OR_UP + BREAK_UP + [[102.8, 102.9, 102.7, 102.8]])
    tb._tick(et(f"{TODAY} 09:55:25"))
    assert len(env.sent) == 1 and tb._last_boundary == et(f"{TODAY} 09:55")
    tb._last_boundary = None
    tb._tick(et("2026-09-12 10:00:25"))           # السبت: لا مسح
    assert len(env.events) == 1


def test_late_bar_is_retried_so_the_setup_is_not_found_five_minutes_late(env, monkeypatch):
    fetches = []
    real = tb._fetch
    monkeypatch.setattr(tb, "_fetch", lambda syms, period: (fetches.append(period), real(syms, period))[1])
    env.today["TSLA"] = frame(OR_UP)              # 9:50:25 — شمعة 9:45 لم تصل من المصدر بعد
    env.prices["TSLA"] = 102.85
    tb._tick(et(f"{TODAY} 09:50:25"))
    assert env.events == {} and tb._last_boundary is None
    env.today["TSLA"] = frame(OR_UP + BREAK_UP)   # وصلت بعد 20 ثانية
    tb._tick(et(f"{TODAY} 09:50:45"))
    (ev,) = env.events.values()
    assert (ev["state"], ev["lag_sec"]) == ("sent", 45) and tb._last_boundary == et(f"{TODAY} 09:50")
    tb._tick(et(f"{TODAY} 09:51:05"))             # اكتمل الحدّ: لا جلب آخر
    assert len(fetches) == 2
    # شمعة لا تصل أبدًا (رمز بلا تداول): تتوقف المحاولات بعد المهلة
    for sec in ("55:25", "55:45", "56:05", "56:25", "56:45", "57:05"):
        tb._tick(et(f"{TODAY} 09:{sec}"))
    assert len(fetches) == 2 + 5 and tb._last_boundary == et(f"{TODAY} 09:55")


def test_history_is_fetched_before_the_open(env):
    tb._tick(et(f"{TODAY} 09:20:05"))
    assert len(tb._prev_cache["TSLA"][1]) == 6 and env.events == {}


def test_monitor_runs_in_session_and_half_an_hour_after(env, monkeypatch):
    calls = []
    monkeypatch.setattr(tb, "_monitor", lambda now: calls.append(now.strftime("%H:%M")))
    for t in ("09:29:40", "09:30:05", "12:00:05", "16:29:50", "16:31:05", "20:00:05"):
        tb._tick(et(f"{TODAY} {t}"))
    tb._tick(et("2026-09-12 11:00:05"))           # السبت
    tb._tick(et("2026-11-27 13:29:50"))           # نصف جلسة: حتى 13:30
    tb._tick(et("2026-11-27 13:31:05"))
    assert calls == ["09:30", "12:00", "16:29", "13:29"]


# ─── المراقبة ─────────────────────────────────────────────────────────────────

def _sent_trade(env):
    env.today["TSLA"] = frame(OR_UP + BREAK_UP)
    env.prices["TSLA"] = 102.85
    run_scan(env, f"{TODAY} 09:50:25")
    env.sent.clear()
    return next(iter(env.signals.values()))["id"]


def test_monitor_closes_at_first_target_with_contract_pnl(env):
    sid = _sent_trade(env)
    env.prices["TSLA"], env.quote = 103.2, 1.50
    tb._monitor(et(f"{TODAY} 09:52:00"))
    assert env.signals[sid]["status"] == "open" and env.sent == []
    env.prices["TSLA"], env.quote = 103.55, 1.80
    tb._monitor(et(f"{TODAY} 09:53:00"))
    s = env.signals[sid]
    assert (s["status"], s["exit_reason"], s["outcome_price"]) == ("hit_t1", "t1", 103.5)
    assert s["r_multiple"] == pytest.approx(0.481, abs=0.001) and s["option_pnl_pct"] == 50.0
    assert s["max_favorable"] == pytest.approx((103.55 - 102.85) / 1.35)
    (msg,) = env.sent
    assert "الهدف الأول" in msg and "الحالة 1 · 4.1" in msg and "تُحسب مغلقة" in msg
    tb._monitor(et(f"{TODAY} 09:54:00"))          # لا إغلاق مزدوج ولا تنبيه ثانٍ
    assert len(env.sent) == 1


def _manual_trade(env, setup, stop_kind, stop_level, hard_stop, t1, t2, direction="call", entry=102.85):
    """صفقة مفتوحة وصف حدثها مباشرة (بلا مسح) — لاختبار المراقبة على حالة بعينها."""
    eid, _ = env.insert_event({"symbol": "TSLA", "session_date": TODAY, "setup": setup, "direction": direction,
                               "state": "sent", "trigger_ts": "2026-09-10T13:50:00Z", "entry_ref": entry,
                               "stop_kind": stop_kind, "stop_level": stop_level, "stop_tf": 5, "hard_stop": hard_stop,
                               "hard_touch": setup not in T.NO_TOUCH_STOP, "t1": t1, "t2": t2, "unit": 1.0})
    sid = env.save_signal({"symbol": "TSLA", "direction": direction, "entry_price": entry, "stop_price": hard_stop,
                           "target1": t1, "target2": t2, "entry_type": f"TLR {setup}", "strike": 103.0,
                           "expiry": "20260910", "entry_option_price": 1.20})
    env.events[eid]["signal_id"] = sid
    return sid


def _one_minute(env, low=None, high=None, at="09:52"):
    idx = pd.DatetimeIndex([et(f"{TODAY} {at}")])
    env.one_min["TSLA"] = pd.DataFrame([[102.2, high or 102.3, low or 102.1, 102.2]], index=idx,
                                       columns=["Open", "High", "Low", "Close"])


def test_ib_shield_stops_on_a_one_minute_wick(env):
    sid = _manual_trade(env, "3.1", "close", 102.5, 101.5, 103.5, 104.0)
    env.prices["TSLA"], env.quote = 102.0, 0.70
    _one_minute(env, low=101.45)                   # ذيل دقيقة تحت الجهة الثانية للـ IB
    tb._monitor(et(f"{TODAY} 09:52:40"))
    s = env.signals[sid]
    assert (s["status"], s["exit_reason"], s["outcome_price"], s["r_multiple"]) == ("stopped", "hard_stop", 101.5, -1.0)
    assert s["option_pnl_pct"] == pytest.approx(-41.67) and "وقف الكوارث" in env.sent[0]


def test_wick_behind_the_wick_stop_is_a_touch_exit(env):
    sid = _manual_trade(env, "4.2", "price", 103.41, 103.41, 102.0, 101.5, direction="put")
    env.prices["TSLA"] = 103.0
    _one_minute(env, high=103.40)                  # عند طرف الذيل تماماً: ليس خلفه
    tb._monitor(et(f"{TODAY} 09:52:40"))
    assert env.signals[sid]["status"] == "open"
    tb._bar1_cache.clear()
    _one_minute(env, high=103.41, at="09:53")
    tb._monitor(et(f"{TODAY} 09:53:40"))
    s = env.signals[sid]
    assert (s["status"], s["exit_reason"], s["outcome_price"]) == ("stopped", "price_stop", 103.41)
    assert "الوقف (خلف الذيل)" in env.sent[0]


def test_or_break_has_no_touch_stop_a_wick_through_the_box_keeps_it_open(env):
    sid = _sent_trade(env)                         # 4.1 كول: الصندوق 101.5–102.5
    env.prices["TSLA"] = 102.0
    _one_minute(env, low=101.30)                   # ذيل دقيقة عبر الضفة الثانية
    tb._monitor(et(f"{TODAY} 09:52:40"))
    assert env.signals[sid]["status"] == "open" and env.sent == []
    # الحكم بإغلاق شمعة الخمس دقائق: أغلقت خارج الصندوق → قائمة؛ ثم أغلقت داخله → وقف بسعر الإغلاق
    env.today["TSLA"] = frame(OR_UP + BREAK_UP + [[102.8, 102.9, 101.3, 102.6]])
    tb._judge_open_from_bars(et(f"{TODAY} 09:55:25"), tb._fetch(["TSLA"], tb.TODAY_PERIOD))
    assert env.signals[sid]["status"] == "open"
    env.today["TSLA"] = frame(OR_UP + BREAK_UP + [[102.8, 102.9, 101.3, 102.6], [102.6, 102.7, 101.2, 101.4]])
    tb._judge_open_from_bars(et(f"{TODAY} 10:00:25"), tb._fetch(["TSLA"], tb.TODAY_PERIOD))
    s = env.signals[sid]
    assert (s["status"], s["exit_reason"], s["outcome_price"]) == ("stopped", "close_stop", 101.4)
    assert s["r_multiple"] == pytest.approx((101.4 - 102.85) / 1.35, abs=0.001)      # أبعد من −1R: الإغلاق خلف المرجع


def test_wick_before_the_message_in_the_same_minute_is_not_a_touch(env):
    sid = _sent_trade(env)                        # أُرسلت 09:50:25
    cols = ["Open", "High", "Low", "Close"]
    env.prices["TSLA"] = 102.9
    env.one_min["TSLA"] = pd.DataFrame([[102.8, 103.7, 102.7, 102.9]], columns=cols,
                                       index=pd.DatetimeIndex([et(f"{TODAY} 09:50")]))
    tb._monitor(et(f"{TODAY} 09:50:45"))
    assert env.signals[sid]["status"] == "open"   # قمة دقيقة الإرسال سبقت الرسالة أو لا تُعرف: لا تُحسب
    tb._bar1_cache.clear()
    env.one_min["TSLA"] = pd.DataFrame([[102.8, 103.7, 102.7, 102.9], [102.9, 103.6, 102.8, 103.0]], columns=cols,
                                       index=pd.DatetimeIndex([et(f"{TODAY} 09:50"), et(f"{TODAY} 09:51")]))
    tb._monitor(et(f"{TODAY} 09:52:05"))
    assert env.signals[sid]["status"] == "hit_t1"  # شمعة دقيقة كاملة بعد الإرسال: تُحسب


def test_one_minute_bars_are_fetched_at_most_twice_a_minute(env, monkeypatch):
    sid = _sent_trade(env)
    env.prices["TSLA"] = 102.9
    calls = []
    real = dc.get_bars
    monkeypatch.setattr(dc, "get_bars", lambda s, i="5m", p="2d": (calls.append(i), real(s, i, p))[1])
    clock = {"t": 1000.0}
    monkeypatch.setattr(tb.time, "time", lambda: clock["t"])
    for step in range(4):                          # 4 دورات في 60 ثانية
        clock["t"] = 1000.0 + 20 * step
        tb._monitor(et(f"{TODAY} 09:5{1 + step // 3}:{(20 * step) % 60:02d}"))
    assert calls.count("1m") == 2 and env.signals[sid]["status"] == "open"


def test_entry_bar_is_judged_by_its_close_not_its_wick(env):
    sid = _sent_trade(env)
    # شمعة الإرسال (9:50): ذيل فوق الهدف وذيل تحت وقف الكوارث، وإغلاق بينهما خارج الصندوق
    first = [[102.8, 103.9, 101.2, 102.9]]
    env.today["TSLA"] = frame(OR_UP + BREAK_UP + first)
    tb._judge_open_from_bars(et(f"{TODAY} 09:55:25"), tb._fetch(["TSLA"], tb.TODAY_PERIOD))
    assert env.signals[sid]["status"] == "open" and env.sent == []
    env.today["TSLA"] = frame(OR_UP + BREAK_UP + first + [[102.9, 103.6, 102.8, 103.0]])
    tb._judge_open_from_bars(et(f"{TODAY} 10:00:25"), tb._fetch(["TSLA"], tb.TODAY_PERIOD))
    assert env.signals[sid]["status"] == "hit_t1"  # الشمعة التالية كلها بعد الإرسال: ذيلها يُحسب


def test_open_trade_plan_is_read_once_not_every_cycle(env):
    _sent_trade(env)
    env.prices["TSLA"] = 102.9
    before = env.event_queries
    for sec in ("00", "20", "40"):
        tb._monitor(et(f"{TODAY} 09:52:{sec}"))
    assert env.event_queries - before == 1


def test_close_back_inside_the_box_stops_the_trade(env):
    sid = _sent_trade(env)
    env.prices["TSLA"], env.quote = 102.45, 0.95
    tb._monitor(et(f"{TODAY} 09:53:00"))
    assert env.signals[sid]["status"] == "open"   # السعر داخل الصندوق لكن الشمعة لم تُغلق بعد
    env.today["TSLA"] = frame(OR_UP + BREAK_UP + [[102.8, 102.9, 102.3, 102.4]])
    frames = tb._fetch(["TSLA"], tb.TODAY_PERIOD)
    tb._judge_open_from_bars(et(f"{TODAY} 09:55:25"), frames)
    s = env.signals[sid]
    assert (s["status"], s["exit_reason"], s["outcome_price"]) == ("stopped", "close_stop", 102.4)
    assert s["r_multiple"] == pytest.approx((102.4 - 102.85) / 1.35, abs=0.001)
    assert "إغلاق عائد" in env.sent[0]


def test_wick_inside_the_box_does_not_stop(env):
    sid = _sent_trade(env)
    env.today["TSLA"] = frame(OR_UP + BREAK_UP + [[102.8, 102.9, 102.2, 102.7]])   # ذيل داخل الصندوق وإغلاق خارجه
    tb._judge_open_from_bars(et(f"{TODAY} 09:55:25"), tb._fetch(["TSLA"], tb.TODAY_PERIOD))
    assert env.signals[sid]["status"] == "open" and env.sent == []


def test_time_exit_before_the_close_and_eod_quote(env):
    sid = _sent_trade(env)
    env.prices["TSLA"], env.quote = 103.1, 0.40
    tb._monitor(et(f"{TODAY} 15:44:50"))
    assert env.signals[sid]["status"] == "open"
    tb._monitor(et(f"{TODAY} 15:45:10"))
    s = env.signals[sid]
    assert (s["status"], s["exit_reason"], s["outcome_price"]) == ("manual_exit", "eod", 103.1)
    assert s["option_pnl_pct"] == pytest.approx(-66.67) and "خروج نهاية الجلسة" in env.sent[0]
    assert next(iter(env.events.values()))["opt_at_eod"] == 0.4


def test_trade_left_open_from_a_previous_session_is_closed(env):
    sid = _sent_trade(env)
    env.prices["TSLA"] = 102.9
    tb._monitor(et("2026-09-11 09:31:00"))
    s = env.signals[sid]
    assert (s["status"], s["exit_reason"]) == ("manual_exit", "eod_missed")


def test_post_exit_quotes_after_target_and_at_the_end(env):
    sid = _sent_trade(env)
    env.prices["TSLA"], env.quote = 103.55, 1.80
    tb._monitor(et(f"{TODAY} 09:53:00"))
    assert env.signals[sid]["status"] == "hit_t1"
    ev_id = next(iter(env.events))
    rows = OR_UP + BREAK_UP + [[102.8, 103.6, 102.7, 103.5]] + [[103.5, 105.2, 103.4, 105.1]] + [[105.1, 105.2, 104.8, 105.0]] * 69
    env.today["TSLA"] = frame(rows)
    env.quote = 3.10
    tb._post_exit(et(f"{TODAY} 10:05:25"), tb._fetch(["TSLA"], tb.TODAY_PERIOD))
    assert env.events[ev_id]["opt_at_t2"] == 3.1 and env.events[ev_id]["opt_at_eod"] is None
    env.quote = 2.60
    tb._post_exit(et(f"{TODAY} 15:45:25"), tb._fetch(["TSLA"], tb.TODAY_PERIOD))
    assert env.events[ev_id]["opt_at_eod"] == 2.6 and env.events[ev_id]["opt_at_t2"] == 3.1


def test_legacy_monitor_leaves_talaria_trades_alone(env, monkeypatch):
    sid = _sent_trade(env)
    monkeypatch.setattr(db, "get_exit_requests", lambda: [])
    monkeypatch.setattr(db, "get_cancel_requests", lambda: [])
    monkeypatch.setattr(db, "get_edit_pending", lambda: [])
    seen = []
    monkeypatch.setattr(price_monitor, "_check", lambda sig, px, bar=None: seen.append(sig["id"]))
    env.signals[77] = {"id": 77, "symbol": "TSLA", "status": "open", "entry_type": "OB Retest"}
    env.prices["TSLA"] = 99.0                     # تحت وقف الكوارث: القديم كان سيغلقها باللمس
    price_monitor._tick()
    assert seen == [77] and env.signals[sid]["status"] == "open"


# ─── التسوية ──────────────────────────────────────────────────────────────────

def test_settlement_scores_sent_and_silent_setups_from_bars(env):
    env.today["TSLA"] = frame(OR_UP + BREAK_UP)
    env.prices["TSLA"] = 102.85
    run_scan(env, f"{TODAY} 09:50:25")
    rows = (OR_UP + BREAK_UP + [[102.8, 103.6, 102.7, 103.5], [103.5, 104.0, 103.2, 103.9]]
            + [[103.9, 104.2, 103.6, 104.0]] * 72)
    env.today["TSLA"] = frame(rows)
    assert tb._settle(et(f"{TODAY} 15:30:00")) == 0          # الجلسة لم تنتهِ
    n = tb._settle(et(f"{TODAY} 16:02:10"))
    assert n == len(env.events) >= 1
    ev = [e for e in env.events.values() if e["setup"] == "4.1"][0]
    assert ev["settled"] is True and (ev["u_status"], ev["u_exit_reason"], ev["u_exit_price"]) == ("hit_t1", "t1", 103.5)
    assert ev["u_minutes"] == 5 and ev["t1_any"] is True and ev["t2_any"] is False and ev["hard_any"] is False
    assert ev["ext_after_t1_u"] == pytest.approx(0.7) and ev["t2_after_t1"] is False
    assert ev["u_r"] == pytest.approx(0.7 / 1.3, abs=1e-3) and ev["eod_close"] == 104.0
    assert tb._settle(et(f"{TODAY} 16:10:00")) == 0          # لا تسوية مرتين


def test_settlement_waits_for_the_last_bars_of_the_session(env):
    env.today["TSLA"] = frame(OR_UP + BREAK_UP)
    env.prices["TSLA"] = 102.85
    run_scan(env, f"{TODAY} 09:50:25")
    env.today["TSLA"] = frame(OR_UP + BREAK_UP + [[102.8, 102.9, 102.6, 102.7]] * 70)   # وصلت الشموع حتى 15:35 فقط
    assert tb._settle(et(f"{TODAY} 16:02:10")) == 0
    assert tb._settle(et(f"{TODAY} 16:31:00")) == 1          # بعد نصف ساعة يُحكم بالمتاح
    (ev,) = env.events.values()
    assert (ev["u_status"], ev["u_exit_reason"], ev["eod_close"]) == ("time_exit", "eod", 102.7)


def test_settlement_reaps_orphans(env):
    env.insert_event({"symbol": "TSLA", "session_date": TODAY, "setup": "3.1", "direction": "call", "state": "new",
                      "trigger_ts": "2026-09-10T14:35:00Z", "detected_at": "2026-09-10T14:35:25Z",
                      "entry_ref": 103.0, "stop_kind": "close", "stop_level": 102.9, "stop_tf": 5,
                      "hard_stop": 101.5, "t1": 103.4, "t2": 103.6, "unit": 1.4})
    env.today["TSLA"] = frame(OR_UP + [[102.0, 102.4, 101.8, 102.1]] * 75)
    tb._settle(et(f"{TODAY} 16:02:10"))
    (ev,) = env.events.values()
    assert (ev["state"], ev["reason"], ev["settled"]) == ("shadow", "stale", True)


# ─── المفتاح ──────────────────────────────────────────────────────────────────

def test_strategy_switch_and_readiness(env):
    assert tb.strategy() == "talaria" and tb.active()
    env.config["strategy"] = "legacy"
    tb._cfg_cache["ts"] = 0.0
    assert tb.strategy() == "legacy" and not tb.active()
    env.config.pop("strategy")
    tb._cfg_cache["ts"] = 0.0
    assert tb.strategy() == "legacy"             # المفتاح غير موجود = الاستراتيجية القديمة
    env.ready = False
    assert tb._ready() is False


def test_a_failed_config_read_never_flips_the_strategy(env, monkeypatch):
    clock = {"t": 10_000.0}
    monkeypatch.setattr(tb.time, "time", lambda: clock["t"])
    monkeypatch.setattr(main, "is_market_open", lambda: True)
    legacy_ran = []
    monkeypatch.setattr(main, "get_vix", lambda: legacy_ran.append("vix") or 18.0)
    monkeypatch.setattr(main, "analyze", lambda *a, **k: legacy_ran.append("analyze"))

    # قبل أول قراءة ناجحة: لا هذه ولا تلك
    env.config_ok = False
    assert tb.strategy() == "unknown" and not tb.active() and main.scan() is None and legacy_ran == []
    assert "لم تُقرأ بعد" in tb.strategy_name()
    # القراءة تُعاد بعد 20 ثانية لا بعد دقيقتين
    env.config_ok = True
    clock["t"] += 19
    assert tb.strategy() == "unknown"
    clock["t"] += 2
    assert tb.strategy() == "talaria" and tb.active()
    # انقطاع عابر والاستراتيجية تالاريا: تبقى تالاريا، والمسح القديم لا يتحرك
    env.config_ok = False
    clock["t"] += 500
    assert tb.strategy() == "talaria" and tb.active() and main.scan() is None and legacy_ran == []
    # قيمة لا نعرفها (خطأ إملائي): لا إشارات من أي جهة
    env.config_ok = True
    env.config["strategy"] = "talria"
    clock["t"] += 500
    assert not tb.active() and main.scan() is None and legacy_ran == [] and "لا إشارات" in tb.strategy_name()


def test_legacy_scan_runs_only_when_the_key_says_legacy(env, monkeypatch):
    monkeypatch.setattr(main, "is_market_open", lambda: True)
    env.config["strategy"] = "legacy"
    env.config["bot_paused"] = "1"                # أول ما يفعله المسح القديم بعد الحارس: زر الإيقاف
    tb._cfg_cache["ts"] = 0.0
    reached = []
    monkeypatch.setattr(db, "get_config", lambda k, d="": (reached.append(k), env.config.get(k, d))[1])
    assert main.scan() is None and "bot_paused" in reached   # تجاوز حارس الاستراتيجية ووصل إلى منطق القديم


def test_legacy_scan_stops_while_talaria_is_live(env, monkeypatch):
    monkeypatch.setattr(main, "is_market_open", lambda: True)
    called = []
    monkeypatch.setattr(main, "analyze", lambda *a, **k: called.append(a))
    monkeypatch.setattr(main, "get_vix", lambda: called.append("vix") or 18.0)
    assert main.scan() is None and called == []
    assert tb.is_talaria({"entry_type": "TLR 3.1"}) and not tb.is_talaria({"entry_type": "OB Retest"})


def test_symbols_from_config_and_disabled_assets(env, monkeypatch, tmp_path):
    monkeypatch.setattr(config, "WATCHLIST", ["QQQ", "SPY", "TSLA"])
    env.config["disabled_assets"] = "spy"
    assert tb.symbols() == ["QQQ", "TSLA"]
    wl = tmp_path / "watchlist.json"                       # ملف القائمة بجانب الكود يسبق config (كما في main)
    wl.write_text('["spy", "amd", "meta"]', encoding="utf-8")
    monkeypatch.setattr(tb, "WATCHLIST_FILE", str(wl))
    assert tb.symbols() == ["AMD", "META"]
    env.config["talaria_symbols"] = "qqq, nvda"           # والمفتاح الصريح يسبق الاثنين
    assert tb.symbols() == ["QQQ", "NVDA"]


def test_telegram_commands_under_talaria(env, monkeypatch):
    import telegram_commands as tc
    out, called = [], []
    monkeypatch.setattr(tc, "_reply", lambda token, chat_id, text: out.append(text))
    tc._cmd_scan("t", 1, scan_callback=lambda: called.append(1))
    assert "الفحص تلقائي" in out[-1] and called == []
    tc._cmd_status("t", 1)
    assert "الاستراتيجية: تالاريا" in out[-1] and "الرموز: 1" in out[-1] and "لا حالات اليوم" in out[-1]
    tc._cmd_talaria("t", 1)
    assert out[-1] == "🧭 تالاريا: لا بيانات بعد."
    tc._cmd_help("t", 1)
    assert tc.COMMANDS["/talaria"] is tc._cmd_talaria and "/talaria" in out[-1]
    env.config["strategy"] = "legacy"                      # الرجوع: الأوامر القديمة كما كانت
    tb._cfg_cache["ts"] = 0.0
    tc._cmd_scan("t", 1, scan_callback=None)
    assert "بدأ الفحص الفوري" in out[-1]


# ─── التقارير ─────────────────────────────────────────────────────────────────

def _sig(setup, status, pnl, sym="TSLA", conf="high"):
    return {"entry_type": f"TLR {setup}", "status": status, "option_pnl_pct": pnl, "symbol": sym,
            "confidence": conf, "created_at": "2026-09-10T14:00:00Z"}


def test_report_tables(env):
    sigs = [_sig("4.1", "hit_t1", 40.0), _sig("4.1", "stopped", -30.0), _sig("4.1", "manual_exit", -10.0, conf="medium"),
            _sig("3.1", "hit_t1", 25.0, sym="QQQ"), _sig("S3", "open", None), {"entry_type": "OB Retest", "status": "stopped"}]
    table = tr.setup_table([s for s in sigs if tr.is_talaria(s)])
    assert table[0] == "4.1 كسر OR: 3 | 🎯1 🛑1 ⏱1 | عقد +0.0%/صفقة · رابحة 1/3"
    assert table[1] == "3.1 كسر IB: 1 | 🎯1 🛑0 ⏱0 | عقد +25.0%/صفقة · رابحة 1/1"
    events = [{"state": "shadow", "reason": "against_bias"}, {"state": "shadow", "reason": "against_bias"},
              {"state": "shadow", "reason": "stale"}, {"state": "sent"}]
    assert tr.shadow_line(events) == "🔇 لم تُرسل: 3 (عكس الاتجاه 2 · البوت كان متوقفاً 1)"
    block = tr.daily_block(sigs, TODAY, events)
    assert "تالاريا — 5 إشارة · 4 حالة ظهرت" in block and "🔇 لم تُرسل: 3" in block
    assert tr.daily_block([{"entry_type": "OB Retest"}], TODAY, []) == ""
    settled = [
        {"settled": True, "u_status": "hit_t1", "t2_after_t1": True, "ext_after_t1_u": 0.6},
        {"settled": True, "u_status": "hit_t1", "t2_after_t1": False, "ext_after_t1_u": 0.2},
        {"settled": True, "u_status": "stopped", "t1_after_stop": True, "adv_after_stop_u": 0.3},
        {"settled": False, "u_status": None},
    ]
    ext = tr.extension_lines(settled)
    assert ext[0] == "📏 بعد الهدف (2): بلغ الهدف الثاني 1 (50%) · التمدد الوسيط 0.40× الصندوق"
    assert ext[1] == "📏 بعد الوقف (1): رجع وبلغ الهدف 1 (100%) = وقف مبكر · كمّل ضدها وسيطاً 0.30×"
    wi = tr.whatif_lines(
        [{"signal_id": 1, "entry_option_price": 1.0, "opt_at_t2": 2.0, "opt_at_eod": 1.5},
         {"signal_id": 2, "entry_option_price": 2.0, "opt_at_t1_after_stop": 2.5, "opt_at_eod": 1.0},
         {"signal_id": 3, "entry_option_price": 1.0, "opt_at_t2": 9.0}],          # بلا ربح فعلي مسجَّل: تُستبعد
        [{"id": 1, "option_pnl_pct": 40.0}, {"id": 2, "option_pnl_pct": -50.0}, {"id": 3, "option_pnl_pct": None}])
    assert wi == ["💭 لو بقيت للهدف الثاني (1): العقد +100% بدل +40%",
                  "💭 وقف ثم رجع السعر للهدف (1): العقد +25% بدل -50%",
                  "💭 لو تُركت لآخر الجلسة (2): العقد +0% بدل -5%"]


def test_review_text_reads_signals_and_events(env):
    assert tr.review_text() == "🧭 تالاريا: لا بيانات بعد."
    env.today["TSLA"] = frame(OR_UP + BREAK_UP)
    env.prices["TSLA"] = 102.85
    run_scan(env, f"{TODAY} 09:50:25")
    env.prices["TSLA"], env.quote = 103.55, 1.80
    tb._monitor(et(f"{TODAY} 09:53:00"))
    env.today["TSLA"] = frame(OR_UP + BREAK_UP + [[102.8, 103.6, 102.7, 103.5]] + [[103.5, 103.8, 103.2, 103.6]] * 73)
    tb._settle(et(f"{TODAY} 16:02:10"))
    text = tr.review_text()
    assert "مراجعة تالاريا" in text and "الإشارات: 1 · محسومة 1" in text
    assert "المتوسط +50.0%/صفقة" in text and "4.1 كسر OR: 1 | 🎯1" in text
    assert "على السهم" in text and "تأخير الرسالة: وسيط 25 ث" in text
    # دخول 102.80 وخروج عند الهدف 103.50 = 0.70 من مدى يوم معتاد 10.0 → +7.0%
    assert "4.1 كسر OR: 1 | هدف قبل الوقف 100% | النتيجة +7.0% من مدى اليوم" in text


# ─── المخطط ───────────────────────────────────────────────────────────────────

def test_every_field_the_bot_writes_is_a_column(env, monkeypatch):
    """سيناريو يمر بكل مسار كتابة، ثم يقارن ما كُتب بأعمدة الهجرة 003 وبأعمدة signals المعروفة."""
    import inspect
    import pathlib
    import re

    sql = (pathlib.Path(tb.__file__).parent / "migrations" / "003_talaria.sql").read_text(encoding="utf-8")
    body = sql.split("create table if not exists public.talaria_events (", 1)[1].split("\n);", 1)[0]
    cols = set(re.findall(r"^  ([a-z][a-z_0-9]*)\s", body, flags=re.M))
    assert len(cols) == 77

    syms = ("TSLA", "NVDA", "AAPL")
    monkeypatch.setattr(config, "WATCHLIST", list(syms))
    env.today["TSLA"] = frame(OR_UP + BREAK_UP)
    env.today["NVDA"] = frame(OR_UP + BREAK_UP)
    env.today["AAPL"] = frame(OR_UP + [[102.1, 102.2, 101.0, 101.2]])           # عكس الاتجاه → صامتة
    env.prices.update(TSLA=102.85, NVDA=102.85, AAPL=101.2)
    run_scan(env, f"{TODAY} 09:50:25", syms=syms)
    assert sorted(e["state"] for e in env.events.values()) == ["sent", "sent", "shadow"]

    env.prices.update(TSLA=103.55, NVDA=102.0)                                    # TSLA تبلغ الهدف الأول
    tb._monitor(et(f"{TODAY} 09:53:00"))
    env.today["NVDA"] = frame(OR_UP + BREAK_UP + [[102.8, 102.9, 101.4, 101.6]])  # NVDA تُغلق داخل الصندوق → وقف
    tb._judge_open_from_bars(et(f"{TODAY} 09:55:25"), tb._fetch(list(syms), tb.TODAY_PERIOD))
    assert sorted(s["status"] for s in env.signals.values()) == ["hit_t1", "stopped"]
    env.today["TSLA"] = frame(OR_UP + BREAK_UP + [[102.8, 103.6, 102.7, 103.5], [103.5, 105.2, 103.4, 105.1]]
                              + [[105.1, 105.2, 104.8, 105.0]] * 72)              # يكمل إلى الهدف الثاني
    env.today["NVDA"] = frame(OR_UP + BREAK_UP + [[102.8, 102.9, 101.4, 101.6], [101.6, 103.7, 101.5, 103.6]]
                              + [[103.6, 103.7, 103.4, 103.5]] * 72)              # يرجع إلى الهدف بعد الوقف
    env.today["AAPL"] = frame(OR_UP + [[102.1, 102.2, 101.0, 101.2]] + [[101.2, 101.4, 101.0, 101.3]] * 74)
    tb._post_exit(et(f"{TODAY} 15:45:25"), tb._fetch(list(syms), tb.TODAY_PERIOD))
    env.insert_event({"symbol": "AAPL", "session_date": TODAY, "setup": "3.1", "direction": "put", "state": "new",
                      "trigger_ts": "2026-09-10T14:35:00Z", "detected_at": "2026-09-10T14:35:25Z",
                      "entry_ref": 101.0, "stop_kind": "close", "stop_level": 101.5, "stop_tf": 5,
                      "hard_stop": 102.5, "t1": 100.7, "t2": 100.5, "unit": 1.0})
    assert tb._settle(et(f"{TODAY} 16:02:10")) == 4

    by = {e["symbol"] + e["setup"]: e for e in env.events.values()}
    assert by["TSLA4.1"]["opt_at_t2"] and by["NVDA4.1"]["opt_at_t1_after_stop"] and by["TSLA4.1"]["opt_at_eod"]
    assert by["NVDA4.1"]["t1_after_stop"] is True and by["TSLA4.1"]["t2_after_t1"] is True
    assert by["AAPL3.1"]["reason"] == "stale"
    assert env.written - cols == set()
    assert {"signal_id", "reason", "lag_sec", "drift_u", "is_scalp", "vix", "opt_at_t2", "t2_seen_at",
            "opt_at_t1_after_stop", "t1_after_stop_seen_at", "opt_at_eod", "settled", "u_status",
            "ext_after_t1_u", "adv_after_stop_u", "eod_r", "hard_touch", "reach"} <= env.written   # غطّى كل مسار

    known = set(re.findall(r'"([a-z_0-9]+)"\s*:', inspect.getsource(db.save_signal)))
    known |= {"entry_time", "entry_fill_price", "entry_option_price"}             # db.mark_entry_filled
    assert env.signal_fields - known == set()


def test_open_talaria_trades_are_managed_to_the_end_after_switching_back(env, monkeypatch):
    sid = _sent_trade(env)
    env.config["strategy"] = "legacy"             # الرجوع: update bot_config set value='legacy'
    tb._cfg_cache["ts"] = 0.0
    assert not tb.active()
    monkeypatch.setattr(tb, "_now_et", lambda: et(f"{TODAY} 10:00:25"))
    # حالة جديدة تظهر بعد الرجوع: لا تُسجَّل ولا تُرسل
    env.today["TSLA"] = frame(OR_UP + BREAK_UP + [[102.8, 102.9, 102.7, 102.8]] * 2)
    env.prices["TSLA"] = 103.55
    tb._drain()
    s = env.signals[sid]
    assert (s["status"], s["exit_reason"]) == ("hit_t1", "t1") and len(env.events) == 1
    assert "الهدف الأول" in env.sent[-1]
    queries = env.event_queries
    tb._drain()                                   # لا صفقات مفتوحة: فحص خفيف ثم سكون 5 دقائق
    tb._drain()
    assert env.event_queries - queries == 1 and tb._drain_at > 0
    env.ready = False                             # الجدول غير موجود أصلًا: لا شيء
    tb._ready_cache.update(ts=0.0, ok=False)
    tb._drain_at = 0.0
    tb._drain()
    assert env.event_queries - queries == 1


# ─── مرجع رسالة الإشارة (البطاقة 006: تفاعلات المالك) ───────────────────────────

def test_signal_message_ref_is_recorded_after_send_and_save(env):
    env.today["TSLA"] = frame(OR_UP + BREAK_UP)
    env.prices["TSLA"] = 102.85
    run_scan(env, f"{TODAY} 09:50:25")

    (sig,) = env.signals.values()
    (ev,) = env.events.values()
    (ref,) = env.refs
    assert ref == {"chat_id": -1001, "message_id": 1, "tg_date": "2026-09-10T13:50:25Z",
                   "signal_id": sig["id"], "event_id": ev["id"], "symbol": "TSLA", "setup": "4.1"}


def test_ref_failure_changes_nothing_in_the_signal(env, monkeypatch):
    def boom(payload):
        raise RuntimeError("tg_signal_messages غير موجود")
    monkeypatch.setattr(db, "tg_record_signal_message", boom)
    env.today["TSLA"] = frame(OR_UP + BREAK_UP)
    env.prices["TSLA"] = 102.85
    run_scan(env, f"{TODAY} 09:50:25")

    assert len(env.sent) == 1
    (sig,) = env.signals.values()
    (ev,) = env.events.values()
    assert ev["state"] == "sent" and ev["signal_id"] == sig["id"] and ev["reason"] is None


def test_no_ref_from_telegram_records_nothing(env, monkeypatch):
    monkeypatch.setattr(tb, "send_with_id", lambda text, token, chat: (env.sent.append(text), (True, None))[1])
    env.today["TSLA"] = frame(OR_UP + BREAK_UP)
    env.prices["TSLA"] = 102.85
    run_scan(env, f"{TODAY} 09:50:25")

    assert len(env.sent) == 1 and len(env.signals) == 1 and env.refs == []


# ─── اسم شمعة الزناد في الرسالة (بدايتها–نهايتها كما في TradingView) ─────────────

@pytest.mark.parametrize("setup,close,span", [
    ("4.1", "09:50", "09:45–09:50 ET"),
    ("3.1", "11:15", "11:10–11:15 ET"),
    ("TRAP", "10:35", "10:30–10:35 ET"),
    ("S2", "10:30", "10:15–10:30 ET"),     # قاضي مستويات الأمس إغلاق 15m
    ("S3", "11:00", "10:45–11:00 ET"),
])
def test_bar_span_names_the_trigger_bar_by_start_and_end(setup, close, span):
    e = T.Event("X", 1, et(f"{TODAY} {close}:00"), 1.0, 1.0, setup=setup)
    assert tb._bar_span(e) == span


# ─── الصناديق من SIP (PR-B) ────────────────────────────────────────────────────
# OR على IEX = 101.5–102.5. SIP أعرض (كل البورصات): قمة أول شمعة 103.0.
OR_UP_SIP_WIDE = [[102.0, 103.0, 101.5, 102.2], [102.2, 102.4, 101.8, 102.0], [102.0, 102.3, 101.7, 102.1]]
OR_UP_SIP_SAME = [[102.0, 102.6, 101.5, 102.2], [102.2, 102.4, 101.8, 102.0], [102.0, 102.3, 101.7, 102.1]]
INSIDE = [[102.1, 102.4, 101.9, 102.2], [102.2, 102.4, 101.9, 102.3], [102.3, 102.4, 102.0, 102.3]]
BREAK_1005 = [[102.3, 102.9, 102.2, 102.8]]            # شمعة 10:00–10:05: إغلاق 102.8


def test_sip_box_drops_a_break_that_only_iex_sees(env, capsys):
    env.today["TSLA"] = frame(OR_UP + INSIDE + BREAK_1005)
    env.sip["TSLA"] = frame(OR_UP_SIP_WIDE + INSIDE + BREAK_1005)
    env.prices["TSLA"] = 102.85
    run_scan(env, f"{TODAY} 10:05:25")
    assert env.sent == [] and not any(e["setup"] == "4.1" for e in env.events.values())
    out = capsys.readouterr().out
    assert "IEX وحده: TSLA 4.1 call" in out and "2026-09-10T14:05:00Z" in out
    run_scan(env, f"{TODAY} 10:05:45")                   # نفس الحدّ: SIP ما ينجلب مرة ثانية، والسطر ما يتكرر
    assert capsys.readouterr().out.count("IEX وحده") == 0


def test_sip_box_keeps_a_real_break_and_logs_both_feeds(env):
    env.today["TSLA"] = frame(OR_UP + INSIDE + BREAK_1005)
    env.sip["TSLA"] = frame(OR_UP_SIP_SAME + INSIDE + BREAK_1005)
    env.sip_hist["TSLA"] = history(lo=94.0, hi=106.0)
    env.prices["TSLA"] = 102.85
    run_scan(env, f"{TODAY} 10:05:25")
    (msg,) = env.sent
    assert "الدخول: 102.80 (شمعة 10:00–10:05 ET)" in msg
    (ev,) = env.events.values()
    n = ev["notes"]
    assert (ev["state"], ev["setup"], ev["direction"]) == ("sent", "4.1", "call")
    assert (n["box"], n["box_feed"], n["trigger_feed"], n["sip_delay_min"]) == ("or", "sip", "iex", 16)
    assert n["feeds"] == {"or": "sip", "ib": None, "y": "sip"}
    assert n["levels"]["or"] == [102.6, 101.5] and n["levels_iex"]["or"] == [102.5, 101.5]
    assert n["levels"]["y"] == [106.0, 94.0] and n["levels_iex"]["y"] == [105.0, 95.0]
    assert n["iex_only_same"] is True and n["iex_only_time"] == "2026-09-10T14:05:00Z"
    assert ev["y_high"] == 106.0                              # مستويات الأمس من SIP


def test_young_box_stays_on_iex(env):
    env.today["TSLA"] = frame(OR_UP + BREAK_UP)
    env.sip["TSLA"] = frame(OR_UP_SIP_WIDE + BREAK_UP)        # SIP موجود لكن الصندوق عمره أقل من 16 دقيقة
    env.prices["TSLA"] = 102.85
    run_scan(env, f"{TODAY} 09:50:25")
    (ev,) = env.events.values()
    assert ev["state"] == "sent" and ev["notes"]["box_feed"] == "iex" and ev["notes"]["levels"]["or"] == [102.5, 101.5]


def test_sip_failure_falls_back_to_iex(env):
    env.today["TSLA"] = frame(OR_UP + BREAK_UP)
    env.prices["TSLA"] = 102.85
    run_scan(env, f"{TODAY} 09:50:25")
    (ev,) = env.events.values()
    n = ev["notes"]
    assert ev["state"] == "sent" and (n["box_feed"], n["feeds"]["y"], n["iex_only_same"]) == ("iex", "iex", True)
    assert tb._hist_feed["TSLA"] == "iex"


def test_break_revealed_late_by_sip_is_shadow_sip_late(env):
    iex_0945 = [[102.1, 102.45, 102.0, 102.4]]                  # IEX: داخل الصندوق
    sip_0945 = [[102.1, 102.8, 102.0, 102.7]]                   # SIP: إغلاق فوق 102.5 = كسر من 09:50
    rest = [[102.4, 102.45, 102.1, 102.3], [102.3, 102.45, 102.1, 102.3],
            [102.3, 102.45, 102.1, 102.35], [102.35, 102.45, 102.1, 102.3]]
    env.today["TSLA"] = frame(OR_UP + iex_0945 + rest)
    env.sip["TSLA"] = frame(OR_UP + sip_0945 + rest)
    env.prices["TSLA"] = 102.3
    run_scan(env, f"{TODAY} 10:10:25")
    (ev,) = [e for e in env.events.values() if e["setup"] == "4.1"]
    assert (ev["state"], ev["reason"], ev["trigger_ts"]) == ("shadow", "sip_late", "2026-09-10T13:50:00Z")
    assert ev["notes"]["trigger_feed"] == "sip" and env.sent == []


def _utc(t):
    """alpaca-py يحوّل الوقت إلى UTC بدون منطقة — نرجّعه بمنطقة."""
    t = pd.Timestamp(t)
    return t.tz_localize("UTC") if t.tz is None else t.tz_convert("UTC")


def test_get_bars_sip_reads_delayed_sip_and_drops_the_partial_bar(monkeypatch):
    seen = {}

    class Client:
        def get_stock_bars(self, req):
            seen["req"] = req
            end = _utc(req.end)
            t0 = end.floor("5min")
            idx = pd.MultiIndex.from_tuples([("SPY", t0 - pd.Timedelta(minutes=10)),
                                             ("SPY", t0 - pd.Timedelta(minutes=5)),
                                             ("SPY", t0)],                        # تبدأ قبل النهاية وما اكتملت
                                            names=["symbol", "timestamp"])
            df = pd.DataFrame({"open": [1.0, 2, 3], "high": [1.5, 2.5, 3.5], "low": [0.5, 1.5, 2.5],
                               "close": [1.2, 2.2, 3.2], "volume": [10, 20, 30]}, index=idx)
            return type("Bars", (), {"df": df})()

    monkeypatch.setattr(config, "ALPACA_API_KEY", "k")
    monkeypatch.setattr(config, "ALPACA_SECRET_KEY", "s")
    monkeypatch.setattr(dc, "_get_alpaca", lambda: Client())
    before = pd.Timestamp.now(tz="UTC")
    out = dc.get_bars_sip(["SPY"], "5m", "1d")
    req = seen["req"]
    assert str(getattr(req.feed, "value", req.feed)) == "sip"
    assert _utc(req.end) <= before - pd.Timedelta(minutes=15)
    df = out["SPY"]
    assert list(df["Close"]) == [1.2, 2.2] and df.attrs["source"] == "alpaca_sip"
    assert str(df.index.tz) == "America/New_York"


def test_get_bars_sip_without_keys_or_on_error_returns_nothing(monkeypatch):
    monkeypatch.setattr(config, "ALPACA_API_KEY", "")
    assert dc.get_bars_sip(["SPY"]) == {}
    monkeypatch.setattr(config, "ALPACA_API_KEY", "k")
    monkeypatch.setattr(config, "ALPACA_SECRET_KEY", "s")

    def boom():
        raise RuntimeError("subscription does not permit querying recent SIP data")

    monkeypatch.setattr(dc, "_get_alpaca", boom)
    assert dc.get_bars_sip(["SPY"]) == {}
