"""Tests for endpoint wrapping."""

import inspect
from typing import Protocol

from fastapi_app_builder import Services
from fastapi_app_builder.wrapper import wrap_endpoint

from .conftest import GreetingService, IGreetingService


class TestWrapEndpoint:
    """Tests for the wrap_endpoint function.

    Service parameters are hidden from FastAPI (removed from the signature it
    reads) and resolved by the wrapper when the endpoint is called.
    """

    async def test_wraps_async_endpoint_with_service(
        self, services: Services
    ) -> None:
        services.add_singleton(IGreetingService, GreetingService)

        async def endpoint(
            name: str, greeting_service: IGreetingService
        ) -> dict:
            return {"message": greeting_service.greet(name)}

        wrapped = wrap_endpoint(endpoint, services)

        assert list(inspect.signature(wrapped).parameters) == ["name"]
        assert inspect.iscoroutinefunction(wrapped)
        assert await wrapped(name="World") == {"message": "Hello, World!"}

    def test_wraps_sync_endpoint_with_service(
        self, services: Services
    ) -> None:
        services.add_singleton(IGreetingService, GreetingService)

        def endpoint(name: str, greeting_service: IGreetingService) -> dict:
            return {"message": greeting_service.greet(name)}

        wrapped = wrap_endpoint(endpoint, services)

        assert list(inspect.signature(wrapped).parameters) == ["name"]
        assert not inspect.iscoroutinefunction(wrapped)
        assert wrapped(name="World") == {"message": "Hello, World!"}

    def test_returns_original_if_no_services(
        self, services: Services
    ) -> None:
        async def endpoint(name: str) -> dict:
            return {"name": name}

        wrapped = wrap_endpoint(endpoint, services)

        # Should return original function
        assert wrapped is endpoint

    def test_preserves_function_metadata(self, services: Services) -> None:
        services.add_singleton(IGreetingService, GreetingService)

        async def my_endpoint(greeting_service: IGreetingService) -> dict:
            """My endpoint docstring."""
            return {}

        wrapped = wrap_endpoint(my_endpoint, services)

        assert wrapped.__name__ == "my_endpoint"
        assert wrapped.__doc__ == "My endpoint docstring."
        assert inspect.signature(wrapped).return_annotation is dict

    async def test_handles_multiple_services(self, services: Services) -> None:
        class IAnotherService(Protocol):
            def process(self) -> str:
                ...

        class AnotherService:
            def process(self) -> str:
                return "processed"

        services.add_singleton(IGreetingService, GreetingService)
        services.add_singleton(IAnotherService, AnotherService)

        async def endpoint(
            greeting_service: IGreetingService,
            another_service: IAnotherService,
        ) -> dict:
            return {
                "greeting": greeting_service.greet("Test"),
                "processed": another_service.process(),
            }

        wrapped = wrap_endpoint(endpoint, services)

        assert list(inspect.signature(wrapped).parameters) == []
        assert await wrapped() == {
            "greeting": "Hello, Test!",
            "processed": "processed",
        }

    def test_preserves_non_service_parameters(
        self, services: Services
    ) -> None:
        services.add_singleton(IGreetingService, GreetingService)

        async def endpoint(
            user_id: int,
            name: str,
            greeting_service: IGreetingService,
            count: int = 1,
        ) -> dict:
            return {}

        wrapped = wrap_endpoint(endpoint, services)

        sig = inspect.signature(wrapped)
        assert list(sig.parameters) == ["user_id", "name", "count"]
        # Non-service params should keep their original defaults
        assert sig.parameters["count"].default == 1

    def test_does_not_wrap_twice(self, services: Services) -> None:
        services.add_singleton(IGreetingService, GreetingService)

        async def endpoint(greeting_service: IGreetingService) -> dict:
            return {}

        wrapped = wrap_endpoint(endpoint, services)

        assert wrap_endpoint(wrapped, services) is wrapped
