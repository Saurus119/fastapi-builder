from __future__ import annotations

from typing import TYPE_CHECKING

from .container import Services, get_request_scope

if TYPE_CHECKING:
    from starlette.types import ASGIApp, Receive, Scope, Send


class RequestScopeMiddleware:
    """Middleware that manages request-scoped dependency injection.

    Each HTTP request and each WebSocket connection gets its own scope, and its
    scoped services are disposed when it ends.

    This is a plain ASGI middleware rather than Starlette's
    ``BaseHTTPMiddleware``, which adds noticeable overhead to every request and
    returns from ``dispatch`` as soon as the response headers are sent. That
    disposed scoped services (such as DB sessions) while a streaming body or
    background tasks were still using them. Here the scope stays open until
    the whole response, background tasks included, has finished.

    Async dispose functions (such as ``AsyncSession.close``) are awaited.
    """

    def __init__(self, app: ASGIApp, services: Services) -> None:
        self.app = app
        self.services = services

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Handle request with scoped dependency injection context."""
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return

        scope_var = get_request_scope()
        instances: dict[type, object] = {}
        token = scope_var.set(instances)

        try:
            await self.app(scope, receive, send)
        finally:
            try:
                if instances:
                    # Dispose scoped services (close DB sessions, etc.)
                    await self.services.adispose_scope()
            finally:
                scope_var.reset(token)
