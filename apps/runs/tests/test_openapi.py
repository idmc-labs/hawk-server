from main.api import api


def test_push_routes_and_titled_schemas() -> None:
    schema = api.get_openapi_schema()
    assert {path for path in schema["paths"] if path.startswith("/api/v1/push/")} == {
        "/api/v1/push/fill-pcode/",
        "/api/v1/push/fill-event-narrative/",
        "/api/v1/push/fill-public-figure-analysis/",
    }
    untitled = [name for name, component in schema["components"]["schemas"].items() if not component.get("title")]
    assert untitled == []
    assert schema["components"]["schemas"]["FillPcodePushRequest"]["properties"]["entities"]["maxItems"] == 1000
