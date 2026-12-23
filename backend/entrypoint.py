"""
PyInstaller entry point — starts the EVA FastAPI server via uvicorn.
This file is only used in the packaged build, not in development.
"""
import sys
import os

if getattr(sys, 'frozen', False):
    sys.path.insert(0, sys._MEIPASS)
    os.chdir(sys._MEIPASS)
    os.environ['TIKTOKEN_CACHE_DIR'] = os.path.join(sys._MEIPASS, 'tiktoken_cache')

def _port() -> int:
    """EVA_BACKEND_PORT (the desktop app and its own error message tell the user to set it); 8000 if unset or not a port."""
    try:
        port = int(os.environ.get('EVA_BACKEND_PORT', '8000'))
        return port if 0 < port < 65536 else 8000
    except ValueError:
        return 8000


if __name__ == '__main__':
    # One backend per data folder: take the lock BEFORE loading the application, so a second copy is refused in a moment
    # and touches nothing (its startup recovery would otherwise mark the first copy's running work as aborted).
    # Exit code 73 = "EVA is already running"; the desktop app can say so instead of "EVA Server Stopped".
    from utils.instance_lock import AlreadyRunning, EXIT_ALREADY_RUNNING, acquire_or_exit
    acquire_or_exit()
    # A one-time copy of the old data folder (EVA_LEGACY_DATA_DIR) into the new one (EVA_CONFIG_DIR), before the application loads
    # and resolves any path (config/legacy_data.py). An old EVA still running on the old folder stops this start the same way.
    from config.legacy_data import ensure_data_folder
    try:
        ensure_data_folder()
    except AlreadyRunning as exc:
        print(str(exc), file=sys.stderr, flush=True)
        sys.exit(EXIT_ALREADY_RUNNING)

import uvicorn
from main import app  # direct import — avoids uvicorn string-based module lookup

if __name__ == '__main__':
    # B2-1.5 (2026-08-18): was '0.0.0.0' -- EVA is a local single-user
    # desktop assistant, not a multi-host service; binding to all
    # interfaces unnecessarily exposed /auth/login, /auth/signup, and
    # /health to every device on the same LAN/Wi-Fi instead of just this
    # machine. Override via EVA_HOST if a genuine reason to bind wider
    # ever comes up.
    uvicorn.run(
        app,
        host=os.environ.get('EVA_HOST', '127.0.0.1'),
        port=_port(),
        log_level='info',
    )
