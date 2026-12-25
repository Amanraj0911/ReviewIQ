"""Opt-in Docker test. Owns a new Compose project for every invocation."""
import os
import unittest
from uuid import uuid4

from reviewiq.postgres import DatabaseConfig, connection, health
from postgres_fixture import isolated_postgres


@unittest.skipUnless(os.getenv("REVIEWIQ_TEST_POSTGRES") == "1", "requires explicit Docker test opt-in")
class PostgresIntegrationTests(unittest.TestCase):
    def test_bootstrap_restart_and_existing_volume(self):
        with isolated_postgres() as (compose, start):
            self.assertEqual(health(), "healthy")
            marker = uuid4().hex
            with connection(DatabaseConfig.from_env()) as conn:
                self.assertEqual(conn.execute("SELECT current_database(), current_user").fetchone(),
                                 ("reviewiq_test", "reviewiq_test"))
                version, = conn.execute("SHOW server_version_num").fetchone()
                self.assertEqual(int(version) // 10000, 16)
                self.assertEqual(conn.execute("SELECT extversion FROM pg_extension WHERE extname = %s",
                                              ("vector",)).fetchone(), ("1.0.0",))
                conn.execute("CREATE TABLE phase3a_probe (marker text PRIMARY KEY)")
                conn.execute("INSERT INTO phase3a_probe VALUES (%s)", (marker,))

            compose("restart", "postgres")
            start()
            with connection(DatabaseConfig.from_env()) as conn:
                self.assertEqual(conn.execute("SELECT marker FROM phase3a_probe").fetchone(), (marker,))

            # Recreate the container on the same volume; the init hook runs only on first boot.
            compose("down")
            start()
            with connection(DatabaseConfig.from_env()) as conn:
                self.assertEqual(conn.execute("SELECT marker FROM phase3a_probe").fetchone(), (marker,))
            self.assertEqual(health(), "healthy")
            compose("exec", "-T", "postgres", "createdb", "-U", "reviewiq_test", "existing_test")
            os.environ["REVIEWIQ_PG_DATABASE"] = "existing_test"
            self.assertEqual(health(), "pgvector_unavailable")
            for _ in range(2):
                compose("exec", "-T", "postgres", "psql", "-X", "-v", "ON_ERROR_STOP=1",
                        "-U", "reviewiq_test", "-d", "existing_test",
                        "-f", "/docker-entrypoint-initdb.d/10-vector.sql")
                self.assertEqual(health(), "healthy")
