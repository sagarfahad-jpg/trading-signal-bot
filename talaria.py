"""
Talaria — المحرك النقي لمنهج تالاريا (لا شبكة ولا قاعدة بيانات).

يقرأ شموع 5 دقائق ويُخرج:
  • نوع اليوم واتجاهه (RANGE · GAP · IN/OUT · البوصلة · لون الأمس)
  • صندوقَي الافتتاح OR-15 والساعة IB
  • الزنادات — على الشموع المغلقة فقط، فلا شيء يُعاد حسابه بعد ظهوره
  • خطة كل صفقة من الحالات الست (دخول · وقف · هدفان) وحكم نتيجتها على السهم

المنطق نفسه في مؤشر TradingView «Talaria — Confluence» v1.1، ويُثبَت التطابق في
tests/test_talaria_engine.py بمقارنته مع تنفيذ مرجعي مستقل على البيانات نفسها.

الحالات الست التي يرسل عليها البوت:
  4.1  كسر OR مؤكد بإغلاق 5m (قبل 11:00)            → مع الكسر
  4.2  كسر OR فاشل: ذيل خارج الصندوق وإغلاق داخله     → عكس الذيل
  3.1  كسر IB بإغلاق 5m (قبل 12:00)                  → مع الكسر
  TRAP فخ الجهة الثانية للـ IB بعد كسر أول            → مع الكسر الأول
  S2   أمس ضيّق وإغلاق 15m خلف قمته أو قاعه           → مع الكسر
  S3   أمس عريض وذيل خلف قمته أو قاعه ثم إغلاق داخله  → عكس الذيل

※ = قاعدة غير مقاسة في ملفات الدورة (قاعدة الحجم، هدف 4.1، وقف الكوارث لـ S2).
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import pandas as pd
import pytz

ET = pytz.timezone("America/New_York")

# ─── ثوابت المنهج (نفس افتراضات المؤشر) ───────────────────────────────────────
OPEN_MIN       = 9 * 60 + 30     # 9:30
CLOSE_MIN      = 16 * 60         # 16:00
HALF_CLOSE_MIN = 13 * 60         # نصف الجلسة
BAR_MIN        = 5
OR_MIN         = 15              # صندوق الافتتاح 9:30–9:45
IB_MIN         = 60              # صندوق الساعة 9:30–10:30
OR_CUT         = 90              # نافذة OR تُغلق 11:00
IB_CUT         = 150             # نافذة IB تُغلق 12:00
AVG_N          = 14              # المسطرة: متوسط آخر 14 جلسة
MIN_AVG_N      = 3
JUDGE_MIN      = 15              # قاضي مستويات الأمس
R_NARROW       = 0.60
R_WIDE         = 1.30
G_SMALL        = 0.25            # ※
G_LARGE        = 0.75            # ※
NEUTRAL_BAND   = 0.10            # ※ شريط حياد البوصلة ±10% من نطاق الأمس
OR_SMALL, OR_LARGE = 0.20, 0.55  # ※ عدّاد الوقود: صندوق الافتتاح ÷ المسطرة (للعرض والتسجيل — لا يدخل القرار)
IB_SMALL, IB_LARGE = 0.30, 0.80  # ※ صندوق الساعة ÷ المسطرة
TIME_EXIT_MIN  = 15              # خروج زمني قبل نهاية الجلسة بربع ساعة
TICK           = 0.01            # «خلف الذيل» = طرف الذيل + أصغر حركة سعر (سنت واحد للأسهم)
MIN_ROOM       = 1 / 3           # ※ أقل مسافة باقية إلى T1 (من مسافته المرسومة) لتبقى الحالة صفقة

SETUPS = ("4.1", "4.2", "3.1", "TRAP", "S2", "S3")
NO_TOUCH_STOP = ("4.1", "S2")    # وقفها إغلاق عائد فقط — مرجع المخاطرة فيها ليس مخرجًا

# أرقام الدورة (لمس وامتداد على GC / NQ) — للمقارنة في القياس على التاريخ فقط
COURSE_REF: Dict[str, Dict[str, Tuple[int, int]]] = {
    "3.1": {"t1_any": (70, 77), "t2_any": (52, 60), "far_side_holds": (83, 85)},
    "4.2": {"t2_any": (51, 63)},
    "S2":  {"t1_any": (75, 75), "t2_any": (52, 52)},
}


# ─── تقويم السوق الأمريكي (قواعد بورصة نيويورك) ───────────────────────────────

def _easter(y: int) -> dt.date:
    a, b, c = y % 19, y // 100, y % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    n = h + l - 7 * m + 114
    return dt.date(y, n // 31, n % 31 + 1)


def _fixed(d: dt.date, hm: int, hd: int) -> bool:
    """عطلة بتاريخ ثابت: السبت تُرحَّل للجمعة قبله، والأحد للاثنين بعده (ولا ترجع لشهر سابق)."""
    wd = d.weekday()                      # الاثنين = 0
    on_day  = d.month == hm and d.day == hd and wd < 5
    fri_bef = d.month == hm and d.day == hd - 1 and wd == 4
    mon_aft = d.month == hm and d.day == hd + 1 and wd == 0
    return on_day or fri_bef or mon_aft


def is_us_holiday(d: dt.date) -> bool:
    """إغلاق كامل لبورصة نيويورك (10 أيام في السنة). الإغلاقات الاستثنائية غير محسوبة."""
    wd, m, day = d.weekday(), d.month, d.day
    mon = wd == 0
    if _fixed(d, 1, 1):
        return True
    if m == 1 and mon and 15 <= day <= 21:            # Martin Luther King Jr.
        return True
    if m == 2 and mon and 15 <= day <= 21:            # Presidents' Day
        return True
    if d == _easter(d.year) - dt.timedelta(days=2):   # Good Friday
        return True
    if m == 5 and mon and day >= 25:                  # Memorial Day
        return True
    if d.year >= 2022 and _fixed(d, 6, 19):           # Juneteenth
        return True
    if _fixed(d, 7, 4):                               # Independence Day
        return True
    if m == 9 and mon and day <= 7:                   # Labor Day
        return True
    if m == 11 and wd == 3 and 22 <= day <= 28:       # Thanksgiving
        return True
    return _fixed(d, 12, 25)                          # Christmas


def is_us_half_day(d: dt.date) -> bool:
    """إغلاق مبكر 13:00: الجمعة بعد عيد الشكر، وعشية 4 يوليو أو الميلاد إن وقعت الاثنين–الخميس."""
    wd, m, day = d.weekday(), d.month, d.day
    mon_thu = wd <= 3
    return ((m == 11 and wd == 4 and 23 <= day <= 29)
            or (m == 12 and day == 24 and mon_thu)
            or (m == 7 and day == 3 and mon_thu))


def session_end_min(d: dt.date) -> int:
    return HALF_CLOSE_MIN if is_us_half_day(d) else CLOSE_MIN


def is_session_day(d: dt.date) -> bool:
    return d.weekday() < 5 and not is_us_holiday(d)


# ─── البيانات ─────────────────────────────────────────────────────────────────

def to_et_index(df: pd.DataFrame) -> pd.DataFrame:
    """فهرس زمني بتوقيت نيويورك، مرتّب وبلا تكرار. طابع الشمعة = بدايتها (Alpaca / yfinance)."""
    if df is None or len(df) == 0:
        return pd.DataFrame(columns=["Open", "High", "Low", "Close"])
    out = df
    if out.index.tz is None:
        out = out.set_index(out.index.tz_localize(ET))
    else:
        out = out.set_index(out.index.tz_convert(ET))
    out = out[~out.index.duplicated(keep="last")].sort_index()
    return out


def bar_close(ts: pd.Timestamp) -> pd.Timestamp:
    return ts + pd.Timedelta(minutes=BAR_MIN)


def _minute_of_day(ts: pd.Timestamp) -> int:
    return ts.hour * 60 + ts.minute


def split_sessions(df: pd.DataFrame) -> List[Tuple[dt.date, pd.DataFrame]]:
    """يقطّع شموع 5m إلى جلسات نيويورك (9:30 حتى 16:00، أو 13:00 في نصف الجلسة)، ويتخطى العطلات."""
    df = to_et_index(df)
    if len(df) == 0:
        return []
    mins = df.index.hour * 60 + df.index.minute
    df = df[(mins >= OPEN_MIN) & (mins < CLOSE_MIN)]
    out: List[Tuple[dt.date, pd.DataFrame]] = []
    for day, g in df.groupby(df.index.normalize()):
        d = day.date()
        if not is_session_day(d):
            continue
        end = session_end_min(d)
        if end < CLOSE_MIN:
            gm = g.index.hour * 60 + g.index.minute
            g = g[gm < end]
        if len(g):
            out.append((d, g))
    return out


# ─── الهياكل ──────────────────────────────────────────────────────────────────

@dataclass
class SessionSummary:
    date: dt.date
    open: float
    high: float
    low: float
    close: float

    @property
    def range(self) -> float:
        return self.high - self.low


def summarize(day: dt.date, bars: pd.DataFrame) -> SessionSummary:
    return SessionSummary(day, float(bars["Open"].iloc[0]), float(bars["High"].max()),
                          float(bars["Low"].min()), float(bars["Close"].iloc[-1]))


@dataclass
class DayContext:
    """قراءة الافتتاح: نوع اليوم يحدد الاستراتيجية."""
    date: dt.date
    open: float
    has_y: bool = False            # يوجد أمس ومسطرة (≥3 جلسات)
    y_high: float = 0.0
    y_low: float = 0.0
    y_open: float = 0.0
    y_close: float = 0.0
    avg: float = 0.0               # متوسط نطاق آخر 14 جلسة
    n_avg: int = 0
    rr: float = 0.0                # RANGE = نطاق الأمس ÷ المتوسط
    gap: float = 0.0
    gr: float = 0.0                # GAP = |الفجوة| ÷ المتوسط
    g_dir: int = 0
    in_day: bool = False
    c_dir: int = 0                 # البوصلة: +1 نحو PDH · −1 نحو PDL · 0 محايد
    col_ok: bool = False           # لون الأمس يوافق البوصلة
    bias: int = 0                  # اتجاه اليوم
    full: bool = False             # اتجاه كامل (لا منقسم)
    day_type: str = "NA"           # IN_NARROW | IN_NORMAL | IN_WIDE | OUT_FILL | OUT_MID | OUT_NOFADE
    tag: str = ""                  # وسم المؤشر على الشارت

    @property
    def y_range(self) -> float:
        return self.y_high - self.y_low

    @property
    def y_mid(self) -> float:
        return (self.y_high + self.y_low) / 2


@dataclass
class Plan:
    """
    خطة صفقة على السهم. الوقف نوعان: إغلاق عائد (close) أو لمس سعر (price).
    hard_stop هو مرجع المخاطرة (وحدة R) لكل الحالات، لكنه لا يُخرج الصفقة باللمس إلا حيث
    يضعه المنهج وقفًا: خلف الذيل (4.2 · الفخ · S3) ودرع الجهة الثانية للـ IB (3.1).
    في 4.1 و S2 الوقف إغلاق عائد فقط (hard_touch = False) — «الذيل كذبة والإغلاق هو الحكم».
    """
    direction: int                 # +1 كول · −1 بوت
    entry: float                   # إغلاق شمعة الزناد
    stop_kind: str                 # 'close' | 'price'
    stop_level: float              # close: الحافة التي يُحكم الإغلاق عليها · price: مستوى اللمس
    stop_tf: int                   # دقائق شمعة الحكم للوقف بالإغلاق (5 للصناديق، 15 لـ S2)
    hard_stop: float               # مرجع المخاطرة (وحدة R) — ووقف باللمس حين hard_touch
    t1: float
    t2: float
    unit: float                    # حجم الصندوق المرجعي (OR · IB · نطاق الأمس)
    hard_touch: bool = True        # هل لمس hard_stop يُخرج الصفقة؟
    reach: float = 0.0             # المسافة المرسومة من حافة الزناد إلى T1 (0 = غير معروفة)

    def room_ok(self, price: float) -> bool:
        """
        هل بقي من السعر إلى الهدف الأول ما يستحق؟ شمعة زناد أغلقت خلف الهدف — أو أكلت أكثر من
        ثلثي مسافته — لا تترك صفقة بسياسة «الخروج عند الهدف الأول»: تُسجَّل ولا تُرسل ※.
        """
        room = (self.t1 - price) * self.direction
        return room > 0 and room >= MIN_ROOM * self.reach - 1e-9

    @property
    def has_room(self) -> bool:
        return self.room_ok(self.entry)

    @property
    def risk(self) -> float:
        return abs(self.entry - self.hard_stop)

    @property
    def rr(self) -> float:
        return abs(self.t1 - self.entry) / self.risk if self.risk > 0 else 0.0


@dataclass
class Event:
    kind: str                      # OR_BREAK · OR_FAIL · OR_RETEST · OR_STOP · OR_SECOND · IB_BREAK · IB_25
                                   # IB_STOP · IB_TRAP · IB_SECOND · PD_BREAK · PD_TRAP · NOT_RANGE
    direction: int
    time: pd.Timestamp             # إغلاق الشمعة التي حُكم عليها
    price: float                   # موضع الوسم في المؤشر: الإغلاق، أو طرف الذيل لأحداث الفخ
    close: float                   # إغلاق الشمعة التي حُكم عليها = مرجع الدخول
    label: str = ""                # وسم المؤشر
    setup: Optional[str] = None    # إحدى الحالات الست أو None
    size: Optional[str] = None     # 'full' | 'half' | None (لا تُرسل)
    reason: str = ""               # سبب عدم الإرسال
    plan: Optional[Plan] = None


@dataclass
class SessionScan:
    date: dt.date
    ctx: Optional[DayContext]
    or_high: Optional[float] = None
    or_low: Optional[float] = None
    or_done: bool = False
    ib_high: Optional[float] = None
    ib_low: Optional[float] = None
    ib_done: bool = False
    events: List[Event] = field(default_factory=list)
    last_bar: Optional[pd.Timestamp] = None

    def ratio(self, size: Optional[float]) -> Optional[float]:
        if size is None or self.ctx is None or not self.ctx.has_y or self.ctx.avg <= 0:
            return None
        return size / self.ctx.avg

    @property
    def or_ratio(self) -> Optional[float]:
        return self.ratio(self.or_high - self.or_low) if self.or_done else None

    @property
    def ib_ratio(self) -> Optional[float]:
        return self.ratio(self.ib_high - self.ib_low) if self.ib_done else None


# ─── قراءة الافتتاح ───────────────────────────────────────────────────────────

def _arrow(d: int) -> str:
    return "▲" if d > 0 else "▼"


def day_context(prev: List[SessionSummary], day: dt.date, open_price: float) -> DayContext:
    """prev: الجلسات المكتملة السابقة بالترتيب (الأحدث آخرًا)."""
    ctx = DayContext(date=day, open=float(open_price))
    if not prev:
        return ctx
    window = prev[-AVG_N:]
    if len(window) < MIN_AVG_N:
        return ctx
    avg = sum(s.range for s in window) / len(window)
    if avg <= 0:
        return ctx
    y = prev[-1]
    ctx.has_y, ctx.avg, ctx.n_avg = True, avg, len(window)
    ctx.y_high, ctx.y_low, ctx.y_open, ctx.y_close = y.high, y.low, y.open, y.close
    ctx.rr = (y.high - y.low) / avg
    ctx.gap = ctx.open - y.close
    ctx.gr = abs(ctx.gap) / avg
    ctx.g_dir = 1 if ctx.gap > 0 else -1 if ctx.gap < 0 else 0
    ctx.in_day = y.low <= ctx.open <= y.high
    mid = (y.high + y.low) / 2
    band = NEUTRAL_BAND * (y.high - y.low)
    if ctx.in_day:
        ctx.c_dir = 1 if ctx.open > mid + band else -1 if ctx.open < mid - band else 0
    col_d = 1 if y.close > y.open else -1 if y.close < y.open else 0
    ctx.col_ok = ctx.c_dir != 0 and col_d == ctx.c_dir

    if ctx.in_day:
        ctx.bias, ctx.full = ctx.c_dir, ctx.col_ok
        if ctx.rr <= R_NARROW:
            ctx.day_type = "IN_NARROW"
            if ctx.c_dir == 0:
                ctx.tag = "IN·NARROW·neutral"
            else:
                ctx.tag = "IN·NARROW·S2" + _arrow(ctx.c_dir) + ("" if ctx.col_ok else "?")
        elif ctx.rr >= R_WIDE:
            ctx.day_type = "IN_WIDE"
            ctx.tag = "IN·WIDE·S4"
        else:
            ctx.day_type = "IN_NORMAL"
            ctx.tag = "IN·NORMAL·S1" + ("•" if ctx.c_dir == 0 else _arrow(ctx.c_dir))
    else:
        ga = "▲" if ctx.g_dir > 0 else "▼"
        fa = "▼" if ctx.g_dir > 0 else "▲"
        if ctx.gr <= G_SMALL:
            ctx.day_type, ctx.bias, ctx.full = "OUT_FILL", -ctx.g_dir, True
            ctx.tag = "OUT" + ga + "·FILL" + fa
        elif ctx.gr >= G_LARGE:
            ctx.day_type, ctx.bias, ctx.full = "OUT_NOFADE", ctx.g_dir, True
            ctx.tag = "OUT" + ga + "·NO FADE"
        else:
            # الفجوة المتوسطة: لا صفقة عليها ولا اتجاه منها — الصفقة كسر الـ IB بنصف الحجم ※
            ctx.day_type, ctx.bias, ctx.full = "OUT_MID", 0, False
            ctx.tag = "OUT" + ga + "·IB only"
    return ctx


# ─── قاعدة الحجم ※ ────────────────────────────────────────────────────────────

def _size_by_bias(ctx: Optional[DayContext], direction: int) -> Tuple[Optional[str], str]:
    """مع الاتجاه = كامل (أو نصف إن كان الاتجاه منقسمًا) · يوم بلا اتجاه = نصف · ضد الاتجاه = لا صفقة."""
    if ctx is None or not ctx.has_y:
        return None, "no_context"
    if ctx.bias == 0:
        return "half", ""
    if direction == ctx.bias:
        return ("full" if ctx.full else "half"), ""
    return None, "against_bias"


# ─── مسح الجلسة ───────────────────────────────────────────────────────────────

def scan_session(day: dt.date, bars: pd.DataFrame, ctx: Optional[DayContext],
                 judge: int = JUDGE_MIN) -> SessionScan:
    """
    bars: شموع 5m مغلقة لجلسة واحدة (من 9:30). تُحكم كل شمعة مرة واحدة بترتيبها، فإعادة
    المسح بعد شمعة جديدة تعيد الأحداث السابقة نفسها وتضيف الجديد فقط.
    """
    scan = SessionScan(date=day, ctx=ctx)
    if bars is None or len(bars) == 0:
        return scan
    has_y = ctx is not None and ctx.has_y
    p_h = ctx.y_high if has_y else None
    p_l = ctx.y_low if has_y else None
    in_day = bool(has_y and ctx.in_day)

    times = list(bars.index)
    highs = [float(x) for x in bars["High"].values]
    lows = [float(x) for x in bars["Low"].values]
    closes = [float(x) for x in bars["Close"].values]
    rels = [_minute_of_day(t) - OPEN_MIN for t in times]
    scan.last_bar = times[-1]

    or_h = or_l = ib_h = ib_l = None
    # OR
    or41_d, or41_x, or43, or2 = 0, False, False, False
    or_up_c = or_dn_c = False
    or42u = or42d = False
    # IB
    ib31_d, ib31_x, ib32, ib_tr, ib2 = 0, False, False, False, False
    ib_up_c = ib_dn_c = False
    ib31_evt: Optional[Event] = None
    ib25_evt: Optional[Event] = None
    ibx_evt: Optional[Event] = None
    # yesterday's levels
    pd_d, pd_up_c, pd_dn_c, s3l, s3s = 0, False, False, False, False
    nr_cnt, nr = 0, False
    ev = scan.events

    for k in range(len(times)):
        rel, h, l, c = rels[k], highs[k], lows[k], closes[k]
        tc = bar_close(times[k])

        # الصناديق تتراكم بالزمن لا بعدد الشموع (شمعة مفقودة لا تزيح الحدود)
        if rel < OR_MIN:
            or_h = h if or_h is None else max(or_h, h)
            or_l = l if or_l is None else min(or_l, l)
        if rel < IB_MIN:
            ib_h = h if ib_h is None else max(ib_h, h)
            ib_l = l if ib_l is None else min(ib_l, l)

        # ── صندوق الافتتاح ──
        if rel >= OR_MIN and or_h is not None:
            scan.or_done = True
            win = rel < OR_CUT
            inside = or_l <= c <= or_h
            if win and h > or_h and inside and not or_up_c and not or42u:
                or42u = True
                ev.append(Event("OR_FAIL", -1, tc, h, c, "4.2▼"))
            if win and l < or_l and inside and not or_dn_c and not or42d:
                or42d = True
                ev.append(Event("OR_FAIL", 1, tc, l, c, "4.2▲"))
            if or41_d == 1 and not or43 and not or41_x and l <= or_h:
                or43 = True
                ev.append(Event("OR_RETEST", 1, tc, or_h, c, "4.3"))
            if or41_d == -1 and not or43 and not or41_x and h >= or_l:
                or43 = True
                ev.append(Event("OR_RETEST", -1, tc, or_l, c, "4.3"))
            if or41_d != 0 and not or41_x and inside:
                or41_x = True
                ev.append(Event("OR_STOP", or41_d, tc, or_h if or41_d > 0 else or_l, c, "4.1✕"))
            if or41_d == 1 and c < or_l and not or2:
                or2 = True
                ev.append(Event("OR_SECOND", 1, tc, or_l, c, "OR×2"))
            if or41_d == -1 and c > or_h and not or2:
                or2 = True
                ev.append(Event("OR_SECOND", -1, tc, or_h, c, "OR×2"))
            if win and or41_d == 0:
                if c > or_h:
                    or41_d = 1
                    ev.append(Event("OR_BREAK", 1, tc, c, c, "4.1▲"))
                elif c < or_l:
                    or41_d = -1
                    ev.append(Event("OR_BREAK", -1, tc, c, c, "4.1▼"))
            if c > or_h:
                or_up_c = True
            if c < or_l:
                or_dn_c = True

        # ── صندوق الساعة ──
        if rel >= IB_MIN and ib_h is not None:
            scan.ib_done = True
            ib_r = ib_h - ib_l
            inside = ib_l <= c <= ib_h
            if ib31_d == 1 and not ib_dn_c and not ib_tr and l < ib_l and inside:
                ib_tr = True
                ev.append(Event("IB_TRAP", 1, tc, l, c, "TRAP▲"))
            if ib31_d == -1 and not ib_up_c and not ib_tr and h > ib_h and inside:
                ib_tr = True
                ev.append(Event("IB_TRAP", -1, tc, h, c, "TRAP▼"))
            if ib31_d == 1 and not ib32 and l <= ib_h - 0.25 * ib_r:
                ib32 = True
                ib25_evt = Event("IB_25", 1, tc, ib_h - 0.25 * ib_r, c, "3.2")
                ev.append(ib25_evt)
            if ib31_d == -1 and not ib32 and h >= ib_l + 0.25 * ib_r:
                ib32 = True
                ib25_evt = Event("IB_25", -1, tc, ib_l + 0.25 * ib_r, c, "3.2")
                ev.append(ib25_evt)
            if ib31_d != 0 and not ib31_x and inside:
                ib31_x = True
                ibx_evt = Event("IB_STOP", ib31_d, tc, ib_h if ib31_d > 0 else ib_l, c, "IB✕")
                ev.append(ibx_evt)
            if ib31_d == 1 and c < ib_l and not ib2:
                ib2 = True
                ev.append(Event("IB_SECOND", 1, tc, ib_l, c, "IB×2"))
            if ib31_d == -1 and c > ib_h and not ib2:
                ib2 = True
                ev.append(Event("IB_SECOND", -1, tc, ib_h, c, "IB×2"))
            if ib31_d == 0:
                if c > ib_h:
                    ib31_d = 1
                    ib31_evt = Event("IB_BREAK", 1, tc, c, c)
                    ev.append(ib31_evt)
                elif c < ib_l:
                    ib31_d = -1
                    ib31_evt = Event("IB_BREAK", -1, tc, c, c)
                    ev.append(ib31_evt)
            if c > ib_h:
                ib_up_c = True
            if c < ib_l:
                ib_dn_c = True

        # ── مستويات الأمس (أيام IN فقط) — القاضي إغلاق شمعة 15m ──
        if in_day:
            if (rel + BAR_MIN) % judge == 0:
                lo_t = times[k] - pd.Timedelta(minutes=judge - BAR_MIN)
                j = k
                j_h, j_l = h, l
                while j - 1 >= 0 and times[j - 1] >= lo_t:
                    j -= 1
                    j_h, j_l = max(j_h, highs[j]), min(j_l, lows[j])
                if j_l < p_l and c >= p_l and not pd_dn_c and not s3l:
                    s3l = True
                    ev.append(Event("PD_TRAP", 1, tc, j_l, c))
                if j_h > p_h and c <= p_h and not pd_up_c and not s3s:
                    s3s = True
                    ev.append(Event("PD_TRAP", -1, tc, j_h, c))
                if pd_d == 0:
                    if c > p_h:
                        pd_d = 1
                        ev.append(Event("PD_BREAK", 1, tc, c, c))
                    elif c < p_l:
                        pd_d = -1
                        ev.append(Event("PD_BREAK", -1, tc, c, c))
                if c > p_h:
                    pd_up_c = True
                if c < p_l:
                    pd_dn_c = True
            if (rel + BAR_MIN) % 30 == 0:
                nr_cnt = nr_cnt + 1 if (c > p_h or c < p_l) else 0
                if nr_cnt == 2 and not nr:
                    nr = True
                    ev.append(Event("NOT_RANGE", 0, tc, c, c, "NOT RANGE"))

    scan.or_high, scan.or_low, scan.ib_high, scan.ib_low = or_h, or_l, ib_h, ib_l
    _qualify(scan, ib31_evt, ib25_evt, ibx_evt)
    return scan


def _qualify(scan: SessionScan, ib31_evt: Optional[Event], ib25_evt: Optional[Event],
             ibx_evt: Optional[Event]) -> None:
    """يضع الوسم، والحالة، والحجم، والخطة لكل حدث — بقراءة الافتتاح."""
    ctx = scan.ctx
    has_y = ctx is not None and ctx.has_y
    open_ts = None
    if scan.events:
        t0 = scan.events[0].time
        open_ts = t0.normalize() + pd.Timedelta(minutes=OPEN_MIN)
    or_h, or_l, ib_h, ib_l = scan.or_high, scan.or_low, scan.ib_high, scan.ib_low

    ib_ok = ib_half = False
    for e in scan.events:
        d = e.direction
        if e.kind == "OR_BREAK":
            e.setup = "4.1"
            e.size, e.reason = _size_by_bias(ctx, d)
            height = or_h - or_l
            edge, far = (or_h, or_l) if d > 0 else (or_l, or_h)
            t1 = edge + d * height                                   # ※ امتداد 1.0× إدارة لا قياس
            # الوقف إغلاق عائد فقط: الضفة الثانية تُزار في أكثر من نصف الأيام، فلا وقف كوارث خلفها.
            # تبقى مرجعًا للمخاطرة (R) لا مخرجًا.
            e.plan = Plan(d, e.price, "close", edge, BAR_MIN, far, t1, _structural_t2(ctx, d, t1, height), height,
                          hard_touch=False, reach=height)
        elif e.kind == "OR_FAIL":
            e.setup = "4.2"
            e.size, e.reason = _size_by_bias(ctx, d)
            height = or_h - or_l
            mid = (or_h + or_l) / 2
            far = or_h if d > 0 else or_l
            stop = round(e.price - d * TICK, 4)                     # خلف الذيل
            e.plan = Plan(d, e.close, "price", stop, 0, stop, mid, far, height, reach=height / 2)
        elif e.kind == "IB_BREAK":
            late = e.time > open_ts + pd.Timedelta(minutes=IB_CUT)
            ib_ok = has_y and ctx.bias != 0 and d == ctx.bias and not late
            ib_half = has_y and ctx.bias == 0 and not late
            e.label = ("3.1" + _arrow(d)) if ib_ok else ("IB" + _arrow(d) + ("½" if ib_half else ""))
            e.setup = "3.1"
            if late:
                e.size, e.reason = None, "late"
            else:
                e.size, e.reason = _size_by_bias(ctx, d)
            height = ib_h - ib_l
            edge, far = (ib_h, ib_l) if d > 0 else (ib_l, ib_h)
            e.plan = Plan(d, e.price, "close", edge, BAR_MIN, far, edge + d * 0.3 * height,
                          edge + d * 0.5 * height, height, reach=0.3 * height)
        elif e.kind == "IB_TRAP":
            e.setup = "TRAP"
            e.size, e.reason = _size_by_bias(ctx, d)
            height = ib_h - ib_l
            mid = (ib_h + ib_l) / 2
            wall = ib_h if d > 0 else ib_l
            stop = round(e.price - d * TICK, 4)
            e.plan = Plan(d, e.close, "price", stop, 0, stop, mid, wall, height, reach=height / 2)
        elif e.kind == "PD_BREAK":
            narrow = has_y and ctx.rr <= R_NARROW
            s2 = narrow and d == ctx.c_dir and ctx.col_ok
            s2h = narrow and not s2 and (ctx.c_dir == 0 or d == ctx.c_dir)
            e.label = ("S2" + _arrow(d)) if s2 else ("S2" + _arrow(d) + "½") if s2h else ("PDH✓" if d > 0 else "PDL✓")
            e.setup = "S2"
            e.size = "full" if s2 else "half" if s2h else None
            e.reason = "" if (s2 or s2h) else ("against_compass" if narrow else "not_narrow")
            yr = ctx.y_range
            level = ctx.y_high if d > 0 else ctx.y_low
            # الوقف إغلاق 15m عائد داخل النطاق فقط. منتصف الأمس مرجع للمخاطرة (R) ※ لا مخرج.
            e.plan = Plan(d, e.price, "close", level, JUDGE_MIN, ctx.y_mid,
                          level + d * 0.3 * yr, level + d * 0.5 * yr, yr, hard_touch=False, reach=0.3 * yr)
        elif e.kind == "PD_TRAP":
            wide = has_y and ctx.rr >= R_WIDE
            e.label = ("S3" if wide else "trap") + _arrow(d)
            e.setup = "S3"
            if not wide:
                e.size, e.reason = None, "not_wide"
            else:
                # يوم النطاق يحكمه نوع اليوم لا البوصلة: الارتداد من الطرف صفقة قائمة،
                # كاملة إن وافقت الاتجاه، ومخفّضة بهدف داخلي إن خالفته ※
                e.size = "full" if (ctx.bias == d and ctx.full) else "half"
                e.reason = ""
            far = ctx.y_high if d > 0 else ctx.y_low
            stop = round(e.price - d * TICK, 4)
            e.plan = Plan(d, e.close, "price", stop, 0, stop, ctx.y_mid, far, ctx.y_range,
                          reach=ctx.y_range / 2)
    for e in scan.events:
        # شمعة زناد أغلقت خلف الهدف الأول أو أكلت معظم مسافته: لا مسافة تُتداول — تُسجَّل ولا تُرسل
        if e.plan is not None and e.size is not None and not e.plan.has_room:
            e.size, e.reason = None, "no_room"
    if ib25_evt is not None and not ib_ok:
        # 3.2 يُعرض فقط مع 3.1 مكتمل (كما في المؤشر)
        scan.events.remove(ib25_evt)
    if ibx_evt is not None and ib_ok:
        ibx_evt.label = "3.1✕"


def _structural_t2(ctx: Optional[DayContext], d: int, t1: float, height: float) -> float:
    """الهدف الثاني لـ 4.1: أقرب مستوى بنيوي أبعد من T1 (PDH · PDL · خطّا الفجوة)، وإلا امتداد 1.5× ※."""
    fallback = t1 + d * 0.5 * height
    if ctx is None or not ctx.has_y:
        return fallback
    levels = [ctx.y_high, ctx.y_low]
    if not ctx.in_day:                                   # خطّا الفجوة في أيام OUT
        levels += [ctx.y_close, ctx.y_close + ctx.gap / 2]
    beyond = [x for x in levels if (x - t1) * d > 0]
    if not beyond:
        return fallback
    return min(beyond, key=lambda x: abs(x - t1))


def scan_day(day: dt.date, bars: pd.DataFrame, prev: List[SessionSummary],
             judge: int = JUDGE_MIN) -> SessionScan:
    """قراءة الافتتاح + مسح الجلسة + خطط الصفقات لجلسة واحدة."""
    ctx = day_context(prev, day, float(bars["Open"].iloc[0])) if len(bars) else None
    return scan_session(day, bars, ctx, judge)


def analyse(df: pd.DataFrame, judge: int = JUDGE_MIN) -> List[SessionScan]:
    """يمسح كل الجلسات في إطار بيانات 5m (للاختبار والقياس على التاريخ)."""
    out: List[SessionScan] = []
    prev: List[SessionSummary] = []
    for day, bars in split_sessions(df):
        out.append(scan_day(day, bars, prev, judge))
        prev.append(summarize(day, bars))
    return out


def tradeable(scan: SessionScan) -> List[Event]:
    """أحداث الحالات الست فقط (المرسَل منها وغير المرسَل)."""
    return [e for e in scan.events if e.setup in SETUPS and e.plan is not None]


# ─── حكم النتيجة على السهم ────────────────────────────────────────────────────

def evaluate(plan: Plan, trigger_time: pd.Timestamp, bars: pd.DataFrame,
             day: Optional[dt.date] = None, final: bool = True) -> dict:
    """
    يحكم خطة على شموع 5m للجلسة نفسها بعد شمعة الزناد. سياسة القياس:
      خروج كامل عند T1 · الوقف باللمس حيث يضعه المنهج (خلف الذيل، ودرع الـ IB) · الوقف بالإغلاق
      العائد · خروج زمني قبل الإغلاق بربع ساعة.
    داخل الشمعة الواحدة: الوقف باللمس أولًا (تحفّظًا)، ثم T1، ثم الوقف بالإغلاق.
    ثم يكمل حتى نهاية الجلسة ليقيس ما بعد الخروج: التمدد بعد الهدف، وما جرى بعد الوقف.
    المسافات بوحدة الصندوق (unit)، والنتيجة بالـ R (المسافة إلى مرجع المخاطرة hard_stop).

    status: hit_t1 | stopped | time_exit
            | no_room  — شمعة الزناد أغلقت خلف T1 أو أكلت معظم مسافته: لا صفقة؛ تُسجَّل اللمسات
                         (t1_any …) للمقارنة بأرقام الدورة فقط
            | no_data  — لا شموع بعد الزناد أو خطة بلا مسافة
            | None     — final=False (مراقبة حية) والصفقة ما زالت قائمة عند آخر شمعة متاحة
    exit_reason: t1 | price_stop (خلف الذيل) | hard_stop (درع الـ IB) | close_stop | eod
    """
    d, entry, unit, risk = plan.direction, plan.entry, plan.unit, plan.risk
    bars = to_et_index(bars)
    after = bars[bars.index >= trigger_time]
    day = day or trigger_time.date()
    exit_cut = session_end_min(day) - TIME_EXIT_MIN

    def fav(px: float) -> float:
        """المسافة مع الصفقة (موجبة = ربح)."""
        return (px - entry) * d

    res = {
        "status": None, "exit_reason": None, "exit_price": None, "exit_time": None,
        "minutes_to_exit": None, "r_real": None,
        "mfe_u": 0.0, "mae_u": 0.0,                                   # قبل الخروج
        "t1_any": False, "t2_any": False, "hard_any": False,          # لمس في أي وقت حتى نهاية الجلسة
        "t2_after_t1": False, "ext_after_t1_u": None,                 # بعد الهدف
        "t1_after_stop": False, "adv_after_stop_u": None, "fav_after_stop_u": None,   # بعد الوقف
        "eod_close": None, "eod_r": None, "bars": int(len(after)),
    }
    if unit <= 0 or risk <= 0 or (len(after) == 0 and final):
        res["status"] = "no_data"
        return res
    if len(after) == 0:
        return res
    tradable = plan.has_room
    if not tradable:
        res["status"] = "no_room"
        res["t1_any"] = fav(plan.t1) <= 0                 # إغلاق الزناد نفسه بلغ الهدف؟
        res["t2_any"] = fav(plan.t2) <= 0
    stop_reason = "price_stop" if plan.stop_kind == "price" else "hard_stop"

    def close_out(status: str, reason: str, px: float, ts: pd.Timestamp) -> None:
        t_exit = bar_close(ts)
        res.update(status=status, exit_reason=reason, exit_price=px, exit_time=t_exit,
                   minutes_to_exit=int((t_exit - trigger_time).total_seconds() // 60),
                   r_real=fav(px) / risk)

    mfe = mae = 0.0
    post_fav: Optional[float] = None       # أبعد مسافة مع الصفقة بعد الخروج
    post_adv: Optional[float] = None       # أبعد مسافة ضدها بعد الخروج
    for ts, h, l, c in zip(after.index, after["High"].values, after["Low"].values, after["Close"].values):
        h, l, c = float(h), float(l), float(c)
        rel = _minute_of_day(ts) - OPEN_MIN
        best, worst = (h, l) if d > 0 else (l, h)
        hit_ref = fav(worst) <= fav(plan.hard_stop)       # بلغ مرجع المخاطرة (الضفة الثانية · خلف الذيل …)
        hit_hard = hit_ref and plan.hard_touch            # … وهو وقف باللمس في هذه الحالة
        hit_t1 = fav(best) >= fav(plan.t1)
        hit_t2 = fav(best) >= fav(plan.t2)
        res["t1_any"] |= hit_t1
        res["t2_any"] |= hit_t2
        res["hard_any"] |= hit_ref
        if not tradable:
            continue

        if res["status"] is None:
            if hit_hard:
                mae = min(mae, fav(plan.hard_stop))
                close_out("stopped", stop_reason, plan.hard_stop, ts)
                post_adv = fav(worst)                 # ما زاد في شمعة الوقف نفسها يُحسب استمرارًا
            elif hit_t1:
                mfe = max(mfe, fav(plan.t1))
                mae = min(mae, fav(worst))
                close_out("hit_t1", "t1", plan.t1, ts)
                post_fav = fav(best)                  # ما زاد في شمعة الهدف نفسها يُحسب تمددًا
                res["t2_after_t1"] |= hit_t2
            else:
                mfe = max(mfe, fav(best))
                mae = min(mae, fav(worst))
                judged = plan.stop_kind == "close" and (rel + BAR_MIN) % max(plan.stop_tf, BAR_MIN) == 0
                if judged and fav(c) <= fav(plan.stop_level):
                    close_out("stopped", "close_stop", c, ts)
                elif _minute_of_day(ts) + BAR_MIN >= exit_cut:
                    close_out("time_exit", "eod", c, ts)
            continue

        # ── بعد الخروج: حتى نهاية الجلسة ──
        post_fav = fav(best) if post_fav is None else max(post_fav, fav(best))
        post_adv = fav(worst) if post_adv is None else min(post_adv, fav(worst))
        if res["status"] == "hit_t1":
            res["t2_after_t1"] |= hit_t2
        elif res["status"] == "stopped":
            res["t1_after_stop"] |= hit_t1

    last_ts = after.index[-1]
    last_close = float(after["Close"].iloc[-1])
    res["eod_close"], res["eod_r"] = last_close, fav(last_close) / risk
    if not tradable:
        return res
    res["mfe_u"], res["mae_u"] = mfe / unit, mae / unit
    if res["status"] is None:
        if not final:
            return res
        # الشموع انتهت قبل نافذة الخروج (جلسة لم تكتمل أو بيانات ناقصة): خروج على آخر إغلاق
        close_out("time_exit", "eod", last_close, last_ts)
    exit_fav = fav(res["exit_price"])
    if res["status"] == "hit_t1":
        res["ext_after_t1_u"] = max((post_fav if post_fav is not None else exit_fav) - exit_fav, 0.0) / unit
    elif res["status"] == "stopped":
        res["adv_after_stop_u"] = max(exit_fav - (post_adv if post_adv is not None else exit_fav), 0.0) / unit
        res["fav_after_stop_u"] = max((post_fav if post_fav is not None else exit_fav) - exit_fav, 0.0) / unit
    return res
