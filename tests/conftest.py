"""PR-D: اختبارات PR-C (test_open_cards.py) تشتغل بـ NEWS_TIERS=0 بدون أي تعديل عليها — نجاحها يثبت إن
مفتاح الإيقاف يرجّع سلوك PR-C. وكل الاختبارات بلا مفتاح Finnhub (ولا شبكة)."""
import pytest

import config


@pytest.fixture(autouse=True)
def _news_tiers_mode(request, monkeypatch):
    monkeypatch.setattr(config, "FINNHUB_API_KEY", "")
    if request.module.__name__.rsplit(".", 1)[-1] == "test_open_cards":
        monkeypatch.setattr(config, "NEWS_TIERS", "0")
