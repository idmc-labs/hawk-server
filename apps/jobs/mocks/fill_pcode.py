import typing

if typing.TYPE_CHECKING:
    from apps.jobs.fill_pcode import FillPcodeInput


def compute(data: FillPcodeInput) -> dict[str, typing.Any]:
    level = (int(abs(data.lat)) + int(abs(data.lon))) % 6
    return {
        "pcode": f"MOCK-{data.country_code.upper()}-ADM{level}-{data.lat:.4f},{data.lon:.4f}",
        "pcode_source": "hawk-mock",
        "pcode_accuracy": f"ADM{level}",
    }
