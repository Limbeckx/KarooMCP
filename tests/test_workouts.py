import xml.etree.ElementTree as ET

import pytest
from pydantic import ValidationError

from hammerhead_karoo_mcp.workouts import Workout, render_zwo


def test_render_zwo_supports_all_step_kinds_and_escapes_text():
    workout = Workout.model_validate({
        "name": "Threshold & Tempo <A>",
        "description": "Use <control>",
        "steps": [
            {"type": "warmup", "duration_seconds": 600, "power_low": 0.5, "power_high": 0.75},
            {"type": "steady", "duration_seconds": 300, "power": 0.9},
            {"type": "intervals", "repeats": 3, "on_seconds": 60, "off_seconds": 60, "on_power": 1.2, "off_power": 0.5},
            {"type": "free_ride", "duration_seconds": 120},
            {"type": "cooldown", "duration_seconds": 300, "power_low": 0.7, "power_high": 0.4},
        ],
    })
    root = ET.fromstring(render_zwo(workout))
    assert root.findtext("name") == "Threshold & Tempo <A>"
    tags = [element.tag for element in root.find("workout")]
    assert tags == ["Warmup", "SteadyState", "IntervalsT", "FreeRide", "Cooldown"]
    intervals = root.find("workout/IntervalsT")
    assert intervals.attrib == {"Repeat": "3", "OnDuration": "60", "OffDuration": "60", "OnPower": "1.2", "OffPower": "0.5"}


def test_workout_rejects_empty_steps():
    with pytest.raises(ValidationError):
        Workout(name="empty", steps=[])
