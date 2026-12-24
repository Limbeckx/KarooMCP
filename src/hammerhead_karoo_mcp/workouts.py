"""Structured workout schema and ZWO rendering."""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import Annotated, Literal

from pydantic import BaseModel, Field, field_validator

Power = Annotated[float, Field(ge=0, le=3)]
StrictPositiveInt = Annotated[int, Field(gt=0, strict=True)]
# The complement of XML 1.0's Char production; ElementTree does not check it.
_INVALID_XML_CHAR = re.compile(r"[^\x09\x0A\x0D\x20-\uD7FF\uE000-\uFFFD\U00010000-\U0010FFFF]")


class Warmup(BaseModel):
    type: Literal["warmup"]
    duration_seconds: StrictPositiveInt
    power_low: Power
    power_high: Power


class Steady(BaseModel):
    type: Literal["steady"]
    duration_seconds: StrictPositiveInt
    power: Power


class Intervals(BaseModel):
    type: Literal["intervals"]
    repeats: StrictPositiveInt
    on_seconds: StrictPositiveInt
    off_seconds: StrictPositiveInt
    on_power: Power
    off_power: Power


class Cooldown(BaseModel):
    type: Literal["cooldown"]
    duration_seconds: StrictPositiveInt
    power_low: Power
    power_high: Power


class FreeRide(BaseModel):
    type: Literal["free_ride"]
    duration_seconds: StrictPositiveInt


Step = Annotated[Warmup | Steady | Intervals | Cooldown | FreeRide, Field(discriminator="type")]


class Workout(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = ""
    author: str = "Hammerhead Karoo MCP"
    steps: list[Step] = Field(min_length=1)

    @field_validator("name", "description", "author")
    @classmethod
    def _xml_text(cls, value: str) -> str:
        if _INVALID_XML_CHAR.search(value):
            raise ValueError("Workout text contains characters not allowed in XML 1.0")
        return value


def _number(value: float | int) -> str:
    return f"{value:g}"


def render_zwo(workout: Workout) -> bytes:
    root = ET.Element("workout_file")
    ET.SubElement(root, "author").text = workout.author
    ET.SubElement(root, "name").text = workout.name
    ET.SubElement(root, "description").text = workout.description
    ET.SubElement(root, "sportType").text = "bike"
    body = ET.SubElement(root, "workout")
    for step in workout.steps:
        if isinstance(step, Warmup):
            ET.SubElement(body, "Warmup", Duration=str(step.duration_seconds), PowerLow=_number(step.power_low), PowerHigh=_number(step.power_high))
        elif isinstance(step, Steady):
            ET.SubElement(body, "SteadyState", Duration=str(step.duration_seconds), Power=_number(step.power))
        elif isinstance(step, Intervals):
            ET.SubElement(body, "IntervalsT", Repeat=str(step.repeats), OnDuration=str(step.on_seconds), OffDuration=str(step.off_seconds), OnPower=_number(step.on_power), OffPower=_number(step.off_power))
        elif isinstance(step, FreeRide):
            ET.SubElement(body, "FreeRide", Duration=str(step.duration_seconds), FlatRoad="1")
        elif isinstance(step, Cooldown):
            ET.SubElement(body, "Cooldown", Duration=str(step.duration_seconds), PowerLow=_number(step.power_low), PowerHigh=_number(step.power_high))
    ET.indent(root)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)
