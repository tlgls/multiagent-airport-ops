"""Settings loaded from environment variables (or a .env file)."""
import os
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:  # dotenv is optional
    pass

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"

AEROAPI_KEY = os.getenv("AEROAPI_KEY", "").strip()
AEROAPI_BASE_URL = os.getenv("AEROAPI_BASE_URL", "https://aeroapi.flightaware.com/aeroapi")

# A flight counts as delayed once departure slips by at least this many minutes.
DELAY_THRESHOLD_MIN = int(os.getenv("DELAY_THRESHOLD_MIN", "15"))
# How long a live status response is reused before calling AeroAPI again.
STATUS_CACHE_SECONDS = int(os.getenv("STATUS_CACHE_SECONDS", "300"))
# Re-check interval promised to the passenger when the flight shows on time.
RECHECK_MINUTES = os.getenv("RECHECK_MINUTES", "5-10")
# "aeroapi" = live FlightAware data, "mock" = data/mock_status.json (demo + evaluation).
FLIGHT_STATUS_MODE = os.getenv("FLIGHT_STATUS_MODE", "aeroapi").strip().lower()
# Used only if an airport is missing from data/airports.json (the result is flagged as a default).
DEFAULT_MCT_MINUTES = int(os.getenv("DEFAULT_MCT_MINUTES", "45"))

# --- LLM ---------------------------------------------------------------------------
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "gemini").strip().lower()      # "gemini" or "ollama"
# Check AI Studio for a model your free key can use, then set GEMINI_MODEL in .env.
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.8-flash").strip()
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "llama3.1").strip()
# Demo convenience: carrier assumed when the passenger gives only "Flight 123". Leave empty
# to make the system ask instead. Any assumption is logged and still checked by the status tool.
DEFAULT_AIRLINE_CODE = os.getenv("DEFAULT_AIRLINE_CODE", "").strip().upper()
# Tries per LLM call when the provider is temporarily overloaded or rate-limited (waits 2s, 4s, 8s ...).
LLM_ATTEMPTS = int(os.getenv("LLM_ATTEMPTS", "4"))

# --- Policy RAG ----------------------------------------------------------------------
POLICY_DIR = Path(os.getenv("POLICY_DIR", str(DATA_DIR / "policies")))
# "bm25" = offline keyword retrieval (default, used by tests and evaluation)
# "hybrid" = BM25 + Gemini embeddings fused with RRF (needs GOOGLE_API_KEY)
RAG_RETRIEVER = os.getenv("RAG_RETRIEVER", "bm25").strip().lower()
RAG_EMBED_MODEL = os.getenv("RAG_EMBED_MODEL", "models/gemini-embedding-001").strip()
RAG_TOP_K = int(os.getenv("RAG_TOP_K", "3"))
# "dual" = topic-only + topic-with-situation queries (default); "situated" = situation queries only
RAG_QUERY_MODE = os.getenv("RAG_QUERY_MODE", "dual").strip().lower()
