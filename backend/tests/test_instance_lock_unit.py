"""
One backend per data folder (utils/instance_lock.py, 2026-12-06).

Real processes, because a lock between two objects of one process proves nothing: the holder is a separate Python process,
and it is ended the hard way (killed) to show that the operating system lets go.
"""
import ast
import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from utils import instance_lock as il

BACKEND = Path(__file__).resolve().parent.parent

_HOLDER = textwrap.dedent("""
    import sys, time
    sys.path.insert(0, {backend!r})
    from utils import instance_lock as il
    lock = il.acquire({directory!r}, wait_seconds=0)
    import os; print("ready", os.getpid(), flush=True)
    {after}
""")


def _spawn_holder(directory: Path, after: str = "time.sleep(600)"):
    script = directory.parent / f"holder_{directory.name}_{time.monotonic_ns()}.py"
    script.write_text(_HOLDER.format(backend=str(BACKEND), directory=str(directory), after=after), encoding="utf-8")
    proc = subprocess.Popen([sys.executable, str(script)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    line = proc.stdout.readline().split()
    assert line and line[0] == "ready", proc.stderr.read()
    proc.real_pid = int(line[1])          # the venv's python.exe is a launcher: the process that holds the lock is its child
    return proc


@pytest.fixture
def folder(tmp_path):
    d = tmp_path / "data"
    d.mkdir()
    yield d


@pytest.fixture
def holder(folder):
    procs = []

    def start(after="time.sleep(600)"):
        p = _spawn_holder(folder, after)
        procs.append(p)
        return p
    yield start
    for p in procs:
        if p.poll() is None:
            p.kill()
        p.wait()
        p.stdout.close()
        p.stderr.close()


# --- the lock between processes -----------------------------------------------------------------------------------------------------

def test_second_copy_is_refused_and_told_who_holds_it(folder, holder):
    proc = holder()
    with pytest.raises(il.AlreadyRunning) as err:
        il.acquire(folder, wait_seconds=0)
    assert err.value.holder["pid"] == proc.real_pid
    assert str(proc.real_pid) in str(err.value) and str(folder) in str(err.value)
    assert "already running" in str(err.value)


def test_refused_copy_does_not_disturb_the_first(folder, holder):
    proc = holder()
    for _ in range(3):
        with pytest.raises(il.AlreadyRunning):
            il.acquire(folder, wait_seconds=0)
    assert proc.poll() is None
    # the holder's note is still there and still its own
    assert il._read_holder(folder)["pid"] == proc.real_pid


def test_os_lets_go_when_the_holder_is_killed(folder, holder):
    proc = holder()
    with pytest.raises(il.AlreadyRunning):
        il.acquire(folder, wait_seconds=0)
    proc.kill()
    proc.wait()
    lock = il.acquire(folder, wait_seconds=2)            # a crash leaves nothing stuck
    try:
        assert il._read_holder(folder)["pid"] == os.getpid()
    finally:
        lock.release()


def test_waits_for_a_backend_that_is_still_closing(folder, holder):
    holder(after="time.sleep(1.5); lock.release()")       # an update starts the new backend while the old one finishes
    started = time.monotonic()
    lock = il.acquire(folder, wait_seconds=8)
    try:
        assert 0.8 < time.monotonic() - started < 7
    finally:
        lock.release()


def test_does_not_wait_longer_than_asked(folder, holder):
    holder()
    started = time.monotonic()
    with pytest.raises(il.AlreadyRunning):
        il.acquire(folder, wait_seconds=1)
    assert 0.9 < time.monotonic() - started < 4


def test_wait_seconds_come_from_the_environment(folder, holder, monkeypatch):
    holder()
    monkeypatch.setenv("EVA_INSTANCE_LOCK_WAIT_SECONDS", "0")
    started = time.monotonic()
    with pytest.raises(il.AlreadyRunning):
        il.acquire(folder)
    assert time.monotonic() - started < 1


def test_a_process_the_holder_started_does_not_keep_the_lock(folder, holder):
    # a background process that outlives the backend must not hold the lock (the handle is not inherited)
    proc = holder(after=(
        "import subprocess; c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
        "print(c.pid, flush=True); time.sleep(600)"))
    child_pid = int(proc.stdout.readline())
    proc.kill()
    proc.wait()
    try:
        lock = il.acquire(folder, wait_seconds=2)
        lock.release()
    finally:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/PID", str(child_pid)], capture_output=True)
        else:
            os.kill(child_pid, 9)


def test_different_folders_do_not_block_each_other(tmp_path, folder, holder):
    holder()
    other = tmp_path / "other"
    lock = il.acquire(other, wait_seconds=0)
    lock.release()


# --- the same process ------------------------------------------------------------------------------------------------------------

def test_same_process_may_take_it_again_and_it_stays_held_until_the_last_release(folder):
    first = il.acquire(folder, wait_seconds=0)
    second = il.acquire(folder, wait_seconds=0)
    assert first is second
    probe = subprocess.run([sys.executable, "-c", textwrap.dedent(f"""
        import sys; sys.path.insert(0, {str(BACKEND)!r})
        from utils import instance_lock as il
        try:
            il.acquire({str(folder)!r}, wait_seconds=0); print("got")
        except il.AlreadyRunning: print("refused")
    """)], capture_output=True, text=True)
    assert probe.stdout.strip() == "refused"
    first.release()                                       # one of two released: still held
    probe = subprocess.run([sys.executable, "-c", textwrap.dedent(f"""
        import sys; sys.path.insert(0, {str(BACKEND)!r})
        from utils import instance_lock as il
        try:
            il.acquire({str(folder)!r}, wait_seconds=0); print("got")
        except il.AlreadyRunning: print("refused")
    """)], capture_output=True, text=True)
    assert probe.stdout.strip() == "refused"
    second.release()                                      # the last one: free
    il.acquire(folder, wait_seconds=0).release()


def test_release_removes_the_note(folder):
    lock = il.acquire(folder, wait_seconds=0)
    assert (folder / il.INFO_NAME).exists()
    lock.release()
    assert not (folder / il.INFO_NAME).exists()


def test_the_note_goes_when_the_process_ends_normally_but_the_lock_was_never_released(folder, holder):
    # the packaged entry point never calls release: it holds the lock until the process ends
    proc = holder(after="pass")
    proc.wait(timeout=30)
    assert not (folder / il.INFO_NAME).exists()
    il.acquire(folder, wait_seconds=0).release()


def test_creates_the_folder(tmp_path):
    d = tmp_path / "a" / "b"
    il.acquire(d, wait_seconds=0).release()
    assert d.is_dir()


# --- the entry point ----------------------------------------------------------------------------------------------------------------

def test_entry_point_exits_73_with_a_message_and_touches_nothing(folder, holder):
    holder()
    before = sorted(p.name for p in folder.iterdir())
    env = dict(os.environ, DATABASE_URL="sqlite+aiosqlite:///" + (folder / "eva.db").as_posix(),
               EVA_INSTANCE_LOCK_WAIT_SECONDS="0", PYTHONPATH=str(BACKEND))
    started = time.monotonic()
    proc = subprocess.run([sys.executable, "-c", "from utils.instance_lock import acquire_or_exit; acquire_or_exit(); print('RAN')"],
                          cwd=str(BACKEND), env=env, capture_output=True, text=True)
    assert proc.returncode == il.EXIT_ALREADY_RUNNING == 73
    assert "RAN" not in proc.stdout
    assert "EVA is already running" in proc.stderr and str(folder) in proc.stderr
    assert sorted(p.name for p in folder.iterdir()) == before        # no database, no log, nothing created
    assert time.monotonic() - started < 15


def test_packaged_entry_point_takes_the_lock_before_loading_the_application():
    tree = ast.parse((BACKEND / "entrypoint.py").read_text(encoding="utf-8"))
    order = []
    for node in tree.body:
        for sub in ast.walk(node):
            if isinstance(sub, ast.Call) and getattr(sub.func, "id", "") == "acquire_or_exit":
                order.append("lock")
            if isinstance(sub, ast.ImportFrom) and sub.module == "main":
                order.append("app")
    assert order == ["lock", "app"]


def _entrypoint_port():
    tree = ast.parse((BACKEND / "entrypoint.py").read_text(encoding="utf-8"))
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_port")
    ns = {"os": os}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), "entrypoint._port", "exec"), ns)
    return ns["_port"]


@pytest.mark.parametrize("value,expected", [(None, 8000), ("8031", 8031), ("", 8000), ("abc", 8000), ("0", 8000), ("70000", 8000), ("-5", 8000)])
def test_packaged_entry_point_honours_the_backend_port(monkeypatch, value, expected):
    if value is None:
        monkeypatch.delenv("EVA_BACKEND_PORT", raising=False)
    else:
        monkeypatch.setenv("EVA_BACKEND_PORT", value)
    assert _entrypoint_port()() == expected


def test_packaged_entry_point_listens_on_that_port():
    text = (BACKEND / "entrypoint.py").read_text(encoding="utf-8")
    assert "port=_port()" in text and "port=8000" not in text


# --- which folder -------------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("url", [
    "sqlite+aiosqlite:///{p}/eva.db", "sqlite:///{p}/eva.db",
])
def test_data_folder_is_the_folder_of_the_database(tmp_path, monkeypatch, url):
    monkeypatch.setenv("DATABASE_URL", url.format(p=tmp_path.as_posix()))
    monkeypatch.delenv("EVA_CONFIG_DIR", raising=False)
    assert il.data_directory() == tmp_path.resolve()


def test_data_folder_with_a_space_and_back_slashes(tmp_path):
    d = tmp_path / "my data"
    d.mkdir()
    assert il.data_directory("sqlite+aiosqlite:///" + str(d / "eva.db")) == d.resolve()


def test_relative_database_is_resolved_against_the_working_folder(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert il.data_directory("sqlite+aiosqlite:///./eva.db") == tmp_path.resolve()
    assert il.data_directory("sqlite+aiosqlite:///eva.db") == tmp_path.resolve()


def test_other_databases_use_the_config_folder_then_the_backend_folder(tmp_path, monkeypatch):
    monkeypatch.setenv("EVA_CONFIG_DIR", str(tmp_path))
    assert il.data_directory("postgresql+asyncpg://u:p@h/db") == tmp_path.resolve()
    monkeypatch.delenv("EVA_CONFIG_DIR")
    assert il.data_directory("postgresql+asyncpg://u:p@h/db") == BACKEND
    assert il.data_directory("sqlite+aiosqlite:///:memory:") == BACKEND


# --- the application's startup -----------------------------------------------------------------------------------------------------

def test_startup_is_refused_before_any_step_when_another_backend_holds_the_folder(monkeypatch):
    import main
    from config.settings import DATABASE_URL
    folder = il.data_directory(DATABASE_URL)
    proc = _spawn_holder(folder)
    steps = []
    monkeypatch.setattr(main, "_run_alembic_upgrade", lambda: steps.append("migrations"))
    monkeypatch.setenv("EVA_INSTANCE_LOCK_WAIT_SECONDS", "0")
    try:
        from fastapi.testclient import TestClient
        with pytest.raises(RuntimeError, match="already running"):
            with TestClient(main.app):
                pass
        assert steps == []                                  # not even the migrations ran
    finally:
        proc.kill()
        proc.wait()
        proc.stdout.close()
        proc.stderr.close()


_PROBE = textwrap.dedent("""
    import sys
    sys.path.insert(0, sys.argv[1])
    from utils import instance_lock as il
    try:
        il.acquire(sys.argv[2], wait_seconds=0); print("got")
    except il.AlreadyRunning:
        print("refused")
""")

# argv: backend folder, data folder, the probe script above
_APP_RUN = textwrap.dedent("""
    import os, subprocess, sys
    sys.path.insert(0, sys.argv[1])
    import main
    from fastapi.testclient import TestClient

    def probe():
        out = subprocess.run([sys.executable, "-c", sys.argv[3], sys.argv[1], sys.argv[2]], capture_output=True, text=True)
        return out.stdout.strip() or out.stderr.strip()[-500:]

    with TestClient(main.app):
        print("PROBE during", probe(), flush=True)
    print("PROBE after", probe(), flush=True)     # asked from this still-running process: shutdown itself let go
    os._exit(0)
""")


def test_startup_takes_the_lock_and_shutdown_gives_it_back(tmp_path):
    # The whole application starts and stops in a process of its own, on an empty database and a home folder of its own.
    # Inside the test process it would act on whatever earlier tests left behind, and a shutdown that waits on those
    # leftovers can stall the whole run. Here it can only fail, at the time limit.
    folder = tmp_path / "data"
    home = tmp_path / "home"
    folder.mkdir()
    home.mkdir()
    env = dict(os.environ,
               DATABASE_URL="sqlite+aiosqlite:///" + (folder / "eva.db").as_posix(),
               EVA_CONFIG_DIR=str(folder), EVA_WORKSPACE_ROOT=str(home / "eva_workspace"),
               HOME=str(home), USERPROFILE=str(home), APPDATA=str(home), LOCALAPPDATA=str(home),
               PYTHON_KEYRING_BACKEND="keyring.backends.null.Keyring",     # never the machine's credential store
               EVA_INSTANCE_LOCK_WAIT_SECONDS="0", PYTHONPATH=str(BACKEND))
    proc = subprocess.run([sys.executable, "-c", _APP_RUN, str(BACKEND), str(folder), _PROBE],
                          cwd=str(BACKEND), env=env, capture_output=True, text=True, errors="replace", timeout=240)
    said = [line for line in proc.stdout.splitlines() if line.startswith("PROBE ")]
    assert said == ["PROBE during refused", "PROBE after got"], (proc.stdout + proc.stderr)[-4000:]
