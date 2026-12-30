"""All settings in one place. Values come from .env, with safe defaults."""
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
load_dotenv(ROOT / ".env")


def _real(name: str) -> str | None:
    """Return a key only if it is set and is not one of the dummy values."""
    value = os.getenv(name, "").strip()
    return None if not value or value.startswith("dummy") else value


GEMINI_API_KEY = _real("GEMINI_API_KEY")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite")
GEMINI_EMBEDDING_MODEL = os.getenv("GEMINI_EMBEDDING_MODEL", "gemini-embedding-2")

# LangSmith reads its settings from the environment. With no real key we switch
# tracing off, otherwise every step would log a failed upload.
LANGSMITH_ON = bool(_real("LANGSMITH_API_KEY")) and os.getenv("LANGSMITH_TRACING", "true").lower() == "true"
os.environ["LANGSMITH_TRACING"] = "true" if LANGSMITH_ON else "false"

DB_PATH = Path(os.getenv("AGENT_DB", DATA / "agent.db"))
CACHE_PATH = DATA / "cache.db"   # saved embeddings and evaluation answers
DIMENSIONS = 768          # vector size, for both the stored text and the questions

SEARCH_MODE = "vector"    # "vector" = by meaning; "hybrid" adds exact words. See results/results.md
TOP_K = 5                 # tools shown to the LLM after the first search
WIDER_K = 15              # tools returned when the LLM searches again
MAX_SEARCHES = 3          # extra searches allowed per request
MAX_STEPS = 8             # LLM decisions allowed per request, so it cannot loop forever
MAX_RETRIES = 3           # attempts per API call
RETRY_WAIT = 0.5          # seconds; doubles after each failed attempt
MAX_AMOUNT = 1000         # largest amount the agent may handle in one action
