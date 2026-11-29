"""Benchmark: fastapi-app-builder vs FastAPI's Depends().

Builds the same service graph several ways and measures the per-request cost:

- hand-wired:          objects created inline in the endpoint (no DI; the floor)
- Depends (def):       FastAPI Depends() with plain ``def`` providers, each of
                       which FastAPI runs in its threadpool
- Depends (async def): FastAPI Depends() with ``async def`` providers, the
                       fastest way to write it by hand
- fastapi-app-builder: services registered in AppBuilder, injected by type

Scenarios:

- layered: endpoint -> UserService -> UserRepository -> DbContext, plus a
  singleton Cache and an AuditLog sharing the request's UserRepository
- layered + cleanup: the same, with the DbContext closed after each request
  (a ``yield`` dependency in FastAPI, a ``dispose`` function here)
- single: one service with no dependencies of its own

Every variant defines its endpoint on an APIRouter included into the app, the
way real apps are organized (and the way fastapi-app-builder adds controllers).
Requests are sent straight to the ASGI app, in-process, so the numbers are the
framework and DI cost alone, without network or server overhead. Each variant
runs in a fresh process, because importing fastapi_app_builder patches FastAPI.

Usage:
    python benchmarks/compare_depends.py            # full run, ~1-2 minutes
    python benchmarks/compare_depends.py --quick    # fewer requests
"""

import argparse
import asyncio
import json
import platform
import statistics
import subprocess
import sys
import time
from functools import lru_cache
from typing import Annotated, Any, Protocol

SCENARIOS = {
    "layered": "Layered services",
    "cleanup": "Layered + DB cleanup",
    "single": "One service, no dependencies",
}
VARIANTS = {
    "manual": "Hand-wired (no DI)",
    "depends_sync": "Depends (def)",
    "depends_async": "Depends (async def)",
    "builder": "fastapi-app-builder",
}
CONCURRENCY = 100


# --------------------------------------------------------------------- domain
class IDbContext(Protocol):
    def close(self) -> None: ...


class DbContext:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


class ICache(Protocol):
    def get(self, key: str) -> object: ...


class Cache:
    def get(self, key: str) -> object:
        return None


class IUserRepository(Protocol):
    def get_by_id(self, user_id: int) -> dict[str, Any]: ...


class UserRepository:
    def __init__(self, db: IDbContext) -> None:
        self.db = db

    def get_by_id(self, user_id: int) -> dict[str, Any]:
        return {"id": user_id, "name": "Ann"}


class IUserService(Protocol):
    def get_user(self, user_id: int) -> dict[str, Any]: ...


class UserService:
    def __init__(self, repo: IUserRepository, cache: ICache) -> None:
        self.repo = repo
        self.cache = cache

    def get_user(self, user_id: int) -> dict[str, Any]:
        self.cache.get(str(user_id))
        return self.repo.get_by_id(user_id)


class IAuditLog(Protocol):
    def record(self, message: str) -> None: ...


class AuditLog:
    def __init__(self, repo: IUserRepository) -> None:
        self.repo = repo

    def record(self, message: str) -> None:
        pass


class IGreeter(Protocol):
    def greet(self) -> str: ...


class Greeter:
    def greet(self) -> str:
        return "hi"


# ----------------------------------------------------------------------- apps
def app_with(router: Any) -> Any:
    """An app that includes ``router``, as fastapi-app-builder does too."""
    from fastapi import FastAPI

    app = FastAPI()
    app.include_router(router)
    return app


def manual_app(scenario: str) -> Any:
    from fastapi import APIRouter

    router = APIRouter()
    cache = Cache()

    if scenario == "single":

        @router.get("/users/{user_id}")
        async def single(user_id: int) -> dict[str, Any]:
            return {"message": Greeter().greet()}

        return app_with(router)

    @router.get("/users/{user_id}")
    async def layered(user_id: int) -> dict[str, Any]:
        db = DbContext()
        try:
            repo = UserRepository(db)
            AuditLog(repo).record("read")
            return UserService(repo, cache).get_user(user_id)
        finally:
            db.close()

    return app_with(router)


def depends_app(scenario: str, is_async: bool) -> Any:
    from fastapi import APIRouter, Depends

    router = APIRouter()
    shared_cache = Cache()

    if scenario == "single":
        if is_async:

            async def get_greeter() -> Greeter:
                return Greeter()

        else:

            def get_greeter() -> Greeter:
                return Greeter()

        @router.get("/users/{user_id}")
        async def single(
            user_id: int, greeter: Annotated[Greeter, Depends(get_greeter)]
        ) -> dict[str, Any]:
            return {"message": greeter.greet()}

        return app_with(router)

    cleanup = scenario == "cleanup"

    if is_async:
        if cleanup:

            async def get_db() -> Any:
                db = DbContext()
                try:
                    yield db
                finally:
                    db.close()

        else:

            async def get_db() -> Any:
                return DbContext()

        async def get_cache() -> Cache:
            return shared_cache

        async def get_repo(db: Annotated[DbContext, Depends(get_db)]) -> UserRepository:
            return UserRepository(db)

        async def get_user_service(
            repo: Annotated[UserRepository, Depends(get_repo)],
            cache: Annotated[Cache, Depends(get_cache)],
        ) -> UserService:
            return UserService(repo, cache)

        async def get_audit(
            repo: Annotated[UserRepository, Depends(get_repo)],
        ) -> AuditLog:
            return AuditLog(repo)

    else:
        if cleanup:

            def get_db() -> Any:
                db = DbContext()
                try:
                    yield db
                finally:
                    db.close()

        else:

            def get_db() -> Any:
                return DbContext()

        @lru_cache
        def get_cache() -> Cache:
            return shared_cache

        def get_repo(db: Annotated[DbContext, Depends(get_db)]) -> UserRepository:
            return UserRepository(db)

        def get_user_service(
            repo: Annotated[UserRepository, Depends(get_repo)],
            cache: Annotated[Cache, Depends(get_cache)],
        ) -> UserService:
            return UserService(repo, cache)

        def get_audit(repo: Annotated[UserRepository, Depends(get_repo)]) -> AuditLog:
            return AuditLog(repo)

    @router.get("/users/{user_id}")
    async def layered(
        user_id: int,
        service: Annotated[UserService, Depends(get_user_service)],
        audit: Annotated[AuditLog, Depends(get_audit)],
    ) -> dict[str, Any]:
        audit.record("read")
        return service.get_user(user_id)

    return app_with(router)


def builder_app(scenario: str) -> Any:
    from fastapi import APIRouter

    from fastapi_app_builder import AppBuilder

    builder = AppBuilder()
    router = APIRouter()

    if scenario == "single":
        builder.services.add_scoped(IGreeter, Greeter)

        @router.get("/users/{user_id}")
        async def single(user_id: int, greeter: IGreeter) -> dict[str, Any]:
            return {"message": greeter.greet()}

    else:
        if scenario == "cleanup":
            builder.services.add_scoped_factory(
                IDbContext, DbContext, dispose=lambda db: db.close()
            )
        else:
            builder.services.add_scoped(IDbContext, DbContext)
        builder.services.add_singleton(ICache, Cache)
        builder.services.add_scoped(IUserRepository, UserRepository)
        builder.services.add_scoped(IUserService, UserService)
        builder.services.add_scoped(IAuditLog, AuditLog)

        @router.get("/users/{user_id}")
        async def layered(
            user_id: int, service: IUserService, audit: IAuditLog
        ) -> dict[str, Any]:
            audit.record("read")
            return service.get_user(user_id)

    builder.add_controller(router)
    return builder.build()


def build_app(scenario: str, variant: str) -> Any:
    if variant == "manual":
        return manual_app(scenario)
    if variant == "depends_sync":
        return depends_app(scenario, is_async=False)
    if variant == "depends_async":
        return depends_app(scenario, is_async=True)
    return builder_app(scenario)


# --------------------------------------------------------------------- driver
async def call(app: Any, path: str) -> int:
    """Send one GET request straight to the ASGI app and return its status."""
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [(b"host", b"bench")],
        "client": ("127.0.0.1", 50000),
        "server": ("bench", 80),
    }
    response_done = asyncio.Event()
    body_sent = False
    status = 0

    async def receive() -> dict[str, Any]:
        nonlocal body_sent
        if not body_sent:
            body_sent = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await response_done.wait()
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        nonlocal status
        if message["type"] == "http.response.start":
            status = message["status"]
        elif message["type"] == "http.response.body" and not message.get(
            "more_body"
        ):
            response_done.set()

    await app(scope, receive, send)
    return status


async def measure(app: Any, requests: int) -> dict[str, float]:
    path = "/users/42"
    if await call(app, path) != 200:
        raise RuntimeError("Smoke request failed")
    for _ in range(requests // 6):  # Warm up
        await call(app, path)

    rounds = []
    for _ in range(5):
        start = time.perf_counter()
        for _ in range(requests):
            await call(app, path)
        rounds.append((time.perf_counter() - start) / requests * 1e6)

    batches = max(1, requests // CONCURRENCY)
    throughputs = []
    for _ in range(3):
        start = time.perf_counter()
        for _ in range(batches):
            statuses = await asyncio.gather(
                *(call(app, path) for _ in range(CONCURRENCY))
            )
            if any(status != 200 for status in statuses):
                raise RuntimeError("Concurrent request failed")
        throughputs.append(batches * CONCURRENCY / (time.perf_counter() - start))

    return {
        "us_per_request": statistics.median(rounds),
        "rps": statistics.median(throughputs),
    }


def run_one(scenario: str, variant: str, requests: int) -> None:
    """Measure one variant (runs in its own process)."""
    app = build_app(scenario, variant)
    if variant != "builder" and "fastapi_app_builder" in sys.modules:
        raise RuntimeError("Plain FastAPI variants must not import the library")
    print(json.dumps(asyncio.run(measure(app, requests))))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--quick", action="store_true", help="fewer requests")
    parser.add_argument("--run", nargs=2, metavar=("SCENARIO", "VARIANT"))
    parser.add_argument("--requests", type=int, default=0, help=argparse.SUPPRESS)
    args = parser.parse_args()
    requests = args.requests or (1500 if args.quick else 6000)

    if args.run:
        run_one(*args.run, requests)
        return

    import fastapi

    print(
        f"Python {platform.python_version()}, FastAPI {fastapi.__version__}, "
        f"{platform.system()} {platform.release()}\n"
    )
    results: dict[tuple[str, str], dict[str, float]] = {}
    for scenario in SCENARIOS:
        for variant in VARIANTS:
            print(f"  {SCENARIOS[scenario]}: {VARIANTS[variant]}...", file=sys.stderr)
            output = subprocess.run(
                [
                    sys.executable,
                    __file__,
                    "--run",
                    scenario,
                    variant,
                    "--requests",
                    str(requests),
                ],
                check=True,
                capture_output=True,
                text=True,
            ).stdout
            results[scenario, variant] = json.loads(output.strip().splitlines()[-1])

    header = "| Scenario | " + " | ".join(VARIANTS.values()) + " |"
    divider = "|---|" + "---:|" * len(VARIANTS)
    for title, key, fmt in (
        ("Microseconds per request (lower is better)", "us_per_request", "{:.0f}"),
        (
            f"Requests per second, {CONCURRENCY} concurrent (higher is better)",
            "rps",
            "{:,.0f}",
        ),
    ):
        print(f"\n{title}\n\n{header}\n{divider}")
        for scenario, name in SCENARIOS.items():
            cells = [fmt.format(results[scenario, v][key]) for v in VARIANTS]
            print(f"| {name} | " + " | ".join(cells) + " |")


if __name__ == "__main__":
    main()
