"""The REST API for machine clients (Helix), mounted at `/api/v1/`. Every route needs an ApiClient bearer token.

Apps add their routers here. `openapi.json` is committed; regenerate it with `./manage.py openapi_schema`.
"""

from django.conf import settings
from ninja import NinjaAPI

from apps.api_clients.auth import ApiTokenAuth
from apps.jobs.api import router as jobs_router
from apps.runs.api import router as push_router

api = NinjaAPI(
    title="Hawk API",
    version="1",
    description="Machine API of the Hawk processing service. Bearer token of an ApiClient.",
    auth=ApiTokenAuth(),
    urls_namespace="api-v1",
    docs_url="/docs/" if settings.DEBUG else None,
)

api.add_router("/jobs/", jobs_router)
api.add_router("/push/", push_router)
