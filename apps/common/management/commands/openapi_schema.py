import json
import typing
from pathlib import Path

from django.core.management.base import BaseCommand, CommandParser

from main.api import api


class Command(BaseCommand):
    help = "Write the OpenAPI schema of the REST API (`/api/v1/`) to a file. CI checks openapi.json with it."

    @typing.override
    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--out", type=Path, default=Path("openapi.json"))

    @typing.override
    def handle(self, *args: typing.Any, **options: typing.Any) -> None:
        out: Path = options["out"]
        out.write_text(json.dumps(api.get_openapi_schema(), indent=2) + "\n")
        self.stdout.write(self.style.SUCCESS(f"{out} written"))
