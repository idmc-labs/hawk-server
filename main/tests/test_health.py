import pytest
from django.test import Client


@pytest.mark.parametrize("path", ["/healthz/live/", "/healthz/ready/"])
def test_health_probe(path: str) -> None:
    # The probe middleware answers before ALLOWED_HOSTS is checked.
    response = Client(HTTP_HOST="10.0.0.1").get(path)
    assert response.status_code == 200
