"""Real storage and migration regressions using only a new isolated Docker cluster."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import shutil
import tempfile
from threading import Barrier
import unittest
from uuid import uuid4

from postgres_fixture import isolated_postgres
from reviewiq.knowledge import KnowledgeError, transaction
from reviewiq.migrate import MIGRATIONS, MigrationError, migrate
from reviewiq.postgres import DatabaseConfig, DatabaseUnavailable, connection


@unittest.skipUnless(os.getenv("REVIEWIQ_TEST_POSTGRES") == "1", "requires explicit Docker test opt-in")
class KnowledgeIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture = isolated_postgres()
        fixture.__enter__()
        cls.addClassCleanup(fixture.__exit__, None, None, None)
        cls.config = DatabaseConfig.from_env()
        barrier = Barrier(2)

        def install(_):
            barrier.wait(timeout=10)
            return migrate(cls.config)

        with ThreadPoolExecutor(2) as pool:
            cls.installed = sorted(pool.map(install, range(2)))

    def setup_revision(self, kb, external_id, sha="a"*40):
        repo = kb.put_repository(external_id, "example", "fixture")
        revision = kb.put_revision(repo, sha)
        return repo, revision, kb.start_run(revision)

    def test_migrations_and_atomic_failure(self):
        count = len(list(MIGRATIONS.glob("*.sql")))
        self.assertEqual(self.installed, [0, count])
        self.assertEqual(migrate(self.config), 0)
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            for sql in MIGRATIONS.glob("*.sql"):
                shutil.copyfile(sql, directory / sql.name)
            copy = directory / "001_knowledge_base.sql"
            (directory / f"{count+1:03}_probe.sql").write_text("CREATE TABLE migration_probe(id int)")
            (directory / f"{count+2:03}_failure.sql").write_text("SELECT missing_probe_column")
            with self.assertRaises(DatabaseUnavailable):
                migrate(self.config, directory)
            with connection(self.config) as conn:
                self.assertEqual(conn.execute("SELECT to_regclass('reviewiq_kb.migration_probe')").fetchone(), (None,))
                self.assertEqual(conn.execute("SELECT count(*) FROM reviewiq_kb.schema_migrations").fetchone(), (count,))
            copy.write_text("SELECT 1")
            with self.assertRaises(MigrationError):
                migrate(self.config, directory)

    def test_rename_isolation_and_source_fidelity(self):
        content = "alpha\r\n\r\ncafé\r\n"
        with transaction(self.config) as kb:
            repo, rev, run = self.setup_revision(kb, 11)
            self.assertEqual(kb.put_repository(11, "moved", "renamed"), repo)
            other, other_rev, other_run = self.setup_revision(kb, 12)
            next_rev = kb.put_revision(repo, "b"*40)
            next_run = kb.start_run(next_rev)
            ids = [kb.put_file(r, "s.py", text) for r, text in
                   ((run, content), (other_run, "other"), (next_run, "later"))]
            self.assertEqual(len(set(ids)), 3)
            self.assertEqual(kb.put_file(run, "s.py", content), ids[0])
            self.assertEqual(kb.revision(other, "a"*40)["id"], other_rev)
        with transaction(self.config) as kb:
            self.assertEqual(kb.repository(11)["owner"], "moved")
            self.assertEqual(kb.revision(repo, "A"*40)["id"], rev)
            file = kb.file(rev, "s.py")
            self.assertEqual((file["content"], file["size_bytes"], file["content_hash"]),
                             (content, len(content.encode()), hashlib.sha256(content.encode()).hexdigest()))
            self.assertEqual(kb.file(next_rev, "s.py")["content"], "later")
            self.assertEqual(kb.file(other_rev, "s.py")["content"], "other")
        with self.assertRaises(KnowledgeError), transaction(self.config) as kb:
            kb.put_file(run, "rollback.py", "synthetic")
            kb.put_file(run, "s.py", content.replace("\r", ""))
        with transaction(self.config) as kb:
            self.assertIsNone(kb.file(rev, "rollback.py"))
            self.assertEqual(kb.file(rev, "s.py")["content"], content)
        with self.assertRaises(KnowledgeError), transaction(self.config) as kb:
            kb.put_revision(repo, "a"*40, {"different": True})

    def test_chunk_provenance_and_model_compatibility(self):
        with transaction(self.config) as kb:
            _, _, run = self.setup_revision(kb, 20)
            file = kb.put_file(run, "src/a", "x\r\ny\r\n")
            args = (file, "manual-v1", 0, 1, 2, "x\ny")
            chunk = kb.put_chunk(*args)
            self.assertEqual(chunk, kb.put_chunk(*args))
            self.assertEqual(kb.chunk(file, "manual-v1", 0)["content"], "x\ny")
            with self.assertRaises(KnowledgeError):
                kb.put_chunk(file, "manual-v1", 0, 1, 1, "x")
            for start, end, value in [(0,1,"x"), (1,3,"x\ny"), (1,2,"y")]:
                with self.assertRaises(KnowledgeError):
                    kb.put_chunk(file, "manual-v1", 1, start, end, value)
            model = kb.register_model("toy", "v1", 2, {"norm": True})
            self.assertEqual(model, kb.register_model("toy", "v1", 2, {"norm": True}))
            models = [model, kb.register_model("toy", "v2", 2, {"norm": True}),
                      kb.register_model("toy", "v1", 3, {"norm": True}),
                      kb.register_model("toy", "v1", 2, {"norm": False})]
            self.assertEqual(len(set(models)), 4)
            kb.put_embedding(chunk, model, [1,0])
            kb.put_embedding(chunk, model, [1,0])
            kb.put_embedding(chunk, models[2], [1,0,1])
            self.assertIsNone(kb.embedding(chunk, models[1]))
            with self.assertRaises(KnowledgeError):
                kb.put_embedding(chunk, model, [0,1])
            with self.assertRaises(KnowledgeError):
                kb.put_embedding(chunk, model, [1])
        with transaction(self.config) as kb:
            self.assertEqual(kb.embedding(chunk, model), [1,0])
            self.assertEqual(kb.embedding(chunk, models[2]), [1,0,1])
        for dimensions in (1, 2):
            with self.assertRaises(DatabaseUnavailable), connection(self.config) as conn:
                conn.execute("""INSERT INTO reviewiq_kb.chunk_embeddings(chunk_id,model_id,dimensions,embedding)
                    VALUES (%s,%s,%s,%s::vector)""", (chunk, models[1], dimensions, "[1]"))

    def test_run_lifecycle_and_manifests(self):
        with transaction(self.config) as kb:
            repo = kb.put_repository(30, "example", "runs")
            rev = kb.put_revision(repo, "c"*64)
            self.assertEqual(kb.revision(repo, "c"*64)["status"], "pending")
            request = uuid4()
            run = kb.start_run(rev, request)
            self.assertEqual(kb.start_run(rev, request), run)
            with self.assertRaises(KnowledgeError):
                kb.start_run(rev)
            file = kb.put_file(run, "a", "first")
            kb.put_chunk(file, "manual-v1", 0, 1, 1, "first")
            with self.assertRaises(KnowledgeError):
                kb.complete_run(run, ["a", "b"])
            kb.fail_run(run, "storage_error")
            kb.fail_run(run, "storage_error")
            self.assertFalse(kb.eligible(rev))
            self.assertEqual(kb.revision(repo, "c"*64)["status"], "failed")
            with self.assertRaises(KnowledgeError):
                kb.complete_run(run, ["a"])
            retry = kb.start_run(rev)
            kb.put_file(retry, "b", "second")
            self.assertFalse(kb.eligible(rev))
            kb.complete_run(retry, ["a","b"])
            kb.complete_run(retry, ["b","a"])
            self.assertTrue(kb.eligible(rev))
            terminal = kb.run(retry)
            self.assertEqual((terminal["file_count"],terminal["chunk_count"]), (2,1))
            self.assertIsNotNone(terminal["finished_at"])
            with self.assertRaises(KnowledgeError):
                kb.start_run(rev)
            with self.assertRaises(KnowledgeError):
                kb.put_file(retry, "late", "x")
            with self.assertRaises(KnowledgeError):
                kb.fail_run(retry, "cancelled")

    def test_concurrent_writers(self):
        with transaction(self.config) as kb:
            _, rev, run = self.setup_revision(kb, 40)

        def write(text):
            barrier.wait(timeout=10)
            try:
                with transaction(self.config) as kb:
                    return kb.put_file(run, "race", text)
            except KnowledgeError:
                return None

        with ThreadPoolExecutor(2) as pool:
            barrier = Barrier(2)
            first, second = pool.map(write, ["same", "same"])
            self.assertIsNotNone(first)
            self.assertEqual(first, second)
            barrier = Barrier(2)
            results = list(pool.map(write, ["same","different"]))
            self.assertEqual(results, [first, None])
        with transaction(self.config) as kb:
            kb.complete_run(run, ["race"])
            self.assertEqual(kb.run(run)["file_count"], 1)
            self.assertTrue(kb.eligible(rev))

    def test_completion_racing_with_last_writer(self):
        with transaction(self.config) as kb:
            _, rev, run = self.setup_revision(kb, 50)
            kb.put_file(run, "known", "first")
        barrier = Barrier(2)

        def race(finalize):
            barrier.wait(timeout=10)
            try:
                with transaction(self.config) as kb:
                    if finalize:
                        kb.complete_run(run, ["known"])
                    else:
                        kb.put_file(run, "second", "second")
            except KnowledgeError:
                return False
            return True

        with ThreadPoolExecutor(2) as pool:
            completed, added = pool.map(race, [True, False])
        self.assertNotEqual(completed, added)
        with transaction(self.config) as kb:
            self.assertEqual(kb.eligible(rev), completed)
            self.assertEqual(kb.file(rev, "second") is not None, added)

    def test_caught_driver_failure_still_rolls_back(self):
        with self.assertRaises(DatabaseUnavailable), transaction(self.config) as kb:
            kb.put_repository(60, "example", "rollback")
            with self.assertRaisesRegex(DatabaseUnavailable, "^Knowledge base operation failed[.]$"):
                kb.put_repository(61, "", "private synthetic value")
        with transaction(self.config) as kb:
            self.assertIsNone(kb.repository(60))
