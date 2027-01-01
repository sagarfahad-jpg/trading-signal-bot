"""درجات الأخبار + تنبيه + أخبار الأسبوع + الأرباح (PR-D) — بيانات وهمية، بلا شبكة ولا Telegram ولا Anthropic."""
import datetime as dt
import json
import os
import time

import pandas as pd
import pytest

import config
import earnings as E
import news_tiers as NT
import open_cards as oc
import talaria as T
from test_open_cards import Fakes, et

HERE = os.path.dirname(os.path.abspath(__file__))
PRC_CSV = os.path.join(HERE, "fixtures", "big_news_prc.csv")
GOLDEN = os.path.join(HERE, "fixtures", "prc_golden_cards.json")
D = dt.date


@pytest.fixture
def cal():
    return oc.load_calendar(legacy=False)


# ─── القائمة ──────────────────────────────────────────────────────────────────

def test_calendar_rows_valid(cal):
    rows, valid = cal
    assert valid == D(2027, 12, 31)
    n = 0
    for d, evs in rows.items():
        assert T.is_session_day(d), d
        for e in evs:
            n += 1
            assert e["source"] and e["event"] in NT.NAMES, e
            if e["tier"] == "prc_only":                                  # سطر PR-C بس
                assert e["event"] in oc.PRC_EVENTS, e
                continue
            assert e["tier"] in NT.TIERS, e
            if e["event"] == "FOMC_STRATEGY":
                assert e["time_et"] == "" and e["tier"] == "medium", e       # بلا قرار: بلا وقت ولا تنبيه
            else:
                assert len(e["time_et"]) == 5 and e["time_et"][2] == ":", e
    assert n == 131


def test_tier_assignment(cal):
    rows, _ = cal
    by = {}
    for evs in rows.values():
        for e in evs:
            by.setdefault(e["tier"], set()).add(e["event"])
    assert by["big"] == {"FOMC", "FOMC_PRESS", "CPI", "NFP", "PCE"}
    assert by["medium"] == {"FOMC_MINUTES", "FOMC_STRATEGY", "PPI", "RETAIL", "ISM_MFG", "ISM_SVC", "GDP", "JOLTS"}
    assert by["prc_only"] == {"FOMC"}
    assert [e["event"] for e in rows[D(2027, 2, 17)]] == ["RETAIL", "FOMC_MINUTES"]   # المحضر الجاي


def test_prc_rows_and_line_unchanged():
    """صفوف PR-C نفسها، وسطر PR-C نفسه لكل يوم في السنة (NEWS_TIERS=0)."""
    new, v1 = oc.load_calendar()
    old, v0 = oc.load_calendar(PRC_CSV)
    strip = lambda c: {d: [{k: v for k, v in e.items() if k != "tier"} for e in evs] for d, evs in c.items()}
    assert strip(new) == old and v1 == v0
    d = D(2027, 1, 1)
    while d <= D(2028, 1, 10):
        assert oc.news_line(d, new, v1) == oc.news_line(d, old, v0), d
        d += dt.timedelta(days=1)


# ─── NEWS_TIERS=0 = بطاقات PR-C حرف بحرف ──────────────────────────────────────

def _day(times, syms=("AAA", "BBB")):
    f = Fakes()
    oc.dc.get_bars_range, oc.dc.get_latest_trades_ts, oc.dc.get_news = f.bars, f.trades, f.news
    oc.send, oc._state = f.send, None
    steps = [oc.tick(et(t), syms_fn=lambda: list(syms)) for t in times]
    return steps, f.sent


@pytest.fixture
def isolated(monkeypatch):
    for name in ("get_bars_range", "get_latest_trades_ts", "get_news"):
        monkeypatch.setattr(oc.dc, name, getattr(oc.dc, name))
    monkeypatch.setattr(oc, "send", oc.send)
    monkeypatch.setattr(oc, "_state", None)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)


def test_news_tiers_off_matches_prc_golden(isolated, monkeypatch):
    monkeypatch.setattr(config, "NEWS_TIERS", "0")
    called = []
    monkeypatch.setattr(E, "fetch", lambda *a, **k: called.append(1))
    g = json.load(open(GOLDEN, encoding="utf-8"))
    for k, times in g["times"].items():
        steps, sent = _day(times)
        assert steps == g["expected"][k]["steps"], k
        assert sent == g["expected"][k]["sent"], k              # بايت ببايت، والتنبيه ما يطلع 13:50
    assert called == []                                          # ولا طلب أرباح


# ─── سطر اليوم ────────────────────────────────────────────────────────────────

def test_day_line_fomc_winter(cal):
    assert NT.day_line(D(2027, 1, 27), *cal) == (
        "📅 أخبار اليوم:\n"
        "🔴 كبيرة: قرار الفيدرالي 22:00 (14:00 نيويورك) · مؤتمر رئيس الفيدرالي 22:30 (14:30 نيويورك)")


def test_day_line_after_dst(cal):
    """بعد تغيّر التوقيت الصيفي (14 مارس): قرار 17 مارس = 21:00 الرياض."""
    assert NT.day_line(D(2027, 3, 17), *cal) == (
        "📅 أخبار اليوم:\n"
        "🔴 كبيرة: قرار الفيدرالي + التوقعات 21:00 (14:00 نيويورك) · مؤتمر رئيس الفيدرالي 21:30 (14:30 نيويورك)")


def test_day_line_big_and_medium(cal):
    assert NT.day_line(D(2027, 2, 17), *cal) == (
        "📅 أخبار اليوم:\n"
        "🟡 متوسطة: مبيعات التجزئة 16:30 (08:30 نيويورك) · محضر الفيدرالي 22:00 (14:00 نيويورك)")
    assert NT.day_line(D(2027, 6, 9), *cal).splitlines()[1] == (
        "🔴 كبيرة: PCE (تضخم الإنفاق) 15:30 (08:30 نيويورك) · قرار الفيدرالي + التوقعات 21:00 (14:00 نيويورك)"
        " · مؤتمر رئيس الفيدرالي 21:30 (14:30 نيويورك)")


def test_oct27_strategy_meeting_no_decision(cal):
    """الفيدرالي (2026-11-12): اجتماع 26–27 أكتوبر 2027 للاستراتيجية، بلا إعلان قرار ولا مؤتمر."""
    line = NT.day_line(D(2027, 10, 27), *cal)
    assert line == "📅 أخبار اليوم:\n🟡 متوسطة: اجتماع الفيدرالي للاستراتيجية — بلا قرار"
    assert "قرار الفيدرالي" not in line and "مؤتمر" not in line
    assert NT.alert_plan(D(2027, 10, 27), cal[0]) == []
    assert NT.week_section(D(2027, 10, 25), *cal, ok([])).splitlines()[1:3] == [
        "الأربعاء 10-27: 🟡 اجتماع الفيدرالي للاستراتيجية — بلا قرار",
        "الخميس 10-28: 🟡 GDP (الناتج المحلي) 15:30 (08:30 نيويورك)"]
    # بطاقة PR-C (NEWS_TIERS=0) زي ما هي
    assert oc.news_line(D(2027, 10, 27), *oc.load_calendar()) == "📅 اليوم: FOMC 14:00 ET (21:00 الرياض) — اجتماع استراتيجية"   # صيفي لين 7 نوفمبر
    # محضره ينزل حسب القاعدة يوم قرار نوفمبر: مو أكيد
    assert "🟡 متوسطة: محضر الفيدرالي (مو أكيد) 22:00 (14:00 نيويورك)" in NT.day_line(D(2027, 11, 17), *cal)


def test_day_line_empty_and_expired(cal):
    assert NT.day_line(D(2027, 1, 19), *cal) == "📅 ما فيه أخبار كبيرة ولا متوسطة اليوم"
    assert NT.day_line(D(2028, 1, 3), *cal) == "📅 قائمة الأخبار منتهية — تحتاج تحديث"


# ─── الأرباح: الطلبات والفشل ─────────────────────────────────────────────────

FRM, TO = D(2027, 1, 19), D(2027, 1, 22)


def market(frm, to, ours=()):
    """السوق كله: شركة وهمية لكل يوم جلسة، ورموزنا فوقها → {يوم: [عناصر]}."""
    out, d = {}, frm
    while d <= to:
        if T.is_session_day(d):
            out[d] = [{"symbol": f"Z{d:%m%d}", "date": d.isoformat(), "hour": "amc", "year": 2026, "quarter": 4}]
        d += dt.timedelta(days=1)
    for s, dd, h in ours:
        out.setdefault(D.fromisoformat(dd), []).append({"symbol": s, "date": dd, "hour": h, "epsEstimate": 1.2})
    return out


def payload(frm, to, ours=()):
    return {"earningsCalendar": [i for items in market(frm, to, ours).values() for i in items]}


class Resp:
    def __init__(self, code=200, body=None, bad_json=False):
        self.status_code, self.body, self.bad_json = code, body, bad_json

    def json(self):
        if self.bad_json:
            raise ValueError("not json")
        return self.body


class Finnhub:
    """Finnhub وهمي: طلب اليوم يرجّع قائمة اليوم (ممكن تنقص)، وطلب الرمز يرجّع عناصره في المدى."""

    def __init__(self, days, sym_extra=(), day_cut=None, fail=None):
        self.days, self.sym_extra, self.day_cut, self.fail = days, list(sym_extra), day_cut or {}, fail or {}
        self.calls = []

    def __call__(self, url, params=None, headers=None, timeout=None):
        self.calls.append(dict(url=url, params=dict(params), headers=headers, timeout=timeout))
        frm, to = D.fromisoformat(params["from"]), D.fromisoformat(params["to"])
        key = params.get("symbol") or frm
        if key in self.fail:
            return self.fail[key]
        if "symbol" in params:
            items = [i for d, its in self.days.items() if frm <= d <= to for i in its if i["symbol"] == params["symbol"]]
            items += [i for i in self.sym_extra if i["symbol"] == params["symbol"]]
        else:
            items = [i for i in self.days.get(frm, []) if i["symbol"] not in self.day_cut.get(frm, ())]
        return Resp(200, {"earningsCalendar": items})


def test_fetch_per_day_and_per_symbol(capsys):
    fh = Finnhub(market(FRM, TO, [("AAA", "2027-01-19", "amc"), ("bbb", "2027-01-20", "bmo"),
                                  ("CCC", "2027-01-21", "bmo"), ("AAA", "2027-01-22", "xyz")]))
    e = E.fetch(FRM, TO, ["AAA", "BBB"], key="k-123", get=fh)
    assert e.ok and e.rows == [(D(2027, 1, 19), "AAA", "amc"), (D(2027, 1, 20), "BBB", "bmo"),
                               (D(2027, 1, 22), "AAA", "")]          # وقت ما نعرفه = ما انعلن
    got = sorted((c["params"].get("symbol", ""), c["params"]["from"], c["params"]["to"]) for c in fh.calls)
    assert got == [("", "2027-01-19", "2027-01-19"), ("", "2027-01-20", "2027-01-20"),
                   ("", "2027-01-21", "2027-01-21"), ("", "2027-01-22", "2027-01-22"),
                   ("AAA", "2027-01-19", "2027-01-22"), ("BBB", "2027-01-19", "2027-01-22")]
    assert all(c["url"] == "https://finnhub.io/api/v1/calendar/earnings" and c["timeout"] == E.TIMEOUT
               and c["headers"] == {"X-Finnhub-Token": "k-123"} and "token" not in c["params"] for c in fh.calls)
    assert e.per_day == {D(2027, 1, 19): 2, D(2027, 1, 20): 2, D(2027, 1, 21): 2, D(2027, 1, 22): 2}
    assert "السوق 01-19:2 01-20:2 01-21:2 01-22:2 · رموزنا 3" in capsys.readouterr().out   # عدد الشركات لكل يوم


def test_cut_day_list_still_finds_symbol():
    """لو انقصّت قائمة اليوم وطاح منها رمزنا، طلب الرمز يلقاه — ما تقول البطاقة «ما فيه» بالغلط."""
    fh = Finnhub(market(FRM, TO, [("AAA", "2027-01-20", "amc")]), day_cut={D(2027, 1, 20): {"AAA"}})
    e = E.fetch(FRM, TO, ["AAA"], key="k", get=fh)
    assert e.ok and e.rows == [(D(2027, 1, 20), "AAA", "amc")]


def test_known_hour_beats_unannounced():
    fh = Finnhub(market(FRM, TO, [("AAA", "2027-01-20", "")]),
                 sym_extra=[{"symbol": "AAA", "date": "2027-01-20", "hour": "bmo"}])
    assert E.fetch(FRM, TO, ["AAA"], key="k", get=fh).rows == [(D(2027, 1, 20), "AAA", "bmo")]


def test_holidays_in_range_not_requested():
    """الجمعة 15 → الثلاثاء 19 (الويكند وعطلة MLK): طلب يوم للجلسات بس."""
    fh = Finnhub(market(D(2027, 1, 15), D(2027, 1, 19)))
    assert E.fetch(D(2027, 1, 15), D(2027, 1, 19), ["AAA"], key="k", get=fh).ok
    assert sorted(c["params"]["from"] for c in fh.calls if "symbol" not in c["params"]) == ["2027-01-15", "2027-01-19"]


def test_empty_market_day_is_failure(capsys):
    days = market(FRM, TO, [("AAA", "2027-01-19", "amc")])
    days[D(2027, 1, 21)] = []
    e = E.fetch(FRM, TO, ["AAA"], key="k", get=Finnhub(days))
    assert e.status == "failed" and e.rows == []
    assert "01-21:0" in capsys.readouterr().out


@pytest.mark.parametrize("bad", [
    Resp(200, {}), Resp(200, {"earningsCalendar": {"a": 1}}), Resp(200, {"earningsCalendar": ["AAA"]}),
    Resp(200, {"earningsCalendar": [{"symbol": "AAA"}]}), Resp(200, {"earningsCalendar": [{"symbol": "AAA", "date": "soon"}]}),
    Resp(200, []), Resp(200, None), Resp(200, bad_json=True),
    Resp(429, {}), Resp(403, {"error": "You don't have access to this resource."}),
])
@pytest.mark.parametrize("where", [D(2027, 1, 20), "AAA"])
def test_any_bad_reply_is_failure(bad, where):
    e = E.fetch(FRM, TO, ["AAA"], key="k", get=Finnhub(market(FRM, TO), fail={where: bad}))
    assert e.status == "failed" and e.rows == []


def test_network_error_is_failure_and_key_not_logged(capsys):
    def get(*a, **k):
        raise TimeoutError("read timeout")
    assert E.fetch(FRM, TO, ["AAA"], key="secret-k", get=get).status == "failed"
    out = capsys.readouterr().out
    assert "TimeoutError" in out and "secret-k" not in out


def test_fetch_no_key_makes_no_request_and_logs(capsys):
    assert E.fetch(FRM, TO, ["AAA"], key="", get=lambda *a, **k: pytest.fail("طلب بلا مفتاح")).status == "no_key"
    assert "[earnings] FINNHUB_API_KEY مو محطوط" in capsys.readouterr().out


# ─── الأرباح: النص ────────────────────────────────────────────────────────────

def ok(rows, frm=FRM, to=TO):
    return E.Earnings("ok", sorted((D(*d), s, h) for d, s, h in rows), frm, to)


def test_earnings_three_groups():
    e = ok([((2027, 1, 19), "AMD", "bmo"), ((2027, 1, 19), "AAPL", "amc"), ((2027, 1, 19), "MSFT", "amc"),
            ((2027, 1, 21), "NVDA", "bmo")])
    assert NT.earnings_lines(D(2027, 1, 19), e) == [
        "💼 أرباح رموزك (حسب Finnhub):",
        "• اليوم قبل الافتتاح: AMD",
        "• اليوم بعد الإغلاق: AAPL · MSFT",
        "• بكرة قبل الافتتاح: —"]                                    # NVDA بعد بكرة: مو من المجموعات


def test_earnings_unannounced_and_during_market():
    e = ok([((2027, 1, 19), "TSLA", ""), ((2027, 1, 19), "META", "dmh"), ((2027, 1, 20), "NVDA", ""),
            ((2027, 1, 20), "AMD", "bmo")])
    assert NT.earnings_lines(D(2027, 1, 19), e) == [
        "💼 أرباح رموزك (حسب Finnhub):",
        "• اليوم قبل الافتتاح: —",
        "• اليوم بعد الإغلاق: —",
        "• بكرة قبل الافتتاح: AMD",
        "• اليوم خلال السوق: META",
        "• اليوم، الوقت ما انعلن: TSLA",
        "• بكرة، الوقت ما انعلن: NVDA"]


def test_earnings_next_session_named_when_not_tomorrow():
    """الجمعة 15 يناير: الجلسة الجاية الثلاثاء (الاثنين عطلة MLK)."""
    e = ok([((2027, 1, 19), "AMD", "bmo")], D(2027, 1, 15), D(2027, 1, 19))
    assert NT.earnings_lines(D(2027, 1, 15), e)[3] == "• الثلاثاء قبل الافتتاح: AMD"
    assert NT.earnings_range(D(2027, 1, 15), False) == (D(2027, 1, 15), D(2027, 1, 19))


def test_earnings_none_only_when_reply_is_sound():
    assert NT.earnings_lines(D(2027, 1, 19), ok([])) == [
        "💼 أرباح رموزك (حسب Finnhub): ما فيه، لا اليوم ولا قبل افتتاح بكرة"]
    assert NT.earnings_lines(D(2027, 1, 19), E.Earnings("failed")) == ["💼 الأرباح: المصدر ما رد، تأكد بنفسك"]
    assert NT.earnings_lines(D(2027, 1, 19), None) == ["💼 الأرباح: المصدر ما رد، تأكد بنفسك"]
    assert NT.earnings_lines(D(2027, 1, 19), E.Earnings("no_key")) == [
        "💼 الأرباح: مفتاح Finnhub مو محطوط، تأكد بنفسك"]


# ─── أخبار الأسبوع ────────────────────────────────────────────────────────────

def test_week_monday_holiday_and_no_news(cal):
    """أسبوع 18 يناير: الاثنين عطلة MLK → القسم في بطاقة الثلاثاء، وما فيه أخبار."""
    assert oc.first_session_of_week(D(2027, 1, 19)) and NT.earnings_range(D(2027, 1, 19), True) == (FRM, TO)
    assert NT.week_section(D(2027, 1, 19), *cal, ok([])) == (
        "📆 أخبار الأسبوع\n"
        "ما فيه أخبار كبيرة أو متوسطة هالأسبوع\n"
        "💼 ما فيه أرباح لرموزك هالأسبوع (حسب Finnhub)")


def test_week_day_by_day(cal):
    e = ok([((2027, 1, 26), "MSFT", "amc"), ((2027, 1, 27), "META", "amc"), ((2027, 1, 27), "TSLA", "amc"),
            ((2027, 1, 28), "AAPL", "amc")], D(2027, 1, 25), D(2027, 1, 29))
    assert NT.week_section(D(2027, 1, 25), *cal, e) == (
        "📆 أخبار الأسبوع\n"
        "الأربعاء 01-27: 🔴 قرار الفيدرالي 22:00 (14:00 نيويورك) · 🔴 مؤتمر رئيس الفيدرالي 22:30 (14:30 نيويورك)\n"
        "الخميس 01-28: 🟡 GDP (الناتج المحلي) 16:30 (08:30 نيويورك)\n"
        "💼 أرباح رموزك هالأسبوع (حسب Finnhub):\n"
        "• الثلاثاء 01-26 بعد الإغلاق: MSFT\n"
        "• الأربعاء 01-27 بعد الإغلاق: META · TSLA\n"
        "• الخميس 01-28 بعد الإغلاق: AAPL")


def test_week_earnings_failure_keeps_economic_news(cal):
    s = NT.week_section(D(2027, 1, 4), *cal, E.Earnings("failed"))
    assert s.splitlines() == [
        "📆 أخبار الأسبوع",
        "الثلاثاء 01-05: 🟡 ISM الصناعة 18:00 (10:00 نيويورك) · 🟡 JOLTS (الوظائف الشاغرة) 18:00 (10:00 نيويورك)",
        "الخميس 01-07: 🟡 ISM الخدمات 18:00 (10:00 نيويورك)",
        "الجمعة 01-08: 🔴 NFP (الوظائف) 16:30 (08:30 نيويورك)",
        "💼 أرباح الأسبوع: المصدر ما رد، تأكد بنفسك"]


def test_week_expired(cal):
    assert NT.week_section(D(2028, 1, 3), *cal, ok([])).splitlines()[1] == "قائمة الأخبار منتهية — تحتاج تحديث"


def test_week_section_only_on_first_session(cal):
    top, news = NT.pre_sections(D(2027, 1, 20), *cal, ok([]), False)
    assert top == "" and news.startswith("📅 ما فيه أخبار كبيرة ولا متوسطة اليوم\n💼")


# ─── التنبيه ──────────────────────────────────────────────────────────────────

def test_fomc_one_alert_at_1350(cal):
    plan = NT.alert_plan(D(2027, 1, 27), cal[0])
    assert [(a, s, [e["event"] for e in evs]) for a, s, evs in plan] == [
        (et("2027-01-27 13:50"), et("2027-01-27 14:00"), ["FOMC", "FOMC_PRESS"])]
    key, text = NT.due_alert(D(2027, 1, 27), plan, set(), et("2027-01-27 13:50"))
    assert text == ("⏰ بعد 10 دقايق: قرار الفيدرالي 22:00 الرياض (14:00 نيويورك)، ومؤتمر رئيس الفيدرالي"
                    " 22:30 الرياض (14:30 نيويورك). معلومة بس، الإشارات ما تتغيّر.")


def test_alert_after_dst(cal):
    plan = NT.alert_plan(D(2027, 3, 17), cal[0])
    _, text = NT.due_alert(D(2027, 3, 17), plan, set(), et("2027-03-17 13:50"))
    assert text == ("⏰ بعد 10 دقايق: قرار الفيدرالي + التوقعات 21:00 الرياض (14:00 نيويورك)، ومؤتمر رئيس"
                    " الفيدرالي 21:30 الرياض (14:30 نيويورك). معلومة بس، الإشارات ما تتغيّر.")


@pytest.mark.parametrize("day", [D(2027, 1, 13), D(2027, 1, 5), D(2027, 2, 17), D(2027, 1, 19)])
def test_no_alert_before_open_or_for_medium(cal, day):
    """CPI 08:30 قبل الافتتاح · ISM/JOLTS 10:00 ومحضر 14:00 متوسطة · يوم بلا أخبار."""
    assert NT.alert_plan(day, cal[0]) == []


def test_alert_window_after_restart(cal):
    plan = NT.alert_plan(D(2027, 1, 27), cal[0])
    day = D(2027, 1, 27)
    assert NT.due_alert(day, plan, set(), et("2027-01-27 13:49:59")) is None
    assert NT.due_alert(day, plan, set(), et("2027-01-27 13:55"))[1].startswith("⏰ بعد 5 دقايق: ")
    assert NT.due_alert(day, plan, set(), et("2027-01-27 13:58:30"))[1].startswith("⏰ بعد دقيقتين: ")
    assert NT.due_alert(day, plan, set(), et("2027-01-27 13:59:30"))[1].startswith("⏰ بعد دقيقة: ")
    assert NT.due_alert(day, plan, set(), et("2027-01-27 14:00")) is None        # الخبر نزل: لا تنبيه متأخر


def test_alert_never_on_holiday(monkeypatch):
    st = oc.DayState(day=D(2027, 1, 18))
    monkeypatch.setattr(oc, "load_calendar", lambda *a, **k: pytest.fail("ما يقرأ القائمة في العطلة"))
    assert oc.do_alert(st, et("2027-01-18 13:50")) is None


# ─── يوم كامل بالدرجات ───────────────────────────────────────────────────────

@pytest.fixture
def earn_calls(monkeypatch):
    calls, real = [], E.fetch

    def fake(frm, to, syms, key=None, get=None):
        calls.append((frm, to, list(syms)))
        fh = Finnhub(market(frm, to, [("AAA", "2027-01-19", "amc"), ("BBB", "2027-01-20", "bmo"),
                                      ("AAA", "2027-01-27", "amc")]))
        return real(frm, to, syms, key="test-key", get=fh)
    monkeypatch.setattr(E, "fetch", fake)
    monkeypatch.setattr(config, "NEWS_TIERS", "1")
    return calls


def test_first_session_card_with_week_and_earnings(isolated, earn_calls):
    steps, sent = _day(["2027-01-19 09:10", "2027-01-19 09:13", "2027-01-19 09:15"])
    assert steps == ["prep", "label", "pre"]
    assert earn_calls == [(FRM, TO, ["AAA", "BBB"])]
    lines = sent[0].split("\n\n")[0:3]
    assert lines[0] == "🌅 تقدير قبل الافتتاح — 2027-01-19 · 09:15 ET (17:15 الرياض)"
    assert lines[1] == ("📆 أخبار الأسبوع\n"
                        "ما فيه أخبار كبيرة أو متوسطة هالأسبوع\n"
                        "💼 أرباح رموزك هالأسبوع (حسب Finnhub):\n"
                        "• الثلاثاء 01-19 بعد الإغلاق: AAA\n"
                        "• الأربعاء 01-20 قبل الافتتاح: BBB")
    assert lines[2] == ("القراءة من سعر ما قبل الافتتاح وتتغيّر عند 9:30\n"
                        "📅 ما فيه أخبار كبيرة ولا متوسطة اليوم\n"
                        "💼 أرباح رموزك (حسب Finnhub):\n"
                        "• اليوم قبل الافتتاح: —\n"
                        "• اليوم بعد الإغلاق: AAA\n"
                        "• بكرة قبل الافتتاح: BBB")


def test_fomc_day_card_and_single_alert(isolated, earn_calls):
    steps, sent = _day(["2027-01-27 09:10", "2027-01-27 09:13", "2027-01-27 09:15", "2027-01-27 09:31",
                        "2027-01-27 09:52", "2027-01-27 13:49", "2027-01-27 13:50", "2027-01-27 13:50:15",
                        "2027-01-27 14:20", "2027-01-27 14:25"])
    assert earn_calls == [(D(2027, 1, 27), D(2027, 1, 28), ["AAA", "BBB"])]     # مو أول جلسة: اليوم وبكرة
    assert steps[5:] == [None, "alert", None, None, None]                          # تنبيه واحد للقرار والمؤتمر
    pre = sent[0]
    assert "📆" not in pre and "🔴 كبيرة: قرار الفيدرالي 22:00 (14:00 نيويورك)" in pre
    assert "• اليوم بعد الإغلاق: AAA" in pre
    assert sent[-1].startswith("⏰ بعد 10 دقايق: قرار الفيدرالي 22:00 الرياض (14:00 نيويورك)")
    assert sum(m.startswith("⏰") for m in sent) == 1


def test_no_finnhub_key_card_says_check_yourself(isolated, monkeypatch):
    monkeypatch.setattr(config, "NEWS_TIERS", "1")
    steps, sent = _day(["2027-01-20 09:10", "2027-01-20 09:15"])
    assert steps == ["prep", "pre"] and "💼 الأرباح: مفتاح Finnhub مو محطوط، تأكد بنفسك" in sent[0]


def test_earnings_timeout_card_on_time(isolated, monkeypatch):
    monkeypatch.setattr(config, "NEWS_TIERS", "1")
    monkeypatch.setattr(oc, "NET_TIMEOUT_SEC", 0.2)
    monkeypatch.setattr(E, "fetch", lambda *a, **k: time.sleep(1.5))
    t0 = time.monotonic()
    steps, sent = _day(["2027-01-20 09:10", "2027-01-20 09:15"])
    assert steps == ["prep", "pre"] and time.monotonic() - t0 < 1.4
    assert "💼 الأرباح: المصدر ما رد، تأكد بنفسك" in sent[0]
