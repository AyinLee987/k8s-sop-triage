"""Inspect two child spans of the same GET without publishing trace identifiers."""

from scripts import cart_coexist as model


def _status(r, threshold):
    value = model.judge(r, threshold)
    if value is None:
        return "unknown"
    if not value["eligible"]:
        return "outside"
    return "hit" if value["hit"] else "short"


def _page(rows):
    points = {}
    for r in sorted(rows, key=lambda x: (x["window"], x["seq"])):
        key = f"{r['window']}/{r['seq']}"
        keys = ("window", "seq", "cap", "outer_ns", "invalid")
        if not r["invalid"]:
            keys += ("parent_ns", "read", "recommend")
        points[key] = {k: r[k] for k in keys}
    caps = {
        cap: [r for r in rows if r["cap"] == cap]
        for cap in sorted({r["cap"] for r in rows})
    }
    levels = {
        n: {
            "status": {k: _status(r, n) for k, r in points.items()},
            "groups": {cap: model.summarize(group, n) for cap, group in caps.items()},
        }
        for n in model.LEVELS
    }
    return HTML.replace(
        "__DATA__", model.h.encode({"points": points, "levels": levels})
    )


def render() -> str:
    return _page(model.verified()["rows"])


HTML = """<!doctype html>
<html lang="zh-CN">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>同笔 GET 的两段等待 · R436</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:#f2f6f7;color:#19354a;font:15px/1.5 system-ui,"Microsoft YaHei",sans-serif}
main{max-width:860px;margin:auto;padding:24px 16px;font-variant-numeric:tabular-nums}
h1,h2,p{margin:0 0 10px}
h1{font-size:clamp(21px,4vw,29px);text-wrap:balance}h2{font-size:18px}
h1 span{display:inline-block}
p,small,footer{color:#496273}small,footer{display:block;font-size:.92em}
.bar{display:flex;flex-wrap:wrap;align-items:center;gap:7px;margin:12px 0}
button,select,a{font:inherit;cursor:pointer;border:1px solid #acc1ca;border-radius:6px;padding:5px 10px;
 background:white;color:#174862;text-decoration:none}
button[aria-pressed=true]{background:#173e54;color:white}
button:disabled{opacity:.6;cursor:default}
table{width:100%;table-layout:fixed;text-align:center;border-spacing:0;background:white}
th,td{padding:7px 4px;border-bottom:1px solid #dce6eb}th{background:#e3edf1;font-weight:500}
#list{display:grid;grid-template-columns:repeat(12,1fr);gap:6px;margin:10px 0}
a{text-align:center;padding:5px 0}
a[aria-current=true]{outline:2px solid #15293b;outline-offset:1px}
.hit{background:#09685d;color:white;border-color:#09685d}
.unknown{color:#863d11;background:#ffeedb;border-color:#f0bc8f}
.outside{color:#516679;background:#dae2e6}
section{background:white;border:1px solid #cfdfe5;border-radius:10px;padding:16px;margin:15px 0}
.axis{height:13px;background:#edf1f3;position:relative;margin:4px 0 10px}
.axis b{display:block;height:100%;position:absolute;background:#40617a}
#read b{background:#087568}#recommend b{background:#5262b2}
#chart p{margin:0}.ruler{display:flex;justify-content:space-between}
#unknown{padding:8px}
@media(max-width:550px){
 body{font-size:13px}main{padding:14px 9px}section{padding:12px 9px}h2{font-size:16px}
 th,td{padding:6px 1px;font-size:12px}th span{display:block}
 #list{grid-template-columns:repeat(6,1fr)}button,select{padding:6px}
}
</style>
<main>
<h1><span>推荐占过半，</span><span>购物车还等了多久？</span></h1>
<p>只看同一笔 GET /cart。推荐调用至少 180 ms 且严格超过前端处理时长的一半才入选。命中表示入选且 GetCart 达到下方阈值。</p>
<div class="bar" id="levels">GetCart 至少</div>
<table>
<thead><tr><th>CPU <span>上限</span></th><th>总笔数</th><th>命中 /<span>入选</span></th><th>未知</th><th>命中<span>上界</span></th><th>条件<span>上界</span></th></tr></thead>
<tbody id="groups"></tbody>
</table>
<small>按购物车 CPU 上限分组，m 表示毫核。命中上界把未知全算作命中。条件上界假设客户端总耗时覆盖前端处理，只计足以容纳两段的未知。两列均含已知命中。</small>
<div class="bar">
<label>窗口 <select id="window"></select></label>
<button id="first">首笔命中</button><span id="count"></span>
</div>
<div id="list" aria-label="按窗口内的顺序选择请求"></div>
<small>绿底命中，白底入选但 GetCart 较短，灰底未入选，橙底未知。黑框为当前请求。</small>
<section aria-live="polite">
<h2 id="title"></h2>
<p id="outer"></p>
<div id="chart">
<div id="parent"><p></p><div class="axis"><b></b></div></div>
<div id="read"><p></p><div class="axis"><b></b></div></div>
<div id="recommend"><p></p><div class="axis"><b></b></div></div>
<small class="ruler"><span>前端处理开始 · 0 ms</span><span id="end"></span></small>
<p id="detail"></p>
</div>
<div id="unknown" class="unknown" hidden>追踪时序冲突，整笔未知。仅保留客户端用时，不补画父段或子调用。</div>
</section>
<footer>复用第 377 轮另一个现场的追踪。计时只含本次 GET，不含之前的 POST。等待包含调度和传输，不能据此认定 CPU 限流、推算可节省时间或回填原工单。</footer>
</main>
<script type="application/json" id="data">__DATA__</script>
<script>
const $=id=>document.getElementById(id);
const {points,levels}=JSON.parse($("data").textContent),keys=Object.keys(points);
const label={hit:"命中",short:"入选，GetCart 未达阈值",outside:"推荐未满足入选条件",unknown:"未知"};
const ms=t=>t/1e6+" ms";
let level="25",current;
function gotoKey(k){location.hash=k}
for(const n of Object.keys(levels)){
  const b=document.createElement("button");b.textContent=n+" ms";b.value=n;
  b.onclick=()=>{level=n;draw()};$("levels").append(b);
}
for(const w of new Set(keys.map(k=>points[k].window))){
  const r=points[keys.find(k=>points[k].window===w)];
  $("window").add(new Option(w+" · "+r.cap+"m",w));
}
$("window").onchange=()=>gotoKey(keys.find(k=>points[k].window===+$("window").value));
function span(id,name,[a,b],parent){
  const elem=$(id),bar=elem.querySelector("b");
  elem.querySelector("p").textContent=name+"　"+ms(b-a)+(id==="parent"?"":"　（"+a/1e6+" – "+ms(b)+"）");
  bar.style.left=100*a/parent+"%";bar.style.width=100*(b-a)/parent+"%";
}
function draw(){
  const {groups,status}=levels[level],first=keys.find(k=>status[k]==="hit");
  const hash=location.hash.slice(1);
  current=Object.hasOwn(points,hash)?hash:current||first||keys[0];
  const r=points[current];
  $("first").disabled=!first;$("first").onclick=()=>gotoKey(first);
  for(const b of $("levels").children)b.setAttribute("aria-pressed",b.value===level);
  $("groups").replaceChildren();
  for(const [cap,g] of Object.entries(groups)){
    const tr=$("groups").insertRow();
    for(const text of [cap+"m",g.total,g.confirmed+"/"+g.qualified,g.unknown,g.possible,g.possible_with_clock_bound])tr.insertCell().textContent=text;
  }
  const hits=keys.filter(k=>status[k]==="hit");
  $("count").textContent=hits.length+" 笔命中，分布在 "+new Set(hits.map(k=>points[k].window)).size+" 窗";
  $("window").value=r.window;
  $("list").replaceChildren();
  for(const k of keys.filter(k=>points[k].window===r.window)){
    const a=document.createElement("a");
    a.href="#"+k;a.textContent=points[k].seq;a.className=status[k];
    a.title="第 "+a.textContent+" 笔 · "+label[status[k]];
    a.setAttribute("aria-current",k===current);$("list").append(a);
  }
  $("title").textContent="第 "+r.window+" 窗 · 第 "+r.seq+" 笔 · "+label[status[current]];
  $("outer").textContent="客户端 GET 共 "+ms(r.outer_ns)+"，单独计时。";
  $("chart").hidden=r.invalid;$("unknown").hidden=!r.invalid;
  if(r.invalid)return;
  const p=r.parent_ns,d=r.recommend[1]-r.recommend[0],rest=p-(r.read[1]-r.read[0]);
  span("parent","前端父段",[0,p],p);
  span("read","GetCart",r.read,p);
  span("recommend","推荐",r.recommend,p);
  $("end").textContent=ms(p);
  $("detail").textContent="推荐占前端父段约 "+(100*d/p).toFixed(2)+"%，"+(2*d>p?"超过":"未超过")+"一半。仅做算术扣减，去掉 GetCart 后余 "+ms(rest)+"，"+(rest<180e6?"低于":"仍达")+" 180 ms。";
}
addEventListener("hashchange",draw);
draw();
</script>
</html>
"""
