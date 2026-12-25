"""Offline PostgreSQL probe tests. No driver connection leaves the process."""
import os
import unittest
from unittest.mock import MagicMock, patch

import psycopg

from benchmark.postgres_fixture import isolated_postgres
from reviewiq.postgres import DatabaseConfig, DatabaseUnavailable, connection, health


class PostgresTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"REVIEWIQ_PG_PASSWORD": "synthetic-only"}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        connect = patch("reviewiq.postgres.psycopg.connect")
        self.connect = connect.start()
        self.addCleanup(connect.stop)
        self.conn = self.connect.return_value.__enter__.return_value

    def replies(self, *rows):
        self.conn.execute.side_effect = [
            row if isinstance(row, Exception) else MagicMock(**{"fetchone.return_value": row})
            for row in rows
        ]

    def test_empty_password_is_optional(self):
        os.environ["REVIEWIQ_PG_PASSWORD"] = ""
        self.assertEqual(health(), "not_configured")
        self.connect.assert_not_called()

    def test_isolated_fixture_uses_local_image_and_ignores_development_settings(self):
        with patch("benchmark.postgres_fixture.subprocess.run") as run, patch("builtins.print"):
            run.return_value = MagicMock(returncode=0, stdout="127.0.0.1:54321")
            with isolated_postgres() as (_, start):
                self.assertEqual(os.environ["REVIEWIQ_PG_DATABASE"], "reviewiq_test")
                self.assertNotEqual(os.environ["REVIEWIQ_PG_PASSWORD"], "synthetic-only")
                start()
        commands = [call.args[0] for call in run.call_args_list]
        starts = [args for args in commands if "up" in args]
        self.assertEqual(len(starts), 2)
        for args in starts:
            self.assertIn("--env-file", args)
            self.assertEqual(args[args.index("--pull")+1], "never")
        self.assertEqual(commands[-1][-1], "down")
        self.assertNotIn("--volumes", commands[-1])

    def test_configuration_and_driver_parameters(self):
        config = DatabaseConfig.from_env()
        self.assertEqual((config.host, config.port, config.dbname, config.user, config.timeout),
                         ("127.0.0.1", 5432, "reviewiq", "reviewiq", 5))
        self.assertNotIn(config.password, repr(config))
        os.environ.update(REVIEWIQ_PG_HOST="localhost", REVIEWIQ_PG_PORT="55432",
                          REVIEWIQ_PG_DATABASE="customdb", REVIEWIQ_PG_USER="customuser",
                          REVIEWIQ_PG_TIMEOUT="7")
        self.replies((1,), (1,), (5.0,))
        self.assertEqual(health(), "healthy")
        self.connect.assert_called_once_with(host="localhost", port=55432, dbname="customdb",
                                            user="customuser", password=config.password,
                                            connect_timeout=7, options="-c statement_timeout=5000")
        self.assertEqual(self.conn.execute.call_args_list[-1].args,
                         ("SELECT %s::vector <-> %s::vector", ("[1,1]", "[4,5]")))
        self.connect.return_value.__exit__.assert_called_once()

    def test_invalid_configuration_never_dials(self):
        for name, value in (("PORT", "0"), ("PORT", "65536"), ("PORT", "abc"),
                            ("TIMEOUT", "1"), ("TIMEOUT", "31"), ("HOST", "a,b"),
                            ("DATABASE", "x=y"), ("USER", "invalid role")):
            with self.subTest(name=name, value=value), patch.dict(os.environ, {"REVIEWIQ_PG_"+name: value}):
                self.assertEqual(health(), "invalid_configuration")
        self.connect.assert_not_called()

    def test_connection_error_is_sanitized(self):
        self.connect.side_effect = psycopg.OperationalError("synthetic-only")
        with self.assertRaisesRegex(DatabaseUnavailable, "^PostgreSQL operation failed[.]$"):
            with connection(DatabaseConfig.from_env()):
                self.fail("unreachable")
        self.assertEqual(health(), "database_unavailable")

    def test_read_and_vector_failures_close_connection(self):
        error = psycopg.OperationalError("synthetic-only")
        for rows, status in [
            ([(0,)], "database_unavailable"),
            ([error], "database_unavailable"),
            ([(1,), None], "pgvector_unavailable"),
            ([(1,), (1,), psycopg.ProgrammingError("synthetic-only")], "pgvector_unavailable"),
            ([(1,), (1,), error], "database_unavailable"),
            ([(1,), (1,), (0.0,)], "pgvector_unavailable"),
        ]:
            with self.subTest(status=status):
                self.replies(*rows)
                self.assertEqual(health(), status)
                self.connect.return_value.__exit__.assert_called_once()
                self.connect.return_value.__exit__.reset_mock()
