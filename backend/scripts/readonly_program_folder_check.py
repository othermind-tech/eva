"""Does the backend start and work when its PROGRAM folder cannot be written? (P-31, packaged (MSIX) install, 2026-12-18)

Usage: python scripts/readonly_program_folder_check.py        (run with the backend's own Python, e.g. .venv\\Scripts\\python.exe)

A packaged (MSIX) install puts the program in a folder nobody can write to. This copies the backend source (no virtual environment, tests or
notes) into a temporary "program" folder, denies this user every write there with an ACL, starts the real server from it
(`uvicorn main:app`, on a free port, with EVA_STORE_BUILD=1 and the data, logs, database, vector store and workspace all in a separate
temporary folder), signs up and logs in, lists the tools, and checks:

  * the server comes up and answers /health, signup, login and /tools;
  * the program folder has not changed (no new file, no changed size) after the run;
  * the logs and the server's own output hold no permission error;
  * the data folder holds the database and the logs (they went where they should).

A test tool, not part of the app: it is never packaged and never touches real user data. It stops only the server it started (by its
process id) and removes its own ACL and temporary folders at the end. Exit code 0 only when every check passes. Needs `requests`.
Note: the sign-up uses the real token-signing key in Windows Credential Manager (created on first run, never changed here).
"""
from __future__ import annotations

import getpass
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import requests

SRC = Path(__file__).resolve().parents[1]
T = Path(tempfile.mkdtemp(prefix="eva-ro-"))
PROGRAM, DATA = T / "program", T / "data"
results = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append(ok)
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail else ""), flush=True)


def snapshot(root: Path) -> dict:
    return {str(p.relative_to(root)): p.stat().st_size for p in root.rglob("*") if p.is_file()}


def icacls(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["icacls", *args], capture_output=True, text=True)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main() -> int:
    ignore = shutil.ignore_patterns(".venv", "venv", "__pycache__", "tests", "Notes", "logs", ".runtime", "*.db", "*.db-*", ".git",
                                    "node_modules", ".pytest_cache", "chroma_db", "build", "dist", "*.pyc", ".claude", "eva_workspace",
                                    "backend-dist", "build-tmp")                 # the packaging leftovers are large and not the program
    shutil.copytree(SRC, PROGRAM, ignore=ignore)
    DATA.mkdir()
    user = getpass.getuser()
    proc = None
    denied = False
    try:
        # Specific write rights only (create file/folder, write attributes, delete child). Tried: the generic W right, and the delete
        # right D, also take away listing and reading, which would stop the server for the wrong reason.
        denied = icacls(str(PROGRAM), "/deny", f"{user}:(OI)(CI)(WD,AD,WEA,WA,DC)").returncode == 0
        check("the program folder is write-protected", denied)
        # A write really is refused now (the check below would mean nothing otherwise).
        try:
            (PROGRAM / "probe.txt").write_text("x")
            check("a test write into the program folder is refused", False, "it succeeded")
        except OSError:
            check("a test write into the program folder is refused", True)
        before = snapshot(PROGRAM)

        port = free_port()
        base = f"http://127.0.0.1:{port}"
        env = dict(
            os.environ,
            EVA_STORE_BUILD="1", EVA_CONFIG_DIR=str(DATA), EVA_LOG_DIR=str(DATA / "logs"),
            DATABASE_URL="sqlite+aiosqlite:///" + str(DATA / "eva.db").replace("\\", "/"),
            CHROMA_PATH=str(T / "chroma_db"), EVA_WORKSPACE_ROOT=str(T / "workspace"),
            CORS_ORIGINS="http://127.0.0.1:3000", PYTHONDONTWRITEBYTECODE="1", PYTHONUNBUFFERED="1",
        )
        for k in ("EVA_LEGACY_DATA_DIR", "EVA_CUSTOM_TOOLS"):
            env.pop(k, None)
        out, err = T / "out.txt", T / "err.txt"
        proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", str(port)],
                                cwd=PROGRAM, env=env, stdout=open(out, "wb"), stderr=open(err, "wb"))
        started, up = time.time(), False
        while time.time() - started < 240 and proc.poll() is None:
            try:
                if requests.get(base + "/health", timeout=3).status_code == 200:
                    up = True
                    break
            except requests.RequestException:
                time.sleep(2)
        check("the server comes up from the read-only folder", up, f"{time.time() - started:.0f}s")
        if not up:                                       # say why: the end of what the server printed
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    proc.kill()
            print("--- server output (end) ---\n" + "\n".join((err.read_text(encoding="utf-8", errors="replace")
                                                              + out.read_text(encoding="utf-8", errors="replace")).splitlines()[-25:]), flush=True)
        if up:
            cred = dict(username="ro_user", email="ro@example.com", password="Readonly-Check-123!")
            check("signup", requests.post(base + "/auth/signup", json=cred, timeout=60).status_code == 200)
            login = requests.post(base + "/auth/login", data=dict(username=cred["username"], password=cred["password"]), timeout=60)
            check("login", login.status_code == 200)
            tools = requests.get(base + "/tools", headers={"Authorization": "Bearer " + login.json().get("access_token", "")}, timeout=60)
            check("tools list", tools.status_code == 200 and len(tools.json()) > 10, str(len(tools.json()) if tools.status_code == 200 else tools.status_code))
        # stop the server we started, by its process id, before reading its logs
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
        after = snapshot(PROGRAM)
        added = sorted(set(after) - set(before))
        changed = sorted(k for k in before if k in after and before[k] != after[k])
        check("the program folder did not change", not added and not changed, f"added={added[:5]} changed={changed[:5]}")
        text = ""
        for p in [out, err, *(DATA / "logs").glob("*.log")]:
            if p.exists():
                text += p.read_text(encoding="utf-8", errors="replace")
        bad = sorted({m.group(0) for m in re.finditer(r"PermissionError[^\n]{0,120}|Permission denied[^\n]{0,120}|WinError 5\b[^\n]{0,120}|Access is denied[^\n]{0,120}", text)})
        check("no permission error in the logs or the server output", not bad, "; ".join(bad[:3]))
        check("the database and the logs are in the data folder", (DATA / "eva.db").is_file() and any((DATA / "logs").glob("*.log")))
    finally:
        if proc is not None and proc.poll() is None:
            proc.kill()
        if denied:
            icacls(str(PROGRAM), "/remove:d", user)
        shutil.rmtree(T, ignore_errors=True)
    print(f"\n{sum(results)}/{len(results)} checks passed")
    return 0 if all(results) else 1


if __name__ == "__main__":
    sys.exit(main())
