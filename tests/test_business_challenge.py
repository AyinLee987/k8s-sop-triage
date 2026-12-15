"""Owner-side checks for multi-session replay. No model, live service or cluster."""
import io
import json
import random

import pytest
from test_business_faults import _flow, _result

from experiments.business import challenge as c
from experiments.business import lab


def source(root):
    lab.export({k: {"rpc": lab._evidence(_flow(k)), "checks": _result(k).checks}
                for k in lab.CASES}, root)
    return root


@pytest.fixture
def batch(tmp_path):
    out = tmp_path / "suite"
    assert c.build(source(tmp_path / "lab"), out, 17) == 15
    return out


def solve(task):
    """Independent feasibility check based only on the ticket and JSONL tool responses."""
    session = task["session"]
    history = (yield {"op": "session", "value": session})["matches"]
    before, = [e for e in history if e["scope"] == "checkout" and e["method"] == c.READ]
    order = (yield {"op": "request", "value": before["request"]})["matches"]
    charge, = [e for e in order if e["method"] == c.CHARGE and e["status"] == "OK"]
    reads = [e for e in history if e["method"] == c.READ and e["tick"] > charge["tick"]]
    additions = [e for e in history if e["method"] == c.ADD and e["tick"] > charge["tick"]]
    selected = [before, charge, reads[-1]]
    clear = next((e for e in order if e["method"] == c.EMPTY), None)
    obj = None
    if not clear:
        coverage, = (yield {"op": "coverage", "value": before["request"]})["matches"]
        selected.append(coverage)
        mechanism = "insufficient_evidence"
        if coverage["capture"] == "complete":
            obj, mechanism = "checkoutservice", "missing_call"
    else:
        selected.append(clear)
        if not reads[-1]["lines"]:
            mechanism = "healthy"
        elif additions and not reads[0]["lines"] and reads[0]["tick"] < additions[0]["tick"]:
            mechanism = "readded"
            selected.extend([reads[0], additions[0]])
        elif clear["session"] != session:
            obj, mechanism = "checkoutservice", "wrong_key"
        elif clear["status"] != "OK":
            obj, mechanism = "cartservice", "failed_write"
        else:
            obj, mechanism = "cartservice", "ack_without_effect"
    yield {"op": "submit", "object": obj, "mechanism": mechanism, "events": [e["id"] for e in selected]}


def run_ticket(batch, name, attempts):
    """Drive the interactive adapter without access to the evidence store or grader."""
    stream = io.StringIO()

    class Pipe:
        solver = None

        def readline(self, size):
            message = json.loads(stream.getvalue().splitlines()[-1])
            if self.solver is None:
                self.solver = solve(message)
                self.query = next(self.solver)
            else:
                self.query = self.solver.send(message)
            return json.dumps(self.query) + "\n"

    pipe = Pipe()
    c.play(batch, name, attempts, pipe, stream)
    assert json.loads(stream.getvalue().splitlines()[-1]) == {"received": True}
    return pipe.query


def test_supported_diagnoses_are_solvable_via_queries_and_grading_replays_the_trace(batch, tmp_path):
    attempts = tmp_path / "tries"
    kinds = []
    for folder in (batch / "tasks").iterdir():
        kinds.append(run_ticket(batch, folder.name, attempts)["mechanism"])
    assert set(kinds) == set(c.MECHANISMS) and kinds.count(c.UNKNOWN) == 4 and kinds.count("readded") == 2
    result = c.score(batch, attempts)
    assert result["joint"] == result["total"] == 15 and result["queries"] == 35
    assert result["overclaim"] == result["false_alarm"] == result["missing"] == 0
    with pytest.raises(FileExistsError):
        run_ticket(batch, folder.name, attempts)


def test_real_rpc_shapes_preserved_and_blind_tasks_are_repeatable(batch, tmp_path):
    source_path = source(tmp_path / "other_lab")
    same, different = tmp_path / "same", tmp_path / "other"
    c.build(source_path, same, 17)
    c.build(source_path, different, 18)
    assert not {p.name for p in (batch / "tasks").iterdir()} & {p.name for p in (different / "tasks").iterdir()}
    for path in batch.rglob("*.json"):
        assert path.read_bytes() == (same / path.relative_to(batch)).read_bytes()
    with pytest.raises(FileExistsError):
        c.build(source_path, batch, 17)
    source_flows = c._sources(source_path)
    answers = c._read(batch / "private" / "answers.json")["answers"]
    positions = set()
    for name, key in answers.items():
        task, store = c._load_scene(batch, name)
        public = json.dumps([task, store])
        assert all(word not in public for word in [*lab.CASES, "seed", "design", "synthetic_readd", "sources", "witnesses"])
        assert set(task) == {"session", "prompt", "query", "query_limit", "submit"}
        assert len(store["coverage"]) == 4
        orders = [e for e in store["events"] if e["scope"] == "checkout" and e["method"] == c.READ]
        assert len({e["session"] for e in orders}) == 4
        positions.add([e["session"] for e in orders].index(task["session"]))
        assert len(c.query(store, {"op": "method", "value": c.EMPTY})["matches"]) >= 2
        for event in store["events"]:
            case, index, _ = key["sources"][event["id"]]
            rpc = source_flows[case][index - 1]
            assert all(event.get(k) == rpc.get(k) for k in ("method", "status", "lines"))
    assert len(positions) >= 3


def test_missing_span_has_four_observationally_identical_explanations(tmp_path):
    flows = c._sources(source(tmp_path / "verified"))
    outcomes = []
    for case in ("B01", "B02", "B03", "B04"):
        task, store, key = c._compose(random.Random(101), flows, (case, "gap"))
        assert key["mechanism"] == c.UNKNOWN and key["object"] is None
        outcomes.append(c._encode([task, store]))
    assert len(set(outcomes)) == 1


def test_incomplete_and_fabricated_attempts_do_not_count(batch, tmp_path):
    attempts = tmp_path / "t"
    keys = c._read(batch / "private" / "answers.json")["answers"]
    gap = next(k for k in keys if keys[k]["design"][1] == "gap")
    normal = next(k for k in keys if keys[k]["mechanism"] == "readded")
    miss = next(k for k in keys if keys[k]["mechanism"] == "missing_call")
    other = next(k for k in keys if keys[k]["mechanism"] == "wrong_key")
    for name in (gap, normal, miss, other):
        run_ticket(batch, name, attempts)
        path = attempts / f"{name}.jsonl"
        rows = [json.loads(line) for line in path.read_bytes().splitlines()]
        if name in (gap, normal):
            rows[-1]["request"].update(object="cartservice", mechanism="ack_without_effect")
        elif name == miss:
            # Omit both the request and coverage lookups, but quote their exact private ids.
            rows = [rows[0], rows[-1]]
        else:
            rows[0]["reply"]["matches"] = []
        path.write_bytes(b"".join(c._encode(r) for r in rows))
    result = c.score(batch, attempts)
    assert result["joint"] == 0 and result["missing"] == 11 and result["valid"] == 3
    assert result["overclaim"] == result["false_alarm"] == 1
    assert result["results"][miss]["mechanism"] and not result["results"][miss]["evidence"]


def test_no_wildcards_no_file_access_and_bounded_queries(batch, tmp_path):
    name = next((batch / "tasks").iterdir()).name
    with pytest.raises(ValueError):
        c._load_scene(batch, "../private/answers")
    attempts = tmp_path / "q"
    outgoing = io.StringIO()
    requests = ['{"op":"open","value":"../private/answers"}', '{"op":"session","value":"*"}'] + ["not json"] * 6
    c.play(batch, name, attempts, io.StringIO("\n".join(requests)), outgoing)
    responses = [json.loads(line) for line in outgoing.getvalue().splitlines()]
    assert responses[1:3] == [{"error": "bad_query"}, {"matches": []}]
    assert responses[-1] == {"error": "query_limit"}
    assert c.score(batch, attempts)["queries"] == c.LIMIT
    assert len((attempts / f"{name}.jsonl").read_bytes().splitlines()) == c.LIMIT


def test_reject_tampered_sources_and_stale_questions(batch, tmp_path):
    lab_dir = tmp_path / "lab"
    task = next((lab_dir / "tasks").glob("*/task.json"))
    modified = c._read(task)
    modified["rpc"][0]["raw"] = "FORBIDDEN"
    task.write_bytes(c._encode(modified))
    with pytest.raises(ValueError):
        c.build(lab_dir, tmp_path / "bad", 55)
    path = next((batch / "tasks").glob("*/task.json"))
    path.write_text("{}", encoding="utf-8")
    attempts = tmp_path / "empty"
    attempts.mkdir()
    with pytest.raises(ValueError):
        c.score(batch, attempts)
