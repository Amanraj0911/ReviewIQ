"""Render reproducible aggregate, category, paired and criterion results."""
from collections import Counter


def inventory(suite, split="all", case=None):
    selected = suite.select(split, case)
    groups = {}
    for label in ("all", "dev", "heldout"):
        rows = [c.labels for c in selected.values() if label in ("all", c.labels.split)]
        if rows:
            classes = Counter(t.verdict for row in rows for t in row.requirements)
            groups[label] = dict(cases=len(rows), criteria=sum(classes.values()), classes=dict(classes),
                                 languages=dict(Counter(r.language for r in rows)),
                                 categories=dict(Counter(r.category for r in rows)),
                                 families=len({r.family for r in rows}), domains=len({r.domain for r in rows}))
    return dict(dataset=suite.version, fingerprint=suite.fingerprint, groups=groups)


def pct(value):
    return "N/A" if value is None else f"{value:.2%}"


def display(metric):
    return f"{pct(metric['value'])} ({metric['numerator']}/{metric['denominator']})"


def markdown(report):
    lines = ["# ReviewIQ requirement correctness", "",
             f"Dataset {report['dataset']} / SHA-256 {report['fingerprint']}", ""]
    if "groups" in report:
        lines += ["| Split | Cases | Criteria | Met | Gap | Unverified | Families | Domains |",
                  "|---|---:|---:|---:|---:|---:|---:|---:|"]
        for name, data in report["groups"].items():
            classes = data["classes"]
            lines.append(f"| {name} | {data['cases']} | {data['criteria']} | {classes.get('met', 0)} | "
                         f"{classes.get('gap', 0)} | {classes.get('unverified', 0)} | "
                         f"{data['families']} | {data['domains']} |")
        for group, title in (("languages", "language"), ("categories", "category")):
            lines += ["", "Cases by " + title, "",
                      ", ".join(f"{k} ({v})" for k, v in sorted(report["groups"]["all"][group].items()))]
    elif "delta" in report:
        left, right = report["left"], report["right"]
        lines += [f"{left['strategy']} to {right['strategy']} / {len(report['criteria'])} paired criteria / "
                  f"{report['improved']} improved / {report['regressed']} regressed", ""]
        if left["configuration"] != right["configuration"]:
            lines += ["Configurations differ. Inspect both settings before attributing a change.", ""]
        lines += ["| Measure | Left | Right | Change in percentage points |", "|---|---:|---:|---:|"]
        for name, diff in report["delta"].items():
            delta = "N/A" if diff is None else f"{100 * diff:+.2f}"
            lines.append(f"| {name} | {display(left['micro']['metrics'][name])} | "
                         f"{display(right['micro']['metrics'][name])} | {delta} |")
        lines += ["", "| Case | AC | Expected | Left | Right |", "|---|---:|---|---|---|"]
        lines.extend(f"| {r['case']} | {r['criterion']} | {r['expected']} | {r['left']} | {r['right']} |"
                     for r in report["criteria"])
    else:
        n = report["micro"]["counts"]
        lines += [f"{report['strategy']} / {report['split']} / cases {n['cases']} / "
                  f"{n['correct']}/{n['criteria']} correct / {n['tp']}/{n['expected_gap']} defects detected",
                  "", f"TP {n['tp']} / TN {n['tn']} / FP {n['fp']} / FN {n['fn']} / "
                  f"{n['unresolved_defects']} unresolved defects / {n['defect_unverified']} escalated",
                  "", "Resolved rates cover decisive answers on known binary labels. "
                  "End-to-end recall retains every expected defect. Undefined ratios appear as N/A.",
                  "", "| Metric | Micro | Case mean | Defined cases |", "|---|---:|---:|---:|"]
        for name, rate in report["micro"]["metrics"].items():
            macro = report["macro"][name]
            lines.append(f"| {name} | {display(rate)} | {pct(macro['value'])} | {macro['cases']} |")
        for title, group in (("Category", "categories"), ("Case", "cases")):
            lines += ["", f"| {title} | Accuracy | End-to-end recall | Delivery |", "|---|---:|---:|---:|"]
            for key, data in report[group].items():
                m = data["metrics"]
                lines.append(f"| {key} | {display(m['accuracy'])} | {display(m['end_to_end_recall'])} | "
                             f"{display(m['delivery_coverage'])} |")
        lines += ["", "| Case | AC | Expected | Observed | Outcome | Human support |",
                  "|---|---:|---|---|---|---|"]
        for key, data in report["cases"].items():
            lines.extend(f"| {key} | {r['criterion']} | {r['expected']} | {r['actual']} | "
                         f"{r['outcome']} | {r['support'] or 'N/A'} |" for r in data["criteria"])
    return "\n".join(lines) + "\n"
