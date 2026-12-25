// Node smoke test for the standalone renderer. No browser or npm packages needed.
const fs = require("node:fs");
const vm = require("node:vm");
const assert = require("node:assert/strict");
const html = fs.readFileSync(process.argv[2] || "ReviewIQ-Demo.html", "utf8");
const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]);
assert.equal(scripts.length,2);
const els = {};
for (const id of ["config","new","main","dialog","status"]) {
  els["#"+id] = {setAttribute(){},showModal(){this.open=true},close(){this.open=false}};
}
const context = vm.createContext({
  window: {scrollTo(){}},
  document: {querySelector: id=>els[id], querySelectorAll:()=>[], addEventListener(){}},
  ResizeObserver: class {disconnect(){}},setTimeout(){},clearTimeout(){}
});
for (const script of scripts) vm.runInContext(script,context);
const click = act=>vm.runInContext('action({dataset:{act:'+JSON.stringify(act)+'}})',context);
(async()=>{
  assert.match(els["#main"].innerHTML,/1 requirement gap/);
  await click("source:S3");
  assert.match(els["#dialog"].innerHTML,/<mark>.*Status.Failed/);
  assert.match(els["#dialog"].innerHTML,/Historical base context/);
  await click("suggest:2");
  assert.match(els["#dialog"].innerHTML,/CanRetry/);
  await click("switch");
  assert.match(els["#main"].innerHTML,/No gap identified in supplied checks/);
  assert.match(els["#main"].innerHTML,/Coverage is limited/);
  await click("toggle");
  assert.match(els["#main"].innerHTML,/Manual review needed/);
  await click("history");
  assert.match(els["#main"].innerHTML,/Review history/);
  await click("open:2");
  assert.match(els["#main"].innerHTML,/1 requirement gap/);
  await click("check:2");
  assert.match(els["#dialog"].innerHTML,/Allow failed payments/);
  vm.runInContext("draw({...current,title:'<img src=x onerror=alert(1)>'})",context);
  assert.doesNotMatch(els["#main"].innerHTML,/<img/);
  assert.doesNotMatch(els["#main"].innerHTML,/undefined/);
  assert.doesNotMatch(els["#main"].innerHTML,/Review diagnostics/);
  await click("check:2");
  assert.match(els["#dialog"].innerHTML,/Verified source references/);
  assert.match(els["#dialog"].innerHTML,/Diff · Proposed/);
  assert.match(els["#dialog"].innerHTML,/Repository excerpt · Historical/);
  assert.match(els["#dialog"].innerHTML,/do not prove/);
  vm.runInContext(`
    const original=current, gap=current.checks[1], issue=current.findings[0];
    const legacy={...gap,...issue,evidence:"S3",source_line:5,quote:"saved quote"};
    draw({...original,checks:[original.checks[0],legacy,original.checks[2]],findings:[legacy]});
  `,context);
  await click("check:2");
  assert.match(els["#dialog"].innerHTML,/Historical assessment/);
  assert.match(els["#dialog"].innerHTML,/saved quote/);
  await click("source:S3");
  assert.match(els["#dialog"].innerHTML,/<mark>.*Status.Failed/);
  vm.runInContext(`
    draw({...original,checks:[{...original.checks[0],evidence:"",path:"example",line:1},legacy,original.checks[2]]});
  `,context);
  await click("check:1");
  assert.match(els["#dialog"].innerHTML,/No verified source quotations/);
  vm.runInContext(`
    const untrusted={...gap.evidence[0],quote:"<script>alert(1)",path:"<img>",revision:"<svg onload=x>"};
    draw({...original,checks:[original.checks[0],{...gap,evidence:[untrusted]},original.checks[2]],
      findings:[{...issue,path:undefined,line:undefined,placement:"summary"}]});
  `,context);
  assert.match(els["#main"].innerHTML,/Summary finding/);
  assert.doesNotMatch(els["#main"].innerHTML,/Inline finding|undefined/);
  await click("check:2");
  assert.doesNotMatch(els["#dialog"].innerHTML,/<script>|<img>|<svg onload|undefined/);
  assert.match(els["#dialog"].innerHTML,/&lt;script&gt;/);
  await click("suggest:2");
  assert.doesNotMatch(els["#dialog"].innerHTML,/undefined|Line /);
  vm.runInContext(`
    const v4={...gap,evidence:gap.evidence.map((r,i)=>({...r,kind:i===2?"excerpt":"add",ref_id:"Eexample"+i}))};
    draw({...original,checks:[original.checks[0],v4,original.checks[2]]});
  `,context);
  await click("check:2");
  assert.match(els["#dialog"].innerHTML,/Eexample0 · Added · D1/);
  assert.match(els["#dialog"].innerHTML,/Eexample2 · Excerpt · S3/);
  await click("source:S3");
  assert.match(els["#dialog"].innerHTML,/<mark>.*Status.Failed/);
  context.diagnostics={
    catalog_size:31,received:2,accepted:0,rejected:1,model_unknown:[1],missing:[2],rejected_criteria:[3],
    superseded:[],breakdown:{INVALID_TYPE:1},omitted:0,model:"<img src=x>",prompt_version:"review-v1",
    finish_reason:null,token_usage:{},
    retrieval:{strategy:"dependency-aware-v1",characters:80,
      selections:[{id:"S1",reasons:["removed_call_definition","<img>"],criteria:[2]}]},
    rejections:[{assessment_index:1,criterion:3,stage:"schema",field:"line",code:"INVALID_TYPE",
      expected_type:"integer",received_type:"string",additional_errors:[
        {field:"title",code:"INVALID_TYPE",expected_type:"string",received_type:"null"}]}]
  };
  vm.runInContext("draw({...current, diagnostics, checks:current.checks.map(c=>({...c,status:'unknown'})),findings:[]})",context);
  const rendered=els["#main"].innerHTML;
  assert.match(rendered,/Review diagnostics · 1 rejected/);
  assert.match(rendered,/INVALID_TYPE × 1/);
  assert.match(rendered,/line \(expected integer, received string\)/);
  assert.match(rendered,/title \(expected string, received null\)/);
  assert.match(rendered,/Token usage unavailable/);
  assert.match(rendered,/removed call definition/);
  assert.match(rendered,/Matches are heuristic/);
  assert.match(rendered,/80 source characters/);
  assert.match(rendered,/31 unique lines/);
  assert.doesNotMatch(rendered,/<img|undefined/);
  for (const [id,text] of [[1,/Gemini reported unknown/],[2,/No assessment had/],[3,/Validation rejected/]]) {
    await click("check:"+id);
    assert.match(els["#dialog"].innerHTML,text);
  }
  const renderRow=row=>{
    context.row=row;
    return vm.runInContext("historyRow(row,0)",context);
  };
  const legacyRow=renderRow({title:"Old <img>",number:7,issues:1,engine:"Gemini"});
  assert.match(legacyRow,/Classic.*1 finding/s);
  assert.doesNotMatch(legacyRow,/All assessed as met|Undefined|Invalid Date|<img>/i);
  const limitedRow=renderRow({title:"Retry",number:7,workflow:"persistent",gaps:0,unverified:1});
  assert.match(limitedRow,/Persistent.*Manual review needed.*0 gaps.*1 unverified requirement</s);
  const persistent={number:7,source:"github",workflow:"persistent",repository_id:42,retrieval:"hybrid",top_k:2};
  context.saved=persistent;
  for(const diff of [{number:8},{repository_id:55},{workflow:"classic"},{retrieval:"semantic"},{top_k:5}]){
    context.fresh={...persistent,...diff};
    assert.equal(vm.runInContext('current=saved; matchesRequest(fresh,{},"reviews/prev/latest")',context),false);
  }
  console.log("Standalone review, evidence, placement, legacy reports, fix, comparison, history, diagnostics, escaping and latest identity passed.");
})().catch(err=>{console.error(err.message.slice(0,650));process.exitCode=1});
