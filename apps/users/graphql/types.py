import strawberry
import strawberry_django

from apps.users.models import User


@strawberry_django.type(User)
class UserType:
    id: strawberry.ID
    email: strawberry.auto
    display_name: strawberry.auto
