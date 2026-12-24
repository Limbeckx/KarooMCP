import xml.etree.ElementTree as ET

import pytest
from pydantic import ValidationError

from hammerhead_karoo_mcp.workouts import Workout, render_zwo


def test_render_zwo_supports_all_step_kinds_and_escapes_text():
    workout = Workout.model_validate({
        "name": 'Threshold & Tempo <A> "東京"',
        "description": "Use <control>\tfor a café ride\n🚴",
        "author": "Müller & O'Neil",
        "steps": [
            {"type": "warmup", "duration_seconds": 600, "power_low": 0.5, "power_high": 0.75},
            {"type": "steady", "duration_seconds": 300, "power": 0.9},
            {"type": "intervals", "repeats": 3, "on_seconds": 60, "off_seconds": 60, "on_power": 1.2, "off_power": 0.5},
            {"type": "free_ride", "duration_seconds": 120},
            {"type": "cooldown", "duration_seconds": 300, "power_low": 0.7, "power_high": 0.4},
        ],
    })
    xml = render_zwo(workout)
    assert xml.startswith(b"<?xml version='1.0' encoding='utf-8'?>")
    root = ET.fromstring(xml)
    for field in ("name", "description", "author"):
        assert root.findtext(field) == getattr(workout, field)
    tags = [element.tag for element in root.find("workout")]
    assert tags == ["Warmup", "SteadyState", "IntervalsT", "FreeRide", "Cooldown"]
    intervals = root.find("workout/IntervalsT")
    assert intervals.attrib == {"Repeat": "3", "OnDuration": "60", "OffDuration": "60", "OnPower": "1.2", "OffPower": "0.5"}


def test_workout_rejects_empty_steps():
    with pytest.raises(ValidationError):
        Workout(name="empty", steps=[])


@pytest.mark.parametrize("field", ["name", "description", "author"])
@pytest.mark.parametrize("codepoint", [0x00, 0x0B, 0x1F, 0xD800, 0xDFFF, 0xFFFE, 0xFFFF], ids=lambda n: f"U+{n:04X}")
def test_workout_rejects_characters_disallowed_by_xml_1_0(field, codepoint):
    payload = {
        "name": "Tempo",
        "steps": [{"type": "free_ride", "duration_seconds": 60}],
    }
    payload[field] = f"Tempo{chr(codepoint)}Ride"

    # Pydantic can reject unpaired surrogates before our XML validator runs.
    with pytest.raises(ValidationError, match=r"XML 1\.0|valid string") as exc:
        Workout.model_validate(payload)

    assert exc.value.errors()[0]["loc"] == (field,)


@pytest.mark.parametrize("value", [True, 60.0, 60.5, "60", 0, -1])
@pytest.mark.parametrize(
    ("kind", "field", "other_fields"),
    [
        ("warmup", "duration_seconds", {"power_low": 0.5, "power_high": 0.8}),
        ("steady", "duration_seconds", {"power": 0.8}),
        ("cooldown", "duration_seconds", {"power_low": 0.5, "power_high": 0.8}),
        ("free_ride", "duration_seconds", {}),
        ("intervals", "repeats", {"on_seconds": 60, "off_seconds": 30, "on_power": 1.1, "off_power": 0.5}),
        ("intervals", "on_seconds", {"repeats": 3, "off_seconds": 30, "on_power": 1.1, "off_power": 0.5}),
        ("intervals", "off_seconds", {"repeats": 3, "on_seconds": 60, "on_power": 1.1, "off_power": 0.5}),
    ],
)
def test_workout_requires_strictly_positive_integers(kind, field, other_fields, value):
    with pytest.raises(ValidationError) as exc:
        Workout.model_validate({"name": "Tempo", "steps": [{"type": kind, field: value, **other_fields}]})

    assert exc.value.errors()[0]["loc"] == ("steps", 0, kind, field)
