// Optional local timing review. Only an explicit retrospective view indexes future checks.
const dispatchChecks = (() => {
  const earlier = {
    endpoint:"端点字段", arguments:"请求参数", log_filter:"日志筛选", log_retry:"空页重试",
    table_columns:"表格删列", table_retry:"容器下标复查", query_static:"查询写法"
  };
  const later = {
    log_unquoted:"日志参数缺引号", log_missing_value:"日志参数缺值", query_unquoted:"查询参数缺引号",
    jq_index:"字符串索引错误", jq_iterate:"遍历空值", jq_syntax:"查询编译错误",
    columns:"表格列下标错误", selector:"选择器错误"
  };
  const detail = {
    exact:"诊断明确指向发出前提示的写法。",
    category_only:"只有错误大类相同，无法确认具体位置。",
    untested_address:"结果列表为空，无法确认执行时是否触发了地址索引。",
    no_diagnostic:"回包没有报错，仍需确认取得了所需字段。",
    different_error:"实际报错与先前提示属于不同类别。",
    unverified:"未能核实具体原因。"
  };
  const index = node("section",null,"panel");
  index.id="pendingTools";
  index.setAttribute("aria-label","工具请求与回包对照");
  $("analysis").before(index);
  document.head.append(node("style",[
    "#pendingTools{display:grid;gap:10px;margin:0 0 18px;padding:15px 18px;border-left:4px solid var(--teal)}",
    "#pendingTools label,#pendingPick{min-width:0;width:100%;text-overflow:ellipsis}",
    "#pendingTools strong{color:var(--teal)} #pendingTools .row{gap:5px 16px}",
    ".timingCheck{margin:10px 0 2px;padding:12px 14px;background:var(--tint);border-radius:8px}",
    ".timingCheck.observed{background:var(--warn)} .timingCheck strong{font-size:14px;color:var(--teal)}",
    ".timingCheck.observed strong{color:var(--rust)} .timingCheck p{margin:5px 0}",
    ".timingCheck .row{gap:6px;margin-top:8px} .timingCheck button{font-size:13px;min-height:34px;padding:4px 9px}",
    ".timingCheck:focus,.entry[data-call]:focus{outline:2px solid var(--teal);outline-offset:2px}",
    "#sent .entry .sentNumber{font-weight:600;color:var(--muted);margin-bottom:2px}",
    "@media(max-width:500px){#pendingTools,.timingCheck{padding:11px}}"
  ].join("\n")));

  function jump(selected,item,received){
    if(!item || !selected?.replay?.available) return;
    visit=null;
    replay=true;
    focused=false;
    menu(selected);
    choose();
    turn=received ? item.visible_from : item.turn;
    draw();
    const area=received?"results":"sent";
    const row=$(area).querySelector('[data-call="'+item.call+'"]');
    const target=row?.querySelector(".timingCheck")||row;
    target?.focus({preventScroll:true});
    target?.scrollIntoView({block:"nearest"});
  }
  function hash(){
    const m=/^#(FL[0-9]{2}-r[1-3])\/(before|receipt)\/([1-9][0-9]{0,4})$/.exec(location.hash);
    if(!m) return;
    const selected=runs.find(r=>r.name===m[1]);
    jump(selected,selected?.dispatch.pairs.find(it=>it.call===Number(m[3])),m[2]==="receipt");
  }
  function menuRows(){
    const pairs=runs.flatMap(r=>r.dispatch.pairs.map(it=>[r,it]));
    const pick=node("select");
    pick.id="pendingPick";
    pick.add(new Option(pairs.length?"选择请求 · 共 "+pairs.length+" 个":"没有可核对的请求",""));
    pick.disabled=!pairs.length;
    const head=node("div",null,"row");
    head.append(node("strong","发出前与回包后"));
    for(const [title,match] of [
      ["两处都有",it=>it.before && it.receipt.code],
      ["仅发出前",it=>it.before && !it.receipt.code],
      ["仅回包后",it=>!it.before]
    ]){
      const matched=pairs.filter(([,it])=>match(it));
      head.append(node("span",title+" "+matched.length,"hint"));
      if(!matched.length) continue;
      const group=node("optgroup");
      group.label=title;
      for(const [r,it] of matched){
        const name=it.before ? earlier[it.before.category] : later[it.receipt.code];
        const mode=it.before?.action==="preview"?" · 可预览":"";
        const text=r.name+" · 第 "+it.turn+" 轮 #"+it.call+" · "+name+mode;
        group.append(new Option(text,r.name+"/"+it.call));
      }
      pick.append(group);
    }
    pick.onchange=()=>{
      if(!pick.value) return;
      const [key,n]=pick.value.split("/");
      const selected=runs.find(r=>r.name===key);
      const item=selected?.dispatch.pairs.find(it=>it.call===Number(n));
      jump(selected,item,!item?.before);
    };
    const label=node("label","按同一次工具调用对照");
    label.append(pick);
    index.append(head,label,node("small","有发送前提醒时先看当轮请求。仅回包后发现的直接打开原回复。两处同时提醒可能各有原因。"));
  }
  function link(text,fn){
    const button=node("button",text);
    button.onclick=fn;
    return button;
  }
  function sentCheck(entry,item){
    const check=item.before;
    const box=node("div",null,"timingCheck");
    box.dataset.beforeCall=String(item.call);
    box.tabIndex=-1;
    box.append(node("strong","发出前 · "+earlier[check.category]+" · "+(check.action==="preview"?"可预览":"需核对")),
      node("p",check.advice),node("small","本地复核，没有改动原请求。"));
    const links=node("div",null,"row");
    for(const id of check.prior){
      const prior=run.replay.events[id-1];
      if(!prior || prior.visible_from>turn) continue;
      links.append(link("查看依据 #"+id,()=>{
        visit=prior.visible_from===turn?null:{run,at:prior.visible_from,from:turn,call:item.call};
        showAt(prior.visible_from,id,"results",true);
      }));
    }
    const next=link("查看原回包",()=>jump(run,item,true));
    next.dataset.openReply="";
    links.append(next);
    box.append(links);
    entry.append(box);
  }
  function observation(item){
    const f=item.receipt.facts;
    if(!f) return null;
    if(f.kind==="empty"){
      const reason={
        source:"筛选前就没有日志行。",
        include:"包含条件在 "+f.total+" 行中命中 0 行。后续排除和时间筛选没有输入。",
        exclude:"包含筛选后还剩 "+f.matched+" 行，排除条件去掉了全部 "+f.excluded+" 行。",
        time:"文本筛选后还剩 "+(f.matched-f.excluded)+" 行，时间条件把这些行全部滤掉了。"
      };
      return ["空页",reason[f.stage]+" 仅据此不能排除服务异常。"];
    }
    if(f.kind==="repeat_text") return ["出现重复请求提示","没有可核对的新页计数。仅凭提示文字无法确定工具是否执行。"];
    if(f.kind==="page") return ["显示 "+f.shown+" 行","输入 "+f.total+" 行，筛选后有 "+f.available+" 行可供查看。"];
    if(f.kind==="container_retry"){
      const hint=f.count?"请按对象核对容器名称和镜像，不能据此还原上次出错的对象。":"没有返回行，无法核对第二个容器。";
      return ["表格返回 "+f.count+" 行",hint];
    }
    if(f.kind==="reduced_table"){
      const caution=f.filtered?" 恢复列可能改变文本筛选的命中范围。":"";
      return ["表格返回 "+f.count+" 行","这次请求没有原表第 "+f.columns.join("、")+" 列，无法用它核实这几列的值。"+caution];
    }
    if(f.kind==="slices"){
      const notes=[];
      if(item.before.reason==="character_length") notes.push("请求中计算的长度是字符数，不能用来统计端点。");
      if(f.dropped.includes("address")) notes.push("这次没有读取此前查询的地址字段。");
      if(f.dropped.includes("ports")) notes.push("这次没有读取此前查询的端口字段。");
      if(f.address_entries) notes.push("有 "+f.address_entries+" 条地址记录。");
      if(f.ready_addressed) notes.push(f.ready_addressed+" 条端点记录同时含地址和明确为真的就绪标记。");
      else if(f.address_entries) notes.push("无法把这些地址和明确就绪的端点对应起来。");
      if(f.joint_ready) notes.push("其中 "+f.joint_ready+" 条还能对应到所属切片的数字端口。");
      else if(f.slices_with_ports) notes.push(f.slices_with_ports+" 条切片记录有数字端口，尚不能与明确就绪的地址对应。");
      else if(f.ready_addressed) notes.push("仍缺少对应的切片端口证据。");
      return ["返回 "+f.slice_rows+" 条切片记录",notes.join("")||"仍需核对地址、就绪条件和端口。"];
    }
    return ["列表返回 "+f.count+" 项",detail[item.receipt.check]||"还需核对所需的字段和范围。"];
  }
  function receipt(entry,item){
    const {code,check}=item.receipt;
    const box=node("div",null,"timingCheck"+(code?" observed":""));
    box.dataset.receiptCall=String(item.call);
    box.tabIndex=-1;
    const fact=observation(item);
    if(fact) box.dataset.observation=item.receipt.facts.kind;
    box.append(node("strong","收到回包 · "+(fact?fact[0]:code?later[code]:"没有新增的工具报错提示")));
    let note=fact?fact[1]:detail[check];
    if(!note) note=!item.before?"发出前没有触发提醒。":
      code?"发送前也有提醒，两个时点的依据需分别核实。":"未产生回包提示不代表请求达到了目的。";
    const previous=link("回到发出轮",()=>jump(run,item,false));
    previous.dataset.openRequest="";
    const links=node("div",null,"row");
    links.append(previous);
    box.append(node("p",note),node("small","第 "+item.turn+" 轮 · 本批第 "+item.position+" 项 · 发出序号 "+item.issued),links);
    entry.append(box);
  }
  function redraw(){
    index.replaceChildren();
    index.hidden=replay;
    if(!replay) return menuRows();
    const data=run.dispatch;
    const sent=run.replay.events.filter(e=>e.turn===turn);
    const entries=Array.from($("sent").querySelectorAll(".entry"));
    const byCall=new Map(sent.map((e,i)=>[e.call,entries[i]]));
    let position=0;
    data.order.forEach((id,i)=>{
      const row=byCall.get(id);
      if(!row) return;
      row.dataset.call=String(id);
      row.tabIndex=-1;
      row.prepend(node("small","本批第 "+(++position)+" 项 · 发出序号 "+(i+1),"sentNumber"));
      $("sent").append(row);
    });
    for(const item of data.pairs){
      if(item.turn===turn && item.before) sentCheck(byCall.get(item.call),item);
      if(item.visible_from===turn){
        const row=$("results").querySelector('[data-call="'+item.call+'"]');
        receipt(row,item);
      }
    }
  }
  window.addEventListener("hashchange",hash);
  queueMicrotask(hash);
  return {draw:redraw};
})();
