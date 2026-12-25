"""FIT encoding and upgrade-compatibility regressions."""
from __future__ import annotations

import hashlib
from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

from fit_tool import ConformanceLevel, FitFile
from fit_tool.data_message import DataMessage

from hammerhead_karoo_mcp.server import Service
from hammerhead_karoo_mcp.workouts import Workout, render_fit, render_zwo


def _messages(raw: bytes):
    fit = FitFile.from_bytes(raw)
    fit.validate(levels={ConformanceLevel.WIRE, ConformanceLevel.PROFILE}, raise_on_error=True)
    return [record.message for record in fit.records if isinstance(record.message, DataMessage)]


def _steps(raw: bytes):
    return [message for message in _messages(raw) if message.name == "workout_step"]


def test_hr_ranges_and_repeat_step_are_decoded_correctly():
    workout = Workout.model_validate({
        "name": "HR intervals",
        "steps": [
            {"type": "warmup", "duration_seconds": 300, "hr_low": 120, "hr_high": 140},
            {"type": "intervals", "repeats": 3, "on_seconds": 60, "off_seconds": 30, "on_hr_low": 160, "on_hr_high": 175, "off_hr_low": 120, "off_hr_high": 140},
            {"type": "cooldown", "duration_seconds": 300, "hr_low": 120, "hr_high": 140},
        ],
    })
    messages = _messages(render_fit(workout))
    summary = next(message for message in messages if message.name == "workout")
    steps = [message for message in messages if message.name == "workout_step"]
    assert summary.sport == 2
    assert summary.num_valid_steps == len(steps) == 5
    assert [step.duration_time for step in steps[:3]] == [300, 60, 30]
    assert steps[4].duration_time == 300
    assert [step.custom_target_heart_rate_low for step in steps[:3]] == [220, 260, 220]
    assert steps[4].custom_target_heart_rate_low == 220
    assert [step.custom_target_heart_rate_high for step in steps[:3]] == [240, 275, 240]
    assert steps[4].custom_target_heart_rate_high == 240
    assert steps[3].duration_type == 6
    assert steps[3].duration_step == 1
    assert steps[3].target_repeat_steps == 3


def test_existing_power_fraction_remains_relative_ftp():
    workout = Workout.model_validate({"name": "Power", "steps": [{"type": "steady", "duration_seconds": 60, "power": 0.85}]})
    [step] = _steps(render_fit(workout))
    assert step.target_type == 4
    assert (step.custom_target_power_low, step.custom_target_power_high) == (85, 85)


def test_descending_power_range_is_normalized_for_fit():
    workout = Workout.model_validate({"name": "Cooldown", "steps": [{"type": "cooldown", "duration_seconds": 60, "power_low": 0.7, "power_high": 0.4}]})
    [step] = _steps(render_fit(workout))
    assert (step.custom_target_power_low, step.custom_target_power_high) == (40, 70)


def test_incomplete_or_conflicting_targets_are_rejected():
    with pytest.raises(ValidationError, match="Power range"):
        Workout.model_validate({"name": "Bad", "steps": [{"type": "warmup", "duration_seconds": 60, "power_low": 0.5}]})
    with pytest.raises(ValidationError, match="exactly one"):
        Workout.model_validate({"name": "Bad", "steps": [{"type": "warmup", "duration_seconds": 60, "power_low": 0.5, "power_high": 0.8, "hr_low": 120, "hr_high": 140}]})


def test_free_ride_without_target_is_rejected_for_fit():
    workout = Workout.model_validate({"name": "Open", "steps": [{"type": "free_ride", "duration_seconds": 60}]})
    with pytest.raises(ValueError, match="Free ride requires a power or HR target"):
        render_fit(workout)


def test_distinct_workouts_have_distinct_stable_file_identity():
    first = Workout.model_validate({"name": "First", "steps": [{"type": "steady", "duration_seconds": 60, "power": 0.8}]})
    second = Workout.model_validate({"name": "Second", "steps": [{"type": "steady", "duration_seconds": 60, "power": 0.8}]})
    def identity(workout):
        message = next(message for message in _messages(render_fit(workout)) if message.name == "file_id")
        return message.type, message.manufacturer, message.product, message.serial_number, message.time_created
    assert identity(first) == identity(first)
    assert identity(first) != identity(second)


def test_fit_text_and_duration_limits_are_validated():
    with pytest.raises(ValueError, match="255 UTF-8 bytes"):
        render_fit(Workout.model_validate({"name": "é" * 200, "steps": [{"type": "steady", "duration_seconds": 60, "power": 0.8}]}))
    with pytest.raises(ValueError, match="255 UTF-8 bytes"):
        render_fit(Workout.model_validate({"name": "ok", "description": "x" * 255, "steps": [{"type": "steady", "duration_seconds": 60, "power": 0.8}]}))
    with pytest.raises(ValueError, match="uint32 millisecond"):
        render_fit(Workout.model_validate({"name": "ok", "steps": [{"type": "steady", "duration_seconds": 4294968, "power": 0.8}]}))


def test_render_fit_is_deterministic():
    workout = Workout.model_validate({"name": "Stable", "steps": [{"type": "steady", "duration_seconds": 60, "power": 0.8}]})
    assert render_fit(workout) == render_fit(workout)


def test_fit_step_and_repeat_limits_are_validated():
    too_many_steps = Workout.model_validate({"name": "Many", "steps": [{"type": "steady", "duration_seconds": 1, "power": 0.8}] * 65535})
    with pytest.raises(ValueError, match="step count"):
        render_fit(too_many_steps)
    too_many_repeats = Workout.model_validate({"name": "Repeats", "steps": [{"type": "intervals", "repeats": 4294967295, "on_seconds": 1, "off_seconds": 1, "on_power": 0.8, "off_power": 0.5}]})
    with pytest.raises(ValueError, match="repeat count"):
        render_fit(too_many_repeats)


@pytest.mark.asyncio
async def test_hr_only_create_does_not_call_legacy_zwo_renderer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import hammerhead_karoo_mcp.server as server_module

    def fail_if_called(workout):
        raise AssertionError("HR-only create invoked render_zwo")
    monkeypatch.setattr(server_module, "render_zwo", fail_if_called)
    workout = Workout.model_validate({"name": "HR", "steps": [{"type": "steady", "duration_seconds": 60, "hr_low": 140, "hr_high": 160}]})
    calls = []
    async def create_workout(self, content, planned_date):
        calls.append(content)
        return {"id": "hr-workout"}
    service = Service(api=type("API", (), {"create_workout": create_workout})(), oauth=None, receipts_path=tmp_path / "receipts.json")
    result = await service.create(workout, date(2027, 1, 2), True)
    assert result == {"id": "hr-workout"}
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_legacy_free_ride_receipt_replays_before_fit_rendering(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    import hammerhead_karoo_mcp.server as server_module

    workout = Workout.model_validate({"name": "Open", "steps": [{"type": "free_ride", "duration_seconds": 60}]})
    planned_date = date(2027, 1, 2)
    old_key = hashlib.sha256(planned_date.isoformat().encode() + b"\0" + render_zwo(workout)).hexdigest()
    receipts_path = tmp_path / "create-receipts.json"
    receipts_path.write_text('{"' + old_key + '": {"id": "existing-open-workout"}}')
    def fail_if_called(workout):
        raise AssertionError("FIT rendering was attempted before legacy receipt replay")
    monkeypatch.setattr(server_module, "render_fit", fail_if_called)
    service = Service(api=type("API", (), {})(), oauth=None, receipts_path=receipts_path)
    result = await service.create(workout, planned_date, True)
    assert result == {"id": "existing-open-workout", "idempotent_replay": True}


@pytest.mark.asyncio
async def test_hr_only_create_does_not_require_legacy_zwo_rendering(tmp_path: Path):
    workout = Workout.model_validate({"name": "HR", "steps": [{"type": "steady", "duration_seconds": 60, "hr_low": 140, "hr_high": 160}]})
    calls = []
    async def create_workout(self, content, planned_date):
        calls.append(content)
        return {"id": "hr-workout"}
    service = Service(api=type("API", (), {"create_workout": create_workout})(), oauth=None, receipts_path=tmp_path / "receipts.json")
    result = await service.create(workout, date(2027, 1, 2), True)
    assert result == {"id": "hr-workout"}
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_legacy_zwo_receipt_replays_after_fit_upgrade(tmp_path: Path):
    workout = Workout.model_validate({"name": "Tempo", "steps": [{"type": "steady", "duration_seconds": 60, "power": 0.8}]})
    planned_date = date(2027, 1, 2)
    old_key = hashlib.sha256(planned_date.isoformat().encode() + b"\0" + render_zwo(workout)).hexdigest()
    receipts_path = tmp_path / "create-receipts.json"
    receipts_path.write_text('{"' + old_key + '": {"id": "existing-workout"}}')
    calls = []
    async def create_workout(self, content, planned_date):
        calls.append(content)
        return {"id": "duplicate"}
    service = Service(api=type("API", (), {"create_workout": create_workout})(), oauth=None, receipts_path=receipts_path)
    result = await service.create(workout, planned_date, True)
    assert result == {"id": "existing-workout", "idempotent_replay": True}
    assert calls == []
