import strawberry
from django.contrib.auth import aauthenticate, alogin, alogout

from main.graphql.context import Info

from .types import UserMeType


@strawberry.type
class Mutation:
    @strawberry.mutation(description="Start a Django session. Returns null when the credentials are invalid.")
    async def login(self, info: Info, email: str, password: str) -> UserMeType | None:
        request = info.context.request
        user = await aauthenticate(request, username=email, password=password)
        if user is None:
            return None
        await alogin(request, user)
        return user  # pyright: ignore[reportReturnType]

    @strawberry.mutation(description="End the current Django session.")
    async def logout(self, info: Info) -> bool:
        await alogout(info.context.request)
        return True
