"""Fill the database: read the JSON and article files, embed them, store them.

    python -m agent.load_data              # PayPal tools only
    python -m agent.load_data --tools 500  # add synthetic tools from other services
"""
import argparse
import json

from . import config, db
from .embeddings import make_embedder
from .retriever import tool_text


def read_tools(count: int | None = None) -> list[dict]:
    tools = json.loads((config.DATA / "tools_paypal.json").read_text())
    if count and count > len(tools):
        tools += json.loads((config.DATA / "tools_synthetic.json").read_text())
    if count and count > len(tools):
        raise ValueError(f"Only {len(tools)} tools are available")
    return tools[:count] if count else tools


def read_articles() -> list[tuple[str, str]]:
    """Split each guide at its '## ' headings, so every passage is short and about one thing."""
    passages = []
    for file in sorted((config.DATA / "articles").glob("*.md")):
        top, *sections = file.read_text().split("\n## ")
        title = top.strip().lstrip("# ")
        for s in sections:
            heading, _, body = s.partition("\n")
            passages.append((f"{title}: {heading.strip()}", " ".join(body.split())))
    return passages


def load(conn, embedder, count: int | None = None) -> int:
    tools, articles = read_tools(count), read_articles()
    tool_vectors = embedder.documents([tool_text(t) for t in tools])
    article_vectors = embedder.documents(articles)
    with conn:  # one transaction: either everything is replaced or nothing is
        for table in ("api_store", "article_store", "prompts"):
            conn.execute(f"DELETE FROM {table}")
        conn.executemany("INSERT INTO api_store VALUES (?,?,?,?,?,?,?,?,?)", [
            (t["name"], t["service"], t["category"], t["description"], t["method"], t["path"],
             json.dumps(t["input_schema"]), int(t["needs_approval"]), v.tobytes())
            for t, v in zip(tools, tool_vectors)])
        conn.executemany("INSERT INTO article_store (title, text, vector) VALUES (?,?,?)",
                         [(a, b, v.tobytes()) for (a, b), v in zip(articles, article_vectors)])
        conn.executemany("INSERT INTO prompts VALUES (:step, :version, :active, :text)",
                         json.loads((config.DATA / "prompts.json").read_text()))
        conn.execute("INSERT OR REPLACE INTO settings VALUES ('embedder', ?)", (embedder.name,))
    return len(tools)


def ensure_loaded(conn, embedder) -> None:
    """Load on first run, and again if the embedding model changed: vectors from two models cannot be mixed."""
    row = conn.execute("SELECT value FROM settings WHERE key = 'embedder'").fetchone()
    if row is None or row["value"] != embedder.name:
        load(conn, embedder)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--tools", type=int, help="how many tools to load (default: all PayPal tools)")
    args = parser.parse_args()
    e = make_embedder()
    print(f"Loaded {load(db.connect(), e, args.tools)} tools with {e.name}")
