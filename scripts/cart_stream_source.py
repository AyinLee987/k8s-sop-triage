"""Generate the local edits to the digest-pinned Holmes stream, without installing them."""

from __future__ import annotations

from difflib import unified_diff

from triage import log_feedback

_FILE = "core/tool_calling_llm.py"
_MERGE = "                _merge_choices(full_response)\n"
_INSPECT = "                cart_selector.inspect_choices(full_response)\n"
_BEFORE = "        # Process tool decisions if provided (approval resume)\n"
_APPEND = "            response_message = full_response.choices[0].message  # type: ignore\n"
_OPEN = """        from triage.cart_stream import CartStream

        cart_selector = CartStream(
            msgs, tool_decisions=tool_decisions, frontend_tool_results=frontend_tool_results,
            tool_number_offset=tool_number_offset, iteration_offset=iteration_offset,
        )

"""
_CHOOSE = """            response_message = cart_selector.choose(
                messages, response_message,
                compacted=limit_result.conversation_history_compacted, tools=tools,
            )
"""


def _edit(text):
    if any(text.count(mark) != 1 for mark in (_BEFORE, _MERGE, _APPEND)) or "cart_selector" in text:
        raise ValueError("unexpected integration boundary")
    initial = text.replace(_BEFORE, _OPEN + _BEFORE).replace(_MERGE, _INSPECT + _MERGE)
    return initial.replace(_APPEND, _APPEND + _CHOOSE)


def checked(source, *, enabled):
    original = log_feedback.verified(source)[_FILE].decode("utf8")
    return _edit(original) if enabled else original


def diff(source):
    original = checked(source, enabled=False)
    first, second = [v.splitlines(keepends=True) for v in (original, _edit(original))]
    return "".join(unified_diff(first, second, "a/holmes/" + _FILE, "b/holmes/" + _FILE))
