import json

from django.conf import settings

from main.api import api


def test_openapi_json_is_current() -> None:
    committed = (settings.BASE_DIR / "openapi.json").read_text()
    assert committed == json.dumps(api.get_openapi_schema(), indent=2) + "\n", (
        "openapi.json is out of date. Run: ./manage.py openapi_schema"
    )


def test_api_is_mounted_under_api_v1() -> None:
    assert api.get_root_path({}) == "/api/v1/"
