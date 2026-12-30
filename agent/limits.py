"""Work within Gemini's free limits: wait when told to, and never ask for the same thing twice."""
import re
import sqlite3
import time

from . import config


class DailyLimit(Exception):
    """The free quota for today is used up. Waiting a minute will not help."""


def with_wait(action, tries: int = 8):
    """Run action(). If Gemini is over its limit or too busy, wait and try again."""
    for attempt in range(1, tries + 1):
        try:
            return action()
        except Exception as error:
            text = str(error)
            if "503" in text and "UNAVAILABLE" in text:      # Google's servers are overloaded
                if attempt >= 6:
                    raise
                seconds = 2 ** attempt                       # 2, 4, 8, 16, 32
                print(f"   . Gemini is busy, trying again in {seconds}s")
                time.sleep(seconds)
                continue
            if "429" not in text and "RESOURCE_EXHAUSTED" not in text:
                raise
            if "PerDay" in text or "per day" in text:
                raise DailyLimit("Gemini's free daily limit is used up. Try again tomorrow.") from error
            if attempt == tries:
                raise
            asked = re.search(r"retry in ([\d.]+)\s*s", text)
            seconds = min(float(asked[1]) if asked else 30, 90) + 1
            print(f"   . Gemini's free per-minute limit reached, waiting {seconds:.0f}s")
            time.sleep(seconds)


class Cache:
    """Saved answers in data/cache.db, so a stopped run continues where it left off."""

    def __init__(self, table: str):
        self.table = table
        self._run(f"CREATE TABLE IF NOT EXISTS {table} (key TEXT PRIMARY KEY, value BLOB)")

    def _run(self, sql: str, values=()):
        conn = sqlite3.connect(config.CACHE_PATH, timeout=30)
        try:
            with conn:
                return conn.execute(sql, values).fetchone()
        finally:
            conn.close()

    def get(self, key: str):
        row = self._run(f"SELECT value FROM {self.table} WHERE key = ?", (key,))
        return row[0] if row else None

    def put(self, key: str, value) -> None:
        self._run(f"INSERT OR REPLACE INTO {self.table} VALUES (?, ?)", (key, value))
