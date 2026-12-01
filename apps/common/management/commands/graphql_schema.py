import typing
from pathlib import Path

from django.core.management.base import BaseCommand, CommandParser
from strawberry.printer import print_schema

from main.graphql.schema import schema


class Command(BaseCommand):
    help = "Write the GraphQL schema (SDL) to a file. banjo-action runs this to check schema.graphql."

    @typing.override
    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--out", type=Path, default=Path("schema.graphql"))

    @typing.override
    def handle(self, *args: typing.Any, **options: typing.Any) -> None:
        out: Path = options["out"]
        out.write_text(print_schema(schema) + "\n")
        self.stdout.write(self.style.SUCCESS(f"{out} written"))
