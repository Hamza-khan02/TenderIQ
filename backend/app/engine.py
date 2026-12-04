"""Bridge to the existing ``tender_extractor`` engine.

The engine folder is used strictly read-only:

* its ``src`` folder is put on ``sys.path`` (also done by ``dg_engine.pth`` in the venv),
  so nothing is installed into it;
* ``TX_HOME`` points the engine at its own ``config/schema.json``, profiles and gold data;
* ``DGSettings`` sends every write (attachment downloads, outputs, reports) into this
  project's ``backend/var`` folder instead of the engine folder.
"""
from __future__ import annotations

import os
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path

from .config import get_config

_cfg = get_config()
ENGINE_ROOT: Path = _cfg.engine_path.resolve()

if not (ENGINE_ROOT / "config" / "schema.json").is_file():
    raise RuntimeError(
        f"DG_ENGINE_PATH={ENGINE_ROOT} does not look like the DG Market Extraction project "
        "(config/schema.json not found). Set DG_ENGINE_PATH in backend/.env.")

os.environ["TX_HOME"] = str(ENGINE_ROOT)
# never write __pycache__ files into the engine folder (it must stay unchanged)
sys.dont_write_bytecode = True
_src = str(ENGINE_ROOT / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)

# Engine imports (after TX_HOME / sys.path are set).
from tender_extractor.ingest.loader import LoadedRecord, RawRecord, load_file  # noqa: E402
from tender_extractor.settings import INPUT_FIELDS, Settings, source_family  # noqa: E402
from tender_extractor.validate.schema_validator import (  # noqa: E402
    load_schema, schema_fields, validate_record,
)


@dataclass
class DGSettings(Settings):
    """Engine settings whose write locations live in this project, not in the engine folder."""
    var_dir: Path = field(default_factory=lambda: get_config().var_dir)

    @property
    def download_dir(self) -> Path:
        return self.var_dir / "downloads"

    @property
    def out_dir(self) -> Path:
        return self.var_dir / "out"

    @property
    def reports_dir(self) -> Path:
        return self.var_dir / "reports"


def make_settings(**overrides) -> DGSettings:
    cfg = get_config()
    values = {"root": ENGINE_ROOT, "use_attachments": cfg.use_attachments, "offline": cfg.offline}
    values.update(overrides)
    return DGSettings(**values)


def seed_download_cache(settings: DGSettings | None = None) -> int:
    """Copy the engine's cached attachment files into our download folder (read-only on the engine side)."""
    settings = settings or make_settings()
    source = ENGINE_ROOT / "data" / "downloads"
    target = settings.download_dir
    if not source.is_dir():
        return 0
    target.mkdir(parents=True, exist_ok=True)
    copied = 0
    for item in source.iterdir():
        if item.is_file() and not (target / item.name).exists():
            shutil.copy2(item, target / item.name)
            copied += 1
    return copied


def gold_dir() -> Path:
    return ENGINE_ROOT / "data" / "gold" / "input_matchbox_ai"


def known_script_names() -> list[str]:
    """Script names the engine has profiles for (from the gold package + profiles)."""
    names = {
        "eu_tedeuropa_spn", "eu_tedeuropa_ca", "eu_tedeuropa_amd",
        "fr_marcheson_spn", "fr_marcheson_ca",
        "gb_findtenserv_spn", "gb_findtenserv_ca",
        "in_ireps_spn", "in_ireps_amd",
        "in_mahatenders_spn", "in_mahatenders_ca",
    }
    return sorted(names)


__all__ = [
    "ENGINE_ROOT", "DGSettings", "INPUT_FIELDS", "LoadedRecord", "RawRecord", "Settings", "gold_dir",
    "known_script_names", "load_file", "load_schema", "make_settings", "schema_fields", "seed_download_cache",
    "source_family", "validate_record",
]
