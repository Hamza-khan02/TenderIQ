import os
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

# Tests never call the real Claude API unless explicitly asked, and never touch the network.
os.environ.setdefault("AI_MODE", "rules")
os.environ.setdefault("DG_OFFLINE", "1")
os.environ.setdefault("DG_LLM_CACHE", "0")
os.environ.setdefault("DG_VAR_DIR", str(BACKEND / "var" / "test"))

import pytest  # noqa: E402

from app.engine import gold_dir, load_file  # noqa: E402


@pytest.fixture(scope="session")
def gold_records():
    folder = gold_dir()
    if not folder.is_dir():
        pytest.skip("gold sample package not found")
    records = []
    for path in sorted(folder.glob("*.json")):
        if path.name != "schema.json":
            records.extend(load_file(path))
    return records


@pytest.fixture(scope="session")
def offline_settings():
    from app.engine import make_settings, seed_download_cache
    settings = make_settings(offline=True, use_attachments=True)
    seed_download_cache(settings)
    return settings
