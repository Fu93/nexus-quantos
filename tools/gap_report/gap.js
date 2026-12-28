(() => {
  "use strict";
  const byId = id => document.getElementById(id);
  const data = JSON.parse(byId("review-data").textContent);
  const rows = data.observations;
  const n = rows.length;
  let en = new URLSearchParams(location.search).get("lang") === "en";
  const t = (zh, english) => en ? english : zh;
  const fmt = (v, digits=2) => v.toLocaleString("en-US", {minimumFractionDigits:digits, maximumFractionDigits:digits});
  const pct = (v, signed=false) => (signed && v > 0 ? "+" : "") + fmt(v/100) + "%";
  const text = (key, value) => { byId(key).textContent = value; };
  const avg = key => rows.reduce((s,r) => s + r[key],0) / n;
  const model = avg("absolute_error_bps"), base = avg("unchanged_error_bps");
  const better = r => r.absolute_error_bps < r.unchanged_error_bps;
  const wins = rows.filter(better).length;
  const worst = rows.reduce((j,r,i)=>r.absolute_error_bps>rows[j].absolute_error_bps ? i : j,0);
  let selected = worst, mode = "gaps", bounds, marker;
  const keys = () => mode === "gaps" ? ["estimate_bps","actual_bps"] : ["absolute_error_bps","unchanged_error_bps"];
  const slider = byId("session");
  slider.max = n - 1;
  const plot = byId("plot");
  const ns = "http://www.w3.org/2000/svg";
  function add(parent, tag, attrs, value) {
    const el = document.createElementNS(ns,tag);
    for (const [k,v] of Object.entries(attrs)) el.setAttribute(k,v);
    if (value !== undefined) el.textContent = value;
    parent.append(el);
    return el;
  }
  function draw() {
    const svg = document.createElementNS(ns,"svg");
    plot.replaceChildren(svg);
    const w=plot.clientWidth, h=svg.clientHeight;
    if (w < 80 || h < 70) return;
    svg.setAttribute("viewBox", [0,0,w,h].join(" "));
    const top=15,bottom=h-29,left=43,right=w-9;
    const values = rows.flatMap(r=>keys().map(k=>r[k]));
    const peak=Math.max(1,...values.map(Math.abs));
    const step=[1,2,5,10,20,25,50,100,150,200,250,500,1000,2000,5000].find(s=>s*4>=peak) || Math.ceil(peak/4);
    let low=Math.floor(Math.min(0,...values)/step)*step, high=Math.ceil(Math.max(0,...values)/step)*step;
    if (high===low) high+=step;
    const x=i=>left+i*(right-left)/(n-1);
    const y=v=>bottom-(v-low)*(bottom-top)/(high-low);
    bounds={left,right,x,y};
    for(let v=low;v<=high;v+=step) {
      add(svg,"line",{x1:left,x2:right,y1:y(v),y2:y(v),stroke:v ? "#29454e":"#768b92","stroke-width":1});
      add(svg,"text",{x:left-7,y:y(v)+4,"text-anchor":"end"},String(v/100)+"%");
    }
    const labels=Math.max(2,Math.min(8,Math.floor((w-left)/82)));
    for(let k=0;k<=labels;k++){
      const i=Math.round((n-1)*k/labels);
      add(svg,"text",{x:x(i),y:h-5,"text-anchor":!k?"start":k===labels?"end":"middle"},
        rows[i].target_date.slice(5).replace("-","/"));
    }
    const colors=["#79e0cf","#ffb177"];
    if (mode==="gaps") {
      for (const [j,key] of keys().entries()) {
        add(svg,"polyline",{points:rows.map((r,i)=>x(i)+","+y(r[key])).join(" "),stroke:colors[j],
          fill:"none","stroke-width":j?1.7:2.1,"stroke-linejoin":"round","stroke-linecap":"round"});
      }
    } else {
      const size=Math.max(1,(right-left)/n*.34);
      rows.forEach((r,i)=>keys().forEach((key,j)=>{
        add(svg,"rect",{x:x(i)+(j?0:-size),y:y(r[key]),width:size,height:bottom-y(r[key]),fill:colors[j]});
      }));
    }
    marker=add(svg,"g",{});
    mark();
  }
  function mark() {
    if (!bounds || !marker) return;
    marker.replaceChildren();
    const {x,y}=bounds, xi=x(selected);
    add(marker,"line",{x1:xi,x2:xi,y1:9,y2:plot.clientHeight-24,stroke:"#d3e3e7","stroke-dasharray":"3 3"});
    keys().forEach((k,j)=>add(marker,"circle",{cx:xi,cy:y(rows[selected][k]),r:4.6,fill:j?"#ffb177":"#79e0cf",stroke:"#112932","stroke-width":2}));
  }
  function choose(index) {
    selected=Math.max(0,Math.min(n-1,index));
    const row=rows[selected];
    slider.value=selected;
    slider.setAttribute("aria-valuetext",row.target_date);
    byId("prev").disabled=selected===0;
    byId("next").disabled=selected===n-1;
    text("day",row.target_date);
    text("activeDay",row.target_date);
    text("reading1",pct(row[keys()[0]],mode==="gaps"));
    text("reading2",pct(row[keys()[1]],mode==="gaps"));
    text("estimate",pct(row.estimate_bps,true));
    text("actual",pct(row.actual_bps,true));
    text("error",pct(row.absolute_error_bps));
    text("close",fmt(row.index_close));
    text("open",fmt(row.index_open));
    text("training",t("訓練期 ","Fit window ") + row.first_training_open + " – " + row.last_training_open);
    const delta=row.unchanged_error_bps-row.absolute_error_bps;
    byId("verdict").classList.toggle("miss",delta<0);
    text("verdict",delta===0 ? t("誤差相同","Equal errors") :
      (delta>0 ? t("模型較準 ","Model closer by ") : t("昨收較準 ","Baseline closer by "))+
      fmt(Math.abs(delta),1)+t(" 基點"," bp"));
    for (const tr of byId("rows").children) tr.classList.toggle("active",Number(tr.dataset.index)===selected);
    mark();
  }
  function setMode(view) {
    mode=view;
    byId("gaps").setAttribute("aria-pressed",String(mode==="gaps"));
    byId("errors").setAttribute("aria-pressed",String(mode==="errors"));
    text("first",mode==="gaps"?t("模型估計","Estimate"):t("模型誤差","Model error"));
    text("second",mode==="gaps"?t("實際變動","Actual gap"):t("昨收誤差","Baseline error"));
    draw();
    choose(selected);
  }
  function table(){
    const headings=[t("開盤日","Open date"),t("訓練截止日","Fit through"),t("前次收盤","Prior close"),
      t("實際開盤","Open"),t("估計變動","Estimate"),t("實際變動","Gap"),t("模型誤差","Model error"),t("昨收誤差","Baseline error")];
    byId("head").replaceChildren(...headings.map(v=>{
      const th=document.createElement("th");
      th.scope="col";
      th.textContent=v;
      return th;
    }));
    const body=byId("rows");
    body.replaceChildren();
    for(let i=n-1;i>=0;i--) {
      const r=rows[i];
      if (byId("misses").checked && r.absolute_error_bps<=r.unchanged_error_bps) continue;
      const tr=body.insertRow();
      tr.dataset.index=i;
      tr.classList.toggle("active",i===selected);
      const b=document.createElement("button");
      b.textContent=r.target_date;
      b.onclick=()=>{
        choose(i);
        slider.focus({preventScroll:true});
        document.querySelector(".review").scrollIntoView({block:"center"});
      };
      tr.insertCell().append(b);
      for(const v of [r.last_training_open,fmt(r.index_close),fmt(r.index_open),pct(r.estimate_bps,true),
        pct(r.actual_bps,true),pct(r.absolute_error_bps),pct(r.unchanged_error_bps)]) tr.insertCell().textContent=v;
    }
    text("count",body.children.length+" / "+n);
  }
  function render(){
    document.documentElement.lang=en?"en":"zh-Hant";
    document.querySelectorAll("[data-t]").forEach(el=>{ el.textContent=el.dataset.t.split("|")[en?1:0]; });
    document.title="QuantOS · "+document.querySelector("h1").textContent;
    text("lang",en?"繁中":"EN");
    byId("csv").title=t("匯出所有驗證日期","Export all test dates");
    byId("prev").setAttribute("aria-label",t("上一個交易日","Previous observation"));
    byId("next").setAttribute("aria-label",t("下一個交易日","Next observation"));
    slider.setAttribute("aria-label",t("選擇驗證日期","Choose an opening date"));
    text("period",rows[0].target_date+" – "+rows.at(-1).target_date);
    text("model",pct(model));
    text("baseline",pct(base));
    text("wins",wins+" / "+n);
    text("worst",pct(rows[worst].absolute_error_bps));
    const diff=fmt(Math.abs(model-base)) + t(" 基點"," bp");
    const opposite=rows.filter(r=>r.estimate_bps*r.actual_bps<0).length;
    text("difference",t(
      "模型的平均誤差"+(model<=base?"比沿用昨收少 ":"比沿用昨收多 ")+diff+"。"+n+" 次驗證中有 "+opposite+" 次方向判斷錯誤。1 基點等於 0.01%。",
      "The model’s average error was "+diff+(model<=base?" below":" above")+" the baseline. It got the direction wrong on "+opposite+" of "+n+" opens. One basis point equals 0.01%."
    ));
    text("method",t(
      "每次用先前 "+data.training+" 筆資料擬合線性迴歸，以 TSM、SOXX 和 QQQ 的日報酬推估下一個台股開盤缺口。",
      "Each fit uses the preceding "+data.training+" observations. A linear regression uses TSM, SOXX and QQQ daily returns to estimate the next Taiwan opening gap."
    ));
    table();
    setMode(mode);
  }
  byId("lang").onclick=()=>{en=!en;render();};
  byId("prev").onclick=()=>choose(selected-1);
  byId("next").onclick=()=>choose(selected+1);
  byId("jump").onclick=()=>choose(worst);
  byId("gaps").onclick=()=>setMode("gaps");
  byId("errors").onclick=()=>setMode("errors");
  slider.oninput=()=>choose(slider.valueAsNumber);
  byId("misses").onchange=table;
  function pick(e) {
    const relative=e.clientX-plot.getBoundingClientRect().left-bounds.left;
    choose(Math.round(relative*(n-1)/(bounds.right-bounds.left)));
  }
  plot.onpointerdown=pick;
  plot.onpointermove=e=>{if(e.buttons===1) pick(e);};
  byId("csv").onclick=()=>{
    const columns=Object.keys(rows[0]);
    const text=[columns.join(","),...rows.map(r=>columns.map(k=>r[k]).join(","))].join("\r\n");
    const a=document.createElement("a");
    a.href=URL.createObjectURL(new Blob([text+"\r\n"],{type:"text/csv;charset=utf-8"}));
    a.download="taiex-gaps-"+rows.at(-1).target_date+".csv";
    a.click();
    setTimeout(()=>URL.revokeObjectURL(a.href),1500);
  };
  render();
  new ResizeObserver(draw).observe(plot);
})();
