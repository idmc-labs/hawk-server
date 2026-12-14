import json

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


def test_every_route_declares_its_error_responses_with_schemas() -> None:
    schema = json.loads(json.dumps(api.get_openapi_schema()))  # status codes as openapi.json writes them
    expected = {
        ("post", "/api/v1/push/fill-pcode/"): {"202", "400", "401", "422", "429"},
        ("post", "/api/v1/push/fill-event-narrative/"): {"202", "400", "401", "422", "429"},
        ("post", "/api/v1/push/fill-public-figure-analysis/"): {"202", "400", "401", "422", "429"},
        ("get", "/api/v1/jobs/"): {"200", "401"},
    }
    declared = {
        (method, path): set(operation["responses"])
        for path, operations in schema["paths"].items()
        for method, operation in operations.items()
    }
    assert declared == expected
    for (method, path), codes in expected.items():
        responses = schema["paths"][path][method]["responses"]
        for code in codes:
            with_schema = responses[code].get("content", {}).get("application/json", {}).get("schema")
            assert with_schema, f"{method} {path} {code} has no schema"
