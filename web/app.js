"use strict";
const $ = selector => document.querySelector(selector);
const main = $("#main"), modal = $("#dialog");
const offline = window.reviewSnapshot;
const escapeHTML = value => String(value??"").replace(/[&<>"']/g, c=>({
  "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"
})[c]);
const e = escapeHTML;
const icon = (name,n=16) => `<svg aria-hidden="true" width="${n}" height="${n}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${paths[name]}</svg>`;
const pill = (label, cls="")=>`<span class="pill ${cls}">${e(label)}</span>`;
const btn = (action,label,cls="")=>`<button class="${cls}" data-act="${action}">${label}</button>`;
const filename = path => path.split("/").pop();
const note = text => `<div class="notice">${e(text)}</div>`;
const code = txt => e(txt).replace(/\b(public|private|async|var|await|if|return|null|class|new|void|const|def|let|function|else|true|false)\b/g,'<b class="kw">$1</b>').replace(/\b(Task|Payment|Result|Status|RetryPolicy|string|bool)\b/g,'<b class="type">$1</b>');
let current, config={}, past=[], busy=false, timer;
$("#config").innerHTML=icon("Plug",17)+"Connections";
$("#config").setAttribute("aria-label","Connections");
$("#new").innerHTML=icon("Plus",18)+"New review";

function popup(title,html){
  modal.innerHTML=`<div class="spread"><h2 id="dialogtitle">${e(title)}</h2><button aria-label="Close" class="close" data-act="close">${icon("X",20)}</button></div>${html}`;
  if(!modal.open) modal.showModal();
}
function message(txt){
  clearTimeout(timer);
  $("#status").textContent=txt;
  $("#status").hidden=false;
  timer=setTimeout(()=>$("#status").hidden=true,3200);
}
async function api(path,data){
  const result = await fetch("/api/"+path,data ? {method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(data)} : {});
  const body=await result.json();
  if(!result.ok) throw Error(body.detail||"Request failed.");
  return body;
}
function selectNav(action){
  document.querySelectorAll("nav button").forEach(b=>b.classList.toggle("active",b.dataset.act===action));
}
function finding(a){
  return `<section class="finding">
    <div class="row">${pill(a.severity,"bad")}<h3>${e(a.title)}</h3></div>
    <p>${e(a.reason)}</p>
    <div class="spread"><div class="row">
    ${btn("check:"+a.criterion,icon("ListChecks",15)+" "+e(current.key)+" · AC "+a.criterion,"link")}
    ${a.evidence?btn("source:"+a.evidence,icon("FileCode2",15)+" "+e(filename(current.context.find(s=>s.id===a.evidence).path))+":"+a.source_line,"link"):""}
    </div>${a.suggestion?btn("suggest:"+a.criterion,"View fix "+icon("ArrowRight",15),"link"):""}</div>
    </section>`;
}
function diff(file,idx){
  const issues=current.findings.filter(f=>f.path===file.path);
  const count=type=>file.rows.filter(r=>r.kind===type).length;
  const rows=file.rows.map(r=>{
    if(r.kind==="hunk")return `<div class="line hunk">${e(r.text)}</div>`;
    const found=issues.filter(f=>f.line===r.new);
    return `<div class="line ${r.kind} ${found.length?"target":""}" ${r.new?`id="l-${idx}-${r.new}"`:""}><span>${r.old??""}</span><span>${r.new??""}</span><span>${r.kind==="add"?"+":r.kind==="del"?"−":""}</span><div>${code(r.text)}</div></div>${found.map(finding).join("")}`;
  }).join("");
  return `<details class="card file" ${(!idx||issues.length)?"open":""}><summary class="filehead">${icon("ChevronDown",15)}${icon("FileCode2",17)}<span>${e(file.path)}</span>
  <span class="row"><b class="plus">+${count("add")}</b><b class="minus">−${count("del")}</b></span></summary>
  <div class="diff"><div class="code">${rows}</div></div></details>`;
}
const resize=new ResizeObserver(entries=>{
  for(const x of entries)x.target.style.setProperty("--panel",x.contentRect.width+"px");
});
function draw(r){
  current=r;
  selectNav("workspace");
  resize.disconnect();
  const met=r.checks.filter(c=>c.status==="met").length;
  const gaps=r.findings.length, unknown=r.checks.length-met-gaps;
  const sample=["demo","fixed"].includes(r.source);
  const status=gaps?gaps+" requirement gap"+(gaps>1?"s":""):unknown?"Manual review needed":"No gap identified in supplied checks";
  const explain=gaps?(gaps===1?r.findings[0].title:"Open the highlighted lines to review each finding."):unknown?"Some requirements lack evidence.":"Review the cited lines before merging.";
  const stats=[["Assessed as met",met+" / "+r.checks.length],["Files changed",r.files.length],["Sources retrieved",r.context.length]];
  const glyph={met:"CircleCheck",gap:"CircleX",unknown:"CircleHelp"};
  const sources=r.context.map(s=>btn("source:"+s.id,icon("FileCode2")+`<span>${e(filename(s.path))}</span><small>L${s.start}–${s.end}</small>`+icon("ChevronRight",14),"context")).join("");
  main.innerHTML=`<div class="breadcrumb row">${icon("FolderGit2",17)}<b>${e(r.repo)}</b>${icon("ChevronRight",14)}Pull requests ${icon("ChevronRight",14)} #${r.number} ${pill(sample?(r.source==="fixed"?"Fixed sample":"Sample PR"):r.source==="github"?"GitHub":"Imported","purple")}</div>
    <div class="spread hero"><div><h1>${e(r.title)} <span>#${r.number}</span></h1>
    <div class="row dim meta">${icon("GitBranch",15)}<span class="branch">${e(r.branch)}</span>${icon("ArrowRight",14)}<span class="branch">${e(r.target)}</span><i class="dot"></i>${e(r.engine)}<i class="dot"></i>${r.retrieval==="Off"?"Diff only":e(r.retrieval)+" retrieval"}</div></div>
    <div class="row">${btn("export",icon("Download")+" Export")}${sample?btn("switch",icon(r.source==="fixed"?"RotateCcw":"Play")+(r.source==="fixed"?"Review original":"Test the fix"),"primary"):r.source==="github"&&r.repository_id?btn("rerun",icon("RefreshCw")+" Review latest revision","primary"):btn("new",icon("Plus")+" Import","primary")}</div></div>
    ${r.warnings.map(note).join("")}
    ${r.source==="github"?note(r.repository_id?"Review latest revision fetches current PR and ticket data. History opens the saved report.":"This older report has no stored GitHub repository ID. Start a new import to review the latest revision."):""}
    <div class="spread card summary"><div class="result"><div class="mark ${gaps?"bad":unknown?"":"good"}">${icon(gaps?"CircleAlert":unknown?"CircleHelp":"CircleCheck",24)}</div><div><h2>${status}</h2><p>${e(explain)}</p></div></div>
    <div class="stats">${stats.map(([label,count])=>`<div class="stat"><b>${count}</b><small>${label}</small></div>`).join("")}</div></div>
    <div class="grid"><section><div class="spread section"><h2 class="row">${icon("CodeXml",19)} Changed files <span class="count">${r.files.length}</span></h2>
    ${btn("collapse","Collapse all","link")}</div>${r.files.map(diff).join("")}</section>
    <aside><section class="card side"><h2 class="row">${icon("ListChecks",19)} Jira requirements</h2>
    <button data-act="ticket" class="link ticket"><svg width="16" height="16" viewBox="0 0 16 16"><path fill="#276bdf" d="M8 0 16 8 8 16 0 8z"/><path fill="#fff" d="m8 5 3 3-3 3-3-3z"/></svg>${e(r.key)} ${icon("ArrowUpRight",14)}</button>
    <h3>${e(r.summary)}</h3>
    <div class="rule"></div><div class="spread mini"><span>Supplied checks</span><span>${met} of ${r.checks.length} assessed as met</span></div>
    <div class="segments">${r.checks.map(c=>`<div class="${c.status}"></div>`).join("")}</div>
    ${r.checks.map(c=>btn("check:"+c.criterion,icon(glyph[c.status],17)+e(c.label),"check "+c.status)).join("")}</section>
    <section class="card side"><h2 class="row">${icon("Layers",18)} Repository context <span class="count">${r.context.length}</span></h2>
    <p class="tip">${r.retrieval==="Off"?"Retrieval was disabled.":`${e(r.retrieval)} selected ${r.context.length} excerpts from ${r.indexed} supplied source files. Coverage is limited to the retrieved excerpts and diff.`}</p>
    ${sources}${sample?`<div class="rule"></div>`+btn("toggle",icon("Workflow")+(r.retrieval==="Off"?"Review with context":"Compare without context"),"link"):""}</section>
    <p class="tip">${r.engine==="Sample rules"?"This sample uses local payment rules. No AI request was made.":r.engine==="Evidence only"?"Evidence only. No model was called.":"Line references are checked automatically. Verify the reasoning before you act."}</p>
    ${r.head?`<small>Base ${e(r.base.slice(0,8))} · Head ${e(r.head.slice(0,8))}</small>`:""}</aside></div>`;
  document.querySelectorAll(".file").forEach(x=>resize.observe(x));
}


async function run(input, endpoint="reviews"){
  if(busy)return;
  busy=true;
  const submit=$("#start");
  if(submit){submit.disabled=true;submit.textContent="Reviewing…"}
  try{
    let report;
    if(offline){
      report=offline[input.source+(input.use_context?"":"Off")];
      past.unshift(report);
    }else report=await api(endpoint,input);
    modal.close();
    draw(report);
    window.scrollTo(0,0);
    message(offline?"Sample report loaded":"Review saved locally");
  }catch(err){
    if(modal.open && $("#error"))$("#error").innerHTML=note(err.message);
    else popup("Review could not run",note(err.message));
  }finally{
    busy=false;
    if(submit){submit.disabled=false;submit.textContent="Run review"}
  }
}

async function start(){
  const template=offline?null:await api("example");
  popup("New review",`<form id="review-form">
  <label for="mode">Input</label><select id="mode">
  <option value="demo">Sample PR · duplicate payments</option><option value="fixed">Sample PR · corrected guard</option>
  ${offline?"":'<option value="manual">Paste a PR, ticket and source files as JSON</option><option value="github">Import from GitHub and Jira Cloud</option>'}</select>
  <p id="description"></p>
  <div hidden id="remote"><label for="number">Pull request number</label><input type="number" id="number" min="1" placeholder="142"></div>
  <div hidden id="manual"><label for="data">Review input</label><textarea id="data" spellcheck="false" rows="10">${e(JSON.stringify(template,null,2))}</textarea></div>
  <label class="row"><input id="context" type="checkbox" checked> Retrieve repository context</label>
  ${offline?'<p>Offline walkthrough · Choose one of four saved reports. Use the Python app to run a new analysis.</p>':`<label class="row"><input id="ai" type="checkbox" ${config.gemini?"":"disabled"}> Send ticket, diff and retrieved code to Gemini</label>
  <p class="tip" id="aihelp"></p>`}
  <div id="error" role="alert"></div><div class="rule"></div>
  <div class="spread"><button type="button" data-act="close">Cancel</button><button class="primary" id="start">Run review</button></div></form>`);
  function settings(){
    const mode=$("#mode").value;
    $("#manual").hidden=mode!=="manual";
    $("#remote").hidden=mode!=="github";
    $("#number").required=mode==="github";
    $("#description").textContent=mode==="github"?(config.github&&config.jira?
      "Read "+config.repo+" and the linked Jira ticket. The PR title or branch must contain a single issue key.":
      "Configure GitHub and Jira in .env and restart first."):
      mode==="manual"?"Replace the sample JSON below. Sources should contain code from the base revision.":
      "Compare the original payment guard with a version that respects the retry policy.";
    if(!offline)$("#aihelp").textContent=($("#ai").checked?"Only send code you have permission to share.":(["demo","fixed"].includes(mode)?"Uses local sample rules.":"Without AI, imports are for evidence inspection only."))+(config.gemini?"":" Gemini is not configured.");
  }
  settings();
  $("#mode").onchange=settings;
  if(!offline)$("#ai").onchange=settings;
  $("#review-form").onsubmit=event=>{
    event.preventDefault();
    const source=$("#mode").value;
    const input={source,use_context:$("#context").checked,use_ai:!!$("#ai")?.checked};
    if(source==="github")input.number=Number($("#number").value);
    if(source==="manual"){
      try{input.data=JSON.parse($("#data").value)}
      catch{ $("#error").innerHTML=note("Check the JSON syntax.");return; }
    }
    run(input);
  };
}
async function historyView(){
  const list=offline?past:await api("reviews");
  selectNav("history");
  main.innerHTML=`<h1>Review history</h1><p class="dim">${offline?"Sample reports opened in this session.":"The last 30 reviews on this computer."}</p><br>
  <section class="card">${list.map((r,i)=>btn("open:"+i,`<span>${e(r.title)} #${r.number}<small>${e(r.repo)} · ${e(r.engine)} · ${e(r.source)} ${offline?"":"· "+new Date(r.created).toLocaleString()}</small></span>`+pill((r.issues??r.findings.length)+" gaps"),"record")).join("")||'<p class="empty">No saved reviews yet. Run a review or test the sample fix to save your first result.</p>'}</section>`;
  if(!offline) past=list;
}
function connections(){
  if(offline)return popup("Offline walkthrough","<p>These four reports come from the local review engine. Run the full project for GitHub, Jira Cloud, JSON input and optional Gemini reviews.</p>");
  popup("Connections",`<p>Credentials stay on the server. Status reflects settings in your local .env file. No connection test has run.</p>`+
    [["GitHub",config.repo||"GITHUB_REPO · GITHUB_TOKEN (optional)",config.github],["Jira Cloud","JIRA_SITE · JIRA_EMAIL · JIRA_TOKEN",config.jira],["Gemini","GEMINI_API_KEY · GEMINI_MODEL",config.gemini],["Local embeddings","EMBEDDING_MODEL_DIR",config.embeddings]].map(([name,desc,ready])=>
      `<div class="rule"></div><div class="spread"><b>${name}</b>${pill(ready?"Configured":"Not set",ready?"good":"")}</div><small>${e(desc)}</small>`).join("")+
    "<p>Restart the app after changing settings. Reviews are read-only and never post comments.</p>");
}
async function action(button){
  const [a,id]=button.dataset.act.split(":");
  const r=current;
  if(a==="close")return modal.close();
  if(busy)return;
  if(a==="connect")return connections();
  if(a==="workspace")return draw(current);
  if(a==="new")return start();
  if(a==="history")return historyView();
  if(a==="open")return draw(offline?past[id]:await api("reviews/"+past[id].id));
  if(a==="collapse"){
    const files=[...document.querySelectorAll("details")];
    const expand=!files.some(x=>x.open);
    files.forEach(x=>x.open=expand);
    button.textContent=expand?"Collapse all":"Expand all";
  }
  if(a==="rerun"){
    if(r.engine==="Gemini"&&!confirm("Send the latest PR, current ticket and retrieved code to Gemini?"))return;
    return run({}, "reviews/"+encodeURIComponent(r.id)+"/latest");
  }
  if(["switch","toggle"].includes(a)){
    const input={source:a==="switch"?(r.source==="fixed"?"demo":"fixed"):r.source,number:r.number,
      use_context:a==="toggle"?r.retrieval==="Off":r.retrieval!=="Off",use_ai:r.engine==="Gemini"};
    if(input.use_ai&&!confirm("Send this review to Gemini again?"))return;
    const label=button.innerHTML;
    button.textContent="Reviewing…";
    try{await run(input)}finally{if(button.isConnected)button.innerHTML=label}
  }
  if(a==="ticket")popup(r.key,`<h3>${e(r.summary)}</h3><p>${e(r.description)}</p><ol>${r.criteria.map(c=>`<li>${e(c)}</li>`).join("")}</ol>`);
  if(a==="source"){
    const s=r.context.find(x=>x.id===id);
    const lines=r.checks.filter(c=>c.evidence===id).map(c=>c.source_line);
    const revision=s.revision || (s.side==="head"?r.head:r.base);
    const origin=s.side==="head"?"Proposed revision":"Historical base context";
    popup(filename(s.path),`<p>${e(s.path)} · ${origin}${revision?" · "+e(revision):""}</p><pre>${s.text.split("\n").map((l,i)=>{
      const num=i+s.start,line=String(num).padStart(3)+"  "+e(l);
      return lines.includes(num)?`<mark>${line}</mark>`:line;
    }).join("\n")}</pre>`+(lines.length?"<small>Highlighted lines are cited in the review.</small>":""));
  }
  const c=r.checks[Number(id)-1];
  if(a==="check")popup("Acceptance criterion "+id,`<h3>${e(c.label)}</h3>${pill({gap:"Potential gap",met:"Assessed as met",unknown:"Unverified"}[c.status],c.status==="met"?"good":c.status==="gap"?"bad":"")}<p>${e(c.reason)}</p>`+
    (c.path?btn("line:"+id,e(filename(c.path))+":"+c.line+" "+icon("ArrowRight"),"link"):""));
  if(a==="line"){
    modal.close();
    const line=$("#l-"+r.files.findIndex(f=>f.path===c.path)+"-"+c.line);
    line.closest("details").open=true;
    line.scrollIntoView({block:"center"});line.classList.add("flash");
    setTimeout(()=>line.classList.remove("flash"),2200);
  }
  if(a==="suggest"){
    popup("Suggested change",`<p>${e(c.path)} · Line ${c.line}</p><div class="fix">${code(c.suggestion)}</div><p>Check this suggestion against your tests. No repository files will be changed.</p>`+
      (r.source==="demo"&&r.engine==="Sample rules"?btn("switch",icon("Play")+" Test the fix","primary"):""));
  }
  if(a==="export"){
    const url=URL.createObjectURL(new Blob([JSON.stringify(r,null,2)],{type:"application/json"}));
    const link=document.createElement("a");link.href=url;link.download="review-"+r.number+".json";link.click();
    setTimeout(()=>URL.revokeObjectURL(url),2000);
  }
}
document.addEventListener("click",event=>{
  const b=event.target.closest("button[data-act]");
  if(b)action(b).catch(err=>popup("Action failed",note(err.message)));
});
async function init(){
  if(offline){draw(offline.demo);past=[offline.demo];return}
  config=await api("config");
  draw(await api("demo"));
}
init().catch(err=>{main.innerHTML=note("Could not load the review. Start the local server. "+err.message)});

