"""Test doubles for the judge panel. They answer through the real ModelClient interface
(and therefore the real cache, parser and quote verifier). They are used only by the
automated tests; they never write to the project's cache directory."""
from __future__ import annotations

import json
import re

from pda.models import ModelSpec, ScriptedClient

_PLAN = re.compile(r"^Plan (PLN-[A-Z]+-\d{3}), version (\S+?):", re.M)
_IDS = re.compile(r"Return JSON with exactly \d+ entr(?:y|ies)(?:, one per criterion)?: ([0-9., ]+)\.")
_BLOCK = re.compile(r"^\[([0-9A-Z.]+)\] [^\n]*\n(.+?)(?=\n\n\[|\n\nOther sections|\nReturn JSON|\Z)", re.M | re.S)


def parse_prompt(user: str):
    m = _PLAN.search(user)
    ids = [x.strip() for x in _IDS.search(user).group(1).split(",")]
    blocks = {r: t.strip() for r, t in _BLOCK.findall(user.split("## The plan", 1)[1])}
    return (m.group(1), m.group(2)) if m else (None, None), ids, blocks


def spec(name, family, role="panel", granularity="domain"):
    return ModelSpec(name=name, provider="scripted", model=f"fake-{name}", family=family, role=role, granularity=granularity)


def oracle(answers: dict, name="oracle", family="A", cache_dir=None, role="panel", granularity="domain", shift=0):
    """Answers from known scores/quotes: answers[plan_id][cid] = (score, quote, ref)."""
    def respond(system, user):
        (pid, _), ids, blocks = parse_prompt(user)
        out = []
        for cid in ids:
            s, q, r = answers.get(pid, {}).get(cid, (0, None, None))
            s2 = max(0, min(4, s + shift)) if s is not None else 0
            if s2 > 0 and not q:
                # no known quote: cite the first sentence of the first section shown
                r = next(iter(blocks))
                q = " ".join(blocks[r].split()[:8])
            out.append({"criterion_id": cid, "score": s2, "quote": q if s2 else None, "section_ref": r if s2 else None, "reason": "test"})
        return json.dumps({"scores": out})
    return ScriptedClient(spec(name, family, role, granularity), respond, cache_dir)


def lenient(name="lenient", family="B", cache_dir=None, role="panel", granularity="domain"):
    """The worst-case judge: 4 for everything, with a real quote from the plan."""
    def respond(system, user):
        _, ids, blocks = parse_prompt(user)
        r = next(iter(blocks))
        q = " ".join(blocks[r].split()[:7])
        return json.dumps({"scores": [{"criterion_id": c, "score": 4, "quote": q, "section_ref": r, "reason": "lenient"} for c in ids]})
    return ScriptedClient(spec(name, family, role, granularity), respond, cache_dir)


def fabricator(name="fabricator", family="C", cache_dir=None, role="panel"):
    """Always quotes a sentence that is not in the plan (and repeats it on repair)."""
    def respond(system, user):
        _, ids, blocks = parse_prompt(user)
        r = next(iter(blocks))
        return json.dumps({"scores": [{"criterion_id": c, "score": 4, "quote": "the plant has two intakes that can each carry full load",
                                       "section_ref": r, "reason": "made up"} for c in ids]})
    return ScriptedClient(spec(name, family, role), respond, cache_dir)
