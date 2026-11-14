"""Pipeline step 4 — the judge panel.

Each judge (one model family) works in its own context, blind to the others. It receives
the criteria with their 0–4 anchors, scoring notes, code-verified facts, calibration
examples from the tuning half of the gold set, and the mapped plan sections. It returns,
per criterion: criterion_id, score, quote, section_ref and a one-line reason.

Code then checks every quote against the section it cites. A quote that is not there is
discarded and logged as fabricated — no quote, no score. Judges get one repair round for
rejected quotes (asked to copy the exact words), which is cached like every other call.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from .adapter import Plan
from .mapping import MappedBlock
from .models import CacheMiss, ModelClient, ModelError
from .rubric import Rubric
from .textnorm import quote_in_text

PROMPT_VERSION = "pda-judge-v1.3"

SYSTEM_PROMPT = """You are an independent assessor of emergency response plans for a city emergency management centre.
You score a plan against a fixed rubric. You are one judge on a panel; the other judges cannot see your answer.

How to score
- Score every criterion you are given from 0 to 4, using ONLY its anchor descriptions. Read all five anchors before choosing.
- Score what the plan text actually says. Do not give credit for what a plan "probably" means, and do not penalise style.
- A higher anchor usually requires everything in the lower anchors plus more. Score 4 only when the specific evidence the
  4-anchor asks for (an inventory link, a signed agreement, a named position, a dated past exercise or event finding, ...) is in the text.
- "Code-verified facts" were checked by software against the plan and the official records. Treat them as true.
- Calibration examples show how human assessors scored other plans. Use them to calibrate strictness, not as evidence about this plan.

Evidence rules (strict — your score is discarded if you break them)
- For every score of 1 or more, give `quote`: an exact, contiguous excerpt copied character for character from ONE section of
  the plan below (5 to 40 words). Do not paraphrase, shorten with "...", join two sentences, or fix typos.
- Give `section_ref` exactly as labelled in the plan (for example "3.1" or "B"), and it must be the section the quote comes from.
- For a score of 0 (absent), set `quote` and `section_ref` to null.
- Never quote from these instructions, the anchors, the facts or the examples — only from the plan.

Answer with JSON only, no prose, in exactly this shape:
{"scores": [{"criterion_id": "3.2", "score": 3, "quote": "...", "section_ref": "3.1", "reason": "one line"}]}"""


@dataclass
class JudgeScore:
    criterion_id: str
    score: int | None
    quote: str | None
    section_ref: str | None
    reason: str | None
    valid: bool
    status: str               # "verified" | "absent" | "fabricated" | "missing" | "invalid"
    judge: str
    raw_score: Any = None
    repaired: bool = False


@dataclass
class JudgeRun:
    judge: str
    family: str
    model: str
    scores: dict[str, JudgeScore] = field(default_factory=dict)
    calls: list[dict[str, Any]] = field(default_factory=list)
    log: list[str] = field(default_factory=list)


def _norm_ref(ref: Any) -> str | None:
    if ref is None:
        return None
    r = str(ref).strip()
    r = re.sub(r"^(?:section|annex|appendix|القسم|الملحق)\s*", "", r, flags=re.I).strip(" .:§")
    return r or None


def parse_json(text: str) -> Any:
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t, flags=re.S)
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        pass
    i, j = t.find("{"), t.rfind("}")
    if i >= 0 and j > i:
        try:
            return json.loads(t[i:j + 1])
        except json.JSONDecodeError:
            pass
    i, j = t.find("["), t.rfind("]")
    if i >= 0 and j > i:
        return {"scores": json.loads(t[i:j + 1])}
    raise ValueError("no JSON object found in model output")


def build_criteria_block(rubric: Rubric, cids: list[str], facts: dict[str, list[str]],
                         exemplars: dict[str, list[dict]], lang: str = "en") -> str:
    out = []
    for cid in cids:
        c = rubric.criteria[cid]
        lines = [f"### Criterion {cid} — {c.text_en if lang == 'en' else c.text_ar}"]
        if lang != "en":
            lines.append(f"(English: {c.text_en})")
        for lvl in ("0", "1", "2", "3", "4"):
            a = c.anchors.get(lvl, {})
            lines.append(f"  {lvl}: {a.get('en', '')}")
        note = rubric.scoring_note(cid)
        if note:
            lines.append(f"  Scoring note: {note}")
        if c.auto_fail_en:
            lines.append(f"  Automatic-fail condition: {c.auto_fail_en}" + (f" ({c.raw.get('auto_fail_note_en')})" if c.raw.get("auto_fail_note_en") else ""))
        for f in facts.get(cid, []):
            lines.append(f"  Code-verified fact: {f}")
        ex = exemplars.get(cid, [])
        if ex:
            lines.append("  Calibration examples (other plans, scored by assessors):")
            for e in ex:
                q = (e.get("quote") or "").replace("\n", " ")
                lines.append(f"    - scored {e['score']}: \"{q}\" ({e['plan_title']})" if q else f"    - scored {e['score']} ({e['plan_title']}): no supporting text")
        out.append("\n".join(lines))
    return "\n\n".join(out)


def build_plan_block(plan: Plan, blocks: list[dict[str, str]] | list[MappedBlock], all_headings: list[tuple[str, str]], lang: str) -> str:
    head = plan.versions[lang]
    meta = [f"Plan {plan.plan_id}, version {plan.version}: {head.get('title_en') if lang == 'en' else head.get('title_ar')}",
            f"Risk register entry: {head.get('risk_id')}. Approval status: {head.get('approval_status')}. "
            f"Owner field: {head.get('owner')}. Expiry field: {head.get('expiry')}. Language of this text: {lang}."]
    shown = set()
    body = []
    for b in blocks:
        ref = b.ref if isinstance(b, MappedBlock) else b["ref"]
        if ref in shown:
            continue
        shown.add(ref)
        heading = b.heading if isinstance(b, MappedBlock) else b["heading"]
        text = b.text if isinstance(b, MappedBlock) else b["text"]
        body.append(f"[{ref}] {heading}\n{text}")
    others = [f"[{r}] {h}" for r, h in all_headings if r not in shown]
    s = "\n".join(meta) + "\n\n" + "\n\n".join(body)
    if others:
        s += "\n\nOther sections of this plan (not shown; judged elsewhere): " + "; ".join(others)
    return s


class Judge:
    def __init__(self, client: ModelClient, rubric: Rubric):
        self.client = client
        self.rubric = rubric
        self.spec = client.spec

    def _ask(self, user: str, run: JudgeRun, purpose: str) -> dict[str, Any]:
        try:
            text, meta = self.client.complete(SYSTEM_PROMPT, user)
        except CacheMiss:
            raise
        except ModelError as e:
            if "environment variable" in str(e):
                raise
            run.log.append(f"model error: {str(e)[:300]} (while: {purpose[:40]})")
            run.calls.append({"purpose": purpose, "error": str(e)})
            return {}
        run.calls.append({"purpose": purpose, **meta})
        try:
            data = parse_json(text)
        except (ValueError, json.JSONDecodeError) as e:
            run.log.append(f"{purpose}: could not parse JSON ({e}); output started: {text[:120]!r}")
            return {}
        items = data.get("scores", data if isinstance(data, list) else [])
        return {str(i.get("criterion_id") or i.get("id") or i.get("criterion")): i for i in items if isinstance(i, dict)}

    def _ask_many(self, jobs: list[tuple[str, str]], run: JudgeRun) -> list[dict[str, Any]]:
        """Run independent calls concurrently (up to spec.max_workers); results keep job order."""
        workers = int(self.spec.extra.get("max_workers", 1) or 1)
        if workers <= 1 or len(jobs) <= 1:
            return [self._ask(u, run, p) for u, p in jobs]
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=workers) as ex:
            return list(ex.map(lambda j: self._ask(j[0], run, j[1]), jobs))

    def _validate(self, plan: Plan, lang: str, cid: str, item: dict | None) -> JudgeScore:
        name = self.spec.name
        if not item:
            return JudgeScore(cid, None, None, None, None, False, "missing", name)
        raw = item.get("score")
        try:
            score = int(raw)
        except (TypeError, ValueError):
            return JudgeScore(cid, None, None, None, item.get("reason"), False, "invalid", name, raw)
        if score < 0 or score > 4:
            return JudgeScore(cid, None, None, None, item.get("reason"), False, "invalid", name, raw)
        quote = item.get("quote")
        ref = _norm_ref(item.get("section_ref"))
        if score == 0:
            # Absence needs no quote. If one was given anyway it must still be real.
            if quote and ref:
                blk = plan.block(ref, lang)
                if not blk or not quote_in_text(quote, blk["text"]):
                    quote, ref = None, None
            return JudgeScore(cid, 0, quote, ref, item.get("reason"), True, "absent" if not quote else "verified", name, raw)
        blk = plan.block(ref, lang) if ref else None
        if quote and blk and quote_in_text(quote, blk["text"]):
            return JudgeScore(cid, score, quote, ref, item.get("reason"), True, "verified", name, raw)
        return JudgeScore(cid, score, quote, ref, item.get("reason"), False, "fabricated", name, raw)

    def judge(self, plan: Plan, cids_by_group: list[list[str]], blocks_by_group: list[list[Any]],
              facts: dict[str, list[str]], exemplars: dict[str, list[dict]], lang: str) -> JudgeRun:
        run = JudgeRun(self.spec.name, self.spec.family, self.spec.model)
        headings = [(b["ref"], b["heading"]) for b in plan.blocks(lang)]
        prompts = []
        for cids, blocks in zip(cids_by_group, blocks_by_group):
            user = (f"[{PROMPT_VERSION}]\n## Criteria to score ({len(cids)})\n\n" + build_criteria_block(self.rubric, cids, facts, exemplars) +
                    "\n\n## The plan\n\n" + build_plan_block(plan, blocks, headings, lang) +
                    f"\n\nReturn JSON with exactly {len(cids)} entries, one per criterion: {', '.join(cids)}.")
            prompts.append((cids, user))
        answers = self._ask_many([(u, f"score {','.join(c)}") for c, u in prompts], run)
        # Fallback: a whole-plan call that failed (overload, timeout, truncated output) is
        # retried as smaller per-domain calls, so one bad request does not lose the judge.
        quota_spent = any("per day" in str(c.get("error", "")) or "PerDay" in str(c.get("error", "")) for c in run.calls)
        if len(prompts) == 1 and not answers[0] and len(prompts[0][0]) > 8 and not quota_spent:
            cids_all, blocks_all = cids_by_group[0], blocks_by_group[0]
            doms: dict[str, list[str]] = {}
            for c in cids_all:
                doms.setdefault(c.split(".")[0], []).append(c)
            run.log.append(f"{self.spec.name}: whole-plan call failed; retrying as {len(doms)} per-domain calls")
            sub = []
            for cids in doms.values():
                user = (f"[{PROMPT_VERSION}]\n## Criteria to score ({len(cids)})\n\n" + build_criteria_block(self.rubric, cids, facts, exemplars) +
                        "\n\n## The plan\n\n" + build_plan_block(plan, blocks_all, headings, lang) +
                        f"\n\nReturn JSON with exactly {len(cids)} entries, one per criterion: {', '.join(cids)}.")
                sub.append((cids, user))
            got: dict[str, Any] = {}
            first = self._ask(sub[0][1], run, f"score {','.join(sub[0][0])}")
            if first:  # the model answers small requests: do the rest; otherwise it is down
                got.update(first)
                for items in self._ask_many([(u, f"score {','.join(c)}") for c, u in sub[1:]], run):
                    got.update(items)
            answers = [got]
        for (cids, _), items in zip(prompts, answers):
            for cid in cids:
                run.scores[cid] = self._validate(plan, lang, cid, items.get(cid))
        # Repair round: one chance to copy the exact words for any rejected or missing answer.
        bad = [cid for cids in cids_by_group for cid in cids if run.scores[cid].status in ("fabricated", "missing", "invalid")]
        quota_spent = quota_spent or any("per day" in str(c.get("error", "")) or "PerDay" in str(c.get("error", "")) for c in run.calls)
        if bad and not quota_spent:
            for cids, blocks in zip(cids_by_group, blocks_by_group):
                todo = [c for c in cids if c in bad]
                if not todo:
                    continue
                notes = []
                for c in todo:
                    js = run.scores[c]
                    if js.status == "fabricated":
                        notes.append(f"- {c}: your quote {js.quote!r} was not found word for word in section {js.section_ref!r}.")
                    else:
                        notes.append(f"- {c}: no valid answer was received.")
                user = (f"[{PROMPT_VERSION}-repair]\nSome of your answers could not be verified:\n" + "\n".join(notes) +
                        "\nScore these criteria again. Copy each quote exactly from the section you cite; if the plan has no text that supports a score of 1 or more, score 0.\n\n"
                        "## Criteria to score\n\n" + build_criteria_block(self.rubric, todo, facts, exemplars) +
                        "\n\n## The plan\n\n" + build_plan_block(plan, blocks, headings, lang) +
                        f"\n\nReturn JSON with exactly {len(todo)} entries: {', '.join(todo)}.")
                items = self._ask(user, run, f"repair {','.join(todo)}")
                for c in todo:
                    js = self._validate(plan, lang, c, items.get(c))
                    js.repaired = True
                    first = run.scores[c]
                    if first.status == "fabricated":
                        run.log.append(f"fabricated quote discarded: judge {self.spec.name}, criterion {c}, section {first.section_ref!r}: {first.quote!r}")
                    if js.valid:
                        run.scores[c] = js
                    else:
                        if js.status == "fabricated":
                            run.log.append(f"fabricated quote discarded (repair): judge {self.spec.name}, criterion {c}, section {js.section_ref!r}: {js.quote!r}")
                        run.scores[c] = js if js.status != "missing" else first
        return run
