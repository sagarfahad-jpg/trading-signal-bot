"""
Supabase Database Client
يخزّن الإشارات ونتائجها في قاعدة بيانات مشتركة بين Railway والـ Dashboard
"""

from __future__ import annotations

import os
import datetime
import requests
from typing import Optional, List, Dict, TYPE_CHECKING

if TYPE_CHECKING:
    from analyzer import SignalResult


def _get_secret(key: str) -> str:
    """يحاول يقرأ المتغير من st.secrets (Streamlit Cloud) أو os.getenv (Railway/Local)."""
    # أولاً: st.secrets إذا كنا داخل Streamlit
    try:
        import streamlit as st
        val = st.secrets.get(key, "")
        if val:
            return str(val)
    except Exception:
        pass
    # ثانياً: متغيرات البيئة العادية
    return os.getenv(key, "")


SUPABASE_URL = _get_secret("SUPABASE_URL")
SUPABASE_KEY = _get_secret("SUPABASE_KEY")

TABLE = "signals"


def _url() -> str:
    return SUPABASE_URL or _get_secret("SUPABASE_URL")

def _key() -> str:
    return SUPABASE_KEY or _get_secret("SUPABASE_KEY")

def is_configured() -> bool:
    return bool(_url() and _key())


def _headers(prefer: str = "return=representation") -> dict:
    h = {
        "apikey":        _key(),
        "Authorization": f"Bearer {_key()}",
        "Content-Type":  "application/json",
    }
    if prefer:
        h["Prefer"] = prefer
    return h


# ─── Write ────────────────────────────────────────────────────────────────────

def save_signal(sig: "SignalResult") -> Optional[int]:
    """يحفظ إشارة جديدة. يُرجع ID الصف أو None عند الفشل."""
    if not is_configured():
        return None

    payload = {
        "symbol":        sig.symbol,
        "direction":     sig.direction,
        "entry_price":   round((sig.entry_low + sig.entry_high) / 2, 2),
        "entry_low":     round(sig.entry_low, 2),
        "entry_high":    round(sig.entry_high, 2),
        "stop_price":    round(sig.stop, 2),
        "target1":       round(sig.target1, 2),
        "target2":       round(sig.target2, 2),
        "score":         round(sig.score, 2),
        "rr":            round(sig.rr, 2),
        "confidence":    sig.confidence,
        "entry_type":    sig.entry_type,
        "strike":        sig.strike,
        "expiry":        sig.expiry,
        "option_price":  round(sig.option_price, 2),
        "contracts":     sig.contracts,
        "regime":        sig.regime,
        "price_source":  sig.price_source or None,
        "htf_zone_tf":   sig.htf_zone_tf,
        "htf_zone_type": sig.htf_zone_type,
        "htf_direction": sig.htf_direction,
        "cisd":           sig.cisd,
        "displacement":   sig.displacement,
        "smt_divergence": None,   # SMT أُزيل 2026-09-26: العمودان للتاريخ فقط — NULL = لم يُحسب
        "smt_direction":  None,   # (لا '' / False التي تعني «حُسب ولا تباعد»)
        "max_pain":       getattr(sig, "max_pain", 0) or None,
        "call_wall":      getattr(sig, "call_wall", 0) or None,
        "put_wall":       getattr(sig, "put_wall", 0) or None,
        "pcr":            getattr(sig, "pcr", 0) or None,
        "is_manual":      False,
        "entry_filled":   False,
        "status":         "open",
    }

    try:
        r = requests.post(
            f"{_url()}/rest/v1/{TABLE}",
            headers=_headers(),
            json=payload,
            timeout=10,
        )
        if r.status_code in (200, 201):
            data = r.json()
            sig_id = data[0]["id"] if data else None
            print(f"  [db] ✅ حُفظت الإشارة #{sig_id}")
            return sig_id
        print(f"  [db] save_signal: {r.status_code} {r.text[:200]}")
    except Exception as e:
        print(f"  [db] save_signal error: {e}")
    return None


def save_manual_signal(data: dict) -> Optional[int]:
    """يحفظ إشارة يدوية (status=open, entry_filled=False, is_manual=True)."""
    if not is_configured():
        return None
    payload = dict(data)
    payload.setdefault("is_manual",    True)
    payload.setdefault("entry_filled", False)
    payload.setdefault("status",       "open")
    try:
        r = requests.post(
            f"{_url()}/rest/v1/{TABLE}",
            headers=_headers(),
            json=payload,
            timeout=10,
        )
        if r.status_code in (200, 201):
            d = r.json()
            return d[0]["id"] if d else None
        print(f"  [db] save_manual_signal: {r.status_code} {r.text[:200]}")
    except Exception as e:
        print(f"  [db] save_manual_signal error: {e}")
    return None


def request_exit(signal_id: int) -> bool:
    """يطلب خروجاً يدوياً فورياً (status=exit_requested) — Railway ينفّذه."""
    if not is_configured():
        return False
    try:
        r = requests.patch(
            f"{_url()}/rest/v1/{TABLE}?id=eq.{signal_id}",
            headers=_headers(prefer=""),
            json={"status": "exit_requested"},
            timeout=10,
        )
        return r.status_code in (200, 204)
    except Exception as e:
        print(f"  [db] request_exit: {e}")
    return False


def has_open_signal(symbol: str) -> bool:
    """هل توجد إشارة مفتوحة (pending/active) لنفس الأصل؟ (cooldown دائم)."""
    if not is_configured():
        return False
    try:
        r = requests.get(
            f"{_url()}/rest/v1/{TABLE}"
            f"?symbol=eq.{symbol}&status=in.(open,exit_requested,cancel_requested)&select=id",
            headers=_headers(prefer=""),
            timeout=8,
        )
        if r.status_code == 200:
            return len(r.json()) > 0
    except Exception as e:
        print(f"  [db] has_open_signal: {e}")
    return False


def get_exit_requests() -> List[Dict]:
    """يجلب الإشارات المطلوب الخروج منها يدوياً."""
    if not is_configured():
        return []
    try:
        r = requests.get(
            f"{_url()}/rest/v1/{TABLE}?status=eq.exit_requested&select=*",
            headers=_headers(prefer=""),
            timeout=10,
        )
        if r.status_code == 200:
            return r.json()
    except Exception as e:
        print(f"  [db] get_exit_requests: {e}")
    return []


def update_signal_levels(signal_id: int, fields: dict) -> bool:
    """يحدّث مستويات إشارة معلّقة + يعلّمها للإشعار بالتعديل (edit_pending)."""
    if not is_configured() or not fields:
        return False
    try:
        payload = dict(fields)
        payload["edit_pending"] = True   # Railway يرسل تنبيه التعديل ثم يطفئه
        r = requests.patch(
            f"{_url()}/rest/v1/{TABLE}?id=eq.{signal_id}",
            headers=_headers(prefer=""),
            json=payload,
            timeout=10,
        )
        return r.status_code in (200, 204)
    except Exception as e:
        print(f"  [db] update_signal_levels: {e}")
    return False


def get_edit_pending() -> List[Dict]:
    """يجلب الإشارات المعدّلة التي تنتظر إشعار تعديل."""
    if not is_configured():
        return []
    try:
        r = requests.get(
            f"{_url()}/rest/v1/{TABLE}?edit_pending=eq.true&status=eq.open&select=*",
            headers=_headers(prefer=""),
            timeout=10,
        )
        if r.status_code == 200:
            return r.json()
    except Exception as e:
        print(f"  [db] get_edit_pending: {e}")
    return []


def mark_announced(signal_id: int) -> bool:
    """يعلّم أن الإشارة اليدوية أُعلن عنها (يصمد عبر إعادة التشغيل)."""
    if not is_configured():
        return False
    try:
        requests.patch(
            f"{_url()}/rest/v1/{TABLE}?id=eq.{signal_id}",
            headers=_headers(prefer=""),
            json={"announced": True},
            timeout=10,
        )
        return True
    except Exception:
        return False


def clear_edit_pending(signal_id: int) -> bool:
    if not is_configured():
        return False
    try:
        requests.patch(
            f"{_url()}/rest/v1/{TABLE}?id=eq.{signal_id}",
            headers=_headers(prefer=""),
            json={"edit_pending": False},
            timeout=10,
        )
        return True
    except Exception:
        return False


def cancel_signal(signal_id: int) -> bool:
    """يطلب إلغاء إشارة معلّقة (status=cancel_requested) — Railway يرسل التنبيه."""
    if not is_configured():
        return False
    try:
        r = requests.patch(
            f"{_url()}/rest/v1/{TABLE}?id=eq.{signal_id}",
            headers=_headers(prefer=""),
            json={"status": "cancel_requested"},
            timeout=10,
        )
        return r.status_code in (200, 204)
    except Exception as e:
        print(f"  [db] cancel_signal: {e}")
    return False


def get_cancel_requests() -> List[Dict]:
    """يجلب الإشارات المطلوب إلغاؤها يدوياً."""
    if not is_configured():
        return []
    try:
        r = requests.get(
            f"{_url()}/rest/v1/{TABLE}?status=eq.cancel_requested&select=*",
            headers=_headers(prefer=""),
            timeout=10,
        )
        if r.status_code == 200:
            return r.json()
    except Exception as e:
        print(f"  [db] get_cancel_requests: {e}")
    return []


def mark_entry_filled(signal_id: int, fill_price: float = 0.0,
                      opt_price: float = 0.0) -> bool:
    """يعلّم أن سعر الدخول تحقق ويسجّل سعر السهم + سعر العقد الفعلي لحظة الدخول."""
    if not is_configured():
        return False
    try:
        payload = {
            "entry_filled": True,
            "entry_time":   datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        if fill_price > 0:
            payload["entry_fill_price"] = round(fill_price, 2)
        if opt_price > 0:
            payload["entry_option_price"] = round(opt_price, 2)
        r = requests.patch(
            f"{_url()}/rest/v1/{TABLE}?id=eq.{signal_id}",
            headers=_headers(prefer=""),
            json=payload,
            timeout=10,
        )
        return r.status_code in (200, 204)
    except Exception as e:
        print(f"  [db] mark_entry_filled: {e}")
    return False


def update_outcome(
    signal_id: int,
    status: str,
    outcome_price: float,
    r_multiple: float,
    exit_reason: str = "",
    duration_min: Optional[int] = None,
    max_favorable: Optional[float] = None,
    max_adverse: Optional[float] = None,
    lowest_price: Optional[float] = None,
    highest_price: Optional[float] = None,
    exit_option_price: Optional[float] = None,
    option_pnl_pct: Optional[float] = None,
    only_if_status: Optional[str] = None,
) -> bool:
    """يحدّث نتيجة إشارة موجودة مع تفاصيل سلامة البيانات.

    only_if_status: لو مُرّر، تُنفَّذ الكتابة فقط إذا كان status الحالي يساويه
    (فلتر على الخادم — حماية ذرّية من الكتابة المزدوجة على صف أُغلق للتو).
    في هذه الحالة يُرجع False إذا لم يطابق أي صف.
    """
    if not is_configured():
        return False

    payload = {
        "status":        status,
        "outcome_price": round(outcome_price, 2),
        "outcome_time":  datetime.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "r_multiple":    round(r_multiple, 3),
    }
    if exit_reason:
        payload["exit_reason"] = exit_reason
    if duration_min is not None:
        payload["duration_min"] = int(duration_min)
    if max_favorable is not None:
        payload["max_favorable"] = round(max_favorable, 3)
    if max_adverse is not None:
        payload["max_adverse"] = round(max_adverse, 3)
    if lowest_price is not None:
        payload["lowest_price"] = round(lowest_price, 2)
    if highest_price is not None:
        payload["highest_price"] = round(highest_price, 2)
    if exit_option_price is not None:
        payload["exit_option_price"] = round(exit_option_price, 2)
    if option_pnl_pct is not None:
        payload["option_pnl_pct"] = round(option_pnl_pct, 2)
    try:
        url = f"{_url()}/rest/v1/{TABLE}?id=eq.{signal_id}"
        if only_if_status:
            url += f"&status=eq.{only_if_status}"
            r = requests.patch(
                url,
                headers=_headers(prefer="return=representation"),
                json=payload,
                timeout=10,
            )
            if r.status_code not in (200, 201):
                return False
            try:
                return len(r.json()) > 0     # [] = الصف لم يعد بهذه الحالة — لم يُكتب شيء
            except Exception:
                return False
        r = requests.patch(
            url,
            headers=_headers(prefer=""),
            json=payload,
            timeout=10,
        )
        return r.status_code in (200, 204)
    except Exception as e:
        print(f"  [db] update_outcome: {e}")
    return False


# ─── Bot Config ───────────────────────────────────────────────────────────────

CONFIG_TABLE = "bot_config"

def get_config(key: str, default: str = "") -> str:
    """يجلب قيمة إعداد من Supabase."""
    if not is_configured():
        return default
    try:
        r = requests.get(
            f"{_url()}/rest/v1/{CONFIG_TABLE}?key=eq.{key}&select=value",
            headers=_headers(prefer=""),
            timeout=5,
        )
        if r.status_code == 200:
            data = r.json()
            return str(data[0]["value"]) if data else default
    except Exception:
        pass
    return default


def get_config_checked(key: str) -> tuple:
    """
    مثل get_config لكن يميّز «المفتاح غير موجود» عن «تعذّرت القراءة»:
    (True, القيمة أو None إن لم يوجد المفتاح) · (False, None) إن فشل الطلب.
    لمفاتيح لا يصح فيها الرجوع الصامت إلى الافتراضي عند انقطاع عابر (مثل strategy).
    """
    if not is_configured():
        return True, None
    try:
        r = requests.get(
            f"{_url()}/rest/v1/{CONFIG_TABLE}?key=eq.{key}&select=value",
            headers=_headers(prefer=""),
            timeout=5,
        )
        if r.status_code == 200:
            data = r.json()
            return True, (str(data[0]["value"]) if data else None)
        print(f"  [db] get_config_checked {key}: {r.status_code}")
    except Exception as e:
        print(f"  [db] get_config_checked {key}: {e}")
    return False, None


def archive_and_clear_signals() -> int:
    """يأرشف كل الإشارات إلى signals_archive ثم يمسحها. يُرجع عدد المؤرشف."""
    if not is_configured():
        return 0
    try:
        rows = get_all_signals(limit=5000)
        if not rows:
            return 0
        # أرشِف بالدفعات (نحتفظ بالـ id — لا تكرار لأننا نمسح بعدها)
        for i in range(0, len(rows), 100):
            requests.post(
                f"{_url()}/rest/v1/signals_archive",
                headers=_headers(prefer="return=minimal"),
                json=rows[i:i+100],
                timeout=20,
            )
        # امسح الجدول الأصلي
        requests.delete(
            f"{_url()}/rest/v1/{TABLE}?id=gt.0",
            headers=_headers(prefer=""),
            timeout=20,
        )
        return len(rows)
    except Exception as e:
        print(f"  [db] archive_and_clear: {e}")
        return 0


_acct_cache: dict = {"ts": 0.0, "value": None}

def get_account_size(default: float) -> float:
    """يجلب رأس المال من Supabase (cache 5 دقائق)."""
    import time as _t
    now = _t.time()
    if now - float(_acct_cache["ts"]) < 300 and _acct_cache["value"]:
        return float(_acct_cache["value"])
    try:
        val = get_config("account_size", "")
        if val:
            _acct_cache["value"] = float(val)
            _acct_cache["ts"]    = now
            return float(val)
    except Exception:
        pass
    return default


def set_config(key: str, value: str) -> bool:
    """يحفظ أو يحدّث قيمة إعداد في Supabase."""
    if not is_configured():
        return False
    try:
        import datetime as _dt
        payload = {
            "key":        key,
            "value":      str(value),
            "updated_at": _dt.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        r = requests.post(
            f"{_url()}/rest/v1/{CONFIG_TABLE}",
            headers=_headers(prefer="resolution=merge-duplicates"),
            json=payload,
            timeout=5,
        )
        return r.status_code in (200, 201)
    except Exception:
        return False


# ─── My Trades (دفتر الصفقات اليدوي) ─────────────────────────────────────────

MY_TRADES_TABLE = "my_trades"

def add_my_trade(trade: dict) -> bool:
    """يضيف صفقة يدوية جديدة."""
    if not is_configured():
        return False
    try:
        r = requests.post(
            f"{_url()}/rest/v1/{MY_TRADES_TABLE}",
            headers=_headers(),
            json=trade,
            timeout=10,
        )
        return r.status_code in (200, 201)
    except Exception as e:
        print(f"  [db] add_my_trade: {e}")
    return False


def get_my_trades(limit: int = 500) -> List[Dict]:
    """يجلب كل الصفقات اليدوية (أحدث أولاً)."""
    if not is_configured():
        return []
    try:
        r = requests.get(
            f"{_url()}/rest/v1/{MY_TRADES_TABLE}"
            f"?select=*&order=created_at.desc&limit={limit}",
            headers=_headers(prefer=""),
            timeout=10,
        )
        if r.status_code == 200:
            return r.json()
    except Exception as e:
        print(f"  [db] get_my_trades: {e}")
    return []


def close_my_trade(trade_id: int, exit_price: float, pnl_dollar: float,
                   pnl_pct: float, status: str) -> bool:
    """يغلق صفقة يدوية."""
    if not is_configured():
        return False
    try:
        import datetime as _dt
        payload = {
            "exit_date":  _dt.date.today().isoformat(),
            "exit_price": round(exit_price, 2),
            "pnl_dollar": round(pnl_dollar, 2),
            "pnl_pct":    round(pnl_pct, 2),
            "status":     status,
        }
        r = requests.patch(
            f"{_url()}/rest/v1/{MY_TRADES_TABLE}?id=eq.{trade_id}",
            headers=_headers(prefer=""),
            json=payload,
            timeout=10,
        )
        return r.status_code in (200, 204)
    except Exception as e:
        print(f"  [db] close_my_trade: {e}")
    return False


def delete_my_trade(trade_id: int) -> bool:
    """يحذف صفقة يدوية."""
    if not is_configured():
        return False
    try:
        r = requests.delete(
            f"{_url()}/rest/v1/{MY_TRADES_TABLE}?id=eq.{trade_id}",
            headers=_headers(prefer=""),
            timeout=10,
        )
        return r.status_code in (200, 204)
    except Exception as e:
        print(f"  [db] delete_my_trade: {e}")
    return False


# ─── Shadow Gate (المرحلة ٢ — وضع الظل) ────────────────────────────────────
# جدولان منفصلان (migrations/001_shadow_gate.sql). لا يمسّان signals ولا الحالات الحية.

SHADOW_WATCHES = "shadow_watches"
SHADOW_EVENTS  = "shadow_events"


def _utc_now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def shadow_insert_watch(payload: dict) -> Optional[int]:
    """يسجّل مراقبة ظل جديدة. يُرجع id الصف أو None."""
    if not is_configured():
        return None
    try:
        r = requests.post(
            f"{_url()}/rest/v1/{SHADOW_WATCHES}",
            headers=_headers(),
            json=payload,
            timeout=10,
        )
        if r.status_code in (200, 201):
            d = r.json()
            return d[0]["id"] if d else None
        print(f"  [db] shadow_insert_watch: {r.status_code} {r.text[:200]}")
    except Exception as e:
        print(f"  [db] shadow_insert_watch error: {e}")
    return None


def shadow_update_watch(watch_id: int, fields: dict,
                        expect_state: Optional[str] = None) -> bool:
    """
    يحدّث صف مراقبة. لو مُرِّر expect_state تُنفَّذ الكتابة فقط إذا كانت الحالة
    الحالية تساويه (فلتر على الخادم — انتقال ذرّي، لا ازدواج بين حاويتين).
    يُرجع False إذا لم يطابق أي صف.
    """
    if not is_configured() or not fields:
        return False
    payload = dict(fields)
    payload["updated_at"] = _utc_now_iso()
    url = f"{_url()}/rest/v1/{SHADOW_WATCHES}?id=eq.{watch_id}"
    if expect_state:
        url += f"&state=eq.{expect_state}"
    try:
        r = requests.patch(
            url,
            headers=_headers(prefer="return=representation"),
            json=payload,
            timeout=10,
        )
        if r.status_code not in (200, 201):
            print(f"  [db] shadow_update_watch #{watch_id}: {r.status_code} {r.text[:200]}")
            return False
        try:
            return len(r.json()) > 0
        except Exception:
            return False
    except Exception as e:
        print(f"  [db] shadow_update_watch error: {e}")
    return False


def shadow_get_watches(states: Optional[List[str]] = None,
                       since_iso: Optional[str] = None,
                       limit: int = 1000) -> List[Dict]:
    """يجلب مراقبات الظل (بحالات محدّدة و/أو منذ وقت تسجيل)."""
    if not is_configured():
        return []
    url = f"{_url()}/rest/v1/{SHADOW_WATCHES}?select=*&order=id.asc&limit={limit}"
    if states:
        url += f"&state=in.({','.join(states)})"
    if since_iso:
        url += f"&registered_at=gte.{since_iso}"
    try:
        r = requests.get(url, headers=_headers(prefer=""), timeout=10)
        if r.status_code in (200, 206):
            return r.json()
        print(f"  [db] shadow_get_watches: {r.status_code} {r.text[:200]}")
    except Exception as e:
        print(f"  [db] shadow_get_watches error: {e}")
    return []


def shadow_insert_event(watch_id: int, kind: str, bar_ts: Optional[str] = None,
                        state_before: Optional[str] = None,
                        state_after: Optional[str] = None,
                        checks: Optional[dict] = None) -> bool:
    """يسجّل حدثاً. 409 (مكرّر على نفس watch/kind/bar) يُعامل كنجاح — idempotent."""
    if not is_configured():
        return False
    payload = {
        "watch_id":     watch_id,
        "kind":         kind,
        "bar_ts":       bar_ts,
        "state_before": state_before,
        "state_after":  state_after,
        "checks":       checks,
    }
    try:
        r = requests.post(
            f"{_url()}/rest/v1/{SHADOW_EVENTS}",
            headers=_headers(prefer="return=minimal"),
            json=payload,
            timeout=10,
        )
        if r.status_code in (200, 201, 204, 409):
            return True
        print(f"  [db] shadow_insert_event #{watch_id}/{kind}: {r.status_code} {r.text[:200]}")
    except Exception as e:
        print(f"  [db] shadow_insert_event error: {e}")
    return False


# ─── Read ─────────────────────────────────────────────────────────────────────

def get_open_signals() -> List[Dict]:
    """يجلب كل الإشارات المفتوحة."""
    if not is_configured():
        return []
    try:
        r = requests.get(
            f"{_url()}/rest/v1/{TABLE}?status=eq.open&select=*",
            headers=_headers(prefer=""),
            timeout=10,
        )
        if r.status_code == 200:
            return r.json()
    except Exception as e:
        print(f"  [db] get_open_signals: {e}")
    return []


def get_all_signals(limit: int = 1000) -> List[Dict]:
    """يجلب كل الإشارات للـ Dashboard (أحدث أولاً)."""
    if not is_configured():
        return []
    try:
        r = requests.get(
            f"{_url()}/rest/v1/{TABLE}"
            f"?select=*&order=created_at.desc&limit={limit}",
            headers=_headers(prefer=""),
            timeout=10,
        )
        if r.status_code == 200:
            return r.json()
    except Exception as e:
        print(f"  [db] get_all_signals: {e}")
    return []


# ─── Talaria (استراتيجية تالاريا) ─────────────────────────────────────────────
# جدول talaria_events (migrations/003_talaria.sql): صف لكل حالة من الحالات الست تظهر على
# أي رمز — المرسَل منها وغير المرسَل. المفتاح الفريد (symbol, session_date, setup, direction)
# هو مانع الازدواج عبر إعادة التشغيل وبين حاويتين لحظة النشر.

TALARIA_EVENTS = "talaria_events"


def talaria_ready() -> bool:
    """هل جدول talaria_events موجود؟ (نُفِّذت الهجرة 003)."""
    if not is_configured():
        return False
    try:
        r = requests.get(
            f"{_url()}/rest/v1/{TALARIA_EVENTS}?select=id&limit=1",
            headers=_headers(prefer=""),
            timeout=8,
        )
        return r.status_code in (200, 206)
    except Exception as e:
        print(f"  [db] talaria_ready: {e}")
    return False


def talaria_insert_event(payload: dict) -> tuple:
    """
    يسجّل حدثًا جديدًا. يُرجع (id, 'created') أو (None, 'duplicate') لو سُجّل من قبل
    (409 على المفتاح الفريد) أو (None, 'error').
    """
    if not is_configured():
        return None, "error"
    try:
        r = requests.post(
            f"{_url()}/rest/v1/{TALARIA_EVENTS}",
            headers=_headers(),
            json=payload,
            timeout=10,
        )
        if r.status_code in (200, 201):
            d = r.json()
            return (d[0]["id"] if d else None), "created"
        if r.status_code == 409:
            return None, "duplicate"
        print(f"  [db] talaria_insert_event: {r.status_code} {r.text[:200]}")
    except Exception as e:
        print(f"  [db] talaria_insert_event error: {e}")
    return None, "error"


def talaria_update_event(event_id: int, fields: dict,
                         expect_state: Optional[str] = None) -> bool:
    """يحدّث صف حدث. مع expect_state تُنفَّذ الكتابة فقط إن كانت الحالة الحالية تساويه (انتقال ذرّي)."""
    if not is_configured() or not fields:
        return False
    payload = dict(fields)
    payload["updated_at"] = _utc_now_iso()
    url = f"{_url()}/rest/v1/{TALARIA_EVENTS}?id=eq.{event_id}"
    if expect_state:
        url += f"&state=eq.{expect_state}"
    try:
        r = requests.patch(url, headers=_headers(prefer="return=representation"),
                           json=payload, timeout=10)
        if r.status_code not in (200, 201):
            print(f"  [db] talaria_update_event #{event_id}: {r.status_code} {r.text[:200]}")
            return False
        try:
            return len(r.json()) > 0
        except Exception:
            return False
    except Exception as e:
        print(f"  [db] talaria_update_event error: {e}")
    return False


def talaria_get_events(session_date: Optional[str] = None, since_date: Optional[str] = None,
                       states: Optional[List[str]] = None, settled: Optional[bool] = None,
                       limit: int = 2000, signal_ids: Optional[List[int]] = None) -> List[Dict]:
    """يجلب أحداث تالاريا: ليوم محدد أو منذ تاريخ، مع فلتر الحالة و/أو التسوية، أو بمعرّفات إشاراتها."""
    if not is_configured():
        return []
    if signal_ids is not None and not signal_ids:
        return []
    url = f"{_url()}/rest/v1/{TALARIA_EVENTS}?select=*&order=id.asc&limit={limit}"
    if session_date:
        url += f"&session_date=eq.{session_date}"
    if since_date:
        url += f"&session_date=gte.{since_date}"
    if states:
        url += f"&state=in.({','.join(states)})"
    if settled is not None:
        url += f"&settled=is.{'true' if settled else 'false'}"
    if signal_ids:
        url += f"&signal_id=in.({','.join(str(int(i)) for i in signal_ids)})"
    try:
        r = requests.get(url, headers=_headers(prefer=""), timeout=10)
        if r.status_code in (200, 206):
            return r.json()
        print(f"  [db] talaria_get_events: {r.status_code} {r.text[:200]}")
    except Exception as e:
        print(f"  [db] talaria_get_events error: {e}")
    return []


def save_talaria_signal(payload: dict) -> Optional[int]:
    """
    يحفظ إشارة تالاريا في signals بأعمدته الموجودة فقط (لا تغيير على مخطط signals).
    الدخول فوري عند إغلاق شمعة الزناد، فالصف يُحفظ entry_filled=True من أول لحظة.
    """
    if not is_configured():
        return None
    row = dict(payload)
    row.setdefault("is_manual", False)
    row.setdefault("entry_filled", True)
    row.setdefault("entry_time", _utc_now_iso())
    row.setdefault("status", "open")
    try:
        r = requests.post(f"{_url()}/rest/v1/{TABLE}", headers=_headers(), json=row, timeout=10)
        if r.status_code in (200, 201):
            d = r.json()
            sig_id = d[0]["id"] if d else None
            print(f"  [db] ✅ حُفظت إشارة تالاريا #{sig_id}")
            return sig_id
        print(f"  [db] save_talaria_signal: {r.status_code} {r.text[:200]}")
    except Exception as e:
        print(f"  [db] save_talaria_signal error: {e}")
    return None


def get_signals_by_ids(ids: List[int]) -> List[Dict]:
    """يجلب صفوف signals بمعرّفاتها (لمتابعة ما بعد الخروج)."""
    if not is_configured() or not ids:
        return []
    try:
        r = requests.get(
            f"{_url()}/rest/v1/{TABLE}?id=in.({','.join(str(int(i)) for i in ids)})&select=*",
            headers=_headers(prefer=""),
            timeout=10,
        )
        if r.status_code in (200, 206):
            return r.json()
    except Exception as e:
        print(f"  [db] get_signals_by_ids: {e}")
    return []


# ─── تفاعلات المالك على رسائل الإشارات (بطاقة المختبر 006) ────────────────────
# جدولان جديدان (الهجرة 005). الكتابة فيهما لا تمس الإرسال ولا صف الإشارة:
# أي فشل يُطبع ويُتجاهل.

TG_SIGNAL_MESSAGES = "tg_signal_messages"
TG_REACTIONS = "tg_reactions"


def _insert_quiet(table: str, payload: dict, label: str, timeout: float = 8) -> str:
    """إدراج بلا رد: 'created' أو 'duplicate' (409 على المفتاح الفريد) أو 'error'."""
    if not is_configured():
        return "error"
    try:
        r = requests.post(f"{_url()}/rest/v1/{table}", headers=_headers(prefer="return=minimal"),
                          json=payload, timeout=timeout)
        if r.status_code in (200, 201, 204):
            return "created"
        if r.status_code == 409:
            return "duplicate"
        print(f"  [db] {label}: {r.status_code} {r.text[:200]}")
    except Exception as e:
        print(f"  [db] {label} error: {e}")
    return "error"


def tg_record_signal_message(payload: dict) -> str:
    """يربط رسالة الإشارة في تيليجرام (chat_id, message_id) بالإشارة والحدث.
    مهلة 3 ث: يُستدعى في مسار الفحص بعد الإرسال، فلا يؤخر إشارة تالية أكثر من ذلك لو تعطّلت القاعدة."""
    return _insert_quiet(TG_SIGNAL_MESSAGES, payload, "tg_record_signal_message", timeout=3)


def tg_record_reaction(payload: dict) -> str:
    """يسجّل تغيّر تفاعل المالك على رسالة. update_id فريد: إعادة التسليم لا تكرّر الصف."""
    return _insert_quiet(TG_REACTIONS, payload, "tg_record_reaction")
