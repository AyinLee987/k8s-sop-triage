"""Exercise the timeline's actual retry navigation with two synthetic, fully echoed calls."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from test_log_funnel import POD
from test_log_funnel import page as success
from test_log_stages import page, record

from scripts import trajectory_timeline as timeline


def retry_record(reverse=True):
    before = page(20, 0, 0, pod_name=POD, filter="null", exclude_filter=None, limit=1)
    args, body = success(include=None, exclude=None, limit=1, total=1, available=1, matched=1, excluded=0)
    raw = record(before, (args, "\n" + body))
    raw["tool_calls"][0]["result"]["data"] = before[1]
    raw["tool_calls"][1]["result"].update(status="success", data=body)
    if reverse:
        raw["tool_calls"].reverse()
    return raw


# Minimal DOM for the standalone script. Use the template's own menu, links and rendering logic.
_DOM = """
class Element {
  constructor(){ this.children=[]; this.value="0"; this.classList={toggle(){},add(){}}; }
  append(...items){ this.children.push(...items); }
  add(item){ this.append(item); }
  replaceChildren(...items){ this.children=items; }
  setAttribute(key,v){this[key]=v}
  querySelector(css){return this.children.find(e=>'[data-call="'+e["data-call"]+'"]'===css)}
  focus(){document.activeElement=this}
  scrollIntoView(){}
  querySelectorAll(){ return this.children; }
}
class Option { constructor(text,value){ this.text=text; this.value=value; } }
const elements=new Map();
const document={
  getElementById(id){
    if(!elements.has(id)) elements.set(id,new Element());
    return elements.get(id);
  },
  createElement:()=>new Element(), createTextNode:text=>text
};
const location={hash:""}, window={addEventListener(){}};
"""

_CHECK = """
const first=turn;
$("forward").onclick();
$("forward").onclick();
const back=$("focus").textContent;
$("focus").onclick();
const fixed={...run,events:run.events.map(e=>e.retry_call?{...e,fixed_range:true}:e)};
console.log(JSON.stringify({
  first, back, turn, score:priority(run,issue), fixed:priority(fixed,issue),
  label:$("issue").children[0].children[0].text,
  context:$("context").textContent,
  cards:$("compare").children.map(c=>c.children[0].textContent),
  references:run.findings.find(f=>f.code==="log_parameter_retry").calls
}));
"""


def run_page(html, check, fragment=""):
    node = shutil.which("node")
    if not node:
        pytest.skip("requires Node for the timeline script")
    data = html.split('id="data">')[1].split("</script>")[0]
    script = html.split("<script>")[1].split("</script>")[0]
    setup = f'document.getElementById("data").textContent={json.dumps(data)};\n'
    setup += f"location.hash={json.dumps(fragment)};\n"
    output = subprocess.run(
        [node, "-"],
        input=(_DOM + setup + script + check).encode(),
        capture_output=True,
        timeout=10,
        check=True,
    )
    return json.loads(output.stdout)


@pytest.mark.parametrize("reverse", [False, True])
def test_retry_navigation_follows_the_original_call(monkeypatch, reverse):
    raw = retry_record(reverse)
    monkeypatch.setattr(timeline, "sources", lambda source: [Path("synthetic")])
    monkeypatch.setattr(timeline, "read_response", lambda path: raw)
    html = timeline.render(timeline.collect(None, include_queries=True))
    screen = run_page(html, _CHECK)
    original, retry = (2, 1) if reverse else (1, 2)
    assert screen["first"] == screen["turn"] == 1
    assert "第 1 轮" in screen["back"]
    assert screen["label"].endswith(f"#{original}")
    assert f"#{original}、#{retry}" in screen["context"]
    assert screen["cards"] == [
        f'#{original} · filter = "null"',
        f"#{retry} · filter = null",
    ]
    assert (screen["score"], screen["fixed"]) == (1, 0)
    assert screen["references"] == [1, 2]
