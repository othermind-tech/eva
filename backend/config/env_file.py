# config/env_file.py
"""
Where eva.env lives (2026-12-14, for a packaged (MSIX) install).

It is EVA's non-secret configuration (OLLAMA_HOST and the like), read at start and written when the user saves such a setting. It used to
sit beside the program, which is read-only in a packaged (MSIX) install, and it was lost on every reinstall. When the application
passes EVA_CONFIG_DIR (the user's data folder, as the packaged app does) the file lives there; the copy shipped beside the program seeds it
once. Without EVA_CONFIG_DIR (a development checkout) nothing changes: the file beside the code.

Light on purpose (no settings import): config/env_loader.py, config/settings.py and api/secrets.py all use it.
"""
from __future__ import annotations

import os
import shutil
from pathlib import Path

_SHIPPED = Path(__file__).resolve().parent.parent / "eva.env"


def eva_env_path() -> Path:
    """The eva.env this process reads and writes."""
    if os.environ.get("EVA_CONFIG_DIR"):
        # The one-time copy of an old data folder (config/legacy_data.py) comes first: the user's own eva.env must be copied BEFORE
        # the shipped one seeds the new folder. The packaged entry point has already done it (later calls change nothing).
        from config.legacy_data import ensure_data_folder  # noqa: PLC0415
        ensure_data_folder()
    cfg = os.environ.get("EVA_CONFIG_DIR")              # read again: a failed copy makes this process carry on with the old folder
    if not cfg:
        return _SHIPPED
    target = Path(cfg) / "eva.env"
    if not target.exists():
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            if _SHIPPED.exists():
                shutil.copy2(_SHIPPED, target)                  # the shipped one seeds it, once
        except OSError:
            return _SHIPPED if _SHIPPED.exists() else target    # the data folder cannot be written: read what ships
    return target
