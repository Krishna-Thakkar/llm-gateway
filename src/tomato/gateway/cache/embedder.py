"""Turns a text into a vector, so that texts with a similar meaning can be found.

The model is a table with one vector for each word piece, and a text is the average of its pieces.
That takes a fraction of a millisecond on a CPU and needs no other service. The table is read
through a memory map, so all workers of a server share one copy of it.
"""

from pathlib import Path

import numpy as np
import orjson
from tokenizers import Tokenizer

DIMENSIONS = 256


class Embedder:
    """A static embedding model that was downloaded before the service started."""

    def __init__(self, folder: Path) -> None:
        """Open the files of the model."""
        self._tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json")).compile()
        self._unknown = self._tokenizer.token_to_id("[UNK]")
        weights = folder / "model.safetensors"
        with weights.open("rb") as file:
            header_size = int.from_bytes(file.read(8), "little")
            shape = orjson.loads(file.read(header_size))["embeddings"]["shape"]
        self._table = np.memmap(
            weights, "<f4", mode="r", offset=8 + header_size, shape=tuple(shape)
        )

    def embed(self, text: str) -> np.ndarray | None:
        """A vector of length 1, or nothing if no part of the text is known."""
        ids = self._tokenizer.encode(text, add_special_tokens=False).ids
        known = [number for number in ids if number != self._unknown]
        if not known:
            return None
        mean = self._table[known].mean(axis=0)
        return mean / np.linalg.norm(mean)
