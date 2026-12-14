import dataclasses
import time

import pytest
from django.test import override_settings
from pydantic import ValidationError

from apps.jobs.base import EntityType, Err, Item, JobQueue, Ok
from apps.jobs.fill_event_narrative import FillEventNarrativeInput
from apps.jobs.fill_pcode import FillPcodeInput, FillPcodeOutput, FillPcodePreconditions
from apps.jobs.fill_public_figure_analysis import FillPublicFigureAnalysisInput
from apps.jobs.registry import JOBS, get_job


def test_registered_jobs() -> None:
    assert [
        (
            job.name,
            job.trigger_action,
            job.entity_type,
            job.allowed_queues,
            job.default_queue,
            job.push_max_entities,
            job.batch_size,
            job.concurrency,
        )
        for job in JOBS
    ] == [
        ("fill_pcode", "fill_pcode", EntityType.FIGURE_LOCATION, (JobQueue.BACKGROUND,), JobQueue.BACKGROUND, 1000, 200, 2),
        (
            "fill_event_narrative",
            "fill_event_narrative",
            EntityType.EVENT,
            (JobQueue.BACKGROUND,),
            JobQueue.BACKGROUND,
            100,
            10,
            1,
        ),
        (
            "fill_public_figure_analysis",
            "fill_public_figure_analysis",
            EntityType.REPORT,
            (JobQueue.PRIORITY,),
            JobQueue.PRIORITY,
            100,
            10,
            1,
        ),
    ]
    assert get_job("fill_pcode") is JOBS[0]
    with pytest.raises(KeyError):
        get_job("fill_nothing")


def test_entity_type_lock_codes_are_unique_small_ints() -> None:
    codes = [entity_type.lock_code for entity_type in EntityType]
    assert len(set(codes)) == len(codes)
    assert all(0 < code < 2**15 for code in codes)


def test_job_definition_is_validated() -> None:
    job = get_job("fill_pcode")
    with pytest.raises(ValueError, match="cache_key_fields"):
        dataclasses.replace(job, cache_key_fields=("lat", "altitude"))
    with pytest.raises(ValueError, match="default_queue"):
        dataclasses.replace(job, default_queue=JobQueue.PRIORITY)
    with pytest.raises(ValueError, match="name"):
        dataclasses.replace(job, name="fill-pcode")


def test_fill_pcode_mock_output() -> None:
    job = get_job("fill_pcode")
    [result] = job.run([Item(entity_id=7, input=FillPcodeInput(lat=27.7, lon=85.3, country_code="NPL"))])
    assert result == Ok(
        FillPcodeOutput(pcode="MOCK-NPL-ADM4-27.7000,85.3000", pcode_source="hawk-mock", pcode_accuracy="ADM4")
    )


def test_fill_pcode_models_reject_bad_payloads() -> None:
    with pytest.raises(ValidationError):
        FillPcodeInput(lat=91, lon=0, country_code="NPL")
    with pytest.raises(ValidationError):
        FillPcodeInput.model_validate({"lat": 1, "lon": 1, "country_code": "NPL", "extra": 1})
    with pytest.raises(ValidationError):
        FillPcodePreconditions.model_validate({})


def test_fill_event_narrative_mock_output() -> None:
    job = get_job("fill_event_narrative")
    item = Item(
        entity_id=3,
        input=FillEventNarrativeInput.model_validate(
            {
                "name": "Koshi floods",
                "start_date": "2024-07-01",
                "end_date": "2024-07-20",
                "countries": ["NPL", "IND"],
                "cause": "disaster",
            },
        ),
    )
    [result] = job.run([item])
    assert isinstance(result, Ok)
    assert result.output.model_dump() == {
        "event_narrative_hawk": "Koshi floods: disaster event in NPL, IND from 2024-07-01 to 2024-07-20.",
    }


def test_fill_public_figure_analysis_mock_output() -> None:
    job = get_job("fill_public_figure_analysis")
    item = Item(
        entity_id=11,
        input=FillPublicFigureAnalysisInput.model_validate(
            {
                "iso3": "NPL",
                "year": 2024,
                "cause": "disaster",
                "category": "IDPs",
                "sources": ["OCHA", "IOM"],
                "source_types": ["UN"],
                "hazard_types": ["Flood"],
                "units": ["Person"],
                "household_size_used": False,
                "previous_aggregate": 1000,
                "current_aggregate": 1500,
            },
        ),
    )
    [result] = job.run([item])
    assert isinstance(result, Ok)
    assert result.output.model_dump() == {
        "public_figure_analysis_hawk": (
            "NPL 2024 disaster IDPs: 1,500 (previous 1,000). Sources: OCHA, IOM (UN). Hazards: Flood."
        ),
    }


@override_settings(HAWK_MOCK_FAILURE_RATE=1.0)
def test_mock_failure_rate_one_fails_every_entity() -> None:
    job = get_job("fill_pcode")
    results = job.run([Item(entity_id=i, input=FillPcodeInput(lat=1, lon=1, country_code="NPL")) for i in range(5)])
    assert results == [Err("mock failure (HAWK_MOCK_FAILURE_RATE=1.0)")] * 5


@override_settings(HAWK_MOCK_FAILURE_RATE=0.5)
def test_mock_failures_are_deterministic_by_entity_id() -> None:
    job = get_job("fill_pcode")
    batch = [Item(entity_id=i, input=FillPcodeInput(lat=1, lon=1, country_code="NPL")) for i in range(20)]
    failed = [item.entity_id for item, result in zip(batch, job.run(batch), strict=True) if isinstance(result, Err)]
    assert 0 < len(failed) < 20
    again = [item.entity_id for item, result in zip(batch, job.run(batch), strict=True) if isinstance(result, Err)]
    assert failed == again


@override_settings(HAWK_MOCK_DELAY_SECONDS=0.02)
def test_mock_delay_per_entity() -> None:
    job = get_job("fill_pcode")
    start = time.monotonic()
    job.run([Item(entity_id=i, input=FillPcodeInput(lat=1, lon=1, country_code="NPL")) for i in range(3)])
    assert time.monotonic() - start >= 0.06
