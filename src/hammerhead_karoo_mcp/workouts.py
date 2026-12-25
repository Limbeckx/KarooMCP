"""Structured workout schema, FIT rendering, and deprecated ZWO compatibility."""
from __future__ import annotations

import hashlib
import re
import warnings
import xml.etree.ElementTree as ET
from typing import Annotated, Literal

from pydantic import BaseModel, Field, field_validator

from fit_tool import ConformanceLevel, FitFile, FitFileBuilder
from fit_tool.data_message import DataMessage
from fit_tool.profile.messages.file_id_message import FileIdMessage
from fit_tool.profile.messages.workout_message import WorkoutMessage
from fit_tool.profile.messages.workout_step_message import WorkoutStepMessage
from fit_tool.profile.profile_type import FileType, Intensity, Manufacturer, Sport, WorkoutStepDuration, WorkoutStepTarget

Power = Annotated[float, Field(ge=0, le=3)]
HeartRate = Annotated[int, Field(ge=30, le=220, strict=True)]
StrictPositiveInt = Annotated[int, Field(gt=0, strict=True)]
_INVALID_XML_CHAR = re.compile(r"[^\x09\x0A\x0D\x20-\uD7FF\uE000-\uFFFD\U00010000-\U0010FFFF]")
_MAX_FIT_DURATION_SECONDS = 4_294_967
_MAX_FIT_STEP_MESSAGES = 65_534
_MAX_FIT_REPEAT_COUNT = 4_294_967_294


class Warmup(BaseModel):
    type: Literal["warmup"]
    duration_seconds: StrictPositiveInt
    power_low: Power | None = None
    power_high: Power | None = None
    hr_low: HeartRate | None = None
    hr_high: HeartRate | None = None


class Steady(BaseModel):
    type: Literal["steady"]
    duration_seconds: StrictPositiveInt
    power: Power | None = None
    hr_low: HeartRate | None = None
    hr_high: HeartRate | None = None


class Intervals(BaseModel):
    type: Literal["intervals"]
    repeats: StrictPositiveInt
    on_seconds: StrictPositiveInt
    off_seconds: StrictPositiveInt
    on_power: Power | None = None
    off_power: Power | None = None
    on_hr_low: HeartRate | None = None
    on_hr_high: HeartRate | None = None
    off_hr_low: HeartRate | None = None
    off_hr_high: HeartRate | None = None


class Cooldown(BaseModel):
    type: Literal["cooldown"]
    duration_seconds: StrictPositiveInt
    power_low: Power | None = None
    power_high: Power | None = None
    hr_low: HeartRate | None = None
    hr_high: HeartRate | None = None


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

    @field_validator("steps")
    @classmethod
    def _targets(cls, steps: list[Step]) -> list[Step]:
        for step in steps:
            if isinstance(step, Intervals):
                for prefix in ("on", "off"):
                    low = getattr(step, f"{prefix}_hr_low")
                    high = getattr(step, f"{prefix}_hr_high")
                    _check_hr_range(low, high, f"{prefix} HR range")
                    power = getattr(step, f"{prefix}_power")
                    if (power is None) == (low is None):
                        raise ValueError(f"{prefix} interval requires exactly one power or HR target")
            elif not isinstance(step, FreeRide):
                low = getattr(step, "hr_low", None)
                high = getattr(step, "hr_high", None)
                _check_hr_range(low, high, "HR range")
                power_low = getattr(step, "power_low", None)
                power_high = getattr(step, "power_high", None)
                power = getattr(step, "power", None)
                if isinstance(step, (Warmup, Cooldown)):
                    if (power_low is None) != (power_high is None):
                        raise ValueError("Power range requires both low and high values")
                    has_power = power_low is not None
                else:
                    has_power = power is not None
                if has_power == (low is not None):
                    raise ValueError("Step requires exactly one power or HR target")
        return steps


def _check_hr_range(low: int | None, high: int | None, label: str) -> None:
    if (low is None) != (high is None):
        raise ValueError(f"{label} requires both low and high values")
    if low is not None and low > high:
        raise ValueError(f"{label} must have low <= high")


def _power_range(low: float | None, high: float | None, single: float | None = None) -> tuple[int, int]:
    if single is not None:
        low = high = single
    if low is None or high is None:
        raise ValueError("Power target is incomplete")
    # Existing MCP values are FTP fractions; FIT relative power is percent FTP.
    # ZWO cooldown ramps may descend, so normalize to FIT lower/upper bounds.
    return round(min(low, high) * 100), round(max(low, high) * 100)


def _hr_range(low: int | None, high: int | None) -> tuple[int, int]:
    if low is None or high is None:
        raise ValueError("HR target is incomplete")
    # Garmin FIT absolute HR values are bpm + 100; <=100 means percent max HR.
    return low + 100, high + 100


def _number(value: float | int) -> str:
    return f"{value:g}"


def _check_fit_input(workout: Workout) -> None:
    for value in (workout.name, workout.description, workout.author):
        if len(value.encode("utf-8")) + 1 > 255:
            raise ValueError("FIT workout text must be at most 255 UTF-8 bytes including the null terminator")
    for step in workout.steps:
        if isinstance(step, Intervals) and step.repeats > _MAX_FIT_REPEAT_COUNT:
            raise ValueError("FIT repeat count exceeds the supported uint32 range")
        durations = [step.on_seconds, step.off_seconds] if isinstance(step, Intervals) else [step.duration_seconds]
        if any(duration > _MAX_FIT_DURATION_SECONDS for duration in durations):
            raise ValueError("FIT duration exceeds the uint32 millisecond range")


def _step_message(index: int, duration_seconds: int, target: str, low: int, high: int, intensity: Intensity, name: str) -> WorkoutStepMessage:
    message = WorkoutStepMessage()
    message.message_index = index
    message.workout_step_name = name
    message.duration_type = WorkoutStepDuration.TIME
    message.target_type = getattr(WorkoutStepTarget, target)
    message.duration_time = float(duration_seconds)
    message.target_value = 0
    if target == "HEART_RATE":
        message.custom_target_heart_rate_low = low
        message.custom_target_heart_rate_high = high
    elif target == "POWER":
        message.custom_target_power_low = low
        message.custom_target_power_high = high
    message.intensity = intensity
    return message


def _repeat_message(index: int, start: int, repeats: int) -> WorkoutStepMessage:
    message = WorkoutStepMessage()
    message.message_index = index
    message.duration_type = WorkoutStepDuration.REPEAT_UNTIL_STEPS_CMPLT
    message.duration_step = start
    message.target_type = WorkoutStepTarget.OPEN
    message.target_repeat_steps = repeats
    return message


def _descriptors(workout: Workout) -> list[dict]:
    descriptors: list[dict] = []
    for step in workout.steps:
        if isinstance(step, Intervals):
            start = len(descriptors)
            for kind, duration, power, hr_low, hr_high, intensity, name in (
                ("on", step.on_seconds, step.on_power, step.on_hr_low, step.on_hr_high, Intensity.INTERVAL, "On interval"),
                ("off", step.off_seconds, step.off_power, step.off_hr_low, step.off_hr_high, Intensity.RECOVERY, "Off interval"),
            ):
                if hr_low is not None:
                    low, high = _hr_range(hr_low, hr_high)
                    target = "HEART_RATE"
                else:
                    low, high = _power_range(power, power)
                    target = "POWER"
                descriptors.append({"duration": duration, "target": target, "low": low, "high": high, "intensity": intensity, "name": name})
            descriptors.append({"repeat": True, "start": start, "repeats": step.repeats})
            continue
        if isinstance(step, FreeRide):
            # Hammerhead ignores open FIT steps without a target.
            raise ValueError("Free ride requires a power or HR target for FIT")
        if isinstance(step, Warmup):
            intensity, name = Intensity.WARMUP, "Warm up"
        elif isinstance(step, Steady):
            intensity, name = Intensity.ACTIVE, "Steady"
        else:
            intensity, name = Intensity.COOLDOWN, "Cool down"
        if step.hr_low is not None:
            low, high = _hr_range(step.hr_low, step.hr_high)
            target = "HEART_RATE"
        else:
            power = getattr(step, "power", None)
            low, high = _power_range(getattr(step, "power_low", None), getattr(step, "power_high", None), power)
            target = "POWER"
        descriptors.append({"duration": step.duration_seconds, "target": target, "low": low, "high": high, "intensity": intensity, "name": name})
    return descriptors


def _stable_identity(workout: Workout) -> tuple[int, int]:
    digest = hashlib.sha256(workout.model_dump_json().encode()).digest()
    serial = int.from_bytes(digest[:4], "big")
    if serial in (0, 0xFFFFFFFF):
        serial = 1
    # FIT timestamps are milliseconds since Unix epoch. Keep a valid, stable value.
    created = 1_700_000_000_000 + int.from_bytes(digest[4:8], "big") % 1_000_000_000
    return serial, created


def render_fit(workout: Workout) -> bytes:
    """Build a deterministic cycling FIT workout and verify decoded contents."""
    _check_fit_input(workout)
    descriptors = _descriptors(workout)
    if len(descriptors) > _MAX_FIT_STEP_MESSAGES:
        raise ValueError("FIT workout step count exceeds the supported uint16 range")
    builder = FitFileBuilder(auto_define=True, strict=False)
    file_id = FileIdMessage()
    file_id.type = FileType.WORKOUT
    file_id.manufacturer = Manufacturer.DEVELOPMENT
    file_id.product = 0
    file_id.serial_number, file_id.time_created = _stable_identity(workout)
    builder.add(file_id)
    summary = WorkoutMessage()
    summary.sport = Sport.CYCLING
    # Garmin counts every workout_step message, including repeat markers.
    summary.num_valid_steps = len(descriptors)
    summary.workout_name = workout.name
    summary.workout_description = workout.description
    builder.add(summary)
    for index, item in enumerate(descriptors):
        if item.get("repeat"):
            builder.add(_repeat_message(index, item["start"], item["repeats"]))
        else:
            builder.add(_step_message(index, item["duration"], item["target"], item["low"], item["high"], item["intensity"], item["name"]))
    raw = builder.build_bytes()
    _verify_fit(raw, workout, descriptors)
    return raw


def _verify_fit(raw: bytes, workout: Workout, descriptors: list[dict]) -> None:
    fit = FitFile.from_bytes(raw)
    # fit-tool's FILE_TYPE validator excludes repeat markers from num_valid_steps;
    # Garmin includes them, so validate wire/profile plus explicit Garmin invariants.
    fit.validate(levels={ConformanceLevel.WIRE, ConformanceLevel.PROFILE}, raise_on_error=True)
    messages = [record.message for record in fit.records if isinstance(record.message, DataMessage)]
    file_ids = [message for message in messages if message.name == "file_id"]
    summaries = [message for message in messages if message.name == "workout"]
    steps = [message for message in messages if message.name == "workout_step"]
    if len(file_ids) != 1 or file_ids[0].type != FileType.WORKOUT.value:
        raise ValueError("FIT file ID is not a workout")
    if len(summaries) != 1 or summaries[0].sport != Sport.CYCLING.value:
        raise ValueError("FIT sport or workout summary changed during encoding")
    if (summaries[0].workout_name or "") != workout.name or (summaries[0].workout_description or "") != workout.description:
        raise ValueError("FIT workout text changed during encoding")
    if summaries[0].num_valid_steps != len(descriptors) or len(steps) != len(descriptors):
        raise ValueError("FIT step count changed during encoding")
    if [message.message_index for message in steps] != list(range(len(descriptors))):
        raise ValueError("FIT step indexes are not contiguous and unique")
    for message, item in zip(steps, descriptors):
        if item.get("repeat"):
            if message.duration_type != WorkoutStepDuration.REPEAT_UNTIL_STEPS_CMPLT.value or message.duration_step != item["start"] or message.target_repeat_steps != item["repeats"]:
                raise ValueError("FIT repeat step changed during encoding")
            continue
        if message.duration_type != WorkoutStepDuration.TIME.value or message.duration_time != item["duration"]:
            raise ValueError("FIT duration changed during encoding")
        if message.target_type != getattr(WorkoutStepTarget, item["target"]).value:
            raise ValueError("FIT target type changed during encoding")
        if item["target"] == "HEART_RATE":
            actual = (message.custom_target_heart_rate_low, message.custom_target_heart_rate_high)
        elif item["target"] == "POWER":
            actual = (message.custom_target_power_low, message.custom_target_power_high)
        else:
            actual = (message.target_value, message.target_value)
        if actual != (item["low"], item["high"]):
            raise ValueError("FIT target changed during encoding")


def render_zwo(workout: Workout) -> bytes:
    """Deprecated compatibility helper; new create/update calls use render_fit."""
    warnings.warn("render_zwo is deprecated; use render_fit", DeprecationWarning, stacklevel=2)
    if any(
        (isinstance(step, Intervals) and any(value is not None for value in (step.on_hr_low, step.on_hr_high, step.off_hr_low, step.off_hr_high)))
        or (not isinstance(step, Intervals) and getattr(step, "hr_low", None) is not None)
        for step in workout.steps
    ):
        raise ValueError("ZWO does not support HR-only targets; use render_fit")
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
