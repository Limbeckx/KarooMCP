"""GitHub issue #26: exact absolute-HR FIT acceptance regression."""
from __future__ import annotations

from fit_tool import ConformanceLevel, FitFile
from fit_tool.data_message import DataMessage

from hammerhead_karoo_mcp.workouts import Workout, render_fit


def test_issue26_absolute_hr_range_uses_raw_bpm_plus_100_on_every_step():
    workout = Workout.model_validate({
        "name": "easy-60-min-hr154",
        "steps": [
            {"type": "warmup", "duration_seconds": 300, "hr_low": 100, "hr_high": 154},
            {"type": "steady", "duration_seconds": 3000, "hr_low": 100, "hr_high": 154},
            {"type": "cooldown", "duration_seconds": 300, "hr_low": 100, "hr_high": 154},
        ],
    })

    fit = FitFile.from_bytes(render_fit(workout))
    fit.validate(levels={ConformanceLevel.WIRE, ConformanceLevel.PROFILE}, raise_on_error=True)
    messages = [record.message for record in fit.records if isinstance(record.message, DataMessage)]
    summary = next(message for message in messages if message.name == "workout")
    steps = [message for message in messages if message.name == "workout_step"]

    assert summary.sport == 2  # cycling
    assert summary.num_valid_steps == len(steps) == 3
    assert [step.duration_time for step in steps] == [300, 3000, 300]
    assert sum(step.duration_time for step in steps) == 3600
    for step in steps:
        assert step.target_type == 1  # HEART_RATE
        assert step.target_hr_zone == 0  # custom range, not a named HR zone
        assert step.custom_target_heart_rate_low == 200  # 100 bpm + 100
        assert step.custom_target_heart_rate_high == 254  # 154 bpm + 100
        assert step.get_field(4).encoded_values == [0]
        assert step.get_field(5).encoded_values == [200]
        assert step.get_field(6).encoded_values == [254]
