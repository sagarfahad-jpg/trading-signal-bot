"""
أرباح رموز البوت (PR-D) — معلومات فقط في بطاقة 09:15، من Finnhub (API رسمي بمفتاح مجاني، استخدام شخصي).

  GET https://finnhub.io/api/v1/calendar/earnings?from=YYYY-MM-DD&to=YYYY-MM-DD
  → {"earningsCalendar": [{"symbol", "date", "hour", "year", "quarter", "epsEstimate", ...}, ...]}
  hour: bmo قبل الافتتاح · amc بعد الإغلاق · dmh خلال السوق · فاضي = الوقت ما انعلن.

نسحب كل الشركات للمدى ونفلتر رموزنا هنا (طلب واحد). المفتاح FINNHUB_API_KEY في Railway، ويُرسل في الترويسة
X-Finnhub-Token — ما يطلع في أي رابط ولا سجل.

الفشل (البطاقة تكتب «المصدر ما رد، تأكد بنفسك»، وما تكتب «ما فيه أرباح» أبدًا):
  خطأ شبكة أو مهلة · رد غير 200 · JSON مو بالشكل المعروف · عنصر بلا symbol أو date ·
  ولا شركة في السوق كله ليوم جلسة داخل المدى (القائمة الفاضية تنحسب فشل).
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

import requests

import config
import talaria as T

URL     = "https://finnhub.io/api/v1/calendar/earnings"
TIMEOUT = (5, 10)                 # اتصال · قراءة (ثواني). فوقها مهلة open_cards الصلبة 15 ث
HOURS   = ("bmo", "dmh", "amc", "")


@dataclass
class Earnings:
    status: str                                              # ok · no_key · failed
    rows: List[Tuple[dt.date, str, str]] = field(default_factory=list)   # (اليوم، الرمز، hour) لرموزنا
    frm: Optional[dt.date] = None
    to: Optional[dt.date] = None

    @property
    def ok(self) -> bool:
        return self.status == "ok"


def parse(payload, frm: dt.date, to: dt.date, syms) -> Earnings:
    """رد Finnhub → Earnings. أي شكل ما نعرفه، أو يوم جلسة بلا ولا شركة في السوق كله → failed."""
    if not isinstance(payload, dict) or not isinstance(payload.get("earningsCalendar"), list):
        return Earnings("failed", frm=frm, to=to)
    want = {str(s).strip().upper() for s in syms}
    per_day, rows = {}, set()
    for it in payload["earningsCalendar"]:
        if not isinstance(it, dict) or not isinstance(it.get("symbol"), str) or not isinstance(it.get("date"), str):
            return Earnings("failed", frm=frm, to=to)
        try:
            d = dt.date.fromisoformat(it["date"][:10])
        except ValueError:
            return Earnings("failed", frm=frm, to=to)
        if not (frm <= d <= to):
            continue
        per_day[d] = per_day.get(d, 0) + 1
        sym = it["symbol"].strip().upper()
        if sym in want:
            h = it.get("hour")
            h = h.strip().lower() if isinstance(h, str) else ""
            rows.add((d, sym, h if h in HOURS else ""))
    d = frm
    while d <= to:
        if T.is_session_day(d) and not per_day.get(d):
            return Earnings("failed", frm=frm, to=to)
        d += dt.timedelta(days=1)
    return Earnings("ok", sorted(rows), frm, to)


def fetch(frm: dt.date, to: dt.date, syms, key: Optional[str] = None, get=requests.get) -> Earnings:
    key = getattr(config, "FINNHUB_API_KEY", "") if key is None else key
    if not (key or "").strip():
        return Earnings("no_key", frm=frm, to=to)
    try:
        r = get(URL, params={"from": frm.isoformat(), "to": to.isoformat()},
                headers={"X-Finnhub-Token": key.strip()}, timeout=TIMEOUT)
    except Exception as e:                                    # النوع بس: ما نطبع تفاصيل الطلب
        print(f"  [earnings] {type(e).__name__}")
        return Earnings("failed", frm=frm, to=to)
    if getattr(r, "status_code", None) != 200:
        print(f"  [earnings] HTTP {getattr(r, 'status_code', '?')}")
        return Earnings("failed", frm=frm, to=to)
    try:
        payload = r.json()
    except ValueError:
        print("  [earnings] الرد مو JSON")
        return Earnings("failed", frm=frm, to=to)
    e = parse(payload, frm, to, syms)
    n = len(payload.get("earningsCalendar") or []) if isinstance(payload, dict) else 0
    print(f"  [earnings] {frm}→{to}: {e.status} · السوق {n} · رموزنا {len(e.rows)}")
    return e
