"""Optional browser test. Start the local server first."""
import json
import os
import sys
from playwright.sync_api import sync_playwright

url = sys.argv[1] if len(sys.argv)>1 else "http://127.0.0.1:8787"
with sync_playwright() as playwright:
    browser = playwright.chromium.launch(channel=os.getenv("REVIEWIQ_BROWSER_CHANNEL"))
    page = browser.new_page(viewport={"width":1360,"height":960})
    errors = []
    page.on("pageerror",lambda e:errors.append(str(e)))
    page.goto(url)
    page.wait_for_selector(".finding")
    assert page.locator(".diagnostics").count() == 0

    def click(selector):
        page.locator(selector).first.click()

    click('.finding button[data-act^="source:"]')
    assert "Status.Failed" in page.locator("mark").inner_text()
    click(".close")
    click('[data-act="suggest:2"]')
    click('dialog [data-act="switch"]')
    page.get_by_text("No gap identified in supplied checks").wait_for()
    click('[data-act="switch"]')
    page.wait_for_selector(".finding")
    click('[data-act="toggle"]')
    page.get_by_text("Manual review needed").wait_for()
    click('[data-act="toggle"]')
    page.wait_for_selector(".finding")
    click('[data-act="history"]')
    click(".record")
    page.wait_for_selector(".finding")
    click('[data-act="new"]')
    if not url.startswith("file:"):
        page.select_option("#mode","manual")
        click("#start")
        page.get_by_text("Manual review needed").wait_for()
        click('[data-act="new"]')
    click("#start")
    page.wait_for_selector(".finding")
    click('[data-act="check:2"]')
    assert page.locator("dialog .citation").count() == 3
    assert "Repository excerpt · Historical" in page.locator("dialog").inner_text()
    assert "do not prove" in page.locator("dialog").inner_text()
    click('[data-act="line:2:0"]')
    assert page.locator(".line.add.flash").count() == 1
    click('[data-act="check:2"]')
    click('[data-act="line:2"]')
    page.set_viewport_size({"width":390,"height":860})
    assert page.evaluate("document.body.scrollWidth") <= 390
    if not url.startswith("file:"):
        # Exercise the live history UI with synthetic saved GitHub reports.
        report = page.request.get(url+"/api/demo").json()
        report.update(id="saved", source="github", repository_id=17, head="old")
        page.route("**/api/reviews", lambda route: route.fulfill(json=[dict(report, issues=1)]))
        page.route("**/api/reviews/saved", lambda route: route.fulfill(json=report))
        click('[data-act="history"]')
        click(".record")
        page.get_by_text("Head old", exact=False).wait_for()
        assert page.locator(".diagnostics").count() == 0
        diagnostics = dict(received=2, accepted=0, rejected=1, model_unknown=[1], missing=[2],
                           rejected_criteria=[3], superseded=[], omitted=0, model="example",
                           prompt_version="review-v3", finish_reason="STOP", token_usage={"totalTokenCount":85},
                           retrieval=dict(strategy="dependency-aware-v1",characters=100,selections=[
                               dict(id="S1",reasons=["changed_source","likely_caller"],criteria=[1])]),
                           breakdown={"QUOTE_MISMATCH":1},
                           rejections=[dict(assessment_index=1, criterion=3, stage="evidence",
                                            code="QUOTE_MISMATCH", field="quote", mismatch="PARTIAL_QUOTE",
                                            expected_type="string", received_type="string")])
        page.evaluate("report => window.sampleReport=report", dict(report,diagnostics=diagnostics))
        def latest(route):
            assert route.request.method == "POST"
            assert route.request.post_data_json == {}
            checks = [dict(criterion=c["criterion"],label=c["label"],status="unknown",reason="Check manually.")
                      for c in report["checks"]]
            route.fulfill(json=dict(report, id="fresh", head="later", engine="Gemini", checks=checks,
                                    findings=[], rejected=1, diagnostics=diagnostics))
        page.route("**/api/reviews/saved/latest", latest)
        page.get_by_role("button", name="Review latest revision").click()
        page.get_by_text("Head later", exact=False).wait_for()
        panel = page.locator(".diagnostics")
        assert not panel.evaluate("el=>el.open")
        click(".diagnostics summary")
        for text in ("2 received","0 accepted","1 rejected","1 missing","QUOTE_MISMATCH × 1",
                     "PARTIAL_QUOTE","dependency-aware-v1","likely caller","Matches are heuristic",
                     "Prompt review-v3","totalTokenCount 85","Model reported unknown","AC 2"):
            assert text in panel.inner_text(), text
        click('.diagnostics [data-act="source:S1"]')
        assert report["context"][0]["path"] in page.locator("dialog").inner_text()
        click(".close")
        click('[data-act="collapse"]')
        assert panel.evaluate("el=>el.open")
        assert page.evaluate("document.body.scrollWidth") <= 390
        click('[data-act="check:3"]')
        assert "Validation rejected" in page.locator("dialog").inner_text()
        click(".close")
        click(".diagnostics summary")
        assert not panel.evaluate("el=>el.open")
    # Render a saved summary-only finding in both versions of the dashboard.
    page.evaluate("""() => {
      const data = structuredClone(window.reviewSnapshot?.demo || sampleReport);
      const issue = data.findings[0];
      delete issue.path;
      delete issue.line;
      issue.placement = "summary";
      const removed = {kind:"del",old:36,new:null,text:"    previous()"};
      data.files[0].rows.splice(1,0,removed);
      data.checks[1].evidence.push({id:"R1",source_type:"diff",side:"base",revision:null,
        path:data.files[0].path,line:removed.old,quote:removed.text});
      if (data.diagnostics) data.diagnostics.summary_findings = [{criterion:2,code:"INVALID_PATH"}];
      draw(data);
    }""")
    if not url.startswith("file:"):
        click(".diagnostics summary")
        assert "AC 2 · INVALID_PATH" in page.locator(".diagnostics").inner_text()
    assert page.locator(".finding").count() == 1
    assert page.locator(".file .finding").count() == 0
    assert "Summary finding" in page.locator(".finding").inner_text()
    click('[data-act="check:2"]')
    assert page.locator('[data-act="line:2"]').count() == 0
    assert "Summary finding" in page.locator("dialog").inner_text()
    assert page.locator("dialog .citation").count() == 4
    assert "Diff · Historical" in page.locator("dialog").inner_text()
    click('[data-act="line:2:3"]')
    assert page.locator(".line.del.flash").count() == 1
    page.evaluate("""() => {
      const legacy=structuredClone(current);
      legacy.checks[0]={...legacy.checks[0],path:legacy.files[0].path,line:40,evidence:"",quote:""};
      draw(legacy);
    }""")
    assert "Historical review" in page.locator("#main").inner_text()
    click('[data-act="check:1"]')
    assert "No verified source quotations" in page.locator("dialog").inner_text()
    click('[data-act="line:1"]')
    assert page.locator(".line.add.flash").count() == 1
    assert page.evaluate("document.body.scrollWidth") <= 390
    # History opens and exports the stored JSON without re-running validation.
    for version in ("review-v1", "review-v2", "review-v3", "review-v4"):
        report = page.evaluate("""version => {
          const r = structuredClone(window.reviewSnapshot?.demo || sampleReport);
          r.engine = "Gemini";
          const check = r.checks[1];
          if (version === "review-v1" || version === "review-v2") {
            Object.assign(check,r.findings[0],{evidence:"S3",source_line:5,quote:"saved quote"});
          }
          if (version === "review-v4") {
            Object.assign(check.evidence[0],{ref_id:"Eexample1234",kind:"add"});
            Object.assign(check.evidence[2],{ref_id:"Eexample5678",kind:"excerpt"});
          }
          r.diagnostics = {received:3,accepted:2,rejected:1,model_unknown:[],missing:[],superseded:[],
            rejected_criteria:[3],prompt_version:version,token_usage:{},breakdown:{INVALID_EVIDENCE_ID:1},
            rejections:[{assessment_index:2,criterion:3,stage:"evidence",code:"INVALID_EVIDENCE_ID",
              field:"id",expected_type:"string",received_type:"string"}]};
          if(version==="review-v4")r.diagnostics.catalog_size=19;
          draw(r);
          return r;
        }""",version)
        click(".diagnostics summary")
        if version == "review-v4":
            assert "19 unique lines" in page.locator(".diagnostics").inner_text()
            assert "ID was not issued" in page.locator(".diagnostics").inner_text()
        click('aside [data-act="check:2"]')
        if version == "review-v4":
            assert "Eexample1234" in page.locator("dialog").inner_text()
            click('dialog [data-act="source:S3"]')
            assert "Status.Failed" in page.locator("mark").inner_text()
        elif version == "review-v3":
            assert "Verified source references" in page.locator("dialog").inner_text()
        else:
            assert "saved quote" in page.locator("dialog").inner_text()
        click(".close")
        with page.expect_download() as download:
            click('[data-act="export"]')
        assert json.loads(download.value.path().read_text(encoding="utf8")) == report
    assert not errors, errors
    browser.close()
    print("Browser checks passed.")
