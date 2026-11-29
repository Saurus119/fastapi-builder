# fastapi-app-builder

[![PyPI version](https://img.shields.io/pypi/v/fastapi-app-builder.svg)](https://pypi.org/project/fastapi-app-builder/)
[![Python versions](https://img.shields.io/pypi/pyversions/fastapi-app-builder.svg)](https://pypi.org/project/fastapi-app-builder/)
[![Downloads](https://img.shields.io/pypi/dm/fastapi-app-builder.svg)](https://pypi.org/project/fastapi-app-builder/)
[![License](https://img.shields.io/pypi/l/fastapi-app-builder.svg)](https://github.com/Saurus119/fastapi-builder/blob/main/LICENSE)

[![Buy Me A Coffee](https://img.shields.io/badge/Buy%20Me%20A%20Coffee-support-yellow.svg?style=flat&logo=buy-me-a-coffee)](https://buymeacoffee.com/saurus119)

ASP.NET Core-style dependency injection for FastAPI - clean controllers, builder pattern, zero boilerplate.

## Features

- **Clean controllers** - No `Depends()`, `Injected[]`, or `Provide[]` - just type hints
- **Standard FastAPI** - Use standard `APIRouter` - no custom router classes needed
- **Builder pattern** - Familiar `AppBuilder` for application configuration
- **Proper lifetimes** - Singleton, Scoped (per-request), and Transient
- **Async-ready** - Async endpoints, WebSockets, and SQLAlchemy `AsyncSession` with automatic cleanup
- **Fast** - Faster than wiring the same services with FastAPI's `Depends()` ([benchmark](#performance))
- **Fail fast** - Validate all dependencies at startup
- **Familiar API** - Mirror .NET naming conventions

## Installation

```bash
pip install fastapi-app-builder
```

With SQLAlchemy support:
```bash
pip install fastapi-app-builder[sqlalchemy]
```

With async SQLAlchemy, plus the async driver for your database (e.g. `asyncpg`):
```bash
pip install "fastapi-app-builder[sqlalchemy]" "sqlalchemy[asyncio]" asyncpg
```

## Quick Start

```python
from typing import Protocol
from fastapi import APIRouter
from fastapi_app_builder import AppBuilder

# Define your service interface and implementation
class IGreetingService(Protocol):
    def greet(self, name: str) -> str: ...

class GreetingService:
    def greet(self, name: str) -> str:
        return f"Hello, {name}!"

# Create router with clean dependency injection - no Depends() needed!
router = APIRouter(prefix="/greetings")

@router.get("/{name}")
async def greet(name: str, greeting_service: IGreetingService):
    return {"message": greeting_service.greet(name)}

# Configure and build the application
builder = AppBuilder()
builder.services.add_singleton(IGreetingService, GreetingService)
builder.add_controller(router)
app = builder.build()
```

## Using Standard APIRouter

Use FastAPI's standard `APIRouter` - the dependency injection works automatically. Routers can be defined in separate files and imported in any order:

```python
# controllers/users.py
from fastapi import APIRouter
from services import IUserService

router = APIRouter(prefix="/users", tags=["Users"])

@router.get("/{user_id}")
async def get_user(user_id: int, user_service: IUserService):
    # user_service is automatically injected - no Depends() needed!
    return user_service.get_user(user_id)

@router.post("/")
async def create_user(data: CreateUserDto, user_service: IUserService):
    return user_service.create(data)
```

```python
# main.py
from fastapi_app_builder import AppBuilder
from controllers.users import router as user_router
from services import IUserRepository, UserRepository, IUserService, UserService

builder = AppBuilder()
builder.services.add_scoped(IUserRepository, UserRepository)
builder.services.add_scoped(IUserService, UserService)
builder.add_controller(user_router)
app = builder.build()
```

> **Registration order:** a parameter typed with an interface (a `Protocol`, or an abstract class with abstract methods) is injected no matter when its service is registered. A concrete class, such as `UserService` or SQLAlchemy's `Session`, is only injected if it is registered before the router is defined, so register those before importing your controllers.

## Service Lifetimes

### Singleton
One instance shared across the entire application:
```python
builder.services.add_singleton(IMyService, MyService)
```

### Scoped
One instance per HTTP request (or per WebSocket connection):
```python
builder.services.add_scoped(IMyService, MyService)
```

### Transient
New instance every time it's requested:
```python
builder.services.add_transient(IMyService, MyService)
```

## Factory Registration

Register services with custom factory functions:
```python
builder.services.add_singleton_factory(IMyService, lambda: MyService(config))
builder.services.add_scoped_factory(IMyService, create_my_service)
```

For async endpoints, constructors and factories run on the event loop, so keep them fast and non-blocking. Do I/O such as network calls in your services' (async) methods, not while the service is being created. `async def` factories are not supported.

## Nested Dependencies

Dependencies are automatically resolved via constructor injection:
```python
class UserRepository:
    pass

class UserService:
    def __init__(self, user_repository: UserRepository):
        self.repo = user_repository

builder.services.add_scoped(UserRepository)
builder.services.add_scoped(UserService)
# UserService will automatically receive UserRepository
```

## Resolving Services Anywhere

Use `resolve()` to get services from anywhere in your code during a request:

```python
from fastapi_app_builder import resolve

class OrderService:
    def create_order(self, items: list):
        # Resolve services on-demand (not just in constructors)
        inventory = resolve(IInventoryService)
        payment = resolve(IPaymentService)

        for item in items:
            inventory.reserve(item)

        return payment.charge(items)

# Also works in utility functions
def get_current_user():
    auth = resolve(IAuthService)
    return auth.get_current_user()
```

Note: Prefer constructor injection when possible - it makes dependencies explicit and easier to test.

## Installer Pattern

Organize service registrations with installers for better modularity:

```python
# installers/repositories.py
from fastapi_app_builder import Services

def install_repositories(services: Services) -> None:
    services.add_scoped(IUserRepository, UserRepository)
    services.add_scoped(IProductRepository, ProductRepository)

# installers/services.py
def install_services(services: Services) -> None:
    services.add_scoped(IUserService, UserService)
    services.add_scoped(IProductService, ProductService)

# main.py
builder = AppBuilder()
builder.services.install(install_repositories).install(install_services)
```

You can also use `builder.install()` if you need access to the full builder:
```python
def install_all(builder: AppBuilder) -> None:
    builder.services.add_scoped(IUserRepository, UserRepository)
    builder.with_title("My API")

builder.install(install_all)
```

## Configuration

```python
builder = AppBuilder()

# Configure OpenAPI docs
builder.with_title("My API")
builder.with_version("1.0.0")
builder.with_description("My awesome API")
builder.with_docs_url("/swagger")

# Configure CORS
builder.install_cors(
    origins=["http://localhost:3000"],
    allow_credentials=True,
)

# Disable validation (not recommended)
builder.with_validation(False)
```

## Validation

By default, all dependencies are validated at startup:
```python
builder.services.add_scoped(IUserService, UserService)
# If UserService depends on IUserRepository which isn't registered,
# builder.build() will raise ValidationError
```

Validation checks that every service an endpoint or constructor needs is registered, and detects circular dependencies. Parameters FastAPI handles itself, such as `Request`, `BackgroundTasks`, Pydantic request bodies, and path or query parameters like `UUID` or enums, are left to FastAPI.

## Extending an Existing FastAPI App

Use `extend()` to add DI to an existing FastAPI app:

```python
from fastapi import FastAPI
from fastapi_app_builder import AppBuilder
from controllers import user_router

# Create your own FastAPI instance with custom settings
app = FastAPI(
    title="My API",
    lifespan=my_lifespan,  # Custom lifespan handler
)

# Add routes directly
@app.get("/health")
async def health():
    return {"status": "ok"}

# Use builder for DI only
builder = AppBuilder()
builder.services.add_scoped(IUserService, UserService)
builder.add_controller(user_router)
builder.extend(app)  # Adds DI to existing app
```

## SQLAlchemy Integration

The built-in installers register a scoped session: one per request, closed when the request ends so its connection goes back to the pool. Install the database before defining routers that take a session, since `Session` and `AsyncSession` are concrete classes (see [registration order](#using-standard-apirouter)).

### Async

```python
from fastapi import APIRouter
from sqlalchemy.ext.asyncio import AsyncSession
from fastapi_app_builder import AppBuilder
from fastapi_app_builder.installers import install_async_database

builder = AppBuilder()
builder.install(install_async_database("postgresql+asyncpg://user:password@localhost/mydb"))

router = APIRouter(prefix="/users")

@router.get("/{user_id}")
async def get_user(user_id: int, session: AsyncSession):
    user = await session.get(User, user_id)
    return {"id": user.id, "name": user.name}
```

### Sync

```python
from fastapi import APIRouter
from sqlalchemy.orm import Session
from fastapi_app_builder import AppBuilder
from fastapi_app_builder.installers import install_database

builder = AppBuilder()
builder.install(install_database("sqlite:///./app.db"))

router = APIRouter(prefix="/users")

@router.get("/{user_id}")
def get_user(user_id: int, session: Session):
    user = session.get(User, user_id)
    return {"id": user.id, "name": user.name}
```

To reuse an engine you created yourself (for pool settings or `create_all()`), use `install_database_with_engine(engine)` or `install_async_database_with_engine(engine)`.

### Custom session setup

For full control, register the session yourself with a `dispose` function. It can be sync or async, and it runs even if the request fails:

```python
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

engine = create_async_engine("postgresql+asyncpg://user:password@localhost/mydb")
SessionLocal = async_sessionmaker(engine, expire_on_commit=False)

builder.services.add_scoped_factory(
    AsyncSession,
    factory=SessionLocal,
    dispose=lambda s: s.close(),  # Awaited, since AsyncSession.close() is async
)
```

Scoped services are disposed once the response has been fully sent, including streaming bodies and background tasks, in reverse creation order. Cleanup still completes if the request is cancelled, for example when the client disconnects.

## Performance

Injecting services with fastapi-app-builder is faster than wiring the same services with FastAPI's `Depends()`:

| Scenario | Hand-wired (no DI) | `Depends()`, `def` providers | `Depends()`, `async def` providers | fastapi-app-builder |
|---|---:|---:|---:|---:|
| Layered services | 83 µs | 773 µs | 146 µs | **92 µs** |
| Layered + DB cleanup | 82 µs | 782 µs | 175 µs | **94 µs** |
| One service, no dependencies | 81 µs | 206 µs | 93 µs | **87 µs** |

Time per request; lower is better. In the layered scenario, the endpoint uses a service and an audit log, which share a repository, which uses a DB context; the service also uses a singleton cache. The cleanup variant closes the DB context after each request, with a `yield` dependency in FastAPI and a `dispose` function here. Every variant defines its endpoint on an `APIRouter` included into the app. Requests are sent straight to the ASGI app, so the numbers are framework and DI overhead only, without network or server time. Measured with Python 3.13 and FastAPI 0.165 on Windows 11. Run [`benchmarks/compare_depends.py`](benchmarks/compare_depends.py) to measure on your own machine; the `def` column varies most between runs.

Why it's faster:

- **No `Depends()` per service.** FastAPI solves every `Depends()` parameter with its dependency machinery, which costs several microseconds per parameter on every request. fastapi-app-builder hides service parameters from FastAPI and resolves all of them in one plain call before the endpoint runs, and services depend on each other through ordinary constructor calls.
- **No threadpool hops.** FastAPI runs every plain `def` provider in its threadpool, so each one costs a thread hop on every request. That's why the `def` column is so much slower, and it gets worse under concurrent load. Services are resolved in the same call as the endpoint.
- **Cleanup without generators.** A `yield` dependency needs its own context manager on every request; a `dispose` function is one call after the response.

With a single service and nothing behind it, the difference is small. It grows with every service in the graph.

## API Reference

### AppBuilder

The main entry point for configuring your FastAPI application.

| Method | Description |
|--------|-------------|
| `services` | Property to access the DI container |
| `add_controller(router)` | Add a standard FastAPI `APIRouter` to the application |
| `install(installer)` | Apply an installer function |
| `install_cors(origins, ...)` | Configure CORS middleware |
| `with_title(title)` | Set application title |
| `with_version(version)` | Set application version |
| `with_description(desc)` | Set application description |
| `with_docs_url(url)` | Set Swagger UI URL |
| `with_validation(enabled)` | Enable/disable startup validation |
| `build()` | Build and return a new FastAPI app |
| `extend(app)` | Add DI to an existing FastAPI app |

### Services

The dependency injection container.

| Method | Description |
|--------|-------------|
| `add_singleton(interface, impl)` | Register a singleton service |
| `add_scoped(interface, impl)` | Register a scoped service |
| `add_transient(interface, impl)` | Register a transient service |
| `add_singleton_factory(interface, factory)` | Register singleton with factory |
| `add_scoped_factory(interface, factory, dispose=None)` | Register scoped with factory and optional cleanup (sync or async) |
| `add_transient_factory(interface, factory)` | Register transient with factory |
| `install(installer)` | Apply an installer function to register services |
| `is_registered(interface)` | Check if a service is registered |
| `resolve(interface)` | Manually resolve a service |
| `validate()` | Validate all registrations |

### Installers

Available from `fastapi_app_builder.installers`:

| Function | Description |
|----------|-------------|
| `install_database(url)` | Scoped SQLAlchemy `Session` per request, closed afterwards |
| `install_database_with_engine(engine)` | Same, using an existing `Engine` |
| `install_async_database(url)` | Scoped SQLAlchemy `AsyncSession` per request, closed afterwards |
| `install_async_database_with_engine(engine)` | Same, using an existing `AsyncEngine` |

### resolve()

Resolve a service from anywhere during a request:

```python
from fastapi_app_builder import resolve

service = resolve(IMyService)
```

## License

MIT
