"""A draft link is local to a reviewed statement and one of its actual citations."""

import json

import pytest
from test_latency_counts import CART, source
from test_timeline_retry_order import run_page

from scripts import trajectory_timeline as timeline

_CHECK = """
const first=[turn,issue.draft_field,document.activeElement["data-call"],replay,focused];
const preview=()=>$("next").children.some(e=>e.className==="revision");
const visible=preview();
if(turn===run.turns && document.activeElement!==$("next")){ location.hash="#FL02-r2/draft";openRequest(); }
if(document.activeElement!==$("next")){
  document.activeElement.children.find(e=>e.className==="peek").onclick();
}
const after=[turn,preview(),document.activeElement===$("next")];
const inactive=[];
for(const invalid of ["#FL02-r2/draft/3","#FL02-r2/draft/01","#FL02-r2/draft/1/",
                      "#FL02-r2/draft/0","#FL02-r1/draft/1","#FL02-r2/draft/%31"]){
   location.hash=invalid;
   openRequest();
   inactive.push(turn===3 && preview() && document.activeElement===$("next"));
}
$("during").onclick();
console.log(JSON.stringify({first,visible,after,inactive,hidden:!preview() && !$("compare").children.length}));
"""


@pytest.mark.parametrize("query_view", [True, False])
@pytest.mark.parametrize("call,turn", [(None, 3), (1, 2), (2, 3)])
def test_proposal_and_its_evidence_are_selected_without_leaking_into_replay(tmp_path, query_view, call, turn):
    path = tmp_path / "FL02-r2.json"
    path.write_bytes(json.dumps(source(CART, False)).encode())
    html = timeline.render(timeline.collect(path, include_queries=query_view))
    fragment = "#FL02-r2/draft" + (f"/{call}" if call else "")
    screen = run_page(html, _CHECK, fragment)
    assert screen["first"] == [turn, "root_causes.1.explains", str(call) if call else None, False, False]
    assert screen["visible"] == (turn == 3)
    assert screen["after"] == [3, True, True]
    assert screen["inactive"] == [True] * 6
    assert screen["hidden"]
