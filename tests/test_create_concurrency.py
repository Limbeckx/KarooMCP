import asyncio
from datetime import date
from pathlib import Path

import pytest

from hammerhead_karoo_mcp.server import Service
from hammerhead_karoo_mcp.workouts import Workout


@pytest.mark.parametrize("second_name", ["Tempo", "Endurance"], ids=["same-workout", "different-workout"])
async def test_overlapping_creates_preserve_idempotency(tmp_path: Path, second_name: str):
    first_request = asyncio.Event()
    second_create = asyncio.Event()
    release_first = asyncio.Event()
    uploads: list[bytes] = []

    class DelayedAPI:
        async def create_workout(self, content: bytes, planned_date: date) -> dict:
            uploads.append(content)
            number = len(uploads)
            if number == 1:
                first_request.set()
                await release_first.wait()
            return {"id": f"created-{number}"}

    def workout(name: str) -> Workout:
        return Workout.model_validate({"name": name, "steps": [{"type": "steady", "duration_seconds": 300, "power": 0.8}]})

    api = DelayedAPI()
    receipts = tmp_path / "receipts.json"
    service = Service(api=api, oauth=None, receipts_path=receipts)
    planned_date = date(2027, 1, 2)

    async def create_second() -> dict:
        second_create.set()
        return await service.create(workout(second_name), planned_date, True)

    async with asyncio.timeout(5), asyncio.TaskGroup() as group:
        first = group.create_task(service.create(workout("Tempo"), planned_date, True))
        await first_request.wait()
        second = group.create_task(create_second())
        await second_create.wait()
        release_first.set()

    assert first.result() == {"id": "created-1"}
    if second_name == "Tempo":
        assert len(uploads) == 1
        assert second.result() == {"id": "created-1", "idempotent_replay": True}
    else:
        assert len(uploads) == 2
        assert second.result() == {"id": "created-2"}

    # A new Service must replay both results from the persisted receipts.
    restarted = Service(api=api, oauth=None, receipts_path=receipts)
    upload_count = len(uploads)
    for name, result in [("Tempo", first.result()), (second_name, second.result())]:
        assert await restarted.create(workout(name), planned_date, True) == {**result, "idempotent_replay": True}
    assert len(uploads) == upload_count
