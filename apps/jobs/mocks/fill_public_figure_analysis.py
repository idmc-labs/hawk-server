import typing

if typing.TYPE_CHECKING:
    from apps.jobs.fill_public_figure_analysis import FillPublicFigureAnalysisInput


def _number(value: float | None) -> str:
    return "unknown" if value is None else f"{value:,.0f}"


def compute(data: FillPublicFigureAnalysisInput) -> dict[str, typing.Any]:
    return {
        "public_figure_analysis_hawk": (
            f"{data.iso3} {data.year} {data.cause} {data.category}: {_number(data.current_aggregate)} "
            f"(previous {_number(data.previous_aggregate)}). "
            f"Sources: {', '.join(data.sources)} ({', '.join(data.source_types)}). "
            f"Hazards: {', '.join(data.hazard_types)}."
        ),
    }
