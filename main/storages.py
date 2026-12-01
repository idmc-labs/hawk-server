import functools
import typing

from storages.backends import s3


class S3Storage(s3.S3Storage):
    """django-storages `S3Storage` with one extra option, `public_endpoint_url`.

    The app reads and writes through `endpoint_url`. When `public_endpoint_url` is set,
    `url()` builds and signs file URLs against it instead, so a browser can open them.
    Local example: the app reaches SeaweedFS at `http://s3:8333` inside the compose
    network, while the browser reaches it at `http://localhost:8333`. SigV4 signs the
    host, so a URL signed for one host is rejected on the other.
    """

    # Set by django-storages from OPTIONS; declared for type checkers.
    bucket_name: str  # pyright: ignore[reportUninitializedInstanceVariable]
    endpoint_url: str | None  # pyright: ignore[reportUninitializedInstanceVariable]
    custom_domain: str | None  # pyright: ignore[reportUninitializedInstanceVariable]

    def __init__(self, **settings: typing.Any) -> None:
        self.public_endpoint_url: str | None = settings.pop("public_endpoint_url", None)
        super().__init__(**settings)
        self._public_settings = {**settings, "endpoint_url": self.public_endpoint_url}

    @functools.cached_property
    def _public_storage(self) -> s3.S3Storage:
        return s3.S3Storage(**self._public_settings)

    @typing.override
    def url(
        self,
        name: str,
        parameters: dict[str, typing.Any] | None = None,
        expire: int | None = None,
        http_method: str | None = None,
    ) -> str:
        if self.public_endpoint_url and not self.custom_domain:
            return self._public_storage.url(name, parameters, expire, http_method)
        return super().url(name, parameters, expire, http_method)
