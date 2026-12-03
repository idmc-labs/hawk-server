import strawberry
import strawberry_django

from main.graphql.context import Info

from .types import UserMeType


@strawberry.type
class Query:
    @strawberry_django.field(description="Current session user, or null when not logged in.")
    def me(self, info: Info) -> UserMeType | None:
        user = info.context.request.user
        if user.is_authenticated:
            return user  # pyright: ignore[reportReturnType]
        return None
