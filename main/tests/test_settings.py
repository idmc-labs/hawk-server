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


def test_helix_writer_must_be_known() -> None:
    assert settings_from_env(HAWK_HELIX_WRITER=None)["HAWK_HELIX_WRITER"] == "fake"
    with pytest.raises(ImproperlyConfigured, match="HAWK_HELIX_WRITER"):
        settings_from_env(HAWK_HELIX_WRITER="graphql")


def test_pyhelix_writer_needs_helix_credentials() -> None:
    credentials = {
        "HELIX_BASE_DOMAIN": "https://helix.example.org",
        "HELIX_EMAIL": "hawk@example.org",
        "HELIX_PASSWORD": "x",
    }
    assert settings_from_env(HAWK_HELIX_WRITER="pyhelix", **credentials)["HELIX_EMAIL"] == "hawk@example.org"
    with pytest.raises(ImproperlyConfigured, match="HELIX_PASSWORD"):
        settings_from_env(HAWK_HELIX_WRITER="pyhelix", **{**credentials, "HELIX_PASSWORD": ""})


def test_writeback_max_bytes_is_within_helix_size_limit() -> None:
    assert settings_from_env(HAWK_WRITEBACK_MAX_BYTES=None)["HAWK_WRITEBACK_MAX_BYTES"] == 8_000_000
    assert settings_from_env(HAWK_WRITEBACK_MAX_BYTES="1000")["HAWK_WRITEBACK_MAX_BYTES"] == 1000
    assert settings_from_env(HAWK_WRITEBACK_MAX_BYTES="10485760")["HAWK_WRITEBACK_MAX_BYTES"] == 10_485_760
    for value in ("0", "10485761"):
        with pytest.raises(ImproperlyConfigured, match="HAWK_WRITEBACK_MAX_BYTES"):
            settings_from_env(HAWK_WRITEBACK_MAX_BYTES=value)


def test_writeback_max_entities_is_within_helix_line_limit() -> None:
    assert settings_from_env(HAWK_WRITEBACK_MAX_ENTITIES="5000")["HAWK_WRITEBACK_MAX_ENTITIES"] == 5000
    for value in ("5001", "0"):
        with pytest.raises(ImproperlyConfigured, match="HAWK_WRITEBACK_MAX_ENTITIES"):
            settings_from_env(HAWK_WRITEBACK_MAX_ENTITIES=value)
