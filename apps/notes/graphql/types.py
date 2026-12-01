import typing

import strawberry
import strawberry_django

from apps.notes.models import Note
from apps.users.graphql.types import UserType

if typing.TYPE_CHECKING:
    from django.db.models import QuerySet

    from main.graphql.context import Info


@strawberry_django.type(Note)
class NoteType:
    id: strawberry.ID
    title: strawberry.auto
    body: strawberry.auto
    owner: UserType
    created_at: strawberry.auto

    @strawberry_django.field(
        only=["attachment"],
        description="Download URL of the attachment, or null. On S3 a presigned URL that expires.",
    )
    def attachment_url(self, root: strawberry.Parent[Note]) -> str | None:
        return root.attachment.url if root.attachment else None

    @classmethod
    def get_queryset(cls, queryset: QuerySet[Note], info: Info, **_: typing.Any) -> QuerySet[Note]:
        user = info.context.request.user
        if not user.is_authenticated:
            return queryset.none()
        return queryset.filter(owner=user)


@strawberry_django.input(Note)
class NoteCreateInput:
    title: strawberry.auto
    body: strawberry.auto
    attachment: strawberry.auto  # Upload scalar; send the request as GraphQL multipart
