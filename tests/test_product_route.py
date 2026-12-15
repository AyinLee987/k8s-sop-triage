"""Offline fixture and result-reader tests. No Go toolchain or downloaded code needed."""

import json
from hashlib import sha256
from types import SimpleNamespace

import pytest

from experiments.business import catalog_path
from experiments.business import recommendation_log as observation

NAME = "TestProductRoute"
PREFIX = "PRODUCT_ROUTE "


def output(text, test=NAME):
    return {"Action": "output", "Test": test, "Output": text}


def passed(test=NAME):
    return {"Action": "pass", "Test": test}


def read(*events, status=0):
    stream = b"".join(json.dumps(ev).encode() + b"\n" for ev in events)
    return catalog_path._read_result(SimpleNamespace(stdout=stream, returncode=status), NAME, PREFIX)


def test_long_go_lines_remain_bound_to_the_right_test():
    rows = [{"rpc_order": ["detail"] * 400}]
    payload = PREFIX + json.dumps(rows) + "\n"
    fragments = [output(payload[i : i + 101]) for i in range(0, len(payload), 101)]
    fragments.insert(3, output(PREFIX + "[]\n", test="Other"))
    assert read(output("before\n"), *fragments, passed(), passed("Other")) == rows


@pytest.mark.parametrize(
    "events",
    [
        [output(PREFIX + "[]\n")],
        [output(PREFIX + "[]\n"), passed("Other")],
        [output(PREFIX + "[]\n", test="Other"), passed()],
        [output(PREFIX + "[]\n" + PREFIX + "[]\n"), passed()],
    ],
)
def test_absent_duplicate_or_unconfirmed_results(events):
    with pytest.raises(RuntimeError):
        read(*events)
    with pytest.raises(RuntimeError):
        read(output(PREFIX + "[]\n"), passed(), status=1)


# Only the selected method in a manually trusted fixture may run. This double
# also lets us detect accidentally measuring request values instead of responses.
SOURCE = '''
raise RuntimeError("must never run module code")

class RecommendationService:
    def ListRecommendations(self, request, context):
        all_ids = [p.id for p in product_catalog_stub.ListProducts(None).products]
        options = list(set(all_ids) - set(request.product_ids))
        result = [options[i] for i in random.sample(range(len(options)), min(5, len(options)))]
        logger.info("[Recv ListRecommendations] product_ids=" + repr(result))
        out = demo_pb2.ListRecommendationsResponse()
        out.product_ids.extend(result)
        return out
'''


def write_source(root, source):
    path = root / observation.SOURCE
    path.parent.mkdir(parents=True)
    path.write_bytes(source.encode())
    return sha256(path.read_bytes()).hexdigest()


def test_uncertified_source_never_runs(tmp_path):
    write_source(tmp_path, SOURCE)
    with pytest.raises(ValueError, match="mismatch"):
        observation.run(tmp_path)


def test_measurement_observes_equal_messages_for_distinct_input_lengths(tmp_path, monkeypatch):
    monkeypatch.setattr(observation, "DIGEST", write_source(tmp_path, SOURCE))
    result = observation.run(tmp_path / "src")
    assert [r["requested"] for r in result["cases"]] == list(range(10))
    assert [r["logged"] for r in result["cases"]] == [5, 5, 5, 5, 5, 4, 3, 2, 1, 0]
    assert "DEMO" not in json.dumps(result)


def test_input_echo_would_break_the_check(tmp_path, monkeypatch):
    changed = SOURCE.replace("repr(result)", "repr(request.product_ids)")
    monkeypatch.setattr(observation, "DIGEST", write_source(tmp_path, changed))
    with pytest.raises(ValueError, match="semantics"):
        observation.run(tmp_path)
