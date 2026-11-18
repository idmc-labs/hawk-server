import argparse
import typing

from django.core.management.base import BaseCommand, CommandParser
from strawberry.printer import print_schema

from main.graphql.schema import schema


class Command(BaseCommand):
    help = "Write the GraphQL schema (SDL) to a file. banjo-action runs this to check schema.graphql."

    @typing.override
    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--out", type=argparse.FileType("w"), default="schema.graphql")

    @typing.override
    def handle(self, *args: typing.Any, **options: typing.Any) -> None:
        file = options["out"]
        file.write(print_schema(schema))
        file.write("\n")
        file.close()
        self.stdout.write(self.style.SUCCESS(f"{file.name} written"))
