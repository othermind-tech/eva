# Configuration Reference

EVA has extensive platform fine-tuning available. Every feature has a built-in default — how many steps the agent takes, how long it waits for a model to respond, how aggressively memory extraction runs, how large a shell command's output can be, and dozens more. These defaults work well for most users without any configuration.

A power user can override any of these defaults by placing an `eva.env` file in the right location and adding the values they want to change. EVA reads this file on every startup. Only include the settings you want to override — everything else continues using the built-in default.

> **Provider API keys do not go here.** API keys for Groq, OpenAI, Anthropic, and all other cloud providers are stored in Windows Credential Manager — configured through the EVA UI (Settings → API keys). Never paste an API key into `eva.env`. This file is for non-secret runtime configuration only.

---

## Where to put eva.env

`eva.env` goes in the **EVA application data folder** on your machine. On Windows, open File Explorer, click the address bar, type `%USERPROFILE%\.eva` and press Enter — that is the folder where the file belongs.

EVA also creates and writes to this file automatically for certain settings you configure through the UI — for example, saving an Ollama host URL writes that value into `eva.env` directly. If the file already exists from that, open it and add your overrides alongside whatever EVA has already written. If it doesn't exist yet, create a new text file named `eva.env` in that folder.

---

## Port overrides

The ports EVA runs on aren't part of `eva.env` — the app window itself needs to know them before it can even start the backend that reads that file. Instead, set these as real environment variables on your system before launching EVA:

| Variable | Default | What it controls |
|----------|---------|-------------------|
| `EVA_BACKEND_PORT` | `8000` | The port the backend server listens on. |
| `EVA_FRONTEND_PORT` | `5174` | The port the app's interface is served on. |

Only needed if the default port is already in use by something else on your machine — EVA's startup failure dialog names the port and suggests this if that happens.

Only one EVA can use a data folder at a time: a second copy refuses to start. `EVA_INSTANCE_LOCK_WAIT_SECONDS` (default `10`) is how long a starting EVA waits for one that is still closing, as happens during an update.

---

## Format

`eva.env` is a plain text file. Each line is `KEY=value`. Lines starting with `#` are comments and are ignored. You do not need to restart EVA between saves if using the template below — a full restart is required for changes to take effect.

---

## Full template

Copy the block below, save it as `eva.env` in the correct location, uncomment the lines you want to change, and adjust the values. Lines left commented will use EVA's built-in defaults.

```bash
# ─── Agent engine ─────────────────────────────────────────────────────────────
# MAX_REACT_STEPS=15
# EVA_STEP_HARD_CEILING=300
# EVA_FIRST_CHUNK_TIMEOUT_S=120
# EVA_INTER_CHUNK_TIMEOUT_S=30
# CONTEXT_WATCHDOG_TRIGGER_RATIO=0.85
# CONTEXT_WATCHDOG_FALLBACK_MAX_TOKENS=8192
# DUPLICATE_TOOL_CALL_THRESHOLD_READ_ONLY=5
# DUPLICATE_TOOL_CALL_THRESHOLD_MUTATING=3
# DUPLICATE_TOOL_CALL_THRESHOLD_DESTRUCTIVE=2

# ─── Fallback chain ───────────────────────────────────────────────────────────
# FALLBACK_RETRY_BASE_DELAY_S=0.5
# FALLBACK_RETRY_MAX_DELAY_S=8.0
# FALLBACK_MAX_RETRIES_RATE_LIMIT=2
# FALLBACK_MAX_RETRIES_TIMEOUT=1
# FALLBACK_MAX_RETRIES_PROVIDER_DOWN=2
# FALLBACK_COOLDOWN_BASE_SECONDS=30
# FALLBACK_COOLDOWN_MAX_SECONDS=900
# FALLBACK_COOLDOWN_STREAK_TTL_SECONDS=3600

# ─── Tool execution ────────────────────────────────────────────────────────────
# TOOL_EXECUTION_TIMEOUT_SECONDS=300
# TOOL_MAX_RETRY_ATTEMPTS=3
# DELEGATE_TOOL_EXECUTION_TIMEOUT_SECONDS=1800
# SEARCH_TOOL_MAX_RESULTS=200
# SEARCH_TOOL_TIME_BUDGET_SECONDS=10
# SEARCH_TOOL_MAX_FILES_VISITED=50000
# SEARCH_TOOL_MAX_FILE_BYTES=2097152
# SEARCH_TOOL_MAX_LINE_CHARS=20000
# SEARCH_TOOL_SKIP_DIRS=.git,node_modules,.venv,venv,__pycache__,.mypy_cache,.pytest_cache,.tox

# ─── Shell tool ───────────────────────────────────────────────────────────────
# SHELL_DEFAULT_TIMEOUT_SECONDS=30
# SHELL_MAX_OUTPUT_BYTES=524288
# SHELL_SESSION_TTL_SECONDS=86400
# SHELL_SESSION_MAX_HISTORY=50
# SHELL_MAX_TIMEOUT_SECONDS=300

# ─── HTTP tool ────────────────────────────────────────────────────────────────
# HTTP_TOOL_MAX_RESPONSE_BYTES=10485760
# HTTP_TOOL_MAX_PAYLOAD_BYTES=1048576
# HTTP_TOOL_MAX_TIMEOUT_SECONDS=120

# ─── Hook scripts ─────────────────────────────────────────────────────────────
# HOOK_SCRIPT_MAX_BYTES=1048576
# HOOK_COMMAND_TIMEOUT_SECONDS=30
# HOOK_HTTP_TIMEOUT_SECONDS=10

# ─── MCP servers ──────────────────────────────────────────────────────────────
# ENABLE_MCP=true
# MCP_CONNECT_TIMEOUT_SECONDS=60
# MCP_INIT_TIMEOUT_SECONDS=60
# MCP_CALL_TIMEOUT_SECONDS=60

# ─── Memory ───────────────────────────────────────────────────────────────────
# MEMORY_MIN_MESSAGES_FOR_EXTRACTION=3
# MEMORY_MAX_FACTS_PER_EXTRACTION=5
# MEMORY_MAX_ENTRIES_PER_EXTRACTION=5
# MEMORY_SENSITIVE_GRANT_TTL_SECONDS=3600
# AGENT_MEMORY_ERROR_ENTRY_TTL_DAYS=90

# ─── RAG / Knowledge Base ─────────────────────────────────────────────────────
# CHROMA_PATH=~/eva_workspace/chroma_db
# CHROMA_COLLECTION=eva_rag
# RAG_JOB_TTL_SECONDS=3600
# RAG_INGEST_MAX_CHUNKS=100

# ─── Projects ─────────────────────────────────────────────────────────────────
# PROJECT_SYNC_DAEMON_MAX_STEPS=30
# PROJECT_FILES_MAX_WORKSPACE_ENTRIES=50000

# ─── Background work ──────────────────────────────────────────────────────────
# BACKGROUND_PROCESS_MAX_LIFETIME_SECONDS=14400
# BACKGROUND_PROCESS_TAIL_MAX_BYTES=65536
# BACKGROUND_PROCESS_KILL_GRACE_SECONDS=5.0
# BACKGROUND_PROCESS_SHUTDOWN_KILL_GRACE_SECONDS=2.0
# BACKGROUND_PROCESS_TERMINAL_RETENTION_HOURS=24
# WAKEUP_SCHEDULER_POLL_SECONDS=30
# WAKEUP_MAX_DELAY_SECONDS=172800
# WAKEUP_MAX_PENDING_PER_USER=15
# SCHEDULED_WAKEUP_RETENTION_DAYS=7

# ─── Subagents ────────────────────────────────────────────────────────────────
# MAX_PARALLEL_TASKS=5
# MAX_COORDINATE_PHASES=5
# MAX_COORDINATE_TASKS_PER_PHASE=5
# MAX_COORDINATE_DYNAMIC_AGENTS=3

# ─── Approval gate ────────────────────────────────────────────────────────────
# TOOL_APPROVAL_TIMEOUT_SECONDS=3600
# PER_CONV_APPROVAL_TTL_SECONDS=604800
# APPROVAL_ARGS_PREVIEW_MAX_LEN=120

# ─── Plan-Execute-Verify runner ───────────────────────────────────────────────
# PLAN_APPROVAL_TIMEOUT_SECONDS=3600
# MAX_REPLAN_ATTEMPTS=3
# STEP_EXTENSION_TIMEOUT_SECONDS=3600
# STEP_EXTENSION_HEARTBEAT_SECONDS=60
# PLAN_REVISION_MAX_ROUNDS=2
# PEV_LOOKAHEAD_MAX_SKIP=2
# PEV_LOOKAHEAD_STEPS_CHARS=2000
# PEV_STEP_RECORD_TEXT_CHARS=1200
# PEV_STEP_RECORD_MAX_TOOL_LINES=25
# PEV_STEP_RECORD_TARGET_CHARS=90
# PEV_STEP_RECORD_ERROR_CHARS=120
# PEV_PRIOR_STEPS_MAX_CHARS=6000
# PEV_PLAN_VERIFIER_TRAIL_MAX_CHARS=20000

# ─── Providers & models ───────────────────────────────────────────────────────
# PROVIDER_CAPABILITY_REFRESH_TTL_SECONDS=3600
# PROVIDER_MODEL_CACHE_TTL_SECONDS=300
# LITELLM_COST_MAP_REFRESH_HOURS=24
# OLLAMA_HOST=http://localhost:11434
# OLLAMA_DEFAULT_MODEL=llama3.2:latest
# OLLAMA_CLOUD_BASE_URL=https://ollama.com/v1
# EVA_VISION_ENABLED=true
# IMAGE_INLINE_MAX_BYTES=5242880

# ─── Authentication & security ────────────────────────────────────────────────
# TOKEN_EXPIRE_MINUTES=1440
# REFRESH_TOKEN_EXPIRE_DAYS=7
# EVA_HOST=127.0.0.1

# ─── Database ─────────────────────────────────────────────────────────────────
# DATABASE_URL=sqlite+aiosqlite:///./eva.db

# ─── Workspace & storage ──────────────────────────────────────────────────────
# EVA_WORKSPACE_ROOT=~/eva_workspace
# EVA_WORKSPACE_TTL_DAYS=90
# EVA_CLEANUP_INTERVAL_SECONDS=86400

# ─── Authentication retention ──────────────────────────────────────────────────
# AUTH_AUDIT_LOG_RETENTION_DAYS=180

# ─── Authentication rate limiting ──────────────────────────────────────────────
# AUTH_LOGIN_RATE_LIMIT_WINDOW_SECONDS=900
# AUTH_LOGIN_RATE_LIMIT_MAX_ATTEMPTS=5
# AUTH_SIGNUP_RATE_LIMIT_WINDOW_SECONDS=3600
# AUTH_SIGNUP_RATE_LIMIT_MAX_CALLS=5
# AUTH_REFRESH_RATE_LIMIT_WINDOW_SECONDS=60
# AUTH_REFRESH_RATE_LIMIT_MAX_CALLS=30
# SECRETS_RATE_LIMIT_WINDOW_SECONDS=300
# SECRETS_RATE_LIMIT_MAX_CALLS=10

# ─── Logging ──────────────────────────────────────────────────────────────────
# EVA_LOG_DIR=./logs
# EVA_LOG_SERVER_MAX_BYTES=26214400
# EVA_LOG_OBS_MAX_BYTES=26214400
# EVA_LOG_ERROR_MAX_BYTES=5242880
# EVA_LOG_SERVER_BACKUP_COUNT=16
# EVA_LOG_OBS_BACKUP_COUNT=12
# EVA_LOG_ERROR_BACKUP_COUNT=40
# EVA_LOG_MAX_AGE_DAYS=30
# EVA_LOG_OBS_PROPAGATE=false

# ─── Low-level infrastructure (change only if you know what you're doing) ──────
# EXECUTION_TTL_SECONDS=86400
# EXECUTION_HEARTBEAT_SECONDS=30
# WATCHDOG_INTERVAL_SECONDS=60
# WATCHDOG_RUNNING_TIMEOUT_SECONDS=900
# WATCHDOG_PENDING_TIMEOUT_SECONDS=1800
# WATCHDOG_APPROVAL_TIMEOUT_SECONDS=14400
# WATCHDOG_PLAN_APPROVAL_TIMEOUT_SECONDS=14400
# WATCHDOG_STEP_EXTENSION_TIMEOUT_SECONDS=14400
# WORKER_HEARTBEAT_INTERVAL_SECONDS=15
# WORKER_HEARTBEAT_KEY_TTL_SECONDS=30
# WORKER_LIVENESS_TTL_SECONDS=90
# SSE_HEARTBEAT_SECONDS=30
# SSE_STALE_POLL_SECONDS=30
# BLACKBOARD_TTL_SECONDS=7200
# BLACKBOARD_ENCRYPT=false
# DAEMON_SCHEDULER_POLL_SECONDS=60
# WEBHOOK_RATE_LIMIT_WINDOW_SECONDS=60
# WEBHOOK_RATE_LIMIT_MAX_CALLS=10
# INTENT_CLASSIFIER_MAX_TOKENS=100
# INTENT_CLASSIFIER_TEMPERATURE=0.0
# APPROVAL_HEARTBEAT_INTERVAL_SECONDS=60
# PLAN_APPROVAL_HEARTBEAT_SECONDS=60
# CLEANUP_RETRY_MAX_ATTEMPTS=3
# CLEANUP_RETRY_BASE_DELAY_SECONDS=60
# CLEANUP_RETRY_MAX_DELAY_SECONDS=300

# ─── Questions, task suggestions and chat messages ─────────────────────────────
# QUESTION_TIMEOUT_SECONDS=3600
# TASK_SUGGESTIONS_PER_RUN=3
# TASK_SUGGESTIONS_OPEN_PER_CONVERSATION=10
# TASK_SUGGESTIONS_OPEN_PER_USER=100
# TASK_SUGGESTION_OPEN_DAYS=14
# TASK_SUGGESTIONS_KEEP_DAYS=30
# CHAT_MESSAGES_PER_PAIR_PER_HOUR=20
# CHAT_MESSAGE_WAKES_IN_A_ROW=3
# CHAT_MESSAGE_MAX_CHARS=4000
# CHAT_MESSAGE_MAX_PATHS=10
# CHAT_MESSAGE_REPORT_CHARS=3000
# CHAT_MESSAGES_KEEP_DAYS=30
# EVA_MAX_SUBAGENT_DEPTH=3
# DELEGATE_OUTPUT_SCHEMA_RETRIES=1
# DELEGATE_OUTPUT_SCHEMA_MAX_CHARS=10000

# ─── Safety and approvals ──────────────────────────────────────────────────────
# PROTECTED_PATHS_DEFAULTS_ENABLED=true
# POLICY_PROPOSAL_TTL_DAYS=7
# APPROVAL_CANCEL_POLL_SECONDS=1
# APPROVAL_CONTENT_PREVIEW_MAX_LEN=4000
# EVA_API_RATE_LIMIT_MAX_CALLS=600
# EVA_API_RATE_LIMIT_WINDOW_SECONDS=60
# EVA_CHAT_RATE_LIMIT_MAX_CALLS=30
# EVA_CHAT_RATE_LIMIT_WINDOW_SECONDS=60

# ─── Database copies and custom tools ──────────────────────────────────────────
# EVA_DB_MIGRATION_BACKUP=1
# EVA_DB_MIGRATION_BACKUPS_KEEP=3
# EVA_CUSTOM_TOOLS=1
# EVA_CUSTOM_TOOLS_DIR=

# ─── Storage, cleanup and scratch space ────────────────────────────────────────
# EVA_MIN_FREE_DISK_MB=2048
# EVA_STORAGE_REPORT_MAX_ENTRIES=500000
# EVA_STORAGE_REPORT_MAX_SECONDS=15
# EVA_CLEANUP_MIN_AGE_MINUTES=60
# EVA_CLEANUP_TRASH_DAYS=7
# EVA_CLEANUP_TRASH_MAX_ITEM_MB=100
# EVA_CLEANUP_TRASH_MAX_TOTAL_MB=1024
# EVA_CLEANUP_EMPTY_CHAT_DAYS=7
# EVA_CLEANUP_FAILED_CHAT_DAYS=7
# EVA_CLEANUP_IDLE_CHAT_DAYS=180
# EVA_CLEANUP_SCRATCH_DAYS=30
# EVA_CLEANUP_DB_MIN_RECLAIM_MB=5
# EVA_CLEANUP_LOG_MAX_ENTRIES=500
# SCRATCH_CHAT_DAYS=7
# SCRATCH_FAILED_RUN_DAYS=3

# ─── Conversation record, restore points and rewind ────────────────────────────
# EVA_TRANSCRIPTS_DIR=
# EVA_TRASH_DIR=
# EVA_TRANSCRIPT_SEGMENT_MAX_BYTES=8388608
# EVA_TRANSCRIPT_SEGMENT_MAX_RECORDS=5000
# EVA_TRANSCRIPT_BLOB_THRESHOLD_BYTES=32768
# EVA_TRANSCRIPT_SUPERSEDED_RETENTION_DAYS=7
# EVA_TRANSCRIPT_DAEMON_RUNS_KEEP=50
# EVA_TRANSCRIPT_DAEMON_RUNS_PROTECT_DAYS=30
# EVA_RESTORE_ENABLED=true
# EVA_RESTORE_STRICT=false
# EVA_RESTORE_MAX_FILE_BYTES=52428800
# EVA_RESTORE_MAX_STORE_BYTES=1073741824
# EVA_RESTORE_MAX_DIR_FILES=20000
# EVA_RESTORE_MAX_DIR_BYTES=524288000
# EVA_RESTORE_SCAN_MAX_FILES=20000
# EVA_RESTORE_BASELINE_ENABLED=false
# EVA_FORK_COPY_MAX_BYTES=209715200
# EVA_METRICS_RETENTION_DAYS=90

# ─── Daemons: schedules, queue and scripts ─────────────────────────────────────
# DAEMON_QUEUE_MAX_EVENT_RUNS=10
# DAEMON_SCHEDULE_MIN_GAP_SECONDS=3600
# DAEMON_AGENT_SCHEDULE_MIN_GAP_SECONDS=60
# DAEMON_CATCH_UP_WINDOW_DAYS=7
# DAEMON_CATCH_UP_AFTER_SECONDS=300
# DAEMON_SCHEDULE_JITTER_SECONDS=120
# EVA_SCRIPT_TIMEOUT_SECONDS=300
# EVA_SCRIPT_MAX_OUTPUT_BYTES=65536
# EVA_SCRIPT_MAX_BYTES=262144
# EVA_SCRIPT_AGENT_MAX_CHARS=8000
# EVA_SCRIPT_RETRY_EXIT_CODE=75
# EVA_SCRIPT_PYTHON=

# ─── Models, images and plans ──────────────────────────────────────────────────
# EVA_OPENAI_API=responses
# EVA_IMAGE_DESCRIBE_ENABLED=true
# EVA_IMAGE_DESCRIBE_TIMEOUT_SECONDS=45
# EVA_IMAGE_DESCRIBE_MAX_TOKENS=700
# EVA_IMAGE_DESCRIBE_MAX_CHARS=1500
# DEEPSEEK_PEAK_MULTIPLIER=2.0
# DEEPSEEK_PEAK_HOURS_UTC=1-4,6-10
# DEEPSEEK_OFFPEAK_DATES=
# MALFORMED_TOOL_CALL_MAX_CONSECUTIVE=1
# MALFORMED_TOOL_CALL_MAX_TOTAL=5
# PEV_MAX_CONSECUTIVE_STEP_ERRORS=2
# PEV_PLAN_VERIFIER_RESULT_CLIP_CHARS=200
```

Restart the EVA app for changes to take effect.

> The groupings below are for documentation clarity — all settings are part of a single flat configuration space with no enforced internal separation.

---

## Default session

These are EVA's hardcoded starting-point values, defined in `config/settings.py`. They are **not** configurable via `eva.env` — they are code defaults. Users change them through the EVA UI (Session panel, Providers tab, etc.), and EVA saves those choices to the database and remembers them from that point forward. This table is here for reference only — if you need to change a default for a deployment, edit `config/settings.py` directly.

| Key | Default | Description |
|-----|---------|-------------|
| `provider` | `groq` | Default AI provider for new sessions. |
| `model` | `openai/gpt-oss-20b` | Default model. Must be valid for the chosen provider. |
| `reasoning` | `null` | Default reasoning level. `null` = off. Accepts a level string (`"minimal"` / `"low"` / `"medium"` / `"high"` / `"xhigh"`) or `null`. Stored as a string column in the database since V6.7. |
| `tool_approval_mode` | `auto` | When the Human-in-the-Loop approval gate fires. `auto` = never ask; `always_ask` = ask before every mutating/destructive call; `per_conversation` = ask once per conversation then auto-approve the rest. |
| `allowed_authorities` | `read_only,mutating,destructive` | Which tool authority levels are permitted. Remove levels to restrict what the agent can do system-wide. |
| `agent_mode` | `auto` | How the intent router classifies messages. `auto` = decide dynamically; `chat` = always conversational; `plan_execute` = always run the Plan→Execute→Verify loop. |
| `require_plan_approval` | `false` | When `true`, the PEV runner pauses after generating a plan and waits for a user decision — approve as generated, edit and approve, or reject — before executing any steps. |
| `pii_redaction_enabled` | `false` | When `true`, emails, phone numbers, SSNs and card, bank, passport and licence numbers in your messages are replaced with placeholders (e.g. `<EMAIL_ADDRESS>`) before the message is stored, journaled or sent to the model. Names, locations and dates are deliberately left alone. Detection runs entirely on your machine. See [Privacy & Security](../16-appendix/02-privacy-and-security.md). |
| `pev_lookahead_skip_enabled` | `true` | When `true`, a Plan-Execute-Verify step whose work an earlier step already accomplished is skipped instead of re-run. Never skips the plan's final step. Shown as **Skip completed steps** in Settings → Behaviour. |
| `max_step_extensions` | `2` | Number of times a task may be extended past `MAX_REACT_STEPS` when you choose **Allow more** at the step-limit question. `0` means EVA stops at the limit and gives its best answer instead of asking. Shown as **Step extensions** in Settings → Behaviour. |
| `step_limit_mode` | `ask` | `ask` pauses at the step limit and asks you; `keep_going` passes the limit without asking (never for daemons), up to `EVA_STEP_HARD_CEILING`. Shown as **When a task reaches its step limit** in Settings → Behaviour. |
| `user_memory_enabled` | `true` | Whether EVA extracts and injects user-level memory facts. |
| `agent_memory_enabled` | `true` | Whether EVA uses shared agent-scope memory across conversations. |
| `agent_scope_key` | `null` | Default scope key for agent memory. `null` = disabled until set. Automatically linked to the active project when one is open. |
| `skills_mode` | `auto` | Controls skills catalogue injection. `auto`/`enabled` = inject when skills are loaded; `disabled` = never inject (zero token overhead). |
| `tool_hooks` | `[]` | Default hook definitions applied to tool calls. Empty by default — all tools run unfiltered. |
| `shell_readonly` | `false` | When `true`, the shell tool blocks all non-read-only commands. Useful for review/inspection sessions. |
| `user_timezone` | `null` | IANA timezone string injected into every system prompt (e.g. `Asia/Kolkata`). `null` = not injected. |
| `user_location` | `null` | Free-text location injected into every system prompt (e.g. `Mumbai, India`). `null` = not injected. |
| `user_language` | `null` | BCP-47 language tag injected into every system prompt (e.g. `en-IN`). `null` = not injected. |

---

## Agent engine

Controls the core agent loop and provider timeout behaviour.

| Key | Default | Description |
|-----|---------|-------------|
| `MAX_REACT_STEPS` | `15` | Maximum iterations the ReAct loop may run per execution. Increase for complex multi-step tasks; lower to prevent runaway loops on simpler workloads. Reaching this limit triggers the step-limit question — see `max_step_extensions` and `step_limit_mode` above. |
| `EVA_STEP_HARD_CEILING` | `300` | Safety ceiling: the most tool calls EVA will make in one task without checking with you, even when you chose **Keep going**. At the ceiling it asks again. |
| `EVA_FIRST_CHUNK_TIMEOUT_S` | `120` | Seconds to wait for the very first token from a provider before treating it as a timeout. Reasoning models (Claude extended-thinking, DeepSeek-R1, o3) can be silent for 60–90 s while thinking — 120 s is the safe default. |
| `EVA_INTER_CHUNK_TIMEOUT_S` | `30` | Seconds allowed between consecutive tokens once streaming has started. A 30 s gap almost always means a TCP stall — this fires the fallback chain. |
| `CONTEXT_WATCHDOG_TRIGGER_RATIO` | `0.85` | Once the running conversation reaches this fraction of the model's context window, EVA compresses older tool-call history in place to free up room, keeping the most recent exchange intact. |
| `CONTEXT_WATCHDOG_FALLBACK_MAX_TOKENS` | `8192` | Context-window size assumed for models EVA has no capability data for (used by both the compression trigger above and per-tool-result truncation). A conservative estimate rather than skipping the protection entirely. |
| `DUPLICATE_TOOL_CALL_THRESHOLD_READ_ONLY` | `5` | How many times in a row a read-only tool (e.g. `read_file`, `web_search`) may be called with identical arguments before EVA aborts the step as a stuck loop. Generous, since re-checking or re-polling something read-only is cheap and often legitimate. |
| `DUPLICATE_TOOL_CALL_THRESHOLD_MUTATING` | `3` | Same guard for mutating tools (e.g. `write_file`, `memory_store`). |
| `DUPLICATE_TOOL_CALL_THRESHOLD_DESTRUCTIVE` | `2` | Same guard for destructive tools (e.g. `delete_file`, `git_push`) — the least tolerance, since a repeated identical call here is the most costly to get wrong. The count only tracks *consecutive* repeats of the exact same call; a different call in between resets it, so a legitimate "check, fix, check again" pattern doesn't trip the guard. |

---

## Provider fallback chain

When a provider call fails, EVA retries the same provider a configurable number of times (with exponential backoff) before moving to the next entry in the fallback chain. After enough consecutive failures, that provider enters a cooldown period and is skipped automatically by subsequent executions until it recovers.

**Retry-before-failover** — for rate limits, timeouts, and provider outages:

| Key | Default | Description |
|-----|---------|-------------|
| `FALLBACK_RETRY_BASE_DELAY_S` | `0.5` | Seconds before the first same-provider retry. Doubles with each attempt (exponential backoff). |
| `FALLBACK_RETRY_MAX_DELAY_S` | `8.0` | Ceiling on the backoff delay regardless of retry count. |
| `FALLBACK_MAX_RETRIES_RATE_LIMIT` | `2` | Same-provider retries for a rate-limit (429) response before falling back to the next chain entry. |
| `FALLBACK_MAX_RETRIES_TIMEOUT` | `1` | Same-provider retries for a stalled-connection timeout. |
| `FALLBACK_MAX_RETRIES_PROVIDER_DOWN` | `2` | Same-provider retries for a 5xx or connection-refused response. |

**Cross-execution cooldown** — after retries are exhausted, the provider is put into cooldown and skipped by all subsequent executions until it recovers:

| Key | Default | Description |
|-----|---------|-------------|
| `FALLBACK_COOLDOWN_BASE_SECONDS` | `30` | Initial cooldown duration in seconds. Doubles on each consecutive cooldown-triggering failure for the same provider. |
| `FALLBACK_COOLDOWN_MAX_SECONDS` | `900` (15 min) | Maximum cooldown duration regardless of failure streak length. |
| `FALLBACK_COOLDOWN_STREAK_TTL_SECONDS` | `3600` (1 h) | How long the consecutive-failure streak counter survives before resetting. Ensures a provider that recovers and then fails again starts at the base cooldown rather than escalating from the previous streak. |

---

## Tool execution

| Key | Default | Description |
|-----|---------|-------------|
| `TOOL_EXECUTION_TIMEOUT_SECONDS` | `300` | Maximum wall-clock seconds any single tool invocation may run before it is cancelled and retried. Each retry gets a progressively longer window (doubling, capped at 4× this value), so a tool that's genuinely close to finishing isn't cancelled repeatedly at the exact same timeout. |
| `TOOL_MAX_RETRY_ATTEMPTS` | `3` | Number of retry attempts for transient tool failures before giving up and returning the error to the agent. |
| `DELEGATE_TOOL_EXECUTION_TIMEOUT_SECONDS` | `1800` (30 min) | Timeout override specifically for `delegate_to_agent`, which wraps an entire nested subagent run and needs far more room than a typical single-shot tool. The subagent's own step limit and connection timeouts are the real bound on its work; this is just a generous backstop. |
| `SEARCH_TOOL_MAX_RESULTS` | `200` | Maximum results `search_files`/`find_files` return before truncating with a "narrow your pattern" message, rather than hanging or dumping an unbounded result set. |
| `SEARCH_TOOL_TIME_BUDGET_SECONDS` | `10` | Wall-clock budget for a single file search. When it runs out, the search stops and returns what it found so far, marked as incomplete, so the agent can narrow the path. Searches run on a separate worker, so a slow one never freezes the rest of EVA. |
| `SEARCH_TOOL_MAX_FILES_VISITED` | `50000` | The most files one search will look at before stopping and reporting that its result may be incomplete. |
| `SEARCH_TOOL_MAX_FILE_BYTES` | `2097152` (2 MB) | `search_files` doesn't read inside files larger than this (logs, dumps, databases). |
| `SEARCH_TOOL_MAX_LINE_CHARS` | `20000` | Only the first part of a very long line (such as a minified file) is matched and returned. |
| `SEARCH_TOOL_SKIP_DIRS` | `.git, node_modules, .venv, venv, __pycache__, .mypy_cache, .pytest_cache, .tox` | Comma-separated folder names a search never descends into. This applies only *below* the path the search is pointed at — pointing a search straight at one of these folders still searches it. |

---

## Shell tool

| Key | Default | Description |
|-----|---------|-------------|
| `SHELL_DEFAULT_TIMEOUT_SECONDS` | `30` | Default timeout for individual shell commands. Users may request lower values; they cannot exceed this ceiling. |
| `SHELL_MAX_OUTPUT_BYTES` | `524288` (512 KB) | Maximum stdout/stderr bytes captured from a single shell command. Prevents memory exhaustion from commands like `cat largefile`. |
| `SHELL_SESSION_TTL_SECONDS` | `86400` (24 h) | TTL for the shell session state (current directory, environment variables) stored between tool calls in a conversation. |
| `SHELL_SESSION_MAX_HISTORY` | `50` | Maximum number of command strings retained in the shell session history. |
| `SHELL_MAX_TIMEOUT_SECONDS` | `300` (5 min) | Hard upper bound on how long any single shell command may run, regardless of the timeout requested. Anything meant to run longer belongs in the `background_process` tool instead. |

---

## HTTP tool

| Key | Default | Description |
|-----|---------|-------------|
| `HTTP_TOOL_MAX_RESPONSE_BYTES` | `10485760` (10 MB) | Maximum response body size accepted by the `http_get` / `http_post` tools. Prevents memory exhaustion on large responses. |
| `HTTP_TOOL_MAX_PAYLOAD_BYTES` | `1048576` (1 MB) | Maximum request body size for `http_post` payloads. |
| `HTTP_TOOL_MAX_TIMEOUT_SECONDS` | `120` | Hard ceiling on user-supplied HTTP request timeouts. Users may specify any value; it is silently capped here. |

---

## Hook scripts

| Key | Default | Description |
|-----|---------|-------------|
| `HOOK_SCRIPT_MAX_BYTES` | `1048576` (1 MB) | Maximum file size accepted for an uploaded hook script. |
| `HOOK_COMMAND_TIMEOUT_SECONDS` | `30` | Timeout for shell-script hook execution. |
| `HOOK_HTTP_TIMEOUT_SECONDS` | `10` | Timeout for HTTP hook calls. |

---

## MCP servers

| Key | Default | Description |
|-----|---------|-------------|
| `ENABLE_MCP` | `true` | Master switch for the MCP subsystem. Set to `false` to disable all MCP server connections entirely. |
| `MCP_CONNECT_TIMEOUT_SECONDS` | `60` | Timeout for opening an MCP transport connection. |
| `MCP_INIT_TIMEOUT_SECONDS` | `60` | Timeout for the MCP initialise handshake after the transport connects. |
| `MCP_CALL_TIMEOUT_SECONDS` | `60` | Timeout for MCP tool list fetches and individual tool call operations. |

---

## Memory

| Key | Default | Description |
|-----|---------|-------------|
| `MEMORY_MIN_MESSAGES_FOR_EXTRACTION` | `3` | Minimum number of messages in a conversation before the memory extractor runs. Skips trivial "hello" conversations. |
| `MEMORY_MAX_FACTS_PER_EXTRACTION` | `5` | Maximum number of user facts the model may return in a single extraction call. |
| `MEMORY_MAX_ENTRIES_PER_EXTRACTION` | `5` | Maximum number of agent memory entries the model may return in a single extraction call. |
| `MEMORY_SENSITIVE_GRANT_TTL_SECONDS` | `3600` (1 h) | TTL for sensitive-memory access grants. After this window, access to sensitive memory requires re-approval. |
| `AGENT_MEMORY_ERROR_ENTRY_TTL_DAYS` | `90` | How long an agent-memory entry of type `error` is kept before it expires. Errors are the one kind of memory that goes stale without ever being revisited, so they expire; the other types are kept indefinitely. |

---

## RAG / Knowledge Base

| Key | Default | Description |
|-----|---------|-------------|
| `CHROMA_PATH` | `~/eva_workspace/chroma_db` | Filesystem path for the ChromaDB persistent vector database. Override to store the database on a different drive or volume. |
| `CHROMA_COLLECTION` | `eva_rag` | ChromaDB collection name. Changing this after ingesting documents means existing documents will not be found. |
| `RAG_JOB_TTL_SECONDS` | `3600` (1 h) | TTL for RAG ingestion job status keys. After this window, status for a completed job is no longer queryable. |
| `RAG_INGEST_MAX_CHUNKS` | `100` | Maximum chunks a single `rag_ingest` tool call may index. EVA can add content to your Knowledge Base mid-conversation (not just via manual upload) — this caps how much one call can index at once, so it can't balloon a single step's latency. |

---

## Projects

| Key | Default | Description |
|-----|---------|-------------|
| `PROJECT_SYNC_DAEMON_MAX_STEPS` | `30` | Step budget for the sync daemon EVA automatically creates for every project (see [What are Projects?](../05-projects/01-what-are-projects.md)). This daemon explores your project's workspace and keeps `knowledge.eva` current — automatically at creation, or on demand via **Sync now**. |
| `PROJECT_FILES_MAX_WORKSPACE_ENTRIES` | `50000` | The most workspace files a project's Files tab will list. A project backed by a very large codebase shows the first files in path order, with a notice that the list was cut short. Knowledge and uploaded files are never cut. Ordinary projects never reach this. |

---

## Background work

Settings for background processes (`background_process`) and paused tasks (`schedule_wakeup`). See [Background work](../03-tools/01-what-are-tools.md#background-work).

| Key | Default | Description |
|-----|---------|-------------|
| `BACKGROUND_PROCESS_MAX_LIFETIME_SECONDS` | `14400` (4 h) | A background process still running after this long is stopped automatically — a hard ceiling so nothing runs unattended indefinitely. |
| `BACKGROUND_PROCESS_TAIL_MAX_BYTES` | `65536` (64 KB) | Maximum output returned by one read of a process's log. |
| `BACKGROUND_PROCESS_KILL_GRACE_SECONDS` | `5.0` | How long EVA waits after asking a process to stop before force-killing it. |
| `BACKGROUND_PROCESS_SHUTDOWN_KILL_GRACE_SECONDS` | `2.0` | The same grace period, used specifically when EVA itself is quitting rather than when you click Stop. Shorter, since the whole app is closing anyway. |
| `BACKGROUND_PROCESS_TERMINAL_RETENTION_HOURS` | `24` | How long the record and log of a stopped, crashed or finished process are kept before the daily cleanup deletes them. Running processes are never removed by this. |
| `WAKEUP_SCHEDULER_POLL_SECONDS` | `30` | How often EVA checks whether a paused task is due to resume, or the background task it's watching has finished. |
| `WAKEUP_MAX_DELAY_SECONDS` | `172800` (48 h) | Longest a task may pause for in a single wait. Also the fallback limit when a task waits on another task with no delay of its own, so a wait can never hang forever. |
| `WAKEUP_MAX_PENDING_PER_USER` | `15` | Maximum paused tasks you can have at once. |
| `SCHEDULED_WAKEUP_RETENTION_DAYS` | `7` | How long the record of a resumed or cancelled pause is kept. |

---

## Subagents (multi-agent)

| Key | Default | Description |
|-----|---------|-------------|
| `MAX_PARALLEL_TASKS` | `5` | Maximum subagents that can run concurrently in a `parallel_delegate` call. Increase for heavier parallelism; be mindful of provider rate limits. |
| `MAX_COORDINATE_PHASES` | `5` | Maximum number of phases the `coordinate` tool may plan across. |
| `MAX_COORDINATE_TASKS_PER_PHASE` | `5` | Maximum subagent tasks per phase in the `coordinate` tool. |
| `MAX_COORDINATE_DYNAMIC_AGENTS` | `3` | Maximum temporary agent personas the `coordinate` tool may invent in a single plan when nothing in your registry fits. Separate from the two limits above: they bound how much work is planned, this bounds how many never-before-seen agents one unreviewed planning step can create. |

---

## Human-in-the-loop approval gate

| Key | Default | Description |
|-----|---------|-------------|
| `TOOL_APPROVAL_TIMEOUT_SECONDS` | `3600` (1 h) | Maximum seconds the approval gate waits for user approve/reject before auto-cancelling the execution. |
| `PER_CONV_APPROVAL_TTL_SECONDS` | `604800` (7 days) | TTL for the per-conversation auto-approval record (`per_conversation` mode). Once a user approves within a conversation, this controls how long that approval remains valid. |
| `APPROVAL_ARGS_PREVIEW_MAX_LEN` | `120` | Maximum character length of an argument value shown in the approval UI preview. Longer values are truncated with `…<truncated>`. |

---

## Plan-Execute-Verify runner

| Key | Default | Description |
|-----|---------|-------------|
| `PLAN_APPROVAL_TIMEOUT_SECONDS` | `3600` (1 h) | Seconds to wait for a user decision (approve/edit/reject) on a generated plan before auto-cancelling the execution. |
| `MAX_REPLAN_ATTEMPTS` | `3` | Maximum adaptive re-planning attempts per execution. If verification keeps failing after this many replans, the runner accepts the failure rather than looping indefinitely. |
| `STEP_EXTENSION_TIMEOUT_SECONDS` | `3600` (1 h) | Seconds to wait for a Continue/Stop decision at the step-limit gate before automatically stopping the execution. |
| `STEP_EXTENSION_HEARTBEAT_SECONDS` | `60` | How often the step-limit gate refreshes its TTL while waiting for your decision. |
| `PLAN_REVISION_MAX_ROUNDS` | `2` | Maximum times a plan you reject with feedback is revised and re-shown for approval before a further rejection cancels the execution instead. |
| `PEV_LOOKAHEAD_MAX_SKIP` | `2` | Most upcoming steps EVA may skip in one go when a step's work already covers them (the **Skip completed steps** feature). A hard ceiling regardless of what the verifier reports. |
| `PEV_LOOKAHEAD_STEPS_CHARS` | `2000` | Size cap for the list of upcoming steps shown to the verifier when it checks for skippable work. |
| `PEV_STEP_RECORD_TEXT_CHARS` | `1200` | Maximum characters of an earlier step's own text carried forward into later steps. |
| `PEV_STEP_RECORD_MAX_TOOL_LINES` | `25` | Maximum tool-call lines kept per step in that record (the most recent; older ones are counted, not listed). |
| `PEV_STEP_RECORD_TARGET_CHARS` | `90` | Maximum characters of "what the tool acted on" in each tool-call line. |
| `PEV_STEP_RECORD_ERROR_CHARS` | `120` | Maximum characters of an error message in each tool-call line. |
| `PEV_PRIOR_STEPS_MAX_CHARS` | `6000` | Size cap for the whole "work already done" block added to each step. When a plan is long, older steps are cut down to a title and one line first, so the newest stay complete. |
| `PEV_PLAN_VERIFIER_TRAIL_MAX_CHARS` | `20000` | Same block, for the one-time final check of the finished plan. Larger, since nothing follows it that needs prompt room. |

---

## Providers & models

| Key | Default | Description |
|-----|---------|-------------|
| `PROVIDER_CAPABILITY_REFRESH_TTL_SECONDS` | `3600` (1 h) | How often EVA refreshes its capability database from the LiteLLM pricing dataset. |
| `PROVIDER_MODEL_CACHE_TTL_SECONDS` | `300` (5 min) | TTL for the live model-listing cache. After this window, the next model list request fetches fresh from the provider API. |
| `LITELLM_COST_MAP_REFRESH_HOURS` | `24` | How many hours before the LiteLLM cost map is considered stale and re-fetched. |
| `OLLAMA_HOST` | `http://localhost:11434` | Base URL for the local Ollama server. Override if Ollama runs on a different port or host. (Can also be set through the EVA UI in Account → Local Models.) |
| `OLLAMA_DEFAULT_MODEL` | `llama3.2:latest` | Default Ollama model used when no model is explicitly selected. |
| `OLLAMA_CLOUD_BASE_URL` | `https://ollama.com/v1` | Base URL for the Ollama Cloud API. Only change if Ollama changes their API endpoint. |
| `EVA_VISION_ENABLED` | `true` | Master switch for sending images to the model as real images (screenshots from the browser tools, images you attach). Only takes effect for models EVA has confirmed can read images. Set to `false` to turn it off everywhere — for a cost or privacy reason, say — and images fall back to a text placeholder. |
| `IMAGE_INLINE_MAX_BYTES` | `5242880` (5 MB) | Largest single image sent to the model as a real image. Larger ones fall back to the text placeholder rather than bloating the request. |

---

## Questions, suggestions and chat messages

| Key | Default | Description |
|-----|---------|-------------|
| `QUESTION_TIMEOUT_SECONDS` | `3600` | How long a question EVA asks you with its question card waits for an answer. Nobody answering does not end the run: EVA is told you may be away and carries on or stops |
| `TASK_SUGGESTIONS_PER_RUN` | `3` | Most suggested-task cards one run may offer (withdrawing one buys no more) |
| `TASK_SUGGESTIONS_OPEN_PER_CONVERSATION` | `10` | Most open (not yet started or dismissed) suggestions one conversation may hold |
| `TASK_SUGGESTIONS_OPEN_PER_USER` | `100` | Most open suggestions you may hold across all conversations |
| `TASK_SUGGESTION_OPEN_DAYS` | `14` | An open suggestion nobody acted on expires after this many days |
| `TASK_SUGGESTIONS_KEEP_DAYS` | `30` | A settled suggestion (started, dismissed, withdrawn, expired) is deleted this many days later |
| `CHAT_MESSAGES_PER_PAIR_PER_HOUR` | `20` | Most messages a parent and a child chat may exchange per hour, in both directions. Automatic reports don't count |
| `CHAT_MESSAGE_WAKES_IN_A_ROW` | `3` | Most times messages may wake one chat in a row without you writing in it. Past it, a message waits for the chat's next turn and you are told |
| `CHAT_MESSAGE_MAX_CHARS` | `4000` | Longest message between chats; longer content goes by file path or the receiver reads the sender's chat |
| `CHAT_MESSAGE_MAX_PATHS` | `10` | Most file paths one message may name |
| `CHAT_MESSAGE_REPORT_CHARS` | `3000` | How much of a child's final answer is quoted in its automatic report |
| `CHAT_MESSAGES_KEEP_DAYS` | `30` | Days a delivered message's row is kept (the chats' own records keep the message itself) |
| `EVA_MAX_SUBAGENT_DEPTH` | `3` | How many levels below the main agent a subagent may delegate further |
| `DELEGATE_OUTPUT_SCHEMA_RETRIES` | `1` | How many more times a helper whose answer doesn't match the requested answer format is asked again |
| `DELEGATE_OUTPUT_SCHEMA_MAX_CHARS` | `10000` | Largest answer format (JSON schema) accepted |

---

## Safety and approvals

| Key | Default | Description |
|-----|---------|-------------|
| `PROTECTED_PATHS_DEFAULTS_ENABLED` | `true` | Whether the built-in list of protected files (environment files, keys, credential files, EVA's own files) is in force. Your own patterns in Settings are separate and unaffected. See [Approvals](../02-conversations/04-approvals.md#protected-files) |
| `POLICY_PROPOSAL_TTL_DAYS` | `7` | How long a proposed change to a project's rules waits for your decision before it expires and is never applied |
| `APPROVAL_CANCEL_POLL_SECONDS` | `1` | How often a tool call waiting for your answer checks whether its run was cancelled meanwhile |
| `APPROVAL_CONTENT_PREVIEW_MAX_LEN` | `4000` | How many characters of a long argument (a file's contents, a script) an approval card shows, for tools where that argument *is* what is being approved |
| `EVA_API_RATE_LIMIT_MAX_CALLS` / `EVA_API_RATE_LIMIT_WINDOW_SECONDS` | `600` / `60` | Requests one account may make to the local API per window. `0` turns the limit off |
| `EVA_CHAT_RATE_LIMIT_MAX_CALLS` / `EVA_CHAT_RATE_LIMIT_WINDOW_SECONDS` | `30` / `60` | Message sends (each starts a model run) one account may make per window. `0` turns the limit off |

---

## Database copies and custom tools

| Key | Default | Description |
|-----|---------|-------------|
| `EVA_DB_MIGRATION_BACKUP` | `1` | Before an update changes the database's structure, EVA makes a checked copy into `backups\` in the data folder. It is skipped for a new database, one already up to date, or when there isn't enough free disk. If the copy fails, the update goes ahead (and the failure is logged). `0` turns it off |
| `EVA_DB_MIGRATION_BACKUPS_KEEP` | `3` | How many of those copies are kept (the newest) |
| `EVA_CUSTOM_TOOLS` | `1` | Load custom tools from the custom tools folder. `0` turns that off |
| `EVA_CUSTOM_TOOLS_DIR` | `<data folder>\tools\custom` | Where custom tools are loaded from. The folder is never created for you, and a missing folder is fine. A file tool can't write there, and a shell command that writes there asks first, because the files run as code |

---

## Storage, cleanup and scratch space

See [Storage and Cleanup](../14-analytics/02-storage-and-cleanup.md).

| Key | Default | Description |
|-----|---------|-------------|
| `EVA_MIN_FREE_DISK_MB` | `2048` | Free-space floor on the workspace drive. Below it EVA refuses to *start* uploads, file-writing tools and shell commands. Reading and deleting still work. `0` turns it off |
| `EVA_STORAGE_REPORT_MAX_ENTRIES` | `500000` | Most files the storage report will count before marking a figure "at least" |
| `EVA_STORAGE_REPORT_MAX_SECONDS` | `15` | Time budget for the storage report |
| `EVA_CLEANUP_MIN_AGE_MINUTES` | `60` | The cleaner skips anything changed more recently than this |
| `EVA_CLEANUP_TRASH_DAYS` | `7` | How long items stay in the trash |
| `EVA_CLEANUP_TRASH_MAX_ITEM_MB` | `100` | An item larger than this is deleted outright, never moved to the trash |
| `EVA_CLEANUP_TRASH_MAX_TOTAL_MB` | `1024` | The most one account's trash may hold; what wouldn't fit is deleted |
| `EVA_CLEANUP_EMPTY_CHAT_DAYS` | `7` | The cleaner offers a never-used chat at least this old |
| `EVA_CLEANUP_FAILED_CHAT_DAYS` | `7` | …a chat whose every run failed and is at least this old |
| `EVA_CLEANUP_IDLE_CHAT_DAYS` | `180` | …a chat untouched for this long |
| `EVA_CLEANUP_SCRATCH_DAYS` | `30` | Scratch files and restore points of a chat are offered when nothing changed for this many days |
| `EVA_CLEANUP_DB_MIN_RECLAIM_MB` | `5` | The database is offered for compacting when at least this much of it is free space |
| `EVA_CLEANUP_LOG_MAX_ENTRIES` | `500` | Lines kept in the cleaner's own log (never file paths) |
| `SCRATCH_CHAT_DAYS` | `7` | A chat's scratch folder goes to the trash this many days after its last message |
| `SCRATCH_FAILED_RUN_DAYS` | `3` | A failed or stopped daemon run keeps its scratch this many days, then it is deleted |

---

## Conversation record, restore points and rewind

| Key | Default | Description |
|-----|---------|-------------|
| `EVA_TRANSCRIPTS_DIR` | `%USERPROFILE%\.eva\transcripts` (installed app) | Where the record of every conversation and daemon run is kept. Not in the workspace, by design |
| `EVA_TRASH_DIR` | next to the record folder | Where cleaned-up items wait in the trash |
| `EVA_TRANSCRIPT_SEGMENT_MAX_BYTES` | `8388608` (8 MB) | A record file is closed and a new one started at this size… |
| `EVA_TRANSCRIPT_SEGMENT_MAX_RECORDS` | `5000` | …or this many entries, whichever comes first |
| `EVA_TRANSCRIPT_BLOB_THRESHOLD_BYTES` | `32768` (32 KB) | A field larger than this is stored once, by content hash, and referenced |
| `EVA_TRANSCRIPT_SUPERSEDED_RETENTION_DAYS` | `7` | Turns removed by a rewind, edit or retry are purged once no undo is offered and they are this old |
| `EVA_TRANSCRIPT_DAEMON_RUNS_KEEP` | `50` | Run records kept per daemon |
| `EVA_TRANSCRIPT_DAEMON_RUNS_PROTECT_DAYS` | `30` | A daemon run record is never pruned while it is younger than this |
| `EVA_RESTORE_ENABLED` | `true` | Save restore points before file changes (what lets a rewind put files back) |
| `EVA_RESTORE_STRICT` | `false` | When `true`, a file change is refused if its restore point can't be saved. When `false` it goes ahead and is marked "no restore point" |
| `EVA_RESTORE_MAX_FILE_BYTES` | `52428800` (50 MB) | Largest file a restore point will save |
| `EVA_RESTORE_MAX_STORE_BYTES` | `1073741824` (1 GB) | Most restore-point data per conversation |
| `EVA_RESTORE_MAX_DIR_FILES` / `EVA_RESTORE_MAX_DIR_BYTES` | `20000` / `524288000` | Largest folder (files / bytes) EVA will save as one restore point |
| `EVA_RESTORE_SCAN_MAX_FILES` | `20000` | Most files compared before and after a shell command |
| `EVA_RESTORE_BASELINE_ENABLED` | `false` | When `true`, EVA saves a baseline of the folder at the first shell command, so a file a shell command overwrites can later be restored |
| `EVA_FORK_COPY_MAX_BYTES` | `209715200` (200 MB) | A fork of a conversation with no project copies its scratch folder once, up to this size |
| `EVA_METRICS_RETENTION_DAYS` | `90` | How long a finished run's detail is kept before it is folded into your usage totals. `0` = never by age |

---

## Daemons: schedules, queue and scripts

| Key | Default | Description |
|-----|---------|-------------|
| `DAEMON_QUEUE_MAX_EVENT_RUNS` | `10` | How many webhook and event starts may wait behind a running daemon; further ones are refused |
| `DAEMON_SCHEDULE_MIN_GAP_SECONDS` | `3600` | Least time between two runs of a clock schedule set from the screen |
| `DAEMON_AGENT_SCHEDULE_MIN_GAP_SECONDS` | `60` | The same, for a schedule EVA sets through its daemon tools |
| `DAEMON_CATCH_UP_WINDOW_DAYS` | `7` | A time missed while EVA was closed runs once, late, if it is at most this old; older ones are dropped |
| `DAEMON_CATCH_UP_AFTER_SECONDS` | `300` | A run that starts later than this after its time counts as a catch-up and is marked with how late it was |
| `DAEMON_SCHEDULE_JITTER_SECONDS` | `120` | A fixed per-daemon start delay (0 to this many seconds) so schedules don't all fire on the minute |
| `EVA_SCRIPT_TIMEOUT_SECONDS` | `300` | Longest a script daemon's script may run |
| `EVA_SCRIPT_MAX_OUTPUT_BYTES` | `65536` (64 KB) | Output kept per stream; the rest is dropped |
| `EVA_SCRIPT_MAX_BYTES` | `262144` (256 KB) | Largest script that can be saved |
| `EVA_SCRIPT_AGENT_MAX_CHARS` | `8000` | Longest script EVA may save itself, because you must be able to read all of it in the approval |
| `EVA_SCRIPT_RETRY_EXIT_CODE` | `75` | The exit code a script uses to say "failed for now, try again" |
| `EVA_SCRIPT_PYTHON` | *(auto)* | Name or path of the Python a script daemon should use; by default EVA picks the first interpreter that runs |

---

## Models, images and plans

| Key | Default | Description |
|-----|---------|-------------|
| `EVA_OPENAI_API` | `responses` | Which OpenAI interface to use: `responses` (OpenAI's newer API) or `chat` (the older chat-completions API, as a way back) |
| `EVA_IMAGE_DESCRIBE_ENABLED` | `true` | Write a short description of an image a tool returns, for later turns |
| `EVA_IMAGE_DESCRIBE_TIMEOUT_SECONDS` | `45` | Time allowed for that description |
| `EVA_IMAGE_DESCRIBE_MAX_TOKENS` | `700` | Most tokens the description may use |
| `EVA_IMAGE_DESCRIBE_MAX_CHARS` | `1500` | Longest description kept |
| `DEEPSEEK_PEAK_MULTIPLIER` | `2.0` | DeepSeek's peak price as a multiple of its off-peak price (used for cost estimates) |
| `DEEPSEEK_PEAK_HOURS_UTC` | `1-4,6-10` | The peak hours, UTC, Monday to Friday |
| `DEEPSEEK_OFFPEAK_DATES` | *(empty)* | Comma-separated dates (`2026-12-31,2027-01-01`) that are off-peak all day, such as Chinese public holidays on a weekday. Empty means such a day is priced at the peak rate |
| `MALFORMED_TOOL_CALL_MAX_CONSECUTIVE` | `1` | A tool call whose arguments can't be read is not run and the model may try again; this caps how many replies in a row may do that |
| `MALFORMED_TOOL_CALL_MAX_TOTAL` | `5` | …and how many in all within one loop |
| `PEV_MAX_CONSECUTIVE_STEP_ERRORS` | `2` | This many plan steps in a row whose model call fails end the plan |
| `PEV_PLAN_VERIFIER_RESULT_CLIP_CHARS` | `200` | The plan's final goal check also sees this many characters of each successful tool result. `0` turns it off |

---

## Authentication & security

| Key | Default | Description |
|-----|---------|-------------|
| `TOKEN_EXPIRE_MINUTES` | `1440` (24 h) | Access token lifetime in minutes. Lower this for stricter session security (users will need to log in more often). |
| `REFRESH_TOKEN_EXPIRE_DAYS` | `7` | Refresh token lifetime in days. After this period, the user must log in again. |
| `EVA_HOST` | `127.0.0.1` | Network address the EVA server listens on. The default accepts connections from this computer only. Set to `0.0.0.0` only if you deliberately want other devices on your network to be able to reach it — see [Privacy & Security](../16-appendix/02-privacy-and-security.md). |

---

## Database

| Key | Default | Description |
|-----|---------|-------------|
| `DATABASE_URL` | `sqlite+aiosqlite:///./eva.db` | SQLAlchemy async database URL. Defaults to local SQLite, which is appropriate for single-user desktop use. For multi-user deployments, override with a PostgreSQL connection string: `postgresql+asyncpg://user:pass@localhost/eva_db`. |

---

## Workspace & storage

| Key | Default | Description |
|-----|---------|-------------|
| `EVA_WORKSPACE_ROOT` | `~/eva_workspace` | Root directory for all user workspace files (projects, skills, hooks, RAG uploads, conversation scratch directories). Override to place the workspace on a different drive. |
| `EVA_WORKSPACE_TTL_DAYS` | `90` | Number of days a conversation scratch directory must be untouched before the daily cleanup task may delete it. Only affects `conversations/{id}/` subdirectories — never the main workspace, projects, RAG, memory, skills, or hooks. |
| `EVA_CLEANUP_INTERVAL_SECONDS` | `86400` (24 h) | How often the workspace cleanup background loop runs. |

---

## Authentication retention

| Key | Default | Description |
|-----|---------|-------------|
| `AUTH_AUDIT_LOG_RETENTION_DAYS` | `180` | Days the login/logout/failed-attempt audit log is kept before the daily cleanup task deletes old rows. Auth sessions themselves are purged as soon as they're actually dead (revoked or past their refresh-token expiry), independent of this setting — this only controls the security audit trail's own retention window. No regulatory requirement applies to EVA; adjust to your own policy. |

---

## Authentication rate limiting

Applies to the unauthenticated endpoints — `POST /auth/login`, `POST /auth/signup`, `POST /auth/refresh`. EVA binds to all network interfaces by default (see [Network Exposure](../16-appendix/02-privacy-and-security.md) for why this matters even for a single-user install), so these are reachable by any device on the same network, not just your own machine. `/chat` and `/execute` already require a valid login token and are not separately rate-limited.

Login uses a dual-key limiter — both your IP address and your account name are tracked separately, and **only failed attempts count**. A successful login clears both counters, so mistyping your password a few times before getting it right never locks you out. The lockout is temporary, not permanent, and lifts automatically once the window passes.

| Key | Default | Description |
|-----|---------|-------------|
| `AUTH_LOGIN_RATE_LIMIT_WINDOW_SECONDS` | `900` (15 min) | Sliding window for counting failed login attempts. |
| `AUTH_LOGIN_RATE_LIMIT_MAX_ATTEMPTS` | `5` | Failed attempts allowed within the window (per IP, and separately per account) before a temporary lockout. |
| `AUTH_SIGNUP_RATE_LIMIT_WINDOW_SECONDS` | `3600` (1 h) | Sliding window for the signup limiter (per IP, every call counts). |
| `AUTH_SIGNUP_RATE_LIMIT_MAX_CALLS` | `5` | Signup calls allowed per IP within the window. |
| `AUTH_REFRESH_RATE_LIMIT_WINDOW_SECONDS` | `60` | Sliding window for the token-refresh limiter (per IP, every call counts). |
| `AUTH_REFRESH_RATE_LIMIT_MAX_CALLS` | `30` | Refresh calls allowed per IP within the window. Deliberately generous — refresh tokens are high-entropy and not realistically guessable, so this is an anti-hammering backstop rather than brute-force protection, and shouldn't trip during normal multi-tab/multi-device use. |
| `SECRETS_RATE_LIMIT_WINDOW_SECONDS` | `300` (5 min) | Sliding window for saving provider API keys. Each save makes a live check against the provider, so this limits how much a stolen login could spend of your provider quota. Counted per account. |
| `SECRETS_RATE_LIMIT_MAX_CALLS` | `10` | Key saves allowed per account within the window — generous for normal key rotation. |

---

## Logging

| Key | Default | Description |
|-----|---------|-------------|
| `EVA_LOG_DIR` | `<project_root>/logs/` | Directory for all server log files. In packaged deployments, set this to a known writable path (e.g. `%USERPROFILE%\.eva\logs`) before starting the backend. |
| `EVA_LOG_SERVER_MAX_BYTES` | `26214400` (25 MB) | Per-file size cap for the main server log before a mid-day rotation is triggered. |
| `EVA_LOG_OBS_MAX_BYTES` | `26214400` (25 MB) | Per-file size cap for the observability log. |
| `EVA_LOG_ERROR_MAX_BYTES` | `5242880` (5 MB) | Per-file size cap for the error log. |
| `EVA_LOG_SERVER_BACKUP_COUNT` | `16` | Number of rotated server log files to retain. |
| `EVA_LOG_OBS_BACKUP_COUNT` | `12` | Number of rotated observability log files to retain. |
| `EVA_LOG_ERROR_BACKUP_COUNT` | `40` | Number of rotated error log files to retain. |
| `EVA_LOG_MAX_AGE_DAYS` | `30` | Rolled-over log files older than this many days are removed at startup and at every rollover, in addition to the file-count cap. `0` disables the age limit. |
| `EVA_LOG_OBS_PROPAGATE` | `false` | When `true`, observability events also appear in `server.log`. Useful for local debugging; keep `false` in production for a clean log split. |

---

## Low-level infrastructure

The settings below control internal timing and resource management. The defaults are safe for all normal deployments. Only change these if you have a specific reason — mistuning them can cause executions to be falsely declared stuck or allow runaway processes.

| Key | Default | Description |
|-----|---------|-------------|
| `EXECUTION_TTL_SECONDS` | `86400` (24 h) | How long a completed execution record is retained in the broker before expiry. |
| `EXECUTION_HEARTBEAT_SECONDS` | `30` | How often the runner writes a heartbeat into the execution record. The watchdog uses this to detect stalled executions. |
| `WATCHDOG_INTERVAL_SECONDS` | `60` | How often the watchdog scans all active executions for stuck states. |
| `WATCHDOG_RUNNING_TIMEOUT_SECONDS` | `900` (15 min) | If an execution in RUNNING, PLANNING, or VERIFYING state has not written a heartbeat within this window, it is declared hung and aborted. |
| `WATCHDOG_PENDING_TIMEOUT_SECONDS` | `1800` (30 min) | Timeout for an execution stuck in PENDING (never reached RUNNING). |
| `WATCHDOG_APPROVAL_TIMEOUT_SECONDS` | `14400` (4 h) | Safety-net timeout for executions stuck waiting on a tool approval. This is a backstop — the gate's own `TOOL_APPROVAL_TIMEOUT_SECONDS` fires first. |
| `WATCHDOG_PLAN_APPROVAL_TIMEOUT_SECONDS` | `14400` (4 h) | The same safety net for executions stuck waiting on a plan decision (approve / edit / reject). Backstop for `PLAN_APPROVAL_TIMEOUT_SECONDS`. |
| `WATCHDOG_STEP_EXTENSION_TIMEOUT_SECONDS` | `14400` (4 h) | The same safety net for executions stuck at the step-limit "Continue?" prompt. Backstop for `STEP_EXTENSION_TIMEOUT_SECONDS`. Kept as three separate settings so each can be tuned independently. |
| `WORKER_HEARTBEAT_INTERVAL_SECONDS` | `15` | How often the worker refreshes its liveness beacon. |
| `WORKER_HEARTBEAT_KEY_TTL_SECONDS` | `30` | TTL for the worker heartbeat key. Must be greater than `WORKER_HEARTBEAT_INTERVAL_SECONDS`. |
| `WORKER_LIVENESS_TTL_SECONDS` | `90` | TTL for the worker liveness beacon. Must be greater than 2× `WORKER_HEARTBEAT_INTERVAL_SECONDS`. |
| `SSE_HEARTBEAT_SECONDS` | `30` | How often the SSE event feed sends a keepalive comment to prevent proxy/browser connection timeouts. |
| `SSE_STALE_POLL_SECONDS` | `30` | Maximum seconds the SSE generator waits for an execution that has disappeared from the broker. |
| `BLACKBOARD_TTL_SECONDS` | `7200` (2 h) | Default TTL for the execution blackboard (shared scratchpad between agent and subagents). Extended on every write; deleted on execution completion. |
| `BLACKBOARD_ENCRYPT` | `false` | When `true`, blackboard values are encrypted at rest using AES-GCM. Requires the `cryptography` Python package. |
| `DAEMON_SCHEDULER_POLL_SECONDS` | `60` | How often the daemon scheduler checks for daemons due to run. |
| `WEBHOOK_RATE_LIMIT_WINDOW_SECONDS` | `60` | Sliding-window duration for the webhook rate limiter. |
| `WEBHOOK_RATE_LIMIT_MAX_CALLS` | `10` | Maximum webhook calls allowed per token within the rate limit window. |
| `INTENT_CLASSIFIER_MAX_TOKENS` | `100` | Maximum tokens the LLM intent classifier may use in its response. The classifier returns a single classification word, but a budget of 100 is needed to accommodate models with mandatory reasoning that consume tokens before producing their final answer. |
| `INTENT_CLASSIFIER_TEMPERATURE` | `0.0` | Temperature for the intent classifier. `0.0` = fully deterministic. |
| `APPROVAL_HEARTBEAT_INTERVAL_SECONDS` | `60` | How often the approval gate refreshes TTL while blocking. |
| `PLAN_APPROVAL_HEARTBEAT_SECONDS` | `60` | How often the plan approval gate refreshes TTL while blocking. |
| `CLEANUP_RETRY_MAX_ATTEMPTS` | `3` | How many times a failed pass of the daily cleanup (old sessions, logs, processes, and so on) is retried before it's deferred to the next daily run and logged as an error. |
| `CLEANUP_RETRY_BASE_DELAY_SECONDS` | `60` | Delay before the first cleanup retry. Doubles each attempt. |
| `CLEANUP_RETRY_MAX_DELAY_SECONDS` | `300` (5 min) | Ceiling on the cleanup retry delay. |

---

> **Next:** [EVA vs Competitors](../16-appendix/01-eva-vs-competitors.md) — how EVA compares to Claude, ChatGPT, Cursor, and other products in the space.
