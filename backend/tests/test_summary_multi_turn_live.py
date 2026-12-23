#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Live multi-turn check for gap item Q-13 (a summarising turn gives the model no history and the run crashes).

What it does
    Opens ONE conversation on a running EVA server and keeps sending short turns until the history is long
    enough that EVA's memory summariser must fire, then asks the model for a fact planted in turn 1.
    Everything goes through the real API (/chat, /executions, /conversations/.../messages) with a real model,
    so this exercises the whole path that the unit tests in test_conversation_summary_reaches_model_unit.py
    only fake: chat -> worker -> MemoryEngine.build_context -> agent -> provider.

    No tools are enabled, so every turn is exactly two stored rows (user + assistant) and the cost is a few
    hundred tokens per turn on a free-tier model.

Modes (EVA_LIVE_MODE)
    rows    (default) the 50-stored-row failsafe trigger. A turn starts with 2*(k-1)+1 rows, so the summariser
            should fire on turn 26 (the 26th user message is row 51). Default 30 turns.
    tokens  the context-window trigger. A few very large turns push the history past ~60% of the model's
            window. This sends the large text on every later turn too, so it uses far more of the free quota
            (roughly 200k input tokens in total); it is off by default.

Expected result BEFORE the Q-13 fix: turns 1..25 complete; from turn 26 the execution FAILS (TypeError in
agent_engine.py), and the final recall question fails too. AFTER the fix: every turn completes and the model
answers the planted codename. Exit code 0 only when every turn completes AND the codename is recalled.

Usage (server must already be running, see the commands given alongside this file):
    python tests/test_summary_multi_turn_live.py
Environment:
    EVA_LIVE_PORT       server port (default 8124)
    EVA_LIVE_PROVIDER   default ollama_cloud
    EVA_LIVE_MODEL      default gpt-oss:20b  (works on the free plan; see the project notes)
    EVA_LIVE_USER / EVA_LIVE_PASS   log in instead of signing up (signup is rate-limited)
    EVA_LIVE_TURNS      number of filler turns in rows mode (default 30)
    EVA_LIVE_TIMEOUT    seconds to wait for one turn (default 240)
    EVA_LIVE_MODE       rows | tokens
"""

import json
import os
import sys
import time
import uuid

import requests

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)

PORT = int(os.environ.get("EVA_LIVE_PORT", "8124"))
BASE = f"http://127.0.0.1:{PORT}"
PROVIDER = os.environ.get("EVA_LIVE_PROVIDER", "ollama_cloud")
MODEL = os.environ.get("EVA_LIVE_MODEL", "gpt-oss:20b")
MODE = os.environ.get("EVA_LIVE_MODE", "rows")
TURNS = int(os.environ.get("EVA_LIVE_TURNS", "30"))
TURN_TIMEOUT = int(os.environ.get("EVA_LIVE_TIMEOUT", "240"))
REUSE_USER = os.environ.get("EVA_LIVE_USER")
REUSE_PASS = os.environ.get("EVA_LIVE_PASS")
TERMINAL = {"completed", "failed", "cancelled", "aborted"}
CODENAME = "VELVET-OTTER-42"
REPORT_PATH = os.path.join(os.path.expanduser("~"), "eva_test_logs", "q13_live_report.json")


def _hdr(token=None):
    h = {"Content-Type": "application/json"}
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


def post(path, payload=None, token=None, timeout=30):
    r = requests.post(f"{BASE}{path}", json=payload, headers=_hdr(token), timeout=timeout)
    return r.status_code, (r.json() if r.content else {})


def get(path, token=None, timeout=30):
    r = requests.get(f"{BASE}{path}", headers=_hdr(token), timeout=timeout)
    return r.status_code, (r.json() if r.content else {})


def last_assistant_text(token, conv_id):
    sc, body = get(f"/conversations/{conv_id}/messages?limit=200", token=token)
    msgs = body.get("messages", []) if sc == 200 else []
    texts = [m for m in msgs if m.get("role") == "assistant" and m.get("content")]
    # The API pages newest-first or oldest-first depending on version; take the latest by created_at.
    texts.sort(key=lambda m: m.get("created_at", ""))
    return (texts[-1]["content"] if texts else ""), len(msgs)


def run_turn(token, message, conv_id=None):
    """POST /chat and poll to a terminal state. Returns (status, conv_id, exec_id, seconds, error_text)."""
    sc, chat = post("/chat", {"message": message, "conversation_id": conv_id}, token=token)
    if sc not in (200, 202) or not chat.get("execution_id"):
        return f"http-{sc}", conv_id, None, 0, json.dumps(chat)[:300]
    exec_id, conv_id = chat["execution_id"], chat["conversation_id"]
    t0, status = time.time(), "running"
    while time.time() - t0 < TURN_TIMEOUT:
        sc, st = get(f"/executions/{exec_id}/status", token=token)
        status = st.get("status", "?") if sc == 200 else f"http-{sc}"
        if status in TERMINAL:
            break
        if status.startswith("awaiting"):          # tools are off, so this should never happen
            break
        time.sleep(2)
    error_text = ""
    if status in ("failed", "aborted"):
        time.sleep(1)                               # metrics are flushed just after the terminal state
        sc, m = get(f"/executions/{exec_id}/metrics", token=token)
        if sc == 200:
            error_text = f"{m.get('termination_reason')}: {(m.get('error_message') or '')[:240]}"
    return status, conv_id, exec_id, int(time.time() - t0), error_text


def main():
    try:
        if requests.get(f"{BASE}/health", timeout=5).status_code != 200:
            print(f"FATAL: server at {BASE} is not healthy")
            return 2
    except Exception as exc:
        print(f"FATAL: cannot reach the EVA server at {BASE} ({exc}). Start it first.")
        return 2

    print(f"== Q-13 live check: {PROVIDER}/{MODEL}, mode={MODE}")
    if REUSE_USER and REUSE_PASS:
        r = requests.post(f"{BASE}/auth/login", data={"username": REUSE_USER, "password": REUSE_PASS}, timeout=30)
        sc, body = r.status_code, (r.json() if r.content else {})
    else:
        name = f"q13live_{uuid.uuid4().hex[:8]}"
        sc, body = post("/auth/signup", {"username": name, "email": f"{name}@eva-q13-live-test.com",
                                         "password": "Q13LiveTest#1!"})
    if sc not in (200, 201) or "access_token" not in body:
        print(f"FATAL: could not sign in ({sc}): {body}")
        return 2
    token = body["access_token"]

    sc, sess = post("/set-session", {"provider": PROVIDER, "model": MODEL, "tools": [], "agent_mode": "auto"}, token=token)
    if sc != 200:
        print(f"FATAL: set-session failed ({sc}): {sess}")
        return 2

    # A cheap first call: proves the provider answers at all before spending a whole run on a dead key/model.
    st, conv_id, ex, secs, err = run_turn(token, f"Remember this for later: my project codename is {CODENAME}. Reply with just OK.")
    print(f"  turn  1 plant codename      -> {st:<10} {secs:>3}s {err}")
    if st != "completed":
        print("FATAL: the very first turn did not complete -- the provider/key/model is not usable, nothing to conclude.")
        print("       (a 402 here means the model is not in the free plan; try EVA_LIVE_MODEL=gpt-oss:120b)")
        return 2

    rows = []
    if MODE == "tokens":
        filler = lambda k: (f"Turn {k}. Ignore the following reference text, it is only padding. "
                            + ("alpha bravo charlie delta echo foxtrot golf hotel india juliet " * 1800)
                            + "\nNow reply with just OK.")
        plan = [(f"padding turn {k}", filler(k)) for k in range(2, 6)]
    else:
        plan = [(f"filler turn {k}", f"Turn {k}: reply with just the word OK.") for k in range(2, TURNS + 1)]

    first_fail = None
    for i, (label, text) in enumerate(plan, start=2):
        st, conv_id, ex, secs, err = run_turn(token, text, conv_id)
        _, nrows = last_assistant_text(token, conv_id)
        print(f"  turn {i:>2} {label:<16} -> {st:<10} {secs:>3}s rows~{nrows:<3} {err}")
        rows.append({"turn": i, "status": st, "rows": nrows, "error": err})
        if st != "completed" and first_fail is None:
            first_fail = i
        if st in ("failed", "aborted") and MODE == "rows" and i >= 28:
            break                                   # the point is made; do not burn more quota on a broken run

    st, conv_id, ex, secs, err = run_turn(token, "What is my project codename? Answer with just the codename.", conv_id)
    reply, _ = last_assistant_text(token, conv_id)
    recalled = CODENAME in (reply or "")
    print(f"  final recall question       -> {st:<10} {secs:>3}s recalled={recalled} {err}")
    print(f"     model said: {(reply or '')[:120]!r}")

    all_ok = first_fail is None and st == "completed" and recalled
    report = {"provider": PROVIDER, "model": MODEL, "mode": MODE, "first_failed_turn": first_fail,
              "final_status": st, "codename_recalled": recalled, "turns": rows, "final_error": err,
              "time": time.strftime("%Y-%m-%d %H:%M:%S")}
    try:
        os.makedirs(os.path.dirname(REPORT_PATH), exist_ok=True)
        with open(REPORT_PATH, "w", encoding="utf-8") as f:
            json.dump(report, f, indent=2)
        print(f"  report written to {REPORT_PATH}")
    except Exception as exc:
        print(f"  (could not write report: {exc})")

    print("\nRESULT:", "PASS -- every turn completed and the codename was recalled" if all_ok else
          f"FAIL -- first failing turn: {first_fail}; recall completed={st == 'completed'}, recalled={recalled}")
    return 0 if all_ok else 1


if __name__ == "__main__":
    sys.exit(main())
