import typing

from apps.users.models import User
from main.testing import TestCase

LOGIN = """
mutation Login($email: String!, $password: String!) {
  login(email: $email, password: $password) { id email isStaff isSuperuser }
}
"""

ME = "query { me { email } }"


class AuthTest(TestCase):
    @classmethod
    @typing.override
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(email="user@example.com", password="pass-123-word")

    def test_login_starts_session(self) -> None:
        assert self.query_check(ME)["data"]["me"] is None

        content = self.query_check(LOGIN, {"email": "user@example.com", "password": "pass-123-word"})
        assert content["data"]["login"] == {
            "id": str(self.user.pk),
            "email": "user@example.com",
            "isStaff": False,
            "isSuperuser": False,
        }
        assert self.query_check(ME)["data"]["me"] == {"email": "user@example.com"}

        assert self.query_check("mutation { logout }")["data"]["logout"] is True
        assert self.query_check(ME)["data"]["me"] is None

    def test_login_invalid_password(self) -> None:
        content = self.query_check(LOGIN, {"email": "user@example.com", "password": "wrong"})
        assert content["data"]["login"] is None
        assert self.query_check(ME)["data"]["me"] is None

    def test_create_superuser(self) -> None:
        admin = User.objects.create_superuser(email="admin@example.com", password="pass-123-word")
        assert admin.is_staff
        assert admin.is_superuser
