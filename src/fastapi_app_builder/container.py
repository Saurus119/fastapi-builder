from __future__ import annotations

import inspect
import logging
import threading
from abc import ABC, ABCMeta
from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Protocol, TypeGuard, TypeVar, get_type_hints

import anyio

from .exceptions import (
    CircularDependencyError,
    ScopeNotFoundError,
    ServiceNotRegisteredError,
)
from .lifetime import Lifetime

T = TypeVar("T")

logger = logging.getLogger(__name__)

# Context variable for request-scoped services
_request_scope: ContextVar[dict[type, object] | None] = ContextVar(
    "request_scope", default=None
)

# One annotated constructor parameter: (name, annotation, is_optional).
# Optional means it has a default or is *args/**kwargs, so it may stay unfilled.
_CtorParam = tuple[str, Any, bool]

_VAR_KINDS = (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD)

# typing.Protocol itself, typed loosely so comparing a class to it type-checks
# the same way under every mypy version
_PROTOCOL: Any = Protocol

# Set on endpoints wrapped for injection (see wrapper.py), pointing at the
# original function. Validation inspects the original, whose signature still
# lists the service parameters the wrapper hides from FastAPI.
ORIGINAL_ENDPOINT_ATTR = "__fastapi_app_builder_original__"


def get_request_scope() -> ContextVar[dict[type, object] | None]:
    """Get the request scope context variable."""
    return _request_scope


def _type_name(tp: object) -> str:
    return getattr(tp, "__name__", repr(tp))


def is_potential_service_type(annotation: Any) -> TypeGuard[type]:
    """Check if an annotation looks like a service interface.

    Protocols and abstract base classes are treated as injectable even before
    they are registered, so routers can be defined in any order. Abstract base
    classes only count when they declare abstract methods: ``Request`` and
    ``WebSocket`` (Mappings) and Pydantic models (``ABCMeta`` metaclass) are
    ABC subclasses too, but they are concrete and FastAPI handles them itself.
    """
    if not isinstance(annotation, type):
        return False

    # Protocol classes, or classes that explicitly implement one
    for base in annotation.__mro__:
        if getattr(base, "_is_protocol", False) and base is not _PROTOCOL:
            return True

    if isinstance(annotation, ABCMeta) or ABC in annotation.__mro__:
        # Built-in ABCs like Sequence and Mapping are not services
        module = getattr(annotation, "__module__", "")
        if module.startswith(("collections", "typing")):
            return False
        return inspect.isabstract(annotation)

    return False


def _inspect_constructor(impl: type) -> tuple[_CtorParam, ...]:
    """Read the annotated parameters of ``impl.__init__``."""
    init = impl.__init__  # type: ignore[misc]
    try:
        hints = get_type_hints(init)
    except Exception:
        return ()

    try:
        parameters = dict(inspect.signature(init).parameters)
    except (TypeError, ValueError):
        parameters = {}

    params: list[_CtorParam] = []
    for name, hint in hints.items():
        if name == "return":
            continue
        param = parameters.get(name)
        optional = param is not None and (
            param.default is not inspect.Parameter.empty or param.kind in _VAR_KINDS
        )
        params.append((name, hint, optional))
    return tuple(params)


class _ResolutionState(threading.local):
    """Per-thread stack of services under construction, for cycle detection.

    It has to be per thread: sync endpoints and ``resolve()`` calls run in
    FastAPI's threadpool, and a shared stack made concurrent resolutions of
    the same service look like a cycle.
    """

    def __init__(self) -> None:
        self.stack: list[type] = []


@dataclass
class ServiceDescriptor:
    """Describes a registered service."""

    interface: type
    implementation: type | None
    factory: Callable[[], object] | None
    lifetime: Lifetime
    # Cleanup function; may be async (e.g. AsyncSession.close)
    dispose: Callable[[object], object] | None = None


class Services:
    """Dependency injection container."""

    def __init__(self) -> None:
        self._registrations: dict[type, ServiceDescriptor] = {}
        self._singletons: dict[type, object] = {}
        # Reentrant: creating one singleton may resolve another
        self._singleton_lock = threading.RLock()
        self._resolution = _ResolutionState()
        # Constructor parameters per implementation class. Annotations never
        # change, so get_type_hints() runs once per class, not once per instance.
        self._ctor_params: dict[type, tuple[_CtorParam, ...]] = {}
        # Interfaces registered with a dispose function, so requests whose
        # scope holds none of them skip the disposal scan entirely
        self._disposable: set[type] = set()

    def _register(self, descriptor: ServiceDescriptor) -> Services:
        interface = descriptor.interface
        self._registrations[interface] = descriptor
        if descriptor.dispose is not None:
            self._disposable.add(interface)
        else:
            self._disposable.discard(interface)
        return self

    # Registration methods
    def add_singleton(
        self,
        interface: type[T],
        implementation: type[T] | None = None,
    ) -> Services:
        """Register a singleton service (one instance per application)."""
        return self._register(
            ServiceDescriptor(
                interface=interface,
                implementation=implementation,
                factory=None,
                lifetime=Lifetime.SINGLETON,
            )
        )

    def add_scoped(
        self,
        interface: type[T],
        implementation: type[T] | None = None,
    ) -> Services:
        """Register a scoped service (one instance per request)."""
        return self._register(
            ServiceDescriptor(
                interface=interface,
                implementation=implementation,
                factory=None,
                lifetime=Lifetime.SCOPED,
            )
        )

    def add_transient(
        self,
        interface: type[T],
        implementation: type[T] | None = None,
    ) -> Services:
        """Register a transient service (new instance every time)."""
        return self._register(
            ServiceDescriptor(
                interface=interface,
                implementation=implementation,
                factory=None,
                lifetime=Lifetime.TRANSIENT,
            )
        )

    def add_singleton_factory(
        self,
        interface: type[T],
        factory: Callable[[], T],
    ) -> Services:
        """Register a singleton service using a factory function."""
        return self._register(
            ServiceDescriptor(
                interface=interface,
                implementation=None,
                factory=factory,
                lifetime=Lifetime.SINGLETON,
            )
        )

    def add_scoped_factory(
        self,
        interface: type[T],
        factory: Callable[[], T],
        dispose: Callable[[T], object] | None = None,
    ) -> Services:
        """Register a scoped service using a factory function.

        Args:
            interface: The service type/interface
            factory: Function that creates the service instance
            dispose: Optional cleanup function called when request ends.
                It may be async, or return an awaitable: the request scope
                middleware awaits it.

        Example:
            # DB session with automatic cleanup
            builder.services.add_scoped_factory(
                Session,
                factory=SessionLocal,
                dispose=lambda s: s.close()
            )

            # Works the same for async sessions, whose close() is async
            builder.services.add_scoped_factory(
                AsyncSession,
                factory=async_session_factory,
                dispose=lambda s: s.close()
            )
        """
        return self._register(
            ServiceDescriptor(
                interface=interface,
                implementation=None,
                factory=factory,
                lifetime=Lifetime.SCOPED,
                dispose=dispose,  # type: ignore[arg-type]
            )
        )

    def add_transient_factory(
        self,
        interface: type[T],
        factory: Callable[[], T],
    ) -> Services:
        """Register a transient service using a factory function."""
        return self._register(
            ServiceDescriptor(
                interface=interface,
                implementation=None,
                factory=factory,
                lifetime=Lifetime.TRANSIENT,
            )
        )

    def install(self, installer: Callable[[Services], None]) -> Services:
        """Apply an installer function to register services.

        Installers are functions that take a Services container and register
        services. This allows organizing registrations into reusable modules.

        Args:
            installer: Function that registers services

        Returns:
            Self for method chaining

        Example:
            # repositories.py
            def install_repositories(services: Services) -> None:
                services.add_scoped(IUserRepository, UserRepository)
                services.add_scoped(IProductRepository, ProductRepository)

            # services.py
            def install_services(services: Services) -> None:
                services.add_scoped(IUserService, UserService)
                services.add_scoped(IOrderService, OrderService)

            # main.py
            builder = AppBuilder()
            builder.services.install(install_repositories)
            builder.services.install(install_services)
        """
        installer(self)
        return self

    # Resolution
    def is_registered(self, interface: type) -> bool:
        """Check if a service is registered."""
        return interface in self._registrations

    def resolve(self, interface: type[T]) -> T:
        """Resolve a service instance."""
        descriptor = self._registrations.get(interface)
        if descriptor is None:
            raise ServiceNotRegisteredError(interface)

        match descriptor.lifetime:
            case Lifetime.SINGLETON:
                return self._resolve_singleton(descriptor)  # type: ignore[return-value]
            case Lifetime.SCOPED:
                return self._resolve_scoped(descriptor)  # type: ignore[return-value]
            case Lifetime.TRANSIENT:
                return self._resolve_transient(descriptor)  # type: ignore[return-value]

        raise ValueError(f"Unknown lifetime: {descriptor.lifetime}")

    def _resolve_singleton(self, descriptor: ServiceDescriptor) -> object:
        """Resolve a singleton service."""
        interface = descriptor.interface
        if interface in self._singletons:
            return self._singletons[interface]

        # Threads can race to create the same singleton; only one may win
        with self._singleton_lock:
            if interface not in self._singletons:
                self._singletons[interface] = self._create_instance(descriptor)
            return self._singletons[interface]

    def _resolve_scoped(self, descriptor: ServiceDescriptor) -> object:
        """Resolve a scoped service."""
        scope = _request_scope.get()
        if scope is None:
            raise ScopeNotFoundError()

        interface = descriptor.interface
        if interface in scope:
            return scope[interface]
        instance = self._create_instance(descriptor)
        scope[interface] = instance
        return instance

    def _resolve_transient(self, descriptor: ServiceDescriptor) -> object:
        """Resolve a transient service."""
        return self._create_instance(descriptor)

    def _constructor_params(self, impl: type) -> tuple[_CtorParam, ...]:
        """Get the annotated constructor parameters of ``impl`` (cached)."""
        params = self._ctor_params.get(impl)
        if params is None:
            params = self._ctor_params[impl] = _inspect_constructor(impl)
        return params

    def _create_instance(self, descriptor: ServiceDescriptor) -> object:
        """Create a new instance of a service."""
        interface = descriptor.interface
        stack = self._resolution.stack

        # Check for circular dependencies
        if interface in stack:
            raise CircularDependencyError([*stack, interface])

        stack.append(interface)
        try:
            if descriptor.factory:
                return descriptor.factory()

            impl = descriptor.implementation or interface

            # Resolve constructor dependencies that are registered services
            registrations = self._registrations
            kwargs = {
                name: self.resolve(hint)
                for name, hint, _ in self._constructor_params(impl)
                if hint in registrations
            }
            return impl(**kwargs)
        finally:
            stack.pop()

    # Validation
    def validate(self) -> list[str]:
        """Validate all registrations and return list of errors."""
        errors: list[str] = []

        for _interface, descriptor in self._registrations.items():
            if descriptor.factory:
                # Can't validate factory dependencies
                continue

            impl = descriptor.implementation or descriptor.interface
            errors.extend(self._validate_dependencies(impl, chain=[]))

        return errors

    def validate_endpoint(self, func: Callable[..., object]) -> list[str]:
        """Validate that all injected dependencies for an endpoint are available.

        Only parameters the library would inject are checked: a Protocol or
        abstract-class annotation with no default (or ``None``). Everything
        else (``Request``, ``UUID``, enums, Pydantic bodies, explicit
        ``Depends()``) is left to FastAPI.
        """
        errors: list[str] = []
        func = getattr(func, ORIGINAL_ENDPOINT_ATTR, func)

        try:
            # include_extras keeps Annotated[...] intact, as FastAPI sees it
            hints = get_type_hints(func, include_extras=True)
            parameters = inspect.signature(func).parameters
        except Exception:
            return errors

        for name, param in parameters.items():
            # The patch injects only into params without a default (or = None)
            default = param.default
            if default is not inspect.Parameter.empty and default is not None:
                continue
            hint = hints.get(name)
            if is_potential_service_type(hint) and not self.is_registered(hint):
                errors.append(
                    f"Endpoint '{func.__name__}' requires "
                    f"'{hint.__name__}' which is not registered"
                )

        return errors

    def _validate_dependencies(
        self,
        impl: type,
        chain: list[type],
    ) -> list[str]:
        """Validate dependencies recursively."""
        errors: list[str] = []

        if impl in chain:
            cycle = " -> ".join(t.__name__ for t in [*chain, impl])
            return [f"Circular dependency: {cycle}"]

        for _name, hint, optional in self._constructor_params(impl):
            if not self._is_injectable_type(hint):
                continue

            descriptor = self._registrations.get(hint)
            if descriptor is None:
                # A parameter with a default can stay unfilled
                if not optional:
                    errors.append(
                        f"Service '{impl.__name__}' requires "
                        f"'{hint.__name__}' which is not registered"
                    )
                continue

            if descriptor.factory:
                # Can't validate factory dependencies further
                continue
            dep_impl = descriptor.implementation or hint
            errors.extend(self._validate_dependencies(dep_impl, [*chain, impl]))

        return errors

    def _is_injectable_type(self, hint: type) -> bool:
        """Check if a type hint represents an injectable service."""
        # Skip primitives and common types
        skip = {str, int, float, bool, list, dict, set, tuple, type(None)}
        if hint in skip:
            return False

        # Skip generic types
        origin = getattr(hint, "__origin__", None)
        if origin is not None:
            return False

        # Skip Pydantic models (have model_fields attribute)
        if hasattr(hint, "model_fields"):
            return False

        # Check if it's a class (not a primitive or generic)
        if not isinstance(hint, type):
            return False

        return True

    # Scope management
    def dispose_scope(self) -> None:
        """Dispose all scoped services in the current request.

        This calls the dispose function for any scoped services that have one.
        Async dispose functions can't be awaited here and are skipped with an
        error logged: use ``adispose_scope()``, as the middleware does.
        """
        for interface, dispose, instance in self._pending_disposals():
            try:
                result = dispose(instance)
                if inspect.isawaitable(result):
                    if inspect.iscoroutine(result):
                        result.close()  # Avoid "never awaited" warnings
                    logger.error(
                        "Dispose function of scoped service %s is async; "
                        "use adispose_scope() to await it",
                        _type_name(interface),
                    )
            except Exception:
                # Log but don't fail - cleanup should be best-effort
                logger.exception(
                    "Failed to dispose scoped service %s", _type_name(interface)
                )

    async def adispose_scope(self) -> None:
        """Dispose all scoped services in the current request, awaiting async
        dispose functions (such as ``AsyncSession.close``).

        The request scope middleware calls this when each request ends.
        """
        for interface, dispose, instance in self._pending_disposals():
            try:
                result = dispose(instance)
                if inspect.isawaitable(result):
                    # Shielded so a cancelled request (client gone, timeout)
                    # still finishes cleanup instead of leaking a connection
                    with anyio.CancelScope(shield=True):
                        await result
            except Exception:
                # Log but don't fail - cleanup should be best-effort
                logger.exception(
                    "Failed to dispose scoped service %s", _type_name(interface)
                )

    def _pending_disposals(
        self,
    ) -> list[tuple[type, Callable[[object], object], object]]:
        """Scoped instances in the current request that have a dispose function.

        Returned in reverse creation order, so a service is disposed before the
        services it depends on (e.g. a repository before its DB session).
        """
        scope = _request_scope.get()
        disposable = self._disposable
        if not scope or not disposable:
            return []

        disposals = []
        for interface, instance in reversed(scope.items()):
            if interface not in disposable:
                continue
            dispose = self._registrations[interface].dispose
            if dispose is not None:
                disposals.append((interface, dispose, instance))
        return disposals

    # Testing helpers
    def clear(self) -> None:
        """Clear all registrations and cached instances."""
        self._registrations.clear()
        self._singletons.clear()
        self._ctor_params.clear()
        self._disposable.clear()
        self._resolution.stack.clear()

    def get_registration(self, interface: type) -> ServiceDescriptor | None:
        """Get the registration for a service (for testing/introspection)."""
        return self._registrations.get(interface)
