"""A fresh isolated Docker project for database tests and local benchmarks."""
import os
from pathlib import Path
import secrets
import subprocess
import tempfile
from contextlib import contextmanager
from unittest.mock import patch
from uuid import uuid4



ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def isolated_postgres():
    project = "reviewiq-test-" + uuid4().hex
    settings = dict(REVIEWIQ_PG_HOST="127.0.0.1", REVIEWIQ_PG_PORT="0",
                    REVIEWIQ_PG_DATABASE="reviewiq_test", REVIEWIQ_PG_USER="reviewiq_test",
                    REVIEWIQ_PG_PASSWORD=secrets.token_urlsafe(32), REVIEWIQ_PG_TIMEOUT="5")
    # Ignore ambient Compose and libpq settings and never load the user's .env.
    clean = {k:v for k,v in os.environ.items()
             if not k.startswith(("COMPOSE_", "PG", "REVIEWIQ_PG_"))}
    with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, clean | settings, clear=True):
        empty = Path(tmp) / "compose.env"
        empty.touch()
        command = ["docker", "compose", "--env-file", str(empty), "-p", project,
                   "-f", str(ROOT / "compose.yaml")]
        compose_env = dict(os.environ)

        def compose(*args):
            run = subprocess.run(command + list(args), env=compose_env, capture_output=True,
                                 text=True, timeout=240)
            if run.returncode:
                raise AssertionError(f"Isolated Compose {args[0]} failed (exit {run.returncode}).")
            return run.stdout.strip()

        def start():
            # Test runs must not download an image implicitly. Provision the pinned image first.
            compose("up", "--pull", "never", "-d", "--wait", "--wait-timeout", "90")
            address, port = compose("port", "postgres", "5432").rsplit(":", 1)
            if address != "127.0.0.1":
                raise AssertionError("Expected a loopback port.")
            os.environ["REVIEWIQ_PG_PORT"] = str(int(port))

        compose("config", "--quiet")
        try:
            start()
            yield compose, start
        finally:
            compose("down")
            print(f"Retained isolated test volume: {project}_postgres_data")
