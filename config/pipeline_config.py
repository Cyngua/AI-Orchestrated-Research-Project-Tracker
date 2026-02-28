"""
Pipeline configuration for data fetch sources.
Controls which sources run and their default parameters.
Read from .env: PIPELINE_FETCH_PUBMED, PIPELINE_FETCH_NIH, PIPELINE_FETCH_GRANTSGOV
"""
import os
from pathlib import Path
from typing import Any, Dict

# Ensure .env is loaded
try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).parent / ".env")
except ImportError:
    pass

PROJECT_ROOT = Path(__file__).parent.parent

# -----------------------------------------------------------------------------
# Source toggles (env vars override defaults)
# Set PIPELINE_FETCH_PUBMED=true to enable pubmed, etc.
# -----------------------------------------------------------------------------

def _env_bool(key: str, default: bool = True) -> bool:
    val = os.getenv(key, "").lower()
    if val in ("1", "true", "yes"):
        return True
    if val in ("0", "false", "no"):
        return False
    return default


def fetch_pubmed_enabled() -> bool:
    return _env_bool("PIPELINE_FETCH_PUBMED", default=True)


def fetch_nih_enabled() -> bool:
    return _env_bool("PIPELINE_FETCH_NIH", default=True)


def fetch_grantsgov_enabled() -> bool:
    return _env_bool("PIPELINE_FETCH_GRANTSGOV", default=True)


# -----------------------------------------------------------------------------
# Default parameters per source
# -----------------------------------------------------------------------------

DEFAULT_DB_PATH = "arcc.db"

DEFAULT_PUBMED: Dict[str, Any] = {
    "csv_path": str(PROJECT_ROOT / "data" / "raw_data" / "faculty.csv"),
    "affiliation": "",
    "num_papers": 10,
    "sleep": 0.34,
}

DEFAULT_NIH: Dict[str, Any] = {
    "terms": ["vascular", "aneurysm", "peripheral arterial disease"],
    "fiscal_years": [2023, 2024, 2025],
    "limit": 500,
    "max_pages": 5,
    "sleep": 0.25,
}

DEFAULT_GRANTSGOV: Dict[str, Any] = {
    "keyword": "vascular OR aneurysm OR carotid OR peripheral arterial disease OR health research",
    "statuses": "posted|forecasted",
    "rows": 50,
    "pages": 2,
    "details": True,
}
