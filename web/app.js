"use strict";
const $ = selector => document.querySelector(selector);
const main = $("#main"), modal = $("#dialog");
const offline = window.reviewSnapshot;
const escapeHTML = value => String(value??"").replace(/[&<>"']/g, c=>({
  "&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"
})[c]);
const e = escapeHTML;
const icon = (name,n=16) => `<svg aria-hidden="true" width="${n}" height="${n}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${paths[name]}</svg>`;
const pill = (label, cls="")=>`<span class="pill ${e(cls)}">${e(label)}</span>`;
const btn = (action,label,cls="")=>`<button class="${e(cls)}" data-act="${e(action)}">${label}</button>`;
const filename = path => path.split("/").pop();
const note = text => `<div class="notice">${e(text)}</div>`;
const code = txt => e(txt).replace(/\b(public|private|async|var|await|if|return|null|class|new|void|const|def|let|function|else|true|false)\b/g,'<b class="kw">$1</b>').replace(/\b(Task|Payment|Result|Status|RetryPolicy|string|bool)\b/g,'<b class="type">$1</b>');
let current, config={}, past=[], busy=false, timer, navigation=0;
const plural=(n,unit)=>n+" "+unit+(n===1?"":"s");
const isPrepared=r=>!!r.availability && !r.checks;
const isPersistent=r=>isPrepared(r)||r.workflow==="persistent";
const isSaved=r=>!offline && !!r.id && r.source==="github" && (!isPersistent(r)||r.status==="completed");
const sideName=side=>side==="head"?"After change (Head)":side==="base"?"Before change (Base)":"Side unavailable";
const consentText="Gemini is an external AI provider. This sends the Jira ticket, acceptance criteria, PR changes and relevant repository code. API charges may apply.";
const indexingText="ReviewIQ reads GitHub and Jira and stores indexed code locally, even with AI off.";
$("#config").innerHTML=icon("Plug",17)+"Connections";
$("#config").setAttribute("aria-label","Connections");
$("#new").innerHTML=icon("Plus",18)+"New review";

function popup(title,html){
  modal.innerHTML=`<div class="spread"><h2 id="dialogtitle" tabindex="-1">${e(title)}</h2>${busy?"":`<button aria-label="Close" class="close" data-act="close">${icon("X",20)}</button>`}</div>${html}`;
  if(!modal.open) modal.showModal();
  modal.scrollTop=0;
  $("#dialogtitle")?.focus();
}
modal.oncancel=event=>{ if(busy)event.preventDefault() };
function message(txt){
  clearTimeout(timer);
  $("#status").textContent=txt;
  $("#status").hidden=false;
  timer=setTimeout(()=>$("#status").hidden=true,3200);
}

const errors={
  INVALID_REQUEST:"Check the pull request number and review options.",
  INPUT_CONFIGURATION:"Check GitHub and Jira in Connections. Configure both on the server.",
  INVALID_INPUTS:"Check the PR number, linked Jira issue and patch. This review needs a complete text diff.",
  DATABASE_CONFIGURATION:"Set up PostgreSQL for indexed reviews.",
  LOCAL_CONFIGURATION:"Check the local database and indexing settings.",
  DATABASE_UNAVAILABLE:"PostgreSQL is unavailable. Check the local knowledge base.",
  MODEL_UNAVAILABLE:"The local embedding model is unavailable. Check the CPU environment and model files.",
  INDEX_CONFLICT:"The knowledge base could not verify source or embedding coverage.",
  SNAPSHOT_CONFLICT:"The stored snapshot does not match the required GitHub source.",
  REPOSITORY_MISMATCH:"The configured repository does not match this pull request.",
  REVISION_CONFLICT:"The PR or its comparison changed. Check the current revision.",
  STALE_REVIEW:"The PR changed during generation. ReviewIQ discarded the result.",
  RECHECK_FAILED:"The current PR revision could not be confirmed. ReviewIQ discarded the result.",
  EVIDENCE_CONFLICT:"ReviewIQ could not verify the changed lines against the pinned revisions.",
  MANDATORY_INCOMPLETE:"Required changed-code evidence is missing.",
  ACQUISITION_FAILED:"GitHub did not supply a complete, verifiable source snapshot.",
  GEMINI_CONFIGURATION:"Check the Gemini connection and model settings.",
  PROMPT_CONFIGURATION:"Check the local AI request size limits.",
  INVALID_GENERATION:"Gemini returned an incomplete or invalid assessment.",
  GENERATION_FAILED:"The Gemini request failed.",
  HISTORY_FAILED:"Gemini finished, but ReviewIQ could not save the review. Check local storage before considering another paid request.",
  PREPARATION_FAILED:"ReviewIQ could not prepare the evidence.",
  PROVIDER_FAILED:"GitHub or Jira could not supply the review inputs."
};
function requestFailure(body,status,ai){
  const code=body?.code, provider=body?.provider_error;
  const name=["GitHub","Jira","Gemini"].includes(provider?.provider)?provider.provider:null;
  const advice={
    authentication:"Check the configured credentials.",permission:"Check access permissions.",
    quota:"Check API quota and billing.",rate_limit:"The rate limit was reached.",
    timeout:"The request timed out.",delivery_unknown:"Delivery is uncertain.",
    invalid_request:"Check the request size and provider settings.",response_limit:"The reply exceeded the size limit.",
    network:"Check provider connectivity.",upstream:"The service is temporarily unavailable."
  };
  let detail=Object.hasOwn(errors,code)?errors[code]:({
    409:"The saved review or repository identity could not be verified.",
    422:"Check the review input, PR number and configured connections.",
    413:"The review input exceeds the size limit.",404:"The saved review is unavailable."
  }[status]||"The review service could not complete the request.");
  if(name && code!=="INVALID_GENERATION"){
    const reason=Object.hasOwn(advice,provider.category)?advice[provider.category]:"Check the resource and connection.";
    detail=name+" request failed"+(Number.isInteger(provider.status)?" (HTTP "+provider.status+")":"")+". "+reason;
  }
  if(ai && code!=="HISTORY_FAILED"){
    const prevented=body?.generation!=="discarded" && name!=="Gemini" &&
      (name || Object.hasOwn(errors,code) && !["GENERATION_FAILED","INVALID_GENERATION"].includes(code));
    detail+=prevented?" AI generation did not start.":" A Gemini request may have been processed. Check usage and history before submitting again.";
  }
  const error=new ReviewError(detail);
  error.unsaved=code==="HISTORY_FAILED";
  return error;
}

class ReviewError extends Error {}
async function api(path,data,ai=false){
  let result,body;
  try{
    const headers={"Content-Type":"application/json"};
    if(ai)headers["X-ReviewIQ-Single-Attempt"]="1";
    result=await fetch("/api/"+path,data ? {method:"POST",headers,body:JSON.stringify(data)} : {});
    body=await result.json();
  }catch{
    throw new ReviewError(data?"Connection interrupted. Processing may continue on the server. Check history"+(ai?" and Gemini usage":"")+" before submitting again.":"Could not reach the local review service.");
  }
  if(!result.ok)throw requestFailure(body,result.status,ai);
  return body;
}

function selectNav(action){
  document.querySelectorAll("nav button").forEach(b=>b.classList.toggle("active",b.dataset.act===action));
}
function references(check){
  if(Array.isArray(check.evidence))return check.evidence;
  // Older reports could store one trimmed excerpt quote or just an anchor.
  const doc=current.context.find(s=>s.id===check.evidence);
  return doc&&check.source_line?[{...doc,line:check.source_line,quote:check.quote,source_type:"repository"}]:[];
}
function evidencePanel(c,issue){
  const refs=references(c), legacy=!Array.isArray(c.evidence);
  const location=issue?.placement==="summary"?{}:issue?.path?issue:c;
  let html=legacy && c.status!=="unknown"?note("Historical assessment. Earlier reviews could accept a location alone."):"";
  if(location.path)html+=btn("line:"+c.criterion,(issue?"Inline finding":"Saved location")+" · "+e(filename(location.path))+":"+e(location.line)+" "+icon("ArrowRight"),"link");
  if(issue?.placement==="summary")html+=note("Summary finding · No inline comment was placed."+(issue.placement_reason?" "+issue.placement_reason:""));
  if(!refs.length)return html+"<p>No verified source quotations available.</p>";
  html+="<h3>"+(legacy?"Saved citation":"Verified source references")+"</h3>";
  html+=refs.map((ref,i)=>{
    const repo=ref.source_type==="repository";
    const origin=ref.side==="head"?"Proposed":ref.side==="base"?"Historical":"Side unavailable";
    const kind={add:"Added",same:"Unchanged",del:"Deleted",excerpt:"Excerpt"}[ref.kind];
    const label=ref.ref_id?e(ref.ref_id)+" · "+e(kind)+" · ":"";
    const link=repo?"source:"+ref.id:"line:"+c.criterion+":"+i;
    return `<section class="citation"><small>${label}${e(ref.id)} · ${repo?"Repository excerpt":"Diff"} · ${origin} · ${sideName(ref.side)} · ${e(ref.revision||"Revision unavailable")}</small>
      ${btn(link,e(ref.path)+":"+e(ref.line)+" "+icon("ArrowRight",14),"link")}<pre tabindex="0">${e(ref.quote)}</pre></section>`;
  }).join("");
  return html+"<p>Matching source references do not prove the reasoning is correct.</p>";
}
function finding(a){
  const refs=references(current.checks[a.criterion-1]).filter(ref=>ref.source_type==="repository");
  return `<section class="finding">
    <div class="row">${pill(a.severity,"bad")}${pill(a.placement==="summary"?"Summary finding":"Inline finding")}<h3>${e(a.title)}</h3></div>
    <p>${e(a.reason)}</p>
    <div class="spread"><div class="row">
    ${btn("check:"+a.criterion,icon("ListChecks",15)+" "+e(current.key)+" · AC "+e(a.criterion),"link")}
    ${refs.map(ref=>btn("source:"+ref.id,icon("FileCode2",15)+" "+e(filename(ref.path))+":"+e(ref.line),"link")).join("")}
    </div>${a.suggestion?btn("suggest:"+a.criterion,"View fix "+icon("ArrowRight",15),"link"):""}</div>
    </section>`;
}
function diff(file,idx){
  const issues=current.findings.filter(f=>(f.placement==="inline"||(!f.placement&&!isPersistent(current)))&&f.path===file.path);
  const count=type=>file.rows.filter(r=>r.kind===type).length;
  const rows=file.rows.map(r=>{
    if(r.kind==="hunk")return `<div class="line hunk">${e(r.text)}</div>`;
    const found=r.kind==="add"?issues.filter(f=>f.line===r.new):[];
    return `<div class="line ${e(r.kind)} ${found.length?"target":""}" ${r.new?`id="l-${idx}-${e(r.new)}"`:`id="old-${idx}-${e(r.old)}"`}><span>${e(r.old)}</span><span>${e(r.new)}</span><span>${r.kind==="add"?"+":r.kind==="del"?"−":""}</span><div>${code(r.text)}</div></div>${found.map(finding).join("")}`;
  }).join("");
  return `<details class="card file" ${(!idx||issues.length)?"open":""}><summary class="filehead">${icon("ChevronDown",15)}${icon("FileCode2",17)}<span>${file.previous_path?e(file.previous_path)+" → ":""}${e(file.path)}</span>
  <span class="row"><b class="plus">+${count("add")}</b><b class="minus">−${count("del")}</b></span></summary>
  <div class="diff" tabindex="0" role="region" aria-label="Changes in ${e(file.path)}"><div class="code">${rows}</div></div></details>`;
}
const resize=new ResizeObserver(entries=>{
  for(const x of entries)x.target.style.setProperty("--panel",x.contentRect.width+"px");
});
function diagnosticsPanel(d,nested=false){
  if(!d || d.received==null || !Array.isArray(d.missing))return "";
  const criteria=ids=>ids?.length?ids.map(id=>"AC "+e(id)).join(", "):"None";
  const evidenceErrors={
    INVALID_EVIDENCE_ID:"ID was not issued for this review",
    DUPLICATE_EVIDENCE_ID:"ID repeated within this assessment",
    SOURCE_UNAVAILABLE:"Source unavailable",
    SOURCE_MISMATCH:"Repository or source identity changed",
    ORIGINAL_SOURCE_MISMATCH:"Source text changed",
    REVISION_MISMATCH:"Wrong revision or side",
    HISTORICAL_ONLY:"Only historical lines cited",
    MISSING_EVIDENCE:"No supporting lines cited"
  };
  const issue=x=>`<code>${e(x.code)}</code>${evidenceErrors[x.code]?" · "+e(evidenceErrors[x.code]):""}${x.mismatch?" · "+e(x.mismatch):""} · ${e(x.field)} (expected ${e(x.expected_type)}, received ${e(x.received_type)})`;
  const tokens=Object.entries(d.token_usage||{}).map(([key,n])=>e(key)+" "+e(n)).join(" · ");
  const body=`<div class="diagnostic-body">
      <div class="row">${pill(d.received+" received")}${pill(d.accepted+" accepted","good")}${pill(d.rejected+" rejected",d.rejected?"bad":"")}${pill(d.missing.length+" missing")}</div>
      <p>Accepted counts met and gap results that passed validation. Missing means no item had that valid criterion ID.</p>
      <dl>
        ${d.catalog_size!=null?`<dt>Evidence catalog</dt><dd>${e(d.catalog_size)} unique lines</dd>`:""}
        <dt>Model reported unknown</dt><dd>${criteria(d.model_unknown)}</dd>
        <dt>Missing assessments</dt><dd>${criteria(d.missing)}</dd>
        <dt>Rejected criteria</dt><dd>${criteria(d.rejected_criteria)}</dd>
        ${d.summary_findings?.length?`<dt>Summary placements</dt><dd>${d.summary_findings.map(x=>"AC "+e(x.criterion)+" · "+e(x.code)).join(", ")}</dd>`:""}
        ${d.superseded?.length?`<dt>Invalidated by duplicates</dt><dd>${criteria(d.superseded)}</dd>`:""}
      </dl>
      ${d.retrieval?.selections?`<h3>Repository retrieval</h3>
      <p>${e(d.retrieval.strategy)} · ${e(d.retrieval.characters)} source characters. Matches are heuristic. They cannot confirm dependencies or requirement satisfaction.</p>
      <ul>${d.retrieval.selections.map(s=>`<li>${btn("source:"+s.id,e(s.id),"link")} · ${s.reasons.map(reason=>e(reason.replaceAll("_"," "))).join(", ")}${s.criteria.length?" · "+criteria(s.criteria):""}</li>`).join("")}</ul>`:""}
      ${d.rejected && d.rejections && d.breakdown?`<h3>Rejection breakdown</h3>
      <div class="row">${Object.entries(d.breakdown).map(([key,n])=>pill(key+" × "+n)).join("")}</div>
      <ul>${d.rejections.map(x=>`<li>Index ${e(x.assessment_index)} · ${x.criterion==null?"Unassigned":"AC "+e(x.criterion)} · ${e(x.stage)}<br>${[x,...(x.additional_errors||[])].map(issue).join("<br>")}</li>`).join("")}</ul>
      <small>Response indices start at zero. Counts use the first error per rejected item.${d.omitted?" "+e(d.omitted)+" further items omitted.":""}</small>`:""}
      <p>Model ${e(d.model||"unavailable")} · Prompt ${e(d.prompt_version)} · Finish reason ${e(d.finish_reason||"unavailable")}</p>
      <small>${tokens||"Token usage unavailable"}</small>
    </div>`;
  const label=`Review diagnostics · ${e(d.rejected)} rejected`;
  return nested?`<h3>${label}</h3>${body}`:`<details class="card diagnostics"><summary>${label}</summary>${body}</details>`;
}

function unknownOrigin(d,id){
  if(!d)return "";
  if(d.model_unknown?.includes(id))return "Gemini reported unknown.";
  if(d.missing?.includes(id))return "No assessment had this criterion ID.";
  if(d.rejected_criteria?.includes(id))return "Validation rejected the assessment. See Review diagnostics.";
  return "";
}


const limits={
  MANDATORY_INCOMPLETE:"Required changed lines are missing. Check the diff manually.",
  UNREPRESENTED_CHANGES:"The patch does not cover every changed path.",
  SUPPORT_UNAVAILABLE:"Some supporting code could not be retrieved.",
  INCOMPLETE_COVERAGE:"The repository index has incomplete embedding coverage.",
  MODEL_INCOMPATIBLE:"The indexed embeddings are incompatible with the local model.",
  MODEL_UNAVAILABLE:"The local embedding model is unavailable.",
  PROVIDER_UNAVAILABLE:"The local embedding model is unavailable.",
  DATABASE_UNAVAILABLE:"PostgreSQL could not supply supporting evidence.",
  ENCODING_FAILED:"The local model could not process this query.",
  RETRIEVAL_UNAVAILABLE:"Repository search was unavailable.",
  SUPPORT_NOT_RUN:"Supporting search did not run.",
  NO_MATCHES:"A search returned no matches. This alone cannot establish a gap.",
  NO_CITABLE_SUPPORT:"No citable supporting lines were selected.",
  BUDGET_EXHAUSTED:"Some evidence exceeded the context size limit.",
  SURROUNDING_TRUNCATED:"Some surrounding lines were omitted.",
  INPUT_LIMITATIONS:"The supplied review inputs have limitations.",
  NO_CITABLE_EVIDENCE:"No verified lines are available to cite.",
  HISTORICAL_ONLY:"Only historical evidence is available.",
  OVERSIZED_LINES:"Some source lines exceeded the indexing limit.",
  NO_CHUNKS:"No indexable code was available.",
  PROMPT_BUDGET_EXCEEDED:"The complete AI request exceeded the configured size limit.",
  AI_DISABLED:"AI generation was disabled."
};
const limitation=code=>Object.hasOwn(limits,code)?limits[code]:"";
const coverage=r=>r.availability||r.diagnostics?.availability;
const scopeOf=r=>r.mandatory_complete===false?"incomplete":coverage(r)?.scope||r.preparation_status;
function unknownReason(r,c){
  if(isPrepared(r)||r.generation?.status==="skipped"){
    if(scopeOf(r)==="incomplete")return "Missing changed lines prevent assessment.";
    return limitation(r.generation?.reason)||"AI assessment was disabled.";
  }
  const d=r.diagnostics, item=d?.outcomes?.find(o=>o.criterion===c.criterion);
  if(item?.origin==="rejected"){
    const codes=item.rejection_codes||[];
    if(codes.includes("HISTORICAL_ONLY"))return "Only before-change code was cited. Proposed behavior is unverified.";
    if(codes.includes("MISSING_EVIDENCE"))return "The assessment lacked supporting citations.";
    if(codes.includes("DUPLICATE_CRITERION"))return "Gemini returned duplicate assessments.";
    return "The assessment failed validation. Check its evidence manually.";
  }
  if(item?.origin==="model_unknown")return "Gemini could not verify this requirement.";
  if(item?.origin==="missing")return "Gemini returned no assessment for this requirement.";
  if(r.engine==="Evidence only")return "AI assessment was disabled.";
  return unknownOrigin(d,c.criterion);
}

function supportText(side){
  if(!side)return "Unavailable";
  if(side.status==="ok"){
    const count=plural(side.selected_evidence,"line");
    return (side.selected_evidence?count+" selected":"No citable lines")+
      (side.omitted_lines?" · "+side.omitted_lines+" omitted":"");
  }
  if(side.status==="empty")return "No matches";
  if(side.status==="not_run")return "Search skipped";
  return limitation(side.status?.toUpperCase())||"Search unavailable";
}

function supportRow(c){
  return `<tr><th scope="row">AC ${e(c.criterion)}</th><td>${e(supportText(c.base))}</td><td>${e(supportText(c.head))}</td></tr>`;
}
function coverageRows(a){
  if(!a?.criteria?.length)return "";
  return `<table class="coverage-list" aria-label="Supporting evidence by requirement"><thead>
      <tr><th>Check</th><th>Before change (Base)</th><th>After change (Head)</th></tr></thead>
    <tbody>${a.criteria.map(supportRow).join("")}</tbody></table><p class="tip">A line can support several checks. Search matches alone cannot verify a requirement.</p>`;
}
function reviewDetails(r){
  const a=coverage(r), d=r.diagnostics, prep=isPrepared(r);
  if(!isPersistent(r))return diagnosticsPanel(d);
  const values=[
    ["Workflow","Persistent"],["Retrieval",prep?r.retrieval?.strategy:r.retrieval],
    ["Top-K",prep?r.retrieval?.top_k:r.top_k],["Gemini model",d?.model],
    ["Target branch tip",r.target_tip],["Comparison base",r.comparison_base||r.base],["PR head",r.head],
    ["Mandatory changes",r.mandatory_complete===true?"Complete":r.mandatory_complete===false?"Incomplete":null],
    ["Changed lines included",a?.mandatory_selected],["Verified base lines",a?.verified_base],
    ["Verified head lines",a?.verified_head],["Evidence scope",a?.scope]
  ];
  const warnings=[...new Set([...(a?.reason_codes||[]),...(r.warnings||[])].map(limitation).filter(Boolean))];
  const affected=(a?.affected||[]).map(item=>item.path||
    item.coordinates?.map(([side,path,line])=>sideName(side)+" · "+path+":"+line).join(", ")).filter(Boolean);
  return `<details class="card diagnostics review-details"><summary>Review details</summary>
    <div class="diagnostic-body"><dl>${values.filter(([,v])=>v!=null).map(([k,v])=>`<dt>${k}</dt><dd>${e(v)}</dd>`).join("")}</dl>
    ${[...warnings,...affected].map(note).join("")}
    ${prep?"":coverageRows(a)}
    ${!prep?r.checks.filter(c=>c.status==="unknown").map(c=>`<p>AC ${e(c.criterion)} · ${e(unknownReason(r,c)||c.reason||"Unverified")}</p>`).join(""):""}
    ${d?diagnosticsPanel(d,true):""}</div></details>`;
}
function headerFor(r, title, actions){
  const prep=isPrepared(r), sample=["demo","fixed"].includes(r.source);
  const mode=prep?"AI assessment off":r.generation?.status==="skipped"?"AI skipped":r.engine;
  const workflow=isPersistent(r)?"Persistent":sample?"Sample":"Classic";
  const branch=r.branch?`${icon("GitBranch",15)}<span class="branch">${e(r.branch)}</span>${icon("ArrowRight",14)}<span class="branch">${e(r.target)}</span><i class="dot"></i>`:"";
  return `<div class="breadcrumb row">${icon("FolderGit2",17)}<b>${e(prep?r.repository.name:r.repo)}</b>${icon("ChevronRight",14)}Pull requests ${icon("ChevronRight",14)} #${e(r.number)} ${pill(sample?(r.source==="fixed"?"Fixed sample":"Sample PR"):prep||r.source==="github"?"GitHub":"Imported","purple")}</div>
    <div class="spread hero"><div><h1 tabindex="-1">${e(title)} <span>#${e(r.number)}</span></h1>
    <div class="row dim meta">${branch}${e(workflow)}<i class="dot"></i>${e(mode)}
    ${isPersistent(r)?"":`<i class="dot"></i>${r.retrieval==="Off"?"Diff only":"Repository context"}`}</div></div>
    <div class="row">${actions}</div></div>`;
}
function outcome(title,detail,tone,counts,stats){
  return `<section class="spread card summary" aria-label="Review summary"><div class="result">
    <div class="mark ${tone}">${icon(tone==="bad"?"CircleAlert":tone==="good"?"CircleCheck":"CircleHelp",24)}</div>
    <div><h2>${e(title)}</h2><p>${e(detail)}</p><div class="row totals">${counts}</div></div></div>
    <div class="stats">${stats.map(([label,count])=>`<div class="stat"><b>${e(count)}</b><small>${e(label)}</small></div>`).join("")}</div></section>`;
}
function scopeNotice(r){
  if(scopeOf(r)==="incomplete"){
    const reason=coverage(r)?.reason_codes?.includes("UNREPRESENTED_CHANGES")?
      limits.UNREPRESENTED_CHANGES:"Some changed lines could not be included.";
    return note("Missing mandatory evidence. "+reason+" See Review details.");
  }
  if(scopeOf(r)==="degraded")return note("Limited supporting evidence. "+(coverage(r)?.reason_codes?.map(limitation).find(Boolean)||"Some context was unavailable.")+" See Review details.");
  return "";
}
function prepareView(r){
  const a=r.availability, incomplete=scopeOf(r)==="incomplete";
  const counts=[pill(plural(r.criteria.length,"unverified requirement"),"caution")];
  if(r.mandatory_complete)counts.push(pill("Changed lines verified","good"));
  const stats=[["Changed lines included",a.mandatory_selected],["Verified lines",r.evidence_count]];
  if(r.changed_paths)stats.unshift(["Files changed",r.changed_paths.length]);
  return headerFor(r,r.title||"Evidence for "+r.issue,btn("new",icon("Plus")+" New review","primary"))+
    outcome(incomplete?"Evidence incomplete":"Evidence prepared","AI assessment was disabled. No review was saved. Check each requirement manually.","",counts.join(""),stats)+
    scopeNotice(r)+reviewDetails(r)+`<div class="grid"><section class="card side prepared">
    <h2 class="row">${icon("Layers",18)} Repository context</h2>
    <p>Supporting lines selected for each requirement</p>${coverageRows(a)}
    ${r.changed_paths?.length?`<h3>Changed files</h3><ul>${r.changed_paths.map(p=>`<li>${e(p)}</li>`).join("")}</ul>`:""}
    ${r.source_ranges?.length?`<h3>Selected source ranges</h3>${r.source_ranges.map(s=>`<div class="source-range"><span>${e(s.path)} · L${e(s.start)}–${e(s.end)}</span><small>${sideName(s.side)}</small></div>`).join("")}`:""}
    <p class="dim">Preparation shows evidence coverage. Source text stays on the server.</p>
    </section><aside class="card side"><h2 class="row">${icon("ListChecks",19)} Jira requirements</h2><b class="ticket">${e(r.issue)}</b>
    ${r.criteria.map(c=>`<div class="check unknown">${icon("CircleHelp",17)}<span><small>AC ${e(c.id)} · Unverified</small><br>${e(c.text)}</span></div>`).join("")}</aside></div>`;
}

function matchesSource(s,ref){
  return ref.source_type==="repository" && ref.id===s.id && ref.path===s.path &&
    (!ref.side || s.side===ref.side) && (!ref.revision || s.revision===ref.revision);
}
function related(r,s){
  return r.checks.filter(c=>references(c).some(ref=>matchesSource(s,ref)));
}
function sourceButton(r,s){
  const checks=related(r,s).map(c=>"AC "+c.criterion);
  return btn("source:"+s.id,icon("FileCode2")+`<span>${e(s.path)}
    <small>${sideName(s.side)} · L${e(s.start)}–${e(s.end)}${checks.length?" · "+e(checks.join(", ")):""}</small></span>`+icon("ChevronRight",14),"context");
}

function draw(r){
  current=r;
  selectNav("workspace");
  resize.disconnect();
  if(isPrepared(r)){
    main.innerHTML=prepareView(r);
    return;
  }
  const met=r.checks.filter(c=>c.status==="met").length;
  const summaries=r.findings.filter(f=>f.placement==="summary");
  const gaps=r.checks.filter(c=>c.status==="gap").length, unknown=r.checks.length-met-gaps;
  const sample=["demo","fixed"].includes(r.source), persistent=isPersistent(r);
  const incomplete=scopeOf(r)==="incomplete", limited=scopeOf(r)==="degraded";
  const skipped=r.generation?.status==="skipped", unsaved=persistent && r.status!=="completed";
  const manual=unknown>0||!r.checks.length||unsaved||incomplete;
  const status=incomplete?"Evidence incomplete":skipped?"AI review skipped":gaps?plural(gaps,"requirement gap"):
    manual?"Manual review needed":limited?"Limited supporting evidence":sample?"No gap identified in supplied checks":"All supplied requirements assessed as met";
  const explain=[];
  if(gaps && r.findings.length===1 && r.findings[0].title)explain.push(r.findings[0].title.replace(/([^.!?])$/,"$1."));
  if(skipped&&!incomplete)explain.push(limitation(r.generation.reason));
  if(manual)explain.push((unknown?plural(unknown,"requirement")+" "+(unknown===1?"remains":"remain")+" unverified. ":"")+"Manual review is required.");
  else explain.push("Review the cited lines before merging.");
  const counts=pill(met+" Met",met?"good":"")+pill(plural(gaps,"gap"),gaps?"bad":"")+pill(unknown+" unverified",unknown?"caution":"");
  const stats=[["Files changed",r.files.length],["Sources retrieved",r.context.length]];
  const glyph={met:"CircleCheck",gap:"CircleX",unknown:"CircleHelp"};
  const sources=r.context.map(s=>sourceButton(r,s)).join("");
  const actions=btn("export",icon("Download")+" Export")+(sample?btn("switch",icon(r.source==="fixed"?"RotateCcw":"Play")+(r.source==="fixed"?"Review original":"Test the fix"),"primary"):
    isSaved(r)&&r.repository_id?btn("rerun",icon("RefreshCw")+" Review latest revision","primary"):btn("new",icon("Plus")+" New review","primary"));
  const warnings=(r.warnings||[]).filter(w=>!persistent||(!/^[A-Z_]+$/.test(w)&&!w.startsWith("Generation skipped.")));
  const support=coverage(r)?.criteria||[];
  main.innerHTML=headerFor(r,r.title,actions)+
    outcome(status,explain.join(" "),gaps?"bad":manual||limited?"":"good",counts,stats)+
    (unsaved?note("This result was not saved to history."):"")+scopeNotice(r)+warnings.map(note).join("")+
    (r.source==="github"&&!r.repository_id?note("This historical report has no repository ID. Start a new import to review the latest revision."):"")+
    (r.checks.some(c=>!Array.isArray(c.evidence)&&c.status!=="unknown")?note("Historical review. Earlier verdicts could rely on a changed location alone. Inspect each criterion for saved citations."):"")+
    reviewDetails(r)+`<div class="grid"><section>${summaries.map(finding).join("")}<div class="spread section"><h2 class="row">${icon("CodeXml",19)} Changed files <span class="count">${r.files.length}</span></h2>
    ${btn("collapse","Collapse all","link")}</div>${r.files.map(diff).join("")}</section>
    <aside><section class="card side"><h2 class="row">${icon("ListChecks",19)} Jira requirements</h2>
    <button data-act="ticket" class="link ticket">${e(r.key)} ${icon("ArrowUpRight",14)}</button>
    <h3>${e(r.summary)}</h3>
    <div class="rule"></div><div class="spread mini"><span>Supplied checks</span><span>${met} of ${r.checks.length} assessed as met</span></div>
    <div class="segments">${r.checks.map(c=>`<div class="${e(c.status)}"></div>`).join("")}</div>
    ${r.checks.map(c=>btn("check:"+c.criterion,icon(glyph[c.status]||"CircleHelp",17)+`<span><small>AC ${e(c.criterion)} · ${{met:"Met",gap:"Gap"}[c.status]||"Unverified"}</small><br>${e(c.label)}</span>`,"check "+c.status)).join("")}</section>
    <section class="card side"><h2 class="row">${icon("Layers",18)} Repository context <span class="count">${r.context.length}</span></h2>
    <p class="tip">${r.retrieval==="Off"?"Retrieval was disabled.":persistent?"Review the selected excerpts and cited requirements.":`Coverage is limited to the retrieved excerpts and diff. ${e(r.indexed)} source files supplied.`}</p>
    ${support.filter(c=>[c.base,c.head].some(s=>s?.status!=="ok"||!s.selected_evidence||s.omitted_lines)).map(c=>`<p class="support-note">AC ${e(c.criterion)} · Before change — ${e(supportText(c.base))}<br>After change — ${e(supportText(c.head))}</p>`).join("")}
    ${sources}${sample?`<div class="rule"></div>`+btn("toggle",icon("Workflow")+(r.retrieval==="Off"?"Review with context":"Compare without context"),"link"):""}</section>
    <p class="tip">${r.engine==="Sample rules"?"This sample uses local payment rules. No AI request was made.":r.engine==="Evidence only"?"Evidence only. No AI assessment was made.":"Matching references do not prove the AI’s reasoning. Review the cited code."}</p>
    ${r.head?`<small>Base ${e(r.base?.slice(0,8))} · Head ${e(r.head.slice(0,8))}</small>`:""}</aside></div>`;
  document.querySelectorAll(".file").forEach(x=>resize.observe(x));
}

function matchesRequest(report,input,endpoint){
  if(endpoint.endsWith("/latest")){
    if(report.number!==current.number || report.repository_id!==current.repository_id ||
       report.source!=="github" || isPersistent(current)!==isPersistent(report))return false;
    return !isPersistent(current) || (current.retrieval===report.retrieval && current.top_k===report.top_k);
  }
  const number=input.number??input.data?.number;
  if(number!=null && report.number!==Number(number))return false;
  if(endpoint==="reviews/prepare")return isPrepared(report);
  if(endpoint==="reviews/persistent")return report.workflow==="persistent" && report.source==="github";
  return !isPersistent(report) && report.source===input.source;
}

async function run(input, endpoint="reviews", ai=!!input.use_ai){
  if(busy)return;
  const view=++navigation;
  busy=true;
  const preparing=endpoint==="reviews/prepare";
  const loading=preparing?"Preparing evidence…":ai?"Running AI review…":"Running review…";
  document.querySelectorAll("header button").forEach(b=>b.disabled=true);
  popup(loading,`<div role="status" class="pending"><span class="spinner"></span>Please wait for the result.</div>
    <p>Closing this tab may leave processing running on the server.${ai?" Check history and Gemini usage before submitting again.":""}</p>`);
  try{
    let report;
    if(offline){
      report=offline[input.source+(input.use_context?"":"Off")];
      past.unshift(report);
    }else report=await api(endpoint,input,ai);
    if(view!==navigation)return;
    if(!matchesRequest(report,input,endpoint)){
      throw new ReviewError("The response did not match this review. Check history before submitting again.");
    }
    modal.close();
    draw(report);
    window.scrollTo(0,0);
    $("main h1")?.focus({preventScroll:true});
    message(offline?"Sample report loaded":preparing?"Evidence preparation finished":isPersistent(report)&&!isSaved(report)?"Result not saved":"Review saved locally");
  }catch(err){
    busy=false;
    popup(err.unsaved?"Generated review could not be saved":preparing?"Evidence preparation failed":"Review could not run",
      `<div role="alert">${note(err instanceof ReviewError?err.message:"Could not display the result. Check history before submitting again.")}</div><div class="row">${btn("close","Close")}${!offline?btn("history","View history","primary"):""}</div>`);
  }finally{
    busy=false;
    document.querySelectorAll("header button").forEach(b=>b.disabled=false);
  }
}

async function start(){
  const view=++navigation;
  const template=offline?null:await read(view,"example");
  if(view!==navigation)return;
  popup("New review",`<form id="review-form" autocomplete="off">
  <label for="mode">Input</label><select id="mode">
  <option value="demo">Sample PR · duplicate payments</option><option value="fixed">Sample PR · corrected guard</option>
  ${offline?"":'<option value="manual">Paste a PR, ticket and source files as JSON</option><option value="github">Import from GitHub and Jira Cloud</option>'}</select>
  <p id="description"></p>
  <div hidden id="manual"><label for="data">Review input</label><textarea id="data" spellcheck="false" rows="10">${e(JSON.stringify(template,null,2))}</textarea></div>
  ${offline?"":`<div hidden id="remote">
    <label for="number">Pull request number</label><input type="number" id="number" min="1" max="999999999" step="1" placeholder="142">
    <div class="choice"><label><input id="indexed" type="checkbox" aria-describedby="indexed-help"> Use indexed repository context</label>
    <p id="indexed-help">Search the repository for relevant code and verify changed lines against both revisions. ${indexingText}</p></div>
  </div>`}
  <label id="classic-context" class="row"><input id="context" type="checkbox" checked> Retrieve repository context</label>
  ${offline?'<p>Offline walkthrough · Choose one of four saved reports. Use the Python app to run a new analysis.</p>':`<div class="choice">
    <label><input id="ai" type="checkbox" aria-describedby="aihelp" ${config.gemini?"":"disabled"}> Send this review to Gemini</label>
    <p id="aihelp">${consentText}${config.gemini?"":" Gemini is not configured."}</p></div>`}
  <div id="error" role="alert"></div><div class="rule"></div>
  <div class="spread"><button type="button" data-act="close">Cancel</button><button class="primary" id="start">Run review</button></div></form>`);
  function settings(event){
    const mode=$("#mode").value, github=mode==="github";
    const ai=$("#ai"), indexed=$("#indexed");
    if(ai && event?.target!==ai)ai.checked=false;
    if(indexed && !github)indexed.checked=false;
    const persistent=github && indexed?.checked;
    $("#manual").hidden=mode!=="manual";
    if(!offline){
      $("#remote").hidden=!github;
      $("#number").required=github;
      $("#number").disabled=!github;
    }
    $("#classic-context").hidden=!!persistent;
    $("#context").disabled=!!persistent;
    $("#description").textContent=github?(config.github&&config.jira?
      "Read "+config.repo+" and the linked Jira ticket. Use a single Jira key in the PR title or branch.":
      "Configure GitHub and Jira, then restart the app."):
      mode==="manual"?"Replace the sample JSON below. Sources should contain code from the base revision.":
      "Compare the original payment guard with a version that respects the retry policy.";
    $("#start").textContent=ai?.checked?"Run AI review":persistent?"Prepare evidence":"Run review";
    $("#error").textContent="";
  }
  settings();
  const form=$("#review-form");
  form.oninput=settings;
  form.onchange=settings;
  form.onsubmit=event=>{
    event.preventDefault();
    if(busy)return;
    const source=$("#mode").value, use_ai=!!$("#ai")?.checked;
    const input={source,use_context:$("#context").checked,use_ai};
    if(source==="github"){
      input.number=Number($("#number").value);
      if(!Number.isInteger(input.number)||input.number<1||input.number>999999999){
        $("#error").innerHTML=note("Enter a pull request number from 1 to 999999999.");
        return;
      }
      if($("#indexed").checked){
        const number=input.number;
        return use_ai?run({number,use_ai:true},"reviews/persistent"):run({number},"reviews/prepare");
      }
    }
    if(source==="manual"){
      try{input.data=JSON.parse($("#data").value)}
      catch{ $("#error").innerHTML=note("Check the JSON syntax.");return; }
    }
    run(input);
  };
}

function historyRow(r,i){
  const gaps=r.gaps??r.checks?.filter(c=>c.status==="gap").length;
  const unknown=r.unverified??r.checks?.filter(c=>c.status==="unknown").length;
  const stamp=!offline && Number.isFinite(Date.parse(r.created))?new Date(r.created).toLocaleString():"";
  const status=r.preparation_status==="degraded"?"Limited evidence":unknown?"Manual review needed":
    gaps?"Changes to review":gaps===0&&unknown===0?"All assessed as met":"Saved review";
  const tags=[r.workflow==="persistent"?"Persistent":"Classic",r.engine,stamp,r.head&&"Head "+r.head.slice(0,8),!offline&&r.id&&"Run "+r.id.slice(0,8)].filter(Boolean);
  return btn("open:"+i,`<span><strong>${e(r.title)}</strong> <span class="dim">#${e(r.number)}</span>
    <small>${e(r.repo)} · ${e(tags.join(" · "))}</small></span>
    <span class="record-outcome"><span>${status}</span><span class="row">
      ${gaps==null?pill(plural(r.issues??r.findings?.length??0,"finding")):pill(plural(gaps,"gap"),gaps?"bad":"")}
      ${unknown==null?"":pill(plural(unknown,"unverified requirement"),unknown?"caution":"")}</span></span>${icon("ChevronRight")}`,"record");
}

async function historyView(){
  if(modal.open)modal.close();
  const view=++navigation;
  const list=offline?past:await read(view,"reviews");
  if(view!==navigation)return;
  selectNav("history");
  main.innerHTML=`<h1 tabindex="-1">Review history</h1><p class="dim">${offline?"Sample reports opened in this session.":"Up to 30 saved reviews on this computer. Opening a report uses its original evidence."}</p><br>
  <section class="card">${list.map(historyRow).join("")||'<p class="empty">No saved reviews yet. Run a review or test the sample fix to save your first result.</p>'}</section>`;
  if(!offline) past=list;
  $("main h1")?.focus();
}
function confirmLatest(r){
  popup("Review latest revision",`<p><strong>${e(r.repo)} #${e(r.number)}</strong></p>
    <p>Fetch the current pull request and Jira ticket using the saved review settings. The original report stays in history.</p>
    ${isPersistent(r)?`<p>${indexingText}</p>`:""}
    <div class="choice"><label><input type="checkbox" id="again" aria-describedby="again-help"> Send this new review to Gemini</label>
    <p id="again-help">${consentText}</p></div><div class="rule"></div>
    <div class="spread">${btn("close","Cancel")}<button id="latest" class="primary" disabled>Run AI review</button></div>`);
  const check=$("#again"), latest=$("#latest");
  check.onchange=()=>latest.disabled=!check.checked;
  latest.onclick=()=>{
    if(current!==r||busy||!check.checked)return;
    check.checked=false;
    latest.disabled=true;
    run(isPersistent(r)?{use_ai:true}:{},"reviews/"+encodeURIComponent(r.id)+"/latest",true);
  };
}

function connections(){
  if(offline)return popup("Offline walkthrough","<p>These four reports come from the local review engine. Run the full project for GitHub, Jira Cloud, JSON input and optional Gemini reviews.</p>");
  popup("Connections",`<p>Credentials stay on the server. These settings have not been tested.</p>
    ${["GitHub","Jira","Gemini"].map(name=>{const ready=config[name.toLowerCase()];
      return `<div class="rule"></div><div class="spread"><b>${name}</b>${pill(ready?"Configured":"Not set",ready?"good":"")}</div>`;
    }).join("")}
    <p>${config.repo?e(config.repo)+" · ":""}Local Gemini diagnostics are ${config.diagnostics?"enabled":"disabled"}.</p>
    <p>Restart the app after changing settings. Reviews never post comments.</p>`);
}

async function read(view,path){
  try{return await api(path)}
  catch(error){if(view===navigation)throw error}
}

async function action(button){
  if(busy)return;
  const [a,id,refIndex]=button.dataset.act.split(":");
  const r=current;
  if(a==="close")return modal.close();
  if(a==="connect"){++navigation;return connections()}
  if(a==="workspace"){++navigation;if(current)draw(current);return}
  if(a==="new")return start();
  if(a==="history")return historyView();
  if(a==="open"){
    const view=++navigation, saved=past[id];
    const record=offline?saved:await read(view,"reviews/"+encodeURIComponent(saved.id));
    if(view!==navigation)return;
    if(record.id!==saved.id)throw new ReviewError("The saved review could not be identified.");
    draw(record);
    $("main h1")?.focus();
    return;
  }
  if(a==="collapse"){
    const files=[...document.querySelectorAll("details.file")];
    const expand=!files.some(x=>x.open);
    files.forEach(x=>x.open=expand);
    button.textContent=expand?"Collapse all":"Expand all";
    return;
  }
  if(a==="rerun"){
    if(!isSaved(r)||!r.repository_id)return;
    if(isPersistent(r)||r.engine==="Gemini")return confirmLatest(r);
    return run({}, "reviews/"+encodeURIComponent(r.id)+"/latest");
  }
  if(["switch","toggle"].includes(a)){
    const input={source:a==="switch"?(r.source==="fixed"?"demo":"fixed"):r.source,number:r.number,
      use_context:a==="toggle"?r.retrieval==="Off":r.retrieval!=="Off",use_ai:r.engine==="Gemini"};
    if(input.use_ai&&!confirm(consentText+" Send this review again?"))return;
    return run(input);
  }
  if(a==="ticket")return popup(r.key,`<h3>${e(r.summary)}</h3><p>${e(r.description)}</p><ol>${r.criteria.map(c=>`<li>${e(c)}</li>`).join("")}</ol>`);
  if(a==="source"){
    const s=r.context.find(x=>x.id===id);
    if(!s)return message("This excerpt is unavailable.");
    const lines=related(r,s).flatMap(references).filter(ref=>matchesSource(s,ref)).map(ref=>ref.line);
    const revision=s.revision || (s.side==="head"?r.head:s.side==="base"?r.base:null);
    const origin=s.side==="head"?"Proposed revision":s.side==="base"?"Historical base context":"Source excerpt";
    return popup(filename(s.path),`<p>${e(s.path)} · ${origin} · ${sideName(s.side)}${revision?" · "+e(revision):""}</p><pre tabindex="0">${s.text.split("\n").map((l,i)=>{
      const num=i+s.start,line=e(String(num)).padStart(3)+"  "+e(l);
      return lines.includes(num)?`<mark>${line}</mark>`:line;
    }).join("\n")}</pre>`+(lines.length?"<small>Highlighted lines are cited in the review.</small>":""));
  }
  const c=r.checks[Number(id)-1];
  const issue=r.findings.find(f=>f.criterion===Number(id));
  if(a==="check")popup("Acceptance criterion "+id,`<h3>${e(c.label)}</h3>${pill({gap:"Potential gap",met:"Assessed as met",unknown:"Unverified"}[c.status],c.status==="met"?"good":c.status==="gap"?"bad":"")}<p>${e(c.reason)}</p>`+
    (c.status==="unknown"?e(unknownReason(r,c)):"")+
    evidencePanel(c,issue));
  if(a==="line"){
    modal.close();
    const ref=refIndex===undefined?(issue||c):references(c)[Number(refIndex)];
    const base=ref.side==="base", revision=base?r.base:r.head;
    const index=r.files.findIndex(f=>(base?f.previous_path||f.path:f.path)===ref.path);
    const row=base?r.files[index]?.rows.find(x=>x.old===ref.line):null;
    const number=row?.new??ref.line;
    const line=Number.isInteger(number)&&(!ref.revision||!revision||ref.revision===revision)&&
      document.getElementById((base&&!row?.new?"old-":"l-")+index+"-"+number);
    if(!line)return message("This line is unavailable in the saved diff.");
    line.closest("details").open=true;
    line.tabIndex=-1;line.focus({preventScroll:true});
    line.scrollIntoView({block:"center"});line.classList.add("flash");
    setTimeout(()=>line.classList.remove("flash"),2200);
  }
  if(a==="suggest"){
    popup("Suggested change",`<p>${issue.path?e(issue.path)+" · Line "+e(issue.line):"Summary finding"}</p><div class="fix">${code(issue.suggestion)}</div><p>Check this suggestion against your tests. No repository files will be changed.</p>`+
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
  if(b)action(b).catch(err=>popup("Action failed",note(err instanceof ReviewError?err.message:"Could not open this review. Check the saved record.")));
});
async function init(){
  if(offline){draw(offline.demo);past=[offline.demo];return}
  config=await api("config");
  const report=await api("demo");
  if(!current && !main.querySelector?.("h1"))draw(report);
}
init().catch(()=>{if(!current && !main.querySelector?.("h1"))main.innerHTML=note("Could not load the review. Check the local server.")});
