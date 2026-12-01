import typing

from django.contrib.auth.models import AbstractBaseUser, PermissionsMixin
from django.db import models
from django.utils import timezone

from .managers import UserManager


class User(AbstractBaseUser, PermissionsMixin):
    """Account that logs in with its email address; there is no username."""

    email = models.EmailField(unique=True)
    display_name = models.CharField(max_length=255, blank=True)
    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(default=False)
    date_joined = models.DateTimeField(default=timezone.now)

    USERNAME_FIELD = "email"
    EMAIL_FIELD = "email"
    REQUIRED_FIELDS: typing.ClassVar[list[str]] = []

    objects: typing.ClassVar[UserManager] = UserManager()  # pyright: ignore[reportIncompatibleVariableOverride]

    class Meta:
        ordering = ("email",)

    @typing.override
    def __str__(self) -> str:
        return self.display_name or self.email
