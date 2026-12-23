from pydantic import BaseModel, model_validator
from typing import Optional, List, Dict, Any
from datetime import datetime

# ── B-005: Entity ID naming convention ───────────────────────────────────────
#
# All response schemas in this file MUST follow this convention:
#
#   Primary-key fields   → always named  `id`
#   Foreign-key fields   → named  `{entity}_id`  (e.g. conversation_id, user_id)
#
# This makes typed client generation (openapi-typescript, Pydantic) predictable:
# any client that accesses `resource.id` will work across all EVA entities.
#
# Examples:
#   ConversationResponse.id             ← primary key
#   ConversationResponse.user_id        ← FK to users
#   MessageResponse.id                  ← primary key
#   MessageResponse.conversation_id     ← FK to conversations
#
# When adding new response schemas, verify that the primary key is named `id`
# before committing.  FK references should use the snake_case entity name + _id.
# ─────────────────────────────────────────────────────────────────────────────


class ConversationResponse(BaseModel):
    id: str
    user_id: str
    session_id: Optional[str]
    title: Optional[str]
    # B-045: project this conversation belongs to (None = no project)
    project_id: Optional[str] = None
    # B-054: per-conversation system prompt
    system_prompt: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class MessageResponse(BaseModel):
    id: str
    conversation_id: str
    role: str
    content: Optional[str]
    type: Optional[str]
    tool_name: Optional[str]
    tool_args: Optional[Dict[str, Any]] = None
    tool_result: Optional[Dict[str, Any]] = None
    # TR-07: the provider's id of the tool call this row is (or answers), so a result can be matched to its call exactly
    tool_call_id: Optional[str] = None
    is_error: Optional[bool] = None
    # TR-07: the model's reasoning of this call (on the first row of a tool round, and on an answer), when it gave any
    reasoning: Optional[str] = None
    # TR-07: what a notice row is about. ``type`` is "plan" (the plan that was carried out), "approval" (a decision at an
    # approval gate) or "error" (the failure that ended a run); the shape of this object depends on it. None for other rows.
    detail: Optional[Dict[str, Any]] = None
    created_at: datetime

    class Config:
        from_attributes = True

    @model_validator(mode="after")
    def _derive_is_error(self) -> "MessageResponse":
        if self.role == "tool" and isinstance(self.tool_result, dict):
            self.is_error = self.tool_result.get("ok") is False
        return self


class DeleteConversationResponse(BaseModel):
    deleted_conversation_id: str
    # DB-05: the library files only this conversation used (None/0 when nothing was asked or removable)
    deleted_files: int = 0
    kept_files: int = 0
    # P-29: what happened to its children when ``remove_children`` was sent (the removal card's results shape); None otherwise
    children: Optional[Dict[str, Any]] = None


class DeleteAllConversationsResponse(BaseModel):
    deleted_conversations: int
    deleted_files: int = 0
    kept_files: int = 0


class LibraryFileResponse(BaseModel):
    """One library file a conversation (or all of them) links to, for the delete dialog."""
    attachment_id: str
    filename: Optional[str] = None
    attachment_type: str
    size_bytes: Optional[int] = None
    project_id: Optional[str] = None
    shared: bool = False                  # another conversation also uses it: it is kept whatever is asked
    other_conversations: int = 0


class DeletePreviewResponse(BaseModel):
    """GET /conversations/{id}/delete-preview and GET /conversations/all/delete-preview."""
    conversation_id: Optional[str] = None  # None for "all"
    files: List[LibraryFileResponse] = []
    removable_count: int = 0               # files only the deleted conversation(s) use
    removable_bytes: int = 0
    shared_count: int = 0
    attachment_delete_choice: str = "ask"  # the standing choice: "ask" | "delete" | "keep"
    # P-29: the chats started from this one (its children, and theirs) and what removing them with it would do, in the removal card's
    # plan shape (core/children.py::build_plan); None when it has none, and always None for "all".
    children: Optional[Dict[str, Any]] = None


# ── Q-03: generic shared response shapes ─────────────────────────────────────
#
# Many simple action/delete endpoints across api/*.py return one of these
# exact shapes. Reuse them instead of a bespoke one-off model per endpoint
# wherever the real return value genuinely matches — do not force-fit an
# endpoint whose response has extra/different fields into one of these.

class StatusResponse(BaseModel):
    """Bare {"status": "..."} confirmation, no other fields."""
    status: str


class DeleteByNameResponse(BaseModel):
    """Delete confirmation keyed by name, e.g. {"status": "deleted", "name": "foo"}."""
    status: str
    name: str


class DeleteAttachmentResponse(BaseModel):
    status: str
    deleted_attachment_id: str


class PaginatedMessagesResponse(BaseModel):
    messages: List[MessageResponse]
    has_more: bool
    next_cursor: Optional[str] = None  # pass as ?before= on the next request


class ChatAcceptedResponse(BaseModel):
    conversation_id: str
    execution_id: str
    status: str
    # Execution mode determined by IntentRouter for this message.
    execution_mode: str = "conversational"
    # TR-07: the id of the user message this request recorded, the same id the message list returns later. Edit and retry
    # (DELETE .../messages?from_message_id=) cut at it, so a message sent in this session can be edited without a reload.
    user_message_id: Optional[str] = None


class CancelExecutionResponse(BaseModel):
    conversation_id: str
    status: str


class SessionUpdateResponse(BaseModel):
    status: str
    # None = genuinely unconfigured (2026-07-27 cleanup) -- EVA has no
    # default provider/model of its own. Frontend should treat this as a
    # real, expected state, not a loading glitch.
    provider: Optional[str] = None
    model: Optional[str] = None
    # V6.7: level string ("minimal"/"low"/"medium"/"high"/"xhigh"), or
    # None when off. Was bool.
    reasoning: Optional[str] = None
    tools_enabled: list[str]
    system_prompt: str
    fallback_chain: List[dict] = []
    # Human-in-the-Loop tool approval setting: "auto" | "always_ask" | "per_conversation"
    tool_approval_mode: str = "auto"
    # Who decides a change to a project's policies.eva: "always_ask" | "per_conversation" | "auto".
    policy_approval_mode: str = "always_ask"
    protected_paths: List[str] = []
    # Permitted tool authority levels (comma-separated).
    allowed_authorities: str = "read_only,mutating,destructive"
    # Intent routing mode: "auto" | "chat" | "plan_execute"
    agent_mode: str = "auto"
    # Whether the user must explicitly approve the generated plan before execution begins.
    require_plan_approval: bool = False
    # Maximum number of extra step extensions the agent may request during
    # execution before being forced to conclude.
    max_step_extensions: int = 2
    step_limit_mode: str = "ask"                     # "ask" | "keep_going" (2026-12-15)
    # ── Long-Term Memory settings (V3.0) ──────────────────────────────────
    user_memory_enabled:  bool            = True
    agent_scope_key:      Optional[str]   = None     # DEPRECATED, ignored (the scope is the conversation's project)
    agent_memory_enabled: bool            = True
    # ── Skills mode (V3.1) ──────────────────────────────────────────────
    skills_mode: str = "auto"
    # ── PreToolUse / PostToolUse Hooks (B-053) ──────────────────────────
    # Current hook definitions stored in this user's session.
    # Each entry: {tool, event, handler, config?}
    tool_hooks: List[dict] = []
    # ── Shell safety (B-052) ────────────────────────────────────────────
    # When True, shell tool blocks all non-read-only commands.
    shell_readonly: bool = False
    # ── Environment context (V5.5) ──────────────────────────────────────
    user_timezone: Optional[str] = None
    user_location: Optional[str] = None
    user_language: Optional[str] = None
    # ── PII Redaction (S-03) ─────────────────────────────────────────────
    pii_redaction_enabled: bool = False
    # ── Adaptable PEV runner (A-21) ──────────────────────────────────────
    pev_lookahead_skip_enabled: bool = True
    # Capability warnings: populated when a requested parameter was auto-corrected
    # because the selected model does not support it.
    warnings: List[str] = []


class PreviewEndpointItem(BaseModel):
    """One CDP preview-pane registration -- see core/mcp/preview_registry.py."""
    name: str
    cdp_endpoint: str
    registered_at: datetime


class PreviewEndpointsResponse(BaseModel):
    """GET /session/preview-endpoints -- current registrations, keyed by name."""
    endpoints: Dict[str, PreviewEndpointItem]
