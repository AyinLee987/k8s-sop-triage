"""R445. Compare two calls on the shared path, then reveal the direct PING."""

from random import Random

from scripts import stall_routes as model


def render() -> str:
    d = model.verified()["formal"]
    rows = []
    for r in d["rows"]:
        client = r["client_ms"] - r["control_ms"]
        wire, ping, direct = r["round_ms"], r["ping_ms"], r["bypass_ms"]
        picks = (
            None
            if r["seq"] in d["issues"]
            else model.predict(client, wire, ping, direct)
        )
        rows.append(
            {
                "seq": r["seq"],
                "arm": r["arm"],
                "client": client,
                "wire": wire,
                "ping": ping,
                "direct": direct,
                "picks": picks,
            }
        )
    # Presentation order is independent of the run schedule and its seed.
    Random("stall-route-view").shuffle(rows)
    return HTML.replace(
        "__DATA__", model.h.encode({"rows": rows, "counts": d["counts"]})
    )


HTML = """<!doctype html>
<html lang="zh-CN">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>同路和直连的 Redis 探测 · R445</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:#f1f5f6;color:#123445;font:15px/1.55 system-ui,"Microsoft YaHei",sans-serif}
main{max-width:840px;margin:auto;padding:22px 16px;font-variant-numeric:tabular-nums}
h1,h2,p{margin:0 0 8px}h1{font-size:clamp(22px,4vw,29px)}h2{font-size:18px}
p,small,footer{color:#486172}small,footer{display:block;font-size:.9em}
nav{display:flex;gap:6px;margin:14px 0 10px}
button,select{color:inherit;background:#fff;font:inherit;font-weight:600;cursor:pointer;
 border:1px solid #a3b9c3;border-radius:6px;padding:6px 12px}
button[aria-pressed=true]{background:#124e60;border-color:#124e60;color:white}
button:hover,select:hover{border-color:#124e60}
:focus-visible{outline:3px solid #2289a3;outline-offset:2px}
#reset{margin-left:auto}
section{background:#fff;border:1px solid #c5d7de;border-radius:12px;overflow:hidden;margin:9px 0}
table{width:100%;table-layout:fixed;border-spacing:0}
td,th{border-bottom:1px solid #e0e9ec;text-align:left;padding:10px 14px;vertical-align:middle}
th{font-weight:600}th+th,td{border-left:1px solid #e0e9ec}
thead{background:#e6eff2}th small{font-weight:400}
#pair th:first-child{width:28%}
select{width:100%;max-width:175px}
.measure{color:#205d85;font-weight:600;font-size:1.1em}
.bar{position:relative;background:#e4edf2;height:9px;border-radius:3px;margin-top:4px}
.bar div{height:100%;background:currentColor;border-radius:3px}
.bar:after{content:"";position:absolute;top:-2px;height:13px;left:var(--line);width:1px;background:#162c35}
.direct,.main{background:#edf8f5}.direct .measure,.main td{color:#006b5b}
.actual{background:#fff3dc}.actual small{color:#5b4930}
#reason{margin:0;padding:11px 14px;background:#f7fafb;color:#1d4659}
#keys{margin:0 0 11px}
#batch{margin:18px 0 10px}#batch p{color:#183b4c}
#batch th:first-child{width:30%;word-break:keep-all}#batch td,#batch th:not(:first-child){text-align:center}
#batch td{white-space:nowrap}.error{color:#9b370d}.main td,.result td{font-weight:600}
footer{border-top:1px solid #cadade;margin-top:14px;padding-top:10px}
@media(max-width:560px){
 body{font-size:13px}main{padding:12px 8px}button,select{padding:7px 3px}
 nav{display:grid;grid-template-columns:repeat(3,1fr);gap:4px}#reset{grid-column:1/-1;margin:0;justify-self:end;padding:3px 8px}
 td,th{padding:8px 6px}.measure{font-size:1.04em}small,footer{font-size:12px}
 #pair th:first-child{width:31%}#reason{padding:9px}
 #batch td,#batch th{padding:7px 2px;font-size:12px}#batch th:first-child{width:29%;padding-left:5px}
}
</style>
<main>
<h1>两条连接都慢，先查哪里？</h1>
<p>在隔离台架上，购物车的 HMGET 和同路 PING 各用一条长连接。两者经同一台 TCP 转发器访问同一个 Redis 实例。</p>
<nav aria-label="查看范围">
<button id="same">只看同路</button>
<button id="direct">加看直连</button>
<button id="reveal">揭晓与汇总</button>
<button id="reset">恢复初始对照</button>
</nav>
<small>从 <span id="total"></span> 笔请求中选两笔。样本编号已打乱，揭晓时可查原记录号。换样本后重新隐藏。</small>
<section>
<table id="pair">
<thead><tr><th>请求</th><th><select id="left" aria-label="左侧样本"></select></th><th><select id="right" aria-label="右侧样本"></select></th></tr></thead>
<tbody></tbody>
</table>
<p id="reason" aria-live="polite"></p>
</section>
<small id="keys"></small>
<p id="rule"></p>
<div id="batch" hidden>
<h2>全批首查结果</h2>
<p id="change"></p>
<small>各列按实际暂停对象分组。每格为判断正确笔数 / 本组笔数，未暂停时以未报慢为正确。</small>
<section>
<table>
<thead><tr><th>判断依据</th><th>未暂停</th><th>购物车</th><th>Redis</th><th>转发器</th></tr></thead>
<tbody id="summary"></tbody>
</table>
</section>
<small>各法都先看业务慢线。单看一种往返时，快查购物车，慢查 Redis。三路核对沿用直连法，若 HMGET 和同路 PING 快慢不一致则暂缓。</small>
</div>
<footer>
<p>业务耗时已扣除台架为同步干预而设置的人工等待。各次往返从采集端写入缓冲区计到完整回包，互有重叠，不能相加。写入时刻不能证明请求已抵达 Redis。</p>
<p>台架仅模拟进程暂停。判断用于安排首查顺序，不能据此确认根因。<span id="limit" hidden>即使直连很快，也不能排除 Redis 在某条连接上出现等待。</span></p>
</footer>
</main>
<script id="data" type="application/json">__DATA__</script>
<script>
const $=id=>document.getElementById(id);
const {rows,counts}=JSON.parse($("data").textContent);
const byId=new Map(rows.map(r=>[String(r.seq),r]));
const selectors=[$("left"),$("right")];
const modes=["same","direct","reveal"];
const advice={H:"未报慢",A:"购物车",B:"Redis",C:"共享路径","?":"暂缓"};
const truth={H:"未暂停",A:"购物车",B:"Redis",C:"转发器"};
const methods={same:"HMGET + 同路",pair:"HMGET + 直连",triple:"三路核对",wire:"仅 HMGET",ping:"仅同路 PING",bypass:"仅直连 PING"};
$("total").textContent=rows.length;
for(const s of selectors)rows.forEach((r,i)=>s.add(new Option("样本 "+String(i+1).padStart(2,"0"),r.seq)));
function note(node,text){
  const small=document.createElement("small");small.textContent=text;node.append(small);
}
function line(body,title,sub,cls=""){
  const tr=body.insertRow();tr.className=cls;
  const th=document.createElement("th");th.scope="row";th.textContent=title;tr.append(th);
  if(sub)note(th,sub);
  return tr;
}
function summary(){
  const body=$("summary");body.replaceChildren();
  for(const [method,name] of Object.entries(methods)){
    const tr=line(body,name,"",method==="pair"?"main":"");
    for(const arm of "HABC"){
      const cm=counts[method][arm];
      const n=Object.values(cm).reduce((a,b)=>a+b,0);
      const cell=tr.insertCell(),correct=cm[arm]??0;
      cell.textContent=correct+" / "+n;
      if(correct<n)cell.className="error";
    }
  }
  const changed=rows.filter(r=>r.picks&&r.picks.same!==r.picks.pair);
  const gain=changed.filter(r=>r.picks.pair===r.arm).length;
  const loss=changed.filter(r=>r.picks.same===r.arm).length;
  const via=counts.same.C;
  $("change").textContent="暂停转发器的 "+rows.filter(r=>r.arm==="C").length+" 笔中，同路法有 "+
    (via.B??0)+" 笔指向 Redis。保留 HMGET，把同路 PING 换成直连 PING，全批改对 "+gain+" 笔，改错 "+loss+" 笔。";
}
function draw(stage){
  const pair=selectors.map(s=>byId.get(s.value));
  modes.forEach((id,i)=>$(id).setAttribute("aria-pressed",String(i===stage)));
  const body=$("pair").tBodies[0];body.replaceChildren();
  const fields=[["client","业务耗时","GetCart"],["wire","HMGET","经转发器"],["ping","同路 PING","经转发器"]];
  if(stage)fields.push(["direct","直连 PING","绕过转发器"]);
  const scale=Math.max(300,...pair.filter(r=>r.picks).flatMap(r=>fields.map(([k])=>50*Math.ceil(r[k]/50))));
  for(const [k,title,sub] of fields){
    const tr=line(body,title,sub,k==="direct"?"direct":"");
    for(const row of pair){
      const cell=tr.insertCell();
      if(!row.picks){cell.textContent="核验未过";continue}
      const v=row[k];cell.className="measure";
      cell.textContent=v<0.1?"< 0.1 ms":v.toFixed(1)+" ms";
      const bar=document.createElement("div");bar.className="bar";
      bar.style.setProperty("--line",100*(k==="client"?150:100)/scale+"%");
      const fill=document.createElement("div");
      fill.style.width=100*v/scale+"%";
      if(v>0)fill.style.minWidth="1px";
      bar.append(fill);cell.append(bar);
    }
  }
  for(const method of stage?["same","pair"]:["same"]){
    const tr=line(body,method==="same"?"同路法":"直连法","优先查",method==="pair"?"result main":"result");
    for(const row of pair){
      const cell=tr.insertCell(),pick=row.picks?.[method];
      cell.textContent=pick?advice[pick]:"未评";
      if(stage===2&&pick&&pick!=="?"){
        note(cell,pick===row.arm?"判断正确":"判断有误");
        if(pick!==row.arm)cell.className="error";
      }
    }
  }
  if(stage===2){
    const tr=line(body,"实际暂停","台架记录","actual");
    for(const row of pair){
      const cell=tr.insertCell();cell.textContent=truth[row.arm];note(cell,"记录 #"+row.seq);
    }
  }
  $("reason").textContent=stage
    ?"直连 PING 从同一采集端绕开转发器，仍访问同一个 Redis 实例。直连法只用业务耗时、HMGET 和直连 PING。"
    :"同路法看 HMGET 和同路 PING。若两条连接一起变慢，等待可能发生在哪一段？";
  $("keys").textContent="横条共用 0 至 "+scale+" ms 刻度，极短耗时用细线表示。竖线标出慢线，判断用未舍入的计时。";
  $("rule").textContent="业务耗时不足 150 ms 时不报慢。达到慢线后，各次往返满 100 ms 算慢。两项都快先查购物车，都慢先查 Redis。"+
    (stage?"直连法遇到 HMGET 慢、直连快时先查共享路径，反过来则暂缓。":"同路法遇到一快一慢时暂缓。");
  $("limit").hidden=stage===0;
  $("batch").hidden=stage!==2;$("summary").replaceChildren();$("change").textContent="";
  if(stage===2)summary();
}
function jump(){
  let [a,b,...rest]=location.hash.slice(1).split("/");
  if(rest.length||a===b||!byId.has(a)||!byId.has(b)){a="5";b="21"}
  selectors.forEach((s,i)=>s.dataset.before=s.value=i?b:a);
  draw(0);
}
for(const s of selectors)s.onchange=()=>{
  const other=selectors.find(v=>v!==s);
  if(other.value===s.value)other.value=s.dataset.before;
  location.hash=selectors.map(v=>v.value).join("/");
};
modes.forEach((id,i)=>$(id).onclick=()=>draw(i));
$("reset").onclick=()=>{location.hash="5/21";jump()};
addEventListener("hashchange",jump);
jump();
</script>
</html>
"""


if __name__ == "__main__":
    model.DOC.with_suffix(".html").write_text(render(), encoding="utf-8", newline="\n")
