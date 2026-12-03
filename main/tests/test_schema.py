from django.conf import settings
from strawberry.printer import print_schema

from main.graphql.schema import schema


def test_schema_graphql_is_current() -> None:
    committed = (settings.BASE_DIR / "schema.graphql").read_text()
    assert committed == print_schema(schema) + "\n", "schema.graphql is out of date. Run: ./manage.py graphql_schema"
