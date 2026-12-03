import strawberry
import strawberry_django
from strawberry_django.permissions import IsAuthenticated

from .types import NoteType


@strawberry.type
class Query:
    notes: list[NoteType] = strawberry_django.field(
        description="Notes owned by the current user.",
        extensions=[IsAuthenticated()],
    )
