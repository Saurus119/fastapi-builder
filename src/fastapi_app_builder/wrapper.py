"""Inject services into endpoints without going through ``Depends()``.

FastAPI solves every ``Depends()`` parameter with its dependency machinery,
which costs several microseconds per parameter on every request. Instead, the
service parameters of an endpoint are hidden from FastAPI, and a thin wrapper
resolves all of them in one plain call right before the endpoint runs.
"""

from __future__ import annotations

import inspect
from collections.abc import Callable
from functools import wraps
from typing import Any, get_type_hints

from .container import ORIGINAL_ENDPOINT_ATTR, Services

_INJECTABLE_KINDS = (
    inspect.Parameter.POSITIONAL_OR_KEYWORD,
    inspect.Parameter.KEYWORD_ONLY,
)


def find_service_params(
    endpoint: Callable[..., Any],
    is_service: Callable[[type], bool],
) -> dict[str, type] | None:
    """Find the endpoint parameters to inject, as ``{name: service type}``.

    A parameter is injected when it has no default (or ``None``) and its
    annotation is a class that ``is_service`` accepts. Returns ``None`` if the
    endpoint can't be wrapped safely (not a plain function, or annotations
    that can't be evaluated); FastAPI then handles it as usual.
    """
    if hasattr(endpoint, ORIGINAL_ENDPOINT_ATTR):
        return {}  # Already wrapped, e.g. re-added by include_router()

    if not (inspect.isfunction(endpoint) or inspect.ismethod(endpoint)):
        return None

    try:
        signature = inspect.signature(endpoint)
        # include_extras keeps Annotated[...] intact, as FastAPI sees it
        hints = get_type_hints(endpoint, include_extras=True)
    except Exception:
        return None

    params: dict[str, type] = {}
    for name, param in signature.parameters.items():
        default = param.default
        if default is not inspect.Parameter.empty and default is not None:
            continue
        if param.kind not in _INJECTABLE_KINDS:
            continue
        hint = hints.get(name)
        if isinstance(hint, type) and is_service(hint):
            params[name] = hint
    return params


def inject_services(
    endpoint: Callable[..., Any],
    service_params: dict[str, type],
    get_services: Callable[[], Services],
) -> Callable[..., Any]:
    """Wrap ``endpoint`` so ``service_params`` are resolved, not FastAPI params.

    The wrapper's signature drops the service parameters, so FastAPI never
    sees them. ``get_services`` is called per request, which lets the
    container be configured after the route was defined.
    """
    signature = inspect.signature(endpoint)
    visible = [p for p in signature.parameters.values() if p.name not in service_params]
    injections = tuple(service_params.items())

    # Same rule FastAPI uses to decide whether to await the endpoint
    if inspect.iscoroutinefunction(inspect.unwrap(endpoint)):

        @wraps(endpoint)
        async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
            resolve = get_services().resolve
            for name, service_type in injections:
                kwargs[name] = resolve(service_type)
            return await endpoint(*args, **kwargs)

        wrapper: Callable[..., Any] = async_wrapper
    else:

        @wraps(endpoint)
        def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
            resolve = get_services().resolve
            for name, service_type in injections:
                kwargs[name] = resolve(service_type)
            return endpoint(*args, **kwargs)

        wrapper = sync_wrapper

    wrapper.__signature__ = signature.replace(parameters=visible)  # type: ignore[attr-defined]
    setattr(wrapper, ORIGINAL_ENDPOINT_ATTR, endpoint)
    return wrapper


def wrap_endpoint(
    endpoint: Callable[..., Any],
    services: Services,
) -> Callable[..., Any]:
    """Wrap an endpoint to inject the services registered in ``services``.

    Used by ``InjectableRouter``. Parameters whose type is registered are
    resolved directly instead of through FastAPI's ``Depends()``.
    """
    service_params = find_service_params(endpoint, services.is_registered)
    if not service_params:
        return endpoint
    return inject_services(endpoint, service_params, lambda: services)
