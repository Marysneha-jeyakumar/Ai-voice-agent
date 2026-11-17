"""Test helper: a fake embedding model with no download.

It turns words into a small normalised vector, so similar text is close together,
and it records every text it is asked to embed.
"""

import hashlib

import numpy as np

DIMENSIONS = 512


class FakeEmbedder:
    def __init__(self) -> None:
        self.texts: list[str] = []

    def encode(self, texts, normalize_embeddings=True, show_progress_bar=False):
        vectors = []
        for text in texts:
            self.texts.append(text)
            vector = np.zeros(DIMENSIONS)
            for word in (
                text.lower().replace("query:", "").replace("passage:", "").split()
            ):
                slot = int(hashlib.md5(word.encode()).hexdigest(), 16) % DIMENSIONS
                vector[slot] += 1.0
            norm = np.linalg.norm(vector)
            vectors.append(vector / norm if norm else vector)
        return np.array(vectors)
