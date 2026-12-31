"""R447. Same-clock waits within one call, separate comparisons across calls."""

from scripts import stall_concurrent as model


def render() -> str:
    d = model.verified()["formal"]
    model.need(d["quality"])
    blocks = []
    for i, effect in enumerate(d["effects"]):
        groups = {}
        for row in d["rows"][21 * i : 21 * (i + 1)]:
            groups.setdefault(row["arm"], []).append(
                {
                    key: row[key]
                    for key in (
                        "seq",
                        "client_ms",
                        "control_ms",
                        "round_ms",
                        "lag_ns",
                        "health_ns",
                        "serving",
                    )
                }
            )
        blocks.append({"groups": groups, **effect})
    data = {"blocks": blocks, "counts": d["counts"]}
    return HTML.replace("__DATA__", model.h.encode(data))


HTML = """<!doctype html>
<html lang="zh-CN">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>购物车与 Redis 同时停顿 · R447</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:#f2f6f7;color:#163746;font:15px/1.55 system-ui,"Microsoft YaHei",sans-serif}
main{max-width:920px;padding:22px 16px;margin:auto;font-variant-numeric:tabular-nums}
h1,h2,p{margin:0 0 7px}h1{font-size:clamp(21px,4vw,28px);text-wrap:balance}h2{font-size:18px;margin-top:18px}
p,small,footer{color:#475f6d}small,footer{font-size:.91em;display:block}
nav,.switch{display:flex;flex-wrap:wrap;align-items:center;gap:9px}
nav{margin:13px 0}.switch{margin-right:auto;gap:5px}
button,select{cursor:pointer;color:inherit;font:inherit;font-weight:600;border:1px solid #a8bec7;background:white;padding:6px 11px;border-radius:6px}
button[aria-pressed=true]{background:#174f5e;border-color:#174f5e;color:white}
button:hover,select:hover{border-color:#167469}
:focus-visible{outline:3px solid #3592b2;outline-offset:2px}
label,summary{cursor:pointer}input{accent-color:#156257;vertical-align:middle;margin:0 4px 2px 0}
#lead{font-size:1.04em;background:#e0efed;color:#164d49;padding:10px 14px;margin:0}
#lead b,.switch span{white-space:nowrap}
section{background:#fff;border-radius:11px;border:1px solid #c6d9df;overflow:hidden;margin:9px 0}
.case{display:grid;grid-template-columns:18% 1fr 14% 13%;align-items:center;gap:10px;padding:12px 16px;border-top:1px solid #d5e3e7}
.case b{font-size:1.05em}.case .value{font-weight:650;font-size:1.12em;white-space:nowrap}
.case .metric{text-align:right}.metric small{margin-bottom:3px}
.waits{display:grid;grid-template-columns:63px 1fr 80px;gap:6px;align-items:center;font-size:.94em}
.duration{text-align:right}.blue{color:#225f97}.amber{color:#9a470f}
.track{height:12px;position:relative;background:#ebeff1;border-radius:3px}
.track::after{content:"";height:16px;position:absolute;left:50%;top:-2px;border-left:1px solid #9db1bb}
.bar{position:absolute;height:100%;background:currentColor;border-radius:2px;z-index:1}
.extra{grid-column:1/-1;font-size:.9em;color:#45606e}
.extra strong{color:#294b5a;font-weight:650}.extra span{white-space:nowrap}
#note{margin:5px 0}details{margin:12px 0}summary{color:#155f71;font-weight:600}
table{border-spacing:0;width:100%;table-layout:fixed;text-align:right}
th,td{padding:7px 12px;border-bottom:1px solid #dce7eb}
thead{background:#e7eff2}tbody tr:last-child>*{border-bottom:none}
details th:first-child{width:10%}
th:first-child{text-align:left}tbody th{font-weight:500}tbody td{white-space:nowrap}
#median tr.active{background:#e4f2ee}#median td:nth-last-child(-n+2){font-weight:650}
#median th:first-child{width:10%}
footer{padding-top:10px;border-top:1px solid #cadade;margin-top:14px}
@media(max-width:730px){
 .case{grid-template-columns:1.2fr 1fr .9fr;gap:9px}
 .waits{grid-column:1/-1;grid-row:2}
 .switch{flex-basis:100%}
 .switch button{flex:1}
 th,td{padding:7px 4px}
}
@media(max-width:510px){
 body{font-size:13px}main{padding:13px 8px}.case{padding:10px;gap:7px 4px}
 h2{font-size:16px}nav{justify-content:space-between;gap:7px 4px}button,select{padding:6px 4px}
 .case .value{font-size:1.03em}.waits{grid-template-columns:52px 1fr 65px;gap:5px}
 #lead{padding:9px}small,footer,.extra{font-size:12px}
 table{font-size:12px}th,td{padding:7px 2px}th:first-child{padding-left:4px}
 #median th:first-child{width:11%}#median th:nth-child(2){width:14%}
}
</style>
<main>
<h1>读缓存慢时，购物车也停过吗？</h1>
<p>隔离台架将购物车与 Redis 同时暂停，另设两组只停一端。每行是不同的 GetCart 请求。Health 通过独立连接检查购物车。</p>
<nav>
<div class="switch">
<button id="D">D · 购物车短停，<span>Redis 长停</span></button>
<button id="E">E · 购物车长停，<span>Redis 短停</span></button>
</div>
<select id="block" aria-label="选择区块"></select>
<select id="rep" aria-label="选择每组内的请求"></select>
<label><input type="checkbox" id="healthy">加看无暂停</label>
</nav>
<section>
<p id="lead" aria-live="polite"></p>
<div id="calls"></div>
</section>
<small id="note"></small>
<small>每行以本笔 HMGET 转发为起点。两条横条使用采集端的同一时钟，重叠部分不能相加。校正耗时已扣除人工等待。SERVING 是最终回复的状态。</small>
<details>
<summary>核对控制扣留和两段的起止时刻</summary>
<p>校正耗时等于客户端原始耗时减去本笔代理人工扣留。残差再减去 HMGET 往返，不能直接当作购物车的处理时间。表中单位为毫秒，差值用原始精度计算。</p>
<section><table>
<thead><tr><th>记录</th><th>原始<br>耗时</th><th>人工<br>扣留</th><th>HMGET<br>回包</th><th>Health<br>发出</th><th>Health<br>返回</th></tr></thead>
<tbody id="raw"></tbody>
</table></section>
<small>后三列以各笔 HMGET 转发为 0。HMGET 计到代理收到完整回包，Health 从代理写出完整请求计到调用端收到回复。写入缓冲区不保证已送达。</small>
</details>
<p id="rates"></p>
<h2>双停和单停的校正耗时相差多少？</h2>
<p>每组取三笔校正耗时的中位数，单位为毫秒。右两列用双停组减去各单停组，先算差值再四舍五入。</p>
<section><table>
<thead id="head"></thead>
<tbody id="median"></tbody>
</table></section>
<footer>
<p>短停和长停指宿主收到写完通知后，计划分别等 240 和 520 ms 再发解除命令。宿主和采集端使用不同的时钟，图中没有推算进程实际暂停的边界。</p>
<p>各组取自不同请求，区块内的差值只描述本次台架观测。多处停顿可能同时存在，不能用这组差值确定其中一处单独增加了多少等待。</p>
</footer>
</main>
<script id="data" type="application/json">__DATA__</script>
<script>
const $=id=>document.getElementById(id);
const {blocks,counts}=JSON.parse($("data").textContent);
const names={D:"双停",E:"双停",A:"购物车短停",a:"购物车长停",B:"Redis 短停",b:"Redis 长停",H:"无暂停"};
const target={D:"双停",E:"双停",A:"购物车",a:"购物车",B:"Redis",b:"Redis"};
const sets={D:["D","b","A"],E:["E","a","B"]};
const ms=n=>n.toFixed(1)+" ms";
const signed=n=>(n>0?"+":"")+n.toFixed(1);
const all=blocks.flatMap(b=>Object.values(b.groups).flat());
const scale=100*Math.ceil(Math.max(...all.map(r=>Math.max(r.round_ms,(r.lag_ns+r.health_ns)/1e6)))/100);
let group;
blocks.forEach((_,i)=>$("block").add(new Option("区块 "+(i+1),i+1)));
for(let j=1;j<=3;j++)$("rep").add(new Option("每组第 "+j+" 笔",j));
$("note").textContent="横条范围 0 至 "+scale+" ms，中线在 "+scale/2+" ms。极短时段用细线表示。";
function comparison(){
  const keys=sets[group];
  $("head").innerHTML="<tr><th>区块</th>"+keys.map(k=>"<th>"+k+"<small>"+target[k]+"</small></th>").join("")+
    keys.slice(1).map(k=>"<th>"+group+" − "+k+"</th>").join("")+"</tr>";
  const table=$("median");table.replaceChildren();
  blocks.forEach((b,i)=>{
    const tr=table.insertRow();
    if(i+1===+$("block").value)tr.className="active";
    tr.innerHTML="<th>"+(i+1)+"</th>"+keys.map(k=>"<td>"+b.medians[k].toFixed(1)+"</td>").join("")+
      keys.slice(1).map(k=>"<td>"+signed(b.delta[group+k])+"</td>").join("");
  });
  const c=counts[group];
  $("rates").textContent="双停 "+group+" 共 "+c.checked+" 笔。健康状态异常 "+c.status+" 笔，Health 等待至少 100 ms 的有 "+
    c.health+" 笔，残差达到 100 ms 的有 "+c.residual+" 笔。";
}
function draw(){
  const block=blocks[$("block").value-1],rep=$("rep").value-1;
  $("calls").replaceChildren();$("raw").replaceChildren();
  for(const key of [...sets[group],...($("healthy").checked?["H"]:[])]){
    const r=block.groups[key][rep];
    const lag=r.lag_ns/1e6,health=r.health_ns/1e6,wire=r.round_ms;
    const total=r.client_ms-r.control_ms,residual=total-wire;
    const overlap=Math.max(0,Math.min(wire-lag,health));
    const status=r.serving?"SERVING":"未报 SERVING";
    if(key===group)$("lead").innerHTML="双停 #"+r.seq+" 的校正耗时减去 HMGET 后剩 <b>"+ms(residual)+
      "</b>。Health 等了 <b>"+ms(health)+"</b>，最终回复 <b>"+status+"</b>。";
    function track(title,color,start,duration){
      const hint=title+"　"+start.toFixed(3)+" 至 "+(start+duration).toFixed(3)+" ms";
      return '<b class="'+color+'">'+title+'</b><div class="track '+color+'" title="'+hint+
        '"><div class="bar" style="left:'+100*start/scale+'%;width:'+100*duration/scale+
        '%;min-width:'+(duration>0?2:0)+'px"></div></div><span class="duration '+color+'">'+ms(duration)+'</span>';
    }
    const box=document.createElement("div");box.className="case";
    box.innerHTML='<div><b>'+key+' · '+names[key]+'</b><small>记录 #'+r.seq+'</small></div>'+
      '<div class="waits">'+track("HMGET","blue",0,wire)+track("Health","amber",lag,health)+'</div>'+
      '<div class="metric"><small>校正耗时</small><span class="value">'+ms(total)+'</span></div>'+
      '<div class="metric"><small>残差</small><span class="value">'+ms(residual)+'</span></div>'+
      '<div class="extra"><span>健康状态 <strong>'+status+'</strong></span>　<span>两段重叠 '+(overlap>0&&overlap<0.05?"不足 0.05 ms":ms(overlap))+'</span></div>';
    $("calls").append(box);
    const tr=$("raw").insertRow();
    tr.innerHTML="<th>#"+r.seq+"</th>"+[r.client_ms,r.control_ms,wire,lag,lag+health].map(n=>"<td>"+n.toFixed(3)+"</td>").join("");
  }
  comparison();
}
function jump(){
  let [k,b,j,...more]=location.hash.slice(1).split("/");
  if(!["D","E"].includes(k)||!blocks[Number(b)-1]||!["1","2","3"].includes(j)||more.length){
    k="D";b="1";j="1";
  }
  group=k;$("block").value=Number(b);$("rep").value=j;
  for(const id of ["D","E"])$(id).setAttribute("aria-pressed",String(group===id));
  draw();
}
function select(k){location.hash=[k,$("block").value,$("rep").value].join("/")}
for(const k of ["D","E"])$(k).onclick=()=>select(k);
$("block").onchange=$("rep").onchange=()=>select(group);
$("healthy").onchange=draw;
addEventListener("hashchange",jump);
jump();
</script>
</html>
"""


if __name__ == "__main__":
    model.DOC.with_suffix(".html").write_text(render(), encoding="utf-8", newline="\n")
