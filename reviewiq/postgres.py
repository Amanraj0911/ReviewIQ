"""Optional PostgreSQL connectivity and read-only operator health check."""
from contextlib import contextmanager
from dataclasses import dataclass, field
import math
import os
from pathlib import Path
import re

from dotenv import load_dotenv
import psycopg


@dataclass(frozen=True)
class DatabaseConfig:
    host: str
    port: int
    dbname: str
    user: str
    password: str = field(repr=False)
    timeout: int

    @classmethod
    def from_env(cls):
        password = os.getenv("REVIEWIQ_PG_PASSWORD", "")
        if not password:
            return None
        host = os.getenv("REVIEWIQ_PG_HOST") or "127.0.0.1"
        dbname = os.getenv("REVIEWIQ_PG_DATABASE") or "reviewiq"
        user = os.getenv("REVIEWIQ_PG_USER") or "reviewiq"
        try:
            port = int(os.getenv("REVIEWIQ_PG_PORT") or 5432)
            timeout = int(os.getenv("REVIEWIQ_PG_TIMEOUT") or 5)
        except ValueError:
            raise ValueError("Invalid PostgreSQL port or timeout.") from None
        if not 1 <= port <= 65535 or not 2 <= timeout <= 30:
            raise ValueError("Invalid PostgreSQL port or timeout.")
        if not re.fullmatch(r"[a-zA-Z0-9:.\-]+", host):
            raise ValueError("Expected one PostgreSQL host.")
        if not all(re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]{0,62}", name) for name in (dbname, user)):
            raise ValueError("Invalid PostgreSQL database or role name.")
        return cls(host, port, dbname, user, password, timeout)


class DatabaseUnavailable(Exception):
    """Public error with no driver message or connection parameters."""


@contextmanager
def connection(config):
    try:
        with psycopg.connect(host=config.host, port=config.port, dbname=config.dbname,
                             user=config.user, password=config.password, connect_timeout=config.timeout,
                             options="-c statement_timeout=5000") as conn:
            yield conn
    except psycopg.Error:
        raise DatabaseUnavailable("PostgreSQL operation failed.") from None


def health():
    try:
        config = DatabaseConfig.from_env()
    except ValueError:
        return "invalid_configuration"
    if config is None:
        return "not_configured"
    try:
        with connection(config) as conn:
            if conn.execute("SELECT 1").fetchone() != (1,):
                return "database_unavailable"
            installed = conn.execute("SELECT 1 FROM pg_catalog.pg_extension WHERE extname = %s",
                                     ("vector",)).fetchone()
            if not installed:
                return "pgvector_unavailable"
            # The L2 distance between these two points is exactly five.
            try:
                distance, = conn.execute("SELECT %s::vector <-> %s::vector",
                                         ("[1,1]", "[4,5]")).fetchone()
            except psycopg.OperationalError:
                raise
            except psycopg.Error:
                return "pgvector_unavailable"
            return "healthy" if math.isclose(distance, 5.0) else "pgvector_unavailable"
    except DatabaseUnavailable:
        return "database_unavailable"


if __name__ == "__main__":
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    status = health()
    print(status)
    raise SystemExit(0 if status == "healthy" else 1)
