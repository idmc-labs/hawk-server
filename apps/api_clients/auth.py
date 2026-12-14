import hmac
import typing

from django.utils import timezone
from ninja.security import HttpBearer

from .models import ApiClient, hash_token

if typing.TYPE_CHECKING:
    from django.http import HttpRequest


class ApiTokenAuth(HttpBearer):
    """`Authorization: Bearer <token>` for an active ApiClient. `request.auth` is the ApiClient."""

    @typing.override
    def authenticate(self, request: HttpRequest, token: str) -> ApiClient | None:
        token_sha256 = hash_token(token)
        client = ApiClient.objects.filter(token_sha256=token_sha256, active=True).first()
        if client is None or not hmac.compare_digest(client.token_sha256, token_sha256):
            return None
        client.last_used_at = timezone.now()
        ApiClient.objects.filter(pk=client.pk).update(last_used_at=client.last_used_at)
        return client
