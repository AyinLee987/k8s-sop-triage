"""Local reference notes never become evidence in an external review task."""

import json

import pytest

from scripts.trajectory_review import prepare
from triage import catalog_scope
from triage.trajectory import review

POD = "recommendationservice-766596-bcdb7"
OWNER = "recommendationservice 内部调用了 2 次 GetProduct。"
GAP = "recommendationservice 的 ~1.0–1.3s 中，多少来自它对 productcatalog 的 2 次 GetProduct、多少来自它自身应用处理，无法拆分"
REGISTRY = "us-central1-docker.pkg.dev/google-samples/microservices-demo/"


def record(gap=OWNER):
    table = {
        "header": "NAME IMG",
        "scope": {"namespace": "boutique"},
        "rows": [
            "frontend-72679-vxl99 " + REGISTRY + "frontend:v0.10.3",
            POD + " " + REGISTRY + "recommendationservice:v0.10.3",
        ],
    }
    line = json.dumps(
        {
            "name": "recommendationservice-server",
            "message": "[Recv ListRecommendations] product_ids=['1NEVERCOPY', '2NEVERCOPY']",
        }
    )
    footer = "\n".join(
        [
            "=" * 80,
            "LOG QUERY METADATA",
            "=" * 80,
            f"- Pod: {POD}",
            "- Namespace: boutique",
            "Total logs found before filtering: 100",
            "Display: Showing newest 2",
            "=" * 80,
        ]
    )
    tasks = [
        (
            "kubernetes_tabular_query",
            {"kind": "pods", "columns": "NAME:.metadata.name,IMG:.spec.containers[0].image"},
            json.dumps(table),
        ),
        ("fetch_pod_logs", {"pod_name": POD, "start_time": "-20"}, line + "\n" + line + "\n" + footer),
    ]
    messages, outputs = [], []
    for i, (tool, args, content) in enumerate(tasks):
        cid = str(i + 100)
        request = {
            "id": cid,
            "function": {"name": tool, "arguments": json.dumps(dict(args, namespace="boutique"))},
        }
        messages.extend(
            [
                {"role": "assistant", "tool_calls": [request]},
                {"role": "tool", "name": tool, "tool_call_id": cid, "content": content},
            ]
        )
        outputs.append(
            {"tool_call_id": cid, "tool_name": tool, "result": {"status": "success", "data": content}}
        )
    result = json.dumps(
        {
            "root_causes": [],
            "not_causes": [{"object": "boutique/pod/" + POD, "why": "未确认"}],
            "unexplained": [gap],
        }
    )
    messages.append({"role": "assistant", "content": result})
    return {"messages": messages, "tool_calls": outputs, "result": result}


def inspect(r):
    return catalog_scope.inspect(r, review(r))


@pytest.mark.parametrize("index", [1, 3])
@pytest.mark.parametrize("extra", [{"error": "failed"}, {"return_code": False}, {"status": "no_data"}])
def test_both_version_and_log_messages_must_support_success(index, extra):
    raw = record()
    message = raw["messages"][index]
    message.update(status="success", return_code=0, error=False)
    assert inspect(raw)
    message.update(extra)
    assert inspect(raw) is None


@pytest.mark.parametrize(
    "phrase", [GAP, OWNER, "recommendationservice 向 productcatalogservice 串行调用 2 次 GetProduct"]
)
def test_trace_later_claim_and_related_item(phrase):
    r = record(phrase)
    r["tool_calls"].reverse()
    r["messages"].insert(-1, {"role": "assistant", "content": "reading"})
    note = inspect(r)
    assert note["field"] == "unexplained.0" and note["review_related"] == "not_causes.0"
    assert note["claim_turn"] == 4 and note["context_from"] == 3
    assert note["image_table"] == {"call": 2, "visible_from": 2}
    assert note["lists"] == [{"call": 1, "visible_from": 3, "rows": 2}]
    assert "frontend" in note["correction"] and "ListProducts" in note["correction"]
    assert "NEVERCOPY" not in json.dumps(note) and POD not in catalog_scope.markdown(note)


@pytest.mark.parametrize(
    "phrase",
    [
        "经推荐链路的 2 次 GetProduct",
        "frontend 调用 2 次 GetProduct",
        "可能" + OWNER,
        "没有" + OWNER,
        OWNER + "这个说法有误。",
        "recommendationservice 调用 2 次 ListProducts",
        OWNER.replace("2", "1"),
        None,
        {},
        False,
    ],
)
def test_avoid_speculative_or_ambiguous_attribution(phrase):
    assert inspect(record(phrase)) is None


@pytest.mark.parametrize(
    ("i", "old", "new"),
    [
        (1, "v0.10.3", "v0.10.4"),
        (1, REGISTRY, "renamed/"),
        (1, "IMG", "MISSING"),
        (1, "boutique", "other"),
        (1, POD, POD + "0"),
        (3, "2NEVERCOPY", "1NEVERCOPY"),
        (3, "Recv", "Received"),
        (3, POD, "other"),
        (3, "- Namespace: boutique", "- Namespace: other"),
        (3, "LOG QUERY METADATA", "bad metadata"),
        (3, "recommendationservice-server", "sidecar"),
    ],
)
def test_target_version_and_page_conflicts(i, old, new):
    r = record()
    msg = r["messages"][i]
    assert old in msg["content"]
    msg["content"] = msg["content"].replace(old, new)
    assert inspect(r) is None


def test_incomplete_trace_or_error_is_not_actionable():
    r = record()
    r["messages"][3]["tool_call_id"] = "unknown"
    assert inspect(r) is None
    r = record()
    r["error"] = "transport"
    assert inspect(r) is None


def test_local_note_preserves_task_and_result(tmp_path):
    r = record(GAP)
    trace = review(r)
    src = tmp_path / "trace.json"
    src.write_text(json.dumps(r))
    out = tmp_path / "batch"
    assert prepare(src, out)["catalog_notes"] == 1
    assert r == json.loads(src.read_bytes())
    paths = list((out / "packets").glob("*.json"))
    assert len(paths) == 1
    assert json.loads(paths[0].read_bytes())["trace"] == trace
    folder = out / "local" / paths[0].stem
    assert "GetProduct" in (folder / "review.md").read_text(encoding="utf8")
    assert "NEVERCOPY" not in (out / "local/catalog.md").read_text(encoding="utf8")
    assert json.loads((folder / "candidate.json").read_bytes())["state"] == "unchanged"
