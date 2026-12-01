import typing

import strawberry
import strawberry_django

from apps.users.graphql.types import UserMeType, UserType
from apps.users.models import User
from main.testing import TestCase


@strawberry.type
class Query:
    @strawberry_django.field
    def user(self) -> UserType:
        return User.objects.get()  # pyright: ignore[reportReturnType]

    @strawberry_django.field
    def me(self) -> UserMeType:
        return User.objects.get()  # pyright: ignore[reportReturnType]


# UserType is not a root field of the project schema; a schema of its own tests it without another app.
schema = strawberry.Schema(query=Query)


class UserTypesTest(TestCase):
    @classmethod
    @typing.override
    def setUpTestData(cls) -> None:
        cls.user = User.objects.create_user(email="ayersmith@togglecorp.com", display_name="Ayer", is_staff=True)

    def test_user_type_masks_email(self) -> None:
        result = schema.execute_sync("{ user { id email displayName } }")
        assert result.errors is None
        assert result.data == {"user": {"id": str(self.user.pk), "email": "ay*******@t*********.com", "displayName": "Ayer"}}

    def test_user_me_type_shows_email_and_flags(self) -> None:
        result = schema.execute_sync("{ me { email isStaff isSuperuser dateJoined } }")
        assert result.errors is None
        assert result.data == {
            "me": {
                "email": "ayersmith@togglecorp.com",
                "isStaff": True,
                "isSuperuser": False,
                "dateJoined": self.user.date_joined.isoformat(),
            },
        }
