// Local evidence only. Never use a future page to describe an earlier attempt.
const metadataReview = (() => {
  const name = g => g.resource === "replicasets" ? "ReplicaSet 发布序号" : "EndpointSlice 服务标签";
  const panel = node("section");
  panel.id = "metadataChain";
  panel.tabIndex = -1;
  panel.setAttribute("aria-label","原表与补查");
  $("context").after(panel);
  const index = node("div",null,"row");
  index.id = "metadataIndex";
  const label = node("label","从原表跟进字段 · 全部调查","grow");
  const pick = node("select");
  pick.id = "metadataPick";
  label.append(pick);
  document.head.append(node("style",[
    "#metadataIndex{margin-bottom:16px} #metadataPick{min-width:0;text-overflow:ellipsis}",
    "#metadataChain{margin-top:16px;display:grid;gap:12px;scroll-margin-block:20px}",
    "#metadataChain:focus{outline:2px solid var(--teal);outline-offset:4px}",
    ".metaCard{padding:14px 16px;border-radius:9px;background:var(--tint);border:1px solid var(--edge)}",
    ".metaCard h3{font-size:16px;margin:0 0 8px;color:var(--teal)}",
    ".metaStep{display:grid;grid-template-columns:minmax(175px,215px) 1fr;align-items:center;gap:8px 20px;padding:10px 0}",
    ".metaStep+.metaStep{border-top:1px solid var(--edge)}",
    ".metaStep button{font-size:14px;text-align:left;line-height:1.45;padding:7px 10px}",
    ".metaStep button small{display:block} .metaStep p{font-size:14px}",
    ".metaStep b{font-size:14px} .metaStep .caution{color:var(--rust)}",
    ".metaCard>small{display:block;padding-top:7px;border-top:1px solid var(--edge)}",
    "@media(max-width:630px){.metaStep{grid-template-columns:1fr}.metaCard{padding:11px}}"
  ].join("\n")));
  const steps = g => [g,...g.peers];
  function focus(el){
    el.focus({preventScroll:true});
    el.scrollIntoView({block:"nearest"});
  }
  function open(r,t){
    if(!r?.replay.available || !r.metadata.some(g=>steps(g).some(p=>p.visible_from===t))) return;
    replay=true;
    focused=false;
    visit=null;
    menu(r);
    choose();
    turn=t;
    draw();
    focus(panel);
  }
  const choices=[];
  for(const [i,r] of runs.entries()){
    const times = [...new Set(r.metadata.flatMap(g=>steps(g).map(p=>p.visible_from)))].sort((a,b)=>a-b);
    for(const t of times){
      const tags = new Set(), fields = new Set();
      for(const g of r.metadata){
        if(steps(g).some(p=>p.visible_from===t)) fields.add(g.resource==="replicasets"?"发布序号":"服务标签");
        if(g.visible_from===t) tags.add("原表");
        for(const p of g.peers.filter(p=>p.visible_from===t)){
          if(p.first_attempt) tags.add("首次 jq");
          if(p.first_value) tags.add("首次有值");
        }
      }
      choices.push(new Option(r.name+" · 第 "+t+" 轮 · "+[...fields].join(" / ")+" · "+[...tags].join(" / "),i+"/"+t));
    }
  }
  pick.add(new Option(choices.length?"选择回包出现的轮次 · 共 "+choices.length+" 处":"没有可核对的字段补查",""));
  for(const item of choices) pick.add(item);
  pick.disabled=!choices.length;
  pick.onchange=()=>{
    if(!pick.value) return;
    const [i,t]=pick.value.split("/").map(Number);
    pick.value="";
    open(runs[i],t);
  };
  function step(group,item){
    const line=node("div",null,"metaStep");
    const key=group.issued+"-"+item.issued;
    const button=node("button","第 "+item.visible_from+" 轮可见 · 归档 #"+item.call);
    button.dataset.metadata=key;
    button.append(node("small","第 "+item.turn+" 轮 · 发出号 "+item.issued));
    button.setAttribute("aria-label","查看归档回包 #"+item.call+"，发出号 "+item.issued+"，第 "+item.visible_from+" 轮可见");
    button.onclick=()=>{
      const origin=turn, selected=run;
      visit=null;
      showAt(item.visible_from,item.call,"results",true);
      const entry=$("results").querySelector('[data-call="'+item.call+'"]');
      const back=node("button","返回刚才的字段对照","peek metaReturn");
      back.onclick=()=>{
        if(run!==selected || !replay) return;
        turn=origin;
        draw();
        focus(panel.querySelector('[data-metadata="'+key+'"]'));
      };
      entry.append(back);
      focus(back);
    };
    const details=node("div");
    line.append(button,details);
    if(item===group){
      details.append(node("b","原表 · 第 "+group.columns.join("、")+" 列","caution"),
        node("p","完整键被拆成了多层路径。不能凭空列判断键不存在。"+(group.original_filter?"原表另有整行筛选。":"")));
      return line;
    }
    const missing=item.projection==="not_projected";
    const title=[item.first_attempt?"首次同类 jq":"",item.first_value?"同选择器下首次看到非空值":""].filter(Boolean);
    details.append(node("b",title.join(" · "),missing?"caution":""));
    const parts=[];
    if(item.state==="diagnostic") parts.push("工具报告查询错误。");
    else if(item.state==="empty") parts.push("结果为空。");
    else if(item.state==="nonempty") parts.push("本页有数据。");
    else parts.push("未核实返回内容。");
    if(missing) parts.push("查询没有选取目标键。");
    else if(item.projection==="unknown") parts.push("无法确认查询是否选取了目标键。");
    else parts.push(item.projection==="map"?"查询选取了整张映射。":"查询直接选取目标键。");
    if(item.values){
      parts.push(item.values.rows+" 行中有 "+item.values.nonblank+" 行目标值非空。");
      if(!item.values.named) parts.push("未附对象名。");
    } else if(!missing) parts.push("未核实目标值。");
    details.append(node("p",parts.join("")));
    const limits=[];
    if(item.changed_selectors.length) limits.push("选择器参数有变化");
    if(item.selected) limits.push("jq 另按名称筛选");
    if(limits.length) details.append(node("small",limits.join(" · ")));
    return line;
  }
  function redraw(){
    index.replaceChildren();
    index.remove();
    if(!replay && !focused){
      index.append(label);
      $("analysis").before(index);
    }
    panel.replaceChildren();
    panel.hidden=true;
    if(!replay || !run.replay.available) return;
    for(const g of run.metadata){
      if(g.visible_from>turn) continue;
      const box=node("article",null,"metaCard");
      box.append(node("h3",name(g)),step(g,g));
      for(const item of g.peers){
        if(item.visible_from<=turn) box.append(step(g,item));
      }
      box.append(node("small","同类按命名空间和资源种类判断。即使有值，也无法确认是告警时的同一对象。"));
      panel.append(box);
      panel.hidden=false;
    }
  }
  function hash(){
    document.querySelector(".metaReturn")?.remove();
    const m=/^#(incident|FL[0-9]{2}-r[1-3])\/metadata\/([1-9][0-9]{0,4})$/.exec(location.hash);
    if(m) open(runs.find(r=>r.name===m[1]),Number(m[2]));
  }
  window.addEventListener("hashchange",hash);
  queueMicrotask(hash);
  return {draw:redraw};
})();
