"""Offline input and provider failure checks for persistent retrieval."""
from contextlib import redirect_stderr
from io import StringIO
import os
import unittest
from unittest.mock import patch

from reviewiq.chunking import Budget
from reviewiq.embeddings import EmbeddingError
from reviewiq.knowledge import KnowledgeError
from reviewiq.semantic import main, search
from test_embeddings import Fake


class SemanticTests(unittest.TestCase):
    def test_existing_strategy_format(self):
        self.assertEqual(Budget().strategy("words/fixture-1"), 'lines-v1/[384,512,64,"words/fixture-1"]')

    def test_invalid_request_before_inference(self):
        provider = Fake()
        args = dict(external_id=1, sha="a"*40, query="retry policy")
        for key, values in {
            "external_id": [False, 0, 2**63, "1"],
            "sha": ["main", "a"*39, "g"*40, None],
            "query": ["", "\t\n", None, "x\0y", "\ud800"],
            "top_k": [0, -1, 51, True, 1.5, "5"],
            "path": ["", "../x", "a//b", "a/./b", "a\\b", "/x", "C:/x", "x\0y"],
        }.items():
            for value in values:
                with self.subTest(key=key, value=value), self.assertRaises(KnowledgeError):
                    search(None, provider, **(args | {key: value}))
        self.assertEqual(provider.calls, 0)

    def test_invalid_query_embedding_before_database(self):
        provider = Fake()
        for batch in (None, [], [None], [[1]*3]*2, [[1]], [[0, 0, 0]], [[True, 0, 0]],
                      [[float("inf"), 0, 0]], [[float("nan"), 0, 0]], [[10**400, 0, 0]]):
            with self.subTest(batch=batch), patch.object(provider, "encode", return_value=batch):
                with self.assertRaises(EmbeddingError):
                    search(object(), provider, 1, "a"*40, "retry policy")

    def test_cli_configuration_failure(self):
        errors = StringIO()
        settings = {"REVIEWIQ_KB_MODEL_DIR": "."}
        with patch.dict(os.environ, settings, clear=True), patch("reviewiq.semantic.load_dotenv"), redirect_stderr(errors):
            code = main(["--repo-id", "1", "--sha", "a"*40, "--query", "private question"])
        self.assertEqual(code, 1)
        self.assertEqual(errors.getvalue().strip(), "PostgreSQL is not configured.")
