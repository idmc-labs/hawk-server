import hashlib
import typing

from django.db import models


def hash_token(token: str) -> str:
    """Hex sha256 of a bearer token: the only form of the token Hawk stores."""
    return hashlib.sha256(token.encode()).hexdigest()


class ApiClient(models.Model):
    """A machine client of the REST API (`/api/v1/`), such as Helix. Authenticates with a bearer token."""

    name = models.CharField(max_length=100, unique=True)
    token_sha256 = models.CharField(max_length=64, unique=True)
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ("name",)

    @typing.override
    def __str__(self) -> str:
        return self.name

    @classmethod
    def create(cls, *, name: str, token: str) -> ApiClient:
        return cls.objects.create(name=name, token_sha256=hash_token(token))
