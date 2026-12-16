function selectorConflicts(box,e,page){
  for(const group of page.selector_conflicts||[]){
    const seen=group.observations.filter(o=>{
      const target=run.replay.events[o.call-1];
      return o.visible_from<=e.visible_from && target?.call===o.call &&
        target.visible_from===o.visible_from && target.service_reply;
    });
    if(new Set(seen.map(o=>o.selected_app)).size<2) continue;
    box.classList.add("warn");
    const block=node("div",null,"selector-conflict");
    block.style.marginBlock="12px";
    block.append(node("strong",group.service+" 选择器有冲突"),
      node("p","仅凭回包先后无法确定当前配置。请核对资源版本和采集时间。"));
    for(const o of seen){
      const label="#"+o.call+" · 第 "+o.visible_from+" 轮可见 · app="+o.selected_app;
      if(o.call===e.call){
        block.append(node("p","本页 "+label));
      }else{
        const button=node("button",label,"jump");
        button.onclick=()=>followResult(e,run.replay.events[o.call-1]);
        block.append(button);
        const details=new Set();
        for(const pair of page.pairs||[]){
          for(const check of pair.selector_checks||[]){
            if(check.service===group.service && check.call===o.call && check.visible_from===o.visible_from){
              details.add(selectorTiming[check.timing]+" · "+otherSelector[check.peer_selector]);
            }
          }
        }
        for(const text of details) block.append(node("p",text,"hint"));
      }
    }
    box.append(block);
  }
}
