from alembic import context

from app.db import get_engine
from app.models import Base


def run(connection) -> None:
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()


# Tests pass their own connection; the command line uses DATABASE_URL.
provided = context.config.attributes.get("connection")
if provided is not None:
    run(provided)
else:
    with get_engine().connect() as connection:
        run(connection)
