"""Start one pinned Holmes CLI process with the Kubernetes log window experiment enabled."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from triage.log_precision import check_loaded, install, installed_root


def load_logs(root):
    from holmes.plugins import toolsets
    from holmes.plugins.toolsets import kubernetes_logs as logs
    from holmes.plugins.toolsets import utils
    from holmes.plugins.toolsets.logging_utils import logging_api

    base = root / "holmes/plugins/toolsets"
    for module, name in (
        (logs, "kubernetes_logs.py"),
        (utils, "utils.py"),
        (logging_api, "logging_utils/logging_api.py"),
    ):
        if Path(module.__file__).resolve() != base / name:
            raise SystemExit("unexpected Holmes package location")
    if (
        toolsets.USE_LEGACY_KUBERNETES_LOGS is not False
        or logs.process_timestamps_to_int is not utils.process_timestamps_to_int
        or logs.to_unix_ms is not utils.to_unix_ms
    ):
        raise SystemExit("expected the pinned Python Kubernetes log tool")
    return logs


def main():
    root = installed_root()
    sys.argv[0] = "holmes"
    # The upstream entry point performs certificate initialization before other imports.
    from holmes.main import run

    logs = load_logs(root)
    # Only the module's local reference changes. No disk writes and no global utility replacement.
    install(vars(logs))
    check_loaded(logs)
    return run()


if __name__ == "__main__":
    sys.exit(main())
