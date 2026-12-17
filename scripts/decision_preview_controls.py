"""Compare paired offline Holmes loops with a tool preview and an ambiguous final message."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from scripts import dispatch_shadow_controls as controls
from triage import decision_preview_observer, decision_previews, holmes_io

_require = controls.loop._require


def _fixture():
    fence = chr(96) * 3
    body = '{"root_causes":[],"not_causes":[],"unexplained":["甲项"词组"乙项"],"explanation":"标出"短语"文字"}'
    return fence + "json\n" + body + "\n" + fence


class _Profile(controls._Profile):
    def _capture(self, *args, **kwargs):
        _require(self.observer is None)
        self.observer = decision_preview_observer.PreviewObserver(*args, **kwargs)
        return self.observer

    def emit(self, messages, *args):
        result = super().emit(messages, *args)
        if self.observer and messages[-1]["role"] == "assistant":
            note = decision_previews.inspect(messages)
            _require(note and not self.observer.wording_hint_only and not note["wording_hint_only"])
            turn = self.observer.observed
            _require(note["turns"] == turn)
            alert = self.observer.alert
            if turn == 1:
                _require(alert is note["tool"] is note["answer"] is None)
            elif turn == 2:
                _require(alert["kind"] == "caller_ports" and alert["turn"] == 2)
                _require(holmes_io._same_json(alert, note["tool"]) and note["answer"] is None)
            else:
                _require(turn == 3 and messages[-1]["content"] == _fixture())
                _require(note["tool"]["turn"] == 2 and alert["kind"] == "punctuation")
                _require(holmes_io._same_json(alert, note["answer"]))
                _require(
                    alert["readings"]
                    == {
                        "bodies": 2,
                        "whole_answers": 2,
                        "varying_lists": [{"field": "unexplained", "min_items": 1, "max_items": 2}],
                    }
                )
        return result


def _pair(*args, **options):
    _require(options["all_decisions"] is True)
    outcome = controls._pair(*args, **options, profile_type=_Profile, answer=_fixture())
    return {
        **outcome,
        "tool_alerts": outcome["caller_candidates"],
        "answer_alerts": outcome["answers"],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    for name in ("source", "logs-source", "cache-source", "jq", "out"):
        parser.add_argument("--" + name, required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        _require(not args.out.exists() and not args.out.is_symlink())
        report = controls.reproduce(
            args.source, args.logs_source, args.jq, args.cache_source, all_decisions=True, compare=_pair
        )
        payload = json.dumps(report, sort_keys=True, indent=2, allow_nan=False)
        with args.out.open("x", encoding="utf8", newline="\n") as handle:
            handle.write(payload + "\n")
    except Exception:  # noqa: BLE001 - never print private SDK messages
        parser.exit(2, "Could not verify preview controls.\n")
    print(json.dumps(report["matched_per_arm"]))


if __name__ == "__main__":
    main()
