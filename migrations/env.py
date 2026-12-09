from alembic import context

from project_b.database import pool
from project_b.settings import Settings, load_local_env


def run_migrations():
    load_local_env()
    engine = pool(Settings())
    try:
        with engine.connect() as connection:
            context.configure(connection=connection)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


run_migrations()
