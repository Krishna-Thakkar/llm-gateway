"""Downloads the embedding model: `python download.py <folder>`.

It uses only the standard library, so the image can run it before anything else is installed.
"""

import hashlib
import shutil
import sys
import urllib.request
from pathlib import Path

# A fixed revision, because the thresholds of the cache were measured with exactly this model.
SOURCE = (
    "https://huggingface.co/minishlab/potion-multilingual-128M"
    "/resolve/73908c3438cf03b6a01bcb9611d62b23d0726f08"
)
CHECKSUMS = {
    "model.safetensors": "14b5eb39cb4ce5666da8ad1f3dc6be4346e9b2d601c073302fa0a31bf7943397",
    # The secret scan takes this public checksum for a key, because the name says "token".
    "tokenizer.json": (
        "19f1909063da3cfe3bd83a782381f040dccea475f4816de11116444a73e1b6a1"  # gitleaks:allow
    ),
}


def checksum(path: Path) -> str:
    """The SHA-256 of a file."""
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def download(folder: Path) -> None:
    """Fetch the files that are missing or damaged."""
    folder.mkdir(parents=True, exist_ok=True)
    for name, expected in CHECKSUMS.items():
        path = folder / name
        if path.exists() and checksum(path) == expected:
            continue
        # A download that is cut off must not look like a finished one.
        part = folder / f"{name}.part"
        with urllib.request.urlopen(f"{SOURCE}/{name}", timeout=60) as source:
            with part.open("wb") as target:
                shutil.copyfileobj(source, target)
        if checksum(part) != expected:
            raise SystemExit(f"{name} does not have the expected checksum")
        part.rename(path)
        print(f"Downloaded {name}")


if __name__ == "__main__":
    download(Path(sys.argv[1]))
