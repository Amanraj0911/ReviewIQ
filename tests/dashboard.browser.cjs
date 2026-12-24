// Run through tests/dashboard_browser.py. Only loopback and the temporary demo are allowed.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const {chromium} = require("playwright");
const [origin, demo] = process.argv.slice(2);
const fixtures = JSON.parse(fs.readFileSync(0,"utf8"));
const directory = "test-results/phase3h4c";
fs.mkdirSync(directory,{recursive:true});

async function exercise(browser){
  const page = await browser.newPage({viewport:{width:1360,height:960}});
  const errors=[], posts=[], reads=[];
  page.setDefaultTimeout(5500);
  let negative=false;
  page.on("pageerror",error=>errors.push(error.message));
  page.on("console",msg=>{
    if(msg.type()==="error" && !(negative && msg.text().startsWith("Failed to load resource")))errors.push(msg.text());
  });
  page.on("request",req=>{
    const path=new URL(req.url()).pathname;
    if(req.method()==="POST"){
      const data=req.postDataJSON();
      if(data.use_ai && req.headers()["x-reviewiq-single-attempt"]!=="1")errors.push("Missing attempt limit");
      posts.push([path,data]);
    }
    else if(path.startsWith("/api/"))reads.push(path);
  });
  await page.route("**/*",route=>{
    const url=route.request().url();
    if(url===demo || new URL(url).origin===origin)return route.continue();
    errors.push("Unexpected resource outside loopback");
    return route.abort();
  });
  const find=selector=>page.locator(selector).first();
  const click=selector=>find(selector).click();
  const has=async (selector,re)=>assert.match(await find(selector).innerText(),re);
  const act=name=>click('[data-act="'+name+'"]');
  const close=()=>click("dialog .close");
  const ready=async ()=>{
    await page.waitForSelector("dialog",{state:"hidden"});
    await page.waitForSelector("main h1");
    assert.doesNotMatch(await find("main").innerText(),/undefined|NaN|mock-password|synthetic-private/);
  };
  const fits=async ()=>{
    const clipped=await page.evaluate(()=>[...document.querySelectorAll("body,main,dialog[open],.card,.record,.check,.context,.hero,.result")]
      .filter(x=>x.scrollWidth>x.clientWidth+1).map(x=>x.className||x.tagName));
    assert.deepEqual(clipped,[]);
  };
  async function shot(name){
    await fits();
    await page.locator("#status").waitFor({state:"hidden"});
    await page.evaluate(()=>window.scrollTo(0,0));
    await page.screenshot({path:directory+"/"+name+".png",fullPage:!await find("dialog").isVisible(),animations:"disabled"});
  }
  async function github(){
    await click("#new");
    await page.selectOption("#mode","github");
    assert(!await find("#indexed").isChecked() && !await find("#ai").isChecked());
    await page.fill("#number","7");
  }
  async function indexed(ai){
    await github();
    await page.check("#indexed");
    assert(await find("#context").isHidden() && await find("#context").isDisabled());
    assert.equal(await page.locator("dialog select").count(),1);
    assert.doesNotMatch(await find("dialog").innerText(),/Top[- ]?K|BM25|hybrid|semantic|embeddings|RRF/i);
    if(ai)await page.check("#ai");
    await has("#start",ai?/Run AI review/:/Prepare evidence/);
  }

  await page.goto(origin);
  await ready();
  await has(".summary",/1 requirement gap/);
  await shot("01-sample");
  await act("source:S3");
  await has("mark",/Status.Failed/);
  await close();
  await act("suggest:2");
  await click('dialog [data-act="switch"]');
  await ready();
  await has(".summary",/No gap identified/);
  await act("toggle");
  await ready();
  await has(".summary",/Manual review needed/);
  await act("switch");
  await ready();
  await has(".summary",/Manual review needed/);
  await act("toggle");
  await ready();
  await has(".finding",/Inline finding/);
  const download=page.waitForEvent("download");
  await act("export");
  const saved=JSON.parse(fs.readFileSync(await (await download).path(),"utf8"));
  assert.equal(saved.source,"demo");
  await click("#config");
  await has("dialog",/Credentials stay on the server/);
  await close();
  await click("#new");
  await shot("02-new-review");
  assert(await find("#indexed").isHidden());
  await page.selectOption("#mode","manual");
  assert(await find("#indexed").isHidden());
  await page.check("#ai");
  await find("#data").press("End");
  await find("#data").press("Space");
  assert(!await find("#ai").isChecked());
  await click("#start");
  await ready();
  await has(".summary",/Manual review needed/);
  assert.equal(posts.at(-1)[1].source,"manual");
  await github();
  await page.uncheck("#context");
  await click("#start");
  await ready();
  assert.deepEqual(posts.at(-1),["/api/reviews",{source:"github",use_context:false,use_ai:false,number:7}]);
  await has(".meta",/Classic.*Evidence only/s);
  await act("rerun");
  await ready();
  assert.match(posts.at(-1)[0],/\/latest$/);
  assert.deepEqual(posts.at(-1)[1],{});
  console.log("PASS sample, context, fix, export, connections, JSON, Classic import and latest");

  const before=posts.length;
  await indexed(true);
  await page.fill("#number","0");
  assert(!await find("#ai").isChecked());
  await click("#start");
  assert.equal(posts.length,before);
  await page.fill("#number","7");
  await page.check("#ai");
  await page.selectOption("#mode","demo");
  assert(!await find("#ai").isChecked() && !await find("#indexed").isChecked());
  await close();
  await indexed(false);
  await shot("03-indexed");
  await page.focus("#indexed");
  await page.keyboard.press("Tab");
  assert(await page.evaluate(()=>document.activeElement.id==="ai" && document.activeElement.matches(":focus-visible")));
  await click("#start");
  await ready();
  assert.deepEqual(posts.slice(before),[["/api/reviews/prepare",{number:7}]]);
  await has(".summary",/Evidence prepared.*disabled.*3 unverified/s);
  assert.equal(await page.locator(".source-range").count(),6);
  assert.equal(await page.locator(".finding, .check.met, [data-act=rerun]").count(),0);
  await shot("04-preparation");
  await click(".review-details summary");
  await has(".review-details",/semantic.*Top-K\s+5/s);

  const persistent="/api/reviews/persistent";
  const payload={number:7,use_ai:true};
  let release;
  const block=new Promise(resolve=>release=resolve);
  await page.route(origin+persistent,async route=>{await block;await route.continue()},{times:1});
  await indexed(true);
  await page.evaluate(()=>{
    const form=document.querySelector("#review-form");
    form.requestSubmit();
    form.requestSubmit();
    document.querySelector("#new").click();
  });
  await page.waitForSelector(".pending");
  assert(await find("#new").isDisabled());
  await page.keyboard.press("Escape");
  assert(await find(".pending").isVisible());
  release();
  await ready();
  assert.deepEqual(posts.slice(before+1),[[persistent,payload]]);
  await has(".summary",/1 requirement gap.*Manual review is required/s);
  assert.equal(await page.locator(".file .finding").count(),1);
  assert(!await find(".review-details").evaluate(el=>el.open));
  await shot("06-gap");
  await click(".review-details summary");
  await has(".review-details",/semantic.*Top-K\s+5.*fixture-model.*Mandatory changes\s+Complete/s);
  await shot("08-details");
  await act("check:2");
  await has("dialog",/Before change \(Base\).*After change \(Head\)/s);
  await act("line:2:0");
  await has(".del.flash",/can_retry/);
  await act("check:2");
  await act("line:2:1");
  await has(".add.flash",/return False/);
  await act("check:3");
  await has("dialog",/Gemini could not verify/);
  await close();
  await click(".context");
  await has("dialog",/Before change \(Base\)/);
  await close();
  console.log("PASS consent reset, one prepare, one generation, defaults, loading, citations and uncertainty");

  const hist=fixtures.historical;
  await act("history");
  await page.waitForSelector(".record");
  await has("main",/1 gap.*1 unverified requirement/s);
  assert.equal(await page.locator(".record").count(),before+2);
  await shot("09-history");
  const initial=posts.length, readCount=reads.length;
  await page.locator(".record").last().click();
  await page.waitForSelector(".review-details");
  assert.deepEqual(reads.slice(readCount),["/api/reviews/"+hist.id]);
  await click(".review-details summary");
  await has(".review-details",/hybrid.*Top-K\s+2/s);
  await act("rerun");
  assert(await find("#latest").isDisabled());
  await shot("10-latest");
  await page.check("#again");
  await page.getByRole("button",{name:"Cancel"}).click();
  await act("rerun");
  assert(!await find("#again").isChecked());
  assert.equal(posts.length,initial);
  await page.check("#again");
  await click("#latest");
  await ready();
  assert.deepEqual(posts.slice(initial),[["/api/reviews/"+hist.id+"/latest",{use_ai:true}]]);
  await click(".review-details summary");
  await has(".review-details",/hybrid.*Top-K\s+2/s);
  await click(".review-details summary");
  await page.setViewportSize({width:390,height:860});
  await shot("11-mobile");
  await indexed(false);
  await fits();
  await close();
  await act("history");
  await page.waitForSelector(".record");
  await fits();
  await page.setViewportSize({width:1280,height:780});
  console.log("PASS saved History, fresh consent, cancellation, alternative settings, mobile");

  // Deliver an older GET after a newer selection has already rendered.
  let finish, started;
  const gate=new Promise(resolve=>finish=resolve), held=new Promise(resolve=>started=resolve);
  await page.route(origin+"/api/reviews/"+hist.id,async route=>{
    started();
    await gate;
    await route.fulfill({json:{...hist,title:"STALE"}});
  },{times:1});
  await page.locator(".record").last().click();
  await held;
  await click(".record");
  await page.waitForSelector(".review-details");
  const returned=page.waitForResponse(origin+"/api/reviews/"+hist.id);
  finish();
  await (await returned).finished();
  await has("main h1",/Update retry/);

  async function inject(result){
    await page.route(origin+persistent,route=>route.fulfill({json:result}),{times:1});
    await indexed(true);
    await click("#start");
    await ready();
  }
  await inject(fixtures.complete);
  await has(".summary",/All supplied requirements assessed as met/);
  await shot("05-complete");
  await inject(fixtures.partial);
  await has(".summary",/Manual review needed.*0 gaps.*2 unverified/s);
  await act("check:2");
  await has("dialog",/failed validation/);
  await close();
  await act("check:3");
  await has("dialog",/no assessment/);
  await close();
  await inject(fixtures.degraded);
  await has("main",/Limited supporting evidence/);
  await inject(fixtures.limited);
  await has(".summary",/AI review skipped.*size limit/s);
  await inject(fixtures.incomplete);
  await has("main",/Evidence incomplete.*not saved.*Missing mandatory evidence/s);
  assert.equal(await page.locator("[data-act=rerun], .summary .mark.good").count(),0);
  await shot("07-incomplete");
  await inject(fixtures.rename);
  await has("main",/retry.py → gate.py/);
  await act("check:2");
  await act("line:2:0");
  await has(".del.flash",/can_retry/);
  await inject(fixtures.files);
  assert.equal(await page.locator(".file").first().locator(".add").count(),2);
  assert.equal(await page.locator(".file").last().locator(".del").count(),2);
  await has("main",/Manual review needed.*not saved/s);
  await inject(fixtures.summary);
  const policy=page.locator(".context").filter({hasText:/policy.py.*AC 2/s});
  assert.equal(await policy.count(),1);
  await policy.click();
  await has("dialog",/After change \(Head\)/);
  await has("mark",/declined/);
  await close();
  const unsafe='<img src=x onerror="alert(1)">'+"x".repeat(240);
  const report=structuredClone(fixtures.summary);
  report.branch=report.title=report.checks[0].label=report.files[0].path=unsafe;
  report.files[0].rows[1].text=unsafe;
  report.context[0].path=unsafe;
  await inject(report);
  assert.equal(await page.locator(".file .finding,img").count(),0);
  await has(".finding",/Summary finding/);
  await fits();
  await page.setViewportSize({width:390,height:860});
  await fits();
  assert(await find(".diff").evaluate(el=>el.scrollWidth>el.clientWidth));
  console.log("PASS stale read, met, rejected, missing, degraded, budget, incomplete, rename, summary and escaping");

  negative=true;
  for(const [status,body,message] of [
    [502,{code:"PROVIDER_FAILED",provider_error:{provider:"Jira",category:"upstream"}},/Jira.*did not start/s],
    [502,{code:"GENERATION_FAILED",provider_error:{provider:"Gemini",category:"timeout"}},/timed out.*may have been processed/s],
    [503,{code:"DATABASE_UNAVAILABLE"},/PostgreSQL.*did not start/s],
    [503,{code:"MODEL_UNAVAILABLE"},/model is unavailable/],
    [409,{code:"STALE_REVIEW",generation:"discarded"},/discarded.*usage/s],
    [502,{code:"INVALID_GENERATION"},/invalid assessment/],
    [500,{code:"HISTORY_FAILED",generation:"received"},/could not save/],
    [200,{...fixtures.complete,number:8},/did not match/],
    [0,{},/interrupted.*may continue/s]
  ]){
    await indexed(true);
    const count=posts.length;
    await page.route(origin+persistent,route=>status?route.fulfill({status,json:{...body,detail:"PRIVATE TRACE"}}):route.abort(),{times:1});
    await click("#start");
    await page.waitForSelector("dialog [role=alert] .notice");
    await has("dialog",message);
    assert.doesNotMatch(await find("dialog").innerText(),/PRIVATE TRACE/);
    assert.deepEqual(posts.slice(count),[[persistent,payload]]);
    assert(!await find("#new").isDisabled());
    await close();
  }
  negative=false;
  await act("history");
  await page.waitForSelector(".record");
  assert.equal(await page.locator(".record").count(),before+3);
  console.log("PASS provider, timeout, model, database, stale, invalid, unsaved, wrong PR, interruption, no retries");

  const previous=posts.length;
  await page.goto(demo);
  await ready();
  await has(".summary",/1 requirement gap/);
  await act("switch");
  await ready();
  await has(".summary",/No gap identified/);
  await click("#new");
  assert.equal(await page.locator("#indexed,#ai").count(),0);
  await click("#start");
  await ready();
  await has(".summary",/1 requirement gap/);
  assert.equal(posts.length,previous);
  assert.deepEqual(errors,[]);
  console.log("PASS offline file, no unexpected console or page errors");
}

(async()=>{
  const browser=await chromium.launch({channel:process.env.REVIEWIQ_BROWSER_CHANNEL,headless:true});
  try{await exercise(browser)}finally{await browser.close()}
})().catch(error=>{console.error(error);process.exitCode=1});
