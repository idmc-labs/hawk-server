from main.testing import settings_from_env


def test_postgres_sslmode_defaults_to_prefer() -> None:
    settings = settings_from_env(POSTGRES_SSLMODE=None)
    assert settings["DATABASES"]["default"]["OPTIONS"] == {"sslmode": "prefer"}


def test_postgres_sslmode_from_env() -> None:
    settings = settings_from_env(POSTGRES_SSLMODE="require")
    assert settings["DATABASES"]["default"]["OPTIONS"] == {"sslmode": "require"}
