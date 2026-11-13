"""Pipeline step 5 — aggregate the panel and apply what code has proven.

* Median of the valid judge scores per criterion. With an even number of judges the
  median can fall between two levels; it is rounded DOWN, the conservative choice for a
  tool whose worst error is a false pass.
* Flag a criterion when valid judges differ by 2 points or more.
* Code findings override: a fixed score replaces the median; a cap lowers it; a floor raises it.
* A model-proposed automatic fail needs every valid judge to agree. A found automatic fail
  (proven by code in the text) fires whatever the score.
"""
from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from typing import Any

from .checks import CheckReport
from .judge import JudgeRun
from .rubric import Rubric
from .scoring import auto_fail_from_score


@dataclass
class CriterionResult:
    id: str
    score: int | None
    judge_scores: list[int | None]
    quote: str | None
    section_ref: str | None
    flags: list[str] = field(default_factory=list)
    reasons: dict[str, str | None] = field(default_factory=dict)
    judge_quotes: dict[str, dict[str, Any]] = field(default_factory=dict)
    source: str = "panel"          # panel | code | panel+code
    auto_fail: dict[str, Any] | None = None
    mapped_refs: list[str] = field(default_factory=list)

    def record(self) -> dict[str, Any]:
        """The scorecard-schema shape (plus additive fields — never renamed or dropped)."""
        return {"id": self.id, "score": self.score, "judge_scores": self.judge_scores, "quote": self.quote,
                "auto_fail_not_applied": bool(self.auto_fail and self.auto_fail.get("source") == "not_applied"),
                "section_ref": self.section_ref, "flags": self.flags, "source": self.source,
                "reasons": self.reasons, "judge_evidence": self.judge_quotes, "mapped_sections": self.mapped_refs}


def median_down(vals: list[int]) -> int:
    m = statistics.median(vals)
    return int(math.floor(m))


def combine(valid: list[tuple[Any, Any]], tie_break: str = "down") -> int:
    """Median of the valid judge scores. When the median falls between two levels (an even
    number of judges disagreeing), `tie_break` decides: "down" (default, the safe side),
    "up", or "judge:<name>" (take that judge's level). Chosen on the tuning half only."""
    vals = [j.score for _, j in valid]
    m = statistics.median(vals)
    if m == int(m):
        return int(m)
    if tie_break == "up":
        return int(math.ceil(m))
    if tie_break.startswith("judge:"):
        name = tie_break.split(":", 1)[1]
        for r, j in valid:
            if r.judge == name:
                return int(j.score)
    return int(math.floor(m))


def aggregate(rubric: Rubric, runs: list[JudgeRun], checks: CheckReport, mapped: dict[str, list[str]],
              zero_by_code: set[str], disagreement: int = 2, tie_break: str = "down") -> tuple[dict[str, CriterionResult], list[dict[str, Any]]]:
    results: dict[str, CriterionResult] = {}
    autofails: list[dict[str, Any]] = []
    ctx = checks.context
    for cid in rubric.criterion_ids():
        crit = rubric.criteria[cid]
        js = [r.scores.get(cid) for r in runs]
        judge_scores = [j.score if (j and j.valid) else None for j in js]
        valid = [(r, j) for r, j in zip(runs, js) if j and j.valid]
        flags: list[str] = []
        res = CriterionResult(cid, None, judge_scores, None, None, flags, mapped_refs=mapped.get(cid, []))
        for r, j in zip(runs, js):
            if j is None:
                continue
            res.reasons[r.judge] = j.reason
            res.judge_quotes[r.judge] = {"score": j.raw_score if not j.valid else j.score, "quote": j.quote, "section_ref": j.section_ref,
                                         "status": j.status, "repaired": j.repaired}
            if j.status == "fabricated":
                flags.append(f"fabricated quote from {r.judge} discarded")
        if cid in zero_by_code:
            res.score, res.source = 0, "code"
            flags.append("nothing in the plan to point at: scored 0 by code without a model call")
        elif valid:
            vals = [j.score for _, j in valid]
            res.score = combine(valid, tie_break)
            if max(vals) - min(vals) >= disagreement:
                flags.append(f"judges disagree by {max(vals) - min(vals)} points")
            if len(valid) < len(runs):
                flags.append(f"only {len(valid)} of {len(runs)} judges gave a verified answer")
            # Evidence: a verified quote from a judge whose score is closest to the final score.
            best = sorted(valid, key=lambda rj: (abs(rj[1].score - res.score), rj[1].quote is None))[0][1]
            res.quote, res.section_ref = best.quote, best.section_ref
        else:
            flags.append("no verified evidence from any judge: no quote, no score")
        # ---- code findings --------------------------------------------------------
        for f in checks.for_criterion(cid):
            before = res.score
            if f.score is not None:
                res.score, res.source = f.score, "code"
                if f.quote and f.section_ref:
                    res.quote, res.section_ref = f.quote, f.section_ref
                elif f.score == 0:
                    res.quote, res.section_ref = None, None
            if f.max_score is not None and res.score is not None and res.score > f.max_score:
                res.score = f.max_score
                res.source = "panel+code"
            if f.min_score is not None and res.score is not None and res.score < f.min_score:
                res.score = f.min_score
                res.source = "panel+code"
            if before != res.score and before is not None:
                flags.append(f"code check ({f.check}) changed {before} -> {res.score}: {f.message}")
            elif f.score is not None or f.auto_fail:
                flags.append(f"code check ({f.check}): {f.message}")
            if f.auto_fail:
                autofails.append({"criterion": cid, "reason": f.message, "source": "found",
                                  "section_ref": f.section_ref, "quote": f.quote})
                res.auto_fail = autofails[-1]
        # A cap/fixed score can leave a quote that supports a higher level: keep it only if
        # it still came from a verified judge answer at the final score or lower.
        if res.score is not None and res.score > 0 and res.quote is None:
            flags.append("score set by code: no plan quote attached")
        if res.score == 0 and res.source != "panel":
            res.quote = res.quote if any(f.quote for f in checks.for_criterion(cid)) else None
        # ---- score-based automatic fail (needs every judge to agree) ---------------
        if res.auto_fail is None and auto_fail_from_score(rubric, cid, res.score, ctx):
            code_decided = res.source in ("code", "panel+code") and any(
                (f.score is not None or f.max_score is not None) for f in checks.for_criterion(cid))
            unanimous = bool(valid) and all(auto_fail_from_score(rubric, cid, j.score, ctx) for _, j in valid)
            if code_decided or unanimous or cid in zero_by_code:
                autofails.append({"criterion": cid, "reason": crit.auto_fail_en or "automatic fail", "source": "score"})
                res.auto_fail = autofails[-1]
            else:
                flags.append("automatic fail proposed by some judges only: not applied (needs every judge); reviewer to decide")
                res.auto_fail = {"criterion": cid, "reason": crit.auto_fail_en or "automatic fail", "source": "not_applied"}
        res.flags = flags
        results[cid] = res
    return results, autofails
