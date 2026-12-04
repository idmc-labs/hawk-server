"""Hand-off from accepted pushes to the queue workers."""


def nudge_drain() -> None:
    """Called after a push commits, to start draining the queue. A no-op until the drain task exists."""
