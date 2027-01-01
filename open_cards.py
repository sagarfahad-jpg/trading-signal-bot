"""
بطاقات الافتتاح (PR-C) — معلومات فقط في نفس قروب الإشارات. لا تغيّر كشف الحالات ولا قواعد الإرسال
ولا الخروج ولا قاعدة البيانات: تقرأ البيانات وتحسب قراءة المحرك نفسه (talaria.day_context) وترسل نص.

أيام جلسات بورصة نيويورك فقط (talaria.is_session_day) — العطلة بلا بطاقات:
  09:10 ET  تجهيز: الجلسات المكتملة من SIP (مستويات الأمس + مسطرة 14 جلسة)، وفي أول جلسة من الأسبوع
            قاعدة الأسبوع (الأسبوع الماضي + متوسط نطاق 14 أسبوعًا) من SIP جلسة عادية.
  09:13 ET  الأخبار منذ إغلاق الجلسة السابقة (Alpaca) + تقييم Claude (نداء واحد، مهلة 20 ث).
  09:15 ET  بطاقة «تقدير قبل الافتتاح»: خبر اليوم الكبير، ولكل رمز (مرتّب بحجم الحركة قبل الافتتاح):
            الحركة · داخل/خارج نطاق الأمس · الفجوة × المسطرة وصنف المحرك · ماذا يقول المنهج · سطر
            الأسبوع (أول جلسة من الأسبوع فقط) · حتى عنوانين بتقييمهما.
            السعر: آخر صفقة IEX إن كان عمرها أقل من 10 دقائق، وإلا آخر شمعة SIP المتأخرة — ومكتوب أيهما.
  09:31 ET  بطاقة الافتتاح: الافتتاح من IEX لحظي (افتتاح شمعة 09:30 دقيقة، وإلا آخر صفقة IEX معلّمة)،
            قراءة المحرك عليه (الوسم نفسه في الإشارات)، تغيّر الصنف عن التقدير، و«على الحد».
  09:52 ET  تصحيح: لما تصير شمعة SIP 09:30 مسموحة (قاعدة الـ 16 دقيقة)، تُعاد القراءة على افتتاح SIP.
            رسالة قصيرة بالرموز اللي تغيّرت بس (قديم → جديد). ما تغيّر شي → لا رسالة. السجل للحالتين.

كل نداء شبكة في مسار البطاقات (أخبار Alpaca، آخر صفقة، الشموع، وقراءة bot_config) له مهلة صلبة NET_TIMEOUT_SEC: alpaca-py
ما تحط مهلة للطلب، فطلب معلّق كان يوقف خيط البطاقات ويأخّر البطاقة أو يفوّتها. بعد المهلة الخطوة تكمل
بدون هالمصدر (نفس مسار فشله). التجهيز اللي ما جاب ولا رمز يُعاد بعد دقيقة.

«على الحد»: القراءة (اليوم أو الأسبوع) عند الافتتاح ± δ × المسطرة تختلف عن القراءة عند الافتتاح.
δ ثابت في config (OPEN_CARDS_DELTA).

سطر الأسبوع = قسم WEEK في مؤشر v1.3 للأسهم وصناديق ETF (هناك من شمعة الأسبوع في TradingView، هنا من
جلسات SIP العادية): قمة الأسبوع الماضي وقاعه وإغلاقه، افتتاح هذا الأسبوع، ومتوسط نطاق 14 أسبوعًا حتى
الأسبوع الماضي. الجمعة = آخر جلسة من الأسبوع الماضي. لا نسب من الدرس أو تلميحات المؤشر.
العلامات حسب ما انفحص في المختبر: في أسابيع S1 و S2 أهدافها (GAP-50 و FRI-C، والحافة المكسورة في S2)
«ما تجذب السعر (#25)» — البطاقة 010 ساقطة، والمستويات تبقى معروضة كمعلومة. البوصلة (▲PWH / ▼PWL)
«ما انفحص» في كل أسبوع، وأسابيع S3 و S4 «ما انفحص» مثل ما هي.
سطر المنهج اليومي للفجوة الصغيرة (OUT_FILL): T1 و T2 «ما تجذب السعر (#26)» — البطاقة 011 ساقطة، والمستويات
تبقى معروضة كمعلومة. سطور أنواع اليوم الثانية بلا تغيير.

PR-D (news_tiers.py + earnings.py): سطر الأخبار بدرجتين (🔴 كبيرة · 🟡 متوسطة)، أرباح الرموز (Finnhub) بثلاث
مجموعات، «📆 أخبار الأسبوع» تحت العنوان في أول جلسة من الأسبوع، وتنبيه قبل 10 دقايق من الخبر الكبير اللي
ينزل والسوق مفتوح. الأرباح تنسحب وقت التجهيز (09:10) بنفس المهلة الصلبة. NEWS_TIERS=0 → بطاقة PR-C حرف بحرف.
"""

from __future__ import annotations

import csv
import datetime as dt
import json
import math
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import pandas as pd
import pytz

import config
import data_client as dc
import news_sentiment as NS
import news_tiers as NT
import talaria as T
from telegram_bot import send

ET     = T.ET
RIYADH = pytz.timezone("Asia/Riyadh")

PREP_MIN      = 9 * 60 + 10
LABEL_MIN     = 9 * 60 + 13
PRE_MIN       = 9 * 60 + 15
PRE_LAST_MIN  = 9 * 60 + 29     # بعدها ما تُرسل بطاقة ما قبل الافتتاح
POST_MIN      = 9 * 60 + 31
POST_LAST_MIN = 9 * 60 + 45
FIX_MIN       = 9 * 60 + 52
FIX_LAST_MIN  = 10 * 60 + 30
POLL_SEC      = 15
NET_TIMEOUT_SEC = 15.0          # مهلة صلبة لكل نداء شبكة (alpaca-py بلا مهلة طلب)

IEX_FRESH_SEC  = 600
HIST_DAYS      = 35             # ~24 جلسة: تكفي مسطرة 14 جلسة
WEEK_HIST_DAYS = 125            # ~17 أسبوعًا: 14 للمتوسط + الأسبوع الماضي + هامش
WEEK_N         = 14             # v1.3 i_wN
W_S1_PCT       = 0.20           # v1.3 i_wS1 (%)
W_GIANT        = 0.35           # v1.3 i_wGiant (× متوسط نطاق الأسبوع)
TAG_UNTESTED   = "ما انفحص"
TAG_TESTED_S12 = "ما تجذب السعر (#25)"   # البطاقة 010 (المختبر، 2026-12-21): أهداف S1/S2 ساقطة
TAG_TESTED_FILL = "ما تجذب السعر (#26)"  # البطاقة 011 (المختبر، 2026-12-21): هدف الفجوة الصغيرة اليومية ساقط
HEADS_PER_SYM  = 2
CTX_PER_SYM    = 8
CTX_SESSIONS   = 5
HEAD_MAX       = 110
MSG_MAX        = 3800           # حد تيليجرام 4096
CAL_FILE       = os.path.join(os.path.dirname(os.path.abspath(__file__)), "big_news.csv")
PRC_EVENTS     = ("FOMC", "NFP", "CPI")   # صفوف PR-C: سطرها يبقى زي ما هو (NEWS_TIERS=0)


def delta() -> float:
    try:
        return float(getattr(config, "OPEN_CARDS_DELTA", 0.0575))
    except Exception:
        return 0.0575


def enabled() -> bool:
    return str(getattr(config, "OPEN_CARDS", "1")).strip().lower() not in ("0", "false", "off", "no")


# ─── التقويم ──────────────────────────────────────────────────────────────────

def load_calendar(path: str = CAL_FILE, legacy: bool = True) -> Tuple[Dict[dt.date, List[dict]], Optional[dt.date]]:
    """big_news.csv: date,event,ref,time_et,source,tier · سطر تعليق valid_through=YYYY-MM-DD.
    legacy=True (سطر PR-C): صفوف FOMC و NFP و CPI بس. legacy=False: كل الصفوف (درجات PR-D)."""
    rows: Dict[dt.date, List[dict]] = {}
    valid: Optional[dt.date] = None
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except Exception as e:
        print(f"  [open_cards] calendar: {e}")
        return rows, None
    for ln in lines:
        m = re.search(r"valid_through=(\d{4}-\d{2}-\d{2})", ln) if ln.startswith("#") else None
        if m:
            valid = dt.date.fromisoformat(m.group(1))
    for r in csv.DictReader([ln for ln in lines if ln.strip() and not ln.startswith("#")]):
        try:
            d = dt.date.fromisoformat(r["date"].strip())
        except Exception:
            continue
        if legacy and (r.get("event") or "").strip() not in PRC_EVENTS:
            continue
        rows.setdefault(d, []).append({k: (v or "").strip() for k, v in r.items() if k is not None})
    return rows, valid


def _riyadh(day: dt.date, hhmm: str) -> str:
    h, m = (int(x) for x in hhmm.split(":"))
    t = ET.localize(dt.datetime.combine(day, dt.time(h, m)))
    return t.astimezone(RIYADH).strftime("%H:%M")


def news_line(day: dt.date, cal: Dict[dt.date, List[dict]], valid: Optional[dt.date]) -> str:
    if valid is None or day > valid:
        return "📅 قائمة الأخبار الكبيرة منتهية — تحتاج تحديث"
    evs = cal.get(day) or []
    if not evs:
        return "📅 لا أخبار كبيرة اليوم"
    parts = []
    for e in evs:
        t = e.get("time_et", "")
        s = f"{e.get('event', '')} {t} ET ({_riyadh(day, t)} الرياض)" if t else e.get("event", "")
        if "strategy" in e.get("ref", ""):
            s += " — اجتماع استراتيجية"
        parts.append(s)
    return "📅 اليوم: " + " · ".join(parts)


# ─── الأيام والأسابيع ─────────────────────────────────────────────────────────

def prev_session(day: dt.date, k: int = 1) -> dt.date:
    """الجلسة رقم k قبل day (1 = الجلسة السابقة)."""
    d, n = day, 0
    while n < k:
        d -= dt.timedelta(days=1)
        if T.is_session_day(d):
            n += 1
    return d


def first_session_of_week(day: dt.date) -> bool:
    """أول جلسة في أسبوعها: الاثنين، أو أول جلسة بعد عطلة في بداية الأسبوع."""
    if not T.is_session_day(day):
        return False
    monday = day - dt.timedelta(days=day.weekday())
    d = monday
    while d < day:
        if T.is_session_day(d):
            return False
        d += dt.timedelta(days=1)
    return True


@dataclass
class WeekBase:
    pwH: float
    pwL: float
    pwC: float
    friH: float
    friL: float
    wAvg: float
    fri: dt.date


@dataclass
class WeekRead:
    shape: int                     # 1 S1 · 2 S2 · 3 S3 · 4 S4 · 0 بلا قراءة (v1.3 wShape)
    wO: float
    gap: float
    gap_pct: float
    gap_r: float
    g50: float
    fill: float                    # FRI-C = إغلاق الأسبوع الماضي
    out: bool
    edge: str                      # FRI-H · FRI-L · ""
    edge_lvl: Optional[float]
    wc: int                        # البوصلة: +1 ▲PWH · −1 ▼PWL · 0
    wc_lvl: Optional[float]
    wr: float

    def sig(self) -> tuple:
        return (self.shape, self.out, self.edge, self.wc)

    @property
    def name(self) -> str:
        return {1: "S1", 2: "S2", 3: "S3", 4: "S4"}.get(self.shape, "—")


def _monday(d: dt.date) -> dt.date:
    return d - dt.timedelta(days=d.weekday())


def week_base(sessions: List[T.SessionSummary], today: dt.date, n: int = WEEK_N) -> Optional[WeekBase]:
    """
    sessions: جلسات عادية مكتملة (الأقدم أولًا). الأسبوع = جلسات الاثنين–الجمعة نفسها (مثل شمعة الأسبوع).
    يحتاج n أسابيع كاملة + الأسبوع الأقدم (قد يكون ناقصًا من بداية الجلب فلا يدخل المتوسط).
    """
    mon = _monday(today)
    weeks: List[List[T.SessionSummary]] = []
    key = None
    for s in sorted((s for s in sessions if s.date < mon), key=lambda s: s.date):
        k = _monday(s.date)
        if k != key:
            weeks.append([])
            key = k
        weeks[-1].append(s)
    if len(weeks) < n + 1:
        return None
    last = weeks[-1]
    if _monday(last[-1].date) != mon - dt.timedelta(days=7):
        return None                                  # الأسبوع الماضي ناقص من البيانات
    ranges = [max(x.high for x in w) - min(x.low for x in w) for w in weeks[-n:]]
    avg = sum(ranges) / n
    if avg <= 0:
        return None
    return WeekBase(pwH=max(x.high for x in last), pwL=min(x.low for x in last), pwC=last[-1].close,
                    friH=last[-1].high, friL=last[-1].low, wAvg=avg, fri=last[-1].date)


def week_read(b: WeekBase, wO: float) -> WeekRead:
    """نفس صيغ v1.3 (wMid · wC · wR · wGap · wGapPct · wGapR · wOut · wShape · wG50)."""
    wmid = (b.pwH + b.pwL) / 2
    wc = 1 if wO > wmid else -1 if wO < wmid else 0
    wr = (b.pwH - b.pwL) / b.wAvg if b.wAvg > 0 else float("nan")
    gap = wO - b.pwC
    gap_pct = abs(gap) / b.pwC * 100 if b.pwC > 0 else float("nan")
    gap_r = abs(gap) / b.wAvg if b.wAvg > 0 else float("nan")
    out = wO > b.friH or wO < b.friL
    if math.isnan(gap_r) or math.isnan(gap_pct):
        shape = 0
    else:
        shape = 4 if gap_r >= W_GIANT else 2 if out else 1 if gap_pct >= W_S1_PCT else 3
    edge = "FRI-H" if wO > b.friH else "FRI-L" if wO < b.friL else ""
    return WeekRead(shape=shape, wO=wO, gap=gap, gap_pct=gap_pct, gap_r=gap_r, g50=b.pwC + gap / 2,
                    fill=b.pwC, out=out, edge=edge,
                    edge_lvl=b.friH if edge == "FRI-H" else b.friL if edge == "FRI-L" else None,
                    wc=wc, wc_lvl=b.pwH if wc > 0 else b.pwL if wc < 0 else None, wr=wr)


def week_text(w: WeekRead) -> str:
    a = "▲" if w.gap > 0 else "▼" if w.gap < 0 else ""
    if w.shape == 0:
        return "الأسبوع: لا قراءة"
    parts = [f"{w.name}{' عملاقة' if w.shape == 4 else ''} {a}{w.gap_pct:.2f}% ({w.gap_r:.2f}×)"]
    if w.out:
        parts.append(f"OUT{'▲' if w.edge == 'FRI-H' else '▼'}→{w.edge} {w.edge_lvl:.2f}")
    parts.append(f"GAP-50 {w.g50:.2f}")
    parts.append(f"FRI-C {w.fill:.2f}")
    if w.shape == 3:
        parts.append(f"W-OPEN {w.wO:.2f}")
    if w.shape == 4:
        parts.append("لا صفقة إغلاق فجوة")
    parts.append(f"▲PWH {w.wc_lvl:.2f}" if w.wc > 0 else f"▼PWL {w.wc_lvl:.2f}" if w.wc < 0
                 else "البوصلة على المنتصف")
    if w.shape in (1, 2):                          # البطاقة 010: أهداف S1/S2 انفحصت — البوصلة لا
        targets = ([w.edge] if w.shape == 2 and w.edge else []) + ["GAP-50", "FRI-C"]
        parts.append(f"{'/'.join(targets)} {TAG_TESTED_S12}")
        parts.append(f"البوصلة {TAG_UNTESTED}")
    else:
        parts.append(TAG_UNTESTED)
    return "الأسبوع: " + " · ".join(parts)


# ─── قراءة اليوم ──────────────────────────────────────────────────────────────

def day_sig(ctx: Optional[T.DayContext]) -> tuple:
    if ctx is None or not ctx.has_y:
        return ("NA",)
    return (ctx.day_type, ctx.tag, ctx.bias, ctx.full)


def method_text(ctx: T.DayContext) -> str:
    """ماذا يقول المنهج لو افتتح هنا — بصياغة المحرك والمؤشر."""
    ga = "▲" if ctx.g_dir > 0 else "▼"
    fa = "▼" if ctx.g_dir > 0 else "▲"
    t = ctx.day_type
    if t == "OUT_FILL":
        g50 = ctx.y_close + ctx.gap / 2
        return (f"فجوة صغيرة ← صفقة ملء {fa}: T1 نص الفجوة {g50:.2f} · T2 إغلاق الأمس {ctx.y_close:.2f}"
                f" · T1/T2 {TAG_TESTED_FILL}")
    if t == "OUT_NOFADE":
        return f"فجوة كبيرة ← لا عكس للفجوة: مع الفجوة {ga} أو برا · محرك IB"
    if t == "OUT_MID":
        return "فجوة متوسطة ← لا صفقة فجوة، الصفقة كسر IB بنص الحجم"
    if t == "IN_NARROW":
        return "أمس ضيّق ← S2: إغلاق 15m خلف قمة الأمس أو قاعه"
    if t == "IN_WIDE":
        return "أمس عريض ← S4 يوم نطاق: اعكس الأطراف نحو منتصف الأمس"
    if t == "IN_NORMAL":
        return "يوم عادي ← S1 بس: الاتجاه فلتر"
    return "—"


def size_text(ctx: T.DayContext) -> str:
    """قاعدة الحجم في المحرك (_size_by_bias)."""
    if ctx.bias == 0:
        return "الحجم: الجهتين بنص الحجم (بلا اتجاه)"
    a = "▲" if ctx.bias > 0 else "▼"
    return f"الحجم: مع {a} {'كامل' if ctx.full else 'نص'} · ضده لا صفقة"


def day_text(ctx: T.DayContext) -> str:
    bias = "صاعد ▲" if ctx.bias > 0 else "هابط ▼" if ctx.bias < 0 else "بلا اتجاه"
    g = "▲" if ctx.g_dir > 0 else "▼" if ctx.g_dir < 0 else ""
    return f"🧭 {ctx.tag} | RANGE {ctx.rr:.2f}× · GAP {g}{ctx.gr:.2f}× · اتجاه اليوم: {bias}"


def edge_flags(prev: List[T.SessionSummary], day: dt.date, open_: float, ctx: T.DayContext,
               base: Optional[WeekBase], wk: Optional[WeekRead], d: float) -> List[str]:
    """«على الحد»: القراءة عند الافتتاح ± δ × المسطرة تختلف عن القراءة عند الافتتاح."""
    out: List[str] = []
    if ctx is None or not ctx.has_y or d <= 0:
        return out
    for sgn in (-1, 1):
        p = open_ + sgn * d * ctx.avg
        s = "+δ" if sgn > 0 else "−δ"
        c2 = T.day_context(prev, day, p)
        if day_sig(c2) != day_sig(ctx):
            out.append(f"اليوم {s} → {c2.tag}")
        if base is not None and wk is not None:
            w2 = week_read(base, p)
            if w2.sig() != wk.sig():
                out.append(f"الأسبوع {s} → {w2.name}" + (f" {w2.edge}" if w2.out else "")
                           + (" ▲" if w2.wc > 0 else " ▼" if w2.wc < 0 else ""))
    return out


# ─── الأخبار ──────────────────────────────────────────────────────────────────

def pick_headlines(news: List[dict], syms: List[str], k: int = HEADS_PER_SYM) -> Dict[str, List[dict]]:
    """لكل رمز: حتى k عناوين، المخصّصة له أولًا (≤3 رموز في الخبر)، ثم الأحدث."""
    out: Dict[str, List[dict]] = {}
    for s in syms:
        cand = [n for n in news if s in n.get("symbols", [])]
        cand.sort(key=lambda n: (len(n.get("symbols", [])) > 3, -pd.Timestamp(n["created_at"]).value))
        out[s] = cand[:k]
    return out


def _short(h: str, n: int = HEAD_MAX) -> str:
    h = " ".join(str(h).split())
    return h if len(h) <= n else h[: n - 1] + "…"


# ─── حالة اليوم ───────────────────────────────────────────────────────────────

@dataclass
class DayState:
    day: dt.date
    prepared: bool = False
    labeled: bool = False
    pre_sent: bool = False
    post_sent: bool = False
    fix_done: bool = False
    syms: List[str] = field(default_factory=list)
    prev: Dict[str, List[T.SessionSummary]] = field(default_factory=dict)
    feed: Dict[str, str] = field(default_factory=dict)
    first_week: bool = False
    week: Dict[str, WeekBase] = field(default_factory=dict)
    heads: Dict[str, List[dict]] = field(default_factory=dict)
    rating: Optional[NS.Result] = None
    pre: Dict[str, dict] = field(default_factory=dict)
    post: Dict[str, dict] = field(default_factory=dict)
    retry_at: float = 0.0          # التجهيز فشل: محاولة بعد دقيقة (بلا ضغط على المصدر)
    earn: Optional[object] = None  # PR-D: earnings.Earnings (وقت التجهيز)
    alerts: Optional[list] = None  # PR-D: خطة تنبيهات اليوم (تنحسب مرة)
    alerts_done: set = field(default_factory=set)


def next_step(st: DayState, now: pd.Timestamp) -> Optional[str]:
    """الخطوة المستحقة الآن (توقيت نيويورك — يتبع التوقيت الصيفي تلقائيًا). العطلة → None."""
    now = pd.Timestamp(now)
    now = now.tz_localize(ET) if now.tzinfo is None else now.tz_convert(ET)
    if not T.is_session_day(now.date()) or st.day != now.date():
        return None
    m = now.hour * 60 + now.minute
    if not st.prepared:
        return "prep" if PREP_MIN <= m <= FIX_LAST_MIN else None
    if not st.labeled and LABEL_MIN <= m < PRE_MIN:
        return "label"
    if not st.pre_sent and PRE_MIN <= m <= PRE_LAST_MIN:
        return "pre"
    if not st.post_sent and POST_MIN <= m <= POST_LAST_MIN:
        return "post"
    if st.post_sent and not st.fix_done and FIX_MIN <= m <= FIX_LAST_MIN:
        return "fix"
    return None


# ─── الخطوات ──────────────────────────────────────────────────────────────────

def _net(name: str, fn, *args, **kw):
    """نداء شبكة بمهلة صلبة. المهلة أو الخطأ → None (الخطوة تكمل بدون هالمصدر) + سطر في السجل.
    الخيط المعلّق يبقى بالخلفية لين يرجع، لكن البطاقة ما تنتظره."""
    ex = ThreadPoolExecutor(max_workers=1, thread_name_prefix="open_cards_net")
    fut = ex.submit(fn, *args, **kw)
    try:
        return fut.result(timeout=NET_TIMEOUT_SEC)
    except FutureTimeout:
        print(f"  [open_cards] {name}: ما رد خلال {NET_TIMEOUT_SEC:g} ث — كمّلت بدونه")
        return None
    except Exception as e:
        print(f"  [open_cards] {name}: {type(e).__name__}: {e}")
        return None
    finally:
        ex.shutdown(wait=False)


def _at(day: dt.date, h: int, m: int) -> pd.Timestamp:
    return pd.Timestamp(ET.localize(dt.datetime.combine(day, dt.time(h, m))))


def _summaries(df: Optional[pd.DataFrame], today: dt.date) -> List[T.SessionSummary]:
    if df is None or len(df) == 0:
        return []
    return [T.summarize(d, bars) for d, bars in T.split_sessions(df) if d < today]


def prepare(st: DayState, now: pd.Timestamp, syms: List[str]) -> None:
    day = st.day
    st.syms = list(syms)
    st.first_week = first_session_of_week(day)
    end = _at(day, 4, 0)                                    # قبل ما قبل الافتتاح: جلسات مكتملة فقط
    start = end - pd.Timedelta(days=WEEK_HIST_DAYS if st.first_week else HIST_DAYS)
    sip = _net("bars sip 5m", dc.get_bars_range, st.syms, "5m", start, end, feed="sip") or {}
    need_iex = []
    for s in st.syms:
        prev = _summaries(sip.get(s), day)
        if len(prev) >= T.MIN_AVG_N:
            st.prev[s], st.feed[s] = prev, "sip"
        else:
            need_iex.append(s)
    if need_iex:
        iex = _net("bars iex 5m", dc.get_bars_range, need_iex, "5m", start, end, feed="iex") or {}
        for s in need_iex:
            prev = _summaries(iex.get(s), day)
            if len(prev) >= T.MIN_AVG_N:
                st.prev[s], st.feed[s] = prev, "iex"
    if st.syms and not st.prev:                             # ولا رمز: المصدر ما رد → إعادة بعد دقيقة
        raise RuntimeError("ما فيه تاريخ لأي رمز")
    if st.first_week:
        for s, prev in st.prev.items():
            b = week_base(prev, day)
            if b is not None:
                st.week[s] = b
    if NT.enabled():
        frm, to = NT.earnings_range(day, st.first_week)
        st.earn = _net("earnings", NT.E.fetch, frm, to, st.syms) or NT.E.Earnings("failed", frm=frm, to=to)
    st.prepared = True
    print(f"  [open_cards] prep {day}: {len(st.prev)}/{len(st.syms)} رمز · "
          f"SIP {sum(1 for f in st.feed.values() if f == 'sip')} · أسبوع {len(st.week)}"
          f"{' (أول جلسة في الأسبوع)' if st.first_week else ''}")


def _fetch_news(st: DayState, now: pd.Timestamp) -> Dict[str, List[str]]:
    """عناوين البطاقة منذ إغلاق الجلسة السابقة، وسياق الجلسات الخمس قبلها (لعلامة «معروف»)."""
    day = st.day
    pday = prev_session(day)
    close = _at(pday, 0, 0) + pd.Timedelta(minutes=T.session_end_min(pday))
    news = _net("news", dc.get_news, st.syms, close.to_pydatetime(), pd.Timestamp(now).to_pydatetime(),
                limit=200) or []
    st.heads = pick_headlines(news, st.syms)
    ctx_start = _at(prev_session(day, CTX_SESSIONS), 0, 0)
    old = _net("news context", dc.get_news, st.syms, ctx_start.to_pydatetime(), close.to_pydatetime(),
               limit=300) or []
    context: Dict[str, List[str]] = {}
    for s in st.syms:
        context[s] = [_short(n["headline"], 160) for n in old if s in n.get("symbols", [])][:CTX_PER_SYM]
    return context


def label(st: DayState, now: pd.Timestamp) -> None:
    st.labeled = True
    try:
        context = _fetch_news(st, now)
    except Exception as e:
        print(f"  [open_cards] news: {e}")
        st.heads, context = {}, {}
    items, seen = [], set()
    for s in st.syms:
        for n in st.heads.get(s, []):
            if n["id"] in seen:
                continue
            seen.add(n["id"])
            items.append({"id": n["id"], "symbols": n.get("symbols", [])[:6],
                          "time": pd.Timestamp(n["created_at"]).tz_convert(ET).strftime("%Y-%m-%d %H:%M ET"),
                          "headline": _short(n["headline"], 300)})
    t0 = time.monotonic()
    st.rating = NS.rate(items, context)
    print(f"  [open_cards] labels {st.day}: {st.rating.status} · {len(st.rating.ratings)}/{len(items)}"
          f" · {time.monotonic() - t0:.1f}s · محاولات {st.rating.attempts} · "
          + json.dumps({k: [r.label, r.known, r.reason] for k, r in st.rating.ratings.items()},
                       ensure_ascii=False))


def _pre_price(st: DayState, now: pd.Timestamp) -> Dict[str, Tuple[float, str]]:
    out: Dict[str, Tuple[float, str]] = {}
    trades = _net("latest trades", dc.get_latest_trades_ts, st.syms) or {}
    for s in st.syms:
        t = trades.get(s)
        ts = pd.Timestamp(t["timestamp"]) if t and t.get("timestamp") is not None else None
        if ts is not None:
            ts = ts.tz_localize("UTC") if ts.tzinfo is None else ts
            ts = ts.tz_convert(ET)
            if ts.date() == st.day and (pd.Timestamp(now) - ts).total_seconds() < IEX_FRESH_SEC:
                out[s] = (float(t["price"]), f"IEX {ts.strftime('%H:%M')}")
    need = [s for s in st.syms if s not in out]
    if need:
        sip = _net("bars sip 1m", dc.get_bars_range, need, "1m", _at(st.day, 4, 0), now, feed="sip") or {}
        for s in need:
            df = sip.get(s)
            if df is not None and len(df):
                end = df.index[-1] + pd.Timedelta(minutes=1)
                out[s] = (float(df["Close"].iloc[-1]), f"SIP مؤجل {end.strftime('%H:%M')}")
    return out


def _reading(st: DayState, s: str, price: float) -> Optional[dict]:
    prev = st.prev.get(s)
    if not prev:
        return None
    ctx = T.day_context(prev, st.day, price)
    if not ctx.has_y:
        return None
    wk = week_read(st.week[s], price) if st.first_week and s in st.week else None
    return {"price": price, "ctx": ctx, "week": wk, "day_sig": day_sig(ctx),
            "week_sig": wk.sig() if wk else None}


def _head_lines(st: DayState, s: str) -> List[str]:
    lines = []
    ratings = st.rating.ratings if st.rating else {}
    for n in st.heads.get(s, []):
        t = pd.Timestamp(n["created_at"]).tz_convert(ET).strftime("%H:%M")
        lines.append(f"  📰 {t} {_short(n['headline'])}")
        r = ratings.get(n["id"])
        if r is not None:
            lines.append(f"     {r.text()}")
    return lines


def build_pre_card(st: DayState, prices: Dict[str, Tuple[float, str]], news: str,
                   top: str = "") -> Tuple[str, List[str], str]:
    rows = []
    for s in st.syms:
        p = prices.get(s)
        rd = _reading(st, s, p[0]) if p else None
        st.pre[s] = {"price": p[0] if p else None, "src": p[1] if p else "",
                     "day_sig": rd["day_sig"] if rd else None, "week_sig": rd["week_sig"] if rd else None,
                     "tag": rd["ctx"].tag if rd else "", "week": rd["week"].name if rd and rd["week"] else ""}
        mv = (p[0] / st.prev[s][-1].close - 1) * 100 if p and st.prev.get(s) else None
        rows.append((s, p, rd, mv))
    rows.sort(key=lambda r: (r[3] is None, -abs(r[3] or 0)))
    blocks = []
    for s, p, rd, mv in rows:
        if p is None or rd is None:
            blocks.append("\n".join([f"{s} — لا سعر قبل الافتتاح" if p is None else f"{s} — لا مسطرة"]
                                    + _head_lines(st, s)))
            continue
        ctx = rd["ctx"]
        arrow = "▲" if mv > 0 else "▼" if mv < 0 else "•"
        where = "داخل نطاق الأمس" if ctx.in_day else "خارج نطاق الأمس"
        g = "▲" if ctx.g_dir > 0 else "▼" if ctx.g_dir < 0 else ""
        lines = [f"{s} {arrow}{mv:+.2f}% · {p[0]:.2f} ({p[1]}) · الافتتاح لو هنا: {where}",
                 f"  🧭 {ctx.tag} | GAP {g}{ctx.gr:.2f}× · RANGE {ctx.rr:.2f}×",
                 f"  ← {method_text(ctx)}"]
        if rd["week"] is not None:
            lines.append(f"  {week_text(rd['week'])}")
        lines += _head_lines(st, s)
        blocks.append("\n".join(lines))
    now_txt = f"{st.day.isoformat()} · 09:15 ET ({_riyadh(st.day, '09:15')} الرياض)"
    header = (f"🌅 تقدير قبل الافتتاح — {now_txt}\n" + (f"\n{top}\n\n" if top else "")
              + f"القراءة من سعر ما قبل الافتتاح وتتغيّر عند 9:30\n{news}")
    r = st.rating
    if r is None or not r.ok:
        footer = NS.FAILED_LINE
    elif r.status == "no_headlines":
        footer = "لا عناوين منذ إغلاق الأمس"
    else:
        footer = NS.FOOTER
    return header, blocks, footer


def build_post_card(st: DayState, opens: Dict[str, Tuple[float, str]], d: float) -> Tuple[str, List[str], str]:
    rows = []
    for s in st.syms:
        o = opens.get(s)
        rd = _reading(st, s, o[0]) if o else None
        st.post[s] = {"price": o[0] if o else None, "src": o[1] if o else "",
                      "day_sig": rd["day_sig"] if rd else None, "week_sig": rd["week_sig"] if rd else None,
                      "tag": rd["ctx"].tag if rd else "", "week": rd["week"].name if rd and rd["week"] else ""}
        rows.append((s, o, rd))
    rows.sort(key=lambda r: (r[2] is None, -(r[2]["ctx"].gr if r[2] else 0)))
    blocks = []
    for s, o, rd in rows:
        if o is None or rd is None:
            blocks.append(f"{s} — {'لا افتتاح IEX بعد' if o is None else 'لا مسطرة'}")
            continue
        ctx, wk = rd["ctx"], rd["week"]
        pre = st.pre.get(s) or {}
        changed = ""
        if pre.get("day_sig") is not None and pre["day_sig"] != rd["day_sig"]:
            changed = f" ⚠️ تغيّر عن التقدير (كان {pre.get('tag')})"
        elif pre.get("week_sig") is not None and wk is not None and pre["week_sig"] != rd["week_sig"]:
            changed = f" ⚠️ الأسبوع تغيّر عن التقدير (كان {pre.get('week')})"
        lines = [f"{s} افتتاح {o[0]:.2f} ({o[1]}){changed}",
                 f"  {day_text(ctx)}",
                 f"  ← {method_text(ctx)} · {size_text(ctx)}"]
        if wk is not None:
            lines.append(f"  {week_text(wk)}")
        fl = edge_flags(st.prev[s], st.day, o[0], ctx, st.week.get(s) if wk else None, wk, d)
        if fl:
            lines.append("  ⚖️ على الحد: " + " · ".join(fl))
        blocks.append("\n".join(lines))
    header = (f"🔔 الافتتاح — {st.day.isoformat()} · 09:31 ET ({_riyadh(st.day, '09:31')} الرياض)\n"
              f"الافتتاح من IEX لحظي · قراءة SIP بعد 09:51 وتصحيح لو تغيّرت")
    footer = f"على الحد = القراءة تتغيّر لو تحرّك الافتتاح ±{d:g}× من المسطرة"
    return header, blocks, footer


def build_fix(st: DayState, sip_opens: Dict[str, float]) -> Tuple[Optional[str], List[str]]:
    """رسالة بالرموز اللي تغيّرت قراءتها على افتتاح SIP (قديم → جديد). None = ما تغيّر شي."""
    changed, log = [], []
    for s in st.syms:
        old = st.post.get(s) or {}
        p = sip_opens.get(s)
        if p is None or old.get("day_sig") is None:
            log.append(f"{s}: {'لا شمعة SIP 09:30' if p is None else 'لا قراءة 09:31'}")
            continue
        rd = _reading(st, s, p)
        if rd is None:
            continue
        parts = []
        if rd["day_sig"] != old["day_sig"]:
            parts.append(f"{old.get('tag')} → {rd['ctx'].tag}")
        if old.get("week_sig") is not None and rd["week_sig"] != old["week_sig"]:
            parts.append(f"الأسبوع {old.get('week')} → {rd['week'].name}")
        log.append(f"{s}: IEX {old['price']:.2f} → SIP {p:.2f} · {'تغيّر' if parts else 'نفس القراءة'}")
        if parts:
            changed.append(f"{s}: " + " · ".join(parts) + f" (افتتاح IEX {old['price']:.2f} → SIP {p:.2f})")
    if not changed:
        return None, log
    text = (f"🔁 تصحيح القراءة على افتتاح SIP — {st.day.isoformat()} · 09:52 ET "
            f"({_riyadh(st.day, '09:52')} الرياض)\n" + "\n".join(changed))
    return text, log


def chunks(header: str, blocks: List[str], footer: str, limit: int = MSG_MAX) -> List[str]:
    msgs, cur = [], header
    for b in blocks:
        if len(cur) + len(b) + 2 > limit:
            msgs.append(cur)
            cur = "(تابع)\n" + b
        else:
            cur += "\n\n" + b
    if footer:
        if len(cur) + len(footer) + 2 > limit:
            msgs.append(cur)
            cur = footer
        else:
            cur += "\n\n" + footer
    msgs.append(cur)
    return msgs


def _send_all(msgs: List[str]) -> bool:
    ok = True
    for m in msgs:
        ok = send(m, config.TELEGRAM_TOKEN, config.TELEGRAM_CHAT_ID) and ok
    return ok


def do_pre(st: DayState, now: pd.Timestamp) -> None:
    st.pre_sent = True
    if not st.labeled:                                     # التقييم ما لحق: البطاقة ما تتأخر بسببه
        st.labeled = True
        try:
            _fetch_news(st, now)
        except Exception as e:
            print(f"  [open_cards] news: {e}")
        st.rating = NS.Result(False, "late")
    if NT.enabled():
        cal, valid = load_calendar(legacy=False)
        top, news = NT.pre_sections(st.day, cal, valid, st.earn, st.first_week)
    else:
        cal, valid = load_calendar()
        top, news = "", news_line(st.day, cal, valid)
    header, blocks, footer = build_pre_card(st, _pre_price(st, now), news, top)
    msgs = chunks(header, blocks, footer)
    print("  [open_cards] pre card:\n" + "\n---\n".join(msgs))
    print("  [open_cards] pre readings " + json.dumps(
        {s: {k: v for k, v in r.items() if k in ("price", "src", "tag", "week")} for s, r in st.pre.items()},
        ensure_ascii=False))
    _send_all(msgs)


def _iex_opens(st: DayState, now: pd.Timestamp) -> Dict[str, Tuple[float, str]]:
    out: Dict[str, Tuple[float, str]] = {}
    t930 = _at(st.day, 9, 30)
    bars = _net("bars iex 1m", dc.get_bars_range, st.syms, "1m", t930, now, feed="iex") or {}
    for s in st.syms:
        df = bars.get(s)
        if df is not None and len(df) and (df.index == t930).any():
            out[s] = (float(df.loc[df.index == t930, "Open"].iloc[0]), "IEX 09:30")
    need = [s for s in st.syms if s not in out]
    if need:
        trades = _net("latest trades", dc.get_latest_trades_ts, need) or {}
        for s in need:
            t = trades.get(s)
            if t and t.get("timestamp") is not None:
                ts = pd.Timestamp(t["timestamp"])
                ts = (ts.tz_localize("UTC") if ts.tzinfo is None else ts).tz_convert(ET)
                if ts >= t930:
                    out[s] = (float(t["price"]), f"آخر صفقة IEX {ts.strftime('%H:%M:%S')} — ما فيه شمعة 09:30 بعد")
    return out


def do_post(st: DayState, now: pd.Timestamp) -> None:
    st.post_sent = True
    header, blocks, footer = build_post_card(st, _iex_opens(st, now), delta())
    msgs = chunks(header, blocks, footer)
    print("  [open_cards] post card:\n" + "\n---\n".join(msgs))
    _send_all(msgs)


def do_fix(st: DayState, now: pd.Timestamp) -> None:
    st.fix_done = True
    t930 = _at(st.day, 9, 30)
    sip = _net("bars sip 5m 09:30", dc.get_bars_range, st.syms, "5m", t930, t930 + pd.Timedelta(minutes=5),
               feed="sip") or {}
    opens: Dict[str, float] = {}
    for s in st.syms:
        df = sip.get(s)
        if df is not None and len(df) and (df.index == t930).any():
            opens[s] = float(df.loc[df.index == t930, "Open"].iloc[0])
    text, log = build_fix(st, opens)
    print(f"  [open_cards] fix {st.day}: " + " | ".join(log))
    if text:
        print("  [open_cards] fix card:\n" + text)
        _send_all([text])
    else:
        print("  [open_cards] fix: ما تغيّر شي — لا رسالة")


# ─── الحلقة ───────────────────────────────────────────────────────────────────

_state: Optional[DayState] = None


def tick(now: Optional[pd.Timestamp] = None, syms_fn=None) -> Optional[str]:
    """خطوة وحدة على الأكثر في كل دورة. يرجّع اسم الخطوة اللي نُفّذت (للاختبارات)."""
    global _state
    now = pd.Timestamp(now) if now is not None else pd.Timestamp.now(tz=ET)
    now = now.tz_localize(ET) if now.tzinfo is None else now.tz_convert(ET)
    if _state is None or _state.day != now.date():
        _state = DayState(day=now.date())
    step = next_step(_state, now)
    if step == "prep":
        if time.time() < _state.retry_at:
            return None
        if syms_fn is None:
            import talaria_bot
            syms_fn = talaria_bot.symbols
        try:
            syms = _net("symbols", syms_fn)                # bot_config من Supabase
            if syms is None:
                raise RuntimeError("قائمة الرموز ما وصلت")
            prepare(_state, now, syms)
        except Exception as e:
            _state.retry_at = time.time() + 60
            print(f"  [open_cards] prep: {type(e).__name__}: {e}")
    elif step == "label":
        label(_state, now)
    elif step == "pre":
        do_pre(_state, now)
    elif step == "post":
        do_post(_state, now)
    elif step == "fix":
        do_fix(_state, now)
    elif NT.enabled():
        return do_alert(_state, now)
    return step


def do_alert(st: DayState, now: pd.Timestamp) -> Optional[str]:
    """PR-D: تنبيه الخبر الكبير اللي ينزل والسوق مفتوح — مرة وحدة، قبل الخبر بس."""
    if not T.is_session_day(st.day):
        return None
    if st.alerts is None:
        cal, _ = load_calendar(legacy=False)
        st.alerts = NT.alert_plan(st.day, cal)
    due = NT.due_alert(st.day, st.alerts, st.alerts_done, now)
    if due is None:
        return None
    key, text = due
    st.alerts_done.add(key)
    print(f"  [open_cards] alert {st.day}:\n{text}")
    _send_all([text])
    return "alert"


def _loop() -> None:
    import talaria_bot
    while True:
        try:
            if enabled() and _net("active", talaria_bot.active):
                tick()
        except Exception as e:
            print(f"  [open_cards] {type(e).__name__}: {e}")
        time.sleep(POLL_SEC)


def start() -> None:
    if not enabled():
        print("  [open_cards] متوقفة (OPEN_CARDS=0)")
        return
    threading.Thread(target=_loop, daemon=True).start()
    print(f"  [open_cards] الخيط بدأ — δ={delta():g}")
