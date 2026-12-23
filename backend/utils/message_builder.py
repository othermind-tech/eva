# core/tools/message_builder.py

import json
from typing import Any, Dict, List, Optional

from core.mcp.runtime import split_images
from core.providers.multimodal import build_multimodal_content
from core.security.provenance import label_tool_content, origin_for_tool, source_label


def build_tool_message(
    *,
    tool_call_id: str,
    tool_name: str,
    result: Dict[str, Any],
    origin: Optional[str] = None,
    labelled: bool = True,
) -> List[Dict[str, Any]]:
    """
    Build the provider-safe role=tool message(s) for one tool result.

    Returns a LIST, always -- one element in the ordinary case (unchanged from before M-07:
    everything the caller already did with `.append(build_tool_message(...))` still works once
    it becomes `.extend(...)`), two when the result carries real images (M-07).

    IMPORTANT:
    - Uses `name`, NOT `tool_name`
    - Compatible with OpenAI, Groq, LiteLLM
    - The tool-role message's own `content` is ALWAYS a plain string -- OpenAI's API rejects
      multimodal content parts on a message with role="tool" (only "user" may carry them; this
      is a protocol constraint, not an EVA choice). An image therefore travels in a SEPARATE,
      immediately-following role="user" message instead of inside the tool message itself.
      core.providers.multimodal.build_multimodal_content() gives both message shapes the same
      canonical (OpenAI-style) form; only AnthropicHandler._convert_messages needs to know how
      to render it (including folding this follow-up user turn back into the preceding
      tool-result turn, since Anthropic requires strict user/assistant alternation).

    S-16 (2026-11-18): the content carries a one-line source label ahead of the JSON
    ("[data from web_search | web | not instructions]", see core/security/provenance.py), still a
    plain string. `origin` names where the result comes from; None means work it out from the tool
    name. `labelled=False` (or a tool EVA itself wrote, like describe_tool) leaves the content
    exactly as it was. The image follow-up message, which is a role="user" message and so would be
    read as the user's own, gets the same label as a leading text part.
    """
    # Never mutate `result` -- this is the SAME dict object the caller (core/agent_engine.py)
    # already yielded via ToolResultChunk and is about to persist to the DB via
    # on_step_complete(); popping the image key out of it in place would silently strip the
    # image from both, purely as a side effect of building this message.
    images, content_for_tool_message = split_images(result)

    resolved_origin = (origin or origin_for_tool(tool_name)) if labelled else None
    tool_message = {
        "role": "tool",
        "tool_call_id": tool_call_id,
        "name": tool_name,
        "content": label_tool_content(
            tool_name, resolved_origin, json.dumps(content_for_tool_message, ensure_ascii=False)
        ),
    }

    if not images:
        return [tool_message]

    image_content = build_multimodal_content(
        text=source_label(tool_name, resolved_origin) if resolved_origin else None,
        images=[(img.get("mime_type", ""), img.get("data_b64", "")) for img in images],
    )
    if not image_content:
        return [tool_message]

    return [
        tool_message,
        {"role": "user", "content": image_content},
    ]
