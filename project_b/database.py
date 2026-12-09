"""PostgreSQL connections for the Trace and online evaluation repositories."""

from contextlib import contextmanager

from psycopg import ClientCursor
from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError

from .online_storage import OnlineStore
from .trace_store import TraceStore


SCHEMA_REVISION = "0001_centers"
TRACE_WRITE_LOCK = 204830101
ONLINE_WRITE_LOCK = 204830102


def pool(settings):
    if settings.database_url is None:
        raise ValueError("需要配置 PROJECT_B_DATABASE_URL。")
    return create_engine(
        settings.database_url.get_secret_value(),
        pool_pre_ping=True, pool_size=settings.database_pool_size,
        max_overflow=settings.database_pool_overflow,
        pool_timeout=settings.database_pool_timeout_seconds,
        hide_parameters=True,
        connect_args={"connect_timeout": 5, "cursor_factory": ClientCursor,
                      "options": "-c timezone=UTC -c lock_timeout=5000"},
        # The same repository projections parse JSON text for SQLite and PostgreSQL.
        json_deserializer=lambda value: value,
    )


def check_schema(engine):
    with engine.connect() as db:
        version = db.execute(text("SELECT version_num FROM alembic_version")).scalar_one_or_none()
        if version != SCHEMA_REVISION:
            raise RuntimeError("PostgreSQL 版本迁移未完成。")


def postgres_json_text(column, *path):
    return f"({column} #>> '{{{','.join(path)}}}')"


def postgres_json_kind(column, *path):
    return f"jsonb_typeof({column} #> '{{{','.join(path)}}}')"


class ResultRow:
    """Match the repository's positional and named result access."""

    def __init__(self, row):
        self.row = row

    def __getitem__(self, key):
        return self.row._mapping[key] if isinstance(key, str) else self.row[key]

    def __iter__(self):
        return iter(self.row)

    def keys(self):
        return self.row._mapping.keys()


class QueryResult:
    def __init__(self, result):
        self.result = result
        self.rowcount = result.rowcount

    def fetchone(self):
        row = self.result.fetchone()
        return None if row is None else ResultRow(row)

    def fetchall(self):
        return [ResultRow(row) for row in self.result.fetchall()]

    def __iter__(self):
        return (ResultRow(row) for row in self.result)


class RepositoryConnection:
    def __init__(self, connection):
        self.connection = connection

    def execute(self, sql, parameters=()):
        # Shared repository SQL uses qmark placeholders, with values bound by the driver.
        if parameters:
            sql = sql.replace("%", "%%").replace("?", "%s")
        return QueryResult(self.connection.exec_driver_sql(sql, tuple(parameters)))


@contextmanager
def open_transaction(engine, *, write_lock=None):
    with engine.connect() as connection:
        if write_lock is None:
            connection = connection.execution_options(isolation_level="REPEATABLE READ")
        with connection.begin():
            if write_lock is not None:
                connection.execute(text("SELECT pg_advisory_xact_lock(:lock)"), {"lock": write_lock})
            yield RepositoryConnection(connection)


class PostgresTraceStore(TraceStore):
    json_text = staticmethod(postgres_json_text)
    json_kind = staticmethod(postgres_json_kind)
    raw_evidence_bytes_sql = "octet_length(content::text)"
    storage_error = SQLAlchemyError

    def __init__(self, engine):
        self.engine = engine

    def connect(self, write=False, snapshot=False):
        return open_transaction(self.engine, write_lock=TRACE_WRITE_LOCK if write else None)


class PostgresOnlineStore(OnlineStore):
    json_text = staticmethod(postgres_json_text)

    def __init__(self, engine):
        self.engine = engine

    def connect(self, *, write=False, transaction=True):
        return open_transaction(self.engine, write_lock=ONLINE_WRITE_LOCK if write else None)
