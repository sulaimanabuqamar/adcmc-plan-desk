"""Developer tool: run the deterministic checks on every starter-pack plan with known
scores and report any finding that contradicts the known score (a false positive), and
any expected defect result the checks miss."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pda.adapter import StarterPackAdapter  # noqa: E402
from pda.checks import run_checks  # noqa: E402
from pda.facility import FacilityRegistry  # noqa: E402

root = Path(__file__).resolve().parents[1] / "data" / "starter_pack"
a = StarterPackAdapter(root)
reg = FacilityRegistry(a.facilities(), a.sub_assets(), a.facility_scores())
inv = a.inventory()


def known_sets():
    ref = json.load(open(root / "reference/PLN-WTR-001_reference_scores.json"))
    yield a.find_plan("PLN-WTR-001"), {c["id"]: c["score"] for c in ref["criteria"]}, [], None, ref["context"]
    g = json.load(open(root / "gold/gold_scores.json"))
    for p in g["plans"]:
        plan = a.load_plan_files([root / "gold" / f for f in p["files"]])
        yield plan, p["scores"], [x["criterion"] for x in p["automatic_fails"]], None, p["context"]
    e = json.load(open(root / "defects/expected_results.json"))
    base = e["baseline"]
    yield a.load_plan_files([root / "plans/PLN-HEAT-002.en.json", root / "plans/PLN-HEAT-002.ar.json"]), base["scores"], [], None, base["context"]
    for d in e["defects"]:
        plan = a.load_plan_files([root / "defects" / f for f in d["files"]])
        s = dict(base["scores"])
        s.update(d["indicative_scores_changed"])
        yield plan, s, d["indicative_automatic_fails"], d, base["context"]


def main(use_context=True):
    problems = 0
    for plan, scores, afs, defect, ctx in known_sets():
        rep = run_checks(plan, a.links_for(plan), inv, reg, ctx if use_context else None)
        tag = f"{plan.plan_id} {plan.version}"
        scores = dict(scores)
        if len(plan.versions) == 1:
            scores["10.4"] = 0  # rubric note: one language version -> 10.4 scores 0
        for f in rep.findings:
            gs = scores.get(f.criterion)
            bad = []
            if f.score is not None and gs is not None and f.score != gs:
                bad.append(f"fixed {f.score} != known {gs}")
            if f.max_score is not None and gs is not None and gs > f.max_score:
                bad.append(f"cap {f.max_score} < known {gs}")
            if f.min_score is not None and gs is not None and gs < f.min_score:
                bad.append(f"floor {f.min_score} > known {gs}")
            if f.auto_fail and f.criterion not in afs:
                bad.append("auto-fail not in known set")
            if bad:
                problems += 1
                print(f"FALSE+ {tag} {f.criterion} {f.check}: {'; '.join(bad)} | {f.message}")
        if defect:
            crit = defect["criterion"]
            if defect["expected_result_type"] == "automatic_fail":
                hit = any(f.criterion == crit and f.auto_fail for f in rep.findings)
            elif defect["expected_result_type"] == "max_score":
                hit = any(f.criterion == crit and ((f.max_score is not None and f.max_score <= defect["max_score"]) or
                                                   (f.score is not None and f.score <= defect["max_score"])) for f in rep.findings)
            else:
                hit = bool(rep.facility_flags)
            print(f"{'CAUGHT' if hit else 'MISSED'} {defect['id']} {defect['defect']}")
            if not hit:
                problems += 1
        elif rep.facility_flags and plan.plan_id != "PLN-WTR-001":
            problems += 1
            print(f"FALSE+ facility flag on {tag}: {rep.facility_flags}")
    print("context inferred" if not use_context else "context given", "problems:", problems)
    return problems


if __name__ == "__main__":
    p1 = main(True)
    p2 = main(False)
    sys.exit(1 if (p1 or p2) else 0)
