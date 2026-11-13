"""Calibration harness: how far does the system agree with the sponsor's assessors?

The gold set is split in half (config [calibration]). Judges only ever see calibration
examples from the tuning half. We report on the held-out half:
  * per-criterion agreement: quadratic weighted kappa, exact and within-one agreement
  * a pooled kappa over every criterion score
  * the verdict confusion matrix (human rows x system columns)
  * the false-pass rate: plans the system rates higher than the human verdict
Every reviewer override can be appended to a growing labelled set (overrides.jsonl).
"""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any

VERDICTS = ["Refused", "Conditional", "Pass"]
RANK = {v: i for i, v in enumerate(VERDICTS)}


def qwk(a: list[int], b: list[int], k: int = 5) -> float | None:
    """Quadratic weighted kappa between two raters on an ordinal 0..k-1 scale."""
    n = len(a)
    if n == 0:
        return None
    O = [[0.0] * k for _ in range(k)]
    for x, y in zip(a, b):
        O[x][y] += 1
    ha = [sum(O[i]) for i in range(k)]
    hb = [sum(O[i][j] for i in range(k)) for j in range(k)]
    num = den = 0.0
    for i in range(k):
        for j in range(k):
            w = (i - j) ** 2 / (k - 1) ** 2
            E = ha[i] * hb[j] / n
            num += w * O[i][j]
            den += w * E
    if den == 0:
        return 1.0 if num == 0 else 0.0
    return 1.0 - num / den


def metrics(pairs: list[dict[str, Any]], rubric_ids: list[str]) -> dict[str, Any]:
    """pairs: [{plan_id, human_scores, system_scores, human_verdict, system_verdict}]"""
    per = {}
    allh, alls = [], []
    for cid in rubric_ids:
        h = [p["human_scores"][cid] for p in pairs if p["system_scores"].get(cid) is not None]
        s = [int(p["system_scores"][cid]) for p in pairs if p["system_scores"].get(cid) is not None]
        allh += h
        alls += s
        if not h:
            continue
        per[cid] = {"n": len(h), "qwk": None if len(set(h)) == 1 and len(set(s)) == 1 else _r(qwk(h, s)),
                    "exact": _r(sum(x == y for x, y in zip(h, s)) / len(h)),
                    "within_one": _r(sum(abs(x - y) <= 1 for x, y in zip(h, s)) / len(h)),
                    "mean_diff": _r(sum(y - x for x, y in zip(h, s)) / len(h))}
    cm = {hv: {sv: 0 for sv in VERDICTS} for hv in VERDICTS}
    false_pass = []
    for p in pairs:
        cm[p["human_verdict"]][p["system_verdict"]] += 1
        if RANK[p["system_verdict"]] > RANK[p["human_verdict"]]:
            false_pass.append(p["plan_id"])
    n = len(pairs)
    return {"n_plans": n, "per_criterion": per,
            "pooled": {"n": len(allh), "qwk": _r(qwk(allh, alls)), "exact": _r(sum(x == y for x, y in zip(allh, alls)) / max(1, len(allh))),
                       "within_one": _r(sum(abs(x - y) <= 1 for x, y in zip(allh, alls)) / max(1, len(allh))),
                       "mean_diff": _r(sum(y - x for x, y in zip(allh, alls)) / max(1, len(allh)))},
            "verdict_confusion": cm, "verdict_exact": _r(sum(p["human_verdict"] == p["system_verdict"] for p in pairs) / max(1, n)),
            "false_pass_rate": _r(len(false_pass) / max(1, n)), "false_passes": false_pass,
            "total_mae": _r(sum(abs(p["human_total"] - p["system_total"]) for p in pairs) / max(1, n)),
            "plans": [{k: p[k] for k in ("plan_id", "human_verdict", "system_verdict", "human_total", "system_total")} for p in pairs]}


def _r(x: float | None) -> float | None:
    return None if x is None else round(x, 3)


def to_markdown(res: dict[str, Any], title: str) -> str:
    L = [f"# {title}", ""]
    for split in ("test", "tune"):
        m = res.get(split)
        if not m:
            continue
        L += [f"## {'Held-out half (reported)' if split == 'test' else 'Tuning half (for reference only)'} — {m['n_plans']} plans", ""]
        p = m["pooled"]
        L += [f"- Pooled over all criterion scores (n={p['n']}): quadratic weighted kappa **{p['qwk']}**, exact **{p['exact']:.0%}**, within one **{p['within_one']:.0%}**, mean difference (system − human) {p['mean_diff']:+}",
              f"- Verdict agreement: **{m['verdict_exact']:.0%}**. False-pass rate: **{m['false_pass_rate']:.0%}** (target ≤ 5%){' — ' + ', '.join(m['false_passes']) if m['false_passes'] else ''}",
              f"- Mean absolute difference in total score: {m['total_mae']}", "",
              "| Plan | Human | System | Human total | System total |", "|---|---|---|---|---|"]
        for pl in m["plans"]:
            L.append(f"| {pl['plan_id']} | {pl['human_verdict']} | {pl['system_verdict']} | {pl['human_total']} | {pl['system_total']} |")
        L += ["", "Verdict confusion matrix (rows: human, columns: system)", "", "| | Refused | Conditional | Pass |", "|---|---|---|---|"]
        for hv in VERDICTS:
            L.append(f"| {hv} | " + " | ".join(str(m["verdict_confusion"][hv][sv]) for sv in VERDICTS) + " |")
        L += ["", "Per-criterion agreement", "", "| Criterion | n | QWK | exact | within one | mean diff |", "|---|---|---|---|---|---|"]
        for cid, v in m["per_criterion"].items():
            L.append(f"| {cid} | {v['n']} | {'—' if v['qwk'] is None else v['qwk']} | {v['exact']:.0%} | {v['within_one']:.0%} | {v['mean_diff']:+} |")
        L.append("")
    d = res.get("defects")
    if d:
        L += ["## Planted defects", "", "| Defect | Expected | Result | System verdict |", "|---|---|---|---|"]
        for x in d:
            L.append(f"| {x['id']} {x['defect']} | {x['expected']} | {'PASS' if x['ok'] else 'FAIL'} | {x['verdict']} |")
        L.append("")
    return "\n".join(L)


def append_overrides(final_scorecard: dict[str, Any], path: str | Path) -> int:
    """Every reviewer override joins a growing labelled set."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with open(path, "a", encoding="utf-8") as f:
        for o in final_scorecard.get("review", {}).get("overrides", []):
            crit = next((c for c in final_scorecard["criteria"] if c["id"] == o["criterion"]), {})
            f.write(json.dumps({"plan_id": final_scorecard["plan_id"], "plan_version": final_scorecard["plan_version"],
                                "rubric_version": final_scorecard["rubric_version"], "run_id": final_scorecard["run_id"],
                                "criterion": o["criterion"], "system_score": o.get("from"), "reviewer_score": o["to"],
                                "reason": o["reason"], "reviewer": final_scorecard["review"]["reviewer"],
                                "judge_evidence": crit.get("judge_evidence")}, ensure_ascii=False) + "\n")
            n += 1
    return n
