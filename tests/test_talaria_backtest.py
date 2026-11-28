"""قياس تالاريا على التاريخ — على شموع الاختبار المرجعية (لا شبكة)."""
import gzip
import json
import os

import pandas as pd
import pytest

import config
import talaria as T
import talaria_backtest as B

FIX = os.path.join(os.path.dirname(__file__), "fixtures")


def _bars(name="talaria_ref_stock.json.gz"):
    with gzip.open(os.path.join(FIX, name), "rt", encoding="utf-8") as f:
        doc = json.load(f)
    idx = pd.to_datetime([b[0] for b in doc["bars"]], unit="ms", utc=True).tz_convert("America/New_York")
    return pd.DataFrame([b[1:5] for b in doc["bars"]], index=idx, columns=["Open", "High", "Low", "Close"])


@pytest.fixture(scope="module")
def rows():
    df = _bars()
    out = []
    for sym in ("QQQ", "SPY", "TSLA"):
        out += B.run_symbol(sym, df)
    B.apply_send_rules(out)
    return out


def test_every_setup_is_scored_once_with_a_consistent_row(rows):
    assert len(rows) > 900
    keys = [(r["symbol"], r["date"], r["setup"], r["direction"]) for r in rows]
    assert len(keys) == len(set(keys))                       # حالة واحدة لكل (رمز، جلسة، حالة، اتجاه)
    assert {r["setup"] for r in rows} == set(T.SETUPS)
    assert {r["status"] for r in rows} <= {"hit_t1", "stopped", "time_exit", "no_room"}
    for r in rows:
        d = 1 if r["direction"] == "call" else -1
        room = (r["t1"] - r["entry"]) * d
        if r["status"] == "no_room":
            assert room < T.MIN_ROOM * r["reach"] + 1e-6 and r["exit_price"] is None and r["size"] == "" and not r["sent"]
            assert r["t1_any"] or room > 0                    # أغلقت خلف الهدف = لُمس بالتعريف
            continue
        assert room >= T.MIN_ROOM * r["reach"] - 1e-6 and room > 0 and (r["entry"] - r["risk_ref"]) * d > 0
        assert r["exit_price"] is not None and r["move_pct"] is not None
        if r["status"] == "hit_t1":
            assert r["exit_price"] == r["t1"] and r["move_pct"] > 0 and r["t1_any"]
        if r["exit_reason"] in ("price_stop", "hard_stop"):
            assert r["hard_touch"] and r["exit_price"] == r["risk_ref"] and r["r"] == pytest.approx(-1.0)
        if not r["hard_touch"]:
            assert r["setup"] in T.NO_TOUCH_STOP and r["exit_reason"] in ("t1", "close_stop", "eod")
        if r["sent"]:
            assert r["size"] in ("full", "half") and r["reason"] == "" and r["qualified"]


def test_send_rules_one_open_trade_per_symbol_and_per_correlated_group(rows, monkeypatch):
    sent = [r for r in rows if r["sent"]]
    assert 100 < len(sent) < len(rows)
    by = {}
    for r in sent:
        by.setdefault((r["symbol"], r["date"]), []).append(r)
    for day_rows in by.values():
        day_rows.sort(key=lambda r: r["_t"])
        for a, b in zip(day_rows, day_rows[1:]):
            assert b["_t"] >= a["_exit"]                     # لا صفقتان مفتوحتان على الرمز
    # QQQ و SPY هنا الشموع نفسها: الثاني محجوب ما دام الأول مفتوحًا
    assert ["QQQ", "SPY"] in [list(g) for g in config.CORRELATED_GROUPS]
    spy_sent = {(r["date"], r["_t"]) for r in sent if r["symbol"] == "SPY"}
    for r in sent:
        if r["symbol"] == "QQQ":
            assert not any(d == r["date"] and r["_t"] <= t < r["_exit"] for d, t in spy_sent)
    assert sum(1 for r in rows if r["reason"] == "correlated") > 50
    assert sum(1 for r in rows if r["reason"] == "open_signal") > 0
    # الرمز غير المرتبط لا يتأثر بغيره
    tsla = [(r["date"], r["time"], r["setup"]) for r in sent if r["symbol"] == "TSLA"]
    qqq = [(r["date"], r["time"], r["setup"]) for r in sent if r["symbol"] == "QQQ"]
    assert tsla == qqq


def _frame(rows, day, start="09:30"):
    idx = pd.date_range(f"{day} {start}", periods=len(rows), freq="5min", tz="America/New_York")
    return pd.DataFrame(rows, index=idx, columns=["Open", "High", "Low", "Close"])


def test_entries_after_the_cutoff_are_not_sent():
    # ست جلسات 95–105 خضراء، ثم يوم يفتح 102.0: كسر IB ▲ عند 10:35، وبعد 15:00 فخ الجهة الثانية (حالة مؤهلة)
    parts = [_frame([[95.1, 105, 95.05, 96.1], [96.1, 104, 95, 103.9], [103.9, 104.95, 102.9, 104.9]], day)
             for day in ("2026-09-01", "2026-09-02", "2026-09-03", "2026-09-04", "2026-09-08", "2026-09-09")]
    box = [[102.0, 102.5, 101.5, 102.2], [102.2, 102.4, 101.8, 102.0], [102.0, 102.3, 101.7, 102.1]]
    quiet = [[102.0, 102.4, 101.8, 102.1]] * 9
    drift = [[102.7, 103.0, 102.6, 102.7]] * 54
    today = box + quiet + [[102.1, 102.9, 102.0, 102.7]] + drift + [[102.7, 102.9, 101.4, 101.8]] + [[101.8, 102.0, 101.7, 101.9]] * 10
    got = B.run_symbol("TSLA", pd.concat(parts + [_frame(today, "2026-09-10")]))
    B.apply_send_rules(got)
    by = {r["setup"]: r for r in got}
    assert (by["TRAP"]["time"], by["TRAP"]["size"], by["TRAP"]["reason"], by["TRAP"]["sent"]) == ("15:10", "", "after_cutoff", False)
    assert by["TRAP"]["status"] in B.TRADED and by["TRAP"]["qualified"]      # تُقاس ولا تُرسل
    assert by["4.1"]["sent"] and (by["3.1"]["sent"], by["3.1"]["reason"]) == (False, "open_signal")


def test_summary_has_every_section_and_handles_empty_groups(rows):
    text = B.summary(rows, ["QQQ", "SPY", "TSLA", "AMD"], "iex")       # AMD بلا صفوف
    for head in ("## ١ · ما كان سيرسله البوت", "## ٢ · مؤشرات مقابل أسهم", "## ٣ · الحجم", "## ٤ · هل ينفع شرط الاتجاه؟",
                 "## ٥ · مقارنة بأرقام الدورة", "## ٦ · ما لم يُرسل وسببه", "## ملاحظات القراءة"):
        assert head in text
    assert "| AMD | 0 | — |" in text and "لمس T1 70–77%" in text and "IEX" in text
    assert "السوق الموحّد" in B.summary(rows, ["QQQ"], "sip")
    assert "| **المجموع** | 0 |" in B.summary([], ["QQQ"], "iex")


def test_csv_columns_are_plain_values(rows, tmp_path):
    out = tmp_path / "rows.csv"
    pd.DataFrame([{k: v for k, v in r.items() if not k.startswith("_")} for r in rows]).to_csv(out, index=False)
    back = pd.read_csv(out)
    assert len(back) == len(rows) and "sent" in back.columns and not any(c.startswith("_") for c in back.columns)
