"""SOP entry editing and deterministic recovery from an ordered change log."""

from __future__ import annotations

import json
import re
from hashlib import sha256
from pathlib import Path

import yaml

from triage import holmes_io, reflection_store

OUTCOME_REVISION = "outcome-v2"
SECTION = "## 经验条目"
END = "<!-- 经验条目结束 -->"  # explicit end: whatever follows the section belongs to the original SOP
ITEM = re.compile(r"^- \[E(\d+)\]（(.*?)）(.*)$")
# The model is asked for 500 characters and often writes more (up to 754 in the first runs). Entries used to be cut at
# 500, mid-sentence, in more than half of the cases, usually losing the "what to do next" part. They are now kept whole
# up to MAX_TEXT. --replay rebuilds a library from its log with the current limits, without calling the model.
MAX_CHANGES, ASK_TEXT, MAX_TEXT = 3, 500, 800
LABEL = re.compile(
    r"^(\[E\d+\]\s*)?([（(]\s*(BH\d+|本次|[、，,~～\-–—\s])+[）)]\s*)?"
)  # an id or source the model repeated in front of its text


def split(text: str) -> tuple[str, str]:
    _, head, body = text.split("---\n", 2)
    return head, body.strip()


def items_of(body: str) -> list[tuple[str, str, str]]:
    """(id, source, text) of the entries in a SOP body."""
    out = []
    if SECTION in body:
        for line in body.split(SECTION, 1)[1].split(END, 1)[0].splitlines():
            m = ITEM.match(line.strip())
            if m:
                out.append((f"E{m.group(1)}", m.group(2), m.group(3).strip()))
    return out


def with_items(body: str, items: list[tuple[str, str, str]]) -> str:
    """The body with its entries section replaced. The section sits right under the title, where it is read first."""
    if SECTION in body:
        before, rest = body.split(SECTION, 1)
        if END not in rest:
            raise ValueError("entries section without its end marker")
        body = re.sub(r"\n{3,}", "\n\n", before.rstrip() + "\n\n" + rest.split(END, 1)[1].lstrip())
    if not items:
        return body.strip()
    lines = body.strip().split("\n")
    block = (
        [SECTION, "", "以下条目来自过去的排查记录，括号里是来源。", ""]
        + [f"- [{i}]（{src}）{text}" for i, src, text in items]
        + ["", END, ""]
    )
    at = 1 if lines and lines[0].startswith("# ") else 0
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines[:at] + [""] + block + lines[at:])).strip()


def apply(lib: dict[str, list], changes: list, source: str) -> list[dict]:
    """Apply the model's changes to {sop: [(id, source, text)]}; anything malformed is skipped and reported."""
    done = []
    # A reply may address only entries that existed in the prompt, once per SOP and ID.
    editable = {(name, i) for name, items in lib.items() for i, _, _ in items}
    for ch in (changes or [])[:MAX_CHANGES]:
        ch = ch if isinstance(ch, dict) else {}
        op, sop = ch.get("op"), ch.get("sop")
        raw = ch.get("text")
        text = LABEL.sub("", " ".join(raw.split()), count=1)[:MAX_TEXT].rstrip() if isinstance(raw, str) else ""
        rec = {"change": ch, "applied": False}
        if not isinstance(sop, str) or sop not in lib:
            rec["why"] = f"unknown sop {sop!r}"
        elif op in ("add", "modify") and (SECTION in text or END in text or "\0" in text):
            rec["why"] = "reserved section marker or NUL"
        elif op == "add" and text:
            n = 1 + max([int(i[1:]) for i, _, _ in lib[sop]], default=0)
            if n > 99_999_999:
                rec["why"] = "entry numbering exhausted"
            else:
                lib[sop].append((f"E{n}", source, text))
                rec.update(applied=True, id=f"E{n}")
        elif op in ("modify", "remove"):
            key = (sop, ch.get("id"))
            idx = next((k for k, (i, _, _) in enumerate(lib[sop]) if i == ch.get("id")), None)
            if idx is None or key not in editable:
                rec["why"] = f"no entry {ch.get('id')!r} in {sop}"
            elif op == "remove":
                rec.update(applied=True, removed=lib[sop].pop(idx)[2])
            elif text:
                old = lib[sop][idx]
                lib[sop][idx] = (
                    old[0],
                    f"{old[1]}、{source}" if source not in old[1].split("、") else old[1],
                    text,
                )
                rec.update(applied=True, before=old[2])
            else:
                rec["why"] = "empty text"
        else:
            rec["why"] = f"unknown op {op!r} or empty text"
        if rec["applied"] and op in ("modify", "remove"):
            editable.remove(key)
        done.append(rec)
    for ch in (changes or [])[MAX_CHANGES:]:
        done.append({"change": ch, "applied": False, "why": f"more than {MAX_CHANGES} changes"})
    return done


def digest(value) -> str:
    data = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return sha256(data.encode("utf-8")).hexdigest()


def documents(root: Path) -> dict:
    docs = {}
    for path in sorted(root.glob("*/SKILL.md")):
        text = path.read_text(encoding="utf-8")
        if not text.startswith("---\n"):
            raise ValueError("missing SOP header")
        head, body = split(text)
        metadata = yaml.safe_load(head)
        if not isinstance(metadata, dict) or metadata.get("name") != path.parent.name:
            raise ValueError("SOP name and directory disagree")
        if SECTION in body or END in body:
            items = items_of(body)
            if (
                not items
                or len({i for i, _, _ in items}) != len(items)
                or not all(
                    re.fullmatch(r"E[1-9][0-9]{0,7}", i) and src and content for i, src, content in items
                )
                or body != with_items(body, items)
            ):
                raise ValueError("invalid SOP entry section")
        docs[path.parent.name] = (head, body)
    if not docs:
        raise ValueError("no SOP documents found")
    return docs


def render(original, lib):
    docs = {}
    for name, (head, body) in original.items():
        items = lib[name]
        updated = with_items(body, items)
        # Check the exact decoder used on restart before committing any accepted reply.
        if items_of(updated) != items or with_items(updated, items) != updated:
            raise ValueError("SOP entries do not survive serialization")
        docs[name] = (head, updated)
    return docs


def log_path(out: Path) -> Path:
    # with_suffix silently aliases lib.B and lib.C to the same journal.
    return out.with_name(out.name + ".log.json")


def read_log(out: Path, *, required=False) -> list:
    path = log_path(out)
    if not reflection_store.ordinary_file(path):
        if out.suffix and reflection_store.ordinary_file(out.with_suffix(".log.json")):
            raise ValueError("ambiguous legacy log path for dotted output")
        if required:
            raise ValueError("missing reflection log")
        return []
    log = holmes_io.parse_json(path.read_text(encoding="utf-8"))
    if not isinstance(log, list):
        raise ValueError("invalid reflection log")  # noqa: TRY004 - invalid JSON document shape
    digest(log)
    seen = set()
    for row in log:
        if not isinstance(row, dict):
            raise ValueError("expected a reflection record")  # noqa: TRY004 - invalid JSON document shape
        sid = row.get("scenario")
        changes = row.get("changes")
        if (
            not isinstance(sid, str)
            or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", sid)
            or sid in seen
            or not isinstance(changes, list)
            or not all(
                isinstance(c, dict) and isinstance(c.get("change"), dict) and type(c.get("applied")) is bool
                for c in changes
            )
        ):
            raise ValueError("invalid reflection receipt")
        seen.add(sid)
    return log


def rebuild(original: dict, log: list, *, check_prompt=None) -> tuple[dict, dict]:
    """Replay in memory. Older logs used different text caps, so ignore historical before-text."""
    lib = {name: items_of(body) for name, (_, body) in original.items()}
    docs = original
    versioned = False
    binding = None
    revised = False
    for row in log:
        if revised or "material_revision" in row:
            if row.get("mode") != "C" or row.get("material_revision") != OUTCOME_REVISION or "prompt_sha256" not in row:
                raise ValueError("unsupported or mixed reflection material revision")
            revised = True
        if binding or "origin_sha256" in row or "provider_sha256" in row:
            current = (row.get("origin_sha256"), row.get("provider_sha256"))
            if (binding and binding != current) or not all(
                isinstance(k, str) and re.fullmatch(r"[a-f0-9]{64}", k) for k in current
            ):
                raise ValueError("mixed reflection sources or providers")
            binding = current
        if check_prompt and "prompt_sha256" in row:
            check_prompt(row, docs, lib)
        changes = row["changes"]
        actual = apply(lib, [c["change"] for c in changes], row["scenario"])
        if any(
            saved["applied"] is not now["applied"] or ("id" in saved and saved["id"] != now.get("id"))
            for saved, now in zip(changes, actual, strict=True)
        ):
            raise ValueError("replay changed the accepted operations")
        count = sum(len(items) for items in lib.values())
        total = row.get("entries_total", count)
        if type(total) is not int or total != count:
            raise ValueError("replay changed the number of entries")
        new = render(original, lib)
        if versioned or any(k in row for k in ("prior_sha256", "sop_sha256", "prompt_sha256")):
            versioned = True
            if (
                actual != changes
                or row.get("prior_sha256") != digest(docs)
                or row.get("sop_sha256") != digest(new)
                or not re.fullmatch(r"[a-f0-9]{64}", str(row.get("prompt_sha256")))
            ):
                raise ValueError("reflection receipt does not match replay")
        docs = new
    return docs, lib


def write(root: Path, before: dict, after: dict) -> None:
    """Never write a partial SKILL.md. The durable log allows recovery between files."""
    if documents(root) != before:
        raise ValueError("SOPs changed during reflection")
    for name, (head, body) in after.items():
        if before[name] != (head, body):
            path = root / name / "SKILL.md"
            if not reflection_store.ordinary_file(path):
                raise ValueError("missing SOP")
            holmes_io.write_atomic(path, f"---\n{head}---\n\n{body}\n")
    if documents(root) != after:
        raise ValueError("SOP verification failed")


def resume(base: Path, out: Path, log: list, *, check_prompt=None):
    original = documents(base)
    docs, lib = rebuild(original, log, check_prompt=check_prompt)
    if (not out.exists() and log) or (out.exists() and documents(out) != docs):
        raise ValueError("SOPs differ from the change log, inspect or restore with --replay")
    return original, docs, lib


def publish(base: Path, out: Path, log: list, entry: dict, before: dict, after: dict) -> None:
    """Save the accepted reply before materializing changes. Caller holds the output lock."""
    reflection_store.validate_trees(base, out)
    if read_log(out) != log:
        raise ValueError("reflection log changed during model call")
    original, current, _ = resume(base, out, log)
    if current != before or rebuild(original, [*log, entry])[0] != after:
        raise ValueError("reflection input changed during model call")
    payload = json.dumps([*log, entry], ensure_ascii=False, allow_nan=False, indent=1) + "\n"
    holmes_io.write_atomic(log_path(out), payload)
    if out.exists():
        write(out, before, after)
    else:
        reflection_store.publish_tree(base, out, lambda stage: write(stage, original, after))
    log.append(entry)
