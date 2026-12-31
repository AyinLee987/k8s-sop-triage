"""R428. Render the audited GetCart overlap bounds as a standalone page."""

from scripts import cart_overlap as model


def render() -> str:
    times = model.verified()["times"]
    rows = {r["seq"]: r for r in model.source.verified()["rows"]}
    cases = {}
    for v in times:
        r = rows[v["seq"]]
        cases[v["seq"]] = {
            "client": round(r["client_ms"] * model.MS),
            "server": round(r["server_ms"] * model.MS),
            "finish": round(r["logged_ms"] * model.MS),
            "start": v["start_ns"],
            "bounds": {
                m: {e: model.interval(r, v, m, e) for e in model.EPS}
                for m in model.MODES
            },
        }
    data = {"cases": cases, "tol": model.TOL, "eps": model.EPS}
    return HTML.replace("__DATA__", model.h.encode(data))


HTML = """<!doctype html>
<html lang="zh-CN">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>GetCart 等待重叠 · R428</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:#f3f7f7;color:#173849;font:15px/1.55 system-ui,"Microsoft YaHei",sans-serif}
main{max-width:800px;margin:auto;padding:28px 16px;font-variant-numeric:tabular-nums}
h1,h2,p{margin:0 0 10px}
h1{font-size:clamp(21px,4vw,28px);text-wrap:balance}h2{font-size:19px}
p,footer{color:#456274}
nav,.group,.scale{display:flex;gap:6px;align-items:center;flex-wrap:wrap}
nav,.group{margin:10px 0}
button,select,a{font:inherit;cursor:pointer;border:1px solid #aec2c8;border-radius:6px;
 background:white;color:#135876;text-decoration:none;padding:5px 12px}
button[aria-pressed=true],a[aria-current=true]{background:#16455a;color:white;border-color:#16455a}
.group span{min-width:8em}
section{margin:16px 0;padding:18px;background:white;border:1px solid #ccdcdf;border-radius:12px}
.pair{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-bottom:12px}
.pair b{display:block;font-size:1.18em}
.track{height:26px;position:relative;background:#e1e9eb;margin-top:10px}
.track::after{content:"";position:absolute;left:50%;top:-3px;bottom:-3px;border-left:2px solid #243f50}
.track div{height:100%}
#high{background:repeating-linear-gradient(120deg,#9ad8cd 0 5px,#d9f2ed 5px 9px)}
#low{background:#08705f;position:absolute;top:0;left:0}
.scale{justify-content:space-between;color:#486174;font-size:.9em;margin:4px 0 10px}
#basis{border-top:1px solid #dce7eb;padding-top:10px;margin-bottom:0}
#summary{font-weight:600;margin-bottom:8px}
@media(max-width:560px){
 body{font-size:13px}main{padding:14px 9px}section{padding:12px 9px}
 button,select,a{padding:6px 8px}.group span{width:100%}.group button{flex:auto}
 h2{font-size:16px}.pair b{font-size:1.08em}
}
</style>
<main>
<h1>超时前，有多少等待与购物车处理重叠？</h1>
<nav><label>请求 <select id="pick"></select></label> 快看
<a href="#49">#49</a><a href="#65">#65</a><a href="#17">#17</a></nav>
<div class="group" id="mode"><span>采用的证据</span></div>
<div class="group" id="eps"><span>写入时间误差上限</span></div>
<section aria-live="polite">
<div class="pair"><div>调用方等到超时<b id="client"></b></div><div>购物车总处理时长<b id="server"></b></div></div>
<h2 id="decision"></h2>
<div id="range">
<div class="track" aria-hidden="true"><div id="high"></div><div id="low"></div></div>
<div class="scale"><span>0%</span><span>50%</span><span>100%</span></div>
<div class="pair"><div>至少重叠<b id="min"></b><span id="minPct"></span></div>
<div>至多重叠<b id="max"></b><span id="maxPct"></span></div></div>
<p>整条代表调用方的等待。实色到占比下界，斜纹延伸至上界。色块只比较占比，不表示实际发生的先后。</p>
</div>
<p id="basis"></p>
</section>
<div id="summary"></div>
<footer>
<p id="explain"></p>
处理可能持续到超时后，也可能包含等缓存的时间。重叠不能证明执行慢或确定根因。写入时间误差未经独立校准，结论取决于所选假设。
</footer>
</main>
<script id="data" type="application/json">__DATA__</script>
<script>
const $=id=>document.getElementById(id);
const {cases,tol,eps}=JSON.parse($("data").textContent);
const modes={duration:"仅时长",finish:"加完成行",start:"加开始行",both:"加两行"};
const names={inner:"重叠超过一半",outer:"重叠不足一半",unknown:"未知 · 上下界包含一半",conflict:"时间假设矛盾，无法估计"};
const ms=n=>n/1e6+" ms", pct=n=>n/1e4+"%";
let mode="finish",error=25;
function controls(id,entries,apply){
  for(const [k,text] of entries){
    const b=document.createElement("button");
    b.value=k;b.textContent=text;
    b.onclick=()=>{apply(k);draw()};
    $(id).append(b);
  }
}
controls("mode",Object.entries(modes),k=>mode=k);
controls("eps",eps.map(e=>[e,e+" ms"]),e=>error=e);
for(const key in cases)$("pick").add(new Option("#"+key,key));
$("pick").onchange=()=>location.hash=$("pick").value;
function draw(){
  const id=location.hash.slice(1),key=Object.hasOwn(cases,id)?id:"49";
  $("pick").value=key;
  for(const a of document.links)a.setAttribute("aria-current",a.hash==="#"+key);
  for(const b of document.querySelectorAll("button"))b.setAttribute("aria-pressed",b.value===mode||b.value===String(error));
  const r=cases[key],v=r.bounds[mode][error];
  for(const k of ["client","server"])$(k).textContent=ms(r[k]);
  $("decision").textContent=names[v.decision];
  $("range").hidden=!v.ns;
  if(v.ns){
    for(const [i,label] of ["min","max"].entries()){
      $(label).textContent=ms(v.ns[i]);
      $(label+"Pct").textContent=pct(v.ppm[i]);
    }
    $("low").style.width=pct(v.ppm[0]);$("high").style.width=pct(v.ppm[1]);
  }
  const notes=[],caps=[];
  if(mode==="finish"||mode==="both"){
    notes.push("完成行在发起后 "+ms(r.finish)+" 写入");
    caps.push(r.finish+error*1e6-(r.server-tol));
  }
  if(mode==="start"||mode==="both"){
    notes.push("开始行在发起后 "+ms(r.start)+" 写入");
    caps.push(r.start+error*1e6);
  }
  $("basis").textContent=!notes.length?"只用两段时长，无法限定最晚何时开始处理。写入时间误差不影响本档。":
    notes.join("，")+"。"+(v.ns?"按所选误差，处理最迟在发起后 "+ms(Math.min(...caps))+" 开始。":"");
  const total={inner:0,outer:0,unknown:0,conflict:0};
  for(const c of Object.values(cases))total[c.bounds[mode][error].decision]++;
  $("summary").textContent=Object.keys(cases).length+" 笔 · 过半 "+total.inner+" · 不足一半 "+total.outer+" · 未知 "+total.unknown+" · 矛盾 "+total.conflict;
}
$("explain").textContent="两段时长各留 ±"+ms(tol)+"，重叠上界可能略大于实测等待。时长与占比分别取界。假设处理不早于发起，事件不晚于对应写入时间加误差上限。";
addEventListener("hashchange",draw);
draw();
</script>
</html>
"""
