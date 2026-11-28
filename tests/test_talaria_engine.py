"""محرك تالاريا النقي — التقويم، قراءة الافتتاح، الزنادات، قاعدة الحجم، وحكم النتيجة. لا شبكة."""
import datetime as dt
import gzip
import json
import os

import pandas as pd
import pytest

import talaria as T

TZ = "America/New_York"
FIX = os.path.join(os.path.dirname(__file__), "fixtures")


# ─── أدوات ────────────────────────────────────────────────────────────────────

def _frame(rows, day="2026-09-10", start="09:30"):
    idx = pd.date_range(f"{day} {start}", periods=len(rows), freq="5min", tz=TZ)
    return pd.DataFrame(rows, index=idx, columns=["Open", "High", "Low", "Close"])


def _prev(*ranges, close_up=True):
    """جلسات سابقة: كل عنصر (low, high). الإغلاق قرب القمة إن close_up وإلا قرب القاع."""
    out = []
    d = dt.date(2026, 8, 20)
    for lo, hi in ranges:
        o, c = (lo + 0.1, hi - 0.1) if close_up else (hi - 0.1, lo + 0.1)
        out.append(T.SessionSummary(d, o, hi, lo, c))
        d += dt.timedelta(days=1)
    return out


def _flat(n, px=100.0, w=0.2):
    return [[px, px + w, px - w, px]] * n


def _labels(scan):
    return [e.label for e in scan.events]


def _et(s):
    return pd.Timestamp(s, tz=TZ)


# ─── التقويم ──────────────────────────────────────────────────────────────────

# إغلاقات بورصة نيويورك الكاملة وأنصاف جلساتها — قائمة مكتوبة يدويًا، مستقلة عن القاعدة
# (2026–2028 مطابقة لتقويم NYSE المنشور).
HOLIDAYS = """
2015-1-1 2015-1-19 2015-2-16 2015-4-3 2015-5-25 2015-7-3 2015-9-7 2015-11-26 2015-12-25
2016-1-1 2016-1-18 2016-2-15 2016-3-25 2016-5-30 2016-7-4 2016-9-5 2016-11-24 2016-12-26
2017-1-2 2017-1-16 2017-2-20 2017-4-14 2017-5-29 2017-7-4 2017-9-4 2017-11-23 2017-12-25
2018-1-1 2018-1-15 2018-2-19 2018-3-30 2018-5-28 2018-7-4 2018-9-3 2018-11-22 2018-12-25
2019-1-1 2019-1-21 2019-2-18 2019-4-19 2019-5-27 2019-7-4 2019-9-2 2019-11-28 2019-12-25
2020-1-1 2020-1-20 2020-2-17 2020-4-10 2020-5-25 2020-7-3 2020-9-7 2020-11-26 2020-12-25
2021-1-1 2021-1-18 2021-2-15 2021-4-2 2021-5-31 2021-7-5 2021-9-6 2021-11-25 2021-12-24
2022-1-17 2022-2-21 2022-4-15 2022-5-30 2022-6-20 2022-7-4 2022-9-5 2022-11-24 2022-12-26
2023-1-2 2023-1-16 2023-2-20 2023-4-7 2023-5-29 2023-6-19 2023-7-4 2023-9-4 2023-11-23 2023-12-25
2024-1-1 2024-1-15 2024-2-19 2024-3-29 2024-5-27 2024-6-19 2024-7-4 2024-9-2 2024-11-28 2024-12-25
2025-1-1 2025-1-20 2025-2-17 2025-4-18 2025-5-26 2025-6-19 2025-7-4 2025-9-1 2025-11-27 2025-12-25
2026-1-1 2026-1-19 2026-2-16 2026-4-3 2026-5-25 2026-6-19 2026-7-3 2026-9-7 2026-11-26 2026-12-25
2027-1-1 2027-1-18 2027-2-15 2027-3-26 2027-5-31 2027-6-18 2027-7-5 2027-9-6 2027-11-25 2027-12-24
2028-1-17 2028-2-21 2028-4-14 2028-5-29 2028-6-19 2028-7-4 2028-9-4 2028-11-23 2028-12-25
""".split()
HALF_DAYS = """
2015-11-27 2015-12-24 2016-11-25 2017-7-3 2017-11-24 2018-7-3 2018-11-23 2018-12-24
2019-7-3 2019-11-29 2019-12-24 2020-11-27 2020-12-24 2021-11-26 2022-11-25 2023-7-3 2023-11-24
2024-7-3 2024-11-29 2024-12-24 2025-7-3 2025-11-28 2025-12-24 2026-11-27 2026-12-24
2027-11-26 2028-7-3 2028-11-24
""".split()


def _dates(items):
    return {dt.date(*map(int, s.split("-"))) for s in items}


def test_calendar_matches_nyse_closures_2015_2028():
    hol, half = _dates(HOLIDAYS), _dates(HALF_DAYS)
    d, end = dt.date(2015, 1, 1), dt.date(2028, 12, 31)
    got_hol, got_half = set(), set()
    while d <= end:
        if T.is_us_holiday(d):
            got_hol.add(d)
        if T.is_us_half_day(d):
            got_half.add(d)
        d += dt.timedelta(days=1)
    assert got_hol == hol
    assert got_half == half
    assert T.session_end_min(dt.date(2026, 11, 27)) == 13 * 60
    assert T.session_end_min(dt.date(2026, 11, 25)) == 16 * 60
    assert not T.is_session_day(dt.date(2026, 11, 26)) and not T.is_session_day(dt.date(2026, 11, 28))


def test_split_sessions_skips_holiday_and_cuts_half_day():
    # شموع على مدار الساعة (كالعقود): عيد الشكر 26 نوفمبر يُتخطى، والجمعة 27 تنتهي 13:00
    idx = pd.date_range("2026-11-25 00:00", "2026-11-27 23:55", freq="5min", tz=TZ)
    df = pd.DataFrame({"Open": 1.0, "High": 2.0, "Low": 0.5, "Close": 1.5}, index=idx)
    sess = T.split_sessions(df)
    assert [d for d, _ in sess] == [dt.date(2026, 11, 25), dt.date(2026, 11, 27)]
    wed, fri = sess[0][1], sess[1][1]
    assert len(wed) == 78 and wed.index[0] == _et("2026-11-25 09:30") and wed.index[-1] == _et("2026-11-25 15:55")
    assert len(fri) == 42 and fri.index[-1] == _et("2026-11-27 12:55")


def test_split_sessions_accepts_utc_and_naive_index():
    idx = pd.date_range("2026-09-10 13:30", periods=6, freq="5min", tz="UTC")     # 9:30 نيويورك
    df = pd.DataFrame({"Open": 1.0, "High": 2.0, "Low": 0.5, "Close": 1.5}, index=idx)
    (day, bars), = T.split_sessions(df)
    assert day == dt.date(2026, 9, 10) and bars.index[0] == _et("2026-09-10 09:30")
    naive = df.copy()
    naive.index = pd.date_range("2026-09-10 09:30", periods=6, freq="5min")
    assert len(T.split_sessions(naive)[0][1]) == 6


# ─── المطابقة مع التنفيذ المرجعي المستقل ──────────────────────────────────────

def _load(name):
    with gzip.open(os.path.join(FIX, name), "rt", encoding="utf8") as f:
        doc = json.load(f)
    b = doc["bars"]
    idx = pd.to_datetime([r[0] for r in b], unit="ms", utc=True).tz_convert(TZ)
    df = pd.DataFrame({"Open": [r[1] for r in b], "High": [r[2] for r in b],
                       "Low": [r[3] for r in b], "Close": [r[4] for r in b]}, index=idx)
    return doc, df


@pytest.mark.parametrize("name,min_sessions,min_events", [
    ("talaria_ref_stock.json.gz", 120, 800),      # أسهم بساعات عادية: يونيو–نوفمبر 2026
    ("talaria_ref_stock2.json.gz", 100, 600),     # بذرة ثانية: يناير–مايو 2026
    ("talaria_ref_futures.json.gz", 30, 190),     # عقود 24 ساعة: عطلة عيد الشكر ونصف جلسة
])
def test_engine_matches_independent_reference(name, min_sessions, min_events):
    doc, df = _load(name)
    scans = {f"{s.date.year}-{s.date.month}-{s.date.day}": s for s in T.analyse(df)}
    assert set(scans) == {r["key"] for r in doc["sessions"]}
    assert len(scans) >= min_sessions
    n_events = n_tags = 0
    for r in doc["sessions"]:
        s = scans[r["key"]]
        if r["tag"] is None:
            assert s.ctx is None or not s.ctx.has_y
        else:
            n_tags += 1
            assert s.ctx.tag == r["tag"], r["key"]
            assert s.ctx.rr == pytest.approx(r["rr"], abs=1e-9)
            assert s.ctx.gr == pytest.approx(r["gr"], abs=1e-9)
            assert s.ctx.bias == r["bias"]
            if r["orR"] is not None and s.or_ratio is not None:
                assert s.or_ratio == pytest.approx(r["orR"], abs=1e-9)
            if r["ibR"] is not None and s.ib_ratio is not None:
                assert s.ib_ratio == pytest.approx(r["ibR"], abs=1e-9)
        mine = sorted((e.label, int(e.time.value // 10**6)) for e in s.events)
        want = sorted((n, t) for n, t in r["ev"])
        assert mine == want, r["key"]
        n_events += len(want)
    assert n_events >= min_events and n_tags >= min_sessions - 3


def test_scan_is_prefix_stable():
    """إعادة المسح بعد شمعة جديدة لا تغيّر ما سبق: الأحداث القديمة نفسها ثم الجديد فقط."""
    doc, df = _load("talaria_ref_stock.json.gz")
    sessions = T.split_sessions(df)
    prev = [T.summarize(d, b) for d, b in sessions[:20]]
    day, bars = sessions[20]
    seen = []
    for k in range(1, len(bars) + 1):
        scan = T.scan_day(day, bars.iloc[:k], prev)
        cur = [(e.kind, e.direction, e.time) for e in T.tradeable(scan)]
        assert cur[:len(seen)] == seen
        seen = cur
    assert seen == [(e.kind, e.direction, e.time) for e in T.tradeable(T.scan_day(day, bars, prev))]


# ─── قراءة الافتتاح ───────────────────────────────────────────────────────────

def test_day_context_needs_three_sessions():
    assert not T.day_context(_prev((99, 101), (99, 101)), dt.date(2026, 9, 10), 100).has_y
    assert T.day_context(_prev((99, 101), (99, 101), (99, 101)), dt.date(2026, 9, 10), 100).has_y


def test_day_context_inside_days():
    prev = _prev((90, 100), (90, 100), (95, 100))          # المتوسط 8.33، الأمس 5 → 0.60 ضيّق
    ctx = T.day_context(prev, dt.date(2026, 9, 10), 99.0)   # فوق المنتصف 97.5 + الشريط 0.5
    assert ctx.in_day and ctx.day_type == "IN_NARROW" and ctx.c_dir == 1 and ctx.col_ok
    assert ctx.bias == 1 and ctx.full and ctx.tag == "IN·NARROW·S2▲"
    assert T.day_context(prev, dt.date(2026, 9, 10), 97.6).tag == "IN·NARROW·neutral"      # داخل شريط الحياد
    down = T.day_context(prev, dt.date(2026, 9, 10), 96.0)                                  # البوصلة ▼ واللون أخضر
    assert down.c_dir == -1 and not down.col_ok and down.tag == "IN·NARROW·S2▼?" and down.bias == -1 and not down.full
    wide = T.day_context(_prev((95, 100), (95, 100), (85, 100)), dt.date(2026, 9, 10), 99.0)
    assert wide.day_type == "IN_WIDE" and wide.tag == "IN·WIDE·S4"


def test_day_context_gap_days():
    prev = _prev((90, 100), (90, 100), (90, 100))           # المتوسط 10، إغلاق الأمس 99.9
    small = T.day_context(prev, dt.date(2026, 9, 10), 101.9)     # فجوة 2.0 = 0.20×
    assert small.day_type == "OUT_FILL" and small.bias == -1 and small.full and small.tag == "OUT▲·FILL▼"
    mid = T.day_context(prev, dt.date(2026, 9, 10), 104.9)       # 0.50×
    assert mid.day_type == "OUT_MID" and mid.bias == 0 and not mid.full and mid.tag == "OUT▲·IB only"
    big = T.day_context(prev, dt.date(2026, 9, 10), 108.9)       # 0.90×
    assert big.day_type == "OUT_NOFADE" and big.bias == 1 and big.tag == "OUT▲·NO FADE"
    low = T.day_context(_prev((90, 100), (90, 100), (90, 100), close_up=False), dt.date(2026, 9, 10), 81.0)
    assert low.day_type == "OUT_NOFADE" and low.bias == -1 and low.tag == "OUT▼·NO FADE"


# ─── الحالات الست ─────────────────────────────────────────────────────────────

PREV_NORMAL = _prev((95, 105), (95, 105), (95, 105))        # المتوسط 10، الأمس 95–105، المنتصف 100، أخضر


def _or_session(after):
    """جلسة تبدأ بصندوق افتتاح 100.0–101.0 (ثلاث شموع) ثم الشموع المعطاة."""
    return _frame([[100.5, 101.0, 100.0, 100.6], [100.6, 100.9, 100.2, 100.5], [100.5, 100.8, 100.3, 100.6]] + after)


def test_setup_41_break_with_bias_is_full_size():
    bars = _or_session([[100.6, 101.4, 100.5, 101.3]])      # إغلاق 9:50 فوق OR-H
    ctx = T.day_context(PREV_NORMAL, dt.date(2026, 9, 10), 101.6)     # فوق المنتصف + الشريط → ▲ واللون أخضر
    scan = T.scan_session(dt.date(2026, 9, 10), bars, ctx)
    (e,) = T.tradeable(scan)
    assert (e.setup, e.label, e.direction, e.size) == ("4.1", "4.1▲", 1, "full")
    assert e.time == _et("2026-09-10 09:50") and e.close == 101.3
    p = e.plan
    assert (p.stop_kind, p.stop_level, p.stop_tf, p.hard_stop) == ("close", 101.0, 5, 100.0)
    assert p.hard_touch is False                            # الضفة الثانية مرجع للمخاطرة لا وقف باللمس
    assert p.t1 == pytest.approx(102.0) and p.unit == pytest.approx(1.0)
    assert p.t2 == pytest.approx(105.0)                     # أقرب مستوى بنيوي أبعد من T1 = PDH
    assert scan.or_high == 101.0 and scan.or_low == 100.0 and scan.or_done


def test_setup_41_against_bias_is_not_sent_and_neutral_is_half():
    bars = _or_session([[100.4, 100.5, 99.5, 99.6]])        # إغلاق تحت OR-L
    up = T.day_context(PREV_NORMAL, dt.date(2026, 9, 10), 101.6)
    (e,) = T.tradeable(T.scan_session(dt.date(2026, 9, 10), bars, up))
    assert (e.label, e.direction, e.size, e.reason) == ("4.1▼", -1, None, "against_bias")
    neutral = T.day_context(PREV_NORMAL, dt.date(2026, 9, 10), 100.2)       # داخل شريط الحياد
    (e,) = T.tradeable(T.scan_session(dt.date(2026, 9, 10), bars, neutral))
    assert (e.size, e.reason) == ("half", "")
    (e,) = T.tradeable(T.scan_session(dt.date(2026, 9, 10), bars, None))    # بلا قراءة افتتاح
    assert (e.size, e.reason) == (None, "no_context")


def test_setup_41_window_closes_at_eleven():
    def or_breaks(bars):
        return [e for e in T.tradeable(T.scan_session(dt.date(2026, 9, 10), bars, None)) if e.setup == "4.1"]
    late = _or_session(_flat(15, 100.5, 0.2) + [[100.6, 101.5, 100.5, 101.4]])   # الشمعة 11:00 → خارج النافذة
    assert or_breaks(late) == []
    edge = _or_session(_flat(14, 100.5, 0.2) + [[100.6, 101.5, 100.5, 101.4]])   # الشمعة 10:55 → آخر شمعة في النافذة
    (e,) = or_breaks(edge)
    assert e.label == "4.1▲" and e.time == _et("2026-09-10 11:00")


def test_setup_42_failed_break_trades_against_the_wick():
    bars = _or_session([[100.6, 101.4, 100.5, 100.8]])      # ذيل فوق OR-H وإغلاق داخل الصندوق
    ctx = T.day_context(PREV_NORMAL, dt.date(2026, 9, 10), 98.4)      # البوصلة ▼
    (e,) = T.tradeable(T.scan_session(dt.date(2026, 9, 10), bars, ctx))
    assert (e.setup, e.label, e.direction) == ("4.2", "4.2▼", -1)
    assert e.price == 101.4 and e.close == 100.8
    p = e.plan
    assert (p.stop_kind, p.stop_level, p.hard_stop, p.entry) == ("price", 101.41, 101.41, 100.8)   # خلف الذيل بسنت
    assert p.hard_touch is True and p.t1 == pytest.approx(100.5) and p.t2 == pytest.approx(100.0)
    # لا 4.2 بعد أن تأكدت الضفة بإغلاق
    bars2 = _or_session([[100.6, 101.4, 100.5, 101.3], [101.3, 101.6, 100.7, 100.9]])
    assert [e.label for e in T.scan_session(dt.date(2026, 9, 10), bars2, None).events] == ["4.1▲", "4.3", "4.1✕"]


def _ib_session(after, hi=101.0, lo=100.0):
    """اثنتا عشرة شمعة داخل 100–101 (فلا كسر OR)، ثم الشموع المعطاة من 10:30."""
    first = [[100.5, hi, lo, 100.5]] + [[100.5, 100.8, 100.2, 100.5]] * 11
    return _frame(first + after)


def test_setup_31_and_half_size_on_a_day_with_no_direction():
    bars = _ib_session([[100.5, 101.5, 100.4, 101.2]])       # إغلاق 10:35 فوق IB-H
    up = T.day_context(PREV_NORMAL, dt.date(2026, 9, 10), 101.6)
    (e,) = [x for x in T.tradeable(T.scan_session(dt.date(2026, 9, 10), bars, up)) if x.setup == "3.1"]
    assert (e.label, e.size) == ("3.1▲", "full")
    p = e.plan
    assert (p.stop_kind, p.stop_level, p.hard_stop, p.hard_touch) == ("close", 101.0, 100.0, True)   # درع الجهة الثانية
    assert p.t1 == pytest.approx(101.3) and p.t2 == pytest.approx(101.5)
    down = T.day_context(PREV_NORMAL, dt.date(2026, 9, 10), 98.4)
    (e,) = [x for x in T.tradeable(T.scan_session(dt.date(2026, 9, 10), bars, down)) if x.setup == "3.1"]
    assert (e.label, e.size, e.reason) == ("IB▲", None, "against_bias")
    # فجوة متوسطة: اليوم بلا اتجاه → كسر الـ IB بنصف الحجم في أي جهة
    mid_gap = T.day_context(_prev((90, 100), (90, 100), (90, 100)), dt.date(2026, 9, 10), 104.9)
    (e,) = [x for x in T.tradeable(T.scan_session(dt.date(2026, 9, 10), bars, mid_gap)) if x.setup == "3.1"]
    assert (e.label, e.size) == ("IB▲½", "half")


def test_setup_31_after_noon_is_late():
    bars = _ib_session(_flat(18, 100.5, 0.2) + [[100.5, 101.5, 100.4, 101.4]])   # شمعة 12:00 تُغلق 12:05
    up = T.day_context(PREV_NORMAL, dt.date(2026, 9, 10), 101.6)
    (e,) = [x for x in T.tradeable(T.scan_session(dt.date(2026, 9, 10), bars, up)) if x.setup == "3.1"]
    assert (e.label, e.size, e.reason) == ("IB▲", None, "late")
    ok = _ib_session(_flat(17, 100.5, 0.2) + [[100.5, 101.5, 100.4, 101.4]])     # شمعة 11:55 تُغلق 12:00
    (e,) = [x for x in T.tradeable(T.scan_session(dt.date(2026, 9, 10), ok, up)) if x.setup == "3.1"]
    assert e.label == "3.1▲"


def test_ib_second_side_trap_follows_the_first_break():
    bars = _ib_session([[100.5, 101.5, 100.4, 101.4],        # كسر ▲
                        [101.4, 101.5, 99.6, 100.3]])        # ذيل تحت IB-L وإغلاق داخله
    up = T.day_context(PREV_NORMAL, dt.date(2026, 9, 10), 101.6)
    scan = T.scan_session(dt.date(2026, 9, 10), bars, up)
    assert [e.label for e in scan.events if e.kind.startswith("IB_")] == ["3.1▲", "TRAP▲", "3.2", "3.1✕"]
    trap = [e for e in scan.events if e.setup == "TRAP"][0]
    assert (trap.direction, trap.size, trap.price, trap.close) == (1, "full", 99.6, 100.3)
    p = trap.plan
    assert (p.stop_kind, p.stop_level, p.t1, p.t2) == ("price", 99.59, pytest.approx(100.5), 101.0)


def _judge_session(rows15):
    """كل عنصر شمعة 15 دقيقة (o, h, l, c) تُفرد إلى ثلاث شموع 5m تحمل قمتها وقاعها وإغلاقها."""
    rows = []
    for o, h, l, c in rows15:
        rows += [[o, h, min(o, l + 0.01), o], [o, o + 0.01, l, o], [o, max(o, c), min(o, c), c]]
    return _frame(rows)


def test_setup_2_full_half_and_not_a_setup():
    narrow = _prev((90, 100), (90, 100), (95, 100))          # الأمس 95–100 ضيّق، أخضر
    day = dt.date(2026, 9, 10)
    bars = _judge_session([[99.0, 99.4, 98.8, 99.2], [99.2, 100.6, 99.1, 100.4]])   # إغلاق 15m فوق PDH
    full = T.day_context(narrow, day, 99.0)
    (e,) = [x for x in T.tradeable(T.scan_session(day, bars, full)) if x.setup == "S2"]
    assert (e.label, e.size, e.time) == ("S2▲", "full", _et("2026-09-10 10:00"))
    p = e.plan
    assert (p.stop_kind, p.stop_level, p.stop_tf, p.hard_stop, p.hard_touch) == ("close", 100.0, 15, 97.5, False)
    assert p.t1 == pytest.approx(101.5) and p.t2 == pytest.approx(102.5) and p.unit == pytest.approx(5.0)
    neutral = T.day_context(narrow, day, 97.6)               # الافتتاح على المنتصف
    (e,) = [x for x in T.tradeable(T.scan_session(day, bars, neutral)) if x.setup == "S2"]
    assert (e.label, e.size) == ("S2▲½", "half")
    against = T.day_context(narrow, day, 96.0)               # البوصلة ▼ والكسر ▲
    (e,) = [x for x in T.tradeable(T.scan_session(day, bars, against)) if x.setup == "S2"]
    assert (e.label, e.size, e.reason) == ("PDH✓", None, "against_compass")
    normal = T.day_context(_prev((93, 100), (93, 100), (93, 100)), day, 99.0)
    (e,) = [x for x in T.tradeable(T.scan_session(day, bars, normal)) if x.setup == "S2"]
    assert (e.label, e.size, e.reason) == ("PDH✓", None, "not_narrow")


def test_setup_3_fades_the_wick_on_a_wide_day_only():
    wide = _prev((95, 100), (95, 100), (85, 100))            # الأمس 85–100 عريض (1.8×)، أخضر
    day = dt.date(2026, 9, 10)
    bars = _judge_session([[99.0, 99.4, 98.8, 99.2], [99.2, 100.7, 99.1, 99.6]])    # ذيل فوق PDH وإغلاق داخله
    ctx = T.day_context(wide, day, 99.0)                     # البوصلة ▲ (أول لمسة PDH)
    (e,) = [x for x in T.tradeable(T.scan_session(day, bars, ctx)) if x.setup == "S3"]
    assert (e.label, e.direction, e.size, e.price, e.close) == ("S3▼", -1, "half", 100.7, 99.6)
    p = e.plan
    assert (p.stop_kind, p.stop_level, p.t1, p.t2) == ("price", 100.71, pytest.approx(92.5), 85.0)
    low = T.day_context(wide, day, 86.0)                     # البوصلة ▼ … والصيد عند PDH يوافقها
    (e,) = [x for x in T.tradeable(T.scan_session(day, _judge_session([[86.0, 86.4, 85.8, 86.2], [86.2, 100.7, 86.1, 99.6]]), low))
            if x.setup == "S3"]
    assert (e.label, e.size) == ("S3▼", "half")              # اللون أخضر يخالف البوصلة ▼ → منقسم
    normal = T.day_context(_prev((93, 100), (93, 100), (93, 100)), day, 99.0)
    (e,) = [x for x in T.tradeable(T.scan_session(day, bars, normal)) if x.setup == "S3"]
    assert (e.label, e.size, e.reason) == ("trap▼", None, "not_wide")


def test_missing_bar_does_not_shift_the_boxes():
    full = _or_session([[100.6, 101.4, 100.5, 101.3]])
    holed = full.drop(full.index[1])                         # شمعة 9:35 مفقودة
    scan = T.scan_session(dt.date(2026, 9, 10), holed, None)
    assert scan.or_high == 101.0 and scan.or_low == 100.0
    assert _labels(scan) == ["4.1▲"] and scan.events[0].time == _et("2026-09-10 09:50")


# ─── حكم النتيجة ──────────────────────────────────────────────────────────────

def _plan_shield():
    """وقف بإغلاق عائد + درع باللمس خلف الجهة الثانية (شكل 3.1)."""
    return T.Plan(direction=1, entry=101.3, stop_kind="close", stop_level=101.0, stop_tf=5,
                  hard_stop=100.0, t1=102.0, t2=105.0, unit=1.0)


def _plan_close_only():
    """وقف بإغلاق عائد فقط — الضفة الثانية مرجع للمخاطرة لا مخرج (شكل 4.1 و S2)."""
    return T.Plan(direction=1, entry=101.3, stop_kind="close", stop_level=101.0, stop_tf=5,
                  hard_stop=100.0, t1=102.0, t2=105.0, unit=1.0, hard_touch=False)


def _after(rows, start="09:50"):
    return _frame(rows, start=start)


def test_evaluate_target_then_extension():
    bars = _after([[101.3, 101.8, 101.2, 101.7], [101.7, 102.4, 101.6, 102.3], [102.3, 103.1, 102.2, 103.0],
                   [103.0, 103.2, 101.9, 102.0]])
    r = T.evaluate(_plan_shield(), _et("2026-09-10 09:50"), bars)
    assert (r["status"], r["exit_reason"], r["exit_price"]) == ("hit_t1", "t1", 102.0)
    assert r["exit_time"] == _et("2026-09-10 10:00") and r["minutes_to_exit"] == 10
    assert r["r_real"] == pytest.approx(0.7 / 1.3)
    assert r["ext_after_t1_u"] == pytest.approx(1.2)         # أبعد قمة 103.2 بعد هدف 102.0، بوحدة الصندوق
    assert r["t1_any"] and not r["t2_any"] and not r["t2_after_t1"] and not r["hard_any"]
    assert r["mfe_u"] == pytest.approx(0.7) and r["mae_u"] == pytest.approx(-0.1)


def test_evaluate_close_stop_then_price_reaches_target_anyway():
    bars = _after([[101.3, 101.5, 100.8, 100.9],             # إغلاق عائد داخل الصندوق → وقف
                   [100.9, 101.2, 100.4, 101.1], [101.1, 102.3, 101.0, 102.2]])
    r = T.evaluate(_plan_shield(), _et("2026-09-10 09:50"), bars)
    assert (r["status"], r["exit_reason"], r["exit_price"]) == ("stopped", "close_stop", 100.9)
    assert r["r_real"] == pytest.approx(-0.4 / 1.3)
    assert r["t1_after_stop"] is True                        # الوقف كان مبكرًا: السعر بلغ الهدف بعده
    assert r["adv_after_stop_u"] == pytest.approx(0.5)       # كمّل ضد الصفقة حتى 100.4
    assert r["fav_after_stop_u"] == pytest.approx(1.4)


def test_evaluate_hard_stop_first_when_bar_touches_both():
    bars = _after([[101.3, 102.5, 99.9, 101.0]])             # الشمعة لمست الهدف ووقف الكوارث معًا
    r = T.evaluate(_plan_shield(), _et("2026-09-10 09:50"), bars)
    assert (r["status"], r["exit_reason"], r["exit_price"]) == ("stopped", "hard_stop", 100.0)
    assert r["r_real"] == pytest.approx(-1.0) and r["hard_any"] and r["t1_any"]


def test_evaluate_close_only_stop_ignores_a_wick_through_the_far_bank():
    bars = _after([[101.3, 101.4, 99.9, 101.2],              # ذيل عبر الصندوق كله وإغلاق خارجه: الصفقة قائمة
                   [101.2, 102.1, 101.1, 102.0]])
    r = T.evaluate(_plan_close_only(), _et("2026-09-10 09:50"), bars)
    assert (r["status"], r["exit_reason"]) == ("hit_t1", "t1")
    assert r["hard_any"] is True and r["mae_u"] == pytest.approx(-1.4)       # الضفة الثانية زيرت — تُسجَّل ولا تُخرج
    # الإغلاق العائد يوقفها بسعر الإغلاق، ولو كان خلف الضفة الثانية
    r2 = T.evaluate(_plan_close_only(), _et("2026-09-10 09:50"), _after([[101.3, 101.4, 99.6, 99.8]]))
    assert (r2["status"], r2["exit_reason"], r2["exit_price"]) == ("stopped", "close_stop", 99.8)
    assert r2["r_real"] == pytest.approx(-1.5 / 1.3)


def test_trigger_bar_that_closes_beyond_the_first_target_is_not_a_trade():
    bars = _ib_session([[100.5, 101.5, 100.4, 101.4], [101.4, 101.6, 101.3, 101.5]])   # الإغلاق 101.4 خلف T1 = 101.3
    up = T.day_context(PREV_NORMAL, dt.date(2026, 9, 10), 101.6)
    (e,) = [x for x in T.tradeable(T.scan_session(dt.date(2026, 9, 10), bars, up)) if x.setup == "3.1"]
    assert (e.label, e.size, e.reason) == ("3.1▲", None, "no_room") and not e.plan.has_room
    r = T.evaluate(e.plan, e.time, bars)
    assert r["status"] == "no_room" and r["t1_any"] is True and r["t2_any"] is True
    assert r["r_real"] is None and r["exit_price"] is None and r["eod_close"] == 101.5
    # سبب أسبق يبقى كما هو: عكس الاتجاه لا يُستبدل
    down = T.day_context(PREV_NORMAL, dt.date(2026, 9, 10), 98.4)
    (e,) = [x for x in T.tradeable(T.scan_session(dt.date(2026, 9, 10), bars, down)) if x.setup == "3.1"]
    assert (e.size, e.reason) == (None, "against_bias")


def test_trigger_bar_that_eats_most_of_the_way_to_the_first_target_is_not_a_trade():
    up = T.day_context(PREV_NORMAL, dt.date(2026, 9, 10), 101.6)

    def ib_break(close, nxt):
        bars = _ib_session([[100.5, close + 0.05, 100.4, close], nxt])       # IB 100–101، الهدف الأول 101.3
        (e,) = [x for x in T.tradeable(T.scan_session(dt.date(2026, 9, 10), bars, up)) if x.setup == "3.1"]
        return e, T.evaluate(e.plan, e.time, bars)

    e, r = ib_break(101.25, [101.25, 101.28, 101.2, 101.22])     # بقي 0.05 من 0.30 (17%): لا صفقة، والهدف لم يُلمس
    assert (e.size, e.reason, e.plan.reach) == (None, "no_room", pytest.approx(0.3))
    assert (r["status"], r["t1_any"], r["exit_price"]) == ("no_room", False, None)
    e, r = ib_break(101.25, [101.25, 101.35, 101.2, 101.3])      # الشمعة التالية تلمسه: يُسجَّل لمسًا لا صفقة
    assert (r["status"], r["t1_any"]) == ("no_room", True)
    e, r = ib_break(101.2, [101.2, 101.35, 101.15, 101.3])       # بقي 0.10 = الثلث تمامًا: صفقة
    assert (e.size, e.reason) == ("full", "") and (r["status"], r["exit_price"]) == ("hit_t1", pytest.approx(101.3))
    assert T.Plan(1, 100.0, "close", 99.0, 5, 98.0, 100.2, 101.0, 1.0).has_room      # مسافة غير معروفة: يكفي أنها موجبة


def test_evaluate_wick_inside_is_not_a_close_stop():
    bars = _after([[101.3, 101.6, 100.7, 101.2], [101.2, 102.1, 101.1, 102.0]])   # ذيل داخل الصندوق وإغلاق خارجه
    r = T.evaluate(_plan_shield(), _et("2026-09-10 09:50"), bars)
    assert r["status"] == "hit_t1" and r["mae_u"] == pytest.approx(-0.6)


def test_evaluate_time_exit_before_the_close():
    rows = [[101.3, 101.6, 101.1, 101.4]] * 80
    r = T.evaluate(_plan_shield(), _et("2026-09-10 09:50"), _after(rows))
    assert (r["status"], r["exit_reason"]) == ("time_exit", "eod")
    assert r["exit_time"] == _et("2026-09-10 15:45") and r["exit_price"] == 101.4
    # نصف الجلسة: الخروج 12:45
    r2 = T.evaluate(_plan_shield(), _et("2026-11-27 09:50"), _frame(rows, day="2026-11-27", start="09:50"))
    assert r2["exit_time"] == _et("2026-11-27 12:45")


def test_evaluate_s2_stop_is_judged_on_15m_closes_only():
    plan = T.Plan(direction=1, entry=100.4, stop_kind="close", stop_level=100.0, stop_tf=15,
                  hard_stop=97.5, t1=101.5, t2=102.5, unit=5.0)
    bars = _after([[100.4, 100.5, 99.7, 99.8],               # 10:00 إغلاق 5m داخل النطاق — ليس شمعة حكم
                   [99.8, 100.3, 99.7, 100.2],               # 10:05
                   [100.2, 100.3, 99.6, 99.9]],              # 10:10 تُغلق 10:15 = شمعة الحكم → وقف
                  start="10:00")
    r = T.evaluate(plan, _et("2026-09-10 10:00"), bars)
    assert (r["status"], r["exit_reason"], r["exit_price"]) == ("stopped", "close_stop", 99.9)
    assert r["exit_time"] == _et("2026-09-10 10:15")


def test_evaluate_short_trade_mirrors():
    plan = T.Plan(direction=-1, entry=100.8, stop_kind="price", stop_level=101.4, stop_tf=0,
                  hard_stop=101.4, t1=100.5, t2=100.0, unit=1.0)
    r = T.evaluate(plan, _et("2026-09-10 09:50"), _after([[100.8, 100.9, 100.4, 100.45], [100.45, 100.5, 99.9, 100.0]]))
    assert (r["status"], r["exit_price"]) == ("hit_t1", 100.5)
    assert r["r_real"] == pytest.approx(0.3 / 0.6) and r["t2_after_t1"] and r["ext_after_t1_u"] == pytest.approx(0.6)
    stopped = T.evaluate(plan, _et("2026-09-10 09:50"), _after([[100.8, 101.5, 100.7, 101.2]]))
    assert (stopped["status"], stopped["exit_reason"], stopped["r_real"]) == ("stopped", "price_stop", pytest.approx(-1.0))


def test_evaluate_without_bars():
    assert T.evaluate(_plan_shield(), _et("2026-09-10 15:55"), _after([[1, 1, 1, 1]]))["status"] == "no_data"
