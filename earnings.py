"""
أرباح رموز البوت (PR-D) — معلومات فقط في بطاقة 09:15، من Finnhub (API رسمي بمفتاح مجاني، استخدام شخصي).

  GET https://finnhub.io/api/v1/calendar/earnings?from=YYYY-MM-DD&to=YYYY-MM-DD[&symbol=XXX]
  → {"earningsCalendar": [{"symbol", "date", "hour", "year", "quarter", "epsEstimate", ...}, ...]}
  hour: bmo قبل الافتتاح · amc بعد الإغلاق · dmh خلال السوق · فاضي = الوقت ما انعلن.

ما تأكدنا إن الرد ما له سقف نتائج (أسبوع الذروة فيه آلاف الشركات)، فالطلبات صغيرة (المستشار 2027-01-01):
  • طلب لكل يوم جلسة في المدى (كل السوق): فحص صحة المصدر + عدد الشركات لكل يوم في السجل.
  • طلب لكل رمز (symbol=) على المدى كله: ما ينقص، حتى لو انقصّت قائمة اليوم.
  رموزنا = اتحاد الاثنين. وقت معروف يغلب «ما انعلن» لنفس الرمز واليوم. الطلبات متوازية، وكلها داخل
  مهلة open_cards الصلبة (15 ث). المفتاح FINNHUB_API_KEY في Railway، ويُرسل في الترويسة X-Finnhub-Token —
  ما يطلع في أي رابط ولا سجل.

الفشل (البطاقة تكتب «المصدر ما رد، تأكد بنفسك»، وما تكتب «ما فيه أرباح» أبدًا):
  أي طلب: خطأ شبكة أو مهلة · رد غير 200 · JSON مو بالشكل المعروف · عنصر بلا symbol أو date ·
  أو يوم جلسة بلا ولا شركة في السوق كله (القائمة الفاضية تنحسب فشل).
بلا مفتاح: no_key، ما ينطلب شي، وسطر في السجل يقول إن المفتاح مو محطوط.
"""

from __future__ import annotations

import datetime as dt
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import requests

import config
import talaria as T

URL         = "https://finnhub.io/api/v1/calendar/earnings"
TIMEOUT     = (5, 10)             # اتصال · قراءة (ثواني) لكل طلب. فوقها مهلة open_cards الصلبة 15 ث للكل
MAX_WORKERS = 16                  # ≤ 5 أيام + 10 رموز — تحت حد الخطة المجانية (60 بالدقيقة)
HOURS       = ("bmo", "dmh", "amc", "")

Row = Tuple[dt.date, str, str]    # (اليوم، الرمز، hour)


@dataclass
class Earnings:
    status: str                                              # ok · no_key · failed
    rows: List[Row] = field(default_factory=list)            # لرموزنا بس
    frm: Optional[dt.date] = None
    to: Optional[dt.date] = None
    per_day: Dict[dt.date, int] = field(default_factory=dict)   # عدد الشركات في السوق كله لكل يوم جلسة

    @property
    def ok(self) -> bool:
        return self.status == "ok"


class _Fail(Exception):
    pass


def _items(payload) -> List[Row]:
    if not isinstance(payload, dict) or not isinstance(payload.get("earningsCalendar"), list):
        raise _Fail("شكل رد ما نعرفه")
    out = []
    for it in payload["earningsCalendar"]:
        if not isinstance(it, dict) or not isinstance(it.get("symbol"), str) or not isinstance(it.get("date"), str):
            raise _Fail("عنصر بلا symbol أو date")
        try:
            d = dt.date.fromisoformat(it["date"][:10])
        except ValueError:
            raise _Fail("تاريخ ما نعرفه")
        h = it.get("hour")
        h = h.strip().lower() if isinstance(h, str) else ""
        out.append((d, it["symbol"].strip().upper(), h if h in HOURS else ""))
    return out


def _get(get, key: str, params: dict) -> List[Row]:
    try:
        r = get(URL, params=params, headers={"X-Finnhub-Token": key}, timeout=TIMEOUT)
    except Exception as e:                                    # النوع بس: ما نطبع تفاصيل الطلب
        raise _Fail(type(e).__name__)
    if getattr(r, "status_code", None) != 200:
        raise _Fail(f"HTTP {getattr(r, 'status_code', '?')}")
    try:
        payload = r.json()
    except ValueError:
        raise _Fail("الرد مو JSON")
    return _items(payload)


def session_days(frm: dt.date, to: dt.date) -> List[dt.date]:
    out, d = [], frm
    while d <= to:
        if T.is_session_day(d):
            out.append(d)
        d += dt.timedelta(days=1)
    return out


def combine(day_items: Dict[dt.date, List[Row]], sym_items: Dict[str, List[Row]],
            frm: dt.date, to: dt.date, syms) -> Earnings:
    want = {str(s).strip().upper() for s in syms}
    per_day = {d: sum(1 for r in items if r[0] == d) for d, items in day_items.items()}
    rows = set()
    for items in day_items.values():
        rows |= {r for r in items if r[1] in want and frm <= r[0] <= to}
    for s, items in sym_items.items():
        rows |= {r for r in items if r[1] == s and frm <= r[0] <= to}
    known = {(d, s) for d, s, h in rows if h}
    rows = {r for r in rows if r[2] or (r[0], r[1]) not in known}
    status = "ok" if all(per_day.get(d) for d in day_items) else "failed"
    return Earnings(status, sorted(rows) if status == "ok" else [], frm, to, per_day)


def fetch(frm: dt.date, to: dt.date, syms, key: Optional[str] = None, get=requests.get) -> Earnings:
    key = (getattr(config, "FINNHUB_API_KEY", "") if key is None else key or "").strip()
    if not key:
        print("  [earnings] FINNHUB_API_KEY مو محطوط — ما انطلب Finnhub، وسطر الأرباح يقول «تأكد بنفسك»")
        return Earnings("no_key", frm=frm, to=to)
    days = session_days(frm, to)
    want = sorted({str(s).strip().upper() for s in syms})
    jobs = ([("day", d, {"from": d.isoformat(), "to": d.isoformat()}) for d in days]
            + [("sym", s, {"from": frm.isoformat(), "to": to.isoformat(), "symbol": s}) for s in want])
    try:
        with ThreadPoolExecutor(max_workers=max(1, min(MAX_WORKERS, len(jobs)))) as ex:
            replies = list(ex.map(lambda j: _get(get, key, j[2]), jobs))
    except _Fail as e:
        print(f"  [earnings] {frm}→{to}: failed · {e}")
        return Earnings("failed", frm=frm, to=to)
    day_items = {j[1]: r for j, r in zip(jobs, replies) if j[0] == "day"}
    sym_items = {j[1]: r for j, r in zip(jobs, replies) if j[0] == "sym"}
    e = combine(day_items, sym_items, frm, to, want)
    counts = " ".join(f"{d:%m-%d}:{n}" for d, n in sorted(e.per_day.items()))
    print(f"  [earnings] {frm}→{to}: {e.status} · السوق {counts} · رموزنا {len(e.rows)}"
          + ("" if e.ok else " · يوم جلسة فاضي للسوق كله"))
    return e
