"""Static provenance of the five R348 columns. Never evaluate a jq program."""

import json
import re
from typing import NamedTuple

REVISION = "deployment.kubernetes.io/revision"
TOKEN = re.compile(r'"(?:\\.|[^"\\])*"|[A-Za-z_][A-Za-z_0-9]*|\S')
CLOSE = {"{": "}", "(": ")", "[": "]"}
EACH = None  # a stream element, distinct from a quoted field name
SERVER = ("spec", "template", "spec", "containers", EACH)


class Group(NamedTuple):
    opener: str
    body: list


def _need(ok):
    if not ok:
        raise ValueError("unsupported projection")


def _tokens(query):
    stack = [Group("", [])]
    for tok in TOKEN.findall(query):
        if tok in CLOSE:
            child = Group(tok, [])
            stack[-1].body.append(child)
            stack.append(child)
        elif tok in CLOSE.values():
            _need(len(stack) > 1 and CLOSE[stack.pop().opener] == tok)
        else:
            _need(tok not in ('"', "#"))
            stack[-1].body.append(tok)
    _need(len(stack) == 1)
    return stack[0].body


def _parts(tokens, delimiter):
    result = [[]]
    for tok in tokens:
        if tok == delimiter:
            result.append([])
        else:
            result[-1].append(tok)
    _need(all(result))
    return result


def _key(tok):
    _need(isinstance(tok, str))
    if tok.startswith('"'):
        return json.loads(tok)
    _need(re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", tok))
    return tok


def _object(group):
    columns = {}
    for member in _parts(group.body, ","):
        name = _key(member[0])
        _need(name not in columns)
        if len(member) == 1:
            columns[name] = [".", member[0]]
        else:
            _need(len(member) > 2 and member[1] == ":")
            columns[name] = member[2:]
    return columns


def _direct(tokens):
    _need(tokens and tokens[0] == ".")
    if tokens == ["."]:
        return ()
    result = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok == ".":
            i += 1
            _need(i < len(tokens))
            if i == 1 and isinstance(tokens[i], Group):
                continue
            result.append(_key(tokens[i]))
        else:
            _need(isinstance(tok, Group) and tok.opener == "[")
            if tok.body:
                _need(
                    len(tok.body) == 1
                    and isinstance(tok.body[0], str)
                    and tok.body[0].startswith('"')
                )
                result.append(_key(tok.body[0]))
            else:
                result.append(EACH)
        i += 1
    return tuple(result)


def _resolve(tokens, path):
    """Follow one output cell back through the enclosing projection only."""
    stages = _parts(tokens, "|")
    if (
        len(stages) == 2
        and stages[0] == _tokens(".spec.template.spec")
        and stages[1] == _tokens("del(.containers[].env[]?.valueFrom)")
    ):
        # Only this sibling deletion leaves both server paths and array indices intact.
        _need(
            path
            in (
                ("containers", EACH, "name"),
                ("containers", EACH, "resources", "limits", "cpu"),
            )
        )
        return ("spec", "template", "spec") + path
    if len(stages) > 1:
        for stage in reversed(stages):
            path = _resolve(stage, path)
        return path
    if len(tokens) == 1 and isinstance(tokens[0], Group):
        group = tokens[0]
        if group.opener == "(":
            return _resolve(group.body, path)
        _need(path)
        if group.opener == "[":
            _need(path[0] is EACH)
            return _resolve(group.body, path[1:])
        return _resolve(_object(group)[path[0]], path[1:])
    if len(tokens) == 2 and isinstance(tokens[1], Group) and tokens[1].opener == "(":
        if tokens[0] == "select":
            return path
        if tokens[0] == "map":
            _need(path and path[0] is EACH)
            return (EACH,) + _resolve(tokens[1].body, path[1:])
    return _direct(tokens) + path


def _projection(query):
    """Accept a single ReplicaSet projection, or a pipeline from .items[]."""
    stages = _parts(_tokens(query), "|")
    if len(stages) >= 3 and stages[1] == _tokens(".[]"):
        # An intermediate array must consist of the original, filtered items.
        first = stages[0]
        _need(
            len(first) == 1 and isinstance(first[0], Group) and first[0].opener == "["
        )
        inner = _parts(first[0].body, "|")
        _need(inner[0] == _tokens(".items[]"))
        for stage in inner[1:]:
            _need(
                len(stage) == 2
                and stage[0] == "select"
                and isinstance(stage[1], Group)
                and stage[1].opener == "("
                and stage[1].body
            )
        stages = [_tokens(".items[]"), *stages[2:]]
    elif len(stages) >= 4 and stages[0] == _tokens(".items"):
        _need(
            stages[1]
            in (
                _tokens("sort_by(.metadata.creationTimestamp)"),
                _tokens("sort_by(.metadata.name)"),
            )
            and stages[2] == _tokens(".[]")
        )
        stages = [_tokens(".items[]"), *stages[3:]]
    if (
        len(stages[0]) == 1
        and isinstance(stages[0][0], Group)
        and stages[0][0].opener == "["
    ):
        for stage in stages[1:]:
            _need(
                len(stage) == 2
                and stage[0] == "sort_by"
                and isinstance(stage[1], Group)
                and stage[1].opener == "("
            )
        stages = _parts(stages[0][0].body, "|")
    if stages[0][0] == ".":
        _need(_direct(stages[0]) == ("items", EACH))
        stages = stages[1:]
    _need(
        stages
        and any(isinstance(t, Group) and t.opener == "{" for s in stages for t in s)
    )
    return stages


def _source(stages, path, expected):
    try:
        for stage in reversed(stages):
            path = _resolve(stage, path)
        return path == expected
    except (ValueError, KeyError, RecursionError):
        return False


def _server_paths(item):
    # Match quota_signal_input.fields' precedence, including nested overrides.
    key = next((k for k in ("containers", "img", "res") if item.get(k)), None)
    containers = item.get(key)
    prefix = (key, EACH)
    for key in ("spec", "template"):
        obj = item.get(key) or {}
        if isinstance(obj, dict):
            nested = obj.get("spec", obj)
            if isinstance(nested, dict) and "containers" in nested:
                containers = nested["containers"]
                prefix = (
                    (key,) + (("spec",) if "spec" in obj else ()) + ("containers", EACH)
                )
    _need(type(containers) is list)
    servers = []
    for row in containers:
        if isinstance(row, dict):
            name = next((k for k in ("name", "c", "n") if k in row), None)
            if name and row[name] == "server":
                servers.append((name, row))
    _need(len(servers) == 1)
    name, row = servers[0]
    key = next((k for k in ("cpu", "cpu_lim", "cpu_l", "cpuLim") if k in row), None)
    if key:
        cpu = (key,)
    elif row.get("limits"):
        cpu = ("limits", "cpu")
    else:
        resource = next((k for k in ("resources", "res", "r") if row.get(k)), None)
        _need(resource)
        cpu = (resource, "limits", "cpu")
    return prefix + (name,), prefix + cpu


def _revision(stages, query, item):
    key = "annotations" if item.get("annotations") else "ann"
    metadata = item.get(key)
    paths = []
    if isinstance(metadata, dict) and metadata.get(REVISION) is not None:
        paths.append((key, REVISION))
    # Use the aliases that the frozen extraction would actually consume.
    aliases = re.findall(
        r'\b(rev|gen|revision|revisions)\s*:\s*\.metadata\.annotations\["deployment\.kubernetes\.io/revision"\]',
        query,
    )
    if not paths and not aliases:
        aliases = ("rev", "gen", "revision", "revisions")
    paths.extend((alias,) for alias in aliases if item.get(alias) is not None)
    return bool(paths) and all(
        _source(stages, p, ("metadata", "annotations", REVISION)) for p in paths
    )


def check(query, item, fields):
    """True means absent or source verified. No claims about unprojected data."""
    key = "name" if item.get("name") else "rs"
    ok = {"name": item.get(key) is None}
    ok.update({k: fields.get(k) is None for k in ("limit", "created", "rev", "copies")})
    try:
        stages = _projection(query)
    except (ValueError, RecursionError):
        return ok
    if not ok["name"]:
        ok["name"] = _source(stages, (key,), ("metadata", "name"))
    if not ok["created"]:
        ok["created"] = _source(stages, ("created",), ("metadata", "creationTimestamp"))
    if not ok["copies"]:
        basis = fields.get("basis")
        count = "replicas" if "replicas" in item else "desired"
        ok["copies"] = basis in ("spec", "status") and _source(
            stages, (count,), (basis, "replicas")
        )
    if not ok["rev"]:
        ok["rev"] = _revision(stages, query, item)
    if not ok["limit"]:
        try:
            name, cpu = _server_paths(item)
        except ValueError:
            return ok
        ok["limit"] = _source(stages, name, SERVER + ("name",)) and _source(
            stages, cpu, SERVER + ("resources", "limits", "cpu")
        )
    return ok
