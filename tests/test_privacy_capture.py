from src.privacy.guard import is_window_allowed, scrub_text


def test_deny_overrides_allowlist():
    allowed = ("chrome", "notepad")
    blocked = ("bank", "incognito", ".env")

    ok, _ = is_window_allowed("Google Chrome - GitHub", allowed, blocked)
    assert ok is True

    ok, reason = is_window_allowed("Google Chrome - HDFC Bank Login", allowed, blocked)
    assert ok is False
    assert "bank" in reason.lower()

    ok, _ = is_window_allowed("Notepad - .env", allowed, blocked)
    assert ok is False


def test_unlisted_window_blocked():
    ok, _ = is_window_allowed("Discord - Direct Messages", ("chrome", "notepad"), ("bank",))
    assert ok is False


def test_secret_scrubber():
    sample = "Use AIzaSyDummySecretKey123456789012345 with OTP: 492817 and password=mySecret99"
    cleaned = scrub_text(sample)
    assert "AIzaSy" not in cleaned
    assert "492817" not in cleaned
    assert "mySecret99" not in cleaned
    assert "[REDACTED_GOOGLE_KEY]" in cleaned
    assert "[REDACTED_OTP]" in cleaned