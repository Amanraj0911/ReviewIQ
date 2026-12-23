"""Apply the versioned knowledge-base migrations explicitly in one transaction."""
import hashlib
from pathlib import Path
import re

from dotenv import load_dotenv

from .postgres import DatabaseConfig, DatabaseUnavailable, connection

ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS = ROOT / "infra" / "postgres" / "migrations"


class MigrationError(Exception):
    pass


def migration_files(directory):
    migrations = []
    for version, path in enumerate(sorted(directory.glob("*.sql")), 1):
        if not re.fullmatch(rf"{version:03d}_[a-z0-9_]+\.sql", path.name):
            raise MigrationError("Expected consecutively numbered SQL migrations.")
        sql = path.read_text(encoding="utf-8")
        migrations.append((version, path.name, hashlib.sha256(sql.encode()).hexdigest(), sql))
    if not migrations:
        raise MigrationError("Migration files unavailable.")
    return migrations


def migrate(config, directory=MIGRATIONS):
    migrations = migration_files(directory)
    with connection(config) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(%s)", (0x5249514B42,))
        conn.execute("CREATE SCHEMA IF NOT EXISTS reviewiq_kb")
        conn.execute("SET LOCAL search_path TO reviewiq_kb, public")
        conn.execute("""CREATE TABLE IF NOT EXISTS reviewiq_kb.schema_migrations (
            version integer PRIMARY KEY, filename text NOT NULL, checksum text NOT NULL,
            applied_at timestamptz NOT NULL DEFAULT now())""")
        applied = conn.execute("""SELECT version, filename, checksum
            FROM reviewiq_kb.schema_migrations ORDER BY version""").fetchall()
        if applied != [m[:3] for m in migrations[:len(applied)]]:
            raise MigrationError("Applied migration history differs from the available files.")
        for version, name, checksum, sql in migrations[len(applied):]:
            conn.execute(sql)
            conn.execute("""INSERT INTO reviewiq_kb.schema_migrations (version, filename, checksum)
                VALUES (%s, %s, %s)""", (version, name, checksum))
    return len(migrations) - len(applied)


def main():
    load_dotenv(ROOT / ".env")
    try:
        config = DatabaseConfig.from_env()
        if config is None:
            raise MigrationError("PostgreSQL is not configured.")
        count = migrate(config)
    except (MigrationError, DatabaseUnavailable, ValueError, OSError) as error:
        print(str(error) if isinstance(error, MigrationError) else "Knowledge base migration failed.")
        return 1
    print(f"Applied {count} knowledge base migration(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
