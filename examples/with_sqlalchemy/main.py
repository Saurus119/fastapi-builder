"""SQLAlchemy example of fastapi-app-builder usage.

This example demonstrates:
- Database integration with SQLAlchemy
- Repository pattern
- Service layer
- Clean controllers with no Depends()

Run with: uvicorn examples.with_sqlalchemy.main:app --reload

Note: Requires sqlalchemy to be installed:
    pip install fastapi-app-builder[sqlalchemy]
"""

from sqlalchemy import create_engine

from fastapi_app_builder import AppBuilder
from fastapi_app_builder.installers import install_database_with_engine

from .controllers import router as user_router
from .models import Base
from .repositories import IUserRepository, UserRepository
from .services import IUserService, UserService

# Database setup
DATABASE_URL = "sqlite:///./example.db"
engine = create_engine(DATABASE_URL, connect_args={"check_same_thread": False})

# Create tables
Base.metadata.create_all(bind=engine)


# Installer functions for modular configuration
def install_repositories(builder: AppBuilder) -> None:
    """Configure repository services."""
    builder.services.add_scoped(IUserRepository, UserRepository)


def install_services(builder: AppBuilder) -> None:
    """Configure application services."""
    builder.services.add_scoped(IUserService, UserService)


# Build application
builder = AppBuilder()

# Configure
builder.with_title("SQLAlchemy Example API")
builder.with_version("1.0.0")
builder.with_description(
    "Example demonstrating fastapi-app-builder with SQLAlchemy"
)

# Install components. The database installer registers a scoped Session:
# one per request, closed when the request ends.
builder.install(install_database_with_engine(engine))
builder.install(install_repositories)
builder.install(install_services)

# Configure CORS for frontend development
builder.install_cors(
    origins=["http://localhost:3000"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Add controllers
builder.add_controller(user_router)

# Build the app
app = builder.build()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)
