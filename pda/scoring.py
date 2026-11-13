"""Scores, verdicts and proximity flags. Pure code: no model ever touches a number here.
All rules are read from the rubric file (verdict_rules), with the brief's rules as the
documented meaning of each field."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .rubric import Rubric

ROUND = 2


def r2(x: float) -> float:
    # Python's round(): matches the sponsor's pack tooling exactly (PLN-TEL-022 total 73.125 -> 73.12).
    return round(x, ROUND)


@dataclass
class ScoreResult:
    domain_means: dict[str, float]
    domain_scores: dict[str, float]
    domain_contributions: dict[str, float]
    total: float
    weight_scored_4_pct: float
    lowest_domain: float
    missing: list[str] = field(default_factory=list)


def compute(rubric: Rubric, scores: dict[str, int | None]) -> ScoreResult:
    """Domain mean -> domain score (100*mean/4) -> total (sum w*mean/4).

    A criterion with no score (None) counts as 0 — "no quote, no score" — and is reported
    in `missing` so the reviewer sees it.
    """
    means, dscores, contrib = {}, {}, {}
    missing = []
    w4 = 0.0
    for did in rubric.domain_ids():
        d = rubric.domains[did]
        vals = []
        for c in d.criteria:
            s = scores.get(c.id)
            if s is None:
                missing.append(c.id)
                s = 0
            vals.append(int(s))
            if int(s) == 4:
                w4 += rubric.criterion_weight(c.id)
        mean = sum(vals) / len(vals)
        means[did] = mean
        dscores[did] = 100.0 * mean / 4.0
        contrib[did] = d.weight * mean / 4.0
    total = sum(contrib.values())
    w4pct = 100.0 * w4 / rubric.total_weight()
    return ScoreResult(
        domain_means={k: round(v, 4) for k, v in means.items()},
        domain_scores={k: r2(v) for k, v in dscores.items()},
        domain_contributions={k: r2(v) for k, v in contrib.items()},
        total=r2(total),
        weight_scored_4_pct=r2(w4pct),
        lowest_domain=r2(min(dscores.values())),
        missing=missing,
    )


def verdict(rubric: Rubric | None, total: float, domain_scores: list[float] | dict[str, float],
            automatic_fail: bool, weight_scored_4_pct: float, facility_flag: bool) -> str:
    """Pass / Conditional / Refused from the rubric's verdict_rules.

    Pass:        total >= 80, no auto-fail, no domain < 60, criteria scored 4 cover >= 20% of weight,
                 and no unresolved facility flag (a flag caps at Conditional).
    Conditional: no auto-fail, no domain < 40, and total >= 65 (65-79, or 80+ missing a Pass rule).
    Refused:     everything else (below 65, any auto-fail, two or more domains below 40, ...).
    """
    vr = (rubric.verdict_rules if rubric else None) or {}
    p = vr.get("Pass", {})
    c = vr.get("Conditional", {})
    pass_total = p.get("min_total", 80)
    pass_dom = p.get("min_domain_score", 60)
    pass_w4 = p.get("min_weight_scored_4_pct", 20)
    cond_total = c.get("min_total", 65)
    cond_dom = c.get("min_domain_score", 40)
    doms = list(domain_scores.values()) if isinstance(domain_scores, dict) else list(domain_scores)
    lowest = min(doms) if doms else 0.0
    if automatic_fail:
        return "Refused"
    if (total >= pass_total and lowest >= pass_dom and weight_scored_4_pct >= pass_w4 and not facility_flag):
        return "Pass"
    if total >= cond_total and lowest >= cond_dom:
        return "Conditional"
    return "Refused"


def proximity_flags(total: float, domain_scores: dict[str, float], margin: float = 3.0,
                    total_lines: tuple[float, ...] = (65.0, 80.0), domain_lines: tuple[float, ...] = (40.0, 60.0)) -> list[str]:
    """Flag the plan when the total is within `margin` of a verdict line, or a domain is
    within `margin` of a domain line: a small scoring change could flip the verdict."""
    flags = []
    for line in total_lines:
        if abs(total - line) <= margin:
            flags.append(f"total {total} is within {margin:g} points of {line:g}")
    for did, s in domain_scores.items():
        for line in domain_lines:
            if abs(s - line) <= margin:
                flags.append(f"domain {did} score {s} is within {margin:g} points of {line:g}")
    return flags


def auto_fail_from_score(rubric: Rubric, cid: str, score: int | None, context: dict[str, Any]) -> bool:
    """An automatic fail fires when its criterion scores at or below auto_fail_max_score,
    subject to auto_fail_applies_when (e.g. 9.2 only when the plan relies on outside help;
    7.1 only when the hazard can be forecast)."""
    c = rubric.criteria[cid]
    if c.auto_fail_max_score is None or score is None:
        return False
    applies = c.auto_fail_applies_when
    if applies and not context.get(applies, True):
        return False
    return int(score) <= int(c.auto_fail_max_score)
