from dataclasses import dataclass

from strawberry.django.context import StrawberryDjangoContext
from strawberry.types import Info as _Info


@dataclass
class GraphQLContext(StrawberryDjangoContext): ...


type Info = _Info[GraphQLContext, None]
