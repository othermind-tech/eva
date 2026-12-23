# core/project/policy_approval.py
"""
Who decides a change to a project's policies.eva (policy approval, 2026-11-17).

policies.eva is injected into every prompt of the project, so a line planted there steers every later turn.
Whoever makes the change -- the agent through project_artifact_write, the post-turn ProjectArtifactUpdater, or a
daemon -- the user decides, by the per-user setting policy_approval_mode (same values as tool_approval_mode):

    always_ask       (default) every change waits for the user
    per_conversation asked once; later changes in that conversation apply
    auto             applied without asking

How each path honours it:
  * the agent tool, in a conversation: the dispatcher asks through the normal approval gate (core/tools/approval.py,
    scope "policy"), so the user sees the request live;
  * the post-turn updater and a daemon: nobody is there to ask, so a change that needs approval is saved as a
    ProjectPolicyProposal and applied only when the user approves it. A proposal expires after
    POLICY_PROPOSAL_TTL_DAYS and is then never applied;
  * a daemon is never blocked: it does not wait for an answer. Its change waits as a proposal (or applies in auto).

"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from logging import getLogger
from typing import Any, Dict, List, Optional, Tuple

from config.settings import POLICY_PROPOSAL_TTL_DAYS, ToolApprovalMode, get_user_session
from core.db.repository import PolicyProposalRepo
from core.project.eva_format import append_entry, set_section, read_file as read_eva_file, write_file as write_eva_file
from core.project.manager import ProjectManager
from tools.default.file_tools import replace_first_match

logger = getLogger(__name__)

POLICIES_FILE = "policies.eva"
VALID_ACTIONS = ("append", "replace_section", "edit")

_SUMMARY_MAX_CHARS = 300


def get_policy_mode(user_id: str) -> str:
    """The user's policy_approval_mode; anything unknown means ask."""
    mode = (get_user_session(user_id) or {}).get("policy_approval_mode") or ToolApprovalMode.ALWAYS_ASK.value
    return mode if mode in {m.value for m in ToolApprovalMode} else ToolApprovalMode.ALWAYS_ASK.value


async def policy_change_needs_approval(user_id: str, conversation_id: Optional[str]) -> bool:
    """True when a policy change made now (in this conversation) must wait for the user."""
    mode = get_policy_mode(user_id)
    if mode == ToolApprovalMode.AUTO.value:
        return False
    if mode == ToolApprovalMode.PER_CONVERSATION.value and conversation_id:
        from core.tools.approval import is_conversation_approved
        return not await is_conversation_approved(conversation_id, scope="policy")
    return True


def normalise_instruction(inst: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The fields of a policies.eva change, validated; None when it is not a usable change."""
    action = (inst.get("action") or "").strip().lower()
    content = (inst.get("content") or "").strip()
    old_string, new_string = inst.get("old_string"), inst.get("new_string")
    if action not in VALID_ACTIONS:
        return None
    if action in ("append", "replace_section") and not content:
        return None
    if action in ("append", "replace_section") and all(
        ln.lstrip().startswith("#") for ln in content.splitlines() if ln.strip()
    ):
        return None                    # only comment lines: stripped before the prompt, so the rule would do nothing
    if action == "edit" and (not isinstance(old_string, str) or not isinstance(new_string, str)):
        return None
    out: Dict[str, Any] = {"file": "policies", "action": action}
    if action == "replace_section":
        out["section"] = (inst.get("section") or "POLICIES").strip().upper()
    if action in ("append", "replace_section"):
        out["content"] = content
    else:
        out["old_string"], out["new_string"] = old_string, new_string
    return out


def summarise_instruction(inst: Dict[str, Any]) -> str:
    """One readable line saying what the change would do, for the approval list."""
    def clip(text: str) -> str:
        text = " ".join((text or "").split())
        return text if len(text) <= _SUMMARY_MAX_CHARS else text[: _SUMMARY_MAX_CHARS - 1] + "…"

    action = inst.get("action")
    if action == "append":
        return f"Add to policies.eva: {clip(inst.get('content', ''))}"
    if action == "replace_section":
        return f"Replace section {inst.get('section') or 'POLICIES'} of policies.eva with: {clip(inst.get('content', ''))}"
    return f"In policies.eva replace \"{clip(inst.get('old_string', ''))}\" with \"{clip(inst.get('new_string', ''))}\""


def already_in_policies(user_id: str, project_id: str, workspace_path: Optional[str], inst: Dict[str, Any]) -> bool:
    """
    True when an "append" would only repeat what policies.eva already says (every non-empty line of the new text is
    already a line of the file). The post-turn model restates rules it sees in the file; asking the user to approve
    a rule they already have, or writing it twice, helps nobody. Only "append" is ever a repeat.
    """
    if inst.get("action") != "append":
        return False
    path = ProjectManager.get_artifact_path(user_id, project_id, POLICIES_FILE, workspace_path)
    present = {ln.strip() for ln in (read_eva_file(path) or "").splitlines()}
    wanted = [ln.strip() for ln in (inst.get("content") or "").splitlines() if ln.strip()]
    return bool(wanted) and all(w in present for w in wanted)


def apply_policy_change(
    user_id: str, project_id: str, workspace_path: Optional[str], inst: Dict[str, Any],
) -> Tuple[bool, str]:
    """Write one change to policies.eva. Returns (ok, error). The caller has already decided it may be written."""
    path = ProjectManager.get_artifact_path(user_id, project_id, POLICIES_FILE, workspace_path)
    action = inst["action"]
    if action == "append":
        if already_in_policies(user_id, project_id, workspace_path, inst):
            return True, ""                   # approving a rule the file already has changes nothing
        append_entry(path, inst["content"])
    elif action == "replace_section":
        set_section(path, (inst.get("section") or "POLICIES").strip().upper(), inst["content"])
    else:
        updated = replace_first_match(read_eva_file(path), inst["old_string"], inst["new_string"])
        if updated is None:
            return False, ("old_string not found in policies.eva. Read the file first to confirm its exact "
                           "current content.")
        write_eva_file(path, updated)
    return True, ""


async def create_proposal(
    db, *, user_id: str, project_id: str, conversation_id: Optional[str], source: str, inst: Dict[str, Any],
    workspace_path: Optional[str] = None,
):
    """
    Save a change that needs the user's decision. It expires after POLICY_PROPOSAL_TTL_DAYS.

    Returns None when the rule is already in policies.eva (nothing to decide), and the existing proposal when an
    identical one is already waiting (the user is not asked twice).
    """
    await expire_overdue(db, user_id=user_id, project_id=project_id, workspace_path=workspace_path)
    if already_in_policies(user_id, project_id, workspace_path, inst):
        return None
    for waiting in await PolicyProposalRepo.list(db, user_id=user_id, project_id=project_id, status="pending"):
        if waiting.instruction == inst:
            return waiting
    row = await PolicyProposalRepo.create(
        db, user_id=user_id, project_id=project_id, conversation_id=conversation_id, source=source,
        instruction=inst, summary=summarise_instruction(inst),
        expires_at=datetime.now(timezone.utc) + timedelta(days=POLICY_PROPOSAL_TTL_DAYS),
    )
    logger.info(
        "Policy change proposed, waiting for the user",
        extra={"project_id": project_id, "proposal_id": row.id, "source": source},
    )
    return row


async def expire_overdue(db, *, user_id: str, project_id: str, workspace_path: Optional[str] = None) -> List[Any]:
    """Mark proposals past their expiry as expired (never applied) and note each in the project journal."""
    expired = await PolicyProposalRepo.expire_overdue(
        db, user_id=user_id, project_id=project_id, now=datetime.now(timezone.utc),
    )
    for row in expired:
        try:
            ProjectManager.append_journal(
                user_id=user_id, project_id=project_id, workspace_path=workspace_path,
                content=f"Policy change expired without a decision and was not applied: {row.summary}",
            )
        except Exception:
            logger.warning("Could not journal an expired policy proposal", exc_info=True,
                           extra={"project_id": project_id, "proposal_id": row.id})
    return expired


class ProposalError(Exception):
    """A proposal cannot be decided (unknown, already decided, expired). code is an HTTP-like status."""

    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code, self.message = code, message


async def decide_proposal(
    db, *, user_id: str, project_id: str, proposal_id: str, approve: bool, workspace_path: Optional[str] = None,
):
    """
    The user approves or rejects a pending proposal. Approving applies it; an expired or already decided proposal
    is refused. If applying fails (the text it replaces is gone) the proposal is marked failed, not approved.
    """
    await expire_overdue(db, user_id=user_id, project_id=project_id, workspace_path=workspace_path)
    row = await PolicyProposalRepo.get(db, user_id=user_id, project_id=project_id, proposal_id=proposal_id)
    if row is None:
        raise ProposalError(404, "Policy proposal not found")
    if row.status == "expired":
        raise ProposalError(410, "This policy proposal expired and was not applied")
    if row.status != "pending":
        raise ProposalError(409, f"This policy proposal was already {row.status}")

    now = datetime.now(timezone.utc)
    if not approve:
        row = await PolicyProposalRepo.set_status(db, row, "rejected", now)
        ProjectManager.append_journal(
            user_id=user_id, project_id=project_id, workspace_path=workspace_path,
            content=f"Policy change rejected by the user: {row.summary}",
        )
        return row

    ok, error = apply_policy_change(user_id, project_id, workspace_path, row.instruction)
    row = await PolicyProposalRepo.set_status(db, row, "approved" if ok else "failed", now)
    ProjectManager.append_journal(
        user_id=user_id, project_id=project_id, workspace_path=workspace_path,
        content=(f"Policy change approved by the user and applied: {row.summary}" if ok
                 else f"Policy change approved but could not be applied ({error}): {row.summary}"),
    )
    if ok:
        ProjectManager.touch_updated(user_id, project_id, workspace_path)
        # Approving in a conversation counts as the conversation's approval for per_conversation mode.
        if row.conversation_id and get_policy_mode(user_id) == ToolApprovalMode.PER_CONVERSATION.value:
            from core.tools.approval import mark_conversation_approved
            await mark_conversation_approved(row.conversation_id, scope="policy")
    return row
