"""FIT workout encoding with decoded step verification."""
from __future__ import annotations

from fit_tool import ConformanceLevel, FitFile
from fit_tool.data_message import DataMessage

from hammerhead_karoo_mcp.workouts import Workout, render_fit


def test_render_fit_encodes_hr_ranges_and_repeat_step():
    workout = Workout.model_validate({
        "name": "HR intervals",
        "description": "Test workout",
        "steps": [
            {"type": "warmup", "duration_seconds": 300, "hr_low": 120, "hr_high": 140},
            {"type": "steady", "duration_seconds": 600, "hr_low": 140, "hr_high": 160},
            {"type": "intervals", "repeats": 3, "on_seconds": 60, "off_seconds": 30, "on_hr_low": 160, "on_hr_high": 175, "off_hr_low": 120, "off_hr_high": 140},
            {"type": "cooldown", "duration_seconds": 300, "hr_low": 120, "hr_high": 140},
        ],
    })

    fit = FitFile.from_bytes(render_fit(workout))
    fit.validate(levels={ConformanceLevel.WIRE, ConformanceLevel.PROFILE}, raise_on_error=True)
    messages = [record.message for record in fit.records if isinstance(record.message, DataMessage)]
    summary = next(message for message in messages if message.name == "workout")
    assert summary.sport == 2
    assert summary.workout_name == "HR intervals"
    assert summary.workout_description == "Test workout"
    assert summary.num_valid_steps == 6
    steps = [message for message in messages if message.name == "workout_step"]
    assert [step.message_index for step in steps] == [0, 1, 2, 3, 4, 5]
    assert [step.duration_time for step in steps[:4]] == [300, 600, 60, 30]
    assert [step.custom_target_heart_rate_low for step in steps[:4]] == [220, 240, 260, 220]
    assert [step.custom_target_heart_rate_high for step in steps[:4]] == [240, 260, 275, 240]
    assert steps[4].duration_type == 6
    assert steps[4].duration_step == 2
    assert steps[4].target_repeat_steps == 3
    assert steps[5].duration_time == 300


def test_render_fit_supports_existing_power_steps():
    workout = Workout.model_validate({
        "name": "Power ride",
        "steps": [{"type": "steady", "duration_seconds": 600, "power": 0.85}],
    })
    fit = FitFile.from_bytes(render_fit(workout))
    fit.validate(levels={ConformanceLevel.WIRE, ConformanceLevel.PROFILE}, raise_on_error=True)
    step = next(record.message for record in fit.records if isinstance(record.message, DataMessage) and record.message.name == "workout_step")
    assert step.target_type == 4
    assert step.custom_target_power_low == 85
    assert step.custom_target_power_high == 85
