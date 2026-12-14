import typing

from django.contrib import admin

from .models import ApiClient

if typing.TYPE_CHECKING:
    from django.db.models import QuerySet
    from django.http import HttpRequest


@admin.register(ApiClient)
class ApiClientAdmin(admin.ModelAdmin[ApiClient]):
    """Lists and deactivates clients. `./manage.py create_api_client` creates them; the token never shows here."""

    list_display = ("name", "active", "created_at", "last_used_at")
    list_filter = ("active",)
    search_fields = ("name",)
    fields = ("name", "active", "created_at", "last_used_at")
    readonly_fields = ("name", "created_at", "last_used_at")
    actions = ("deactivate",)

    @typing.override
    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    @admin.action(description="Deactivate selected API clients")
    def deactivate(self, request: HttpRequest, queryset: QuerySet[ApiClient]) -> None:
        updated = queryset.update(active=False)
        self.message_user(request, f"{updated} API client(s) deactivated.")
