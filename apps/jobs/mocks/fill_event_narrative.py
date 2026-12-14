import typing

if typing.TYPE_CHECKING:
    from apps.jobs.fill_event_narrative import FillEventNarrativeInput


def compute(data: FillEventNarrativeInput) -> dict[str, typing.Any]:
    countries = ", ".join(data.countries)
    period = f"{data.start_date.isoformat()} to {data.end_date.isoformat()}"
    return {"event_narrative_hawk": f"{data.name}: {data.cause} event in {countries} from {period}."}
