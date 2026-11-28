"""Tests for RequestScopeMiddleware."""

import asyncio
import logging
import warnings

import anyio
import pytest
from fastapi import BackgroundTasks, FastAPI, WebSocket
from fastapi.testclient import TestClient
from starlette.responses import JSONResponse, StreamingResponse

from fastapi_app_builder import ScopeNotFoundError, Services
from fastapi_app_builder.container import get_request_scope
from fastapi_app_builder.middleware import RequestScopeMiddleware

from .conftest import CounterService


class TestRequestScopeMiddleware:
    """Tests for the request scope middleware."""

    def test_middleware_creates_scope_for_request(self) -> None:
        app = FastAPI()
        services = Services()
        services.add_scoped(CounterService)

        app.add_middleware(RequestScopeMiddleware, services=services)

        scope_found = False

        @app.get("/")
        async def endpoint() -> dict:
            nonlocal scope_found
            scope_var = get_request_scope()
            scope_found = scope_var.get() is not None
            return {"ok": True}

        client = TestClient(app)
        response = client.get("/")

        assert response.status_code == 200
        assert scope_found

    def test_middleware_clears_scope_after_request(self) -> None:
        app = FastAPI()
        services = Services()

        app.add_middleware(RequestScopeMiddleware, services=services)

        @app.get("/")
        async def endpoint() -> dict:
            return {"ok": True}

        client = TestClient(app)
        client.get("/")

        # After request, scope should be None
        scope_var = get_request_scope()
        assert scope_var.get() is None

    def test_scoped_service_same_within_request(self) -> None:
        CounterService.reset_count()
        app = FastAPI()
        services = Services()
        services.add_scoped(CounterService)

        app.add_middleware(RequestScopeMiddleware, services=services)

        @app.get("/")
        async def endpoint() -> dict:
            instance1 = services.resolve(CounterService)
            instance2 = services.resolve(CounterService)
            return {
                "same_instance": instance1 is instance2,
                "id1": instance1.instance_id,
                "id2": instance2.instance_id,
            }

        client = TestClient(app)
        response = client.get("/")

        assert response.status_code == 200
        data = response.json()
        assert data["same_instance"] is True
        assert data["id1"] == data["id2"]

    def test_scoped_service_different_across_requests(self) -> None:
        CounterService.reset_count()
        app = FastAPI()
        services = Services()
        services.add_scoped(CounterService)

        app.add_middleware(RequestScopeMiddleware, services=services)

        @app.get("/")
        async def endpoint() -> dict:
            instance = services.resolve(CounterService)
            return {"instance_id": instance.instance_id}

        client = TestClient(app)

        response1 = client.get("/")
        response2 = client.get("/")

        assert response1.json()["instance_id"] != response2.json()["instance_id"]

    def test_scope_not_found_outside_request(self) -> None:
        services = Services()
        services.add_scoped(CounterService)

        with pytest.raises(ScopeNotFoundError):
            services.resolve(CounterService)

    def test_middleware_handles_exceptions(self) -> None:
        app = FastAPI()
        services = Services()
        services.add_scoped(CounterService)

        app.add_middleware(RequestScopeMiddleware, services=services)

        @app.get("/")
        async def endpoint() -> dict:
            raise ValueError("Test error")

        @app.exception_handler(ValueError)
        async def handle_error(request, exc):
            return JSONResponse(
                status_code=500, content={"error": str(exc)}
            )

        client = TestClient(app, raise_server_exceptions=False)
        response = client.get("/")

        assert response.status_code == 500

        # Scope should be cleared even after exception
        scope_var = get_request_scope()
        assert scope_var.get() is None

    def test_dispose_called_after_request(self) -> None:
        """Test that dispose function is called when request ends."""
        disposed = []

        class FakeSession:
            def __init__(self):
                self.closed = False

            def close(self):
                self.closed = True
                disposed.append(self)

        def create_session():
            return FakeSession()

        app = FastAPI()
        services = Services()
        services.add_scoped_factory(
            FakeSession,
            factory=create_session,
            dispose=lambda s: s.close()
        )

        app.add_middleware(RequestScopeMiddleware, services=services)

        @app.get("/")
        async def endpoint() -> dict:
            session = services.resolve(FakeSession)
            assert not session.closed
            return {"ok": True}

        client = TestClient(app)
        response = client.get("/")

        assert response.status_code == 200
        assert len(disposed) == 1
        assert disposed[0].closed is True

    def test_dispose_called_even_on_exception(self) -> None:
        """Test that dispose is called even when request fails."""
        disposed = []

        class FakeSession:
            def close(self):
                disposed.append(self)

        app = FastAPI()
        services = Services()
        services.add_scoped_factory(
            FakeSession,
            factory=FakeSession,
            dispose=lambda s: s.close()
        )

        app.add_middleware(RequestScopeMiddleware, services=services)

        @app.get("/")
        async def endpoint() -> dict:
            services.resolve(FakeSession)  # Create the session
            raise ValueError("Test error")

        @app.exception_handler(ValueError)
        async def handle_error(request, exc):
            return JSONResponse(status_code=500, content={"error": str(exc)})

        client = TestClient(app, raise_server_exceptions=False)
        response = client.get("/")

        assert response.status_code == 500
        assert len(disposed) == 1  # Session was still disposed


class FakeSession:
    def __init__(self) -> None:
        self.closed = False


def _session_services(events: list[str]) -> Services:
    services = Services()

    def close(session: FakeSession) -> None:
        session.closed = True
        events.append("disposed")

    services.add_scoped_factory(FakeSession, factory=FakeSession, dispose=close)
    return services


class TestScopeLifetime:
    """The scope must outlive everything that runs as part of the response."""

    def test_scope_open_while_streaming_body(self) -> None:
        services = _session_services([])
        app = FastAPI()
        app.add_middleware(RequestScopeMiddleware, services=services)

        @app.get("/")
        async def endpoint() -> StreamingResponse:
            session = services.resolve(FakeSession)

            async def body():
                yield b"start;"  # Headers and first chunk are out by now
                yield f"closed={session.closed}".encode()

            return StreamingResponse(body())

        response = TestClient(app).get("/")

        assert response.text == "start;closed=False"

    def test_scope_open_for_background_tasks(self) -> None:
        events: list[str] = []
        services = _session_services(events)
        app = FastAPI()
        app.add_middleware(RequestScopeMiddleware, services=services)

        @app.get("/")
        async def endpoint(tasks: BackgroundTasks) -> dict:
            session = services.resolve(FakeSession)
            tasks.add_task(lambda: events.append(f"task closed={session.closed}"))
            return {}

        TestClient(app).get("/")

        assert events == ["task closed=False", "disposed"]

    def test_disposes_in_reverse_creation_order(self) -> None:
        order: list[str] = []

        class Repository:
            def __init__(self, session: FakeSession) -> None:
                self.session = session

        services = Services()
        services.add_scoped_factory(
            FakeSession, factory=FakeSession, dispose=lambda s: order.append("session")
        )
        services.add_scoped_factory(
            Repository,
            factory=lambda: Repository(services.resolve(FakeSession)),
            dispose=lambda r: order.append("repository"),
        )
        app = FastAPI()
        app.add_middleware(RequestScopeMiddleware, services=services)

        @app.get("/")
        async def endpoint() -> dict:
            services.resolve(Repository)
            return {}

        TestClient(app).get("/")

        assert order == ["repository", "session"]

    def test_failed_dispose_is_logged_and_others_still_run(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        events: list[str] = []
        services = _session_services(events)

        class Broken:
            pass

        def fail(_: Broken) -> None:
            raise RuntimeError("boom")

        services.add_scoped_factory(Broken, factory=Broken, dispose=fail)
        app = FastAPI()
        app.add_middleware(RequestScopeMiddleware, services=services)

        @app.get("/")
        async def endpoint() -> dict:
            services.resolve(FakeSession)
            services.resolve(Broken)  # Disposed first, and fails
            return {}

        with caplog.at_level(logging.ERROR, logger="fastapi_app_builder"):
            response = TestClient(app).get("/")

        assert response.status_code == 200
        assert events == ["disposed"]
        assert "Failed to dispose scoped service Broken" in caplog.text

    def test_websocket_connection_gets_scope(self) -> None:
        CounterService.reset_count()
        services = Services()
        services.add_scoped(CounterService)
        app = FastAPI()
        app.add_middleware(RequestScopeMiddleware, services=services)

        @app.websocket("/ws")
        async def ws(websocket: WebSocket) -> None:
            await websocket.accept()
            first = services.resolve(CounterService)
            second = services.resolve(CounterService)
            await websocket.send_json({"same": first is second})
            await websocket.close()

        with TestClient(app).websocket_connect("/ws") as connection:
            assert connection.receive_json() == {"same": True}


async def _call_asgi(app: FastAPI, path: str) -> None:
    """Send one GET request straight to an ASGI app."""
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": "GET", "scheme": "http", "path": path, "raw_path": path.encode(),
        "query_string": b"", "root_path": "", "headers": [],
        "client": ("test", 1), "server": ("test", 80),
    }

    async def receive() -> dict:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: dict) -> None:
        pass

    await app(scope, receive, send)


class TestAsyncDispose:
    """Async dispose functions, such as AsyncSession.close, are awaited."""

    def test_async_dispose_is_awaited(self) -> None:
        events: list[str] = []

        async def close(session: FakeSession) -> None:
            await asyncio.sleep(0)
            session.closed = True
            events.append("closed")

        services = Services()
        services.add_scoped_factory(FakeSession, factory=FakeSession, dispose=close)
        app = FastAPI()
        app.add_middleware(RequestScopeMiddleware, services=services)

        @app.get("/")
        async def endpoint() -> dict:
            services.resolve(FakeSession)
            return {}

        TestClient(app).get("/")

        assert events == ["closed"]

    async def test_async_dispose_finishes_when_request_is_cancelled(self) -> None:
        events: list[str] = []

        async def slow_close(session: FakeSession) -> None:
            await asyncio.sleep(0.01)  # Would be interrupted without the shield
            events.append("closed")

        services = Services()
        services.add_scoped_factory(
            FakeSession, factory=FakeSession, dispose=slow_close
        )
        app = FastAPI()
        app.add_middleware(RequestScopeMiddleware, services=services)

        @app.get("/")
        async def endpoint() -> dict:
            services.resolve(FakeSession)
            await anyio.sleep(10)  # Cancelled long before this finishes
            return {}

        with anyio.move_on_after(0.05):
            await _call_asgi(app, "/")

        assert events == ["closed"]

    def test_sync_dispose_scope_reports_async_dispose(
        self, caplog: pytest.LogCaptureFixture
    ) -> None:
        async def close(session: FakeSession) -> None:
            session.closed = True

        services = Services()
        services.add_scoped_factory(FakeSession, factory=FakeSession, dispose=close)
        scope_var = get_request_scope()
        token = scope_var.set({})
        try:
            services.resolve(FakeSession)
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                services.dispose_scope()
        finally:
            scope_var.reset(token)

        assert "use adispose_scope() to await it" in caplog.text
        assert not any("never awaited" in str(w.message) for w in caught)
