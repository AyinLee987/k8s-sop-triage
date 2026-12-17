"""Run only the pinned Holmes table template with three fixed input values and an in-memory fixture."""

from __future__ import annotations

import argparse
import hashlib
import json
import shlex
import subprocess
import sys
import tempfile
import textwrap
from contextlib import contextmanager
from itertools import product
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import endpoint_controls as controls
from triage import holmes_io, log_precision

_SOURCE = "holmes/plugins/toolsets/kubernetes.yaml"
_DIGEST = "845e8bcb1dd0088df77c4266708ed1f260947a58316019a7624bb5343d600366"
_OPTIONS = (None, "", "null")
_TOOLS = ("awk", "cat", "grep", "head", "mktemp", "rm", "tail", "wc")
_COLUMNS = "NAME:.metadata.name,TIER:.metadata.labels.tier"


def _require(ok):
    if not ok:
        raise ValueError("unexpected fixed table control")


def _verified_lines(source):
    path = source / _SOURCE
    _require(not any(p.is_symlink() for p in (path, *path.parents[:4])))
    _require(path.resolve() == path.absolute() and path.is_file())
    _require(path.stat().st_size == 34112)
    raw = path.read_bytes()
    _require(hashlib.sha256(raw).hexdigest() == _DIGEST)
    return raw.decode("utf8").splitlines()


def _template(source):
    lines = _verified_lines(source)
    _require(lines[301].strip() == "script: |" and lines[403].strip() == "transformers:")
    return textwrap.dedent("\n".join(lines[302:403])) + "\n"


def _render(template, *, field, label, pattern):
    """Fill only known literal assignments. This is not a general Holmes renderer."""
    _require(all(v is None or (type(v) is str and v in _OPTIONS) for v in (field, label, pattern)))
    assignments = {
        "kind": "pods",
        "columns": _COLUMNS,
        'namespace if namespace is string else ""': "synthetic",
        "field_selector": field,
        "label_selector": label,
        "filter_pattern": pattern,
    }
    return _substitute(template, assignments)


def _substitute(template, assignments):
    lines = []
    for line in template.splitlines():
        if line.lstrip().startswith("#"):
            continue
        for key, value in assignments.items():
            line = line.replace("{{ " + key + " }}", shlex.quote(str(value)))
        _require("{{" not in line and "}}" not in line)
        lines.append(line)
    return "\n".join(lines) + "\n"


# Only this fixed stub can resolve the name kubectl. The PATH for Bash contains
# no Kubernetes client. It echoes the actual selector arguments for a separate check.
_STUB = r"""
kubectl() {
    if [[ $1 == api-resources ]]; then
        if [[ $2 == --namespaced=true ]]; then echo pods; fi
        return 0
    fi
    printf '%s\n' "$@" >> invoked
    [[ $1 == get && $2 == pods && $3 == -n && $4 == synthetic ]] || return 2
    shift 4
    local limited=no
    if [[ $1 == -l && $2 == null ]]; then limited=yes; shift 2; fi
    if [[ $1 == --field-selector && $2 == null ]]; then
        echo 'error from server (BadRequest): invalid selector' >&2
        return 1
    fi
    echo 'NAME  TIER'
    case "$SAMPLE" in
        empty) return 0 ;;
        unrelated) echo 'west  blue'; echo 'south NULL'; return 0 ;;
        substring) echo 'west  nullable'; return 0 ;;
    esac
    echo 'null  blue'
    echo 'east  null'
    if [[ $limited == no ]]; then
        echo 'west  blue'
        echo 'south null'
    fi
}
"""
_ROWS = ["null  blue", "east  null", "west  blue", "south null"]


def _reply(folder, template, field, label, pattern, sample="normal"):
    _require(sample in ("empty", "unrelated", "substring", "normal"))
    script = _render(template, field=field, label=label, pattern=pattern)
    with tempfile.TemporaryDirectory(dir=folder) as cwd:
        env = {"PATH": str(folder), "HOME": cwd, "TMPDIR": cwd, "SAMPLE": sample, "LANG": "C"}
        run = subprocess.run(
            ["/bin/bash", "--noprofile", "--norc", "-s"],
            input=(_STUB + script).encode(),
            capture_output=True,
            env=env,
            cwd=cwd,
            timeout=10,
            check=True,
        )
        _require(not run.stderr)
        sent = (Path(cwd) / "invoked").read_text(encoding="utf8").splitlines()
    args = ["get", "pods", "-n", "synthetic"]
    if label:
        args += ["-l", label]
    if field:
        args += ["--field-selector", field]
    _require(sent == [*args, "-o", "custom-columns=" + _COLUMNS])
    return holmes_io.parse_object(run.stdout)


def _matrix(folder, template):
    counts = {"cases": 0, "selector_errors": 0, "before_text": 0, "after_text": 0}
    for field, label, pattern in product(_OPTIONS, repeat=3):
        result = _reply(folder, template, field, label, pattern)
        data = [] if field else (_ROWS[:2] if label else _ROWS)
        rows = [line for line in data if not pattern or "null" in line]
        expected = {
            "count": len(rows),
            "rows": rows,
            "header": None if field else "NAME  TIER",
            "scope": {
                "namespace": "synthetic",
                "label_selector": label or None,
                "field_selector": field or None,
            },
            "stderr": "error from server (BadRequest): invalid selector" if field else None,
            "notes": [],
        }
        _require(holmes_io._same_json(expected, result))
        counts["cases"] += 1
        counts["selector_errors"] += bool(field)
        counts["before_text"] += len(data)
        counts["after_text"] += len(rows)
    return counts


def _empty_controls(folder, template):
    results = {}
    for name in ("empty", "unrelated", "substring"):
        pair = [_reply(folder, template, None, None, value, sample=name) for value in ("null", None)]
        _require(all(not row["stderr"] and row["count"] == len(row["rows"]) for row in pair))
        results[name] = pair
    _require(holmes_io._same_json(results["empty"][0], results["unrelated"][0]))
    sizes = {name: [row["count"] for row in pair] for name, pair in results.items()}
    _require(sizes == {"empty": [0, 0], "unrelated": [0, 2], "substring": [1, 1]})
    return sizes


@contextmanager
def _sandbox(jq, *, query_tools=False, expected=controls._VERSION):
    _require(sys.platform == "linux")
    _, binary = controls._build_bytes(jq, expected)
    with tempfile.TemporaryDirectory(prefix="table-selector-") as name:
        folder = Path(name).resolve()
        _require(":" not in str(folder))
        tools = _TOOLS + ("sed", "tr") if query_tools else _TOOLS
        for tool in tools:
            path = Path("/usr/bin") / tool
            _require(path.is_file())
            (folder / tool).symlink_to(path)
        exe = folder / "jq"
        exe.write_bytes(binary)
        exe.chmod(0o700)
        _require(not (folder / "kubectl").exists())
        yield folder


def reproduce(source, jq):
    template = _template(source)
    with _sandbox(jq) as folder:
        summary = _matrix(folder, template)
        sizes = _empty_controls(folder, template)
    return {
        "version": 1,
        "synthetic": True,
        "model_calls": 0,
        "holmes_commit": log_precision.SHA,
        "jq_version": controls._VERSION,
        "summary": summary,
        "literal_then_no_filter": sizes,
    }


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("--source", type=Path, required=True)
    cli.add_argument("--jq", type=Path, required=True)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args(argv)
    if args.out.exists() or args.out.is_symlink():
        cli.error("choose a new output file")
    try:
        report = reproduce(args.source, args.jq)
        encoded = json.dumps(report, indent=2, allow_nan=False) + "\n"
        with args.out.open("x", encoding="utf8", newline="\n") as stream:
            stream.write(encoded)
    except (ValueError, OSError, TypeError, KeyError, subprocess.SubprocessError):
        cli.exit(2, "Cannot verify the pinned table tool, fixtures or output file.\n")
    print(json.dumps(report["summary"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
