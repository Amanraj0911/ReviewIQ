"""Separate development challenges. Only Input and offers may cross into assembly."""
from pathlib import Path

from benchmark import allocation
from benchmark.correctness.suite import Case, Labels, Suite, _validate_truth, digest, read

VERSION = "allocation-challenges-v1"
FINGERPRINT = "78277f033b23751e39d33b06debbeb33db4ffd283c60adf3320574a7b04bfd84"


def inputs():
    payment, narrow, _ = allocation.payment()
    stages, competing, _ = allocation.competing()
    stages.criteria[0].text = "Stage three must apply rule 22 before returning its event."
    stages.criteria[1].text = "Zero must pass the boundary check."
    gate = """bool Admit(Job job) {
    if (job.Exists) {
        if (job.Locked) {
            return false;
        }
        return Policy.Retry(job);
    }
    return true;
}
bool IsDisabled() {
    return true;
}
"""
    files = {"Gate.cs": gate, "Rule.cs": "static bool Retry(Job job) {\n    return job.Failed;\n}\n",
             "Worker.cs": "bool Run(Job job) {\n    if (!Admit(job)) return false;\n    return Send(job);\n}\n"}
    inline = allocation.example(files, files | {"Gate.cs": gate.replace("Policy.Retry(job)", "job.Failed")},
                                ["An existing unlocked failed job must reach Send.",
                                 "Locked existing jobs must never be sent."])
    worker = [("Worker.cs", 3, 3), ("Gate.cs", 6, 6), ("Rule.cs", 2, 2)]
    original = """def dispatch(task, queue):
    if task.ready:
        if task.owner:
            if task.owner.suspended:
                return False
            return queue.publish(task)
    return False

def unrelated(queue):
    return queue.flush()
"""
    lost = original.replace("            if task.owner.suspended:\n                return False\n", "")
    queue = allocation.example({"tasks.py": original}, {"tasks.py": lost},
                               ["Never publish work for a suspended owner.",
                                "The queue must durably replicate every published item before returning."])
    queue.limitations = ["The implementation of the external queue is unavailable."]
    hits = {(i, side): [("tasks.py", n, n)] for i in (1, 2) for side, n in (("base", 6), ("head", 4))}
    return {"supp-01": (payment, narrow), "supp-02": (stages, competing),
            "supp-03": (inline, worker), "supp-04": (queue, hits)}


def load():
    annotations = read(Path(__file__).with_name("challenge_labels.json"))
    cases, material, offers = {}, [], {}
    for key, (item, hits) in inputs().items():
        item.repository_id += int(key[-2:])
        lines = item.verified_lines()
        label = annotations[key]
        requirements = []
        for i, (verdict, explanation, behavior, locations) in enumerate(label["criteria"], 1):
            spans = [dict(side=side, path=path, start=start, end=end) for side, path, start, end in locations]
            requirements.append(dict(criterion=i, verdict=verdict, explanation=explanation,
                                     behavior=behavior, alternatives=[spans]))
        gold = Labels(split="dev", family=key, category=label["category"], domain="Supplemental",
                      language=label["language"], repository_id=item.repository_id, base=item.base,
                      head=item.head, requirements=requirements)
        _validate_truth(item, gold, lines)
        cases[key] = Case(gold, lines, item)
        offers[key] = hits
        material.append([key, item.model_dump(), sorted(hits.items()) if isinstance(hits, dict) else hits])
    fingerprint = digest([VERSION, material, annotations])
    if fingerprint != FINGERPRINT:
        raise ValueError("Supplemental inputs, candidates or independent labels changed: " + fingerprint)
    return Suite(VERSION, fingerprint, cases), offers
