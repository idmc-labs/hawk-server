import typing

if typing.TYPE_CHECKING:
    import logging

    from main.sentry import SentryTag


def log_render_extra_context(record: logging.LogRecord) -> bool:
    """Logging filter callback: set the record attributes the console format reads.

    `_context`: ` - EXTRA:{...}` for a record logged with `extra=log_extra({...})`, else empty.
    `_thread_name`: `M` for the main thread, else the thread name.
    Sentry leaves attributes that start with `_` out of event extras, and `record.context` stays a dict.
    """
    context = getattr(record, "context", None)
    record.__dict__.update(
        _context=f" - EXTRA:{context!s}" if context else "",
        _thread_name="M" if record.threadName == "MainThread" else record.threadName or "",
    )
    return True


def log_extra(
    extra: dict[str, typing.Any],
    sentry_tags: dict[SentryTag, str | int] | None = None,
) -> dict[str, typing.Any]:
    """Build the `extra` argument of a logger call.

    `extra` shows at the end of the console line and as the `context` extra of a Sentry event.
    `sentry_tags` become tags of the Sentry event (`logger.error()` and above).
    """
    result: dict[str, typing.Any] = {"context": extra}
    if sentry_tags:
        result["tags"] = sentry_tags
    return result
