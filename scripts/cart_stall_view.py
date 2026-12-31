"""R439. A standalone comparison of GetCart, Redis command and round-trip times."""

from scripts import cart_stall_result as model


def render() -> str:
    study = model.verified()["formal"]
    rows = []
    for r in study["rows"]:
        ok = r["seq"] not in study["issues"]
        item = {
            k: r[k]
            for k in (
                "seq",
                "arm",
                "client_ms",
                "server_ms",
                "control_ms",
                "round_ms",
                "ping_ms",
                "redis_us",
            )
        }
        item["picks"] = model.answers(r) if ok else None
        rows.append(item)
    data = {"rows": rows, "counts": study["counts"]}
    return HTML.replace("__DATA__", model.h.encode(data))


HTML = """<!doctype html>
<html lang="zh-CN">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>GetCart 与 Redis 计时对照 · R439</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:#f1f5f6;color:#122f40;font:15px/1.55 system-ui,"Microsoft YaHei",sans-serif}
main{max-width:870px;margin:auto;padding:24px 18px;font-variant-numeric:tabular-nums}
h1,h2,p{margin:0 0 8px}h1{font-size:clamp(21px,4vw,29px);text-wrap:balance}h2{font-size:18px}
p,footer,small{color:#486172}small,footer{display:block;font-size:.91em}
nav{display:flex;flex-wrap:wrap;align-items:center;gap:9px 18px;margin:12px 0}
button,select{font:inherit;font-weight:600;cursor:pointer;color:#12405b;background:#fff;
 border:1px solid #a4bac6;padding:5px 12px;border-radius:6px}
button:hover,select:hover{border-color:#175674}
select{min-width:84px}label{cursor:pointer}input{accent-color:#086e61;margin:0 5px 3px 0;vertical-align:middle}
section{background:white;border:1px solid #c8d9df;overflow:hidden;border-radius:12px;margin:10px 0}
table{width:100%;table-layout:fixed;border-spacing:0;overflow-wrap:anywhere}
td,th{vertical-align:middle;text-align:left;border-bottom:1px solid #dfe8eb;padding:9px 14px}
th{font-weight:500}thead th{font-weight:600;background:#e5eef1}
td+td,th+th{border-left:1px solid #dfe8eb}
#pair th:first-child{width:28%}
#pair td{--ink:#206399;color:var(--ink)}
#pair td+td{--ink:#067262}
strong{font-size:1.18em}
.track{height:9px;background:#e9eff1;border-radius:3px;margin-top:5px;overflow:hidden}
.track div{background:var(--ink);height:100%}
#pair .focus{background:#eff9f7}
#pair .actual{background:#fff3df}
#pair .miss{color:#963616}
#difference{margin:0;padding:10px 14px;color:#143e55;background:#f7fafb;font-weight:600;text-wrap:balance}
#answer{margin-left:auto;font-weight:600;color:#155345}
#rules{border-top:1px solid #cadade;margin-top:14px;padding-top:13px}
#rules table{background:#fff}
footer{margin-top:10px}
@media(max-width:540px){
 main{padding:12px 9px}body{font-size:13px}td,th{padding:8px 6px}
 strong{font-size:1.07em}small,footer{font-size:12px}nav{gap:7px 12px}
 select{padding:5px 4px;min-width:0;width:100%}button{padding:5px 7px}
 #pair th:first-child{width:32%}#difference{padding:8px}
}
</style>
<main>
<h1>GetCart 变慢，<span style="display:inline-block">Redis 命令执行了多久？</span></h1>
<p>从同一套购物车和 Redis 的 <span id="n"></span> 次请求中选两笔。SLOWLOG 只记录命令执行，不含执行前的排队和回包等待。</p>
<nav>
<label><input type="checkbox" id="extra" checked>查看两种往返</label>
<label><input type="checkbox" id="raw">查看扣除前用时</label>
<button id="reset">恢复 #5 / #13</button>
<label id="answer"><input type="checkbox" id="show">揭晓干预与判定</label>
</nav>
<section aria-live="polite">
<table id="pair">
<thead><tr><th>请求编号</th>
<th><select id="left" aria-label="左侧请求"></select></th>
<th><select id="right" aria-label="右侧请求"></select></th></tr></thead>
<tbody></tbody>
</table>
<p id="difference"></p>
</section>
<small id="scale"></small>
<p>代理扣住 HMGET 末段约 300 ms。客户端和购物车各自的原始耗时都包含这段控制等待，校正时各减一次实测值。校正值只供本实验比较。</p>
<p id="timing">代理从转发 HMGET 计到收到完整回复，同时用另一条连接发送 PING。两段往返与业务等待重叠，不能相加。</p>
<div id="rules" hidden>
<h2>哪种读数能区分停顿位置？</h2>
<p>校正后的客户端用时低于 150 ms，规则不报慢。达到 150 ms 后，各读数满 100 ms 提示 Redis，否则提示购物车。两种往返指向不同时，一致规则保留待查。</p>
<small>下表按实际干预分组，每格为判对笔数 / 该组笔数。</small>
<table><thead><tr><th>依据</th><th>无暂停</th><th>购物车暂停</th><th>Redis 暂停</th></tr></thead><tbody id="summary"></tbody></table>
</div>
<footer>本轮只在隔离副本上暂停进程，未注入慢命令或网络故障。两条连接共享 Redis 进程，往返变长也可能有其他原因。这里只核对这次实验。</footer>
</main>
<script id="data" type="application/json">__DATA__</script>
<script>
const $=id=>document.getElementById(id);
const {rows,counts}=JSON.parse($("data").textContent);
const index=new Map(rows.map(r=>[String(r.seq),r]));
const methods={execution:"SLOWLOG",round_trip:"HMGET 往返",ping:"PING 往返",agreement:"两者一致"};
const label={H:"无暂停",A:"购物车",B:"Redis","?":"待查"};
const ms=t=>t.toFixed(3)+" ms";
const left=$("left"),right=$("right");
$("n").textContent=rows.length;
for(const r of rows)for(const s of [left,right])s.add(new Option("#"+r.seq,r.seq));
function draw(){
  const pair=[index.get(left.value),index.get(right.value)];
  const raw=$("raw").checked,extra=$("extra").checked,show=$("show").checked;
  const body=$("pair").tBodies[0];body.replaceChildren();
  const duration=(r,key)=>r[key]-(raw?0:r.control_ms);
  const longest=Math.max(...pair.filter(r=>r.picks).flatMap(r=>[
    duration(r,"client_ms"),duration(r,"server_ms"),...(extra?[r.round_ms,r.ping_ms]:[])
  ]));
  const scale=Math.max(10,Math.ceil(longest/50)*50);
  function line(name,sub,fill,cls=""){
    const tr=body.insertRow();tr.className=cls;
    const th=document.createElement("th");th.textContent=name;tr.append(th);
    if(sub)th.append(note(sub));
    for(const r of pair){
      const cell=tr.insertCell();
      if(!r.picks)cell.textContent="核验未过";
      else fill(cell,r);
    }
  }
  function note(text){const n=document.createElement("small");n.textContent=text;return n}
  function bar(td,t){
    const value=document.createElement("strong");value.textContent=ms(t);
    const track=document.createElement("div");track.className="track";
    const fill=document.createElement("div");fill.style.width=100*t/scale+"%";
    track.append(fill);td.append(value,track);
  }
  const mode=raw?"扣除前":"已扣控制等待";
  line("客户端耗时",mode,(td,r)=>bar(td,duration(r,"client_ms")));
  line("购物车处理",mode,(td,r)=>bar(td,duration(r,"server_ms")));
  line("控制等待","实测",(td,r)=>td.textContent=ms(r.control_ms));
  line("SLOWLOG","HMGET 执行",(td,r)=>{
    const value=document.createElement("strong");value.textContent=r.redis_us+" μs";
    td.append(value,note("= "+ms(r.redis_us/1000)));
  });
  if(extra){
    line("HMGET 往返","业务连接",(td,r)=>bar(td,r.round_ms),"focus");
    line("PING 往返","独立连接",(td,r)=>bar(td,r.ping_ms));
  }
  const [a,b]=pair;
  $("difference").textContent=!a.picks||!b.picks?"存在未通过核验的请求，不比较时长。":
    "命令执行相差 "+Math.abs(a.redis_us-b.redis_us)+" μs"+(extra?"，HMGET 往返相差 "+ms(Math.abs(a.round_ms-b.round_ms)):"")+"。";
  $("scale").textContent="各条共用刻度，0 至 "+scale+" ms。1 毫秒（ms）= 1,000 微秒（μs）。";
  $("timing").hidden=!extra;
  $("rules").hidden=!show;
  $("summary").replaceChildren();
  if(!show)return;
  line("实际干预","",(td,r)=>td.textContent=r.arm==="H"?"无暂停":"暂停"+label[r.arm],"actual");
  for(const [key,name] of Object.entries(methods)){
    if(!extra&&key!=="execution")continue;
    line(name,"规则判断",(td,r)=>{
      const pick=r.picks[key];
      td.textContent=pick==="H"?"未报慢":label[pick];
      if(pick!==r.arm){td.className="miss";td.append(note(pick==="?"?"未定":"未命中"))}
    });
    const tr=$("summary").insertRow();tr.insertCell().textContent=name;
    for(const arm of "HAB"){
      const c=counts[key][arm];
      tr.insertCell().textContent=(c[arm]??0)+" / "+Object.values(c).reduce((a,b)=>a+b,0);
    }
  }
}
function jump(){
  let [a,b,...other]=location.hash.slice(1).split("/");
  if(other.length||!index.has(a)||!index.has(b)||a===b){a="5";b="13"}
  left.dataset.before=left.value=a;right.dataset.before=right.value=b;
  $("show").checked=false;draw();
}
for(const s of [left,right])s.onchange=()=>{
  if(left.value===right.value)(s===left?right:left).value=s.dataset.before;
  location.hash=left.value+"/"+right.value;
};
for(const id of ["extra","raw","show"])$(id).onchange=draw;
$("reset").onclick=()=>{
  $("extra").checked=true;$("raw").checked=false;
  location.hash="5/13";jump();
};
addEventListener("hashchange",jump);
jump();
</script>
</html>
"""


if __name__ == "__main__":
    model.DOC.with_suffix(".html").write_text(render(), encoding="utf-8", newline="\n")
