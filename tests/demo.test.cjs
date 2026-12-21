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
  console.log("Standalone review, citation, fix, comparison, history and escaping passed.");
})().catch(err=>{console.error(err.message.slice(0,650));process.exitCode=1});
