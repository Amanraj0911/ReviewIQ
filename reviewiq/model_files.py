"""Explicit provisioning of the two public Jina inference artifacts."""
import argparse
import hashlib
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.request import urlopen

MODEL = "jinaai/jina-embeddings-v2-base-code"
REVISION = "516f4baf13dec4ddddda8631e019b5737c8bc250"
DIMENSIONS = 768
FILES = {
    "onnx/model.onnx": (641517466, "63363fc178428b74620c6f3780cbc7191883fa5c7f84c0945c45eb5c4256733b"),
    "tokenizer.json": (2561316, "b01c78a902aa4facb2f47f95449f48e2f7bbfea5d2472ee2f6ce92323c6f86e5"),
}


def verify(path, filename):
    size, expected = FILES[filename]
    if path.stat().st_size != size:
        raise ValueError("Incorrect model artifact size.")
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024**2), b""):
            digest.update(block)
    if digest.hexdigest() != expected:
        raise ValueError("Model artifact digest mismatch.")


def provision(directory):
    for filename, (size, _) in FILES.items():
        path = directory / filename
        if path.exists():
            verify(path, filename)
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=path.parent, delete=False) as dest:
            temp = Path(dest.name)
        try:
            url = f"https://huggingface.co/{MODEL}/resolve/{REVISION}/{filename}?download=true"
            with urlopen(url, timeout=90) as source, temp.open("wb") as dest:
                for block in iter(lambda: source.read(1024**2), b""):
                    dest.write(block)
                    if dest.tell() > size:
                        raise ValueError("Oversized model artifact.")
            verify(temp, filename)
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    try:
        provision(parser.parse_args().directory)
    except (OSError, ValueError) as exc:
        raise SystemExit("Model provisioning failed. Check disk, network and pinned artifacts.") from None
    print("Pinned model and tokenizer verified.")
