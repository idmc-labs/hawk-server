import strawberry
import strawberry_django
from strawberry_django.permissions import IsAuthenticated

from apps.notes.models import Note
from main.graphql.context import Info

from .types import NoteCreateInput, NoteType


@strawberry.type
class Mutation:
    @strawberry_django.mutation(description="Create a note owned by the current user.", extensions=[IsAuthenticated()])
    def create_note(self, info: Info, data: NoteCreateInput) -> NoteType:
        note = Note(title=data.title, body=data.body or "", owner=info.context.request.user)
        if data.attachment:
            note.attachment = data.attachment
        note.full_clean()
        note.save()
        return note  # pyright: ignore[reportReturnType]
