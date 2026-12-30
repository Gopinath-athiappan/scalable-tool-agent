"""SQLite storage: one file holds the tools, articles, prompts and request log.

LangGraph also keeps its checkpoints (the saved chat state) in the same file.
"""
import json
import sqlite3
from datetime import datetime, timezone

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS api_store (
    name TEXT PRIMARY KEY, service TEXT, category TEXT, description TEXT,
    method TEXT, path TEXT, input_schema TEXT, needs_approval INTEGER, vector BLOB);
CREATE TABLE IF NOT EXISTS article_store (
    id INTEGER PRIMARY KEY, title TEXT, text TEXT, vector BLOB);
CREATE TABLE IF NOT EXISTS prompts (
    step TEXT, version INTEGER, active INTEGER, text TEXT, PRIMARY KEY (step, version));
CREATE TABLE IF NOT EXISTS request_log (
    id INTEGER PRIMARY KEY, chat TEXT, request TEXT, tool TEXT, status TEXT, detail TEXT, time TEXT);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
"""


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(config.DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def row_to_tool(row: sqlite3.Row) -> dict:
    tool = {k: row[k] for k in row.keys() if k != "vector"}
    tool["input_schema"] = json.loads(tool["input_schema"])
    tool["needs_approval"] = bool(tool["needs_approval"])
    return tool


def load_prompt(conn, step: str) -> str:
    """Each LLM step loads its own active prompt. Code picks the prompt, not the LLM."""
    row = conn.execute(
        "SELECT text FROM prompts WHERE step = ? AND active = 1 ORDER BY version DESC", (step,)).fetchone()
    if row is None:
        raise LookupError(f"No active prompt for step '{step}'")
    return row["text"]


def log_start(conn, chat: str, request: str) -> int:
    cur = conn.execute(
        "INSERT INTO request_log (chat, request, tool, status, detail, time) VALUES (?, ?, '', 'In progress', '', ?)",
        (chat, request, datetime.now(timezone.utc).isoformat(timespec="seconds")))
    conn.commit()
    return cur.lastrowid


def log_update(conn, log_id: int, **fields) -> None:
    allowed = {"tool", "status", "detail"}
    if not set(fields) <= allowed:
        raise ValueError(f"Can only update {allowed}")
    sets = ", ".join(f"{k} = ?" for k in fields)
    conn.execute(f"UPDATE request_log SET {sets} WHERE id = ?", (*fields.values(), log_id))
    conn.commit()
