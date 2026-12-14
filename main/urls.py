from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.contrib.staticfiles.urls import staticfiles_urlpatterns
from django.urls import include, path
from django.views.decorators.csrf import csrf_exempt

from main.api import api
from main.graphql.schema import GraphQLView, schema

urlpatterns = [
    path("admin/", admin.site.urls),
    path("api/v1/", api.urls),
    path("", include("apps.runs.urls")),
    path(
        "graphql/",
        csrf_exempt(
            GraphQLView.as_view(
                schema=schema,
                graphql_ide="graphiql" if settings.DEBUG else None,
                multipart_uploads_enabled=True,  # file uploads; GraphQLView.dispatch requires a preflight header
            ),
        ),
        name="graphql",
    ),
]

if settings.DEBUG:
    urlpatterns += staticfiles_urlpatterns()
    # Uploads on the local filesystem (AWS_S3_ENABLED=false); S3 serves them otherwise.
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
