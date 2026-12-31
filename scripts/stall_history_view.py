"""R441/442. Replay same-clock Redis PING observations around one GetCart."""

from scripts import stall_history as model

MS = model.MS


def probes(ticks, call):
    """Express times in ns relative to the business response, keeping missed slots."""
    begin, sent, end = (call[k] for k in ("call", "sent", "end"))
    rows = []
    previous = -1
    for tick, a, b in ticks:
        if a is None:
            if begin <= tick < end:
                rows.append({"skip": tick - end, "busy": previous > tick})
            continue
        previous = b
        if a >= end or b <= begin:
            continue
        overlap = max(0, min(end, b) - max(a, end - 150 * MS))
        visible = b <= end + 500 * MS
        rows.append(
            {
                "start": a - end,
                "end": b - end,
                "hit": [
                    visible and sent <= a < end and b - a >= 100 * MS,
                    visible and overlap >= 100 * MS,
                ],
                "overlap": overlap,
            }
        )
    return rows


def render() -> str:
    d = model.verified()["formal"]
    rows = []
    for i, (call, r) in enumerate(
        zip(d["calls"], d["control_group"]["rows"], strict=True)
    ):
        end = call["end"]
        sent = call["sent"] - end
        w = d["periods"][i // 4]
        rows.append(
            {
                "seq": r["seq"],
                "arm": r["arm"],
                "call": call["call"] - end,
                "hold": sent - round(r["control_ms"] * MS),
                "sent": sent,
                "reply": sent + round(r["round_ms"] * MS),
                "after": [t - end for t in call["after"]],
                **{key: probes(w[key], call) for key in ("100", "1000")},
            }
        )
    return HTML.replace("__DATA__", model.h.encode(rows))


HTML = """<!doctype html>
<html lang="zh-CN">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>哪次 PING 被漏掉了？ · R441 / R442</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:#f0f5f6;color:#173744;font:15px/1.55 system-ui,"Microsoft YaHei",sans-serif}
main{max-width:850px;margin:auto;padding:22px 18px;font-variant-numeric:tabular-nums}
h1{font-size:clamp(21px,4vw,28px);margin:0}p{margin:5px 0}small,footer{color:#4c6674;font-size:.9em}
nav,.row,.modes,.legend{display:flex;flex-wrap:wrap;align-items:center;gap:8px}
nav{margin:13px 0;justify-content:space-between}
button,select{font:inherit;color:inherit;background:white;cursor:pointer;border:1px solid #adbfca;border-radius:6px;padding:6px 10px;font-weight:600}
button:disabled{opacity:.45;cursor:default}button:hover:not(:disabled),select:hover{border-color:#147368}
button[aria-pressed=true]{background:#114a58;color:white;border-color:#114a58}
:focus-visible{outline:3px solid #1978c8;outline-offset:2px}
article{background:white;border-radius:12px;border:1px solid #c4d6de;padding:15px}
#rule{margin:0 0 8px}#times{display:block}
#chart{margin:8px 0;--left:105px}
.lane{display:grid;grid-template-columns:var(--left) minmax(0,1fr);align-items:center}
.label{font-size:.94em;font-weight:600}.label small{display:block;font-weight:500}
.track{position:relative;height:56px;background:#f3f6f7;border-bottom:1px solid white}
.track:before,.track:after,.range{content:"";position:absolute;top:0;bottom:0;pointer-events:none}
.track:before{border-left:1px dashed #526f82;left:var(--sent);z-index:1}
.track:after{border-left:1px solid #263f51;left:var(--zero);z-index:1}
.range{left:var(--focus);right:calc(100% - var(--zero));background:#d8efec;min-width:1px}
.axis{position:relative;height:26px;font-size:.84em;color:#486170}
.axis span{position:absolute;transform:translateX(-50%);white-space:nowrap}
.mark{position:absolute;z-index:2;border:none;padding:0;border-radius:3px;top:16px;height:13px;background:#688190}
.mark:before{content:"";position:absolute;inset:-7px -4px}
.mark:hover,.mark.selected{outline:2px solid #173744;outline-offset:2px;z-index:3}
.dot{width:7px;transform:translateX(-50%);border-radius:6px}
.wire{background:#386eac}.hold{background:repeating-linear-gradient(115deg,#c2cfd6,#c2cfd6 5px,#dce5e9 5px,#dce5e9 9px)}
.hit,.key.hit{background:#047366}.miss,.key.miss{background:#c65519}
.skip{background:none;color:#89350c;font-size:17px;line-height:16px;top:34px;width:14px;height:16px;transform:translateX(-50%)}
.legend{gap:5px 14px;color:#476474;font-size:.91em}
.key{display:inline-block;width:12px;height:10px;margin-right:4px;background:#688190;border-radius:2px}
#detail{margin-top:10px;padding:10px 12px;background:#eef5fa;border-left:3px solid #386eac;min-height:76px}
#detail small{display:block}
table{border-spacing:0;width:100%;margin:12px 0;font-size:.95em}
th,td{text-align:center;padding:6px;border-bottom:1px solid #cfdee3}th:first-child{text-align:left}
.active{background:#dcefeb;color:#07554e}
caption{text-align:left;font-weight:600;padding-bottom:5px}
footer{display:block}a{color:#175f87}
@media(max-width:570px){
 main{padding:13px 9px}body{font-size:13px}article{padding:10px 9px}#chart{--left:73px}
 .row,.modes{flex:1 0 100%;justify-content:space-between;gap:5px}.modes button{flex:1}
 button,select{padding:7px 6px}select{flex:1}th,td{padding:6px 3px}
 .legend{gap:3px 9px}.axis{font-size:11px}.label small,footer,small{font-size:12px}
}
</style>
<main>
<h1>哪次 PING 被漏掉了？</h1>
<p>同一批 GetCart 请求，换一种查历史的方法。选中条形或短点可读实际耗时。</p>
<nav>
<div class="row">
<button id="prev">上一笔</button><select id="pick" aria-label="选择请求"></select><button id="next">下一笔</button>
</div>
<div class="modes" aria-label="周期探测规则">
<button id="old">按发起时间 · 441</button><button id="new">按等待重叠 · 442</button>
</div>
</nav>
<article>
<p id="rule"></p>
<small id="times"></small>
<div id="chart"></div>
<div class="legend">
<span><i class="key hit"></i>计入</span><span><i class="key miss"></i>长等待未计入</span>
<span><i class="key"></i>短于 100 ms</span><span>× 忙时跳过</span>
</div>
<div id="detail" aria-live="polite"></div>
</article>
<table>
<caption>Redis 暂停时，多少笔请求有慢探测？</caption>
<thead><tr><th>周期</th><th>按发起时间</th><th>按等待重叠</th></tr></thead>
<tbody id="summary"></tbody>
</table>
<footer>
<p id="others"></p>
<p>时间均来自同一单调时钟，以业务返回为 0 ms。虚线为 HMGET 转发，实线为业务返回。两种查法都只计返回后 500 ms 内已完成的探测。事后 PING 单独看。极短时段用点表示。</p>
<p>图中保留代理的人工扣留，开始扣留前的处理细节未知。各段可以重叠，不能相加。这里只确认同一时段有等待，快回包也不能排除先前的停顿。</p>
<p>隔离实验 · 同一批 <span id="n"></span> 笔 · <a href="#13">回看第 13 笔</a> · <a href="#22">对比第 22 笔</a></p>
</footer>
</main>
<script id="data" type="application/json">__DATA__</script>
<script>
const $=id=>document.getElementById(id);
const rows=JSON.parse($("data").textContent);
const pick=$("pick"),chart=$("chart");
const names={H:"无暂停",A:"购物车暂停",B:"Redis 暂停"};
const ms=n=>(n/1e6).toFixed(3)+" ms";
const hit=(r,k,m)=>r[k].some(p=>p.hit?.[m]);
const count=(group,pred)=>group.filter(pred).length+" / "+group.length;
let mode=0;
for(const r of rows)pick.add(new Option("#"+r.seq+" · "+names[r.arm],r.seq));
$("n").textContent=rows.length;
function summary(){
  const redis=rows.filter(r=>r.arm==="B");
  $("summary").replaceChildren();
  for(const key of ["100","1000"]){
    const tr=$("summary").insertRow();
    const name=document.createElement("th");name.scope="row";name.textContent=key+" ms";tr.append(name);
    for(const m of [0,1]){
      const td=tr.insertCell();
      td.textContent=count(redis,r=>hit(r,key,m));
      if(m===mode)td.className="active";
    }
  }
  $("others").textContent="两档中任一档计入的请求，"+["A","H"].map(a=>
    names[a]+" "+count(rows.filter(r=>r.arm===a),r=>hit(r,"100",mode)||hit(r,"1000",mode))
  ).join("，")+"。Redis 暂停后，事后 PING 往返达到 100 ms 的有 "+
    count(redis,r=>r.after[1]<=500e6&&r.after[1]-r.after[0]>=100e6)+" 笔。";
}
function draw(){
  const i=rows.findIndex(r=>String(r.seq)===location.hash.slice(1));
  const r=rows[i<0?12:i];
  pick.value=r.seq;
  $("prev").disabled=pick.selectedIndex===0;
  $("next").disabled=pick.selectedIndex===rows.length-1;
  ["old","new"].forEach((id,m)=>$(id).setAttribute("aria-pressed",String(mode===m)));
  $("rule").textContent=mode
    ?"看返回前 150 ms。单次 PING 在浅绿区内等待至少 100 ms 就计入。"
    :"只看浅绿区内发出的 PING。从 HMGET 转发到业务返回前发出，往返至少 100 ms 就计入。";
  $("times").textContent="业务发起 "+ms(r.call)+"　HMGET 转发 "+ms(r.sent)+"　业务返回 0 ms";
  chart.replaceChildren();
  const span=-r.call*1.12;
  const x=n=>100*((n-r.call)/span+.025)+"%";
  chart.style.setProperty("--sent",x(r.sent));
  chart.style.setProperty("--zero",x(0));
  chart.style.setProperty("--focus",x(mode?-150e6:r.sent));
  function lane(name,note,axis=false){
    const line=document.createElement("div");
    line.className="lane";
    line.innerHTML='<div class="label">'+name+'<small>'+note+'</small></div><div class="'+(axis?'axis':'track')+'"></div>';
    chart.append(line);
    const track=line.lastChild;
    if(!axis)track.innerHTML='<div class="range"></div>';
    return track;
  }
  const axis=lane("距返回","毫秒",true);
  const step=axis.clientWidth<350?200:100;
  for(let t=0;t*1e6>r.call+.055*span;t-=step){
    const s=document.createElement("span");
    s.textContent=t;s.style.left=x(t*1e6);axis.append(s);
  }
  function mark(track,kind,a,b,title,info){
    const node=document.createElement("button");
    node.className="mark "+kind;
    node.style.left=x(a);
    if(kind==="skip")node.textContent="×";
    else if((b-a)/span*track.clientWidth<7)node.classList.add("dot");
    else node.style.width=(b-a)*100/span+"%";
    node.title=title+"　"+info;
    node.setAttribute("aria-label",node.title);
    function show(){
      chart.querySelector(".selected")?.classList.remove("selected");
      node.classList.add("selected");
      $("detail").innerHTML=("<b>"+title+"</b><small>"+info+"</small>").replaceAll(" ms","&nbsp;ms");
    }
    node.onfocus=node.onclick=node.onmouseenter=show;
    track.append(node);
    return node;
  }
  const describe=(name,a,b)=>name+"　"+ms(b-a)+"　"+ms(a)+" 至 "+ms(b);
  mark(lane("人工扣留","代理"),"hold",r.hold,r.sent,
    describe("代理扣住命令",r.hold,r.sent),"扣留结束才转发 HMGET。");
  mark(lane("HMGET","业务往返"),"wire",r.sent,r.reply,
    describe("HMGET 往返",r.sent,r.reply),"从代理转发到代理收到完整回复。");
  let preferred=null,longest=-1;
  for(const key of ["100","1000"]){
    const pulses=r[key];
    const any=pulses.some(p=>p.hit);
    const eligible=pulses.some(p=>mode?p.overlap>0:p.start>=r.sent);
    const note=hit(r,key,mode)?"已计入":!any?"无探测":!eligible?(mode?"无重叠":"区间内未发"):"未达标";
    const track=lane(key+" ms",note);
    for(const p of pulses){
      const name=key+" ms 档 PING";
      if(p.skip!=null){
        mark(track,"skip",p.skip,p.skip,name+"　"+ms(p.skip)+" 跳过",
          p.busy?"上一次 PING 尚未返回。本次没有发出，也没有补发。":"本次未发出，耗时未知。");
        continue;
      }
      const a=p.start,b=p.end,dt=b-a;
      const kind=p.hit[mode]?"hit":dt>=100e6?"miss":"fast";
      const decision=p.hit[mode]?"已计入":b>500e6?"回包太晚":mode?"重叠不足 100 ms":
        a<r.sent?"发得太早，未计入":"往返不足 100 ms";
      const when=a<r.sent?"比 HMGET 转发早 "+ms(r.sent-a)+" 发出"+(b>r.sent?"，转发时仍在途":"，转发前已结束"):
        "HMGET 转发后 "+ms(a-r.sent)+" 发出";
      const node=mark(track,kind,a,b,describe(name,a,b),
        when+"。与返回前 150 ms 重叠 "+ms(p.overlap)+"。"+decision+"。");
      if(dt>longest){preferred=node;longest=dt}
    }
  }
  const [a,b]=r.after;
  const post=mark(lane("事后 PING",ms(b-a)),b-a>=100e6?"wire":"fast",a,b,
    describe("事后 PING",a,b),"业务返回后另发，不参与周期探测的比较。");
  (preferred||post).click();
  summary();
}
pick.onchange=()=>location.hash=pick.value;
$("prev").onclick=()=>location.hash=rows[pick.selectedIndex-1].seq;
$("next").onclick=()=>location.hash=rows[pick.selectedIndex+1].seq;
$("old").onclick=()=>{mode=0;draw()};
$("new").onclick=()=>{mode=1;draw()};
addEventListener("hashchange",draw);
addEventListener("resize",draw);
draw();
</script>
</html>
"""


if __name__ == "__main__":
    model.DOC.with_suffix(".html").write_text(render(), encoding="utf-8", newline="\n")
