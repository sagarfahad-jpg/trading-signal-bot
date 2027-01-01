"""
درجات الأخبار + تنبيه (PR-D) — فوق بطاقة 09:15 من PR-C، معلومات فقط. ما يغيّر الكشف ولا الإرسال ولا
الخروج ولا قاعدة البيانات.

  سطر الأخبار في بطاقة 09:15 بدرجتين من big_news.csv (عمود tier):
    🔴 كبيرة: قرار الفيدرالي، مؤتمر رئيس الفيدرالي، CPI، NFP، PCE
    🟡 متوسطة: محضر الفيدرالي، اجتماع الاستراتيجية (بلا قرار)، PPI، مبيعات التجزئة، ISM الصناعة والخدمات، GDP، JOLTS
  أرباح الرموز (earnings.py، Finnhub) بثلاث مجموعات: اليوم قبل الافتتاح · اليوم بعد الإغلاق · بكرة قبل الافتتاح.
  «📆 أخبار الأسبوع» في أول جلسة من الأسبوع (الاثنين، أو الثلاثاء إذا الاثنين عطلة): الكبيرة والمتوسطة
  يوم بيوم، وتحتها أرباح الرموز في الأسبوع.
  تنبيه قبل 10 دقايق من كل خبر كبير ينزل والسوق مفتوح (09:30–16:00 نيويورك). الأخبار الكبيرة اللي بينها
  ساعة أو أقل تنبيه واحد (يوم الفيدرالي: 13:50 للقرار 14:00 والمؤتمر 14:30). المتوسطة بدون تنبيه.

الأوقات بتوقيت الرياض، ونيويورك بين قوسين (التوقيت الصيفي يتحسب لحاله).
NEWS_TIERS=0 في Railway يرجّع بطاقة PR-C حرف بحرف: بلا درجات ولا أرباح ولا أخبار الأسبوع ولا تنبيه.
"""

from __future__ import annotations

import datetime as dt
import math
from typing import Dict, List, Optional, Tuple

import pandas as pd
import pytz

import config
import earnings as E
import talaria as T

ET     = T.ET
RIYADH = pytz.timezone("Asia/Riyadh")

TIERS     = ("big", "medium")
EMOJI     = {"big": "🔴", "medium": "🟡"}
TIER_NAME = {"big": "كبيرة", "medium": "متوسطة"}
NAMES = {
    "FOMC": "قرار الفيدرالي",
    "FOMC_PRESS": "مؤتمر رئيس الفيدرالي",
    "FOMC_MINUTES": "محضر الفيدرالي",
    "FOMC_STRATEGY": "اجتماع الفيدرالي للاستراتيجية — بلا قرار",
    "CPI": "CPI (التضخم)",
    "NFP": "NFP (الوظائف)",
    "PCE": "PCE (تضخم الإنفاق)",
    "PPI": "PPI (أسعار المنتجين)",
    "RETAIL": "مبيعات التجزئة",
    "ISM_MFG": "ISM الصناعة",
    "ISM_SVC": "ISM الخدمات",
    "GDP": "GDP (الناتج المحلي)",
    "JOLTS": "JOLTS (الوظائف الشاغرة)",
}
DAY_AR    = ("الاثنين", "الثلاثاء", "الأربعاء", "الخميس", "الجمعة", "السبت", "الأحد")
HOUR_TXT  = {"bmo": "قبل الافتتاح", "dmh": "خلال السوق", "amc": "بعد الإغلاق", "": "الوقت ما انعلن"}
SRC       = "حسب Finnhub"
OPEN_T, CLOSE_T = dt.time(9, 30), dt.time(16, 0)
ALERT_LEAD_MIN  = 10
ALERT_GROUP_MIN = 60
EXPIRED   = "قائمة الأخبار منتهية — تحتاج تحديث"


def enabled() -> bool:
    return str(getattr(config, "NEWS_TIERS", "1")).strip().lower() not in ("0", "false", "off", "no")


# ─── الأيام ───────────────────────────────────────────────────────────────────

def next_session(day: dt.date) -> dt.date:
    d = day + dt.timedelta(days=1)
    while not T.is_session_day(d):
        d += dt.timedelta(days=1)
    return d


def friday(day: dt.date) -> dt.date:
    return day - dt.timedelta(days=day.weekday()) + dt.timedelta(days=4)


def earnings_range(day: dt.date, first_week: bool) -> Tuple[dt.date, dt.date]:
    """اليوم → الجلسة الجاية (بكرة قبل الافتتاح)، وفي أول جلسة من الأسبوع → آخر الأسبوع كمان."""
    to = next_session(day)
    if first_week:
        to = max(to, friday(day))
    return day, to


def _tomorrow(day: dt.date) -> str:
    n = next_session(day)
    return "بكرة" if n == day + dt.timedelta(days=1) else DAY_AR[n.weekday()]


# ─── الأخبار الاقتصادية ───────────────────────────────────────────────────────

def _ts(day: dt.date, hhmm: str) -> pd.Timestamp:
    h, m = (int(x) for x in hhmm.split(":"))
    return pd.Timestamp(ET.localize(dt.datetime.combine(day, dt.time(h, m))))


def _riyadh(day: dt.date, hhmm: str) -> str:
    return _ts(day, hhmm).tz_convert(RIYADH).strftime("%H:%M")


def name(e: dict) -> str:
    ev, ref = e.get("event", ""), e.get("ref", "")
    n = NAMES.get(ev, ev)
    if ev == "FOMC" and "SEP" in ref:
        n += " + التوقعات"
    if "unconfirmed" in ref:
        n += " (مو أكيد)"
    return n


def when(day: dt.date, e: dict) -> str:
    t = e.get("time_et", "")
    return f"{_riyadh(day, t)} ({t} نيويورك)" if t else ""


def _item(day: dt.date, e: dict) -> str:
    w = when(day, e)
    return f"{name(e)} {w}" if w else name(e)


def tiered(evs: List[dict]) -> List[dict]:
    """الكبيرة والمتوسطة بس، بترتيب الوقت. صف بدرجة ما نعرفها ما يدخل."""
    return sorted((e for e in evs if e.get("tier") in TIERS), key=lambda e: e.get("time_et") or "99:99")


def day_line(day: dt.date, cal: Dict[dt.date, List[dict]], valid: Optional[dt.date]) -> str:
    if valid is None or day > valid:
        return "📅 " + EXPIRED
    evs = tiered(cal.get(day) or [])
    if not evs:
        return "📅 ما فيه أخبار كبيرة ولا متوسطة اليوم"
    out = ["📅 أخبار اليوم:"]
    for t in TIERS:
        items = [_item(day, e) for e in evs if e["tier"] == t]
        if items:
            out.append(f"{EMOJI[t]} {TIER_NAME[t]}: " + " · ".join(items))
    return "\n".join(out)


# ─── الأرباح ──────────────────────────────────────────────────────────────────

def _fail_line(earn: Optional[E.Earnings], what: str) -> Optional[str]:
    if earn is None or earn.status == "failed":
        return f"💼 {what}: المصدر ما رد، تأكد بنفسك"
    if earn.status == "no_key":
        return f"💼 {what}: مفتاح Finnhub مو محطوط، تأكد بنفسك"
    return None


def _syms(earn: E.Earnings, d: dt.date, hours) -> List[str]:
    return sorted({s for (dd, s, h) in earn.rows if dd == d and h in hours})


def earnings_lines(day: dt.date, earn: Optional[E.Earnings]) -> List[str]:
    f = _fail_line(earn, "الأرباح")
    if f:
        return [f]
    nxt, tom = next_session(day), _tomorrow(day)
    core = [("اليوم قبل الافتتاح", _syms(earn, day, ("bmo",))),
            ("اليوم بعد الإغلاق", _syms(earn, day, ("amc",))),
            (f"{tom} قبل الافتتاح", _syms(earn, nxt, ("bmo",)))]
    extra = [("اليوم خلال السوق", _syms(earn, day, ("dmh",))),
             ("اليوم، الوقت ما انعلن", _syms(earn, day, ("",))),
             (f"{tom}، الوقت ما انعلن", _syms(earn, nxt, ("",)))]
    if not any(v for _, v in core + extra):
        return [f"💼 أرباح رموزك ({SRC}): ما فيه، لا اليوم ولا قبل افتتاح {tom}"]
    out = [f"💼 أرباح رموزك ({SRC}):"]
    out += [f"• {k}: {' · '.join(v) if v else '—'}" for k, v in core]
    out += [f"• {k}: {' · '.join(v)}" for k, v in extra if v]
    return out


def week_earnings_lines(day: dt.date, earn: Optional[E.Earnings]) -> List[str]:
    f = _fail_line(earn, "أرباح الأسبوع")
    if f:
        return [f]
    fri = friday(day)
    groups: Dict[Tuple[dt.date, str], List[str]] = {}
    for d, s, h in earn.rows:
        if day <= d <= fri:
            groups.setdefault((d, h), []).append(s)
    if not groups:
        return [f"💼 ما فيه أرباح لرموزك هالأسبوع ({SRC})"]
    out = [f"💼 أرباح رموزك هالأسبوع ({SRC}):"]
    for (d, h) in sorted(groups, key=lambda k: (k[0], E.HOURS.index(k[1]))):
        out.append(f"• {DAY_AR[d.weekday()]} {d:%m-%d} {HOUR_TXT[h]}: " + " · ".join(sorted(set(groups[(d, h)]))))
    return out


# ─── أخبار الأسبوع ────────────────────────────────────────────────────────────

def week_section(day: dt.date, cal: Dict[dt.date, List[dict]], valid: Optional[dt.date],
                 earn: Optional[E.Earnings]) -> str:
    fri = friday(day)
    out = ["📆 أخبار الأسبوع"]
    if valid is None or fri > valid:
        out.append(EXPIRED)
    else:
        lines, d = [], day
        while d <= fri:
            evs = tiered(cal.get(d) or [])
            if evs:
                closed = "" if T.is_session_day(d) else " (السوق مسكّر)"
                lines.append(f"{DAY_AR[d.weekday()]} {d:%m-%d}{closed}: "
                             + " · ".join(f"{EMOJI[e['tier']]} {_item(d, e)}" for e in evs))
            d += dt.timedelta(days=1)
        out += lines or ["ما فيه أخبار كبيرة أو متوسطة هالأسبوع"]
    out += week_earnings_lines(day, earn)
    return "\n".join(out)


def pre_sections(day: dt.date, cal: Dict[dt.date, List[dict]], valid: Optional[dt.date],
                 earn: Optional[E.Earnings], first_week: bool) -> Tuple[str, str]:
    """(قسم أعلى البطاقة، سطر الأخبار). القسم فاضي إلا في أول جلسة من الأسبوع."""
    top = week_section(day, cal, valid, earn) if first_week else ""
    news = "\n".join([day_line(day, cal, valid)] + earnings_lines(day, earn))
    return top, news


# ─── التنبيه ──────────────────────────────────────────────────────────────────

def alert_plan(day: dt.date, cal: Dict[dt.date, List[dict]]) -> List[Tuple[pd.Timestamp, pd.Timestamp, List[dict]]]:
    """[(وقت التنبيه، وقت أول خبر، الأخبار)] — الكبيرة اللي تنزل والسوق مفتوح، مجمّعة بساعة."""
    inside = []
    for e in tiered(cal.get(day) or []):
        t = e.get("time_et")
        if e["tier"] == "big" and t and OPEN_T <= _ts(day, t).time() < CLOSE_T:
            inside.append((_ts(day, t), e))
    plan: List[list] = []
    for t, e in sorted(inside, key=lambda x: x[0]):
        if plan and t - plan[-1][1] <= pd.Timedelta(minutes=ALERT_GROUP_MIN):
            plan[-1][2].append(e)
        else:
            plan.append([t - pd.Timedelta(minutes=ALERT_LEAD_MIN), t, [e]])
    return [(a, s, evs) for a, s, evs in plan]


def alert_text(day: dt.date, evs: List[dict], now: pd.Timestamp, start: pd.Timestamp) -> str:
    mins = max(1, math.ceil((start - now).total_seconds() / 60))
    lead = "بعد دقيقة" if mins == 1 else "بعد دقيقتين" if mins == 2 else f"بعد {mins} دقايق"
    parts = [f"{name(e)} {_riyadh(day, e['time_et'])} الرياض ({e['time_et']} نيويورك)" for e in evs]
    return f"⏰ {lead}: " + "، و".join(parts) + ". معلومة بس، الإشارات ما تتغيّر."


def due_alert(day: dt.date, plan, done: set, now: pd.Timestamp) -> Optional[Tuple[str, str]]:
    """(المفتاح، النص) للتنبيه المستحق الحين: بعد وقته وقبل أول خبر فيه، ومرة وحدة بس."""
    for a, s, evs in plan:
        key = s.isoformat()
        if key not in done and a <= now < s:
            return key, alert_text(day, evs, now, s)
    return None
