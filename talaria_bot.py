"""
Talaria Bot — يربط محرك تالاريا (talaria.py) بالبوت: المسح، الإرسال، المراقبة، والقياس.

يعمل حين bot_config.strategy = 'talaria' (وجدول talaria_events موجود — الهجرة 003). عندها
يتوقف المسح القديم في main.scan()، وتبقى الصفقات القديمة المفتوحة عند price_monitor حتى تُغلق.

الدورة (خيط واحد، كل 20 ثانية):
  • عند كل حدّ 5 دقائق + مهلة: جلب شموع 5m المغلقة لكل الرموز، مسح الجلسة، وتسجيل كل حالة
    جديدة من الحالات الست في talaria_events (المفتاح الفريد يمنع الازدواج). ثم لكل حالة:
      مصدر الشموع للمسح: SIP (كل البورصات) لكل شمعة عمرها 16 دقيقة أو أكثر — الصناديق ومستويات
      الأمس ومدخلات نوع اليوم — و IEX لآخر الشموع (منها شمعة الزناد). IEX بورصة وحدة فذيولها
      أقصر، فصناديقها أضيق من السوق (13 من 89 كسر مرسل ما كانت كسر على SIP). SIP يفشل → IEX كله
      مثل قبل. مصدر كل حدث ومستوياته على المصدرين في notes. المراقبة والخروج والتسوية على IEX.
      تُرسَل إن وافقت القواعد → رسالة Telegram + صف في signals (entry_type = 'TLR <الحالة>')
      وإلا تبقى صامتة (state=shadow مع السبب) وتُقاس نتيجتها مثل المرسَلة.
  • كل دورة: الصفقات المفتوحة بسعر آخر صفقة — لمس الهدف الأول، ولمس الوقف حيث يضعه المنهج
    وقفًا باللمس (خلف الذيل في 4.2 والفخ و S3، ودرع الجهة الثانية في 3.1)، والخروج الزمني قبل
    نهاية الجلسة بربع ساعة. الوقف بالإغلاق العائد يُحكم من الشموع المغلقة عند كل حدّ — وهو
    الوقف الوحيد في 4.1 و S2 («الذيل كذبة والإغلاق هو الحكم»).
  • بعد الخروج: يُلتقط سعر العقد «ماذا لو» حين يبلغ السعر T2 بعد الهدف، أو T1 بعد الوقف،
    وقبل نهاية الجلسة.
  • بعد نهاية الجلسة: تسوية كل أحداث اليوم من الشموع (talaria.evaluate) — النتيجة على السهم،
    أقصى حركة مع الصفقة وضدها، التمدد بعد الهدف، وما جرى بعد الوقف.

سياسة القياس: الصفقة تُحسب مغلقة عند الهدف الأول (ربح العقد يُؤخذ هناك)، والتمدد بعده يُسجَّل.
إعادة التشغيل: الحقيقة كلها في الصفوف؛ الذاكرة تخزين مؤقت فقط. حالة ظهرت والبوت متوقف تُسجَّل
صامتة بسبب stale ولا تُرسل متأخرة.
الرجوع إلى الاستراتيجية القديمة: لا مسح ولا إشارات، وصفقات تالاريا المفتوحة تُراقب حتى تُغلق (_drain).
"""

from __future__ import annotations

import datetime as dt
import json
import os
import threading
import time
from typing import Dict, List, Optional, Tuple

import pandas as pd
import pytz

import config
import db
import data_client as dc
import entry_gate as eg
import talaria as T
from telegram_bot import send, send_with_id

ET                = pytz.timezone("America/New_York")
POLL_SECONDS      = 20
BAR_GRACE_SEC     = 20          # مهلة بعد إغلاق الشمعة قبل جلبها (توفّر IEX خلال ثوانٍ)
BAR_RETRY_SEC     = 100         # شمعة لم تصل بعد: يُعاد الجلب كل دورة حتى هذه المهلة من إغلاقها
MAX_SEND_LAG_SEC  = 240         # حالة عمرها أكثر من 4 دقائق لا تمثّل لحظة الدخول → لا تُرسل
CONFIG_TTL        = 120
CONFIG_RETRY      = 20          # قراءة المفتاح فشلت: إعادة بعد 20 ثانية — والقيمة المعروفة تبقى
STRATEGIES        = ("talaria", "legacy")
READY_RETRY_SEC   = 600
ENTRY_PREFIX      = "TLR "
HISTORY_PERIOD    = "30d"       # ~21 جلسة: تكفي مسطرة 14 جلسة
TODAY_PERIOD      = "1d"
SETTLE_PERIOD     = "7d"
SETTLE_LOOKBACK   = 6           # أيام: أحداث لم تُسوَّ (بعد توقف) تُسوّى ما دامت شموعها متاحة
ENTRY_CUTOFF_MIN  = 15 * 60     # لا إشارات جديدة بعد 15:00 (ونصف الجلسة: قبل نهايتها بساعة)
MONITOR_AFTER_MIN = 30          # المراقبة تستمر نصف ساعة بعد الإغلاق (صفقة بقيت بعد توقف) ثم تنام
WARM_BEFORE_MIN   = 15          # مسطرة كل رمز تُجلب قبل الافتتاح بربع ساعة حتى لا تؤخّر أول إشارة
SETTLE_WAIT_MIN   = 30          # شموع الجلسة الناقصة تُنتظر نصف ساعة بعد الإغلاق ثم يُحكم بالمتاح
DECIDED           = ("hit_t1", "hit_t2", "stopped", "manual_exit")
WATCHLIST_FILE    = os.path.join(os.path.dirname(os.path.abspath(__file__)), "watchlist.json")

SETUP_NO   = {"4.1": 1, "4.2": 2, "3.1": 3, "TRAP": 4, "S2": 5, "S3": 6}
SETUP_NAME = {
    "4.1":  "كسر نطاق أول ربع ساعة بإغلاق 5 دقائق",
    "4.2":  "كسر كاذب لنطاق أول ربع ساعة",
    "3.1":  "كسر نطاق أول ساعة بإغلاق 5 دقائق",
    "TRAP": "فخ الجهة الثانية لنطاق أول ساعة",
    "S2":   "أمس ضيّق وإغلاق خلف قمته أو قاعه",
    "S3":   "أمس عريض: ذيل خلف قمته أو قاعه ثم إغلاق داخله",
}
REASON_AR = {
    "against_bias": "عكس اتجاه اليوم", "late": "بعد نافذة الظهر", "not_narrow": "الأمس ليس ضيّقاً",
    "no_room": "الشمعة أكلت المسافة إلى الهدف الأول", "drift": "السعر أكل المسافة قبل الإرسال",
    "against_compass": "عكس البوصلة", "not_wide": "الأمس ليس عريضاً", "no_context": "لا مسطرة بعد",
    "stale": "ظهرت والبوت متوقف", "after_cutoff": "بعد آخر وقت للدخول", "paused": "البوت موقوف يدوياً",
    "loss_limit": "حد الخسارة اليومي", "correlated": "رمز مرتبط أُرسل قبله", "open_signal": "صفقة مفتوحة على الرمز",
    "target_passed": "السعر تجاوز الهدف قبل الإرسال", "stop_passed": "السعر تجاوز الوقف قبل الإرسال",
    "contract_cost": "العقد أغلى من السقف", "no_price": "لا سعر لحظي", "send_failed": "فشل الإرسال",
    "sip_late": "ظهرت بعد ما وصلت شموع SIP (IEX ما شافها وقتها)",
}

# ─── حالة الخيط (تخزين مؤقت — لا حقيقة في الذاكرة) ───────────────────────────
_last_boundary: Optional[pd.Timestamp] = None
_cfg_cache: dict = {"ts": 0.0, "strategy": "unknown"}
_ready_cache: dict = {"ts": 0.0, "ok": False}
_prev_cache: Dict[str, Tuple[dt.date, List[T.SessionSummary]]] = {}
_hist_feed: Dict[str, str] = {}                                     # مصدر مسطرة كل رمز اليوم: sip | iex
_prev_iex_cache: Dict[str, Tuple[dt.date, List[T.SessionSummary]]] = {}   # مسطرة IEX للمقارنة فقط
_sip_cache: dict = {"boundary": None, "frames": {}}                 # شموع SIP اليوم — جلبة وحدة لكل حدّ 5 دقائق
_iex_diff_logged: set = set()                                       # (رمز، يوم، حالة، اتجاه) طُبع فرقها مع IEX
_seen: set = set()                  # (symbol, date, setup, direction) عولجت في هذا التشغيل
_ev_cache: Dict[int, dict] = {}     # حدث كل صفقة مفتوحة (خطتها ثابتة بعد الإرسال) — يُجلب مرة
_ev_miss: Dict[int, float] = {}
_bar1_cache: Dict[str, Tuple[float, Optional[pd.DataFrame]]] = {}   # آخر شمعتَي دقيقة لكل رمز (30 ثانية)
_mfe: dict = {}
_mae: dict = {}
_hi_px: dict = {}
_lo_px: dict = {}
_vix_cache: dict = {"ts": 0.0, "value": 0.0}
_last_settle: float = 0.0
_last_warm: float = 0.0
_drain_at: float = 0.0              # وضع التصريف: موعد الفحص التالي حين لا صفقات تالاريا مفتوحة
_tick_t0: float = 0.0               # بداية الدورة الحالية (ساعة رتيبة) — لقياس تأخير الرسالة الحقيقي
_halt_notified_date: str = ""


# ─── أدوات ────────────────────────────────────────────────────────────────────

def _now_et() -> pd.Timestamp:
    return pd.Timestamp.now(tz=ET)


def _iso(ts) -> Optional[str]:
    if ts is None:
        return None
    return eg.to_et(ts).tz_convert("UTC").strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse(s) -> Optional[pd.Timestamp]:
    if s is None or s == "":
        return None
    try:
        t = pd.Timestamp(s)
        return (t.tz_localize("UTC") if t.tzinfo is None else t).tz_convert(ET)
    except Exception:
        return None


def _num(x, nd: int = 4):
    """رقم قابل للتخزين (أو None)."""
    try:
        if x is None:
            return None
        v = float(x)
        return None if v != v or v in (float("inf"), float("-inf")) else round(v, nd)
    except Exception:
        return None


def _dir_txt(d: int) -> str:
    return "call" if d > 0 else "put"


def _dir_int(direction: str) -> int:
    return 1 if direction == "call" else -1


def is_talaria(sig: dict) -> bool:
    """هل هذا الصف في signals إشارة تالاريا؟ (price_monitor يتركها لهذا الملف)."""
    return str(sig.get("entry_type") or "").startswith(ENTRY_PREFIX)


def strategy() -> str:
    """
    bot_config.strategy (cache دقيقتان): 'talaria' · 'legacy' (وهو المعنى حين لا يوجد المفتاح)
    · 'unknown' قبل أول قراءة ناجحة. قراءة فاشلة (انقطاع عابر) لا تقلب الاستراتيجية: تبقى آخر
    قيمة معروفة ويُعاد الطلب بعد 20 ثانية — فلا تخرج إشارة قديمة لأن Supabase تأخر في الرد.
    كلا المسارين يسأل هنا: main.scan() يعمل فقط حين 'legacy'، وتالاريا فقط حين 'talaria'.
    """
    now = time.time()
    if now - float(_cfg_cache["ts"]) < CONFIG_TTL:
        return str(_cfg_cache["strategy"])
    try:
        ok, val = db.get_config_checked("strategy")
    except Exception:
        ok, val = False, None
    if ok:
        _cfg_cache["strategy"] = (val or "legacy").strip().lower()
        _cfg_cache["ts"] = now
    else:
        _cfg_cache["ts"] = now - CONFIG_TTL + CONFIG_RETRY
    return str(_cfg_cache["strategy"])


def strategy_name() -> str:
    """اسم الاستراتيجية الحالية للعرض."""
    s = strategy()
    return {"talaria": "تالاريا", "legacy": "القديمة (ICT)", "unknown": "لم تُقرأ بعد"}.get(s, f"غير معروفة ({s}) — لا إشارات")


def _ready() -> bool:
    now = time.time()
    if _ready_cache["ok"] or now - float(_ready_cache["ts"]) < READY_RETRY_SEC:
        return bool(_ready_cache["ok"])
    _ready_cache["ts"] = now
    try:
        _ready_cache["ok"] = bool(db.talaria_ready())
    except Exception:
        _ready_cache["ok"] = False
    return bool(_ready_cache["ok"])


def active() -> bool:
    """تالاريا هي الاستراتيجية الحية (والمسح القديم متوقف)."""
    return strategy() == "talaria" and db.is_configured()


def _watchlist() -> List[str]:
    """قائمة البوت نفسها: watchlist.json إن وُجد بجانب الكود (كما في main._load_watchlist)، وإلا config.WATCHLIST."""
    if os.path.exists(WATCHLIST_FILE):
        try:
            with open(WATCHLIST_FILE, encoding="utf-8") as f:
                wl = [str(s).strip().upper() for s in json.load(f) if str(s).strip()]
            if wl:
                return wl
        except Exception:
            pass
    return list(config.WATCHLIST)


def symbols() -> List[str]:
    """رموز تالاريا: bot_config.talaria_symbols إن ضُبط، وإلا قائمة البوت — ناقص disabled_assets."""
    raw = ""
    try:
        raw = db.get_config("talaria_symbols", "") or ""
    except Exception:
        raw = ""
    syms = [s.strip().upper() for s in raw.split(",") if s.strip()] or _watchlist()
    try:
        disabled = {d.strip().upper() for d in (db.get_config("disabled_assets", "") or "").split(",") if d.strip()}
    except Exception:
        disabled = set()
    return [s for s in syms if s not in disabled]


def _group(sym: str) -> Optional[int]:
    for i, grp in enumerate(config.CORRELATED_GROUPS):
        if sym in grp:
            return i
    return None


def _today_realized_r(today: str) -> float:
    try:
        total = 0.0
        for s in db.get_all_signals(limit=300):
            if str(s.get("outcome_time") or s.get("created_at", ""))[:10] != today:
                continue
            if s.get("status") in DECIDED:
                total += float(s.get("r_multiple") or 0)
        return round(total, 2)
    except Exception:
        return 0.0


def _loss_limit_hit(now: pd.Timestamp) -> bool:
    """حد الخسارة اليومي نفسه (max_daily_loss_r) — يوقف الإرسال لا التسجيل."""
    global _halt_notified_date
    try:
        limit = float(db.get_config("max_daily_loss_r", "-3.0"))
    except Exception:
        limit = -3.0
    today = now.strftime("%Y-%m-%d")
    day_r = _today_realized_r(today)
    if day_r > limit:
        return False
    if _halt_notified_date != today:
        _halt_notified_date = today
        send(f"🛑 توقّف الإرسال — حد الخسارة اليومي\n{'━'*26}\n"
             f"خسارة اليوم: {day_r}R (الحد: {limit}R)\n"
             f"الحالات الجديدة تُسجَّل صامتة حتى الغد\n{'━'*26}",
             config.TELEGRAM_TOKEN, config.TELEGRAM_CHAT_ID)
    return True


def _vix() -> float:
    now = time.time()
    if now - float(_vix_cache["ts"]) < 600 and _vix_cache["value"]:
        return float(_vix_cache["value"])
    try:
        from analyzer import get_vix
        _vix_cache["value"] = float(get_vix())
    except Exception:
        _vix_cache["value"] = 0.0
    _vix_cache["ts"] = now
    return float(_vix_cache["value"])


# ─── البيانات ─────────────────────────────────────────────────────────────────

def _fetch(syms: List[str], period: str) -> Dict[str, pd.DataFrame]:
    frames: Dict[str, pd.DataFrame] = {}
    try:
        frames = dc.get_bars_batch(syms, "5m", period) or {}
    except Exception as e:
        print(f"  [talaria] batch 5m: {e}")
    out: Dict[str, pd.DataFrame] = {}
    for s in syms:
        df = frames.get(s)
        if df is None or len(df) == 0:
            try:
                df = dc.get_bars(s, "5m", period)
            except Exception as e:
                print(f"  [talaria] 5m {s}: {e}")
                df = None
        if df is not None and len(df):
            out[s] = df.sort_index()
    return out


def _summaries(df: Optional[pd.DataFrame], today: dt.date) -> List[T.SessionSummary]:
    if df is None or len(df) == 0:
        return []
    return [T.summarize(day, bars) for day, bars in T.split_sessions(df) if day < today]


def _sip_bars(syms: List[str], period: str) -> Dict[str, pd.DataFrame]:
    """SIP المتأخر (data_client.get_bars_sip). أي فشل → {} والمستدعي يرجع لـ IEX."""
    try:
        return dc.get_bars_sip(list(syms), "5m", period) or {}
    except Exception as e:
        print(f"  [talaria] sip: {e}")
        return {}


def _history(symbol: str, today: dt.date) -> List[T.SessionSummary]:
    """
    ملخّص الجلسات المكتملة قبل اليوم (يُجلب مرة في اليوم لكل رمز): مستويات الأمس ومسطرة نوع اليوم.
    من SIP أولًا (كلها أقدم من 15 دقيقة)، و IEX إن فشل SIP أو نقص.
    """
    cached = _prev_cache.get(symbol)
    if cached and cached[0] == today:
        return cached[1]
    prev: List[T.SessionSummary] = []
    feed = "sip"
    try:
        prev = _summaries(_sip_bars([symbol], HISTORY_PERIOD).get(symbol), today)
    except Exception as e:
        print(f"  [talaria] history sip {symbol}: {e}")
        prev = []
    if len(prev) < T.MIN_AVG_N:
        feed = "iex"
        try:
            prev = _summaries(dc.get_bars(symbol, "5m", HISTORY_PERIOD), today)
        except Exception as e:
            print(f"  [talaria] history {symbol}: {e}")
            prev = []
    if len(prev) >= T.MIN_AVG_N:
        _prev_cache[symbol] = (today, prev)
        _hist_feed[symbol] = feed
    return prev


def _history_iex(symbol: str, today: dt.date) -> List[T.SessionSummary]:
    """مسطرة IEX — للمقارنة «لو كان IEX وحده» فقط. لو المسطرة الأساسية IEX أصلًا، هي نفسها."""
    if _hist_feed.get(symbol) != "sip":
        return _history(symbol, today)
    cached = _prev_iex_cache.get(symbol)
    if cached and cached[0] == today:
        return cached[1]
    prev: List[T.SessionSummary] = []
    try:
        prev = _summaries(dc.get_bars(symbol, "5m", HISTORY_PERIOD), today)
    except Exception as e:
        print(f"  [talaria] history iex {symbol}: {e}")
    if len(prev) >= T.MIN_AVG_N:
        _prev_iex_cache[symbol] = (today, prev)
    return prev


def _fetch_sip(syms: List[str], now: pd.Timestamp) -> Dict[str, pd.DataFrame]:
    """شموع SIP لليوم — جلبة وحدة لكل حدّ 5 دقائق (الشموع القديمة ما تتغيّر داخل الحدّ)."""
    boundary = eg.floor_5m(now)
    if _sip_cache["boundary"] != boundary:
        _sip_cache.update(boundary=boundary, frames=_sip_bars(syms, TODAY_PERIOD))
    return _sip_cache["frames"]


def _merge_sip(iex: pd.DataFrame, sip: Optional[pd.DataFrame],
               now: pd.Timestamp) -> Tuple[pd.DataFrame, pd.Series]:
    """
    شموع الجلسة للمسح: SIP لكل شمعة انتهت قبل «الآن − SIP_DELAY_MIN» وموجودة في SIP، و IEX لغيرها
    (آخر الشموع، ومنها شمعة الزناد). يُرجع (الشموع، مصدر كل شمعة sip|iex). نفس شموع IEX بالعدد والوقت.
    """
    src = pd.Series("iex", index=iex.index, dtype=object)
    if sip is None or len(sip) == 0 or len(iex) == 0:
        return iex, src
    cols = [c for c in ("Open", "High", "Low", "Close", "Volume") if c in iex.columns and c in sip.columns]
    cut = now - pd.Timedelta(minutes=dc.SIP_DELAY_MIN)
    s = sip.reindex(iex.index)
    use = ((iex.index + pd.Timedelta(minutes=T.BAR_MIN)) <= cut) & \
        s[["Open", "High", "Low", "Close"]].notna().all(axis=1).to_numpy()
    if not use.any():
        return iex, src
    out = iex.copy()
    out.loc[use, cols] = s.loc[use, cols].to_numpy()
    src[use] = "sip"
    return out, src


_BOX = {"4.1": "or", "4.2": "or", "3.1": "ib", "TRAP": "ib", "S2": "y", "S3": "y"}


def _feed_of(values) -> Optional[str]:
    vals = set(values)
    if not vals:
        return None
    return vals.pop() if len(vals) == 1 else "mixed"


def _levels(scan: T.SessionScan) -> dict:
    ctx = scan.ctx
    has = ctx is not None and ctx.has_y
    return {"or": [_num(scan.or_high), _num(scan.or_low)] if scan.or_done else None,
            "ib": [_num(scan.ib_high), _num(scan.ib_low)] if scan.ib_done else None,
            "y": [_num(ctx.y_high), _num(ctx.y_low)] if has else None}


def _feed_note(sym: str, scan: T.SessionScan, e: T.Event, src: pd.Series,
               scan_iex: Optional[T.SessionScan]) -> dict:
    """
    مصدر الحدث للقياس (notes): مصدر صندوقه (sip | iex | mixed)، ومصدر شمعة الزناد، والمستويات
    المستخدمة، ومستويات IEX وحده، وهل IEX وحده كان يعطي نفس الحالة بنفس الشمعة.
    """
    rel = (src.index.hour * 60 + src.index.minute) - T.OPEN_MIN
    feeds = {"or": _feed_of(src[rel < T.OR_MIN]) if scan.or_done else None,      # صندوق ما اكتمل = None
             "ib": _feed_of(src[rel < T.IB_MIN]) if scan.ib_done else None,
             "y": _hist_feed.get(sym, "iex")}
    mins = T.JUDGE_MIN if e.setup in ("S2", "S3") else T.BAR_MIN
    trig = src[(src.index >= e.time - pd.Timedelta(minutes=mins)) & (src.index < e.time)]
    same, iex_time = True, _iso(e.time)
    if scan_iex is not None:
        twins = [x for x in T.tradeable(scan_iex) if x.setup == e.setup and x.direction == e.direction]
        iex_time = _iso(twins[0].time) if twins else None
        same = bool(twins) and twins[0].time == e.time
    box = _BOX.get(e.setup, "or")
    return {"box": box, "box_feed": feeds[box], "feeds": feeds, "trigger_feed": _feed_of(trig),
            "sip_delay_min": dc.SIP_DELAY_MIN, "levels": _levels(scan),
            "levels_iex": _levels(scan_iex) if scan_iex is not None else _levels(scan),
            "iex_only_same": same, "iex_only_time": iex_time}


def _warm(today: dt.date) -> None:
    """قبل أول مسح: يجلب مسطرة الرموز التي لم تُجلب اليوم (محاولة كل دقيقتين على الأكثر)."""
    global _last_warm
    if time.time() - _last_warm < 120:
        return
    _last_warm = time.time()
    for sym in symbols():
        cached = _prev_cache.get(sym)
        if not cached or cached[0] != today:
            _history(sym, today)


def _session_bars(df: pd.DataFrame, day: dt.date, now: pd.Timestamp) -> Optional[pd.DataFrame]:
    """شموع جلسة اليوم المغلقة فقط."""
    closed = eg.closed_bars(df, now, grace_sec=BAR_GRACE_SEC)
    for d, bars in T.split_sessions(closed):
        if d == day:
            return bars
    return None


# ─── الحلقة ───────────────────────────────────────────────────────────────────

def start() -> None:
    """يُشغَّل مرة واحدة عند بدء البوت. الخيط يبقى خاملاً ما دامت الاستراتيجية ليست تالاريا."""
    if not db.is_configured():
        print("  [talaria] Supabase غير مضبوط — تالاريا معطّلة")
        return
    threading.Thread(target=_loop, daemon=True).start()
    print(f"  [talaria] الخيط بدأ — الاستراتيجية الحالية: {strategy()}")


def _loop() -> None:
    warned = False
    while True:
        try:
            if active():
                if _ready():
                    warned = False
                    _tick()
                elif not warned:
                    warned = True
                    msg = ("⚠️ تالاريا مفعّلة لكن جدول talaria_events غير موجود.\n"
                           "نفّذ migrations/003_talaria.sql في Supabase. لا إشارات حتى ذلك.")
                    print("  [talaria] " + msg.replace("\n", " "))
                    send(msg, config.TELEGRAM_TOKEN, config.TELEGRAM_CHAT_ID)
            else:
                _drain()
        except Exception as e:
            print(f"  [talaria] tick error: {e}")
        time.sleep(POLL_SECONDS)


def _drain(now: Optional[pd.Timestamp] = None) -> None:
    """
    الاستراتيجية ليست تالاريا (رجوع إلى legacy): لا مسح ولا إشارات جديدة — لكن صفقات تالاريا التي
    ما زالت مفتوحة تُراقب حتى تُغلق (price_monitor لا يديرها)، وما لم يُسوَّ من أحداثها يُسوّى.
    بلا صفقات مفتوحة: فحص خفيف كل 5 دقائق.
    """
    global _drain_at
    if time.time() < _drain_at:
        return
    if not _ready():                               # الجدول غير موجود: تالاريا لم تُستخدم
        _drain_at = time.time() + READY_RETRY_SEC
        return
    now = now if now is not None else _now_et()
    if _open_talaria():
        _tick(now, scan=False)
        return
    _drain_at = time.time() + 300
    _settle(now)


def _has_bar(df: Optional[pd.DataFrame], ts: pd.Timestamp) -> bool:
    try:
        return df is not None and len(df) > 0 and bool((df.index == ts).any())
    except Exception:
        return False


def _tick(now: Optional[pd.Timestamp] = None, scan: bool = True) -> None:
    """scan=False: مراقبة وتسوية فقط (وضع التصريف بعد الرجوع إلى الاستراتيجية القديمة)."""
    global _last_boundary, _last_settle, _tick_t0
    _tick_t0 = time.monotonic()
    now = now if now is not None else _now_et()
    today = now.date()
    session_day = T.is_session_day(today)
    end_min = T.session_end_min(today)
    minute = now.hour * 60 + now.minute

    if scan and session_day and T.OPEN_MIN - WARM_BEFORE_MIN <= minute < T.OPEN_MIN + T.OR_MIN:
        _warm(today)

    frames: Dict[str, pd.DataFrame] = {}
    boundary = eg.floor_5m(now)
    waited = (now - boundary).total_seconds()
    due = waited >= BAR_GRACE_SEC and (_last_boundary is None or boundary > _last_boundary)
    in_session = session_day and T.OPEN_MIN + T.OR_MIN <= minute <= end_min + 1
    if due and in_session:
        syms = symbols()
        frames = _fetch(syms, TODAY_PERIOD)
        if scan:
            _scan(now, syms, frames)
        _judge_open_from_bars(now, frames)
        _post_exit(now, frames)
        # الشمعة التي أغلقت للتو قد تتأخر ثوانيَ عند المصدر. يُعاد الجلب كل دورة حتى تصل لكل الرموز
        # (أو تمضي المهلة) — وإلا اكتُشفت الحالة بعد خمس دقائق وحُسبت متأخرة فلم تُرسل.
        just_closed = boundary - pd.Timedelta(minutes=T.BAR_MIN)
        if waited >= BAR_RETRY_SEC or all(_has_bar(frames.get(s), just_closed) for s in syms):
            _last_boundary = boundary
    elif due:
        _last_boundary = boundary

    # المراقبة داخل الجلسة ونصف ساعة بعدها فقط — خارجها لا شيء يتحرك، ولا استعلامات بلا داعٍ
    if session_day and T.OPEN_MIN <= minute <= end_min + MONITOR_AFTER_MIN:
        _monitor(now)

    # التسوية: كل 5 دقائق بعد نهاية الجلسة (وخارجها)، وكل نصف ساعة أثناءها لما بقي من أيام سابقة
    in_hours = session_day and T.OPEN_MIN <= minute < end_min + 2
    if time.time() - _last_settle >= (1800 if in_hours else 300):
        _last_settle = time.time()
        _settle(now)


# ─── المسح والإرسال ───────────────────────────────────────────────────────────

def _scan(now: pd.Timestamp, syms: List[str], frames: Dict[str, pd.DataFrame]) -> None:
    today = now.date()
    for k in [k for k in _seen if k[1] != today]:
        _seen.discard(k)
    for k in [k for k in _iex_diff_logged if k[1] != today]:
        _iex_diff_logged.discard(k)
    found: List[Tuple[str, T.SessionScan, T.Event, pd.DataFrame, dict]] = []
    sip_frames = _fetch_sip(syms, now)
    for sym in syms:
        df = frames.get(sym)
        if df is None:
            continue
        try:
            bars = _session_bars(df, today, now)              # IEX: للعقد والإرسال كما كان
            if bars is None or len(bars) == 0:
                continue
            merged, src = _merge_sip(bars, sip_frames.get(sym), now)
            hist = _history(sym, today)
            scan = T.scan_day(today, merged, hist)
            uses_sip = bool((src == "sip").any()) or _hist_feed.get(sym) == "sip"
            scan_iex = T.scan_day(today, bars, _history_iex(sym, today)) if uses_sip else None
            if scan_iex is not None:
                _log_iex_only(sym, today, scan, scan_iex)
            for e in T.tradeable(scan):
                if (sym, today, e.setup, e.direction) not in _seen:
                    note = {}
                    try:
                        note = _feed_note(sym, scan, e, src, scan_iex)
                    except Exception as ex:
                        print(f"  [talaria] feed note {sym}: {ex}")
                    found.append((sym, scan, e, bars, note))
        except Exception as ex:
            print(f"  [talaria] scan {sym}: {ex}")
    # الكامل قبل النصف، ثم الأقدم — حتى يأخذ الأقوى مكانه في مجموعة الارتباط
    found.sort(key=lambda x: (0 if x[2].size == "full" else 1 if x[2].size == "half" else 2, x[2].time))
    sent_groups: set = set()
    for sym, scan, e, bars, note in found:
        try:
            _handle(now, sym, scan, e, bars, df_source=str(frames[sym].attrs.get("source", "")),
                    sent_groups=sent_groups, notes=note)
        except Exception as ex:
            print(f"  [talaria] handle {sym} {e.setup}: {ex}")


def _log_iex_only(sym: str, today: dt.date, scan: T.SessionScan, scan_iex: T.SessionScan) -> None:
    """حالة يعطيها IEX وحده وما يعطيها المسح بصناديق SIP (كسر كاذب انشال) — سطر في السجل مرة وحدة."""
    mine = {(e.setup, e.direction, e.time) for e in T.tradeable(scan)}
    for e in T.tradeable(scan_iex):
        key = (sym, today, e.setup, e.direction)
        if (e.setup, e.direction, e.time) in mine or key in _iex_diff_logged:
            continue
        _iex_diff_logged.add(key)
        print(f"  [talaria] IEX وحده: {sym} {e.setup} {_dir_txt(e.direction)} شمعة {_iso(e.time)} — "
              f"ما طلعت بصناديق SIP")


def _event_payload(sym: str, scan: T.SessionScan, e: T.Event, now: pd.Timestamp,
                   notes: Optional[dict] = None) -> dict:
    ctx, p = scan.ctx, e.plan
    has = ctx is not None and ctx.has_y
    open_ts = e.time.normalize() + pd.Timedelta(minutes=T.OPEN_MIN)
    return {
        "symbol": sym, "session_date": scan.date.isoformat(), "setup": e.setup,
        "direction": _dir_txt(e.direction), "label": e.label, "trigger_ts": _iso(e.time),
        "minutes_from_open": int((e.time - open_ts).total_seconds() // 60),
        "state": "new", "size": e.size,
        "day_type": ctx.day_type if ctx is not None else "NA",
        "day_tag": (ctx.tag or None) if ctx is not None else None,
        "bias": ctx.bias if has else None, "c_dir": ctx.c_dir if has else None,
        "col_ok": bool(ctx.col_ok) if has else None, "in_day": bool(ctx.in_day) if has else None,
        "rr": _num(ctx.rr) if has else None, "gr": _num(ctx.gr) if has else None,
        "g_dir": ctx.g_dir if has else None,
        "or_r": _num(scan.or_ratio), "ib_r": _num(scan.ib_ratio),
        "avg_range": _num(ctx.avg) if has else None,
        "day_open": _num(ctx.open) if ctx is not None else None,
        "y_high": _num(ctx.y_high) if has else None, "y_low": _num(ctx.y_low) if has else None,
        "y_close": _num(ctx.y_close) if has else None,
        "entry_ref": _num(p.entry), "stop_kind": p.stop_kind, "stop_level": _num(p.stop_level),
        "stop_tf": int(p.stop_tf), "hard_stop": _num(p.hard_stop), "hard_touch": bool(p.hard_touch),
        "t1": _num(p.t1), "t2": _num(p.t2), "unit": _num(p.unit), "reach": _num(p.reach),
        "rr_plan": _num(p.rr, 3),
        "detected_at": _iso(now),
        "notes": notes or None,
    }


def _block_reason(now: pd.Timestamp, sym: str, e: T.Event, sent_groups: set) -> Optional[str]:
    """سبب عدم الإرسال، أو None إن كانت الحالة تُرسل."""
    if e.size is None:
        return e.reason or "against_bias"
    if (now - e.time).total_seconds() > MAX_SEND_LAG_SEC:
        return "stale"
    end_min = T.session_end_min(now.date())
    cutoff = min(ENTRY_CUTOFF_MIN, end_min - 60)
    if e.time.hour * 60 + e.time.minute > cutoff:
        return "after_cutoff"
    if db.get_config("bot_paused", "0") == "1":
        return "paused"
    if _loss_limit_hit(now):
        return "loss_limit"
    if db.has_open_signal(sym):
        return "open_signal"
    grp = _group(sym)
    if grp is not None:
        # رمزان يتحركان معاً (QQQ/SPY): صفقة واحدة على المجموعة ما دامت مفتوحة — في هذا المسح أو قبله
        if grp in sent_groups:
            return "correlated"
        for other in config.CORRELATED_GROUPS[grp]:
            if other != sym and db.has_open_signal(other):
                return "correlated"
    return None


def _handle(now: pd.Timestamp, sym: str, scan: T.SessionScan, e: T.Event, bars: pd.DataFrame,
            df_source: str = "", sent_groups: Optional[set] = None, notes: Optional[dict] = None) -> None:
    sent_groups = sent_groups if sent_groups is not None else set()
    key = (sym, scan.date, e.setup, e.direction)
    eid, status = db.talaria_insert_event(_event_payload(sym, scan, e, now, notes))
    if status in ("created", "duplicate"):
        _seen.add(key)
    if status != "created" or not eid:
        return                                   # مسجّلة من قبل (أو فشل الكتابة: تُعاد في الدورة القادمة)

    reason = _block_reason(now, sym, e, sent_groups)
    if reason == "stale" and (notes or {}).get("trigger_feed") in ("sip", "mixed"):
        reason = "sip_late"                      # شمعة الزناد صارت SIP: الحالة انكشفت متأخرة، مو توقف البوت
    fields: dict = {}
    if reason is None:
        reason, fields = _send(now, sym, scan, e, bars, eid, df_source)
    if reason is None:
        grp = _group(sym)
        if grp is not None:
            sent_groups.add(grp)
        # الرسالة خرجت: ربط الحدث بصف الإشارة يجب أن يُكتب — محاولة ثانية إن فشلت الأولى
        if not db.talaria_update_event(eid, {"state": "sent", **fields}, expect_state="new"):
            time.sleep(1)
            if not db.talaria_update_event(eid, {"state": "sent", **fields}, expect_state="new"):
                print(f"  [talaria] ⚠️ ربط الحدث #{eid} بإشارته #{fields.get('signal_id')} لم يتأكد")
        print(f"  [talaria] 📨 {sym} {_dir_txt(e.direction)} {e.setup} ({e.size}) أُرسلت — #{fields.get('signal_id')}")
    else:
        db.talaria_update_event(eid, {"state": "shadow", "reason": reason, **fields}, expect_state="new")
        print(f"  [talaria] · {sym} {_dir_txt(e.direction)} {e.setup} صامتة: {reason}")


def _contract(sym: str, direction: str, price: float, bars: pd.DataFrame) -> dict:
    """
    العقد بقاعدة البوت نفسها: التصنيف scalp من ATR(14) على شموع 5m لثلاثة أيام — الإطار نفسه
    الذي يحسب عليه المحلّل القديم (analyze: df5 = 3d) — والاختيار من analyzer._get_contract.
    """
    import analyzer
    is_scalp = False
    try:
        src = bars
        try:
            df3 = dc.get_bars(sym, "5m", "3d")
            if df3 is not None and len(df3) >= 15:
                src = df3
        except Exception:
            pass
        atr = float(analyzer._atr(src)) if len(src) >= 15 else 0.0
        is_scalp = bool(atr == atr and atr > 0 and price > 0 and (atr / price) < analyzer.SCALP_ATR_PCT)
    except Exception:
        is_scalp = False
    expiry, strike, opt, delta, iv, theta = analyzer._get_contract(sym, direction, price, is_scalp=is_scalp, score=0.0)
    return {"expiry": expiry, "strike": strike, "option_price": float(opt or 0), "delta": delta,
            "is_scalp": is_scalp}


def _find_saved(sym: str, setup: str) -> Optional[int]:
    """صف إشارة تالاريا المفتوح لهذا الرمز والحالة إن وُجد (حفظٌ نجح وضاع ردّه)."""
    try:
        rows = [s for s in db.get_open_signals()
                if s.get("symbol") == sym and str(s.get("entry_type") or "") == ENTRY_PREFIX + setup]
        return int(max(rows, key=lambda s: int(s["id"]))["id"]) if rows else None
    except Exception:
        return None


def _last_price(sym: str) -> Optional[float]:
    try:
        lt = dc.get_latest_trade(sym)
        return float(lt["price"]) if lt and lt.get("price") else None
    except Exception:
        return None


def _price_gate(p: T.Plan, d: int, price: float) -> Tuple[Optional[str], dict]:
    """هل السعر الحي ما زال يترك صفقة؟ يُرجع (سبب المنع أو None، حقول السعر لصف الحدث)."""
    fields = {"price_at_send": _num(price), "drift_u": _num((price - p.entry) * d / p.unit if p.unit else None)}
    if (price - p.t1) * d >= 0:
        return "target_passed", fields
    if (price - p.hard_stop) * d <= 0:
        return "stop_passed", fields
    if not p.room_ok(price):
        return "drift", fields                   # بين إغلاق الشمعة والإرسال ذهب معظم المسافة إلى الهدف
    return None, fields


def _elapsed() -> float:
    """ثوانٍ مضت منذ بداية الدورة الحالية (جلب الشموع والعقد يأخذان وقتاً يدخل في تأخير الرسالة)."""
    return max(0.0, time.monotonic() - _tick_t0) if _tick_t0 else 0.0


def _send(now: pd.Timestamp, sym: str, scan: T.SessionScan, e: T.Event, bars: pd.DataFrame,
          eid: int, df_source: str) -> Tuple[Optional[str], dict]:
    """يرسل الإشارة ويحفظ صفها. يُرجع (سبب الفشل أو None، حقول تُكتب في صف الحدث)."""
    p, d = e.plan, e.direction
    direction = _dir_txt(d)
    price = _last_price(sym)
    if not price:
        return "no_price", {}
    reason, fields = _price_gate(p, d, price)
    if reason:
        return reason, fields

    c = _contract(sym, direction, price, bars)
    try:
        max_cost = float(db.get_config("max_contract_cost", "0") or 0)
    except Exception:
        max_cost = 0.0
    if max_cost > 0 and c["option_price"] > 0 and c["option_price"] * 100 > max_cost:
        return "contract_cost", fields

    # اختيار العقد يأخذ ثوانيَ: السعر يُقرأ ثانية قبل الإرسال مباشرة — هو سعر الدخول المسجَّل
    fresh = _last_price(sym)
    if fresh:
        price = fresh
        reason, fields = _price_gate(p, d, price)
        if reason:
            return reason, fields
    now = now + pd.Timedelta(seconds=int(_elapsed()))        # لحظة الإرسال الفعلية

    try:
        acct = db.get_account_size(config.ACCOUNT_SIZE)
    except Exception:
        acct = config.ACCOUNT_SIZE
    contracts = max(1, int(acct * config.RISK_PCT / (c["option_price"] * 100))) if c["option_price"] > 0 else 1
    if e.size == "half":
        contracts = max(1, contracts // 2)

    risk = abs(price - p.hard_stop)
    rr = abs(p.t1 - price) / risk if risk > 0 else 0.0
    lag = int((now - e.time).total_seconds())
    msg = format_signal(sym, scan, e, price, c, lag, now)
    ok, ref = send_with_id(msg, config.TELEGRAM_TOKEN, config.TELEGRAM_CHAT_ID)
    if not ok:
        return "send_failed", fields

    row = {
        "symbol": sym, "direction": direction,
        "entry_price": round(price, 2),
        "entry_low": round(min(price, p.entry), 2), "entry_high": round(max(price, p.entry), 2),
        "stop_price": round(p.hard_stop, 2), "target1": round(p.t1, 2), "target2": round(p.t2, 2),
        "score": 0, "rr": round(rr, 2),
        "confidence": "high" if e.size == "full" else "medium",
        "entry_type": ENTRY_PREFIX + e.setup,
        "strike": c["strike"], "expiry": c["expiry"], "option_price": round(c["option_price"], 2),
        "contracts": contracts, "price_source": df_source or None,
        "entry_fill_price": round(price, 2),
        "entry_option_price": round(c["option_price"], 2) if c["option_price"] > 0 else None,
    }
    sig_id = db.save_talaria_signal(row)
    if not sig_id:
        # الرسالة خرجت والحفظ لم يتأكد. ربما حُفظ الصف وضاع الرد: نبحث عنه قبل محاولة ثانية (لا صف مكرر)
        time.sleep(1)
        sig_id = _find_saved(sym, e.setup) or db.save_talaria_signal(row)
    if sig_id:
        _hi_px[sig_id] = _lo_px[sig_id] = price
    else:
        fields["reason"] = "save_failed"
        print(f"  [talaria] ⚠️ {sym} {e.setup}: الرسالة أُرسلت وصف الإشارة لم يُحفظ")
        send(f"⚠️ إشارة {sym} (الحالة {SETUP_NO[e.setup]} · {e.setup}) أُرسلت لكن لم تُحفظ في قاعدة البيانات.\n"
             f"لن يتابعها البوت ولن تدخل قياس العقد — تابعها يدوياً.",
             config.TELEGRAM_TOKEN, config.TELEGRAM_CHAT_ID)
    _record_message(ref, sig_id, eid, sym, e.setup)
    fields.update({
        "signal_id": sig_id, "sent_at": _iso(now), "lag_sec": lag,
        "expiry": c["expiry"], "strike": _num(c["strike"], 2),
        "entry_option_price": _num(c["option_price"], 2) if c["option_price"] > 0 else None,
        "is_scalp": bool(c["is_scalp"]), "vix": _num(_vix(), 2) or None,
    })
    return None, fields


def _record_message(ref: Optional[dict], sig_id: Optional[int], eid: int, sym: str, setup: str) -> None:
    """يحفظ مرجع رسالة الإشارة في تيليجرام لربط تفاعل المالك بها (بطاقة المختبر 006).
    بعد الإرسال والحفظ — أي فشل هنا يُطبع ويُتجاهل، ولا يغيّر شيئاً في الإشارة."""
    if not ref:
        return
    try:
        db.tg_record_signal_message({
            "chat_id": ref["chat_id"], "message_id": ref["message_id"],
            "tg_date": _iso(pd.Timestamp(ref["date"], unit="s", tz="UTC")),
            "signal_id": sig_id, "event_id": eid, "symbol": sym, "setup": setup,
        })
    except Exception as exc:
        print(f"  [talaria] مرجع رسالة {sym}: {exc}")


# ─── الرسائل ──────────────────────────────────────────────────────────────────

def _dir_ar(direction: str) -> str:
    return "كول 🟢" if direction == "call" else "بوت 🔴"


def _stop_text(p_kind: str, p_tf: int, level: float, d: int, setup: str) -> str:
    side = "تحت" if d > 0 else "فوق"
    if p_kind == "price":
        return f"خلف الذيل {level:.2f}"
    if setup == "S2":
        return f"إغلاق {p_tf} دقيقة عائد داخل نطاق الأمس ({side} {level:.2f})"
    return f"إغلاق 5 دقائق عائد داخل الصندوق ({side} {level:.2f})"


def _risk_note(p: T.Plan, setup: str) -> str:
    """حيث الوقف إغلاق عائد بلا وقف لمس: يُذكر المرجع الذي حُسبت عليه المخاطرة."""
    if p.stop_kind != "close" or p.hard_touch:
        return ""
    where = "منتصف الأمس" if setup == "S2" else "الضفة الثانية"
    return f"  (المخاطرة محسوبة إلى {p.hard_stop:.2f}، {where} — مرجع لا وقف)"


def _fuel(ratio: Optional[float], small: float, large: float) -> str:
    if ratio is None:
        return "—"
    return f"{ratio:.2f}×" + (" صغير" if ratio <= small else " كبير" if ratio >= large else "")


def _day_line(scan: T.SessionScan) -> str:
    ctx = scan.ctx
    if ctx is None or not ctx.has_y:
        return "🧭 اليوم: لا مسطرة بعد\n"
    bias = "صاعد ▲" if ctx.bias > 0 else "هابط ▼" if ctx.bias < 0 else "بلا اتجاه"
    g = ("▲" if ctx.g_dir > 0 else "▼" if ctx.g_dir < 0 else "")
    return (f"🧭 اليوم: {ctx.tag}  |  RANGE {ctx.rr:.2f}× · GAP {g}{ctx.gr:.2f}×\n"
            f"   اتجاه اليوم: {bias}\n"
            f"⛽ الصندوق: OR {_fuel(scan.or_ratio, T.OR_SMALL, T.OR_LARGE)}"
            f" · IB {_fuel(scan.ib_ratio, T.IB_SMALL, T.IB_LARGE)}\n")


def format_signal(sym: str, scan: T.SessionScan, e: T.Event, price: float, c: dict,
                  lag: int, now: pd.Timestamp) -> str:
    p, d = e.plan, e.direction
    direction = _dir_txt(d)
    size = "كامل ✅" if e.size == "full" else "نصف ½"
    risk = abs(price - p.hard_stop)
    rr = abs(p.t1 - price) / risk if risk > 0 else 0.0
    room = (p.t1 - price) * d
    left = room / p.reach * 100 if p.reach > 0 else 100.0
    eaten_line = f"⚠️ بقي إلى الهدف الأول {room:.2f} — {left:.0f}% من مسافته\n" if left <= 50 else ""
    dir_ar = "كول" if direction == "call" else "بوت"
    emoji = "🟢" if direction == "call" else "🔴"
    opt = c.get("option_price") or 0
    contract = (f"📋 العقد المقترح:\n"
                f"Expiry: {c.get('expiry')} | Strike: {float(c.get('strike') or 0):.1f} | {dir_ar} {emoji}\n"
                + (f"💰 Premium: ~${opt:.2f}\n" if opt > 0 else ""))
    return (
        f"🤖 إشارة تالاريا — {sym}\n"
        f"{'━' * 28}\n"
        f"الاتجاه: {dir_ar} {emoji}  |  الحجم: {size}\n"
        f"📌 الحالة {SETUP_NO[e.setup]} · {e.setup} — {SETUP_NAME[e.setup]}\n"
        f"{_day_line(scan)}"
        f"\n"
        f"⚙️ خطة التنفيذ:\n"
        f"💠 الدخول: {p.entry:.2f} (شمعة {_bar_span(e)})\n"
        f"💠 الوقف: {_stop_text(p.stop_kind, p.stop_tf, p.stop_level, d, e.setup)}\n"
        + (f"🛡 وقف الكوارث: {p.hard_stop:.2f} (الجهة الثانية من الصندوق)\n"
           if (p.stop_kind == "close" and p.hard_touch) else "")
        + f"🎯 الهدف الأول: {p.t1:.2f}  |  الهدف الثاني: {p.t2:.2f}\n"
        f"📊 R:R = {rr:.2f}{_risk_note(p, e.setup)}\n"
        f"{eaten_line}"
        f"\n"
        f"{contract}"
        f"🔎 للتحقق: السهم @ {price:.2f}  |  ⏱ {now.strftime('%H:%M:%S')} ET  (تأخير {lag} ث)\n"
        f"{'━' * 28}\n"
        f"تجربة قياس — للمراقبة فقط، ليست توصية شراء"
    )


def _bar_span(e: T.Event) -> str:
    """شمعة الزناد كما يسمّيها TradingView: بدايتها–نهايتها بتوقيت نيويورك.
    e.time = إغلاق الشمعة. S2 وS3 قاضيهما إغلاق 15m، والباقي 5m. نص فقط: لا يغيّر الكشف ولا التوقيت."""
    mins = T.JUDGE_MIN if e.setup in ("S2", "S3") else T.BAR_MIN
    start = e.time - pd.Timedelta(minutes=mins)
    return f"{start.strftime('%H:%M')}–{e.time.strftime('%H:%M')} ET"


def _head(sig: dict, ev: Optional[dict]) -> str:
    setup = str(sig.get("entry_type") or "")[len(ENTRY_PREFIX):]
    no = SETUP_NO.get(setup)
    tag = f" (الحالة {no} · {setup})" if no else ""
    return f"{sig['symbol']} | {_dir_ar(sig.get('direction', ''))}{tag}"


def _contract_lines(sig: dict, contract_now: float) -> str:
    try:
        import price_monitor
        return price_monitor._contract_block(sig, contract_now)
    except Exception:
        return ""


def _alert_exit(sig: dict, ev: Optional[dict], kind: str, price: float, contract_now: float, r: float) -> None:
    title = {"t1": "🎯 الهدف الأول", "hard_stop": "🛑 وقف الكوارث", "price_stop": "🛑 الوقف (خلف الذيل)",
             "close_stop": "🛑 الوقف (إغلاق عائد)", "eod": "⏱ خروج نهاية الجلسة",
             "eod_missed": "⏱ إغلاق صفقة جلسة سابقة"}.get(kind, "🚪 خروج")
    tail = ("الصفقة تُحسب مغلقة هنا في القياس.\nالبوت يكمل متابعة الهدف الثاني لقياس التمدد.\n"
            if kind == "t1" else "")
    msg = (f"{title} — {_head(sig, ev)}\n"
           f"{'━' * 26}\n"
           f"السهم الآن: {price:.2f}  |  النتيجة: {r:+.2f}R\n"
           f"{_contract_lines(sig, contract_now)}"
           f"{tail}"
           f"{'━' * 26}")
    send(msg, config.TELEGRAM_TOKEN, config.TELEGRAM_CHAT_ID)


# ─── المراقبة ─────────────────────────────────────────────────────────────────

def _open_talaria() -> List[dict]:
    try:
        return [s for s in db.get_open_signals() if is_talaria(s)]
    except Exception as e:
        print(f"  [talaria] open signals: {e}")
        return []


def _events_by_signal(sigs: List[dict]) -> Dict[int, dict]:
    """
    حدث كل صفقة مفتوحة (خطتها: نوع الوقف ومستواه والأهداف). الخطة لا تتغير بعد الإرسال،
    فالصف يُجلب مرة لكل صفقة ويبقى في الذاكرة حتى تُغلق — لا استعلام كل دورة.
    """
    ids = [int(s["id"]) for s in sigs]
    now_s = time.time()
    need = [i for i in ids if i not in _ev_cache and now_s - _ev_miss.get(i, 0.0) >= 60]
    if need:
        try:
            for ev in db.talaria_get_events(signal_ids=need):
                if ev.get("signal_id"):
                    _ev_cache[int(ev["signal_id"])] = ev
        except Exception as e:
            print(f"  [talaria] events: {e}")
        for i in need:
            if i not in _ev_cache:
                _ev_miss[i] = now_s
    for k in [k for k in _ev_cache if k not in ids]:
        _ev_cache.pop(k, None)
    for k in [k for k in _ev_miss if k not in ids]:
        _ev_miss.pop(k, None)
    return {i: _ev_cache[i] for i in ids if i in _ev_cache}


def _touch(ev: Optional[dict], setup: str = "") -> bool:
    """هل لمس مرجع المخاطرة يُخرج الصفقة؟ من صف الحدث، وإلا من قاعدة المحرك (4.1 و S2: لا)."""
    if ev and ev.get("hard_touch") is not None:
        return bool(ev["hard_touch"])
    return str((ev or {}).get("setup") or setup) not in T.NO_TOUCH_STOP


def _plan_of(sig: dict, ev: Optional[dict]) -> T.Plan:
    """خطة الصفقة الحية: مستويات الحدث، والدخول بسعر الإرسال الفعلي."""
    d = _dir_int(sig.get("direction", "call"))
    entry = float(sig.get("entry_price") or 0)
    setup = str(sig.get("entry_type") or "")[len(ENTRY_PREFIX):]
    if ev:
        return T.Plan(d, entry, ev.get("stop_kind") or "price", float(ev.get("stop_level") or sig.get("stop_price") or 0),
                      int(ev.get("stop_tf") or 0), float(ev.get("hard_stop") or sig.get("stop_price") or 0),
                      float(ev.get("t1") or sig.get("target1") or 0), float(ev.get("t2") or sig.get("target2") or 0),
                      float(ev.get("unit") or 0) or abs(entry - float(sig.get("stop_price") or entry)) or 1.0,
                      hard_touch=_touch(ev, setup))
    # صف الحدث غير متاح: الهدف من صف الإشارة، والوقف باللمس فقط حيث يضعه المنهج (الإغلاق العائد
    # يحتاج صف الحدث — يُحكم عند أول حدّ 5 دقائق يعود فيه)
    stop = float(sig.get("stop_price") or 0)
    return T.Plan(d, entry, "price", stop, 0, stop, float(sig.get("target1") or 0), float(sig.get("target2") or 0),
                  abs(entry - stop) or 1.0, hard_touch=_touch(None, setup))


def _duration_min(sig: dict, now: pd.Timestamp) -> Optional[int]:
    t0 = _parse(sig.get("entry_time") or sig.get("created_at"))
    return int((now - t0).total_seconds() // 60) if t0 is not None else None


def _close_signal(sig: dict, ev: Optional[dict], status: str, reason: str, outcome_price: float,
                  plan: T.Plan, now: pd.Timestamp, alert_kind: str, price_now: Optional[float] = None) -> bool:
    """يُغلق صفقة تالاريا — كتابة مشروطة بـ status='open' (لا إغلاق مزدوج)، ثم التنبيه."""
    sid = sig["id"]
    d = plan.direction
    r = (outcome_price - plan.entry) * d / plan.risk if plan.risk > 0 else 0.0
    opt = 0.0
    try:
        opt = dc.get_option_price_by_contract(sig["symbol"], sig.get("strike"), sig.get("expiry"),
                                              sig.get("direction", "call"))
    except Exception:
        opt = 0.0
    entry_opt = float(sig.get("entry_option_price") or 0)
    pnl = round((opt - entry_opt) / entry_opt * 100, 2) if (opt > 0 and entry_opt > 0) else None
    ok = db.update_outcome(
        sid, status, outcome_price, round(r, 3),
        exit_reason=reason, duration_min=_duration_min(sig, now),
        max_favorable=_mfe.get(sid), max_adverse=_mae.get(sid),
        lowest_price=_lo_px.get(sid), highest_price=_hi_px.get(sid),
        exit_option_price=opt if opt > 0 else None, option_pnl_pct=pnl,
        only_if_status="open",
    )
    for dct in (_mfe, _mae, _hi_px, _lo_px):
        dct.pop(sid, None)
    if not ok:
        print(f"  [talaria] ↷ #{sid} {sig['symbol']} أُغلقت قبل الكتابة (أو فشل الطلب) — تُركت")
        return False
    if ev and alert_kind in ("eod", "eod_missed") and opt > 0:
        db.talaria_update_event(ev["id"], {"opt_at_eod": round(opt, 2)})
    _alert_exit(sig, ev, alert_kind, price_now if price_now is not None else outcome_price, opt, r)
    print(f"  [talaria] ✔ #{sid} {sig['symbol']} {status} ({reason}) @ {outcome_price:.2f}  {r:+.2f}R"
          + (f"  عقد {pnl:+.0f}%" if pnl is not None else ""))
    return True


def _last_minutes(sym: str) -> Optional[pd.DataFrame]:
    """آخر شمعتَي دقيقة للرمز — تُجلبان مرة كل نصف دقيقة (كل شمعة تبقى ضمن الاثنتين دقيقة على الأقل)."""
    hit = _bar1_cache.get(sym)
    if hit and time.time() - hit[0] < 30:
        return hit[1]
    df = dc.get_bars(sym, "1m", "1d")
    tail = df.tail(2) if df is not None and len(df) else None
    _bar1_cache[sym] = (time.time(), tail)
    return tail


def _monitor(now: pd.Timestamp) -> None:
    """كل دورة: لمس الهدف الأول أو وقف الكوارث بسعر آخر صفقة، والخروج الزمني."""
    sigs = _open_talaria()
    if not sigs:
        return
    evs = _events_by_signal(sigs)
    syms = sorted({s["symbol"] for s in sigs})
    try:
        prices = dc.get_latest_trades(syms)
    except Exception as e:
        print(f"  [talaria] prices: {e}")
        prices = {}
    today = now.date()
    exit_min = T.session_end_min(today) - T.TIME_EXIT_MIN
    minute = now.hour * 60 + now.minute
    for sig in sigs:
        try:
            sid, sym = sig["id"], sig["symbol"]
            ev = evs.get(int(sid))
            plan = _plan_of(sig, ev)
            d = plan.direction
            px = prices.get(sym)
            sess = dt.date.fromisoformat(str(ev["session_date"])) if ev and ev.get("session_date") else (
                _parse(sig.get("created_at")).date() if _parse(sig.get("created_at")) is not None else today)
            if sess < today:
                # صفقة يوم سابق بقيت مفتوحة (البوت كان متوقفاً وقت الخروج الزمني)
                if px:
                    _close_signal(sig, ev, "manual_exit", "eod_missed", float(px), plan, now, "eod_missed")
                continue
            if not px:
                continue
            px = float(px)
            hi, lo = px, px
            try:
                # ذيل بين دورتين: آخر شمعتَي دقيقة — والتي بدأت بعد دقيقة الإرسال فقط، فما سبق
                # الإرسال (ولو في الدقيقة نفسها) ليس من الصفقة.
                tail = _last_minutes(sym)
                if tail is not None and len(tail):
                    t_entry = _parse(sig.get("entry_time") or sig.get("created_at"))
                    floor = t_entry.floor("min") if t_entry is not None else None
                    for ts, b_hi, b_lo in zip(tail.index, tail["High"].values, tail["Low"].values):
                        if floor is None or eg.to_et(ts) > floor:
                            hi, lo = max(hi, float(b_hi)), min(lo, float(b_lo))
            except Exception:
                pass
            best, worst = (hi, lo) if d > 0 else (lo, hi)
            if plan.risk > 0:
                _mfe[sid] = max(_mfe.get(sid, 0.0), (best - plan.entry) * d / plan.risk)
                _mae[sid] = min(_mae.get(sid, 0.0), (worst - plan.entry) * d / plan.risk)
            _hi_px[sid] = max(_hi_px.get(sid, px), hi)
            _lo_px[sid] = min(_lo_px.get(sid, px), lo)

            if plan.hard_touch and (worst - plan.hard_stop) * d <= 0:
                kind = "price_stop" if plan.stop_kind == "price" else "hard_stop"
                _close_signal(sig, ev, "stopped", kind, plan.hard_stop, plan, now, kind, price_now=px)
            elif (best - plan.t1) * d >= 0:
                _close_signal(sig, ev, "hit_t1", "t1", plan.t1, plan, now, "t1", price_now=px)
            elif minute >= exit_min:
                _close_signal(sig, ev, "manual_exit", "eod", px, plan, now, "eod")
        except Exception as e:
            print(f"  [talaria] monitor #{sig.get('id')} {sig.get('symbol')}: {e}")


def _judge_open_from_bars(now: pd.Timestamp, frames: Dict[str, pd.DataFrame]) -> None:
    """
    عند كل حدّ 5 دقائق: حكم الصفقات المفتوحة من الشموع المغلقة بالمحرك نفسه — هو الحكم على
    الوقف بالإغلاق، وشبكة أمان للمس فات بين دورتين أو أثناء توقف.
    """
    sigs = _open_talaria()
    if not sigs:
        return
    evs = _events_by_signal(sigs)
    today = now.date()
    for sig in sigs:
        try:
            ev = evs.get(int(sig["id"]))
            if not ev or str(ev.get("session_date")) != today.isoformat():
                continue
            df = frames.get(sig["symbol"])
            if df is None:
                continue
            bars = _session_bars(df, today, now)
            if bars is None or len(bars) == 0:
                continue
            plan = _plan_of(sig, ev)
            t_trig = _parse(ev.get("trigger_ts"))
            t_entry = _parse(sig.get("entry_time") or sig.get("created_at")) or t_trig
            if t_entry is None:
                continue
            entry_bar = eg.floor_5m(t_entry)
            start = max(t_trig, entry_bar) if t_trig is not None else entry_bar
            if entry_bar in bars.index:
                # شمعة الإرسال تحمل ثوانيَ سبقت الرسالة: يُحكم على إغلاقها لا على ذيلها (الذيل بعد
                # الإرسال تلتقطه المراقبة الحية)، فلا هدف ولا وقف من سعر لم تعشه الصفقة.
                bars = bars.copy()
                c0 = float(bars.at[entry_bar, "Close"])
                bars.at[entry_bar, "High"] = max(plan.entry, c0)
                bars.at[entry_bar, "Low"] = min(plan.entry, c0)
            res = T.evaluate(plan, start, bars, day=today, final=False)
            st = res.get("status")
            if st == "stopped":
                kind = res["exit_reason"]                # price_stop | hard_stop | close_stop
                _close_signal(sig, ev, "stopped", kind, float(res["exit_price"]), plan, now, kind)
            elif st == "hit_t1":
                _close_signal(sig, ev, "hit_t1", "t1", plan.t1, plan, now, "t1")
            elif st == "time_exit":
                _close_signal(sig, ev, "manual_exit", "eod", float(res["exit_price"]), plan, now, "eod")
        except Exception as e:
            print(f"  [talaria] judge #{sig.get('id')} {sig.get('symbol')}: {e}")


def _post_exit(now: pd.Timestamp, frames: Dict[str, pd.DataFrame]) -> None:
    """بعد الخروج: سعر العقد حين يبلغ السعر T2 بعد الهدف، أو T1 بعد الوقف، وقبل نهاية الجلسة."""
    today = now.date()
    try:
        evs = [e for e in db.talaria_get_events(session_date=today.isoformat(), states=["sent"]) if e.get("signal_id")]
    except Exception as e:
        print(f"  [talaria] post-exit events: {e}")
        return
    near_end = now.hour * 60 + now.minute >= T.session_end_min(today) - T.TIME_EXIT_MIN
    todo = [e for e in evs if e.get("opt_at_eod") is None or e.get("opt_at_t2") is None
            or e.get("opt_at_t1_after_stop") is None]
    if not todo:
        return
    sigs = {int(s["id"]): s for s in db.get_signals_by_ids([int(e["signal_id"]) for e in todo])}
    for ev in todo:
        try:
            sig = sigs.get(int(ev["signal_id"]))
            if not sig or sig.get("status") not in DECIDED:
                continue
            d = _dir_int(sig.get("direction", "call"))
            t_out = _parse(sig.get("outcome_time"))
            df = frames.get(sig["symbol"])
            bars = _session_bars(df, today, now) if df is not None else None
            after = bars[bars.index >= eg.floor_5m(t_out)] if (bars is not None and t_out is not None) else None
            fields: dict = {}

            def quote() -> float:
                try:
                    return float(dc.get_option_price_by_contract(sig["symbol"], sig.get("strike"), sig.get("expiry"),
                                                                 sig.get("direction", "call")) or 0)
                except Exception:
                    return 0.0

            if after is not None and len(after):
                best = float(after["High"].max()) if d > 0 else float(after["Low"].min())
                if sig["status"] == "hit_t1" and ev.get("opt_at_t2") is None and ev.get("t2") is not None \
                        and (best - float(ev["t2"])) * d >= 0:
                    q = quote()
                    if q > 0:
                        fields.update(opt_at_t2=round(q, 2), t2_seen_at=_iso(now))
                if sig["status"] == "stopped" and ev.get("opt_at_t1_after_stop") is None and ev.get("t1") is not None \
                        and (best - float(ev["t1"])) * d >= 0:
                    q = quote()
                    if q > 0:
                        fields.update(opt_at_t1_after_stop=round(q, 2), t1_after_stop_seen_at=_iso(now))
            if near_end and ev.get("opt_at_eod") is None:
                q = quote()
                if q > 0:
                    fields["opt_at_eod"] = round(q, 2)
            if fields:
                db.talaria_update_event(ev["id"], fields)
        except Exception as e:
            print(f"  [talaria] post-exit #{ev.get('id')}: {e}")


# ─── التسوية بعد نهاية الجلسة ─────────────────────────────────────────────────

def _reap_orphans(now: pd.Timestamp, rows: List[dict]) -> None:
    """صف بقي 'new' (انقطاع بين التسجيل والقرار): يصير صامتاً بسبب stale — لا يُرسل متأخراً."""
    for ev in rows:
        if ev.get("state") != "new":
            continue
        seen = _parse(ev.get("detected_at") or ev.get("trigger_ts"))
        if seen is None or (now - seen).total_seconds() > MAX_SEND_LAG_SEC * 2:
            if db.talaria_update_event(ev["id"], {"state": "shadow", "reason": "stale"}, expect_state="new"):
                ev["state"], ev["reason"] = "shadow", "stale"


def _session_complete(bars: pd.DataFrame, day: dt.date) -> bool:
    """هل وصلت آخر شمعة في الجلسة (15:55، أو 12:55 في نصف الجلسة)؟"""
    last = bars.index[-1]
    return last.hour * 60 + last.minute >= T.session_end_min(day) - T.BAR_MIN


def _settle(now: pd.Timestamp) -> int:
    """يحكم كل حدث لم يُسوَّ (مرسَل وصامت) من شموع جلسته. يُرجع عدد ما سُوّي."""
    today = now.date()
    since = (today - dt.timedelta(days=SETTLE_LOOKBACK)).isoformat()
    try:
        pending = db.talaria_get_events(since_date=since, settled=False)
    except Exception as e:
        print(f"  [talaria] settle fetch: {e}")
        return 0
    _reap_orphans(now, pending)
    over = now.hour * 60 + now.minute >= T.session_end_min(today) + 2 or not T.is_session_day(today)
    pending = [e for e in pending if str(e.get("session_date")) < today.isoformat()
               or (over and str(e.get("session_date")) == today.isoformat())]
    pending = [e for e in pending if e.get("state") in ("sent", "shadow")]
    if not pending:
        return 0
    frames = _fetch(sorted({e["symbol"] for e in pending}), SETTLE_PERIOD)
    sessions: Dict[Tuple[str, str], pd.DataFrame] = {}
    for sym, df in frames.items():
        for d, bars in T.split_sessions(df):
            sessions[(sym, d.isoformat())] = bars
    done = 0
    waiting = now.hour * 60 + now.minute < T.session_end_min(today) + SETTLE_WAIT_MIN
    for ev in pending:
        try:
            bars = sessions.get((ev["symbol"], str(ev["session_date"])))
            if bars is None or ev.get("entry_ref") is None or ev.get("unit") is None:
                continue
            day = dt.date.fromisoformat(str(ev["session_date"]))
            if day == today and waiting and not _session_complete(bars, day):
                continue                         # آخر شموع الجلسة لم تصل بعد — يُعاد بعد 5 دقائق
            plan = T.Plan(_dir_int(ev["direction"]), float(ev["entry_ref"]), ev.get("stop_kind") or "price",
                          float(ev["stop_level"]), int(ev.get("stop_tf") or 0), float(ev["hard_stop"]),
                          float(ev["t1"]), float(ev["t2"]), float(ev["unit"]), hard_touch=_touch(ev),
                          reach=float(ev.get("reach") or 0))
            res = T.evaluate(plan, _parse(ev["trigger_ts"]), bars, day=day)
            fields = {
                "settled": True, "settled_at": _iso(now),
                "u_status": res["status"], "u_exit_reason": res["exit_reason"],
                "u_exit_price": _num(res["exit_price"]), "u_exit_time": _iso(res["exit_time"]),
                "u_minutes": res["minutes_to_exit"], "u_r": _num(res["r_real"]),
                "mfe_u": _num(res["mfe_u"]), "mae_u": _num(res["mae_u"]),
                "t1_any": bool(res["t1_any"]), "t2_any": bool(res["t2_any"]), "hard_any": bool(res["hard_any"]),
                "t2_after_t1": bool(res["t2_after_t1"]), "ext_after_t1_u": _num(res["ext_after_t1_u"]),
                "t1_after_stop": bool(res["t1_after_stop"]), "adv_after_stop_u": _num(res["adv_after_stop_u"]),
                "fav_after_stop_u": _num(res["fav_after_stop_u"]),
                "eod_close": _num(res["eod_close"]), "eod_r": _num(res["eod_r"]),
            }
            if db.talaria_update_event(ev["id"], fields):
                done += 1
        except Exception as e:
            print(f"  [talaria] settle #{ev.get('id')} {ev.get('symbol')}: {e}")
    if done:
        print(f"  [talaria] 🧮 سُوّي {done} حدث")
    return done
