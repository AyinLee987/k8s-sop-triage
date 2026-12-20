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


def _edit(text, *, shadow=False):
    if any(text.count(mark) != 1 for mark in (_BEFORE, _MERGE, _APPEND)) or "cart_selector" in text:
        raise ValueError("unexpected integration boundary")
    opening = _OPEN
    if shadow:
        # The lab binds a local observation factory in the isolated method namespace.
        if "_new_observer" in text:
            raise ValueError("unexpected observer binding")
        opening = "        cart_selector = _new_observer(" + _OPEN.split("cart_selector = CartStream(", 1)[1]
    initial = text.replace(_BEFORE, opening + _BEFORE).replace(_MERGE, _INSPECT + _MERGE)
    return initial.replace(_APPEND, _APPEND + _CHOOSE)


def checked(source, *, enabled, shadow=False):
    if shadow and not enabled:
        raise ValueError("observer requires a separate program")
    original = log_feedback.verified(source)[_FILE].decode("utf8")
    return _edit(original, shadow=shadow) if enabled else original


def with_windows(text, existing="messages", *, fractional_only=False, source_status=False):
    """Local compiled loop only. The host still owns all scheduling and approvals."""
    if type(fractional_only) is not bool or type(source_status) is not bool:
        raise ValueError("invalid window scope")
    marker = "messages=parse_messages_tags(" + existing + "),"
    send = (
        "messages=parse_messages_tags(_window_batch.input(messages, "
        "compacted=limit_result.conversation_history_compacted, existing=" + existing + ") "
        "if _window_batch is not None else " + existing + "),"
    )
    start = (
        "        from functools import partial as _window_wrap\n"
        "        from triage.log_window_batch import WindowBatch\n"
        "        _window_batch = None\n"
        "        _use_windows = (not tool_decisions and not frontend_tool_results "
        "and not tool_number_offset and not iteration_offset)\n"
    )
    append = "                        messages.append(tool_call_result.to_llm_message())\n"
    edits = [
        (_BEFORE, start + _BEFORE),
        (marker, send),
        (
            "                    limit_result = compact_if_necessary(\n",
            (
                "                    limit_result = (compact_if_necessary if _window_batch is None else\n"
                "                        _window_wrap(_window_batch.limit, compact_if_necessary))(\n"
            ),
        ),
        (
            "                futures = []\n",
            (
                f"                _window_batch = WindowBatch(messages, fractional_only={fractional_only}, "
                f"source_status={source_status}) if _use_windows else None\n"
                "                futures = []\n"
            ),
        ),
        (
            "                        self._invoke_llm_tool_call,\n",
            (
                "                        _window_wrap(_window_batch.invoke, self._invoke_llm_tool_call)\n"
                "                        if _window_batch is not None else self._invoke_llm_tool_call,\n"
            ),
        ),
        (
            "                    tool_call_result: ToolCallResult = future.result()\n",
            (
                "                    if _window_batch is None:\n"
                "                        tool_call_result = future.result()\n"
                "                    else:\n"
                "                        tool_call_result, _window_ticket = future.result()\n"
            ),
        ),
        (
            append,
            append + "                        if _window_batch is not None:\n"
            "                            _window_batch.accept(tool_call_result, _window_ticket, messages[-1])\n",
        ),
    ]
    if any(key in text for key in ("_window_batch", "_use_windows", "_window_wrap", "_window_ticket")):
        raise ValueError("unexpected window binding")
    for needle, addition in edits:
        if text.count(needle) != 1:
            raise ValueError("unexpected window integration point")
        text = text.replace(needle, addition)
    return text


def diff(source):
    original = checked(source, enabled=False)
    first, second = [v.splitlines(keepends=True) for v in (original, _edit(original))]
    return "".join(unified_diff(first, second, "a/holmes/" + _FILE, "b/holmes/" + _FILE))
