#!/usr/bin/env python3
"""
قياس تالاريا على التاريخ — يشغّل الحالات الست على شموع 5m السابقة لكل رمز بالمحرك نفسه الذي
يستخدمه البوت (talaria.py)، ويحكم كل حالة على السهم: هدف أول قبل الوقف؟ كم كمّل بعد الهدف؟
ماذا جرى بعد الوقف؟ ثم يقارن نسب اللمس بأرقام الدورة.

هذا قياس على **السهم** لا على العقد: يجيب «هل المنهج ينتقل إلى هذا الرمز؟». ربح العقد لا يُعرف
إلا من التشغيل الحي (option_pnl_pct).

التشغيل (من مجلد المشروع، بمفاتيح Alpaca في .env):
    python3 talaria_backtest.py                              # سنة، قائمة البوت، مصدر IEX
    python3 talaria_backtest.py --days 730 --symbols QQQ,SPY,TSLA
    python3 talaria_backtest.py --feed sip                   # السوق الموحّد (أقرب لشارت TradingView)
المخرجات: analysis/talaria_backtest.md (الملخص) و analysis/talaria_backtest_rows.csv (كل حالة في صف).

المصدر الافتراضي Alpaca IEX — نفس ما يراه البوت الحي (بورصة واحدة، نحو 2.5% من حجم السوق، فذيولها
أقصر أحيانًا من السوق الموحّد). --feed sip يقرأ السوق كله (متاح في الخطة المجانية لما هو أقدم من
15 دقيقة): قارن الناتجين لتعرف كم يغيّر المصدر في الحالات المبنية على الذيل (4.2 · الفخ · S3).
بلا مفاتيح: yfinance (آخر 60 يومًا فقط).
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import sys
from statistics import mean, median
from typing import Dict, List

import pandas as pd
import pytz

import config
import talaria as T

ET = pytz.timezone("America/New_York")
INDEXES = ("QQQ", "SPY")
NAMES = {"4.1": "كسر OR", "4.2": "كسر OR كاذب", "3.1": "كسر IB", "TRAP": "فخ IB", "S2": "S2 ضيّق", "S3": "S3 عريض"}
TRADED = ("hit_t1", "stopped", "time_exit")
ENTRY_CUTOFF_MIN = 15 * 60          # كما في talaria_bot: لا دخول بعد 15:00 (ونصف الجلسة: قبل نهايتها بساعة)
REASONS = {
    "against_bias": "عكس اتجاه اليوم", "against_compass": "عكس البوصلة", "late": "كسر IB بعد 12:00",
    "not_narrow": "الأمس ليس ضيّقًا", "not_wide": "الأمس ليس عريضًا", "no_context": "لا مسطرة بعد",
    "no_room": "الشمعة أكلت المسافة إلى الهدف الأول", "after_cutoff": "بعد آخر وقت للدخول",
    "open_signal": "صفقة مفتوحة على الرمز", "correlated": "رمز مرتبط له صفقة مفتوحة",
}


# ─── البيانات ─────────────────────────────────────────────────────────────────

def fetch(symbol: str, days: int, feed: str = "iex") -> pd.DataFrame:
    """شموع 5m لآخر days يومًا — Alpaca على دفعات شهرية، وإلا yfinance."""
    if config.ALPACA_API_KEY and config.ALPACA_SECRET_KEY:
        try:
            from alpaca.data.historical import StockHistoricalDataClient
            from alpaca.data.requests import StockBarsRequest
            from alpaca.data.timeframe import TimeFrame, TimeFrameUnit
            extra = {}
            try:
                from alpaca.data.enums import Adjustment
                extra["adjustment"] = Adjustment.SPLIT          # تجزئة سهم داخل الفترة لا تصنع فجوة وهمية ولا تشوّه المسطرة
            except Exception:
                pass
            client = StockHistoricalDataClient(config.ALPACA_API_KEY, config.ALPACA_SECRET_KEY)
            end = dt.datetime.now(pytz.UTC) - dt.timedelta(minutes=20)      # الخطة المجانية: SIP أقدم من 15 دقيقة
            start = end - dt.timedelta(days=days)
            parts, cur = [], start
            while cur < end:
                nxt = min(cur + dt.timedelta(days=30), end)
                req = StockBarsRequest(symbol_or_symbols=symbol, timeframe=TimeFrame(5, TimeFrameUnit.Minute),
                                       start=cur, end=nxt, feed=feed, **extra)
                df = client.get_stock_bars(req).df
                if df is not None and not df.empty:
                    if isinstance(df.index, pd.MultiIndex):
                        df = df.xs(symbol, level="symbol")
                    parts.append(df)
                cur = nxt
            if parts:
                df = pd.concat(parts)
                df = df[~df.index.duplicated(keep="last")].sort_index()
                if df.index.tz is None:
                    df.index = df.index.tz_localize("UTC")
                df.index = df.index.tz_convert(ET)
                df = df.rename(columns={"open": "Open", "high": "High", "low": "Low", "close": "Close"})
                return df[["Open", "High", "Low", "Close"]].copy()
        except Exception as e:
            print(f"  [alpaca] {symbol}: {e}", file=sys.stderr)
    try:
        import yfinance as yf
        df = yf.Ticker(symbol).history(period=f"{min(days, 59)}d", interval="5m", auto_adjust=True)
        return df[["Open", "High", "Low", "Close"]] if not df.empty else df
    except Exception as e:
        print(f"  [yfinance] {symbol}: {e}", file=sys.stderr)
        return pd.DataFrame()


# ─── الحكم ────────────────────────────────────────────────────────────────────

def _r(x, nd: int = 4):
    return None if x is None else round(float(x), nd)


def run_symbol(symbol: str, df: pd.DataFrame) -> List[dict]:
    """كل حالة من الحالات الست في تاريخ الرمز، مع نتيجتها على السهم (قبل قواعد الإرسال)."""
    rows: List[dict] = []
    prev: List[T.SessionSummary] = []
    for day, bars in T.split_sessions(df):
        scan = T.scan_day(day, bars, prev)
        prev.append(T.summarize(day, bars))
        ctx = scan.ctx
        if ctx is None or not ctx.has_y:
            continue
        cutoff = min(ENTRY_CUTOFF_MIN, T.session_end_min(day) - 60)
        for e in T.tradeable(scan):
            p = e.plan
            res = T.evaluate(p, e.time, bars, day=day)
            if res["status"] == "no_data":
                continue
            size, reason = e.size or "", e.reason
            if size and e.time.hour * 60 + e.time.minute > cutoff:
                size, reason = "", "after_cutoff"
            move = None
            if res["exit_price"] is not None and ctx.avg > 0:
                move = (res["exit_price"] - p.entry) * e.direction / ctx.avg * 100
            rows.append({
                "symbol": symbol, "date": day.isoformat(), "time": e.time.strftime("%H:%M"), "setup": e.setup,
                "label": e.label, "direction": "call" if e.direction > 0 else "put",
                "size": size, "reason": reason, "qualified": e.reason in ("", "no_room"), "sent": False,
                "day_type": ctx.day_type, "bias": ctx.bias, "rr": _r(ctx.rr, 3), "gr": _r(ctx.gr, 3),
                "or_r": _r(scan.or_ratio, 3), "ib_r": _r(scan.ib_ratio, 3), "avg_range": _r(ctx.avg),
                "entry": _r(p.entry), "stop_kind": p.stop_kind, "stop_level": _r(p.stop_level),
                "risk_ref": _r(p.hard_stop), "hard_touch": p.hard_touch, "t1": _r(p.t1), "t2": _r(p.t2),
                "unit": _r(p.unit), "reach": _r(p.reach),
                "status": res["status"], "exit_reason": res["exit_reason"], "exit_price": _r(res["exit_price"]),
                "exit_time": res["exit_time"].strftime("%H:%M") if res["exit_time"] is not None else None,
                "minutes_to_exit": res["minutes_to_exit"], "move_pct": _r(move, 3), "r": _r(res["r_real"]),
                "mfe_u": _r(res["mfe_u"]), "mae_u": _r(res["mae_u"]),
                "t1_any": res["t1_any"], "t2_any": res["t2_any"], "risk_ref_touched": res["hard_any"],
                "t2_after_t1": res["t2_after_t1"], "ext_after_t1_u": _r(res["ext_after_t1_u"]),
                "t1_after_stop": res["t1_after_stop"], "adv_after_stop_u": _r(res["adv_after_stop_u"]),
                "fav_after_stop_u": _r(res["fav_after_stop_u"]), "eod_r": _r(res["eod_r"]),
                "_t": e.time, "_exit": res["exit_time"],
            })
    return rows


def apply_send_rules(rows: List[dict]) -> None:
    """
    يطبّق قواعد الإرسال الحية بالترتيب الزمني عبر كل الرموز: صفقة واحدة مفتوحة لكل رمز، وصفقة واحدة
    لكل مجموعة ارتباط (config.CORRELATED_GROUPS) ما دامت مفتوحة. يضع sent=True لما كان سيُرسل،
    ولما حُجب يكتب السبب. (حد الخسارة اليومي وسقف تكلفة العقد لا يُحاكيان.)
    """
    group = {s: i for i, g in enumerate(config.CORRELATED_GROUPS) for s in g}
    by_day: Dict[str, List[dict]] = {}
    for r in rows:
        by_day.setdefault(r["date"], []).append(r)
    for day_rows in by_day.values():
        open_until: Dict[str, pd.Timestamp] = {}
        order = sorted(day_rows, key=lambda r: (r["_t"], 0 if r["size"] == "full" else 1, r["symbol"]))
        for r in order:
            if not r["size"] or r["status"] not in TRADED:
                continue
            t, sym = r["_t"], r["symbol"]
            if sym in open_until and open_until[sym] > t:
                r["size"], r["reason"] = "", "open_signal"
                continue
            g = group.get(sym)
            if g is not None and any(group.get(o) == g and o != sym and until > t for o, until in open_until.items()):
                r["size"], r["reason"] = "", "correlated"
                continue
            r["sent"] = True
            open_until[sym] = r["_exit"] if r["_exit"] is not None else t


# ─── الملخص ───────────────────────────────────────────────────────────────────

def _p(n: int, d: int) -> str:
    return f"{n / d * 100:.0f}%" if d else "—"


TRADE_HEAD = ("| | العدد | هدف قبل الوقف | وقف | خروج زمني | متوسط النتيجة | بعد الهدف: بلغ T2 | بعد الهدف: التمدد الوسيط "
              "| بعد الوقف: رجع للهدف |\n|---|---|---|---|---|---|---|---|---|")


def _trade_line(name: str, rows: List[dict]) -> str:
    rows = [r for r in rows if r["status"] in TRADED]
    n = len(rows)
    if not n:
        return f"| {name} | 0 | — | — | — | — | — | — | — |"
    t1 = [r for r in rows if r["status"] == "hit_t1"]
    st = [r for r in rows if r["status"] == "stopped"]
    te = [r for r in rows if r["status"] == "time_exit"]
    mv = [r["move_pct"] for r in rows if r["move_pct"] is not None]
    ext = [r["ext_after_t1_u"] for r in t1 if r["ext_after_t1_u"] is not None]
    return (f"| {name} | {n} | {_p(len(t1), n)} | {_p(len(st), n)} | {_p(len(te), n)} "
            f"| {(f'{mean(mv):+.1f}%' if mv else '—')} | {_p(sum(1 for r in t1 if r['t2_after_t1']), len(t1))} "
            f"| {(f'{median(ext):.2f}×' if ext else '—')} | {_p(sum(1 for r in st if r['t1_after_stop']), len(st))} |")


TOUCH_HEAD = "| | العدد | لمس T1 | لمس T2 | مرجع المخاطرة لم يُلمس |\n|---|---|---|---|---|"


def _touch_line(name: str, rows: List[dict]) -> str:
    n = len(rows)
    if not n:
        return f"| {name} | 0 | — | — | — |"
    return (f"| {name} | {n} | {_p(sum(1 for r in rows if r['t1_any']), n)} | {_p(sum(1 for r in rows if r['t2_any']), n)} "
            f"| {_p(sum(1 for r in rows if not r['risk_ref_touched']), n)} |")


def _course(setup: str) -> str:
    ref = T.COURSE_REF.get(setup)
    if not ref:
        return "لا رقم لمس مقاس في الدورة لهذه الحالة."
    parts = []
    for key, label in (("t1_any", "لمس T1"), ("t2_any", "لمس T2"), ("far_side_holds", "الجهة الثانية تصمد")):
        if key in ref:
            a, b = ref[key]
            parts.append(f"{label} {a}%" if a == b else f"{label} {a}–{b}%")
    return "أرقام الدورة (GC / NQ): " + " · ".join(parts) + "."


def summary(rows: List[dict], symbols: List[str], feed: str = "iex") -> str:
    sent = [r for r in rows if r["sent"]]
    tradable = [r for r in rows if r["status"] in TRADED]
    sessions = len({r["date"] for r in rows})
    per_day = len(sent) / sessions if sessions else 0.0
    first = min((r["date"] for r in rows), default="—")
    last = max((r["date"] for r in rows), default="—")
    src = "Alpaca IEX (ما يراه البوت الحي)" if feed == "iex" else f"Alpaca {feed.upper()} (السوق الموحّد)"
    out = [
        "# قياس تالاريا على التاريخ",
        "",
        f"الرموز: {', '.join(symbols)} · من {first} إلى {last} ({sessions} جلسة) · المصدر: {src}، شموع 5 دقائق.",
        "",
        f"ظهرت **{len(rows)}** حالة من الحالات الست. بقواعد البوت كان سيُرسل منها **{len(sent)}** — "
        f"نحو **{per_day:.1f}** إشارة في الجلسة.",
        "",
        "القياس على **السهم** لا على العقد، وبسياسة القياس نفسها: خروج كامل عند الهدف الأول، الوقف كما يضعه "
        "المنهج (إغلاق عائد، أو خلف الذيل، ودرع الجهة الثانية للـ IB)، وخروج زمني قبل الإغلاق بربع ساعة. "
        "«متوسط النتيجة» = حركة السهم من الدخول إلى الخروج كنسبة من مدى اليوم المعتاد (متوسط 14 جلسة) — "
        "مقياس واحد لكل الرموز والحالات. موجب = المنهج يكسب على السهم قبل أي تكلفة.",
        "",
        "## ١ · ما كان سيرسله البوت — لكل حالة",
        "",
        TRADE_HEAD,
    ]
    for s in T.SETUPS:
        out.append(_trade_line(f"{s} {NAMES[s]}", [r for r in sent if r["setup"] == s]))
    out.append(_trade_line("**المجموع**", sent))
    out += ["", "## ٢ · مؤشرات مقابل أسهم، ثم لكل رمز", "", TRADE_HEAD,
            _trade_line("QQQ / SPY", [r for r in sent if r["symbol"] in INDEXES]),
            _trade_line("الأسهم", [r for r in sent if r["symbol"] not in INDEXES])]
    for sym in symbols:
        out.append(_trade_line(sym, [r for r in sent if r["symbol"] == sym]))
    out += ["", "## ٣ · الحجم: كامل مقابل نصف", "", TRADE_HEAD,
            _trade_line("كامل", [r for r in sent if r["size"] == "full"]),
            _trade_line("نصف", [r for r in sent if r["size"] == "half"])]
    box = ("4.1", "4.2", "3.1", "TRAP")
    boxed = [r for r in tradable if r["setup"] in box and r["reason"] != "late"]
    out += ["", "## ٤ · هل ينفع شرط الاتجاه؟", "",
            "كل حالات الصناديق التي ظهرت (قبل حجب الصفقة المفتوحة والارتباط)، مقسومة على موقعها من اتجاه اليوم.", "",
            TRADE_HEAD,
            _trade_line("مع الاتجاه", [r for r in boxed if r["bias"] != 0 and r["reason"] != "against_bias"]),
            _trade_line("يوم بلا اتجاه", [r for r in boxed if r["bias"] == 0]),
            _trade_line("عكس الاتجاه (لا يُرسل)", [r for r in boxed if r["reason"] == "against_bias"])]
    for s in ("4.2", "TRAP"):
        out.append(_trade_line(f"— منها {s} عكس الاتجاه", [r for r in boxed if r["setup"] == s
                                                             and r["reason"] == "against_bias"]))
    out += ["", "## ٥ · مقارنة بأرقام الدورة — نسب اللمس", "",
            "اللمس في أي وقت بعد الزناد حتى نهاية الجلسة، لكل حالة استوفت شروطها (ومنها ما أكلت شمعة زناده "
            "المسافة إلى الهدف الأول فلم تُتداول). هذا ما تقيسه أرقام الدورة.", ""]
    for s in T.SETUPS:
        grp = [r for r in rows if r["setup"] == s and r["qualified"]]
        out += [f"### {s} {NAMES[s]}", "", _course(s), "", TOUCH_HEAD,
                _touch_line("QQQ / SPY", [r for r in grp if r["symbol"] in INDEXES]),
                _touch_line("الأسهم", [r for r in grp if r["symbol"] not in INDEXES]), ""]
    counts: Dict[str, int] = {}
    for r in rows:
        if not r["sent"]:
            key = r["reason"] or "—"
            counts[key] = counts.get(key, 0) + 1
    out += ["## ٦ · ما لم يُرسل وسببه", "", "| السبب | العدد |", "|---|---|"]
    out += [f"| {REASONS.get(k, k)} | {v} |" for k, v in sorted(counts.items(), key=lambda x: -x[1])]
    out += ["", "## ملاحظات القراءة", "",
            "- خانة فيها أقل من 30 حالة لا يُبنى عليها حكم؛ والدورة نفسها تطلب 100 صفقة فأكثر لكل إعداد.",
            "- لا تكاليف ولا انزلاق ولا تآكل زمني هنا: هذه نتيجة السهم. ربح العقد يُقاس من التشغيل الحي فقط.",
            "- الدخول هنا بسعر إغلاق شمعة الزناد. البوت الحي يدخل بعدها بنحو نصف دقيقة، بسعر قد يختلف.",
            "- حد الخسارة اليومي وسقف تكلفة العقد لا يُحاكيان هنا.",
            ("- شموع IEX تحمل تداولات بورصة واحدة (نحو 2.5% من الحجم)، فذيولها أقصر أحيانًا من شارت "
             "TradingView. شغّل `--feed sip` وقارن: الفرق يظهر في الحالات المبنية على الذيل (4.2 · الفخ · S3)."
             if feed == "iex" else
             "- هذا المصدر السوق الموحّد. البوت الحي يقرأ IEX وحدها، فقد يرى ذيولًا أقصر ويفوته بعض ما هنا."),
            "- أرقام الدورة مقاسة على الذهب وناسداك (عقود). اختلافها هنا ليس خطأ في أحدهما: هو جواب السؤال."]
    return "\n".join(out) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description="قياس تالاريا على التاريخ")
    ap.add_argument("--days", type=int, default=365, help="عدد الأيام للخلف (Alpaca: منذ 2016)")
    ap.add_argument("--symbols", type=str, default=",".join(config.WATCHLIST))
    ap.add_argument("--feed", type=str, default="iex", choices=("iex", "sip"))
    ap.add_argument("--out", type=str, default=os.path.join(os.path.dirname(os.path.abspath(__file__)), "analysis"))
    args = ap.parse_args()
    symbols = [s.strip().upper() for s in args.symbols.split(",") if s.strip()]
    os.makedirs(args.out, exist_ok=True)
    rows: List[dict] = []
    for sym in symbols:
        df = fetch(sym, args.days, args.feed)
        sessions = len(T.split_sessions(df)) if len(df) else 0
        got = run_symbol(sym, df) if sessions else []
        rows += got
        print(f"{sym:<6} جلسات {sessions:>4} · حالات {len(got):>5}")
    if not rows:
        print("لا بيانات — تحقق من مفاتيح Alpaca في .env", file=sys.stderr)
        return 1
    apply_send_rules(rows)
    suffix = "" if args.feed == "iex" else f"_{args.feed}"
    csv_path = os.path.join(args.out, f"talaria_backtest_rows{suffix}.csv")
    md_path = os.path.join(args.out, f"talaria_backtest{suffix}.md")
    pd.DataFrame([{k: v for k, v in r.items() if not k.startswith("_")} for r in rows]).to_csv(csv_path, index=False)
    text = summary(rows, symbols, args.feed)
    with open(md_path, "w", encoding="utf-8") as f:
        f.write(text)
    print("\n" + text)
    print(f"كُتب: {md_path}\n      {csv_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
