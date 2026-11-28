"""
إعادة تشغيل جلسات كاملة عبر الحلقة الحية (_tick) شمعةً بشمعة على الشموع المرجعية، ثم مقارنة ما
سجّله البوت بما يراه المحرك على اليوم كاملاً:
  • لا إعادة رسم: الحالة تُكتشف عند إغلاق شمعتها بالخطة نفسها التي تظهر بعد اكتمال اليوم.
  • كل حالة تنتهي مرسلة أو صامتة، وكل صفقة تُغلق قبل نهاية الجلسة، ولا صفقتان معاً على الرمز.
  • نتيجة الصفقة الحية (هدف · وقف · خروج زمني) تطابق حكم التسوية من الشموع.
"""
import gzip
import json
import os

import pandas as pd
import pytest

import data_client as dc
import talaria as T
import talaria_bot as tb
from test_talaria_bot import env  # noqa: F401  (القاعدة الوهمية ومحاكاة المصادر)

FIX = os.path.join(os.path.dirname(__file__), "fixtures")
LIVE = {"hit_t1": "hit_t1", "stopped": "stopped", "manual_exit": "time_exit"}


def _sessions(name):
    with gzip.open(os.path.join(FIX, name), "rt", encoding="utf-8") as f:
        doc = json.load(f)
    idx = pd.to_datetime([b[0] for b in doc["bars"]], unit="ms", utc=True).tz_convert("America/New_York")
    df = pd.DataFrame([b[1:5] for b in doc["bars"]], index=idx, columns=["Open", "High", "Low", "Close"])
    return T.split_sessions(df)


def _utc(ts):
    return ts.tz_convert("UTC").strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.mark.parametrize("name,first,count", [("talaria_ref_stock.json.gz", 20, 14), ("talaria_ref_stock2.json.gz", 30, 10)])
def test_live_loop_matches_the_engine_bar_by_bar(env, monkeypatch, name, first, count):  # noqa: F811
    sessions = _sessions(name)
    state = {"hist": pd.DataFrame(), "today": pd.DataFrame()}

    def get_bars(sym, interval="5m", period="2d"):
        if interval == "1m":
            return pd.DataFrame()
        if period == tb.HISTORY_PERIOD:
            return state["hist"]
        return pd.concat([state["hist"].tail(78), state["today"]])

    monkeypatch.setattr(dc, "get_bars", get_bars)
    monkeypatch.setattr(dc, "get_bars_batch", lambda syms, i="5m", p="1d": {s: get_bars(s, i, p) for s in syms})

    def tick(ts, price):
        env.clock = _utc(ts)
        env.prices["TSLA"] = price
        tb._tick(ts)

    seen_sent = seen_shadow = 0
    outcomes = set()
    for n in range(first, first + count):
        day, bars = sessions[n]
        state["hist"] = pd.concat([b for _, b in sessions[n - 18:n]])
        state["today"] = bars.iloc[:0]
        before_events, before_signals = set(env.events), set(env.signals)
        tick(bars.index[0] - pd.Timedelta(minutes=10), float(bars["Open"].iloc[0]))        # قبل الافتتاح: المسطرة
        for k in range(len(bars)):
            start = bars.index[k]
            o, h, l, c = (float(bars[col].iloc[k]) for col in ("Open", "High", "Low", "Close"))
            # داخل الشمعة: الطرف المعاكس للصفقة المفتوحة أولاً ثم الموافق (ترتيب الحكم المتحفّظ نفسه)
            open_sig = next((s for s in env.signals.values() if s["status"] == "open"), None)
            call = open_sig is None or open_sig["direction"] == "call"
            tick(start + pd.Timedelta(minutes=1), l if call else h)
            tick(start + pd.Timedelta(minutes=2), h if call else l)
            state["today"] = bars.iloc[:k + 1]
            tick(start + pd.Timedelta(minutes=5, seconds=25), c)                             # حدّ الخمس دقائق
        end = bars.index[-1] + pd.Timedelta(minutes=5)
        env.clock = _utc(end + pd.Timedelta(minutes=2))
        tb._settle(end + pd.Timedelta(minutes=2, seconds=10))

        events = [e for i, e in env.events.items() if i not in before_events]
        signals = {i: s for i, s in env.signals.items() if i not in before_signals}
        scan = T.scan_day(day, bars, [T.summarize(d, b) for d, b in sessions[n - 18:n]])
        want = {(e.setup, e.direction): e for e in T.tradeable(scan)}

        # ١ · لا إعادة رسم: ما سُجّل حياً = ما يراه المحرك على اليوم كاملاً، بالتوقيت والخطة نفسيهما
        got = {(e["setup"], 1 if e["direction"] == "call" else -1): e for e in events}
        assert set(got) == set(want), (day, sorted(set(got) ^ set(want)))
        for key, ev in got.items():
            e = want[key]
            assert ev["trigger_ts"] == _utc(e.time) and ev["label"] == e.label and ev["size"] == e.size
            assert (ev["entry_ref"], ev["t1"], ev["t2"]) == (round(e.plan.entry, 4), round(e.plan.t1, 4), round(e.plan.t2, 4))
            assert ev["hard_stop"] == round(e.plan.hard_stop, 4) and ev["hard_touch"] == e.plan.hard_touch
        # ٢ · كل حالة حُسمت، وكل ما سُوّي يطابق الحكم المباشر من الشموع
        assert all(e["state"] in ("sent", "shadow") and e["settled"] for e in events), day
        for key, ev in got.items():
            res = T.evaluate(want[key].plan, want[key].time, bars, day=day)
            assert ev["u_status"] == res["status"] and ev["u_exit_reason"] == res["exit_reason"], (day, key)
        # ٣ · الصامتة سببها سبب المحرك، أو مانع تشغيل معروف
        for ev in events:
            if ev["state"] == "shadow":
                assert ev["reason"] in ("against_bias", "late", "not_narrow", "against_compass", "not_wide", "no_room",
                                        "after_cutoff", "open_signal", "loss_limit"), (day, ev["reason"])
        # ٤ · الصفقات: كلها أُغلقت في يومها، واحدة في كل لحظة، ونتيجتها الحية = حكم الشموع
        sent = sorted((e for e in events if e["state"] == "sent"), key=lambda e: e["trigger_ts"])
        assert len(sent) == len(signals) and all(s["status"] in LIVE for s in signals.values()), day
        for a, b in zip(sent, sent[1:]):
            assert signals[a["signal_id"]]["outcome_time"] <= b["trigger_ts"], day
        for ev in sent:
            sig = signals[ev["signal_id"]]
            assert sig["entry_price"] == round(ev["entry_ref"], 2)                 # الدخول بإغلاق شمعة الزناد
            assert LIVE[sig["status"]] == ev["u_status"], (day, ev["setup"], sig["status"], ev["u_status"])
            assert sig["exit_reason"] == ev["u_exit_reason"], (day, ev["setup"])
            outcomes.add(sig["exit_reason"])
        seen_sent += len(sent)
        seen_shadow += len(events) - len(sent)

    assert seen_sent >= 10 and seen_shadow >= 10 and {"t1", "close_stop"} <= outcomes
