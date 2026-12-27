#!/usr/bin/env python3
"""
Telegram Command Listener — يستقبل أوامر من المستخدم مباشرة في الخاص.

الأوامر:
  /help       — قائمة الأوامر
  /status     — حالة البوت وإحصائيات اليوم
  /scan       — فحص فوري للأصول
  /report     — تقرير الأداء (آخر 7 أيام)
  /watchlist  — قائمة الأصول المراقبة حالياً
  /myid       — رقمك ورقم هذي المحادثة (لضبط TELEGRAM_OWNER_ID و TELEGRAM_CHAT_ID)

طريقة الاستخدام: أرسل الأمر مباشرة لبوت التيليغرام في الخاص.

التفاعلات: يسجّل البوت تفاعل المالك فقط (TELEGRAM_OWNER_ID) على الرسائل في محادثة الإشارات
— للبطاقة 006 في المختبر. لا يرد عليها ولا يغيّر شيئاً في الإرسال.
"""

import requests
import threading
import time
import json
import os
from datetime import datetime, timezone

import config


# ─── HTTP helpers ─────────────────────────────────────────────────────────────

def _get_updates(token: str, offset: int = 0, timeout: int = 20) -> list:
    try:
        r = requests.get(
            f"https://api.telegram.org/bot{token}/getUpdates",
            params={"offset": offset, "timeout": timeout,
                    "allowed_updates": json.dumps(["message", "message_reaction"])},
            timeout=timeout + 5,
        )
        if r.status_code == 200:
            return r.json().get("result", [])
    except Exception:
        pass
    return []


def _reply(token: str, chat_id, text: str):
    """يرسل رداً على أمر."""
    try:
        requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": text},
            timeout=10,
        )
    except Exception:
        pass


# ─── Command handlers ─────────────────────────────────────────────────────────

def _cmd_help(token, chat_id, **_):
    msg = (
        "🤖 أوامر البوت المتاحة:\n\n"
        "/status     — حالة البوت وإحصائيات اليوم\n"
        "/scan       — فحص فوري للأصول الآن\n"
        "/report     — تقرير الأداء (آخر 7 أيام)\n"
        "/talaria    — مراجعة تالاريا: لكل حالة، وما بعد الهدف والوقف\n"
        "/watchlist  — قائمة الأصول المراقبة\n"
        "/myid       — رقمك ورقم هذي المحادثة\n"
        "/help       — هذه القائمة\n\n"
        "📌 أرسل الأمر مباشرة هنا في الخاص."
    )
    _reply(token, chat_id, msg)


def _talaria_status() -> str:
    """حالة اليوم تحت تالاريا — من Supabase (signals_log.json المحلي لا يُكتب فيه مع تالاريا)."""
    import pytz
    import db
    import talaria_bot
    import talaria_report
    today = datetime.now(pytz.timezone(config.TIMEZONE)).strftime("%Y-%m-%d")
    sigs = [s for s in db.get_all_signals(limit=300) if str(s.get("created_at", ""))[:10] == today]
    block = talaria_report.daily_block(sigs, today)
    return (f"📡 حالة البوت — {today}\n"
            f"─────────────────────\n"
            f"✅ يعمل — الاستراتيجية: تالاريا\n"
            f"📊 الرموز: {len(talaria_bot.symbols())} · مسح مع كل إغلاق 5 دقائق\n"
            + (block if block else "لا حالات اليوم حتى الآن."))


def _cmd_status(token, chat_id, **_):
    try:
        import talaria_bot
        if talaria_bot.active():
            _reply(token, chat_id, _talaria_status())
            return
    except Exception as exc:
        print(f"  [cmd] status talaria: {exc}")
    log_file = os.path.join(os.path.dirname(__file__), "signals_log.json")
    today    = datetime.now().strftime("%Y-%m-%d")
    total_today = wins = losses = 0

    try:
        with open(log_file, encoding="utf-8") as f:
            log = json.load(f)
        for e in log:
            if e.get("timestamp", "").startswith(today) and e.get("sent"):
                total_today += 1
                o = e.get("outcome", "") or ""
                if "WIN" in o:   wins   += 1
                if "LOSS" in o:  losses += 1
    except Exception:
        pass

    open_signals = total_today - wins - losses
    watchlist_file = os.path.join(os.path.dirname(__file__), "watchlist.json")
    wl_count = 0
    try:
        with open(watchlist_file, encoding="utf-8") as f:
            wl_count = len(json.load(f))
    except Exception:
        wl_count = len(config.WATCHLIST)

    msg = (
        f"📡 حالة البوت — {today}\n"
        f"─────────────────────\n"
        f"✅ يعمل بشكل طبيعي\n"
        f"📊 الأصول المراقبة  : {wl_count}\n"
        f"⏱  الفحص كل         : {config.SCAN_INTERVAL_MINUTES} دقيقة\n"
        f"──── إشارات اليوم ────\n"
        f"📨 مُرسَلة           : {total_today}\n"
        f"✅ WIN               : {wins}\n"
        f"❌ LOSS              : {losses}\n"
        f"⏳ مفتوحة            : {open_signals}\n"
    )
    _reply(token, chat_id, msg)


def _cmd_scan(token, chat_id, scan_callback, **_):
    try:
        import talaria_bot
        if talaria_bot.active():
            _reply(token, chat_id, "🧭 الاستراتيجية الحالية تالاريا.\nالفحص تلقائي مع كل إغلاق شمعة 5 دقائق — لا فحص يدوي.")
            return
    except Exception:
        pass
    _reply(token, chat_id, "🔍 بدأ الفحص الفوري...\nسيُرسَل كل إشارة وجدها مباشرة على القناة.")
    if scan_callback:
        threading.Thread(target=scan_callback, daemon=True).start()


def _cmd_talaria(token, chat_id, **_):
    """مراجعة تالاريا: لكل حالة، كامل/نصف، مؤشرات/أسهم، وما بعد الهدف والوقف."""
    from talaria_report import review_text
    text = review_text()
    for i in range(0, len(text), 3900):          # حد رسالة Telegram 4096 حرفاً
        _reply(token, chat_id, text[i:i + 3900])


def _cmd_report(token, chat_id, **_):
    from weekly_report import generate_weekly_report
    report = generate_weekly_report(days=7)
    _reply(token, chat_id, report)


def _cmd_watchlist(token, chat_id, **_):
    wf = os.path.join(os.path.dirname(__file__), "watchlist.json")
    try:
        with open(wf, encoding="utf-8") as f:
            wl = json.load(f)
    except Exception:
        wl = list(config.WATCHLIST)

    threshold_file = os.path.join(os.path.dirname(__file__), "asset_thresholds.json")
    thresholds = {}
    try:
        with open(threshold_file, encoding="utf-8") as f:
            thresholds = json.load(f)
    except Exception:
        pass

    lines = [f"📋 الأصول المراقبة ({len(wl)}):\n"]
    for sym in wl:
        thresh = thresholds.get(sym, config.MIN_SCORE)
        lines.append(f"  • {sym:<6}  (حد: {thresh})")

    lines.append(f"\n⚙️  الحد الافتراضي: {config.MIN_SCORE}")
    _reply(token, chat_id, "\n".join(lines))


def _cmd_myid(token, chat_id, msg=None, **_):
    msg = msg or {}
    uid = (msg.get("from") or {}).get("id")
    ctype = (msg.get("chat") or {}).get("type", "?")
    _reply(token, chat_id,
           f"رقمك في تيليجرام: {uid}\n"
           f"رقم هذي المحادثة: {chat_id} ({ctype})\n"
           f"تسجيل التفاعلات يحتاج مجموعة (group/supergroup) والبوت فيها Admin — القناة تخفي هوية المتفاعل.")


# ─── تفاعلات المالك (بطاقة المختبر 006) ──────────────────────────────────────

_owner_warned = False


def _emojis(reactions) -> list:
    """قائمة الإيموجي العادية فقط من ReactionType[] (المخصّصة والمدفوعة تُسجَّل باسم نوعها)."""
    out = []
    for r in reactions or []:
        t = (r or {}).get("type")
        out.append(r.get("emoji", "") if t == "emoji" else f"<{t}>")
    return out


def handle_reaction(upd: dict) -> str:
    """
    يسجّل تغيّر تفاعل على رسالة إذا كان من المالك وفي محادثة الإشارات. يُرجع ما حدث:
    'recorded' | 'duplicate' | 'error' | 'no_owner' | 'not_owner' | 'other_chat' | 'invalid'.
    لا يرسل أي رسالة.
    """
    global _owner_warned
    mr = upd.get("message_reaction") or {}
    chat_id = (mr.get("chat") or {}).get("id")
    if chat_id is None or mr.get("message_id") is None or mr.get("date") is None:
        return "invalid"
    owner = config.TELEGRAM_OWNER_ID
    if not owner:
        if not _owner_warned:
            print("  [reaction] TELEGRAM_OWNER_ID غير مضبوط — التفاعلات لا تُسجَّل")
            _owner_warned = True
        return "no_owner"
    user = mr.get("user") or {}
    if str(user.get("id", "")) != owner:            # غير المالك، أو تفاعل مجهول (actor_chat): لا يُسجَّل
        return "not_owner"
    sig_chat = str(config.TELEGRAM_CHAT_ID).strip()
    if sig_chat.lstrip("-").isdigit() and str(chat_id) != sig_chat:
        return "other_chat"
    when = datetime.fromtimestamp(int(mr["date"]), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    import db
    return db.tg_record_reaction({
        "update_id": int(upd["update_id"]),
        "chat_id": int(chat_id), "message_id": int(mr["message_id"]), "user_id": int(user["id"]),
        "new_emojis": _emojis(mr.get("new_reaction")), "old_emojis": _emojis(mr.get("old_reaction")),
        "reacted_at": when,
    }).replace("created", "recorded")


# ─── Dispatcher ───────────────────────────────────────────────────────────────

COMMANDS = {
    "/help":      _cmd_help,
    "/start":     _cmd_help,
    "/status":    _cmd_status,
    "/scan":      _cmd_scan,
    "/report":    _cmd_report,
    "/talaria":   _cmd_talaria,
    "/watchlist": _cmd_watchlist,
    "/myid":      _cmd_myid,
}


# ─── Polling loop ─────────────────────────────────────────────────────────────

def start_command_listener(scan_callback=None):
    """
    يُشغّل حلقة الاستماع للأوامر في خيط خلفي (daemon thread).
    scan_callback: دالة يستدعيها الأمر /scan
    """
    token = config.TELEGRAM_TOKEN
    if not token:
        return

    def _loop():
        offset = 0
        print("📨 مستمع الأوامر يعمل — أرسل /help للبوت في الخاص")

        while True:
            updates = _get_updates(token, offset=offset)
            for upd in updates:
                offset = upd["update_id"] + 1
                if "message_reaction" in upd:
                    try:
                        print(f"  [reaction] {handle_reaction(upd)}")
                    except Exception as exc:
                        print(f"  [reaction] خطأ: {exc}")
                    continue
                msg = upd.get("message", {})
                text = msg.get("text", "").strip()
                chat_id = msg.get("chat", {}).get("id")

                if not text or not chat_id:
                    continue

                # استخرج الأمر (يتجاهل @bot_name)
                cmd = text.split("@")[0].split()[0].lower()
                handler = COMMANDS.get(cmd)
                if handler:
                    print(f"  [cmd] {cmd} ← chat_id={chat_id}")
                    try:
                        handler(
                            token=token,
                            chat_id=chat_id,
                            scan_callback=scan_callback,
                            msg=msg,
                        )
                    except Exception as exc:
                        print(f"  [cmd] خطأ في تنفيذ {cmd}: {exc}")

            if not updates:
                time.sleep(2)

    threading.Thread(target=_loop, daemon=True).start()
