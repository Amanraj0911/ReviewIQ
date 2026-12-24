"""Render compact summaries alongside the complete case-by-case JSON."""
from .preflight import ARMS


def sizes(preflight):
    result = {}
    for group in ("dev", "supplemental"):
        result[group] = {}
        for name in ARMS:
            rows = [r for r in preflight["records"] if r["population"] == group and r["arm"] == name]
            local = [r.get("local_prompt_tokens") for r in rows]
            result[group][name] = dict(
                cases=len(rows), admitted=sum(r["admitted"] for r in rows),
                complete=sum(r["mandatory_complete"] for r in rows),
                **{k: sum(r[k] for r in rows) for k in ("request_bytes", "prompt_bytes", "raw_bytes", "rows")},
                largest=max(r["request_bytes"] for r in rows), minimum_remaining=min(r["remaining"] for r in rows),
                local_prompt_tokens=None if None in local else sum(local))
    return result


def table(lines, headings, rows):
    lines.append("| " + " | ".join(headings) + " |")
    lines.append("|" + "---|"*len(headings))
    for row in rows:
        lines.append("| " + " | ".join("n/a" if x is None else str(x) for x in row) + " |")
    lines.append("")


def markdown(data):
    lines = ["# Controlled review evaluation", "",
             "Offline only. Zero external requests and zero authorized or attempted generations.",
             "Semantic Top-K 5 uses scripted candidates. No embedding inference. A is the control.", ""]
    if "registry" in data:
        reg = data["registry"]
        lines.extend(["## Registry", "", f"Shared settings and configurations use SHA-256 {reg['registry_sha256']}.", ""])
        table(lines, ["Arm", "Prompt", "Format", "Allocation", "Configuration SHA-256"],
              ((a, r["prompt_version"], r["evidence_format"], r["allocation_policy"], r["config_sha256"])
               for a, r in reg["arms"].items()))
    if "dataset" in data:
        d = data["dataset"]
        lines.extend(["## Dataset", "", f"Verified {d['fingerprint']}. Held-out data is aggregate only.", "",
                      f"Separate challenge suite {d['supplemental_sha256']} has {d['supplemental_cases']} cases "
                      f"and {d['supplemental_criteria']} criteria.", ""])
        table(lines, ["Split", "Cases", "Criteria", "Met", "Gap", "Unverified"],
              ((k, v["cases"], v["criteria"], v["met"], v["gap"], v["unverified"]) for k, v in d["splits"].items()))
    if "preflight" in data:
        p = data["preflight"]
        lines.extend(["## Preflight", "", f"Manifest {p['manifest_sha256']}.",
                      "Local counts use the pinned Jina prompt tokenizer where available. Gemini usage is unknown.", ""])
        table(lines, ["Population", "Arm", "Admitted", "Complete", "Rows", "Raw B", "Prompt B", "Wire B",
                      "Max B", "Min spare", "Local tokens"],
              ((group, a, f"{r['admitted']}/{r['cases']}", r["complete"], r["rows"], r["raw_bytes"],
                r["prompt_bytes"], r["request_bytes"], r["largest"], r["minimum_remaining"], r["local_prompt_tokens"])
               for group, arms in sizes(p).items() for a, r in arms.items()))
    if "compare" in data:
        c = data["compare"]
        lines.extend(["## Paired changes", "", f"{len(c['duplicates'])} shared request groups. "
                      "Each duplicate group represents one possible observation.", "",
                      "Columns count cases with differences except for identical wire requests. "
                      "Role changes can reissue reference IDs without changing a line.", ""])
        fields = ["cases", "identical", "coordinates", "order", "classification_and_refs_only", "visible_evidence",
                  "instructions", "schema", "metadata_only"]
        table(lines, ["Population", "Pair", "Cases", "Identical", "Coordinates", "Order", "Role and IDs only",
                      "Evidence bytes", "Instructions", "Schema", "Metadata only"],
              ((g, k, *(v[f] for f in fields)) for g, pairs in c["summary"].items() for k, v in pairs.items()
               if len(c["cases"]["req-001"][k]["dimensions"]) == 1))
        lines.extend(["### Citable annotation sets available after assembly", "",
                      "Availability measures the presence of labeled lines. It does not establish behavior.", ""])
        table(lines, ["Population", "Criteria", *ARMS],
              ((g, v["criteria"], *(v["covered"][a] for a in ARMS)) for g, v in c["availability"].items()))
    if "plans" in data:
        plans = data["plans"]
        lines.extend(["## Alternatives for a separate authorization", "",
                      "Maximum transmissions after reuse. The input proxy rounds wire bytes divided by four up "
                      "per request. Total adds the maximum output. USD estimates require supplied rates. "
                      "Actual bills and Gemini token counts are unavailable.", ""])
        table(lines, ["Plan", "Dev", "Challenges", "Slots", "Unique", "Wire B", "Input proxy", "Local prompt",
                      "Max output", "Est. total", "Est. USD"],
              ((k, *(f"{g['arms']} x {len(g['cases'])}" for g in p["populations"].values()), p["slots"],
                p["unique"], p["request_bytes"], p["estimated_input_tokens"], p["local_prompt_tokens"],
                p["output_upper_bound"], p["estimated_total_tokens"], p["estimated_usd"]) for k, p in plans.items()))
        for k, p in plans.items():
            lines.append(f"- **{k}** - {p['supports']} {p['limitations']}")
        lines.extend(["", *plans["minimum"]["stopping_conditions"], ""])
    if "audit" in data:
        stages = data["audit"]["stages"]
        lines.extend(["## Compatible scripted imports", "",
                      "These are distinct fixture observations. All external authorizations and transmissions are zero.",
                      "Each extension retains the prior responses and adds only the unmatched request hashes.", ""])
        table(lines, ["Plan", "Reused", "Additional", "Cumulative", "Aliases", "Incremental USD", "Cumulative USD"],
              ((name, s["progress"]["reused"], s["costs"]["incremental"]["requests"],
                s["progress"]["completed"], s["progress"]["shared_observations"],
                s["costs"]["incremental"]["estimated_usd"], s["costs"]["cumulative"]["estimated_usd"])
               for name, s in stages.items()))
        lines.append("H still needs distinct development observations for " +
                     ", ".join(stages["full"]["additional_H_cases"]) + ".")
    for op in ("mock", "rescore"):
        if op not in data:
            continue
        score = data[op]
        p = score["progress"]
        lines.extend([f"## {op.title()} results ({score['plan']}, {score['source']}, {p['status']})", "",
                      "Arm metrics include the planned criteria. Direct comparisons use delivered pairs only. "
                      "Partial metrics and minimum screens cannot qualify for selection. Aliases share one sample. "
                      "Scripted answers validate scoring only. A missing independent support judgment stays unknown.",
                      "The attempted field in the shared scorer counts observation records here.", ""])
        fields = ("planned_unique", "completed", "pending", "missing", "failed_attempts",
                  "ambiguous_or_interrupted", "invalid_responses", "incomplete_assessments", "shared_observations",
                  "reused", "new_authorized_attempts", "new_transmissions", "total_historical_attempts",
                  "remaining_authorized_capacity")
        table(lines, ["Progress", "Count"], ((k.replace("_", " "), p[k]) for k in fields))
        table(lines, ["Scope", "Unique", "Input proxy", "Max output", "Forecast USD", "Reservation USD",
                      "Reported input", "Reported output", "Billed USD"],
              ((k, v["requests"], v["input_proxy"], v["output_ceiling"], v["estimated_usd"], v["reservation_usd"],
                v["reported_input_tokens"], v["reported_output_tokens"], v["billed_usd"])
               for k, v in score["costs"].items()))
        rows = [(g, a, v["micro"]) for g in ("dev", "supplemental") for a, v in score[g].items()]
        rows.extend(("dev control", a, v) for a, v in score["development_controls"].items())
        table(lines, ["Group", "Arm", "TP", "TN", "FP", "FN", "Safe", "Excess", "Unresolved gaps", "Accuracy",
                      "Precision", "Recall", "End-to-end recall", "Resolved F1", "End-to-end defect F1", "Support"],
              ((g, a, *(v["counts"][k] for k in ("tp", "tn", "fp", "fn", "safe_abstention")),
                v["counts"]["actual_unverified"]-v["counts"]["safe_abstention"], v["counts"]["unresolved_defects"],
                *(v["metrics"][k]["value"] for k in ("accuracy", "precision", "recall", "end_to_end_recall",
                                                     "resolved_f1", "end_to_end_defect_f1", "behavioral_support")))
               for g, a, v in rows))
    if "history" in data:
        h = data["history"]
        v = h["scores"]["v5"]["micro"]["counts"]
        lines.extend(["## Independent Sandbox replay", "",
                      f"Archived HTTP 503 followed by HTTP 200. A approved all four with {v['valid']} valid "
                      f"citations and {v['correct']}/4 correct. AC3 contradicted the failed-payment retry path. "
                      "The unconditional rejection removed an eligible retry. Defect recall was 0/1.",
                      "B, E and F are reconstructed requests only. C, D, G and H lack 150 of 485 coordinates.", ""])
    if "simulate" in data:
        sim = data["simulate"]
        lines.extend(["## Budget simulation", "",
                      f"Simulated transmissions {sim['simulated_transmissions']}. "
                      f"Simulated successes {sim['simulated_successes']}. Stopped on {sim['reason']}.",
                      f"Pending requests {sim['pending_requests']}. Unresolved reservation {sim['pending']}. "
                      f"Remaining simulated capacity {sim['remaining_authorized_capacity']}.", ""])
    return "\n".join(lines)
