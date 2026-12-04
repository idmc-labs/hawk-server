"""Write-back of ready results to Helix."""


def on_priority_ready(run_entity_ids: list[int]) -> None:
    """Called after priority RunEntity rows (`run_entity_ids`, primary keys) become `ready` and commit.

    A no-op until the priority write-back exists.
    """
