// Loaded only in a local --tool-coach export. No raw messages or executable edits.
const coach = (() => {
  const title = {
    log_unquoted:"日志参数缺引号",log_missing_value:"日志参数缺值",
    jq_index:"地址字符串索引错误",jq_iterate:"遍历空值",jq_syntax:"查询语法错误",
    columns:"表格列下标错误",selector:"选择器错误"
  };
  const action = item => item.action==="preview" ? "可预览" : "人工核对";
  const controls=node("div",null,"row");
  controls.id="coachTools";
  $("analysis").before(controls);
  document.head.append(node("style",
    "#coachTools{margin:0 0 16px} #coachTools label{min-width:0;flex:1 1 320px}"+
    "#coachTools select{min-width:0;width:100%;text-overflow:ellipsis}"+
    "#coachTools .observation{width:100%} .coachItem:only-child{grid-column:1/-1}"+
    ".coachItem small{display:block;margin-top:5px} .coachItem:focus{outline:2px solid var(--teal);outline-offset:2px}"+
    ".coachItem button,#coachTools button{margin:7px 6px 0 0;font-size:14px}"));
  function button(label,fn){
    const b=node("button",label,"jump");
    b.onclick=fn;
    return b;
  }
  function open(selected,item){
    if(!selected?.replay.available || !item) return;
    replay=true;
    focused=false;
    visit=null;
    menu(selected);
    choose();
    turn=item.visible_from;
    draw();
    const card=$("compare").querySelector('[data-advice="'+item.call+'"]');
    card?.focus({preventScroll:true});
    card?.scrollIntoView({block:"nearest"});
  }
  function hash(){
    const m=/^#(FL[0-9]{2}-r[1-3])\/coach\/([1-9][0-9]{0,4})$/.exec(location.hash);
    if(!m) return;
    const selected=runs.find(r=>r.name===m[1]);
    open(selected,selected?.coach.find(item=>item.call===Number(m[2])));
  }
  function index(){
    const label=node("label","工具纠错 · 全部调查");
    const pick=node("select");
    pick.id="coachPick";
    const count=total(r=>r.coach.length);
    pick.add(new Option(count?"按报错跳转 · 共 "+count+" 处":"没有可定位的提示",""));
    pick.disabled=!count;
    for(const [i,r] of runs.entries()){
      if(!r.coach.length) continue;
      const group=node("optgroup");
      group.label=r.name;
      for(const item of r.coach){
        const text=r.name+" #"+item.call+" · "+title[item.code]+" · "+action(item);
        group.append(new Option(text,i+"/"+item.call));
      }
      pick.append(group);
    }
    pick.onchange=()=>{
      if(!pick.value) return;
      const [i,id]=pick.value.split("/").map(Number);
      open(runs[i],runs[i].coach.find(x=>x.call===id));
    };
    label.append(pick);
    controls.append(label,node("span","本地回算 · 原调查没有收到这些提示","hint"));
  }
  function replyButton(box,id){
    const e=run.replay.events[id-1];
    box.append(button("查看 #"+id+" 的回包 · 第 "+e.visible_from+" 轮",()=>{
      const selected=run;
      replay=true;
      focused=false;
      visit=null;
      menu(selected);
      choose();
      showAt(e.visible_from,id,"results",true);
    }));
  }
  function outcome(item){
    const box=node("div",null,"observation");
    box.dataset.outcome=String(item.call);
    box.append(node("b","事后核对 · "+run.name+" #"+item.call+" · "+title[item.code]));
    const omitted=run.coach_dropped?.[item.call]||[];
    for(const other of omitted){
      box.append(node("p","#"+other.call+" 返回 "+other.count+" 行，但删去了第 "+
        other.columns.join("、")+" 列。仍需核实这些列的值。"));
      replyButton(box,other.call);
    }
    const matches=run.coach_matches[item.call]||[];
    if(item.action!=="preview"){
      box.append(node("p","当时只能提示人工核对，没有可用于比较的修正参数。"));
    }else if(matches.length){
      box.append(node("p","后来有同工具请求的参数与预览完全一致。请查看对应回复，参数匹配不能证明已获得目标证据。"));
      for(const id of matches) replyButton(box,id);
    }else if(!omitted.length){
      box.append(node("p",item.visible_from===run.turns?
        "看到这条错误时已到原调查的最后一次决策。没有后续工具请求。":
        "未发现参数完全相同的后续请求。换一种写法或工具仍可能取得证据。"));
    }
    box.append(button("回到当时的建议",()=>open(run,item)));
    controls.append(box);
  }
  function current(item){
    const box=node("div",null,"coachItem observation"+(item.action==="preview"?"":" bad"));
    box.dataset.advice=String(item.call);
    box.tabIndex=-1;
    box.append(node("b",action(item)+" · #"+item.call+" "+title[item.code]),node("p",item.advice));
    box.append(node("small","第 "+item.turn+" 轮发出 · 发出序号 "+item.issued+" · 归档编号 #"+item.call));
    const links=node("div",null,"sources");
    links.append(button("查看这次回包",()=>showAt(turn,item.call,"results",true)),
      button("查看事后对照",()=>{
        mode(false);
        const note=controls.querySelector('[data-outcome="'+item.call+'"]');
        note.querySelector("button").focus({preventScroll:true});
        note.scrollIntoView({block:"nearest"});
      }));
    box.append(links);
    $("compare").append(box);
  }
  function redraw(){
    controls.replaceChildren();
    controls.hidden=replay;
    const here=run.coach.filter(item=>item.visible_from===turn);
    if(!replay){
      index();
      here.forEach(outcome);
    }else if(here.length){
      here.forEach(current);
      $("next").append(node("small",queries?"未执行修正。":"本地回算，原调查未收到这些提示。未执行修正。"));
    }
  }
  window.addEventListener("hashchange",hash);
  queueMicrotask(hash);
  return {draw:redraw};
})();
