"""Broad, numeric formulations only. Ambiguous reports stay for manual review."""

import pytest
import restart_report_replay as replay


@pytest.mark.parametrize(
    "claim",
    [
        "所有 Pod restartCount=0",
        "15 个 Pod restartCount 全为 0。",
        "Pod 全部 Ready 且 restartCount=0，继续",
        "全部 Pod Ready、restartCount 0",
    ],
)
def test_known_explicit_phrasings(claim):
    assert replay.broad({"not_causes": [{"why": claim}]})


@pytest.mark.parametrize(
    "text",
    [
        "这个 Pod restartCount=0",
        "所有 Pod restartCount=10",
        "所有 Pod restartCount=0.5",
        "只检查了第一个容器",
        "15 个 Pod restartCount 全为 1",
        "全部 Pod Ready",
    ],
)
def test_single_or_ambiguous(text):
    assert not replay.broad({"why": text})


def test_no_match_can_span_fields_or_come_from_a_key():
    assert not replay.broad({"所有 Pod restartCount=0": ["所有 Pod", "restartCount=0"]})
