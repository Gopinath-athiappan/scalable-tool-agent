"""Turn text into vectors (lists of numbers that can be compared)."""
import hashlib
import re

import numpy as np

from . import config
from .limits import Cache, with_wait

STOP = set("a an and any are as at be by can did do does for from give has have how i in is it its me my of on or "
           "our please show that the their there this to was we what when which who will with you your".split())


def words(text: str) -> list[str]:
    """Lower-case words without common filler, cut to a rough stem (invoices -> invoice)."""
    out = []
    for w in re.findall(r"[a-z0-9]+", text.lower()):
        if w in STOP:
            continue
        for end in ("ing", "ed", "es", "s"):
            if w.endswith(end) and len(w) - len(end) >= 4:
                w = w[: -len(end)]
                break
        out.append(w.rstrip("e"))
    return out


class OfflineEmbedder:
    """Fallback used without a Gemini key. It matches shared words, not meaning."""
    name = "offline-word-hash"

    def _one(self, text: str) -> np.ndarray:
        v = np.zeros(config.DIMENSIONS, dtype=np.float32)
        for w in words(text):
            h = int(hashlib.md5(w.encode()).hexdigest(), 16)
            v[h % config.DIMENSIONS] += 1 if (h >> 64) & 1 else -1
        norm = np.linalg.norm(v)
        return v / norm if norm else v

    def documents(self, items: list[tuple[str, str]]) -> np.ndarray:
        return np.stack([self._one(f"{title} {text}") for title, text in items])

    def query(self, text: str) -> np.ndarray:
        return self._one(text)


class GeminiEmbedder:
    """gemini-embedding-2 takes its task as a text prefix, not as a parameter."""

    def __init__(self):
        from google import genai
        self.client = genai.Client(api_key=config.GEMINI_API_KEY)
        self.name = f"{config.GEMINI_EMBEDDING_MODEL}-{config.DIMENSIONS}"
        self.cache = Cache("vectors")

    def _embed(self, texts: list[str]) -> np.ndarray:
        """Each text is sent once and saved, because the free tier limits texts per minute and per day."""
        found = {t: self.cache.get(f"{self.name}|{t}") for t in texts}
        new = [t for t, v in found.items() if v is None]
        for i in range(0, len(new), 50):
            batch = new[i:i + 50]
            for text, vector in zip(batch, with_wait(lambda: self._send(batch))):
                found[text] = vector.tobytes()
                self.cache.put(f"{self.name}|{text}", found[text])
        return np.stack([np.frombuffer(found[t], dtype=np.float32) for t in texts])

    def _send(self, texts: list[str]) -> np.ndarray:
        from google.genai import types
        # One Content object per text gives one vector per text.
        contents = [types.Content(parts=[types.Part(text=t)]) for t in texts]
        result = self.client.models.embed_content(
            model=config.GEMINI_EMBEDDING_MODEL, contents=contents,
            config=types.EmbedContentConfig(output_dimensionality=config.DIMENSIONS))
        out = np.array([e.values for e in result.embeddings], dtype=np.float32)
        if len(out) != len(texts):
            raise RuntimeError(f"Expected {len(texts)} vectors, got {len(out)}")
        return out / np.linalg.norm(out, axis=1, keepdims=True)

    def documents(self, items):
        return self._embed([f"title: {title} | text: {text}" for title, text in items])

    def query(self, text):
        return self._embed([f"task: search result | query: {text}"])[0]


def make_embedder():
    return GeminiEmbedder() if config.GEMINI_API_KEY else OfflineEmbedder()
