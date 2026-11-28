"""Database installers give each request a session and close it afterwards.

These run against real SQLite databases, sync (pysqlite) and async (aiosqlite).
"""

from pathlib import Path

import httpx
import pytest
from fastapi import APIRouter
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import Session

from fastapi_app_builder import AppBuilder
from fastapi_app_builder.installers import (
    install_async_database,
    install_async_database_with_engine,
    install_database,
    install_database_with_engine,
)
from fastapi_app_builder.patch import _apply_patch, _reset_patch


@pytest.fixture(autouse=True)
def reset_patch():
    """Start every test from a freshly applied patch."""
    _reset_patch()
    _apply_patch()
    yield


def _app_with_session_endpoint(builder: AppBuilder, sessions: list) -> object:
    """Build an app whose endpoint runs a query on the injected session.

    The installer must run before this, so Session/AsyncSession are registered
    by the time the route is defined.
    """
    router = APIRouter()

    if builder.services.is_registered(AsyncSession):

        @router.get("/")
        async def async_endpoint(session: AsyncSession) -> dict:
            sessions.append(session)
            result = await session.execute(text("select 1"))
            return {"value": result.scalar_one()}

    else:

        @router.get("/")
        async def sync_endpoint(session: Session) -> dict:
            sessions.append(session)
            return {"value": session.execute(text("select 1")).scalar_one()}

    builder.add_controller(router)
    return builder.build()


class TestSyncDatabase:
    def test_install_database_closes_session(self, tmp_path: Path) -> None:
        builder = AppBuilder()
        builder.install(install_database(f"sqlite:///{tmp_path / 'app.db'}"))
        sessions: list[Session] = []
        app = _app_with_session_endpoint(builder, sessions)

        response = TestClient(app).get("/")

        assert response.json() == {"value": 1}
        assert not sessions[0].in_transaction()
        assert sessions[0].get_bind().pool.checkedout() == 0

    def test_install_database_with_engine_closes_session(
        self, tmp_path: Path
    ) -> None:
        engine = create_engine(f"sqlite:///{tmp_path / 'app.db'}")
        builder = AppBuilder()
        builder.install(install_database_with_engine(engine))
        sessions: list[Session] = []
        app = _app_with_session_endpoint(builder, sessions)

        response = TestClient(app).get("/")

        assert response.json() == {"value": 1}
        assert not sessions[0].in_transaction()
        assert engine.pool.checkedout() == 0


class TestAsyncDatabase:
    async def test_install_async_database_closes_session(
        self, tmp_path: Path
    ) -> None:
        builder = AppBuilder()
        builder.install(
            install_async_database(f"sqlite+aiosqlite:///{tmp_path / 'app.db'}")
        )
        sessions: list[AsyncSession] = []
        app = _app_with_session_endpoint(builder, sessions)

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            response = await client.get("/")

        engine = sessions[0].bind
        try:
            assert response.json() == {"value": 1}
            assert not sessions[0].in_transaction()
            assert engine.pool.checkedout() == 0
        finally:
            await engine.dispose()

    async def test_connections_return_to_pool_between_requests(
        self, tmp_path: Path
    ) -> None:
        # One connection, no overflow: a single leaked session would make the
        # next request wait for pool_timeout and fail.
        engine = create_async_engine(
            f"sqlite+aiosqlite:///{tmp_path / 'app.db'}",
            pool_size=1,
            max_overflow=0,
            pool_timeout=2,
        )
        builder = AppBuilder()
        builder.install(install_async_database_with_engine(engine))
        app = _app_with_session_endpoint(builder, [])

        try:
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as client:
                for _ in range(5):
                    response = await client.get("/")
                    assert response.json() == {"value": 1}

            assert engine.pool.checkedout() == 0
        finally:
            await engine.dispose()
