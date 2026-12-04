import pytest
from django.core.exceptions import ImproperlyConfigured

from main.testing import settings_from_env


def test_postgres_sslmode_defaults_to_prefer() -> None:
    settings = settings_from_env(POSTGRES_SSLMODE=None)
    assert settings["DATABASES"]["default"]["OPTIONS"] == {"sslmode": "prefer"}


def test_postgres_sslmode_from_env() -> None:
    settings = settings_from_env(POSTGRES_SSLMODE="require")
    assert settings["DATABASES"]["default"]["OPTIONS"] == {"sslmode": "require"}


def test_mock_failure_rate_must_be_a_fraction() -> None:
    assert settings_from_env(HAWK_MOCK_FAILURE_RATE="0.25")["HAWK_MOCK_FAILURE_RATE"] == 0.25
    with pytest.raises(ImproperlyConfigured, match="HAWK_MOCK_FAILURE_RATE"):
        settings_from_env(HAWK_MOCK_FAILURE_RATE="1.5")


def test_public_url_defaults_to_app_domain() -> None:
    assert settings_from_env(HAWK_PUBLIC_URL="", APP_DOMAIN="https://api.example.org/")["HAWK_PUBLIC_URL"] == (
        "https://api.example.org"
    )
    assert settings_from_env(HAWK_PUBLIC_URL="https://hawk.example.org/")["HAWK_PUBLIC_URL"] == "https://hawk.example.org"
