"""
تقارير تالاريا — نص فقط (Telegram): جدول لكل حالة من الحالات الست، ما لم يُرسل وسببه،
والتمدد بعد الهدف وبعد الوقف، ومراجعة كاملة عند الطلب (/talaria).

مصدران:
  • signals (entry_type يبدأ بـ 'TLR ') — النتيجة بالمال: ربح العقد الفعلي option_pnl_pct.
  • talaria_events — النتيجة على السهم لكل حالة، المرسَل منها والصامت (بعد التسوية).
المقياس الرئيسي ربح العقد. نتيجة السهم تفسّره: هل الخلل في المنهج أم في العقد.
"""

from __future__ import annotations

import datetime as dt
from statistics import mean, median
from typing import Dict, List, Optional

import db

PREFIX   = "TLR "
ORDER    = ("4.1", "4.2", "3.1", "TRAP", "S2", "S3")
SHORT    = {"4.1": "كسر OR", "4.2": "كسر OR كاذب", "3.1": "كسر IB", "TRAP": "فخ IB", "S2": "S2 ضيّق", "S3": "S3 عريض"}
DECIDED  = ("hit_t1", "hit_t2", "stopped", "manual_exit")
INDEXES  = ("QQQ", "SPY")
REASONS  = {
    "against_bias": "عكس الاتجاه", "late": "بعد الظهر", "not_narrow": "الأمس ليس ضيّقاً",
    "no_room": "لا مسافة للهدف", "drift": "السعر هرب قبل الإرسال",
    "against_compass": "عكس البوصلة", "not_wide": "الأمس ليس عريضاً", "no_context": "لا مسطرة",
    "stale": "البوت كان متوقفاً", "after_cutoff": "بعد آخر وقت", "paused": "موقوف يدوياً",
    "loss_limit": "حد الخسارة", "correlated": "رمز مرتبط", "open_signal": "صفقة مفتوحة",
    "target_passed": "تجاوز الهدف", "stop_passed": "تجاوز الوقف", "contract_cost": "عقد غالٍ",
    "no_price": "لا سعر", "send_failed": "فشل الإرسال",
}
# ⏱ في الجداول = خروج بلا هدف ولا وقف: الخروج الزمني قبل نهاية الجلسة، أو خروج يدوي من الواجهة.


def is_talaria(sig: dict) -> bool:
    return str(sig.get("entry_type") or "").startswith(PREFIX)


def setup_of(sig: dict) -> str:
    return str(sig.get("entry_type") or "")[len(PREFIX):]


def _pnl(sig: dict) -> Optional[float]:
    v = sig.get("option_pnl_pct")
    try:
        return None if v is None else float(v)
    except Exception:
        return None


def _pct(n: int, d: int) -> str:
    return f"{round(n / d * 100)}%" if d else "—"


def _stats(sigs: List[dict]) -> dict:
    decided = [s for s in sigs if s.get("status") in DECIDED]
    pnls = [p for p in (_pnl(s) for s in decided) if p is not None]
    return {
        "n": len(sigs), "decided": len(decided), "open": sum(1 for s in sigs if s.get("status") == "open"),
        "t1": sum(1 for s in decided if s.get("status") in ("hit_t1", "hit_t2")),
        "stop": sum(1 for s in decided if s.get("status") == "stopped"),
        "eod": sum(1 for s in decided if s.get("status") == "manual_exit"),
        "pnl_n": len(pnls), "pnl_sum": round(sum(pnls), 1) if pnls else 0.0,
        "pnl_avg": round(mean(pnls), 1) if pnls else None,
        "pnl_wins": sum(1 for p in pnls if p > 0),
    }


def _row(name: str, st: dict) -> str:
    money = (f"عقد {st['pnl_avg']:+.1f}%/صفقة · رابحة {st['pnl_wins']}/{st['pnl_n']}"
             if st["pnl_n"] else "عقد —")
    return f"{name}: {st['decided']} | 🎯{st['t1']} 🛑{st['stop']} ⏱{st['eod']} | {money}"


def setup_table(sigs: List[dict]) -> List[str]:
    """سطر لكل حالة: المحسومة · هدف/وقف/خروج زمني · متوسط ربح العقد وعدد الرابحة."""
    lines = []
    for setup in ORDER:
        group = [s for s in sigs if setup_of(s) == setup]
        if group:
            lines.append(_row(f"{setup} {SHORT[setup]}", _stats(group)))
    return lines


def shadow_line(events: List[dict]) -> str:
    shadow = [e for e in events if e.get("state") == "shadow"]
    if not shadow:
        return ""
    counts: Dict[str, int] = {}
    for e in shadow:
        r = e.get("reason") or "—"
        counts[r] = counts.get(r, 0) + 1
    parts = [f"{REASONS.get(r, r)} {n}" for r, n in sorted(counts.items(), key=lambda x: -x[1])]
    return f"🔇 لم تُرسل: {len(shadow)} ({' · '.join(parts)})"


def extension_lines(events: List[dict]) -> List[str]:
    """بعد الهدف: كم كمّل السعر. بعد الوقف: هل رجع وبلغ الهدف (وقف مبكر) أم كمّل ضدها."""
    done = [e for e in events if e.get("settled")]
    t1 = [e for e in done if e.get("u_status") == "hit_t1"]
    st = [e for e in done if e.get("u_status") == "stopped"]
    lines = []
    if t1:
        ext = [float(e["ext_after_t1_u"]) for e in t1 if e.get("ext_after_t1_u") is not None]
        t2 = sum(1 for e in t1 if e.get("t2_after_t1"))
        lines.append(f"📏 بعد الهدف ({len(t1)}): بلغ الهدف الثاني {t2} ({_pct(t2, len(t1))})"
                     + (f" · التمدد الوسيط {median(ext):.2f}× الصندوق" if ext else ""))
    if st:
        back = sum(1 for e in st if e.get("t1_after_stop"))
        adv = [float(e["adv_after_stop_u"]) for e in st if e.get("adv_after_stop_u") is not None]
        lines.append(f"📏 بعد الوقف ({len(st)}): رجع وبلغ الهدف {back} ({_pct(back, len(st))}) = وقف مبكر"
                     + (f" · كمّل ضدها وسيطاً {median(adv):.2f}×" if adv else ""))
    return lines


def whatif_lines(events: List[dict], sigs: List[dict]) -> List[str]:
    """
    العقد «ماذا لو» — من أسعار التُقطت حيّة بعد الخروج (عند أول حدّ 5 دقائق بعد بلوغ المستوى):
    لو بقيت الصفقة للهدف الثاني · لو لم يُخرجها الوقف ورجع السعر للهدف · لو تُركت لآخر الجلسة.
    كل سطر يقارن الصفقات نفسها: ما كان سيتحقق مقابل ما تحقق فعلاً.
    """
    real: Dict[int, float] = {}
    for s in sigs:
        p = _pnl(s)
        if s.get("id") is not None and p is not None:
            real[int(s["id"])] = p

    def pairs(key: str) -> List[tuple]:
        out = []
        for e in events:
            sid, entry, q = e.get("signal_id"), e.get("entry_option_price"), e.get(key)
            if sid is None or not entry or q is None or int(sid) not in real:
                continue
            out.append((real[int(sid)], (float(q) - float(entry)) / float(entry) * 100))
        return out

    lines = []
    for key, text in (("opt_at_t2", "لو بقيت للهدف الثاني"),
                      ("opt_at_t1_after_stop", "وقف ثم رجع السعر للهدف"),
                      ("opt_at_eod", "لو تُركت لآخر الجلسة")):
        ps = pairs(key)
        if ps:
            lines.append(f"💭 {text} ({len(ps)}): العقد {mean(x[1] for x in ps):+.0f}% بدل {mean(x[0] for x in ps):+.0f}%")
    return lines


def _move(e: dict) -> Optional[float]:
    """نتيجة الحالة على السهم: من الدخول إلى الخروج كنسبة من مدى اليوم المعتاد (متوسط 14 جلسة)."""
    try:
        avg = float(e["avg_range"])
        d = 1 if e.get("direction") == "call" else -1
        return (float(e["u_exit_price"]) - float(e["entry_ref"])) * d / avg * 100 if avg > 0 else None
    except Exception:
        return None


def _underlying_row(name: str, evs: List[dict]) -> str:
    n = len(evs)
    won = sum(1 for e in evs if e.get("u_status") == "hit_t1")
    mv = [m for m in (_move(e) for e in evs) if m is not None]
    tail = f" | النتيجة {mean(mv):+.1f}% من مدى اليوم" if mv else ""
    return f"{name}: {n} | هدف قبل الوقف {_pct(won, n)}{tail}"


def daily_block(today_signals: List[dict], today: str, events: Optional[List[dict]] = None) -> str:
    """يُلحق بملخص اليوم: جدول الحالات + ما لم يُرسل."""
    sigs = [s for s in today_signals if is_talaria(s)]
    if events is None:
        try:
            events = db.talaria_get_events(session_date=today)
        except Exception:
            events = []
    if not sigs and not events:
        return ""
    lines = [f"{'─'*30}", f"🧭 تالاريا — {len(sigs)} إشارة · {len(events)} حالة ظهرت"]
    lines += setup_table(sigs)
    sh = shadow_line(events)
    if sh:
        lines.append(sh)
    return "\n".join(lines)


def _load(days: Optional[int]) -> tuple:
    sigs = [s for s in db.get_all_signals(limit=1000) if is_talaria(s)]
    since = (dt.date.today() - dt.timedelta(days=days or 400)).isoformat()
    events = db.talaria_get_events(since_date=since, limit=5000)
    if days:
        cutoff = (dt.datetime.utcnow() - dt.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%S")
        sigs = [s for s in sigs if str(s.get("created_at", ""))[:19] >= cutoff]
    return sigs, events


def review_text(days: Optional[int] = None) -> str:
    """المراجعة الكاملة (لكل الفترة، أو لآخر days يوماً): المال، ثم السهم، ثم ما بعد الخروج."""
    try:
        sigs, events = _load(days)
    except Exception as e:
        return f"تعذّر تحميل بيانات تالاريا: {e}"
    if not sigs and not events:
        return "🧭 تالاريا: لا بيانات بعد."
    tot = _stats(sigs)
    span = f"آخر {days} يوماً" if days else "كل الفترة"
    lines = [f"🧭 مراجعة تالاريا — {span}", "─" * 30,
             f"الإشارات: {tot['n']} · محسومة {tot['decided']} · مفتوحة {tot['open']}"]
    if tot["pnl_n"]:
        lines.append(f"💵 العقد: المجموع {tot['pnl_sum']:+.0f}% · المتوسط {tot['pnl_avg']:+.1f}%/صفقة"
                     f" · رابحة {tot['pnl_wins']}/{tot['pnl_n']} ({_pct(tot['pnl_wins'], tot['pnl_n'])})")
    table = setup_table(sigs)
    if table:
        lines += ["", "— لكل حالة —"] + table
    full = [s for s in sigs if s.get("confidence") == "high"]
    half = [s for s in sigs if s.get("confidence") != "high"]
    idx = [s for s in sigs if s.get("symbol") in INDEXES]
    stk = [s for s in sigs if s.get("symbol") not in INDEXES]
    if sigs:
        lines += ["", "— الحجم والرمز —", _row("حجم كامل", _stats(full)), _row("نصف الحجم", _stats(half)),
                  _row("QQQ / SPY", _stats(idx)), _row("الأسهم", _stats(stk))]

    done = [e for e in events if e.get("settled") and e.get("u_status") in ("hit_t1", "stopped", "time_exit")]
    if done:
        lines += ["", f"— على السهم (كل ما ظهر: {len(done)} حالة، مرسلة وصامتة) —",
                  "النتيجة = حركة السهم من الدخول للخروج ÷ متوسط مدى 14 جلسة"]
        for setup in ORDER:
            g = [e for e in done if e.get("setup") == setup]
            if g:
                lines.append(_underlying_row(f"{setup} {SHORT[setup]}", g))
        sent = [e for e in done if e.get("state") == "sent"]
        against = [e for e in done if e.get("reason") in ("against_bias", "against_compass")]
        if sent or against:
            lines += ["", "— هل نفع شرط الاتجاه؟ —"]
            if sent:
                lines.append(_underlying_row("المرسلة", sent))
            if against:
                lines.append(_underlying_row("عكس الاتجاه (صامتة)", against))
        ext = extension_lines(done)
        if ext:
            lines += [""] + ext
    wi = whatif_lines(events, sigs)
    if wi:
        lines += [""] + wi
    lags = [int(e["lag_sec"]) for e in events if e.get("state") == "sent" and e.get("lag_sec") is not None]
    drift = [float(e["drift_u"]) for e in events if e.get("state") == "sent" and e.get("drift_u") is not None]
    if lags:
        lines += ["", f"⏱ تأخير الرسالة: وسيط {median(lags):.0f} ث"
                  + (f" · السعر تحرّك قبلها {median(drift):+.2f}× الصندوق وسيطاً" if drift else "")]
    sh = shadow_line(events)
    if sh:
        lines += ["", sh]
    return "\n".join(lines)


def weekly_block(days: int = 7) -> str:
    """يُلحق بالتقرير الأسبوعي."""
    try:
        sigs, events = _load(days)
    except Exception:
        return ""
    if not sigs and not events:
        return ""
    return review_text(days)
