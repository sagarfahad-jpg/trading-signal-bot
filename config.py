import os
from dotenv import load_dotenv

load_dotenv()

TELEGRAM_TOKEN   = os.getenv("TELEGRAM_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
# رقم حساب المالك في تيليجرام: البوت يسجّل تفاعلاته هو فقط (👍/👎) على رسائل الإشارات.
# فارغ = لا يُسجَّل أي تفاعل. الرقم يظهر بأمر /myid.
TELEGRAM_OWNER_ID = os.getenv("TELEGRAM_OWNER_ID", "").strip()

# Alpaca — بيانات لحظية (مجاني مع حساب Paper Trading)
# سجّل على: https://alpaca.markets
ALPACA_API_KEY    = os.getenv("ALPACA_API_KEY", "")
ALPACA_SECRET_KEY = os.getenv("ALPACA_SECRET_KEY", "")

# Supabase — قاعدة بيانات مشتركة لتتبع الإشارات ونتائجها
# سجّل على: https://supabase.com (مجاني)
SUPABASE_URL = os.getenv("SUPABASE_URL", "")
SUPABASE_KEY = os.getenv("SUPABASE_KEY", "")

# الأصول المراقبة
WATCHLIST = [
    "QQQ", "SPY", "NVDA", "AAPL", "TSLA",
    "AMZN", "META", "GOOGL", "MSFT", "AMD"
]

# مجموعات الارتباط — لا يُرسَل أكثر من إشارة واحدة من كل مجموعة في نفس المسح
CORRELATED_GROUPS = [
    ["QQQ", "SPY"],          # كلاهما يتبع نفس مؤشر ناسداك/S&P
    ["GOOGL", "META"],       # قطاع الإعلانات الرقمية
]

# إدارة المخاطر — Position Sizing
ACCOUNT_SIZE = float(os.getenv("ACCOUNT_SIZE", "10000"))  # حجم الحساب بالدولار
RISK_PCT     = 0.01   # نسبة المخاطرة لكل صفقة (1%)

# إعدادات المسح
SCAN_INTERVAL_MINUTES = 15
MIN_SCORE = 5.5               # الحد الأدنى لإرسال الإشارة (من 10)
HIGH_CONFIDENCE_THRESHOLD = 7.5
SIGNAL_COOLDOWN_MINUTES = 45  # لا يُعاد إرسال إشارة لنفس الأصل خلال هذه المدة

# ساعات السوق (توقيت نيويورك)
MARKET_OPEN_HOUR = 9
MARKET_OPEN_MINUTE = 35
MARKET_CLOSE_HOUR = 15
MARKET_CLOSE_MINUTE = 45
TIMEZONE = "America/New_York"

# بطاقات الافتتاح (open_cards.py) — معلومات فقط: 09:15 تقدير قبل الافتتاح · 09:31 الافتتاح · 09:52 تصحيح
# OPEN_CARDS=0 في Railway يوقفها بلا كود جديد، بس تغيير أي متغير في Railway يعيد نشر البوت (Deploy) — برا ساعات السوق.
# تقييم الأخبار يحتاج ANTHROPIC_API_KEY (بدونه البطاقة تُرسل بلا تقييم).
OPEN_CARDS = os.getenv("OPEN_CARDS", "1")
# δ لعلامة «على الحد» (× مسطرة 14 جلسة): الشريحة 95% من |افتتاح IEX 09:30 − افتتاح SIP 09:30| ÷ المسطرة.
# مقاس على بيانات المختبر 2026-12-21: 4,970 رمز-جلسة (10 رموز، 2024-12-20 → 2026-12-16) — p95 = 0.0575
# (الوسيط 0.0096، p99 0.100). المختبر: research/checks/prc_delta.py و prc_delta.json.
OPEN_CARDS_DELTA = 0.0575

# درجات الأخبار + تنبيه (news_tiers.py، PR-D) — معلومات فقط فوق بطاقة 09:15.
# NEWS_TIERS=0 في Railway يرجّع بطاقة PR-C حرف بحرف (بلا درجات ولا أرباح ولا أخبار الأسبوع ولا تنبيه).
# أرباح الرموز من Finnhub: FINNHUB_API_KEY في Railway (مفتاح مجاني، استخدام شخصي). بدونه سطر الأرباح يقول «تأكد بنفسك».
NEWS_TIERS = os.getenv("NEWS_TIERS", "1")
FINNHUB_API_KEY = os.getenv("FINNHUB_API_KEY", "")
