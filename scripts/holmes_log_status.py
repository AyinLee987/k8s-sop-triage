"""Bind source observations to a single digest-pinned Holmes ask process."""

from __future__ import annotations

import sys
from contextlib import contextmanager
from functools import update_wrapper
from hashlib import sha256
from pathlib import Path
from types import CodeType, FunctionType

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import cart_stream_source
from triage import log_delivery, log_feedback, log_precision, log_status_run

_MAIN = "main.py"
_LIMIT = "core/truncation/input_context_window_limiter.py"
_STREAM = "core/tool_calling_llm.py"
_LOGS = "plugins/toolsets/kubernetes_logs.py"
_EXTRA = {
    _MAIN: "df02ab8500ea241e685345a5742dfb7be35de722038db4a344848f577493ca4f",
    _LIMIT: "19a0d543e25372015a6c8a8eddb16e5c9721b8f5976d66cab9db337f3102de8f",
}


def _check(ok):
    if not ok:
        raise ValueError("unexpected Holmes log status binding")


def verified(root: Path):
    base = root.resolve() / "holmes"
    files = log_feedback.verified(root)
    files.update({"plugins/toolsets/" + k: v for k, v in log_precision.verified(root).items()})
    for key, digest in _EXTRA.items():
        path = base / key
        _check(path.resolve() == path and path.is_file() and path.stat().st_size <= 150_000)
        raw = path.read_bytes()
        _check(sha256(raw).hexdigest() == digest)
        files[key] = raw
    return files


def installed_root():
    root = log_precision.installed_root()
    verified(root)
    return root


def _definition(module, *names):
    for name in names:
        (module,) = (v for v in module.co_consts if isinstance(v, CodeType) and v.co_name == name)
    return module


def _loaded(module, path, raw):
    _check(Path(module.__file__).resolve() == path)
    return compile(raw, str(path), "exec", dont_inherit=True)


def _match(module, code, *names):
    obj = module
    for name in names:
        obj = getattr(obj, name)
    _check(type(obj) is FunctionType and obj.__globals__ is vars(module) and not obj.__closure__)
    _check(obj.__code__ == _definition(code, *names))
    return obj


def _with_sources(raw, path):
    # Construct just one method. Never execute module code or rebuild upstream classes.
    text = cart_stream_source.with_windows(raw.decode("utf-8"), fractional_only=True, source_status=True)
    code = compile(text, str(path), "exec", dont_inherit=True)
    return _definition(code, "ToolCallingLLM", "_call_stream")


@contextmanager
def _bind(root, entry, stream, logs, limiter):
    base = root.resolve() / "holmes"
    files = verified(root)
    main = _loaded(entry, base / _MAIN, files[_MAIN])
    _match(entry, main, "run")
    _match(entry, main, "ask")
    _loaded(limiter, base / _LIMIT, files[_LIMIT])
    _check(stream.compact_if_necessary is limiter.compact_if_necessary)
    loop = _loaded(stream, base / _STREAM, files[_STREAM])
    tool = _loaded(logs, base / _LOGS, files[_LOGS])
    _match(stream, loop, "ToolCallingLLM", "call_stream")
    _match(stream, loop, "ToolCallingLLM", "_invoke_llm_tool_call")
    original = _match(stream, loop, "ToolCallingLLM", "_call_stream")
    _match(logs, tool, "filter_logs")
    _match(logs, tool, "KubernetesLogsToolset", "_fetch_kubectl_logs")
    _match(logs, tool, "KubernetesLogsToolset", "_parse_kubectl_logs")
    fetch = _match(logs, tool, "KubernetesLogsToolset", "fetch_pod_logs")
    code = _with_sources(files[_STREAM], base / _STREAM)
    updated = FunctionType(code, vars(stream), original.__name__, original.__defaults__)
    updated.__kwdefaults__ = original.__kwdefaults__
    update_wrapper(updated, original)
    wrapped = log_delivery.observe(fetch, window_bounds=True)
    # Only for the isolated child. Restore both methods even if run() exits via SystemExit.
    logs.KubernetesLogsToolset.fetch_pod_logs = wrapped
    try:
        stream.ToolCallingLLM._call_stream = updated
        try:
            yield
        finally:
            stream.ToolCallingLLM._call_stream = original
    finally:
        logs.KubernetesLogsToolset.fetch_pod_logs = fetch


def main():
    preflight = sys.argv[1:] == ["--preflight"]
    if not preflight and sys.argv[1:2] != ["ask"]:
        raise SystemExit("expected the pilot ask command")
    root = installed_root()
    sys.argv[0] = "holmes"
    # Keep the CLI certificate initialization before core imports.
    import holmes.main as entry
    from holmes.core import (
        json_schema_coerce,
        models,
        safeguards,
        tool_calling_llm,
        tools,
    )
    from holmes.core.truncation import input_context_window_limiter as limiter

    from scripts.holmes_log_ms import load_logs

    for module in (json_schema_coerce, models, safeguards, tools):
        filename = module.__name__.rsplit(".", 1)[-1] + ".py"
        _check(Path(module.__file__).resolve() == root / "holmes/core" / filename)
    with _bind(root, entry, tool_calling_llm, load_logs(root), limiter), log_status_run.record(entry):
        if preflight:
            return 0
        return entry.run()


if __name__ == "__main__":
    sys.exit(main())
