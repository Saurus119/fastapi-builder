"""Monkey-patching utilities to make standard APIRouter work with DI.

This module patches FastAPI so parameters typed with a service (a Protocol, an
abstract class, or a registered concrete class) are injected automatically:

- Endpoints: when a route is added, its service parameters are hidden from
  FastAPI and resolved by a thin wrapper in one call per request. This skips
  FastAPI's per-parameter ``Depends()`` machinery (see wrapper.py).
- Everything else FastAPI analyzes, such as your own ``Depends()`` functions,
  and endpoints that can't be wrapped: service parameters become
  ``Depends()`` on a resolver.

The patch is applied at module import time, and service resolution happens
at request time. This allows routers to be defined in separate files and
imported before services are registered.

Usage:
    from fastapi_app_builder import AppBuilder
    from controllers import user_router  # Can import before registering!

    builder = AppBuilder()
    builder.services.add_scoped(IUserService, UserService)
    builder.add_controller(user_router)
    app = builder.build()
"""

from __future__ import annotations

import functools
import inspect
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any

from fastapi import Depends

from .container import is_potential_service_type
from .exceptions import ServiceNotRegisteredError
from .wrapper import find_service_params, inject_services

if TYPE_CHECKING:
    from fastapi.routing import APIRouter

    from .container import Services

# Global registry - shared across all Services instances
_global_services: Services | None = None
_patched = False
_original_analyze_param: Any = None
_original_add_api_route: Any = None
_original_add_api_websocket_route: Any = None


def set_global_services(services: Services) -> None:
    """Set the global services container for injection."""
    global _global_services
    _global_services = services


def get_global_services() -> Services | None:
    """Get the global services container."""
    return _global_services


def _require_global_services() -> Services:
    services = _global_services
    if services is None:
        raise ServiceNotRegisteredError(
            "No service container configured. "
            "Create an AppBuilder before handling requests."
        )
    return services


def _is_injectable(annotation: type) -> bool:
    """Whether a parameter typed ``annotation`` should be injected.

    Protocols and abstract classes always are, so they work before they are
    registered. Concrete classes only once they are registered.
    """
    if is_potential_service_type(annotation):
        return True
    services = _global_services
    return services is not None and services.is_registered(annotation)


def _inject_endpoint(endpoint: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap an endpoint so its service parameters bypass ``Depends()``."""
    service_params = find_service_params(endpoint, _is_injectable)
    if not service_params:
        return endpoint
    return inject_services(endpoint, service_params, _require_global_services)


def _make_resolver(service_type: type) -> Callable[[], Awaitable[Any]]:
    """Create the request-time dependency that resolves ``service_type``.

    It is ``async def`` on purpose. FastAPI runs plain ``def`` dependencies
    in a threadpool, which costs a thread hop for every injected service on
    every request. Resolving is plain CPU work, so it runs directly on the
    event loop instead.
    """

    async def resolver() -> Any:
        return _require_global_services().resolve(service_type)

    return resolver


def _apply_patch() -> None:
    """Apply the FastAPI patches that make service parameters injectable.

    1. ``APIRouter.add_api_route`` / ``add_api_websocket_route``: wrap
       endpoints so their services are resolved directly (fast path)
    2. ``analyze_param``: turn service parameters FastAPI still sees (in
       ``Depends()`` functions, or endpoints that weren't wrapped) into
       ``Depends()`` on a resolver

    This allows routers to be defined before services are registered.
    """
    global _patched, _original_analyze_param
    global _original_add_api_route, _original_add_api_websocket_route
    if _patched:
        return

    try:
        from fastapi.dependencies import utils as dep_utils
        from fastapi.routing import APIRouter
        from pydantic_core import PydanticUndefined

        original_analyze_param = dep_utils.analyze_param
        original_add_api_route = APIRouter.add_api_route
        original_add_api_websocket_route = APIRouter.add_api_websocket_route

        # Takes only the arguments it changes and passes the rest through:
        # FastAPI renames the others between releases (e.g. is_path_param
        # became path_param_names).
        @functools.wraps(original_analyze_param)
        def patched_analyze_param(
            *,
            param_name: str,
            annotation: Any,
            value: Any,
            **kwargs: Any,
        ) -> Any:
            # Check if no default is set (inspect._empty, PydanticUndefined, or None)
            has_no_default = (
                value is None
                or value is PydanticUndefined
                or value is inspect.Parameter.empty
            )

            if (
                has_no_default
                and isinstance(annotation, type)
                and _is_injectable(annotation)
            ):
                # Look the service up at request time, so it can be
                # registered after the router was defined
                value = Depends(_make_resolver(annotation))
                # Change annotation to Any to avoid Pydantic validation
                annotation = Any

            return original_analyze_param(
                param_name=param_name,
                annotation=annotation,
                value=value,
                **kwargs,
            )

        @functools.wraps(original_add_api_route)
        def add_api_route(
            self: APIRouter,
            path: str,
            endpoint: Callable[..., Any],
            *args: Any,
            **kwargs: Any,
        ) -> None:
            original_add_api_route(
                self, path, _inject_endpoint(endpoint), *args, **kwargs
            )

        @functools.wraps(original_add_api_websocket_route)
        def add_api_websocket_route(
            self: APIRouter,
            path: str,
            endpoint: Callable[..., Any],
            *args: Any,
            **kwargs: Any,
        ) -> None:
            original_add_api_websocket_route(
                self, path, _inject_endpoint(endpoint), *args, **kwargs
            )

        dep_utils.analyze_param = patched_analyze_param
        APIRouter.add_api_route = add_api_route  # type: ignore[method-assign]
        APIRouter.add_api_websocket_route = add_api_websocket_route  # type: ignore[method-assign]

        _original_analyze_param = original_analyze_param
        _original_add_api_route = original_add_api_route
        _original_add_api_websocket_route = original_add_api_websocket_route
        _patched = True
    except Exception as e:
        # If patching fails, log a warning
        import warnings

        warnings.warn(
            f"Failed to patch FastAPI for automatic DI. "
            f"Use InjectableRouter instead. Error: {e}",
            stacklevel=2,
        )


def _reset_patch() -> None:
    """Reset the patch state (for testing).

    This restores the original FastAPI functions and clears the services.
    After calling this, _apply_patch() can be called again.
    """
    global _patched, _global_services, _original_analyze_param
    global _original_add_api_route, _original_add_api_websocket_route

    try:
        from fastapi.dependencies import utils as dep_utils
        from fastapi.routing import APIRouter
    except ImportError:
        pass
    else:
        if _original_analyze_param is not None:
            dep_utils.analyze_param = _original_analyze_param
        if _original_add_api_route is not None:
            APIRouter.add_api_route = _original_add_api_route  # type: ignore[method-assign]
        if _original_add_api_websocket_route is not None:
            APIRouter.add_api_websocket_route = _original_add_api_websocket_route  # type: ignore[method-assign]

    _patched = False
    _global_services = None
    _original_analyze_param = None
    _original_add_api_route = None
    _original_add_api_websocket_route = None


# Apply patch at module import time
# This ensures the patch is in place before any routers are defined
_apply_patch()
