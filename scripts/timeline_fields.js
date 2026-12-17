// Local --endpoint-progress review. The cross-run index is retrospective only.
const fieldReview = (() => {
  const label=node("label","端点字段变化 · 全部调查","grow");
  const pick=node("select");
  pick.id="fieldPick";
  label.append(pick);
  const index=node("div",null,"row");
  index.id="fieldTools";
  index.append(label);
  $("analysis").before(index);
  const panel=node("section");
  panel.id="fieldChanges";
  panel.setAttribute("aria-label","端点字段变化");
  panel.tabIndex=-1;
  $("context").after(panel);
  document.head.append(node("style",[
    "#fieldTools{margin-bottom:16px} #fieldPick{min-width:0;text-overflow:ellipsis}",
    "#fieldChanges:focus{outline:2px solid var(--teal);outline-offset:3px}",
    "#fieldChanges{display:grid;gap:10px;margin-top:15px}",
    "#fieldChanges h3{font-size:16px;margin:0 0 6px} #fieldChanges p{font-size:14px}",
    "#fieldChanges .fieldPage{margin-top:10px;padding-top:9px;border-top:1px solid var(--edge)}",
    "#fieldChanges .row{gap:6px} #fieldChanges button{font-size:14px;padding:5px 9px}",
    "#fieldChanges .missing{color:var(--rust)} #fieldChanges strong{color:var(--teal)}"
  ].join("\n")));
  function open(r,t){
    if(!r?.replay.available || !r.progress[t]) return;
    replay=true;
    focused=false;
    visit=null;
    menu(r);
    choose();
    turn=Number(t);
    draw();
    panel.focus({preventScroll:true});
    panel.scrollIntoView({block:"nearest"});
  }
  const count=total(r=>Object.keys(r.progress).length);
  pick.add(new Option(count?"按新报错或回包跳转 · 共 "+count+" 轮":"没有可定位的字段变化",""));
  pick.disabled=!count;
  for(const [i,r] of runs.entries()){
    for(const t of Object.keys(r.progress)){
      pick.add(new Option(r.name+" · 第 "+t+" 轮",i+"/"+t));
    }
  }
  pick.onchange=()=>{
    if(!pick.value) return;
    const [i,t]=pick.value.split("/");
    pick.value="";
    open(runs[i],t);
  };
  function hash(){
    const m=/^#(FL[0-9]{2}-r[1-3])\/fields\/([1-9][0-9]{0,4})$/.exec(location.hash);
    if(m) open(runs.find(r=>r.name===m[1]),m[2]);
  }
  function link(item,kind){
    const t=item.visible_from;
    const b=node("button",(t===turn?"新到":"第 "+t+" 轮")+" · "+kind+" #"+item.call);
    b.dataset.receipt=String(item.call);
    b.onclick=()=>{
      const at=turn;
      showAt(t,item.call,"results",true);
      const back=node("button","回到第 "+at+" 轮的字段变化");
      back.className="fieldBack peek";
      back.onclick=()=>open(run,at);
      $("results").querySelector('[data-call="'+item.call+'"]').append(back);
      back.scrollIntoView({block:"nearest"});
    };
    return b;
  }
  function card(group){
    const box=node("article",null,"observation");
    box.append(node("h3","核对端点字段 · "+group.targets));
    const errors=node("div",null,"row");
    for(const e of group.errors) errors.append(link(e,"报错"));
    box.append(errors);
    if(!group.pages.length){
      box.append(node("p","尚未在同范围的回包中核实所需字段。","fieldPage missing"));
    }
    for(const p of group.pages){
      const block=node("div",null,"fieldPage");
      const row=node("div",null,"row");
      row.append(link(p,"回包"),node("strong","已见"+p.fields));
      block.append(row);
      if(p.missing) block.append(node("p","这页还缺"+p.missing+"。","missing"));
      else block.append(node("p",p.first?"第 "+p.visible_from+" 轮首次看到单页包含所需字段。":"这页也包含所需字段。"));
      if(p.alias) block.append(node("p","ready 别名不能证明已筛选就绪端点。","missing"));
      block.append(node("small",p.timing.map(t=>"相对 #"+t.call+" "+t.label).join(" · ")));
      box.append(block);
    }
    return box;
  }
  function redraw(){
    index.hidden=replay;
    if(replay) label.remove();
    else if(!index.contains(label)) index.append(label);
    panel.replaceChildren();
    const updates=replay && run.replay.available && run.progress[turn];
    panel.hidden=!updates;
    if(!updates) return;
    for(const g of updates) panel.append(card(g));
    panel.append(node("small","按单页核对，不拼接不同回包。看到了字段，仍需核对值、端点归属和服务状态。"));
  }
  window.addEventListener("hashchange",hash);
  queueMicrotask(hash);
  return {draw:redraw};
})();
