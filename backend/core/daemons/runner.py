# core/daemons/runner.py
#
# G-008: Daemon Agent runner
#
# Executes a single daemon run: builds an AgentEngine from the DaemonConfig,
# runs it with the configured trigger_message, and returns a result summary.
#
# Design notes:
#   - Daemon runs use a minimal ConversationExecution (no SSE buffer, no shadow)
#     since daemons run in the background without a live SSE consumer.
#   - The daemon's blackboard is created fresh per run (per execution_id).
#   - caller_agent_name is set to the daemon's name so inter-agent messaging
#     and blackboard ownership work correctly (G-004/G-007).
#   - Output is captured in memory; the daemon can also write to its own
#     long-term memory via memory_store (if the tool is in its whitelist).
#   - Errors are logged and returned as {success: False, error: "..."}.
#     The caller (scheduler or trigger endpoint) decides what to do.

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from typing import Optional

from datetime import datetime, timezone

from core.db.models import DaemonConfig
from core.execution.models import ConversationExecution, CancellationToken, ExecutionStatus

logger = logging.getLogger(__name__)


def _classify_error(exc: Exception) -> str:
    """
    Classify an exception as 'transient' or 'permanent'.
    Transient errors (API rate limits, network timeouts) are worth retrying.
    Permanent errors (bad config, missing tool, auth failure) are not.
    Returns the failure class string stored on the daemon record.
    """
    msg = str(exc).lower()
    transient_markers = (
        "rate limit", "timeout", "connection", "network", "503", "502",
        "429", "server error", "temporarily unavailable",
    )
    if any(m in msg for m in transient_markers):
        return "transient"
    return "permanent"

_SCRIPT_TRIGGER = "Run the daemon's saved script (a scheduled or manual run)."
_DEFAULT_TRIGGER = (
    "You have been activated. "
    "Check your inbox for messages from other agents (use read_agent_messages), "
    "then proceed with your configured tasks."
)


async def run_daemon(
    daemon: DaemonConfig,
    execution_id: Optional[str] = None,
    override_trigger: Optional[str] = None,
) -> dict:
    """
    Execute one run of the given daemon agent.

    Parameters
    ----------
    daemon       : DaemonConfig DB row.
    execution_id : Pre-generated execution ID from the trigger endpoint so that
                   the caller can register it in the response before the run
                   starts.  A new UUID is generated if not supplied.

    Returns
    -------
    {
        "success":      bool,
        "output":       str,   # final text output from the agent
        "error":        str,   # set if success is False
        "execution_id": str,
        "failure_class": str,  # "transient" | "permanent" | ""
    }
    """
    if execution_id is None:
        execution_id = str(uuid.uuid4())
    user_id = daemon.user_id

    logger.info(
        "Daemon run starting",
        extra={"daemon": daemon.name, "execution_id": execution_id, "user_id": user_id},
    )

    # ------------------------------------------------------------------
    # Register this execution in the broker execution registry so that
    # GET /executions/{id}/status works for daemon runs exactly as it
    # does for normal chat executions.
    # ------------------------------------------------------------------
    # daemon.id is the stable id of this daemon's run records and conversation.
    # It never changes even if the daemon is renamed, and has no colon
    # (which is illegal in Windows paths).
    daemon_conv_id = daemon.id


    # Registered through ExecutionRegistry (not the broker directly) so this
    # execution's ConversationExecution -- carrying the real cancel_token --
    # is reachable by GET /executions/running and POST /cancel, exactly like
    # a conversational execution. Previously daemons were only written to the
    # broker's status hash, which nothing ever read cancellation back out of
    # (POST /daemons/{name}/cancel flipped that hash's status field but had
    # no way to reach the token this run's AgentEngine actually checks).
    # `execution` stays None on failure so the fallback branch below still
    # runs the daemon standalone -- broker/registry issues are non-fatal to
    # daemon execution, same as the pre-existing behaviour.
    execution: Optional[ConversationExecution] = None
    try:
        from core.execution import execution_registry
        execution = await execution_registry.create_execution_record(
            conversation_id=daemon_conv_id,
            user_id=user_id,
            session_id="",
            execution_mode="daemon",
            execution_id=execution_id,
            initial_message=override_trigger or daemon.trigger_message or _DEFAULT_TRIGGER,
        )
        execution.status = ExecutionStatus.RUNNING  # daemons skip the PENDING/queued phase
        from core.execution.redis_registry import redis_execution_registry
        await redis_execution_registry.mark_execution_running(execution_id)
    except Exception as exc:
        logger.warning(
            "Daemon: could not register execution in ExecutionRegistry "
            "(non-fatal — daemon will still run, but won't be listable/"
            "cancellable via /executions/running): %s", exc,
        )

    # ------------------------------------------------------------------
    # B-058: Phase 1 — INSERT execution_metrics row at run start.
    # Captures the run even if the server crashes mid-execution.
    # The watchdog will mark any stuck "running" rows as "aborted" (B-059).
    # ------------------------------------------------------------------
    project_id = getattr(daemon, "project_id", None)
    try:
        from core.db.session import AsyncSessionLocal as _ASL
        from core.db.repository import ExecutionMetricsRepo as _EMRepo
        async with _ASL() as _start_db:
            await _EMRepo.upsert(_start_db, {
                "execution_id":   execution_id,
                "conversation_id": daemon_conv_id,
                "user_id":        user_id,
                "status":         "running",
                "triggered_by":   "daemon",
                "daemon_name":    daemon.name,
                "project_id":     project_id,
                "started_at":     datetime.now(timezone.utc),   # Gap 11
            })
            # Enforce last-50 retention policy per daemon.
            # ⚠️ Intentional: runs beyond the 50 most recent are purged.
            # See B-058 in EVA_Backlog.md for rationale.
            await _EMRepo.purge_old_daemon_runs(
                _start_db, user_id, daemon.name, keep=50
            )
    except Exception as _exc:
        logger.warning("Daemon: could not write phase-1 metrics: %s", _exc)

    # ------------------------------------------------------------------
    # Build blackboard using LocalBroker adapter
    # ------------------------------------------------------------------
    blackboard = None
    try:
        from core.blackboard import ExecutionBlackboard
        from core.broker import local_broker as _broker
        blackboard = ExecutionBlackboard(
            redis=await _broker.connect(),   # LocalRedisAdapter (duck-typed broker client)
            execution_id=execution_id,
        )
    except Exception as exc:
        logger.warning("Daemon: could not create blackboard: %s", exc)

    # ------------------------------------------------------------------
    # Minimal execution context — no SSE streaming needed for daemons.
    # If registration above succeeded, `execution` is already the live,
    # registered object (with a reachable cancel_token) -- just attach the
    # fields the registry doesn't know how to build (blackboard, caller
    # name). Only build a fresh standalone object as a fallback when
    # registration itself failed.
    # ------------------------------------------------------------------
    if execution is None:
        execution = ConversationExecution(
            execution_id=execution_id,
            conversation_id=daemon_conv_id,
            user_id=user_id,
            session_id="",
            status=ExecutionStatus.RUNNING,
            buffer=None,          # type: ignore[arg-type]  — no SSE buffer for daemon runs
            cancel_token=CancellationToken(),
            execution_mode="daemon",
        )
    execution.blackboard = blackboard
    execution.caller_agent_name = daemon.name

    # ------------------------------------------------------------------
    # Resolve provider / model / api_key from user session
    #
    # No hardcoded provider/model fallback (V6.4): EVA has no default model
    # of its own. If neither the daemon config nor the user session has a
    # provider/model set, that is a real configuration failure -- routed
    # through the same finalisation path as any other pre-flight error
    # below (agent_configured guard) rather than silently guessing one.
    # ------------------------------------------------------------------
    # The user's saved settings (approval mode, protected paths, hooks, model) are loaded by a request or a chat run, not by this
    # one: after a restart with nobody signed in the session is blank. Load them first.
    from core.auth.hydration import ensure_user_session
    await ensure_user_session(user_id)
    from config.settings import get_user_session
    session  = get_user_session(user_id)
    if daemon.provider:
        # A provider override is a provider+model PAIR: never combine it with
        # the session's model, which belongs to a different provider.
        provider = daemon.provider
        model    = daemon.model
    else:
        provider = session.get("provider")
        model    = daemon.model or session.get("model")
    api_key  = session.get("api_key", "")
    agent_configured = bool(provider and model)

    # P-05a: a script-mode daemon runs a saved script and makes no model call, so it needs no provider, key or usability check
    # (it runs when no provider is configured, which is part of the point).
    is_script = getattr(daemon, "execution_mode", "agent") == "script"
    if is_script:
        agent_configured = False

    # V6.59 Phase 5: run-time usability gate (core/providers/usability.py).
    # The saved choice may have gone stale -- key removed, model unusable. Use
    # the first usable candidate (this daemon's target, then the session's
    # fallback chain); if none is usable the run is recorded as a permanent
    # ConfigurationError with the reason, instead of failing opaquely mid-run.
    _unusable_msg = ""
    _fallbacks    = session.get("fallback_chain") or []
    if agent_configured:
        from core.providers.usability import plan_run
        _plan = plan_run(provider, model, _fallbacks)
        if _plan.ok:
            provider, model = _plan.primary["provider"], _plan.primary["model"]
            _fallbacks      = _plan.fallbacks
            if _plan.promoted:
                logger.warning(
                    "Daemon %s: configured provider unusable (%s) -- running on fallback %s/%s",
                    daemon.name, _plan.primary_problem.reason, provider, model,
                )
        else:
            agent_configured = False
            _unusable_msg    = f"Daemon '{daemon.name}': {_plan.failure_message()}"

    # ------------------------------------------------------------------
    # B-082: Resolve project context for project-linked daemons.
    #
    # Three things are wired up when daemon.project_id is set:
    #   1. execution.project_workspace  — file tools resolve relative paths
    #      against the project's codebase root, not the daemon scratch dir
    #   2. execution.parent_project_id  — project-scoped MCPs become available
    #      (MCPRuntime uses this to include project-specific MCP configs)
    #   3. System prompt augmented with project context block (goals, policies,
    #      tasks) so the daemon is self-orienting — it knows what the project is
    #      about and what the rules are without requiring the user to hard-code
    #      that information in the daemon config
    #
    # A daemon's run records are deliberately NOT written to the project
    # workspace; they live in the record store (core/record). Only the daemon's
    # output feeds back into the project via the artifact updater (already implemented).
    #
    # Non-fatal: if the project fetch fails the daemon runs without context.
    # ------------------------------------------------------------------
    daemon_system_prompt = daemon.system_prompt or ""
    allowed_mcp_servers = None
    if daemon.project_id:
        try:
            from core.db.session import AsyncSessionLocal as _DASL
            from core.db.repository import ProjectRepo as _DProjRepo
            async with _DASL() as _proj_db:
                _dproj = await _DProjRepo.get(
                    _proj_db, project_id=daemon.project_id, user_id=user_id
                )
            if _dproj:
                # 1. Workspace — file tools use the project codebase root
                if _dproj.workspace_path:
                    execution.project_workspace = _dproj.workspace_path
                    logger.debug(
                        "Daemon: project workspace attached",
                        extra={
                            "daemon": daemon.name,
                            "project_id": daemon.project_id,
                            "workspace_path": _dproj.workspace_path,
                        },
                    )

                # 2. MCP scope — project-scoped MCPs available to this daemon
                execution.parent_project_id = daemon.project_id
                if getattr(_dproj, "allowed_mcp_servers", None):
                    allowed_mcp_servers = _dproj.allowed_mcp_servers

                # 3. Project context — inject goals, policies, tasks
                from core.project.manager import ProjectManager as _DPM
                _ctx = _DPM.load_context(
                    user_id=user_id,
                    project_id=daemon.project_id,
                    tier="focused",  # project.eva + policies.eva + tasks.eva (~600 tokens)
                    workspace_path=execution.project_workspace,
                )
                if _ctx:
                    daemon_system_prompt = daemon_system_prompt + "\n\n" + _ctx
                    logger.debug(
                        "Daemon: project context injected into system prompt",
                        extra={
                            "daemon": daemon.name,
                            "project_id": daemon.project_id,
                            "context_chars": len(_ctx),
                        },
                    )

                # 4. Where the project's agent memory is (A-24). A daemon gets no automatic memory (memory_provider=None, so a
                # scheduled run does not pay for it every time); with this line it can find the project's memory itself with
                # memory_recall, and what it stores with memory_store lands there by default.
                from core.memory.scope import with_project_memory_hint
                daemon_system_prompt = with_project_memory_hint(daemon_system_prompt, daemon.project_id, daemon.tools)
        except Exception as _dpe:
            logger.warning(
                "Daemon: could not resolve project context — running without it: %s",
                _dpe,
                extra={"daemon": daemon.name, "project_id": daemon.project_id},
            )

    # P-27: this run's scratch folder (in the project's folder for a project daemon, else in the daemon's own folder): made now, told
    # to the model as a relative path, given to a script as EVA_SCRATCH; deleted when the run ends well (finish_daemon_run below).
    from core import scratch as _scratch
    _scratch_rel = await asyncio.to_thread(_scratch.attach, execution)
    if _scratch_rel:
        _sep = chr(10) * 2 if daemon_system_prompt else ""
        daemon_system_prompt = daemon_system_prompt + _sep + _scratch.prompt_line(_scratch_rel, daemon_run=True)

    # ------------------------------------------------------------------
    # Sync MCP tools for this daemon's user. Daemons run standalone (no
    # parent execution to inherit a dynamic_registry from -- see worker.py
    # for the conversational/PEV equivalent), so this mirrors that same
    # sync call independently. Non-fatal: a sync failure just means the
    # daemon runs without MCP tools this run, same as worker.py's handling.
    # ------------------------------------------------------------------
    from core.tools.dynamic_registry import DynamicToolRegistry
    from core.mcp.manager import MCPManager
    dynamic_registry = DynamicToolRegistry()
    try:
        # a script-mode daemon has no tools to offer a model, so it starts no MCP servers
        if not is_script:
            from core.db.session import AsyncSessionLocal as _MASL
            async with _MASL() as _mcp_db:
                await MCPManager(registry=dynamic_registry).register_tools_for_user(
                    _mcp_db, user_id, allowed_mcp_servers=allowed_mcp_servers
                )
    except Exception as _mcp_exc:
        logger.warning(
            "Daemon: MCP tool registration failed (non-fatal): %s",
            _mcp_exc,
            extra={"daemon": daemon.name, "execution_id": execution_id},
        )

    # ------------------------------------------------------------------
    # Build restricted tool registry
    # ------------------------------------------------------------------
    from core.tools.user_registry import UserToolRegistry
    allowed_tools = daemon.tools or []
    child_tools   = UserToolRegistry(
        default_tools=True,
        enabled_tools=allowed_tools,
        dynamic_registry=dynamic_registry,
        # allowed_tools=[] means "all user tools" (existing convention);
        # otherwise actually restrict the default toolset too -- previously
        # daemon.tools only gated custom/MCP tools, not defaults, despite
        # its own docstring calling it an "allowed tool names" list.
        allowed_default_tools=set(allowed_tools) if allowed_tools else None,
    )

    # ------------------------------------------------------------------
    # Run the daemon (skipped entirely if provider/model are unconfigured)
    # ------------------------------------------------------------------
    # a script daemon has no agent to "activate": its default trigger says what happens, not "check your inbox"
    trigger = override_trigger or daemon.trigger_message or (_SCRIPT_TRIGGER if is_script else _DEFAULT_TRIGGER)
    messages = [{"role": "user", "content": trigger}]

    output_parts:     list[str] = []
    success           = True
    error_msg         = ""
    failure_class     = ""
    error_type        = ""   # Gap 4: exception class name, mirrors worker.py path
    prompt_tokens     = 0
    completion_tokens = 0
    reasoning_tokens  = 0
    cached_tokens     = 0

    _run_start = time.monotonic()  # Gap 5: capture start time for duration_ms

    if is_script:
        # --------------------------------------------------------------
        # P-05a: run the saved script; no model call, no tokens
        # --------------------------------------------------------------
        from core.record import context as _record_context  # noqa: PLC0415
        from core.record.recorder import RecordWriter as _RecordWriter  # noqa: PLC0415
        _run_record = _RecordWriter.for_daemon_run(user_id, daemon.id, execution_id, execution_id=execution_id)
        _record_token = _record_context.set_current(_run_record)
        # the same cancel bridge the agent branch uses: POST /cancel marks the broker, this flips the token the script waits on
        from core.execution.worker import _watch_for_external_cancellation
        _script_cancel_watcher = asyncio.create_task(
            _watch_for_external_cancellation(execution), name=f"daemon-cancel-watcher-{execution_id}",
        )
        try:
            await _run_record.user_message(trigger, subtype="daemon_trigger")
            success, script_output, error_msg, error_type, failure_class = await _run_script_mode(
                daemon, execution, execution_id, trigger, _run_record,
            )
            if script_output:
                output_parts.append(script_output)
        except asyncio.CancelledError:
            success, error_msg, failure_class, error_type = False, "Daemon run was cancelled.", "transient", "CancelledError"
            logger.warning("Daemon run cancelled: %s", daemon.name)
        except Exception as exc:
            success, error_msg, error_type = False, str(exc), type(exc).__name__
            failure_class = _classify_error(exc)
            logger.exception("Daemon script run raised an exception",
                             extra={"daemon": daemon.name, "execution_id": execution_id})
        finally:
            _script_cancel_watcher.cancel()
            try:
                await _script_cancel_watcher
            except asyncio.CancelledError:
                pass
            try:
                _record_context.reset(_record_token)
            except Exception:
                pass
    elif not agent_configured:
        success       = False
        error_msg     = _unusable_msg or (
            f"Daemon '{daemon.name}' has no provider/model configured "
            "(neither the daemon config nor the user session has one set)."
        )
        failure_class = "permanent"
        error_type    = "ConfigurationError"
        logger.warning(
            "Daemon run skipped — no provider/model configured",
            extra={"daemon": daemon.name, "execution_id": execution_id},
        )
    else:
        # --------------------------------------------------------------
        # Build AgentEngine
        # --------------------------------------------------------------
        from core.tools.dispatcher import ToolDispatcher
        from core.agent_engine import AgentEngine

        dispatcher = ToolDispatcher()
        # TR-07 (shadow mode): this run's record, in a folder of its own; background calls made during the run
        # land on it too.
        from core.record import context as _record_context  # noqa: PLC0415
        from core.record.recorder import RecordWriter as _RecordWriter  # noqa: PLC0415
        _run_record = _RecordWriter.for_daemon_run(user_id, daemon.id, execution_id, execution_id=execution_id)
        _record_token = _record_context.set_current(_run_record)
        await _run_record.user_message(trigger, subtype="daemon_trigger")
        agent = AgentEngine(
            record_sink=_run_record,
            provider=provider,
            api_key=api_key,
            model=model,
            system_prompt=daemon_system_prompt,
            reasoning=None,
            tools=child_tools,
            dispatcher=dispatcher,
            session_id=None,
            memory_provider=None,
            execution=execution,
            fallback_chain=_fallbacks,  # V6.5 Phase 3 (usable entries only -- V6.59 Phase 5)
            max_steps=max(1, daemon.max_steps or 5),
            dynamic_registry=dynamic_registry,
        )

        # Background broker-poll watcher -- same mechanism worker.py uses for
        # conversational executions (see _watch_for_external_cancellation()'s
        # docstring there for the full "why"). Required because a daemon's
        # own chunk-consumption loop below can't observe a cancel signal
        # while it's sitting inside a single in-flight tool/LLM call; this
        # task polls the broker independently and flips this run's actual
        # cancel_token the moment POST /cancel marks it cancelled in the
        # broker. Reused, not reimplemented, to avoid two divergent copies
        # of the same cancellation bridge.
        from core.execution.worker import _watch_for_external_cancellation
        _cancel_watcher = asyncio.create_task(
            _watch_for_external_cancellation(execution),
            name=f"daemon-cancel-watcher-{execution_id}",
        )
        try:
            async for chunk in agent.call(messages, stream=True):
                chunk_type = getattr(chunk, "type", "")
                if chunk_type == "text":
                    content = getattr(chunk, "content", "")
                    output_parts.append(content)
                elif chunk_type == "tool_call":
                    pass
                elif chunk_type == "usage":
                    # Gap 7: accumulate token counts from UsageChunk
                    prompt_tokens     += getattr(chunk, "prompt_tokens",     0) or 0
                    completion_tokens += getattr(chunk, "completion_tokens", 0) or 0
                    reasoning_tokens  += getattr(chunk, "reasoning_tokens",  0) or 0
                    cached_tokens     += getattr(chunk, "cached_tokens",     0) or 0
                elif chunk_type == "error":
                    error_msg     = getattr(chunk, "message", "Unknown error")
                    success       = False
                    failure_class = "permanent"   # agent-level errors are not retried
                    error_type    = "AgentError"
                    break
        except asyncio.CancelledError:
            success       = False
            error_msg     = "Daemon run was cancelled."
            failure_class = "transient"
            error_type    = "CancelledError"
            logger.warning("Daemon run cancelled: %s", daemon.name)
        except Exception as exc:
            success       = False
            error_msg     = str(exc)
            failure_class = _classify_error(exc)
            error_type    = type(exc).__name__
            logger.exception(
                "Daemon run raised an exception",
                extra={"daemon": daemon.name, "execution_id": execution_id},
            )
        finally:
            _cancel_watcher.cancel()
            try:
                await _cancel_watcher
            except asyncio.CancelledError:
                pass
            try:
                _record_context.reset(_record_token)
            except Exception:
                pass

    _duration_ms = int((time.monotonic() - _run_start) * 1000)  # Gap 5

    output = "".join(output_parts)

    # ------------------------------------------------------------------
    # A run that was cancelled is recorded as cancelled, with the reason.
    #
    # The engine stops quietly when its cancel token is set (no error, no exception), so without this the run looked like a
    # clean finish: "completed", no error, the daemon's failure count reset. That is what a rejected or timed-out approval
    # and a user cancel both produced. A cancel is neither a success nor a failure: it is not counted as one (a rejected
    # tool call three times must not disable the daemon) and it is not retried.
    # ------------------------------------------------------------------
    cancelled = False
    cancel_reason = ""
    if (
        (agent_configured or is_script)
        and getattr(getattr(execution, "cancel_token", None), "cancelled", False) is True
        and error_type not in ("CancelledError", "ConfigurationError")
    ):
        cancelled = True
        cancel_reason, error_msg = await _cancel_outcome(execution, execution_id, daemon.name)
        success       = False
        failure_class = "cancelled"
        error_type    = {
            "approval_timeout":   "ApprovalTimeout",
            "user_rejected_tool": "ApprovalRejected",
        }.get(cancel_reason, "Cancelled")

    # The run is over: say so in the registry too. GET /executions/running reads the in-memory status, and nothing set it at the
    # end of a daemon run, so a daemon run that had finished kept being listed as "running" until the server restarted.
    _settle_in_memory(execution, cancelled=cancelled, success=success)
    # P-27: a run that ended well leaves no scratch behind; a failed or stopped run's is kept a few days for debugging
    await asyncio.to_thread(_scratch.finish_daemon_run, execution, bool(success and not cancelled))

    # ------------------------------------------------------------------
    # Update broker execution status to match the outcome
    # ------------------------------------------------------------------
    try:
        from core.execution.redis_registry import redis_execution_registry
        if cancelled:
            pass   # already "cancelled" in the broker, with its reason: whoever cancelled it wrote that
        elif success:
            await redis_execution_registry.mark_execution_finished(execution_id)
        else:
            await redis_execution_registry.mark_execution_failed(execution_id, error_msg)
    except Exception as exc:
        logger.warning("Daemon: could not update broker execution status: %s", exc)

    logger.info(
        "Daemon run finished",
        extra={
            "daemon":        daemon.name,
            "execution_id":  execution_id,
            "success":       success,
            "cancelled":     cancelled,
            "output_chars":  len(output),
        },
    )

    # B-051: publish daemon event for the user-facing SSE feed.
    try:
        from core.events_publisher import publish_user_event
        await publish_user_event(
            user_id=user_id,
            event="daemon.cancelled" if cancelled else ("daemon.completed" if success else "daemon.failed"),
            execution_id=execution_id,
            daemon_name=daemon.name,
            summary=(
                f"Daemon '{daemon.name}' was cancelled: {error_msg[:120]}"
                if cancelled
                else f"Daemon '{daemon.name}' completed successfully."
                if success
                else f"Daemon '{daemon.name}' failed: {error_msg[:120]}"
            ),
            extra={"cancel_reason": cancel_reason} if cancelled else None,
        )
    except Exception:
        pass

    # B-094 (was dead as B-056): fire project artifact updater if this daemon
    # is linked to a project. Uses daemon.project_id directly — no DB fetch
    # needed, it's on the model. daemon_conv_id (= daemon.id) is the stable
    # id of the daemon's runs -- kept here only for the updater's own logging,
    # not for a DB lookup (see conversation_text below).
    #
    # Excluded: "system"-kind daemons (currently just the project's own
    # auto-created sync daemon) already write to this project's .eva files
    # directly via skill-runner's project_artifact_write calls during the
    # run itself. Running this hook for one too would be a second,
    # redundant LLM extraction pass over that daemon's own thin top-level
    # summary ("delegated to skill-runner, completed") -- real risk of a
    # weaker model producing duplicate/low-value content from a
    # content-free summary, not just wasted tokens.
    #
    # 2026-08-18: was a name-string comparison against sync_daemon_name(),
    # a fragile check coupled to a computed slug rather than a real type.
    # daemon.kind == "system" is the same behavior (only the auto-created
    # sync daemon is ever given that kind, via api/projects.py's
    # _ensure_sync_daemon()), just no longer name-coupled.
    if (
        success
        and not is_script           # a script run has no model output to extract project knowledge from
        and getattr(daemon, "project_id", None)
        and getattr(daemon, "kind", "standard") != "system"
    ):
        try:
            from core.project.artifact_updater import project_artifact_updater
            from config.settings import get_user_session
            # B-094: the DB has no Message rows for a daemon run (daemons
            # write .eva files directly, by design, to avoid message-table
            # growth for repetitive automated runs) -- so pass this run's
            # own in-memory trigger + output directly instead of a
            # conversation_id the updater could never find anything for.
            asyncio.create_task(
                project_artifact_updater.update(
                    project_id=daemon.project_id,
                    conversation_id=daemon_conv_id,
                    conversation_text=f"USER: {trigger}\nASSISTANT: {output}",
                    user_id=user_id,
                    session=get_user_session(user_id),
                    execution_id=execution_id,
                    workspace_path=getattr(execution, "project_workspace", None),
                )
            )
        except Exception as _exc:
            logger.debug("B-094: could not fire project artifact updater for daemon: %s", _exc)

    # ------------------------------------------------------------------
    # B-058: Phase 2 — UPDATE execution_metrics row at run end.
    # Records final status, duration, model/provider, token counts, and error.
    # ------------------------------------------------------------------
    try:
        from core.db.session import AsyncSessionLocal as _ASL2
        from core.db.repository import ExecutionMetricsRepo as _EMRepo2
        final_status = "cancelled" if cancelled else ("completed" if success else "failed")
        _now = datetime.now(timezone.utc)
        async with _ASL2() as _end_db:
            await _EMRepo2.upsert(_end_db, {
                "execution_id":       execution_id,
                "conversation_id":    daemon_conv_id,
                "user_id":            user_id,
                "status":             final_status,
                "triggered_by":       "daemon",
                "daemon_name":        daemon.name,
                "project_id":         project_id,
                "termination_reason": error_type if not success else "success",  # Gap 4: exception class name, consistent with worker path
                "error_message":      error_msg if not success else None,
                "duration_ms":        _duration_ms,                          # Gap 5
                # a script run asks no model: the session's model it would have inherited is not what ran
                "model_used":         None if is_script else model,           # Gap 6
                "provider_used":      None if is_script else provider,        # Gap 6
                "prompt_tokens":      prompt_tokens,                          # Gap 7
                "completion_tokens":  completion_tokens,                      # Gap 7
                "reasoning_tokens":   reasoning_tokens,                       # Gap 7
                "cached_tokens":      cached_tokens,
                "completed_at":       _now,
            })
    except Exception as _exc:
        logger.warning("Daemon: could not write phase-2 metrics: %s", _exc)

    # Keep the newest runs' records only, now (a daemon that runs every minute would otherwise pile up a day of run folders
    # before the daily retention pass trims them). Never fails the run.
    try:
        from core.record.retention import prune_one_daemon
        await asyncio.to_thread(prune_one_daemon, user_id, daemon.id)
    except Exception as _exc:  # noqa: BLE001
        logger.debug("Daemon: could not trim old run records: %s", _exc)


    return {
        "success":       success,
        "output":        output,
        "error":         error_msg,
        "execution_id":  execution_id,
        "failure_class": failure_class,
        # True when the run was cancelled (a rejected or timed-out approval, or a user cancel): not a success and not a
        # failure, so the caller records neither (daemon_registry.record_cancelled).
        "cancelled":     cancelled,
        "cancel_reason": cancel_reason,
    }


def _settle_in_memory(execution, *, cancelled: bool, success: bool) -> None:
    """Set the run's in-memory status to how it ended (completed, failed or cancelled), unless it is already a final one."""
    final = (ExecutionStatus.COMPLETED, ExecutionStatus.FAILED, ExecutionStatus.CANCELLED, ExecutionStatus.ABORTED)
    if getattr(execution, "status", None) in final:
        return                                  # e.g. the approval gate has already marked a cancelled run
    execution.status = (
        ExecutionStatus.CANCELLED if cancelled else ExecutionStatus.COMPLETED if success else ExecutionStatus.FAILED
    )
    try:
        execution.completed_at = time.time()
    except Exception:  # noqa: BLE001 -- a stand-in object without the field
        pass


async def _run_script_mode(daemon, execution, execution_id: str, trigger: str, record) -> tuple:
    """
    One run of a script-mode daemon (P-05a): (success, output, error_message, error_type, failure_class).

    The script must be saved and unchanged since it was saved (core/daemons/scripts.py); then it is run as its own process
    (core/daemons/script_runner.py). What happened is written to the run's record: the script's name, exit code, and what it
    printed. A cancel is returned as a cancelled outcome and `run_daemon` records it as a cancelled run.
    """
    from core.daemons import script_runner
    from core.daemons.scripts import script_registry

    user_id = daemon.user_id
    name = (getattr(daemon, "script_name", None) or "").strip()
    if not name:
        return False, "", f"Daemon '{daemon.name}' is in script mode but names no script.", "ConfigurationError", "permanent"
    verified = await script_registry.verify(user_id, name)
    if not verified.ok:
        await record.note(f"Script '{name}' was not run: {verified.reason}")
        return False, "", verified.reason, "ScriptNotApproved", "permanent"

    from utils.workspace import get_conversation_dir
    cwd = getattr(execution, "project_workspace", None) or str(await asyncio.to_thread(get_conversation_dir, user_id, daemon.id))
    payload = {
        "daemon": daemon.name, "run_id": execution_id, "trigger": trigger, "workspace": cwd,
        "project_id": getattr(daemon, "project_id", None), "script": name,
        "started_at": datetime.now(timezone.utc).isoformat(),
    }
    from core import scratch as _scratch
    env_extra = {"EVA_DAEMON_NAME": daemon.name, "EVA_RUN_ID": execution_id, "EVA_WORKSPACE": cwd,
                 "EVA_PROJECT_ID": getattr(daemon, "project_id", None) or "",
                 **await asyncio.to_thread(_scratch.env_for, execution)}          # P-27: EVA_SCRATCH, this run's scratch folder
    payload["scratch"] = env_extra.get(_scratch.ENV_NAME)
    result = await script_runner.run_script(
        verified.path, cwd=cwd, payload=payload, env_extra=env_extra, cancel_token=getattr(execution, "cancel_token", None),
    )
    classified = script_runner.classify(result)
    lines = [f"Script '{name}' {'finished' if result.outcome == 'exited' else result.outcome} "
             f"(exit code {result.exit_code}, {result.duration_ms} ms)."]
    if result.stdout:
        lines.append("stdout:" + chr(10) + result.stdout)
    if result.stderr:
        lines.append("stderr:" + chr(10) + result.stderr)
    if result.truncated:
        lines.append(f"(output was cut at {script_runner.SCRIPT_MAX_OUTPUT_BYTES // 1024} KB per stream)")
    await record.note(chr(10).join(lines))
    return classified.success, result.stdout, classified.message, classified.error_type, classified.failure_class


async def _cancel_outcome(execution, execution_id: str, daemon_name: str) -> tuple[str, str]:
    """
    (reason, message) for a daemon run that was cancelled.

    The reason is what the cancel site recorded: the approval gate puts "approval_timeout" or "user_rejected_tool" on the
    execution (with the tool's name), POST /cancel writes "user" into the broker's record of the run. The message is what the
    run record and the daemon's notification show.
    """
    reason = getattr(execution, "cancel_reason", "") or ""
    tool = getattr(execution, "cancel_detail", "") or "a tool call"
    if not reason:
        try:
            from core.execution.redis_registry import redis_execution_registry
            client = await redis_execution_registry.connect()
            reason = (await client.hget(f"execution:{execution_id}", "cancel_reason")) or ""
        except Exception:  # noqa: BLE001 -- the reason is for the message only
            reason = ""
    if reason == "approval_timeout":
        from config.settings import TOOL_APPROVAL_TIMEOUT_SECONDS
        waited = (
            f"{TOOL_APPROVAL_TIMEOUT_SECONDS} seconds" if TOOL_APPROVAL_TIMEOUT_SECONDS < 120
            else f"{round(TOOL_APPROVAL_TIMEOUT_SECONDS / 60)} minutes"
        )
        return reason, f"Cancelled: '{tool}' needed your approval and none came within {waited}."
    if reason == "user_rejected_tool":
        return reason, f"Cancelled: you rejected '{tool}'."
    if reason == "user":
        return reason, "Cancelled by the user."
    return reason or "cancelled", "Cancelled before it finished."
