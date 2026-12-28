import asyncio
import gc
import sys

import pytest


@pytest.fixture(autouse=True)
def isolate_achievement_database(tmp_path, monkeypatch):
    from src.support import achievements

    monkeypatch.setattr(
        achievements,
        'ACHIEVEMENT_DB_PATH',
        tmp_path / 'achievements.db',
    )


@pytest.fixture(scope="session", autouse=True)
async def dispose_nonebot_orm_engines(nonebug_init):
    yield
    orm = sys.modules.get("nonebot_plugin_orm")
    if orm is not None:
        engines = tuple(dict.fromkeys(getattr(orm, "_engines", {}).values()))
        results = await asyncio.gather(
            *(engine.dispose() for engine in engines),
            return_exceptions=True,
        )
        for result in results:
            if isinstance(result, BaseException):
                raise result

    aiosqlite = sys.modules.get("aiosqlite")
    if aiosqlite is None:
        return
    gc.collect()
    stale = []
    for obj in gc.get_objects():
        try:
            if (
                isinstance(obj, aiosqlite.Connection)
                and obj._thread.is_alive()
            ):
                stale.append(obj)
        except ReferenceError:
            continue
    for connection in stale:
        future = connection.stop()
        if future is not None:
            await future
        connection._thread.join(timeout=3)
