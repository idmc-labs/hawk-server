import typing

import strawberry
from asgiref.sync import sync_to_async
from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest
from strawberry.django.views import AsyncGraphQLView
from strawberry_django.optimizer import DjangoOptimizerExtension

from apps.notes.graphql import mutations as notes_mutations
from apps.notes.graphql import queries as notes_queries
from apps.users.graphql import mutations as users_mutations
from apps.users.graphql import queries as users_queries

from .context import GraphQLContext

# Header every multipart (file upload) request must carry. Any value is accepted.
UPLOAD_PREFLIGHT_HEADER = "Apollo-Require-Preflight"


class GraphQLView(AsyncGraphQLView):
    @typing.override
    async def dispatch(self, request: HttpRequest, *args: typing.Any, **kwargs: typing.Any):
        # A multipart POST is a CORS simple request: a browser sends it cross-origin
        # without a preflight. A custom header forces the preflight, which this API
        # does not answer for other origins, so cross-origin uploads never reach it.
        if request.content_type == "multipart/form-data" and UPLOAD_PREFLIGHT_HEADER not in request.headers:
            return HttpResponseBadRequest(f"Multipart requests need the {UPLOAD_PREFLIGHT_HEADER} header.")
        return await super().dispatch(request, *args, **kwargs)

    @typing.override
    async def get_context(self, request: HttpRequest, response: HttpResponse) -> GraphQLContext:  # pyright: ignore[reportIncompatibleMethodOverride]
        context = GraphQLContext(request=request, response=response)
        # Resolve the lazy request.user here so sync resolvers and permission
        # checks can read it without a database query in async context.
        await sync_to_async(lambda: context.request.user.is_authenticated)()
        return context


@strawberry.type
class Query(
    users_queries.Query,
    notes_queries.Query,
):
    pass


@strawberry.type
class Mutation(
    users_mutations.Mutation,
    notes_mutations.Mutation,
):
    pass


schema = strawberry.Schema(
    query=Query,
    mutation=Mutation,
    extensions=[DjangoOptimizerExtension],
)
