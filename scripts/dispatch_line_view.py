"""R430. Inspect two independent reads per model without publishing source text."""

from scripts import harness_session as h


def render() -> str:
    from scripts import dispatch_line_result as report
    from scripts import dispatch_line_run, dispatch_lines

    data = report.verified()
    run = dispatch_line_run.verified()
    plan = dispatch_lines.verified()
    return _page(plan, run, data["score"])


def _page(plan, run, score):
    cases = {}
    for point, info in sorted(plan["points"].items()):
        cases.setdefault(point[:-1], {})[point[-1]] = {
            "pages": info["pages"],
            "lines": info["lines"],
            "rows": {},
            "S": [None, None],
            "A": [None, None],
        }
    for job, (key, cut, model, rep) in plan["jobs"].items():
        record = run["entries"][job]
        issue = record["issue"]
        read = (
            {"issue": issue if issue in ("reference", "form") else "invalid"}
            if issue
            else {
                name: [*choice, record["origins"][name]]
                for name, choice in record["choices"].items()
            }
        )
        cases[key][cut][model][int(rep) - 1] = read
    for row in score["rows"]:
        cases[row["case"]][row["phase"]]["rows"][row["service"]] = row
    data = {"cases": cases, "summary": {m: score[m] for m in ("S", "A")}}
    return HTML.replace("__DATA__", h.encode(data).replace("<", r"\u003c"))


HTML = """<!doctype html>
<html lang="zh-CN">
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>派单与引用核对 · R430</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:#f3f7f8;color:#173549;font:15px/1.55 system-ui,"Microsoft YaHei",sans-serif}
main{max-width:1060px;margin:auto;padding:24px 18px}
h1{font-size:clamp(22px,4vw,29px);margin:0;text-wrap:balance}
h2,h3,p{margin:6px 0 10px}h2{font-size:19px}h3{font-size:17px}
small,footer,p{color:#486071}small{display:block;font-size:.91em}
a,button{font:inherit;text-decoration:none;color:#154362;cursor:pointer;
 border:1px solid #adc2cc;border-radius:6px;background:white;padding:5px 9px;overflow-wrap:anywhere}
nav,#services{display:flex;flex-wrap:wrap;gap:5px;margin:12px 0}
a[aria-current=true],button[aria-pressed=true]{color:white;background:#164960;border-color:#164960}
table{width:100%;table-layout:fixed;overflow-wrap:anywhere;border-spacing:0;background:white;font-variant-numeric:tabular-nums}
td,th{padding:7px 9px;text-align:left;vertical-align:top;border-top:1px solid #d9e4ea}
thead th{background:#e3edf1;border:0}
#cuts{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}
section{border-radius:9px;border:1px solid #c8dae1;overflow:hidden;background:white}
section h3,section p{padding:0 10px}
section th:first-child{width:19%}
.note td{background:#f1f8f7;color:#285552}
.bad{color:#a33c1a;font-weight:700}.alert{color:#86410c}
#selected{overflow-wrap:anywhere}#selected span{color:#036959}
#total{text-align:left}footer{font-size:14px;margin-top:12px}
a.error{box-shadow:inset 0 -3px #de7949}
@media(max-width:800px){#cuts{grid-template-columns:1fr}}
@media(max-width:550px){
 body,footer{font-size:13px}main{padding:14px 9px}td,th{padding:6px 4px}
 a,button{padding:5px 7px}h2{font-size:16px}h3{font-size:15px}
 #total{font-size:12px}#total th:first-child{width:16%}#total th:nth-child(2){width:24%}
 section th:first-child{width:17%}
}
</style>
<main>
<h1>同一份材料，谁会派单？</h1>
<p id="intro"></p>
<table id="total">
<thead><tr><th>模型</th><th>稳错/稳派</th><th>宽提醒</th><th>剔除未列</th><th>严提醒</th></tr></thead>
<tbody></tbody>
</table>
<p>两读都派同一服务和机制算稳派，与注入不符算稳错。后三列为抓到稳错数 / 提醒数。提醒也可能打扰正确派单。</p>
<small>选择现场，再点服务。橙色下划线标记至少一方出现稳错的现场。</small>
<nav id="tabs" aria-label="选择现场"></nav>
<p id="targets"></p>
<div id="services" aria-label="选择服务"></div>
<h2 id="selected"></h2>
<div id="cuts" aria-live="polite"></div>
<footer>
<p>宽提醒要求一方稳派，另一方两读都待查、都排除、都未列或稳定派往另一机制。严提醒还要求四读引用同一行。首次只指两个截点中首次达到相应条件。</p>
<p>待查和排除按动作判定，即使猜测的机制不同也可算一致。未列表示未提这一项，缺答或引用越界另记无效。完整截点含后续查询，长回包仍只展示首尾。行号指同一现场内的位置，同引不能证明理解相同。</p>
</footer>
</main>
<script type="application/json" id="data">__DATA__</script>
<script>
const $=id=>document.getElementById(id);
const {cases,summary}=JSON.parse($("data").textContent);
const models={S:"Sol",A:"Astra"},cuts={E:"早期",L:"完整"};
const names={adservice:"广告",cartservice:"购物车",checkoutservice:"结账",currencyservice:"汇率",emailservice:"邮件",frontend:"前端",loadgenerator:"负载生成器",paymentservice:"支付",productcatalogservice:"商品目录",recommendationservice:"推荐","redis-cart":"购物车 Redis",shippingservice:"发货","promo-feed-sync":"促销同步","uptime-checker":"可用性检查","catalog-crawler":"目录爬虫"};
const kinds={network:"端点网络异常",app:"应用内部延迟",cpu:"CPU 限流",config:"配置错误",other:"其他原因",unknown:"机制未定"};
const actions={dispatch:"派单",watch:"待查",exclude:"排除",unlisted:"未列",redirect:"另派机制",variable:"两读不一致",invalid:"读数不全"};
const tools={events:"事件",pods:"Pod",replicasets:"副本集",deployments:"部署",endpointslices:"端点分片",endpoints:"端点",services:"服务",logs:"日志"};
function put(parent,tag,text,cls=""){
  const e=document.createElement(tag);
  e.textContent=text;e.className=cls;parent.append(e);return e;
}
function source([type,n,part,line]){
  if(type==="ticket")return "工单第 "+n+" 行";
  if(type==="panel")return "存活检查附表";
  return "查询 "+n+" · "+(tools[type]||type)+" · 第 "+part+" 段第 "+line+" 行";
}
function answer(cell,read,name){
  if(!read || read.issue){
    cell.textContent=({reference:"引用越界",form:"格式无效",invalid:"无有效答复"})[read?.issue]||"无有效答复";
    return;
  }
  const item=read[name];
  if(!item){cell.textContent="未列";return}
  const [act,kind,line,origin]=item;
  put(cell,"b",actions[act]);
  put(cell,"div",kinds[kind]);
  put(cell,"small","行 "+line+" · "+source(origin));
}
function note(cell,d){
  const stable=d.action==="dispatch";
  const text=stable?(d.wrong?"稳错":"稳派命中"):actions[d.action];
  put(cell,"b",text,d.wrong?"bad":"");
  if(!d.alert){if(d.wrong)put(cell,"span"," · 未触发提醒");return}
  const what=d.strict?"严提醒":"宽提醒";
  const first=d.strict?d.first_strict:d.first_alert;
  put(cell,"span"," · "+(first?"首次":"再次")+what+" · 对方"+actions[d.alert]+(d.wrong?" · 抓到稳错":" · 打扰正确派单"),"alert");
}
function panel(point,name,stage){
  const box=put($("cuts"),"section","");
  put(box,"h3",cuts[stage]+" · "+point.pages+" 次查询 · "+point.lines+" 个编号行");
  const r=point.rows[name];
  if(!r){put(box,"p","此截点未列该服务，不在本截点计分范围内。");return}
  put(box,"p",r.same_line!=null?"四读同引第 "+r.same_line+" 行":r.four_listed?"四读都引用，行号不同":"未集齐四次引用");
  const t=put(box,"table","");
  const header=t.createTHead().insertRow(),body=t.createTBody();
  for(const title of ["模型","第一读","第二读"])put(header,"th",title);
  for(const [m,label] of Object.entries(models)){
    const tr=body.insertRow();put(tr,"th",label);
    for(const read of point[m])answer(tr.insertCell(),read,name);
    const bar=body.insertRow();bar.className="note";
    const cell=bar.insertCell();cell.colSpan=3;note(cell,r[m]);
  }
}
function flags(p){
  const decisions=Object.values(p).flatMap(r=>[r.S,r.A]);
  return [decisions.some(d=>d.wrong),decisions.some(d=>d.alert)];
}
function jump(){
  const id=location.hash.slice(1);
  const k=Object.hasOwn(cases,id)?id:("FL04" in cases?"FL04":Object.keys(cases)[0]);
  for(const a of document.links)a.setAttribute("aria-current",a.hash==="#"+k);
  const points=cases[k],group={};
  for(const [phase,point] of Object.entries(points)){
    for(const [name,r] of Object.entries(point.rows))(group[name]??={})[phase]=r;
  }
  const targets=Object.entries(group).flatMap(([s,p])=>{
    const kind=(p.E||p.L).truth;
    return kind?[ (names[s]||s)+" · "+kinds[kind] ]:[];
  });
  $("targets").textContent=k+" 实际注入　"+(targets.join("，")||"无");
  $("services").replaceChildren();$("cuts").replaceChildren();
  $("selected").textContent="该现场没有可核对的服务。";
  function rank(name){const [wrong,alert]=flags(group[name]);return wrong?0:alert?1:2}
  for(const name of Object.keys(group).sort((a,b)=>rank(a)-rank(b))){
    const [wrong,alert]=flags(group[name]);
    const button=put($("services"),"button",(names[name]||name)+(wrong?" · 稳错":"")+(alert?" · 提醒":""),wrong?"bad":"");
    button.value=name;
    button.onclick=()=>{
      for(const b of $("services").children)b.setAttribute("aria-pressed",b===button);
      const truth=(group[name].E||group[name].L).truth;
      $("selected").textContent=(names[name]||name)+"　"+name;
      put($("selected"),"span"," · "+(truth?"注入"+kinds[truth]:"未注入此服务"));
      $("cuts").replaceChildren();
      for(const phase of Object.keys(cuts))panel(points[phase],name,phase);
    };
  }
  $("services").firstElementChild?.click();
}
const keys=Object.keys(cases);
$("intro").textContent=keys.length+" 个现场，每个截点由 Sol 和 Astra 各独立读两次。按现场、截点、服务各计一项。主看 Sol，Astra 单独反向核对。";
for(const m of ["S","A"]){
  const row=$("total").tBodies[0].insertRow(),s=summary[m];
  put(row,"th",models[m]);
  row.insertCell().textContent=s.wrong+" / "+s.stable;
  for(const mode of ["broad","listed","strict"])row.insertCell().textContent=s[mode].caught+" / "+s[mode].alerts;
}
for(const k of keys){
  const bad=Object.values(cases[k]).some(p=>flags(p.rows)[0]);
  const tab=put($("tabs"),"a",k,bad?"error":"");
  tab.href="#"+k;
  if(bad)tab.setAttribute("aria-label",k+" 有稳错");
}
addEventListener("hashchange",jump);
jump();
</script>
</html>
"""
