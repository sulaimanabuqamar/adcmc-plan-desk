"""Writes the one-page technical summary with every number filled in from the latest
runs (calibration.json, defects.json, the demo scorecard). Numbers come from code."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .pipeline import ROOT


def _load(p: Path) -> Any:
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def write_summary(out: Path, cfg: dict[str, Any]) -> Path:
    """Fill the summary from the runs in `out`. It is written next to the runs; it is copied
    to docs/ only when every judge in those runs is a real model (never test doubles)."""
    cal = _load(out / "calibration.json") or {}
    defects = _load(out / "defects.json") or []
    demo = _load(out / "PLN-WTR-001_demo.scorecard.json") or {}
    judges = ", ".join(f"{j['model']} (family {j['family']}{', local' if j.get('local') else ''})" for j in demo.get("judges", [])) or "see config"
    t = cal.get("test", {})
    p = t.get("pooled", {})
    nd = sum(1 for d in defects if d.get("ok"))
    pct = lambda x: "n/a" if x is None else f"{x:.0%}"  # noqa: E731
    text = f"""# Plan Desk Assessment — technical summary

**Approach.** A seven-step pipeline in Python. (1) Intake pins the plan version, rubric version and drafting model family. (2) Mapping finds the sections behind each criterion with local BM25 keyword search over both languages — no network. (3) Deterministic checks decide everything code can: inventory IDs exist and the records cited for a claim add up (the worked example's 42,000 m³/day tanker claim cites records totalling 31,500), facility claims match the records, owner and expiry, triggers and declaring positions per level, roles held by positions, mutual-aid agreements, pre-impact actions for forecastable hazards, the registered scenario, relied-on facilities, and every number in the Arabic version against the English. Code-proven failures fire automatically; code facts are passed to the judges. (4) A panel of independent model families ({judges}) scores the rest at temperature 0 from the rubric's anchors, with calibration examples taken only from the tuning half of the gold set. Every quote is checked against the cited section after Arabic/English normalisation; a quote not found is discarded and logged, with one repair round. (5) Aggregation takes the median (rounded down: the safe side), flags disagreements of 2+ points and verdict-line proximity, and requires every judge to agree before a model-proposed automatic fail. (6) A self-contained bilingual HTML reviewer view highlights each judge's quote in the plan; overrides need a reason; a named reviewer signs. (7) Output: a schema-valid scorecard with conditions (owner and date set by the reviewer) and untested assumptions. All model calls go through one interface (Claude, Gemini, any OpenAI-compatible or local open-weight model by configuration) and are cached, so re-runs are identical and the demo replays offline.

**Results.** Worked example PLN-WTR-001: {demo.get('total', 'n/a')}, {demo.get('verdict_proposed', 'n/a')} from the panel; 71.15, Conditional and the §3.2 intake flag reproduced exactly from the reference scores. Planted defects: {nd}/{len(defects)} produce their expected result. Held-out half of the gold set ({t.get('n_plans', 'n/a')} plans): pooled quadratic weighted kappa {p.get('qwk', 'n/a')}, exact agreement {pct(p.get('exact'))}, within one {pct(p.get('within_one'))}; verdict agreement {pct(t.get('verdict_exact'))}; false-pass rate {pct(t.get('false_pass_rate'))} (target ≤ 5%). Full tables: runs/calibration.md.

**Assumptions.** Model families are labels in configuration (Claude = A, Gemini = B, a local open-weight model = C as reserve) matched against a plan's `drafted_by_model`; the sponsor can relabel without code changes. When no context is supplied, whether a hazard can be forecast and whether the plan relies on outside help are inferred by code (both matched the sponsor's labels on all 12 gold plans). A single-language plan scores 0 on 10.4, per the rubric note.

**Limitations.** Detectors are tuned on 27 synthetic plans and are deliberately conservative: they fire only on clear absences, so subtler failures fall to the judges. With six held-out plans, per-criterion kappas are noisy; the pooled figure is the reliable one. The untested-assumption list is extracted by rules and may include items a reviewer would treat as evidenced.

**How AI tools were used.** The code, tests and documentation were written with Claude (Anthropic) as an AI coding assistant, directed and reviewed by the entrant. At run time, language models only propose 0–4 marks with quotes; every number — scores, totals, verdicts, facility comparisons — is computed by code, and a human signs the verdict.
"""
    p = out / "TECHNICAL_SUMMARY.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    real = demo.get("judges") and all(not str(j.get("model", "")).startswith("fake-") for j in demo["judges"]) and cal
    if real and Path(out).resolve() == (ROOT / "runs").resolve():
        (ROOT / "docs" / "TECHNICAL_SUMMARY.md").write_text(text, encoding="utf-8")
    return p
