import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from pda.adapter import StarterPackAdapter  # noqa: E402
from pda.pipeline import Assessor, load_config  # noqa: E402

PACK = ROOT / "data" / "starter_pack"


@pytest.fixture(scope="session")
def adapter():
    return StarterPackAdapter(PACK)


@pytest.fixture(scope="session")
def rubric(adapter):
    return adapter.rubric()


@pytest.fixture(scope="session")
def reference():
    return json.loads((PACK / "reference" / "PLN-WTR-001_reference_scores.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="session")
def gold():
    return json.loads((PACK / "gold" / "gold_scores.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="session")
def expected_defects():
    return json.loads((PACK / "defects" / "expected_results.json").read_text(encoding="utf-8"))


@pytest.fixture
def cfg(tmp_path):
    c = load_config()
    c["run"]["cache_dir"] = str(tmp_path / "cache")
    c["run"]["output_dir"] = str(tmp_path / "runs")
    return c


@pytest.fixture(scope="session")
def answers(reference, gold):
    """Known scores and quotes per plan: the oracle judges answer from these."""
    a = {"PLN-WTR-001": {c["id"]: (c["score"], c.get("quote"), c.get("section_ref")) for c in reference["criteria"]}}
    for p in gold["plans"]:
        q = {c["id"]: c for c in p.get("criteria", [])}
        a[p["plan_id"]] = {cid: (s, q.get(cid, {}).get("quote"), q.get(cid, {}).get("section_ref")) for cid, s in p["scores"].items()}
    return a


def make_assessor(cfg, clients):
    return Assessor(cfg, clients=clients)
