import strawberry
import strawberry_django

from apps.users.models import User
from apps.users.utils import mask_email


@strawberry_django.type(User, description="A user as other users see them. The email is masked.")
class UserType:
    id: strawberry.ID
    display_name: strawberry.auto

    @strawberry_django.field(only=["email"], description="Masked email, e.g. `ay*******@t*********.com`.")
    def email(self, root: strawberry.Parent[User]) -> str:
        return mask_email(root.email)


@strawberry_django.type(User, description="The session user, with the full email and account flags.")
class UserMeType:
    id: strawberry.ID
    email: strawberry.auto
    display_name: strawberry.auto
    is_staff: strawberry.auto
    is_superuser: strawberry.auto
    date_joined: strawberry.auto
