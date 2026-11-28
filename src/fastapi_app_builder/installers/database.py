from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession
    from sqlalchemy.orm import Session

    from ..builder import AppBuilder

_SQLALCHEMY_MISSING = (
    "SQLAlchemy is required for database support. "
    "Install with: pip install fastapi-app-builder[sqlalchemy]"
)
_ASYNC_SQLALCHEMY_MISSING = (
    "SQLAlchemy with asyncio support is required for async database support. "
    'Install with: pip install "sqlalchemy[asyncio]" plus an async driver '
    "such as asyncpg or aiosqlite"
)


class IDbSession(Protocol):
    """Protocol for database session interface."""

    def commit(self) -> None:
        """Commit the current transaction."""
        ...

    def rollback(self) -> None:
        """Rollback the current transaction."""
        ...

    def close(self) -> None:
        """Close the session."""
        ...


def install_database(connection_string: str) -> Callable[[AppBuilder], None]:
    """Create a database installer using SQLAlchemy.

    This installer configures SQLAlchemy with the provided connection string
    and registers a scoped ``Session``: one per request, closed when the
    request ends.

    Args:
        connection_string: Database connection URL

    Returns:
        Installer function for database setup

    Example:
        builder.install(install_database("postgresql://localhost/mydb"))

    Note:
        Requires sqlalchemy to be installed:
        `pip install fastapi-app-builder[sqlalchemy]`
    """

    def installer(builder: AppBuilder) -> None:
        try:
            from sqlalchemy import create_engine
        except ImportError as e:
            raise ImportError(_SQLALCHEMY_MISSING) from e

        install_database_with_engine(create_engine(connection_string))(builder)

    return installer


def install_database_with_engine(engine: Any) -> Callable[[AppBuilder], None]:
    """Create a database installer using an existing SQLAlchemy engine.

    Registers a scoped ``Session``: one per request, closed when the request
    ends.

    Args:
        engine: SQLAlchemy Engine instance

    Returns:
        Installer function for database setup

    Example:
        engine = create_engine("postgresql://localhost/mydb")
        builder.install(install_database_with_engine(engine))
    """

    def installer(builder: AppBuilder) -> None:
        try:
            from sqlalchemy.orm import Session, sessionmaker
        except ImportError as e:
            raise ImportError(_SQLALCHEMY_MISSING) from e

        session_factory = sessionmaker(bind=engine, expire_on_commit=False)
        builder.services.add_scoped_factory(
            Session, session_factory, dispose=_close_session
        )

    return installer


def install_async_database(connection_string: str) -> Callable[[AppBuilder], None]:
    """Create an async database installer using SQLAlchemy's asyncio extension.

    Registers a scoped ``AsyncSession``: one per request, closed (and its
    connection returned to the pool) when the request ends.

    Args:
        connection_string: Async database URL, e.g.
            ``postgresql+asyncpg://localhost/mydb`` or
            ``sqlite+aiosqlite:///app.db``

    Returns:
        Installer function for database setup

    Example:
        builder.install(install_async_database("postgresql+asyncpg://localhost/mydb"))

        @router.get("/users/{user_id}")
        async def get_user(user_id: int, session: AsyncSession):
            return await session.get(User, user_id)

    Note:
        Requires SQLAlchemy with asyncio support and an async driver:
        `pip install "sqlalchemy[asyncio]" asyncpg`
    """

    def installer(builder: AppBuilder) -> None:
        try:
            from sqlalchemy.ext.asyncio import create_async_engine
        except ImportError as e:
            raise ImportError(_ASYNC_SQLALCHEMY_MISSING) from e

        engine = create_async_engine(connection_string)
        install_async_database_with_engine(engine)(builder)

    return installer


def install_async_database_with_engine(
    engine: Any,
) -> Callable[[AppBuilder], None]:
    """Create an async database installer using an existing ``AsyncEngine``.

    Registers a scoped ``AsyncSession``: one per request, closed (and its
    connection returned to the pool) when the request ends.

    Args:
        engine: SQLAlchemy AsyncEngine instance

    Returns:
        Installer function for database setup

    Example:
        engine = create_async_engine("postgresql+asyncpg://localhost/mydb")
        builder.install(install_async_database_with_engine(engine))
    """

    def installer(builder: AppBuilder) -> None:
        try:
            from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
        except ImportError as e:
            raise ImportError(_ASYNC_SQLALCHEMY_MISSING) from e

        # Creating an AsyncSession is synchronous; it connects on first use
        session_factory = async_sessionmaker(bind=engine, expire_on_commit=False)
        builder.services.add_scoped_factory(
            AsyncSession, session_factory, dispose=_close_async_session
        )

    return installer


def _close_session(session: Session) -> None:
    session.close()


async def _close_async_session(session: AsyncSession) -> None:
    await session.close()
