"""Morning brief settings: Shopify and Shiprocket count as configured only when every field is set."""
from app.config import Settings

SHOPIFY = ("SHOPIFY_SHOP", "SHOPIFY_CLIENT_ID", "SHOPIFY_CLIENT_SECRET")
SHIPROCKET = ("SHIPROCKET_EMAIL", "SHIPROCKET_PASSWORD")


def _clear(monkeypatch):
    for name in SHOPIFY + SHIPROCKET + ("BRIEF_API_TOKEN",):
        monkeypatch.setenv(name, "")


def test_shopify_and_shiprocket_configured(monkeypatch):
    _clear(monkeypatch)
    monkeypatch.setenv("SHOPIFY_SHOP", "x.myshopify.com")
    monkeypatch.setenv("SHOPIFY_CLIENT_ID", "a")
    monkeypatch.setenv("SHOPIFY_CLIENT_SECRET", "b")
    monkeypatch.setenv("SHIPROCKET_EMAIL", "ops@example.com")
    monkeypatch.setenv("SHIPROCKET_PASSWORD", "pw")
    s = Settings(_env_file=None)
    assert s.shopify_configured is True
    assert s.shiprocket_configured is True

    monkeypatch.setenv("SHOPIFY_CLIENT_SECRET", "")
    monkeypatch.setenv("SHIPROCKET_PASSWORD", "")
    s = Settings(_env_file=None)
    assert s.shopify_configured is False
    assert s.shiprocket_configured is False


def test_brief_token_defaults_empty(monkeypatch):
    _clear(monkeypatch)
    assert Settings(_env_file=None).brief_api_token == ""
