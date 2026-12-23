# core/chat/__init__.py
"""
The chat submit pipeline (Q-02): everything POST /chat does that is not HTTP, and the guards POST /executions/{id}/retry shares.

    errors.py        ChatRejected: the one exception, with the status and detail the route returns
    guards.py        provider ready, project active, no run already going
    conversation.py  find or create the conversation; refuse one that has no record
    prompt.py        UserPromptSubmit hooks, then PII redaction
    submit.py        submit_chat: the order of it all, then the run is created and enqueued

Imports are kept out of this file on purpose: core.chat.guards is imported by api/executions.py and must not pull in the whole
pipeline (and its imports) just to use a guard.
"""
