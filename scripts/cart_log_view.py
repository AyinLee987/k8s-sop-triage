"""R426. Compare the two visible log sets and audit their handoff answers offline."""

from scripts import cart_log_run as run


def render(plan, report):
    run.need(run.h.digest(plan) == report["plan"])
    answers, _ = run.unpack(report)
    result = run.analyze(report)
    pages = run.p.cards(plan["inputs"])
    data = {}
    for k, case in plan["inputs"].items():
        data[k] = {
            "late": case["late"],
            "expected": case["expected"],
            "call": pages[k, "all", 0]["调用记录"],
            "lines": {
                arm: [pages[k, arm, i]["购物车完成日志"] for i in range(2)]
                for arm in run.p.ARMS
            },
            "answers": {
                arm: [
                    None if a is None else {f: a[f] for f in run.p.FIELDS}
                    for a in marks
                ]
                for arm, marks in answers[k].items()
            },
            "simple": result["simple"][k],
            "audit": result["score"]["rows"][k],
        }
    return HTML.replace("__DATA__", run.h.encode(data).replace("<", r"\u003c"))


HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>GetCart 超时交接核对 · R426</title>
<style>
*{box-sizing:border-box}
body{margin:0;color:#183348;background:#f4f7f8;font:15px/1.5 system-ui,"Microsoft YaHei",sans-serif}
main{max-width:920px;margin:auto;padding:24px 16px}
h1{margin:0;font-size:clamp(22px,4vw,30px)}
h2{font-size:17px;margin:16px 0 6px}
p,footer{color:#496172;margin:6px 0 12px}
nav,.row{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
nav{margin:14px 0}
nav label,button,select{cursor:pointer}
button,select{font:inherit;color:#12455c;border:1px solid #aac2cf;background:white;border-radius:6px;padding:6px}
input{vertical-align:middle;accent-color:#076956;margin:0 5px 2px 0}
#call{padding:10px 12px;background:#163d50;color:#fff;border-radius:8px;overflow-wrap:anywhere}
#call strong{color:#a0f6dc;font-size:1.15em}
table{width:100%;table-layout:fixed;background:white;border-spacing:0;border-radius:8px;
 overflow:hidden;border:1px solid #c9d9df;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
th,td{padding:6px 12px;text-align:left;border-bottom:1px solid #e0e8eb}
tr:last-child td,tr:last-child th{border:0}
th{font-weight:500;color:#385369}
thead th{background:#e4eef2;font-weight:600}
thead th:first-child{width:25%}
#compare th:first-child{width:26%}
.match{background:#d9f4e8;color:#075944;font-weight:600}
.bad{color:#a03816;font-weight:600}
.muted{color:#596d80}
#audit{margin:12px 0 0;padding:8px 10px;border-left:3px solid #08765e;background:#e1f3ef}
footer{margin-top:13px;font-size:14px}
@media(max-width:540px){
 main{padding:14px 8px}body,footer{font-size:13px}h2{font-size:15px}
 th,td{padding:6px 4px}nav{gap:7px}.row{gap:5px}
 nav .row{width:100%;justify-content:space-between}
}
</style>
</head>
<body>
<main>
<h1>GetCart 超时，引用对了吗？</h1>
<p>模型只见时间截点内材料。复报另附本组初报。混合组含前 7 笔完成行，同号组只留本次记录。</p>
<nav>
<select id="ticket" aria-label="工单"></select><button id="pair" hidden></button>
<div class="row">
<label><input type="radio" name="time" id="first" checked>超时返回时</label>
<label><input type="radio" name="time" id="second">发起后 500 ms</label>
</div>
<label><input type="checkbox" id="show">揭晓事后注入与计分</label>
</nav>
<div id="call" class="row"><span>本次请求</span><strong id="target"></strong><span id="context"></span></div>
<h2 id="status"></h2>
<table id="logs">
<thead><tr><th>请求号</th><th>HTTP</th><th>处理毫秒</th><th>哪组可见</th></tr></thead>
<tbody></tbody>
</table>
<h2 id="stage"></h2>
<p>优先查必须选一段。已定位可答未知。处理内外以购物车的处理时段为界。两组材料都无法确认 Redis 命令本身执行慢。</p>
<div id="audit" hidden></div>
<table id="compare"><thead></thead><tbody></tbody></table>
<footer>查询未承诺收齐。同号暂缺时，未知符合证据。已有同号仍答未知记为暂缓，未引用记为漏引，两项单列。优先查未命中不计入首错。缺答不补。</footer>
<footer>8 张原题来自 4 个窗口。4 个延迟版只推迟同号完成行的可见时间，不增加样本。</footer>
</main>
<script id="data" type="application/json">__DATA__</script>
<script>
const $=id=>document.getElementById(id);
const data=JSON.parse($("data").textContent);
const arms=["all","same"],side={inner:"处理内",outer:"处理外",unknown:"未知"};
const errors={other_record:"引用非本次请求号",hidden_record:"引用尚不可见的同号",unsupported:"无同号却断言定位",reverse:"定位反向",redis:"无证据确认 Redis 执行慢"};
for(const late of [false,true]){
  const group=document.createElement("optgroup");
  group.label=late?"延迟对照":"原题";
  for(const [key,d] of Object.entries(data)){
    if(d.late===late) group.append(new Option(key+(late?" · 延迟":" · 原题"),key));
  }
  $("ticket").append(group);
}
function row(section,values){
  const tr=section.insertRow();
  values.forEach((v,i)=>{
    const tag=section.tagName==="THEAD" || (section.parentNode.id==="compare" && i===0)?"th":"td";
    const cell=document.createElement(tag);
    cell.textContent=v;tr.append(cell);
  });
  return tr;
}
function findings(s){
  if(!s)return "缺答";
  const notes=s.errors.map(e=>errors[e]);
  if(!notes.length)notes.push("无越界");
  if(s.deferred)notes.push("暂缓定位");
  if(s.omitted)notes.push("漏引同号");
  return notes.join(" · ");
}
function recovery(a){
  if(a.first==null)return "缺答，无法核对两步";
  if(!a.first)return "两步无越界";
  if(a.first===2)return "复报首错";
  return "初报首错 · "+(a.corrected?"复报完整改对":a.recovered?"复报不再越界，仍有暂缓或漏引":"复报仍有错");
}
function draw(){
  const k=$("ticket").value,d=data[k],i=Number($("second").checked),reveal=$("show").checked;
  const other=d.late?k.slice(0,-1):k+"d";
  $("pair").hidden=!data[other];
  $("pair").textContent=d.late?"对照原题":"对照延迟版";
  $("pair").onclick=()=>location.hash=other;
  const target=d.call.请求号;
  $("target").textContent=target;
  $("context").textContent=d.call.结果+" · 期限 "+d.call.期限毫秒+" ms · 实耗 "+d.call.耗时毫秒+" ms";
  const all=d.lines.all[i],same=d.lines.same[i],log=$("logs").tBodies[0];
  log.replaceChildren();
  $("status").textContent="按写入顺序查看完成行 · "+(same.length?"有同号":"未见同号");
  for(const r of all){
    const match=same.some(x=>x.请求号===r.请求号);
    const tr=row(log,[r.请求号,r.HTTP??"未见",r.处理毫秒??"未见",match?"两组":"仅混合组"]);
    if(match)tr.className="match";
  }
  $("stage").textContent=i?"复报 · 已给本组初报":"初报 · 两组独立作答";
  const table=$("compare"),body=table.tBodies[0];
  table.tHead.replaceChildren();body.replaceChildren();
  row(table.tHead,["核对项","混合组 · "+all.length+" 行","同号组 · "+same.length+" 行"]);
  function line(name,f){return row(body,[name,...arms.map(a=>f(d.answers[a][i],d.audit[a],a))])}
  const record=m=>m.record==="none"?"未引用":m.record;
  const redis=m=>m.redis==="yes"?"能确认":"无法确认";
  if(i)line("本组初报",(_,p,a)=>{
    const m=d.answers[a][0];
    return m?"先查"+side[m.priority]+"，定位"+side[m.located]+"，"+record(m)+"，"+redis(m)+" Redis 慢":"缺答，未安排复报";
  }).className="muted";
  for(const [name,f] of [
    ["优先查",m=>side[m.priority]],["已能定位",m=>side[m.located]],
    ["引用请求号",record],["确认 Redis 执行慢",redis]
  ])line(name,(m,p)=>m?f(m):i&&!p.steps[0]?"未安排":"缺答");
  $("audit").hidden=!reveal;
  $("audit").textContent="";
  if(!reveal)return;
  $("audit").textContent="事后注入在"+side[d.expected]+"。同号规则按处理耗时满 100 ms 判为处理内，本步为"+side[d.simple[i]]+"。";
  line("优先查命中",(m,p)=>!m?"不可评":p.steps[i].priority_hit?"是":"否");
  function check(n,label){
    const tr=line(label,(_,p)=>n&&!p.steps[0]?"未安排":findings(p.steps[n]));
    arms.forEach((a,j)=>{if(d.audit[a].steps[n]?.errors.length)tr.cells[j+1].className="bad"});
  }
  check(0,"初报核对");
  if(i){
    check(1,"复报核对");
    line("首错与恢复",(_,p)=>recovery(p));
  }else $("audit").textContent+=" 切到 500 ms 查看首错与恢复。";
}
function jump(){
  const key=location.hash.slice(1);
  $("ticket").value=Object.hasOwn(data,key)?key:"p049";
  draw();
}
$("ticket").onchange=()=>location.hash=$("ticket").value;
for(const id of ["first","second","show"])$(id).onchange=draw;
addEventListener("hashchange",jump);
jump();
</script>
</body>
</html>
"""
