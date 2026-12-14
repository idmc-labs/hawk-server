import os
import secrets
import typing

from django.core.management.base import BaseCommand, CommandError, CommandParser

from apps.api_clients.models import ApiClient, hash_token


class Command(BaseCommand):
    help = (
        "Create an API client. With --token-env the token comes from that environment variable and "
        "an existing client with the same token is left as it is; without it a token is generated "
        "and printed once. An existing client with a different token is an error."
    )

    @typing.override
    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--name", required=True)
        parser.add_argument("--token-env", help="Environment variable holding the token")

    @typing.override
    def handle(self, *args: typing.Any, **options: typing.Any) -> None:
        name: str = options["name"]
        token_env: str | None = options["token_env"]
        if token_env:
            token = os.environ.get(token_env, "")
            if not token:
                raise CommandError(f"{token_env} is empty or not set")
        else:
            token = secrets.token_urlsafe(32)

        existing = ApiClient.objects.filter(name=name).first()
        if existing is not None:
            if existing.token_sha256 != hash_token(token):
                raise CommandError(f"API client {name!r} exists with a different token")
            self.stdout.write(f"API client {name!r} exists with this token (active: {existing.active})")
            return

        ApiClient.create(name=name, token=token)
        self.stdout.write(self.style.SUCCESS(f"API client {name!r} created"))
        if not token_env:
            self.stdout.write(f"Token: {token}")
