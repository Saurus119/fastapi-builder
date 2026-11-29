# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0b3] - 2026-11-29

### Fixed
- Defining a route crashed with recent FastAPI releases (seen with 0.165)
  with `TypeError: analyze_param() missing 1 required keyword-only argument:
  'is_path_param'`, because FastAPI changed an internal function this library
  patches. The patch now passes FastAPI's arguments through, so it works with
  older and newer FastAPI. 0.1.0b1 and 0.1.0b2 are affected: upgrade to this
  release
- With recent FastAPI, startup validation skipped the endpoints of routers
  added with `include_router()`, because FastAPI now keeps included routers
  nested instead of copying their routes

### Changed
- The benchmark now defines every variant's endpoint on an `APIRouter`
  included into the app, as real apps are organized. The README's numbers are
  measured with FastAPI 0.165

## [0.1.0b2] - 2026-11-29

### Upgrading
Four behavior changes could affect existing apps:
- For async endpoints, service constructors and factories now run on the event
  loop. Keep them non-blocking and move network or file I/O into the services'
  methods
- An abstract base class with no abstract methods is no longer injected
  automatically; register it before the router that uses it is defined
- Scoped services are disposed in reverse creation order
- An endpoint with injected services is registered as a thin wrapper around
  your function, so `route.endpoint` is the wrapper and
  `route.endpoint.__wrapped__` is your function

### Fixed
- Endpoints taking a Pydantic request body, `Request` or `WebSocket` failed with
  500 errors, because these ABC subclasses were mistaken for service interfaces.
  Abstract classes now count as interfaces only when they declare abstract methods
- Startup validation rejected parameters FastAPI handles itself (`UUID`, enums,
  `Request`, `BackgroundTasks`, ...), parameters with an explicit `Depends()`,
  and constructor parameters that have a default
- Concurrent requests could fail with a false `CircularDependencyError`, and a
  singleton could be created twice, when services were resolved from several
  threads at once
- Scoped services were disposed before a `StreamingResponse` body or background
  tasks had finished using them
- Async `dispose` functions (such as `AsyncSession.close`) were called but never
  awaited, so async sessions were never closed and leaked their connections
- `install_database()` and `install_database_with_engine()` registered sessions
  without closing them, so each request held its connection until garbage
  collection

### Added
- `install_async_database()` and `install_async_database_with_engine()`: a
  scoped SQLAlchemy `AsyncSession` per request, closed when the request ends
- `Services.adispose_scope()`, which awaits async dispose functions. The
  middleware uses it and shields that cleanup from cancellation, so a client
  disconnect or timeout can't leave a session open
- `install_database_with_engine` is now exported from
  `fastapi_app_builder.installers`
- `benchmarks/compare_depends.py`, which compares fastapi-app-builder with
  wiring the same services through FastAPI's `Depends()`

### Changed
- Request handling is about 7x faster. In the included benchmark (FastAPI
  0.128), a request using a layered service graph went from 541 µs to 75 µs,
  and throughput from about 2,700 to 12,100 requests per second. That is now
  faster than wiring the
  same services with FastAPI's `Depends()` (see the README's Performance
  section):
  - Endpoint services are resolved directly by a thin wrapper, instead of
    going through one FastAPI `Depends()` per parameter
  - `RequestScopeMiddleware` is now a plain ASGI middleware instead of
    `BaseHTTPMiddleware`
  - Services injected into your own `Depends()` functions use `async`
    resolvers, so FastAPI no longer runs each one in its threadpool
  - Constructor type hints are read once per class instead of on every instance
  - Requests skip the disposal scan when no service has a `dispose` function
- `ServiceNotRegisteredError` messages now say how to register the service
- WebSocket connections now get a service scope, so scoped services work in
  WebSocket endpoints
- Scoped services are disposed in reverse creation order, and errors raised by a
  `dispose` function are logged instead of silently ignored

## [0.1.0b1] - 2026-01-20

### Changed
- **Breaking:** Renamed package from `fastapi-builder` to `fastapi-app-builder`
- **Breaking:** Renamed import from `fastapi_builder` to `fastapi_app_builder`

### Added
- `py.typed` marker for PEP 561 type checking support

### Migration
```python
# Before
from fastapi_builder import AppBuilder

# After
from fastapi_app_builder import AppBuilder
```

## [0.1.0a3] - 2026-01-19

### Fixed
- Resolved mypy strict mode errors
- Ruff linting fixes

## [0.1.0a2] - 2026-01-18

### Fixed
- Pre-release fixes and improvements

## [0.1.0a1] - 2026-01-17

### Added
- Initial alpha release
- `AppBuilder` for configuring FastAPI applications
- `Services` container for dependency injection
- Service lifetimes: Singleton, Scoped, Transient
- Factory registration with `add_*_factory()` methods
- `resolve()` function for service resolution anywhere in code
- Automatic constructor injection
- Startup validation for missing dependencies
- `extend()` method to add DI to existing FastAPI apps
- CORS installer via `install_cors()`
- SQLAlchemy integration support
- `InjectableRouter` (optional, standard `APIRouter` works)
- Installer pattern for modular service registration
