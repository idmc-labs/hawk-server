import typing

from django.conf import settings
from django.db import models


class Note(models.Model):
    """A text note owned by one user, with an optional file attachment."""

    title = models.CharField(max_length=255)
    body = models.TextField(blank=True)
    attachment = models.FileField(upload_to="notes/attachments/", blank=True)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notes")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ("-created_at",)

    @typing.override
    def __str__(self) -> str:
        return self.title
