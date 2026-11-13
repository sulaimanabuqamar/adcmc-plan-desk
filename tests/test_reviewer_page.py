"""The reviewer page and apply_review must agree. Runs the real page headlessly when a
Chromium (via puppeteer) is available; skipped otherwise."""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from conftest import make_assessor
from fakes import oracle
from pda.report import apply_review, write_report

PUPPETEER = os.environ.get("PUPPETEER_PATH", "/opt/npm-tools/node_modules/puppeteer")
pytestmark = pytest.mark.skipif(not (shutil.which("node") and Path(PUPPETEER).exists()), reason="node/puppeteer not available")


def probe(html: Path, decisions: dict) -> dict:
    r = subprocess.run(["node", str(Path(__file__).with_name("page_probe.js")), PUPPETEER, str(html), json.dumps(decisions)],
                       capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout.strip().splitlines()[-1])


CASES = {
    "accept everything": {"reviewer": "R"},
    "raise 3.3 with a reason": {"reviewer": "R", "overrides": {"3.3": {"to": 3, "reason": "named in 3.3"}}},
    "lower 3.5 to an automatic fail": {"reviewer": "R", "overrides": {"3.5": {"to": 0, "reason": "no threshold"}}},
    "resolve the facility flag": {"reviewer": "R", "resolved": {"3.2|AST-0001": "plan corrected"}},
    "raise many to 4 and resolve": {"reviewer": "R", "resolved": {"3.2|AST-0001": "fixed"},
                                    "overrides": {k: {"to": 4, "reason": "evidenced"} for k in
                                                  ["1.3", "3.3", "3.4", "3.5", "5.2", "5.3", "5.4", "6.4", "7.4", "8.1", "8.2", "8.3", "8.4", "9.3"]}},
}


@pytest.mark.parametrize("name", list(CASES))
def test_page_and_python_agree(cfg, answers, rubric, tmp_path, name):
    c = cfg["run"]["cache_dir"]
    A = make_assessor(cfg, [oracle(answers, "j1", "A", c), oracle(answers, "j2", "B", c)])
    a = A.assess(A.adapter.find_plan("PLN-WTR-001"))
    html = write_report(tmp_path / "r.html", a.scorecard, a.plan, rubric)
    out = probe(html, CASES[name])
    assert out["errors"] == [] and out["signed"], out
    final = apply_review(a.scorecard, out["review"], rubric)
    assert final["verdict_after_review"] == out["verdict"], (name, out["verdict"], final["verdict_after_review"])
    assert final["total"] == out["total"]


def test_page_will_not_sign_without_reasons(cfg, answers, rubric, tmp_path):
    c = cfg["run"]["cache_dir"]
    A = make_assessor(cfg, [oracle(answers, "j1", "A", c), oracle(answers, "j2", "B", c)])
    a = A.assess(A.adapter.find_plan("PLN-WTR-001"))
    html = write_report(tmp_path / "r.html", a.scorecard, a.plan, rubric)
    for d in ({"reviewer": "R", "overrides": {"3.3": {"to": 3, "reason": ""}}},
              {"reviewer": "R", "resolved": {"3.2|AST-0001": ""}},
              {"reviewer": "", "overrides": {}},
              {"reviewer": "R", "verdict": "Pass", "verdictReason": ""}):
        out = probe(html, d)
        assert out["disabled"] and not out["signed"], d
