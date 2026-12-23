"""Offline validation and database-boundary tests."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from reviewiq.knowledge import (KnowledgeError, KnowledgeStore, content_bytes, git_path,
                                json_object, transaction, validate_chunk)
from reviewiq.migrate import MigrationError, migration_files


class KnowledgeTests(unittest.TestCase):
    def test_paths_and_utf8(self):
        for path in ("", "/a", "a/../b", "a/./b", "a//b", "a/", "c:/a", "a\\b"):
            with self.subTest(path=path), self.assertRaises(KnowledgeError):
                git_path(path)
        self.assertEqual(git_path("src/Foo.py"), "src/Foo.py")
        self.assertEqual(content_bytes("café\r\n"), b"caf\xc3\xa9\r\n")
        for content in ("x\0b", "\ud800", b"x"):
            with self.assertRaises(KnowledgeError):
                content_bytes(content)

    def test_line_convention(self):
        validate_chunk("first\r\n\r\nthird\r\n", 2, 3, "\nthird")
        validate_chunk("", 1, 1, "")
        validate_chunk("a\rb", 1, 1, "a\rb")
        for start, end, value in ((1,1,"a"), (0,2,"abc"), (2,1,""), (1,2,"abc\n"), (True,1,"abc")):
            with self.assertRaises(KnowledgeError):
                validate_chunk("abc\n", start, end, value)

    def test_invalid_identities_never_written(self):
        db = MagicMock()
        kb = KnowledgeStore(db)
        calls = [
            lambda: kb.put_repository(1.5, "x", "y"),
            lambda: kb.put_revision(1, "main"),
            lambda: kb.put_revision(1, "abc1234"),
            lambda: kb.register_model("x", " ", 2),
            lambda: kb.register_model("x", "1", 1.5),
            lambda: kb.put_chunk(1, "v1", -1, 1, 1, "synthetic"),
            lambda: kb.fail_run(1, "synthetic sensitive details"),
            lambda: kb.put_embedding(1, 1, [float("nan")]),
            lambda: kb.put_embedding(1, 1, [True]),
            lambda: kb.put_embedding(1, 1, [1e300]),
            lambda: json_object({"option": float("inf")}),
            lambda: json_object({1: "one"}),
        ]
        for call in calls:
            with self.assertRaises(KnowledgeError) as error:
                call()
            self.assertNotIn("synthetic sensitive details", str(error.exception))
        db.execute.assert_not_called()

    def test_content_parameterization_and_conflict(self):
        conn = MagicMock()
        store = KnowledgeStore(conn)
        conn.execute.return_value.fetchone.side_effect = [
            {"id": 10}, {"status":"running", "revision_id":10}, None,
        ]
        with self.assertRaises(KnowledgeError) as error:
            store.put_file(2, "a.py", "synthetic ' private line")
        sql, params = conn.execute.call_args.args
        self.assertNotIn("private line", sql)
        self.assertIn("synthetic ' private line", params)
        self.assertNotIn("private line", str(error.exception))

    def test_transaction_propagates_conflicts_to_connection_context(self):
        with patch("reviewiq.knowledge.connection") as connect:
            with self.assertRaises(KnowledgeError), transaction(object()):
                raise KnowledgeError("rollback")
            self.assertIs(connect.return_value.__exit__.call_args.args[0], KnowledgeError)

    def test_migration_fingerprint_and_sequence(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            with self.assertRaises(MigrationError):
                migration_files(directory)
            first = directory / "001_one.sql"
            first.write_bytes(b"SELECT 1;\r\n")
            original = migration_files(directory)
            first.write_bytes(b"SELECT 1;\n")
            self.assertEqual(migration_files(directory), original)
            (directory / "003_gap.sql").touch()
            with self.assertRaises(MigrationError):
                migration_files(directory)
