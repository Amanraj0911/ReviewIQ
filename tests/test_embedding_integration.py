"""Isolated transactional tests plus explicitly enabled local model smoke tests."""
import json
import math
import os
import shutil
import subprocess
import threading
import unittest

from postgres_fixture import isolated_postgres
from reviewiq.chunking import Budget
from reviewiq.embed_snapshot import process
from reviewiq.embeddings import EmbeddingError, LocalProvider
from reviewiq.knowledge import transaction, KnowledgeError
from reviewiq.migrate import migrate
from reviewiq.postgres import DatabaseConfig
from test_embeddings import Fake, snapshot


@unittest.skipUnless(os.getenv("REVIEWIQ_TEST_POSTGRES") == "1", "isolated Docker tests disabled")
class PipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        fixture = isolated_postgres()
        fixture.__enter__()
        cls.addClassCleanup(fixture.__exit__,None,None,None)
        cls.config = DatabaseConfig.from_env()
        migrate(cls.config)

    def test_rollback_repeat_and_isolation(self):
        data, provider = snapshot(), Fake()
        provider.fail_on = 2
        with self.assertRaises(EmbeddingError):
            process(self.config,data,provider,batch_size=1)
        with transaction(self.config) as kb:
            rev = kb.revision(kb.repository(data["external_id"])["id"],data["sha"])
            self.assertTrue(kb.eligible(rev["id"]))
            self.assertEqual(kb.conn.execute("SELECT count(*) AS n FROM embedding_coverage WHERE revision_id=%s",
                                            (rev["id"],)).fetchone()["n"],0)
            self.assertEqual(kb.conn.execute("""SELECT count(*) AS n FROM chunks c JOIN source_files f
                ON f.id=c.file_id WHERE f.revision_id=%s""",(rev["id"],)).fetchone()["n"],0)
        provider.fail_on = None
        first = process(self.config,data,provider)
        self.assertTrue(first["ready"])
        self.assertEqual(first["generated"],2)
        calls = provider.calls
        self.assertEqual(process(self.config,data,provider)["generated"],0)
        self.assertEqual(provider.calls,calls)
        for key,value in (("external_id",73),("sha","b"*40)):
            another = process(self.config,dict(data,**{key:value}),provider)
            self.assertNotEqual(first["revision_id"],another["revision_id"])
            self.assertEqual(another["generated"],2)
        with self.assertRaises(KnowledgeError):
            process(self.config,dict(data,files=[]),provider)
        with transaction(self.config) as kb:
            self.assertFalse(kb.embedding_ready(first["revision_id"],"other",first["model_id"]))
            self.assertFalse(kb.embedding_ready(first["revision_id"],first["strategy"],-1))

    def test_excluded_line_prevents_readiness(self):
        data = snapshot()
        data.update(external_id=76, files=[{"path":"x.py","content":"a\n"+"word "*12}])
        result = process(self.config,data,Fake(),Budget(6,8,2))
        self.assertFalse(result["ready"])
        self.assertEqual(result["excluded"],[{"file_index":0,"lines":[2]}])
        self.assertEqual(result["vectors"],1)

    def real_smoke(self, device):
        provider = LocalProvider(os.environ["REVIEWIQ_KB_MODEL_DIR"], device)
        data = dict(snapshot(),external_id=78)
        samples = []
        stop = threading.Event()

        def sample_gpu():
            while not stop.is_set():
                try:
                    query = subprocess.run(["nvidia-smi","--query-compute-apps=pid,used_gpu_memory",
                                            "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=3)
                    for line in query.stdout.splitlines():
                        pid, _, mib = line.partition(",")
                        if pid.strip() == str(os.getpid()) and mib.strip().isdigit():
                            samples.append(int(mib)*1024**2)
                except (OSError, subprocess.TimeoutExpired):
                    return
                stop.wait(0.5)

        monitor = None
        if device == "cuda" and shutil.which("nvidia-smi"):
            monitor = threading.Thread(target=sample_gpu, daemon=True)
            monitor.start()
        try:
            result = process(self.config,data,provider)
        finally:
            stop.set()
            if monitor:
                monitor.join(5)
        generation_seconds = provider.encode_seconds
        self.assertEqual(provider.identity.config["device"],device)
        self.assertTrue(result["ready"])
        self.assertEqual(result["generated"],2)
        self.assertEqual(process(self.config,data,provider)["generated"],0)
        self.assertGreater(provider.count(" return"*600),512)
        with self.assertRaisesRegex(EmbeddingError, "exceeds model token budget"):
            provider.encode([" return"*600])
        with transaction(self.config) as kb:
            norms = []
            for row in data["files"]:
                file = kb.file(result["revision_id"],row["path"])
                chunk = kb.chunk(file["id"],result["strategy"],0)
                vec = kb.embedding(chunk["id"],result["model_id"])
                self.assertEqual(len(vec),768)
                norms.append(math.hypot(*vec))
        for norm in norms:
            self.assertAlmostEqual(norm,1,places=6)
        print(json.dumps(dict(revision=provider.identity.revision,device=device,dimensions=768,
                              chunks=result["chunks"],vectors=result["vectors"],norms=norms,
                              load_seconds=provider.load_seconds,encode_seconds=generation_seconds,
                              sampled_peak_gpu_bytes=max(samples,default=None),events=provider.events)))

    @unittest.skipUnless(os.getenv("REVIEWIQ_TEST_MODEL_CPU")=="1","CPU model smoke disabled")
    def test_real_cpu(self):
        self.real_smoke("cpu")

    @unittest.skipUnless(os.getenv("REVIEWIQ_TEST_MODEL_CUDA")=="1","CUDA model smoke disabled")
    def test_real_cuda(self):
        self.real_smoke("cuda")
