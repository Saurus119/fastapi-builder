"""Injection must coexist with the parameters FastAPI handles itself.

Request, WebSocket and Pydantic models are ABC subclasses (Mapping and an
ABCMeta metaclass respectively), so they must not be mistaken for service
interfaces.
"""

import enum
import threading
import uuid
from abc import ABC, abstractmethod
from typing import Protocol

import pytest
from fastapi import APIRouter, BackgroundTasks, Depends, FastAPI, Request, WebSocket
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from pydantic import BaseModel

from fastapi_app_builder import AppBuilder, InjectableRouter, ValidationError
from fastapi_app_builder.container import is_potential_service_type
from fastapi_app_builder.patch import _apply_patch, _reset_patch

from .conftest import GreetingService, IGreetingService


@pytest.fixture(autouse=True)
def reset_patch():
    """Start every test from a freshly applied patch."""
    _reset_patch()
    _apply_patch()
    yield


class CreateGreeting(BaseModel):
    name: str


class Color(str, enum.Enum):
    RED = "red"


class IAbstractRepository(ABC):
    @abstractmethod
    def get(self) -> int: ...


class IThreadProbe(Protocol):
    thread_id: int


class ThreadProbe:
    def __init__(self) -> None:
        self.thread_id = threading.get_ident()


ROUTERS = [
    pytest.param(APIRouter, id="APIRouter"),
    pytest.param(InjectableRouter, id="InjectableRouter"),
]


def _builder() -> AppBuilder:
    builder = AppBuilder()
    builder.services.add_scoped(IGreetingService, GreetingService)
    return builder


@pytest.mark.parametrize("router_cls", ROUTERS)
class TestFastAPIParametersAlongsideServices:
    def test_pydantic_body(self, router_cls) -> None:
        builder = _builder()
        router = router_cls()

        @router.post("/greetings")
        async def create(
            body: CreateGreeting, greeting_service: IGreetingService
        ) -> dict:
            return {"message": greeting_service.greet(body.name)}

        builder.add_controller(router)
        client = TestClient(builder.build())

        response = client.post("/greetings", json={"name": "Ann"})

        assert response.status_code == 200
        assert response.json() == {"message": "Hello, Ann!"}

    def test_request(self, router_cls) -> None:
        builder = _builder()
        router = router_cls()

        @router.get("/whoami")
        async def whoami(
            request: Request, greeting_service: IGreetingService
        ) -> dict:
            return {"message": greeting_service.greet(request.url.path)}

        builder.add_controller(router)
        client = TestClient(builder.build())

        response = client.get("/whoami")

        assert response.status_code == 200
        assert response.json() == {"message": "Hello, /whoami!"}

    def test_uuid_enum_and_background_tasks(self, router_cls) -> None:
        ran: list[bool] = []
        builder = _builder()
        router = router_cls()

        @router.get("/items/{item_id}")
        async def get_item(
            item_id: uuid.UUID,
            color: Color,
            tasks: BackgroundTasks,
            greeting_service: IGreetingService,
        ) -> dict:
            tasks.add_task(ran.append, True)
            return {"id": str(item_id), "color": color.value}

        builder.add_controller(router)
        client = TestClient(builder.build())  # Validation passes
        item_id = uuid.uuid4()

        response = client.get(f"/items/{item_id}", params={"color": "red"})

        assert response.status_code == 200
        assert response.json() == {"id": str(item_id), "color": "red"}
        assert ran == [True]

    def test_services_resolve_on_event_loop_thread(self, router_cls) -> None:
        """Resolvers are async, so FastAPI doesn't send them to its threadpool."""
        builder = AppBuilder()
        builder.services.add_scoped(IThreadProbe, ThreadProbe)
        router = router_cls()

        @router.get("/")
        async def endpoint(probe: IThreadProbe) -> dict:
            return {"same_thread": probe.thread_id == threading.get_ident()}

        builder.add_controller(router)
        client = TestClient(builder.build())

        assert client.get("/").json() == {"same_thread": True}


class PublicUser(BaseModel):
    name: str


def _route(app: FastAPI, name: str) -> APIRoute:
    """Find an endpoint's route by name, also inside nested routers.

    Newer FastAPI keeps an included router nested (``original_router``)
    instead of copying its routes into the app.
    """

    def walk(routes):  # type: ignore[no-untyped-def]
        for route in routes:
            if isinstance(route, APIRoute):
                yield route
            nested = getattr(route, "original_router", None)
            if nested is not None:
                yield from walk(nested.routes)

    return next(route for route in walk(app.routes) if route.name == name)


@pytest.mark.parametrize("router_cls", ROUTERS)
class TestDirectInjection:
    """Endpoint services are resolved by a wrapper, not FastAPI's Depends()."""

    def test_services_are_not_fastapi_dependencies(self, router_cls) -> None:
        builder = _builder()
        router = router_cls()

        @router.get("/greet/{name}")
        async def greet(name: str, greeting_service: IGreetingService) -> dict:
            return {"message": greeting_service.greet(name)}

        builder.add_controller(router)
        app = builder.build()

        assert _route(app, "greet").dependant.dependencies == []
        response = TestClient(app).get("/greet/Ann")
        assert response.json() == {"message": "Hello, Ann!"}

    def test_sync_endpoint(self, router_cls) -> None:
        builder = _builder()
        router = router_cls()

        @router.get("/greet/{name}")
        def greet(name: str, greeting_service: IGreetingService) -> dict:
            return {"message": greeting_service.greet(name)}

        builder.add_controller(router)

        response = TestClient(builder.build()).get("/greet/Ann")

        assert response.json() == {"message": "Hello, Ann!"}

    def test_response_model_from_return_annotation(self, router_cls) -> None:
        builder = _builder()
        router = router_cls()

        @router.get("/me")
        async def me(greeting_service: IGreetingService) -> PublicUser:
            return {"name": "Ann", "password": "secret"}  # type: ignore[return-value]

        builder.add_controller(router)

        response = TestClient(builder.build()).get("/me")

        assert response.json() == {"name": "Ann"}  # password filtered out


def test_validation_sees_services_hidden_from_fastapi() -> None:
    builder = AppBuilder()  # IGreetingService is not registered
    router = APIRouter()

    @router.get("/")
    async def endpoint(greeting_service: IGreetingService) -> dict:
        return {}

    builder.add_controller(router)

    with pytest.raises(ValidationError, match="IGreetingService"):
        builder.build()


def test_nested_routers_wrap_endpoint_once() -> None:
    builder = _builder()
    inner = APIRouter(prefix="/inner")

    @inner.get("/greet")
    async def greet(greeting_service: IGreetingService) -> dict:
        return {"message": greeting_service.greet("nested")}

    outer = APIRouter(prefix="/outer")
    outer.include_router(inner)
    builder.add_controller(outer)
    app = builder.build()

    endpoint = _route(app, "greet").endpoint
    assert endpoint.__wrapped__ is greet  # One wrapper, not a wrapper of a wrapper
    response = TestClient(app).get("/outer/inner/greet")
    assert response.json() == {"message": "Hello, nested!"}


def test_validation_covers_nested_routers() -> None:
    builder = AppBuilder()  # IGreetingService is not registered
    inner = APIRouter(prefix="/inner")

    @inner.get("/greet")
    async def greet(greeting_service: IGreetingService) -> dict:
        return {}

    outer = APIRouter(prefix="/outer")
    outer.include_router(inner)
    builder.add_controller(outer)

    with pytest.raises(ValidationError, match="IGreetingService"):
        builder.build()


def test_services_in_own_depends_functions_and_overrides() -> None:
    builder = _builder()
    router = APIRouter()

    def current_greeting(greeting_service: IGreetingService) -> str:
        return greeting_service.greet("dependency")

    @router.get("/")
    async def endpoint(greeting: str = Depends(current_greeting)) -> dict:  # noqa: B008
        return {"greeting": greeting}

    builder.add_controller(router)
    app = builder.build()
    client = TestClient(app)

    assert client.get("/").json() == {"greeting": "Hello, dependency!"}

    app.dependency_overrides[current_greeting] = lambda: "overridden"
    assert client.get("/").json() == {"greeting": "overridden"}


def test_websocket_endpoint_with_scoped_service() -> None:
    builder = _builder()
    router = APIRouter()

    @router.websocket("/ws")
    async def ws(websocket: WebSocket, greeting_service: IGreetingService) -> None:
        await websocket.accept()
        await websocket.send_text(greeting_service.greet("socket"))
        await websocket.close()

    builder.add_controller(router)
    client = TestClient(builder.build())

    with client.websocket_connect("/ws") as connection:
        assert connection.receive_text() == "Hello, socket!"


@pytest.mark.parametrize(
    ("annotation", "expected"),
    [
        (IGreetingService, True),
        (IAbstractRepository, True),
        (Request, False),
        (WebSocket, False),
        (CreateGreeting, False),
        (BackgroundTasks, False),
        (uuid.UUID, False),
        (Color, False),
        (int, False),
        (list[int], False),
    ],
)
def test_is_potential_service_type(annotation: object, expected: bool) -> None:
    assert is_potential_service_type(annotation) is expected
