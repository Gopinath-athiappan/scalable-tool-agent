"""RAG for tools: find the few tools (or articles) that match a question."""
import math
from collections import Counter

import numpy as np

from . import config, db
from .embeddings import words


def nearest(matrix: np.ndarray, query: np.ndarray) -> np.ndarray:
    """Row numbers, best match first. Vectors have length 1, so dot product = cosine similarity."""
    return np.argsort(-(matrix @ query), kind="stable")


class KeywordIndex:
    """BM25: scores exact word matches, and gives rare words more weight."""

    def __init__(self, texts: list[str]):
        self.docs = [Counter(words(t)) for t in texts]
        self.lengths = [sum(d.values()) for d in self.docs]
        self.average = sum(self.lengths) / max(len(self.docs), 1) or 1
        self.seen_in = Counter(w for d in self.docs for w in d)

    def scores(self, query: str, k1=1.5, b=0.75) -> np.ndarray:
        n, out = len(self.docs), np.zeros(len(self.docs))
        for w in set(words(query)):
            idf = math.log(1 + (n - self.seen_in[w] + 0.5) / (self.seen_in[w] + 0.5))
            for i, d in enumerate(self.docs):
                if d[w]:
                    out[i] += idf * d[w] * (k1 + 1) / (d[w] + k1 * (1 - b + b * self.lengths[i] / self.average))
        return out


def tool_text(tool: dict) -> tuple[str, str]:
    """The only parts of a tool that are searched: name, category and description."""
    return tool["name"].replace("_", " "), f'{tool["category"]}. {tool["description"]}'


class ToolRetriever:
    def __init__(self, conn, embedder):
        rows = conn.execute("SELECT * FROM api_store ORDER BY rowid").fetchall()
        if not rows:
            raise RuntimeError("api_store is empty. Run: python -m agent.load_data")
        self.embedder = embedder
        self.tools = [db.row_to_tool(r) for r in rows]
        self.by_name = {t["name"]: t for t in self.tools}
        self.services = {t["service"] for t in self.tools}
        self.matrix = np.stack([np.frombuffer(r["vector"], dtype=np.float32) for r in rows])
        self.keywords = KeywordIndex([" ".join(tool_text(t)) for t in self.tools])

    def service_in(self, text: str) -> str | None:
        """If the user names a service ('... in PayPal'), search only that service."""
        found = [s for s in self.services if s in text.lower().split()]
        return found[0] if len(found) == 1 else None

    def search(self, query: str, k: int = config.TOP_K, service: str | None = None, mode: str = config.SEARCH_MODE) -> list[dict]:
        """By meaning. In our test, adding exact word matches ("hybrid") moved right tools out of the top 5."""
        by_meaning = nearest(self.matrix, self.embedder.query(query))
        if mode == "vector":
            order = list(by_meaning)
        else:
            # Join the two rankings (reciprocal rank fusion): being near the top of either list helps.
            points = np.zeros(len(self.tools))
            for rank, i in enumerate(by_meaning):
                points[i] += 1 / (60 + rank)
            word_scores = self.keywords.scores(query)
            for rank, i in enumerate(np.argsort(-word_scores, kind="stable")):
                if word_scores[i] > 0:
                    points[i] += 1 / (60 + rank)
            order = list(np.argsort(-points, kind="stable"))
        service = service or self.service_in(query)
        if service in self.services:
            order = [i for i in order if self.tools[i]["service"] == service]
        return [self.tools[i] for i in order[:k]]


def search_again(retriever: ToolRetriever, query: str, current: list[str]) -> tuple[list[str], dict]:
    """The LLM asked for another search. Return the new tool list and the message for the LLM.

    Earlier tools are kept, because a later step may still need one.
    """
    found = [t["name"] for t in retriever.search(query, config.WIDER_K)]
    message = {"ok": True, "best_matches": found[:config.TOP_K],
               "next": "If one of these does the action, call it now, even if details are missing. Do not search for it again."}
    return found + [n for n in current if n not in found][:config.WIDER_K], message


def search_articles(conn, embedder, query: str, k: int = 3) -> list[dict]:
    rows = conn.execute("SELECT * FROM article_store ORDER BY id").fetchall()
    matrix = np.stack([np.frombuffer(r["vector"], dtype=np.float32) for r in rows])
    return [{"title": rows[i]["title"], "text": rows[i]["text"]} for i in nearest(matrix, embedder.query(query))[:k]]
