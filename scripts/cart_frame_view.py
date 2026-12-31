"""Offline, request-level GetCart comparison. Pass model.verified() to render."""

from scripts import cart_frame_result as model


def render(d):
    fields = (
        "seq",
        "arm",
        "limit_ms",
        "code",
        "client_ms",
        "server_ms",
        "http",
        "logged_ms",
    )
    frames = (
        "client_rst",
        "server_rst",
        "client_rst_ms",
        "server_rst_ms",
        "end_ms",
        "data_ms",
        "handed_ms",
        "cache_received_ms",
        "cache_handed_ms",
    )
    requests = []
    for r, f in zip(d["rows"], d["frames"], strict=True):
        requests.append(
            {
                **{k: r[k] for k in fields},
                **{k: f[k] for k in frames},
                "at_return": model.decision(r, r["client_ms"]),
                "by_500": model.decision(r, 500),
                "issue": r["seq"] in d["result"]["frame_issues"],
            }
        )

    def example(arm):
        short = [r for r in requests if r["arm"] == arm and r["limit_ms"] == 120]
        return next(
            (r for r in short if r["code"] == model.previous.TIMEOUT), short[0]
        )["seq"]

    data = {"requests": requests, "pair": [example("A"), example("B")]}
    return HTML.replace("__DATA__", model.h.encode(data).replace("<", r"\u003c"))


HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>GetCart 超时前后 · R425</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:#f4f7f8;color:#172e3c;font:15px/1.55 system-ui,"Microsoft YaHei",sans-serif}
main{max-width:940px;margin:auto;padding:28px 18px}
h1{font-size:clamp(22px,4vw,30px);margin:0}
p{color:#486175;margin:7px 0 14px}
nav{display:flex;align-items:center;justify-content:space-between;gap:6px;color:#38596b}
button,select{font:inherit;color:#13445b;background:white;border:1px solid #abbec9;border-radius:6px;padding:6px}
button{cursor:pointer;flex:none}
table{table-layout:fixed;border-spacing:0;width:100%;margin-top:10px;background:white;
 border:1px solid #cedbe1;border-radius:10px;overflow:hidden;overflow-wrap:anywhere;font-variant-numeric:tabular-nums}
td,th{padding:8px 14px;text-align:left;border-bottom:1px solid #e1e8eb}
th:first-child{width:27%;font-weight:500}
td+td,th+th{border-left:1px solid #e1e8eb}
thead th,.verdict{background:#e6f1f4}
select{width:100%;min-width:0;font-weight:600}
td{--ink:#146296;color:var(--ink)}
td+td{--ink:#076c5b}
.outcome{font-weight:700}
.outcome small{display:block;font-size:.81em;font-weight:400}
.warn{color:#9a400b}
.axis{height:4px;position:relative;background:#dae5ea;margin:8px 5px 5px;border-radius:2px}
.axis::before,.axis::after{position:absolute;content:"";top:50%;transform:translate(-50%,-50%)}
.axis::before{left:var(--return);width:2px;height:16px;background:#cc5a1c}
.axis::after{left:var(--point);height:9px;width:9px;border-radius:50%;background:var(--ink)}
.missing{color:#687c89}
footer{font-size:14px;color:#486175;margin-top:12px}
@media(max-width:560px){
 main{padding:14px 8px}body,footer{font-size:13px}
 td,th{padding:7px 5px}button,select{padding:6px 2px;font-size:12px}
 th:first-child{width:26%}
}
</style>
</head>
<body>
<main>
<h1>GetCart 超时前后，回包到了哪一步？</h1>
<p>A 延迟购物车给客户端的回包，B 延迟 Redis 给购物车的回包，H 不加等待。
按编号和实验分组选取两笔请求，比较各自的超时上限和实际返回。Docker 完成行的 HTTP 状态与客户端的 gRPC 结果分开记录。</p>
<nav><span>从发起算起，单位毫秒。圆点为事件，橙线为该笔客户端实际返回时刻。</span>
<button id="reset">恢复对照</button></nav>
<table>
<thead><tr><th id="scale"></th>
<th><select id="left" aria-label="左侧请求"></select></th>
<th><select id="right" aria-label="右侧请求"></select></th></tr></thead>
<tbody id="body"></tbody>
</table>
<footer>同流指本笔 GetCart 所用的 HTTP/2 流。两个写缓冲均在代理端，交入缓冲不保证对端已收到。
“未见”表示没有对应记录。服务端耗时是时长，其他时间点都从客户端发起算起。</footer>
<footer>仅对超时判断。到指定时刻，若已见完成行且服务端耗时可读，满 100 毫秒判为处理内，否则判为处理外。
证据不足记未知。实验分组和帧记录只供对照。</footer>
</main>
<script type="application/json" id="data">__DATA__</script>
<script>
const el=id=>document.getElementById(id);
const {requests,pair}=JSON.parse(el("data").textContent);
const byId=new Map(requests.map(r=>[String(r.seq),r]));
const left=el("left"),right=el("right");
for(const select of [left,right]){
  for(const r of requests) select.add(new Option("#"+r.seq+" · "+r.arm, r.seq));
}
const events=[
  ["发起","start"],["客户端实际返回","client_ms"],["Docker 写入完成行","logged_ms"],
  ["读到 Redis 回包","cache_received_ms"],["交入购物车侧写缓冲","cache_handed_ms"],
  ["读到同流空篮消息","data_ms"],["交入客户端侧写缓冲","handed_ms"],
  ["同流响应结束","end_ms"],["客户端重置","client_rst_ms","client_rst"],
  ["服务端重置","server_rst_ms","server_rst"]
];
const when=(r,key)=>key==="start"?0:r[key];
const verdict={inner:"处理内",outer:"处理外",unknown:"未知"};
function draw(){
  const rows=[byId.get(left.value),byId.get(right.value)];
  const points=rows.flatMap(r=>events.map(([,k])=>when(r,k))).filter(t=>t!=null);
  const max=Math.max(10,Math.ceil(Math.max(...points)/10)*10);
  const pos=t=>100*t/max+"%";
  el("scale").textContent="0 – "+max+" ms";
  el("body").replaceChildren();
  function line(label,fill,cls=""){
    const tr=el("body").insertRow();
    tr.className=cls;
    const th=document.createElement("th");
    th.scope="row";th.textContent=label;tr.append(th);
    for(const r of rows) fill(tr.insertCell(),r);
  }
  line("超时上限",(td,r)=>td.textContent=r.limit_ms+" ms");
  line("客户端 gRPC",(td,r)=>{
    td.textContent=r.code==="DEADLINE_EXCEEDED"?"超时":r.code;
    if(r.code==="DEADLINE_EXCEEDED" || r.issue){
      const note=document.createElement("small");
      note.className="warn";
      note.textContent=(r.code==="DEADLINE_EXCEEDED"?r.code:"")+(r.issue?" 帧核验异常":"");
      td.append(note);
    }
  },"outcome");
  line("完成行 HTTP",(td,r)=>td.textContent=r.http??"未见","outcome");
  for(const [name,key,rst] of events){
    line(name,(td,r)=>{
      const t=when(r,key);
      if(t==null){td.className="missing";td.textContent="未见";return}
      td.textContent=String(t)+(rst?" · 码 "+r[rst]:"");
      const axis=document.createElement("div");
      axis.className="axis";
      axis.style.setProperty("--return",pos(r.client_ms));
      axis.style.setProperty("--point",pos(t));
      td.append(axis);
    });
  }
  line("服务端耗时",(td,r)=>td.textContent=r.server_ms??"未见");
  for(const [name,key] of [["返回时判断","at_return"],["500 ms 时判断","by_500"]]){
    line(name,(td,r)=>td.textContent=r.code==="DEADLINE_EXCEEDED"?verdict[r[key]]:"不适用","verdict");
  }
}
function jump(){
  const id=location.hash.slice(1);
  left.value=byId.has(id)?id:String(pair[0]);
  right.value=String(byId.get(left.value).arm==="B"?pair[0]:pair[1]);
  draw();
}
left.onchange=right.onchange=()=>{
  if(left.value===right.value) right.value=String(pair.find(n=>String(n)!==left.value));
  draw();
  if(location.hash!=="#"+left.value) history.replaceState(null,"","#"+left.value);
};
el("reset").onclick=()=>{history.replaceState(null,"","#"+pair[0]);jump()};
window.addEventListener("hashchange",jump);
jump();
</script>
</body>
</html>
"""
