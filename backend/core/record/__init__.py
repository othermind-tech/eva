# core/record/__init__.py
"""
The conversation record (TR-07): the only transcript of a conversation.

    layout    where a conversation, daemon run or subagent lane lives on disk
    store     append-only JSONL segments, blobs, reading
    backend   the storage interface (StreamRef, RecordBackend, FileBackend) every reader and writer goes through
    recorder  RecordWriter: what the rest of EVA calls to write
    view      the read side: live records, messages, paging, truncate
    history   the history builder: the record in, the messages the model gets out
    readers   a conversation's words for the title, memory and project-update readers
    context   the running execution's writer, for background model calls

"""
