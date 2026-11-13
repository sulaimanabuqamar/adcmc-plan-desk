"""The seven-step pipeline: intake -> map -> deterministic checks -> judge panel ->
aggregate -> (human review) -> output."""
from __future__ import annotations

import datetime as dt
import json
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import scoring
from .adapter import Plan, StarterPackAdapter
from .aggregate import CriterionResult, aggregate
from .checks import CheckReport, run_checks, sentences
from .facility import FacilityRegistry
from .judge import PROMPT_VERSION, Judge, JudgeRun
from .mapping import Mapper
from .models import ModelClient, ModelSpec, make_client
from .rubric import Rubric

ROOT = Path(__file__).resolve().parents[1]
TZ = dt.timezone(dt.timedelta(hours=4))


def load_config(path: str | Path | None = None) -> dict[str, Any]:
    p = Path(path) if path else ROOT / "config" / "default.toml"
    with open(p, "rb") as f:
        cfg = tomllib.load(f)
    cfg["_path"] = str(p)
    return cfg


def resolve(p: str | Path) -> Path:
    p = Path(p)
    return p if p.is_absolute() else ROOT / p


def family_label(s: str | None) -> str | None:
    if not s:
        return None
    return re.sub(r"^family[-_ ]?", "", str(s).strip(), flags=re.I).upper()


# --------------------------------------------------------------------------------------
@dataclass
class Assessment:
    scorecard: dict[str, Any]
    criteria: dict[str, CriterionResult]
    checks: CheckReport
    runs: list[JudgeRun]
    plan: Plan
    score: scoring.ScoreResult
    extras: dict[str, Any] = field(default_factory=dict)


class Assessor:
    def __init__(self, config: dict[str, Any] | None = None, adapter: StarterPackAdapter | None = None,
                 clients: list[ModelClient] | None = None, offline: bool = False):
        self.cfg = config or load_config()
        self.adapter = adapter or StarterPackAdapter(resolve(self.cfg["data"]["root"]))
        self.rubric: Rubric = self.adapter.rubric(str(resolve(self.cfg["data"]["rubric"])))
        problems = self.rubric.validate()
        if problems:
            raise ValueError("rubric invalid: " + "; ".join(problems))
        self.registry = FacilityRegistry(self.adapter.facilities(), self.adapter.sub_assets(), self.adapter.facility_scores())
        run = self.cfg.get("run", {})
        self.cache_dir = resolve(run.get("cache_dir", "cache"))
        self.offline = offline
        if clients is not None:
            self.clients = clients
        else:
            self.clients = [make_client(ModelSpec.from_dict(j), self.cache_dir, offline) for j in self.cfg.get("judges", [])]
        self._exemplars: dict[str, list[dict]] | None = None

    # ---- calibration examples (tuning half of the gold set only) -----------------------
    def exemplars(self) -> dict[str, list[dict]]:
        if self._exemplars is not None:
            return self._exemplars
        cal = self.cfg.get("calibration", {})
        tune = set(cal.get("tune", []))
        n = int(cal.get("examples_per_criterion", 3))
        out: dict[str, list[dict]] = {}
        gold_path = self.adapter.root / "gold" / "gold_scores.json"
        if tune and gold_path.exists() and n > 0:
            gold = json.loads(gold_path.read_text(encoding="utf-8"))
            pool: dict[str, list[dict]] = {}
            for p in gold["plans"]:
                if p["plan_id"] not in tune:
                    continue
                for c in p.get("criteria", []):
                    pool.setdefault(c["id"], []).append({"score": c["score"], "quote": c.get("quote"),
                                                         "plan_title": p.get("title_en", p["plan_id"])})
                for cid, s in p["scores"].items():
                    if not any(x["plan_title"] == p.get("title_en", p["plan_id"]) for x in pool.get(cid, [])):
                        pool.setdefault(cid, []).append({"score": s, "quote": None, "plan_title": p.get("title_en", p["plan_id"])})
            for cid, items in pool.items():
                chosen, seen = [], set()
                # Prefer a spread of score levels, with quotes.
                for it in sorted(items, key=lambda x: (x["quote"] is None, -x["score"])):
                    if it["score"] in seen or (it["quote"] is None and it["score"] > 0):
                        continue
                    seen.add(it["score"])
                    chosen.append(it)
                out[cid] = sorted(chosen, key=lambda x: x["score"])[:n]
        self._exemplars = out
        return out

    def exemplars_for(self, plan: Plan) -> dict[str, list[dict]]:
        """Never show a plan its own scores."""
        title = plan.get("title_en")
        return {cid: [e for e in ex if e["plan_title"] != title] for cid, ex in self.exemplars().items()}

    def refresh_registry(self) -> None:
        """Rebuild the facility registry after new reference records were loaded."""
        self.registry = FacilityRegistry(self.adapter.facilities(), self.adapter.sub_assets(), self.adapter.facility_scores())

    def tie_break(self) -> str:
        tb = str(self.cfg.get("run", {}).get("tie_break", "down"))
        if tb == "auto":
            p = resolve(self.cfg.get("run", {}).get("output_dir", "runs")) / "tuning.json"
            if p.exists():
                return json.loads(p.read_text(encoding="utf-8")).get("tie_break", "down")
            return "down"
        return tb

    # ---- panel selection ---------------------------------------------------------------
    @staticmethod
    def _usable(c: ModelClient) -> bool:
        """A reserve that needs an API key is only considered when the key is set. When
        replaying from the cache, only a reserve that has cached answers is considered, so a
        replay picks the same reserve the original run used."""
        import os
        if c.offline:
            d = c.cache_dir / c.spec.model.replace("/", "_").replace(":", "_") if c.cache_dir else None
            return bool(d and d.exists() and any(d.rglob("*.json")))
        return not c.spec.api_key_env or bool(os.environ.get(c.spec.api_key_env))

    @staticmethod
    def _families(c: ModelClient) -> set[str]:
        """A judge's family label plus any aliases (e.g. "anthropic", "claude")."""
        names = {family_label(c.spec.family)}
        names |= {family_label(a) for a in c.spec.extra.get("aliases", [])}
        return {n for n in names if n}

    def panel_for(self, plan: Plan) -> tuple[list[ModelClient], list[str]]:
        drafted = family_label(plan.get("drafted_by_model"))
        notes = []
        panel = [c for c in self.clients if c.spec.role == "panel"]
        reserve = [c for c in self.clients if c.spec.role == "reserve" and self._usable(c)]
        if drafted:
            barred = [c for c in panel if drafted in self._families(c)]
            for c in barred:
                notes.append(f"{c.spec.name} (family {c.spec.family}) barred: the plan was drafted by family {drafted}")
            panel = [c for c in panel if drafted not in self._families(c)]
            reserve = [c for c in reserve if drafted not in self._families(c)]
        while len({family_label(c.spec.family) for c in panel}) < 2 and reserve:
            c = reserve.pop(0)
            panel.append(c)
            notes.append(f"reserve judge {c.spec.name} (family {c.spec.family}) joined so that two families judge")
        fams = {family_label(c.spec.family) for c in panel}
        if len(fams) < 2:
            notes.append("WARNING: fewer than two model families are available for this plan")
        return panel, notes

    # ---- the pipeline -------------------------------------------------------------------
    def assess(self, plan: Plan, lang: str | None = None, run_id: str | None = None,
               context: dict[str, Any] | None = None, reference_scores: dict[str, int] | None = None) -> Assessment:
        lang = lang or self.cfg.get("run", {}).get("language", "en")
        if lang not in plan.versions:
            lang = plan.primary_lang
        # 1 intake
        links = self.adapter.links_for(plan)
        # 3 deterministic checks
        checks = run_checks(plan, links, self.adapter.inventory(), self.registry, context)
        # 2 map
        mapper = Mapper(plan, self.rubric, k=int(self.cfg.get("run", {}).get("mapping_k", 6)))
        mapped = mapper.map_all()
        if lang != plan.primary_lang:
            mapped = {cid: [type(b)(b.ref, (plan.block(b.ref, lang) or {}).get("heading", b.heading),
                                    (plan.block(b.ref, lang) or {}).get("text", b.text), b.score) for b in bl] for cid, bl in mapped.items()}
        zero_by_code = {cid for cid, bl in mapped.items() if not bl}
        runs: list[JudgeRun] = []
        panel_notes: list[str] = []
        if reference_scores is not None:
            # Reference mode: assessor scores stand in for the panel (worked-example gate test).
            run = JudgeRun("reference", "reference", "assessor reference scores")
            from .judge import JudgeScore
            for cid in self.rubric.criterion_ids():
                s = reference_scores.get(cid)
                run.scores[cid] = JudgeScore(cid, s, None, None, "reference score", s is not None, "verified", "reference")
            runs = [run]
            results, autofails = aggregate(self.rubric, runs, CheckReport(facility_flags=checks.facility_flags, context=checks.context),
                                           {k: [b.ref for b in v] for k, v in mapped.items()}, set())
            judges_public = [{"model": "assessor reference scores", "family": "human", "local": True}]
        else:
            panel, panel_notes = self.panel_for(plan)
            exemplars = self.exemplars_for(plan)
            facts = checks.facts
            def run_one(client):
                judge = Judge(client, self.rubric)
                todo = [c for c in self.rubric.criterion_ids() if c not in zero_by_code]
                if client.spec.granularity == "plan":
                    groups = [todo]
                    blocks = [plan.blocks(lang)]
                else:
                    groups, blocks = [], []
                    for did in self.rubric.domain_ids():
                        cids = [c.id for c in self.rubric.domains[did].criteria if c.id in todo]
                        if not cids:
                            continue
                        refs = []
                        for c in cids:
                            for b in mapped[c]:
                                if b.ref not in refs:
                                    refs.append(b.ref)
                        order = [b["ref"] for b in plan.blocks(lang)]
                        refs.sort(key=lambda r: order.index(r) if r in order else 999)
                        groups.append(cids)
                        blocks.append([plan.block(r, lang) for r in refs if plan.block(r, lang)])
                return judge.judge(plan, groups, blocks, facts, exemplars, lang)
            # Judges are independent: run them side by side.
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=max(1, len(panel))) as ex:
                runs = list(ex.map(run_one, panel))
            # The panel must really be two families: a judge that failed (quota, a local server not
            # running, a wrong model id) is replaced by the next reserve; if that is not possible
            # the run stops instead of producing a single-family scorecard.
            todo_n = max(1, len([c for c in self.rubric.criterion_ids() if c not in zero_by_code]))
            def healthy(r):
                # Usable answers: verified quotes or a verified "absent". A judge whose answers were
                # mostly missing, unparseable or fabricated does not count as a second family.
                return sum(1 for js in r.scores.values() if js.valid) >= 0.5 * todo_n
            used = {c.spec.name for c in panel}
            drafted = family_label(plan.get("drafted_by_model"))
            spare = [c for c in self.clients if c.spec.role == "reserve" and c.spec.name not in used and drafted not in self._families(c) and self._usable(c)]
            while len({family_label(r.family) for r in runs if healthy(r)}) < 2 and spare:
                c = spare.pop(0)
                panel_notes.append(f"reserve judge {c.spec.name} (family {c.spec.family}) joined because a panel judge gave too few usable answers")
                panel.append(c)
                runs.append(run_one(c))
            bad = [r for r in runs if not healthy(r)]
            for r in bad:
                panel_notes.append(f"judge {r.judge} gave usable answers for fewer than half the criteria: " + "; ".join(r.log[:2]))
            if len({family_label(r.family) for r in runs if healthy(r)}) < 2 and not self.cfg.get("run", {}).get("allow_partial_panel", False):
                from .models import ModelError
                raise ModelError(f"{plan.plan_id}: fewer than two model families gave usable answers — " +
                                 " | ".join(f"{r.judge}: {'; '.join(r.log[-2:] or ['no verified answers'])[:400]}" for r in bad) +
                                 ". Fix the judge (python -m pda check-keys) and run again; answers already received are cached.")
            results, autofails = aggregate(self.rubric, runs, checks, {k: [b.ref for b in v] for k, v in mapped.items()},
                                           zero_by_code, int(self.cfg.get("run", {}).get("disagreement", 2)), self.tie_break())
            judges_public = [c.spec.public() | {"name": c.spec.name} for c in panel]
        return self._assemble(plan, lang, results, autofails, checks, runs, judges_public, panel_notes, run_id, links)

    # ---- step 7 output --------------------------------------------------------------------
    def _assemble(self, plan, lang, results, autofails, checks, runs, judges_public, panel_notes, run_id, links) -> Assessment:
        scores = {cid: r.score for cid, r in results.items()}
        sr = scoring.compute(self.rubric, scores)
        has_flag = bool(checks.facility_flags)
        verdict = scoring.verdict(self.rubric, sr.total, sr.domain_scores, bool(autofails), sr.weight_scored_4_pct, has_flag)
        margin = float(self.cfg.get("run", {}).get("proximity_margin", 3.0))
        plan_flags = scoring.proximity_flags(sr.total, sr.domain_scores, margin)
        conditions = []
        if verdict in ("Pass", "Conditional"):
            for fl in checks.facility_flags:
                conditions.append({"criterion": None,
                                   "text": f"Correct the claim in Section {fl['section_ref']}: the plan states {fl['claim']['field']} = "
                                           f"{fl['claim']['value']}, but the facility record for {fl['asset_id']} says {fl['record_value']}",
                                   "owner": None, "due": None, "facility_flag": {"section_ref": fl["section_ref"], "asset_id": fl["asset_id"]}})
            order = self.rubric.criterion_ids()
            low = [c for c in order if (scores.get(c) or 0) < 3]
            if has_flag and "8.4" in low:
                low.remove("8.4")
                low.insert(0, "8.4")
            for c in low:
                crit = self.rubric.criteria[c]
                conditions.append({"criterion": c, "text": crit.condition_en or f"Raise criterion {c} to at least 3",
                                   "text_ar": crit.condition_ar, "owner": None, "due": None})
        untested = untested_assumptions(plan, links)
        # Deterministic run identity: the same plan, rubric, panel and prompts always give the
        # same run_id, and computed_at is the time of the latest model answer used — so a
        # re-run from the call cache reproduces the scorecard byte for byte.
        import hashlib
        h = hashlib.sha256()
        for lg in sorted(plan.versions):
            h.update(json.dumps(plan.versions[lg], sort_keys=True, ensure_ascii=False).encode())
        h.update(json.dumps(self.rubric.data, sort_keys=True, ensure_ascii=False).encode())
        h.update(json.dumps([{k: j[k] for k in ("model", "family", "local")} for j in judges_public], sort_keys=True).encode())
        h.update(PROMPT_VERSION.encode())
        h.update(lang.encode())
        rid = run_id or f"RA-{plan.plan_id}-{h.hexdigest()[:10]}"
        stamps = sorted(c.get("created_at") for r in runs for c in r.calls if c.get("created_at"))
        now = _iso(stamps[-1]) if stamps else dt.datetime.now(TZ).replace(microsecond=0).isoformat()
        crit_records = [results[c].record() for c in self.rubric.criterion_ids()]
        # Highlight positions for the reviewer view, located in the judged text by code.
        from .textnorm import find_span
        for rec in crit_records:
            for ev in rec["judge_evidence"].values():
                if ev.get("status") == "verified" and ev.get("quote") and ev.get("section_ref"):
                    blk = plan.block(ev["section_ref"], lang)
                    ev["span"] = find_span(ev["quote"], blk["text"]) if blk else None
        for rf in checks.resource_flags:
            blk = plan.block(rf["section_ref"], "en" if "en" in plan.versions else None)
            rf["span"] = find_span(rf.get("sentence"), blk["text"]) if blk else None
        scorecard = {
            "plan_id": plan.plan_id,
            "plan_version": plan.version,
            "rubric_version": self.rubric.version,
            "run_id": rid,
            "judges": [{"model": j["model"], "family": j["family"], "local": j["local"], **({"name": j["name"]} if "name" in j else {})} for j in judges_public],
            "criteria": crit_records,
            "domain_scores": sr.domain_scores,
            "total": sr.total,
            "automatic_fails": [{"criterion": a["criterion"], "reason": a["reason"], "source": a.get("source")} for a in autofails],
            "facility_flags": [{"section_ref": f["section_ref"], "asset_id": f["asset_id"], "claim": f["claim"], "record_value": f["record_value"]}
                               for f in checks.facility_flags],
            "verdict_proposed": verdict,
            "conditions": conditions,
            "untested_assumptions": untested,
            "review": {"reviewer": None, "verdict_final": None, "overrides": []},
            "computed_at": now,
            # ---- additive traceability fields (allowed: add, never rename or drop) ----
            "plan_language_judged": lang,
            "languages_supplied": sorted(plan.versions),
            "drafted_by_model": plan.get("drafted_by_model"),
            "weight_scored_4_pct": sr.weight_scored_4_pct,
            "domain_contributions": sr.domain_contributions,
            "plan_flags": plan_flags,
            "panel_notes": panel_notes,
            "context": {k: v for k, v in checks.context.items() if k in ("hazard_forecastable", "relies_on_outside_help", "registered_hazard")},
            "relied_on_facilities": checks.relied_on,
            "facility_flag_details": [_flag_detail(plan, f) for f in checks.facility_flags],
            "facility_notes": checks.facility_notes,
            "resource_flags": checks.resource_flags,
            "code_checks": [{"criterion": f.criterion, "check": f.check, "message": f.message, "score": f.score, "max_score": f.max_score,
                             "min_score": f.min_score, "auto_fail": f.auto_fail, "section_ref": f.section_ref, "quote": f.quote}
                            for f in checks.findings],
            "trace": {"prompt_version": PROMPT_VERSION, "config": Path(self.cfg.get("_path", "")).name,
                      "plan_files": plan.paths, "calls": [{"judge": r.judge, **c} for r in runs for c in r.calls],
                      "log": checks.log + [l for r in runs for l in r.log]},
        }
        return Assessment(scorecard, results, checks, runs, plan, sr)


def _flag_detail(plan: Plan, f: dict) -> dict:
    from .textnorm import find_span
    sent = _best_sentence(plan, f["section_ref"], f.get("assumption"))
    blk = plan.block(f["section_ref"], "en" if "en" in plan.versions else None)
    return {"section_ref": f["section_ref"], "asset_id": f["asset_id"], "assumption": f.get("assumption"),
            "reliance": f.get("reliance"), "sentence": sent, "span": find_span(sent, blk["text"]) if (sent and blk) else None}


def _best_sentence(plan: Plan, ref: str, assumption: str | None) -> str | None:
    """The sentence in the flagged section that makes the claim (most words in common with
    the plan link's assumption) — highlighted in the reviewer view."""
    blk = plan.block(ref, "en" if "en" in plan.versions else None)
    if not blk:
        return None
    sents = sentences(blk["text"])
    if not sents:
        return None
    if not assumption:
        return None
    return max(sents, key=lambda s: _overlap(s, assumption))


def _iso(stamp: str) -> str:
    try:
        return dt.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%S%z").isoformat()
    except ValueError:
        return stamp


def untested_assumptions(plan: Plan, links: list[dict]) -> list[str]:
    """Assumptions the plan relies on with no evidence (no exercise, event or test cited
    for them). They become exercise objectives."""
    en = "en" if "en" in plan.versions else plan.primary_lang
    blocks = plan.blocks(en)
    evidence = [s for b in blocks for s in sentences(b["text"])
                if re.search(r"\b(?:exercise|tested|validated|confirmed|event of|in the [\w\s]+ event|drill)\b", s, re.I)]
    items: list[str] = []
    for b in blocks:
        if re.search(r"assumption", b["heading"], re.I):
            parts = re.split(r"\s*\([a-z]\)\s*", b["text"])
            items += [p.strip().rstrip(".;") for p in parts if len(p.split()) >= 4]
    for l in links:
        a = (l.get("assumption") or "").strip()
        if a and l.get("claim") is None and l.get("reliance") == "high" and not any(_similar(a, i) for i in items):
            items.append(a)
    out = []
    for it in items:
        if re.search(r"\b(?:tested|validated|confirmed|exercise|event of)\b", it, re.I) and not re.search(r"\buntested\b|not (?:been )?tested", it, re.I):
            continue
        nums = [n for n in re.findall(r"\d[\d,]*", it) if len(n.replace(",", "")) >= 2]
        if nums and any(all(n in s for n in nums[:1]) and _overlap(it, s) >= 2 for s in evidence):
            continue
        out.append(it)
    return out


def _words(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z]{4,}", s.lower())} - {"from", "with", "that", "this", "plan", "will", "stay", "when", "each", "every"}


def _overlap(a: str, b: str) -> int:
    return len(_words(a) & _words(b))


def _similar(a: str, b: str) -> bool:
    wa, wb = _words(a), _words(b)
    return bool(wa) and len(wa & wb) / len(wa) >= 0.5
