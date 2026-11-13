"""Robustness of the code checks for hidden plans: a GOOD plan (PLN-HEAT-002, scored Pass
by the sponsor) reworded in ways a different author might write it must not trip a
code-found automatic fail — an automatic fail forces Refused. Real defects written
differently must still be caught. Judges here are lenient (4 everywhere), so any
automatic fail comes from code alone."""
import copy

import pytest

from conftest import make_assessor
from fakes import lenient
from pda.adapter import Plan


@pytest.fixture
def A(cfg):
    c = cfg["run"]["cache_dir"]
    return make_assessor(cfg, [lenient("l1", "A", c), lenient("l2", "B", c), lenient("l3", "C", c, role="reserve")])


def variant(A, edit, langs=("en",)):
    base = A.adapter.find_plan("PLN-HEAT-002")
    p = Plan(base.plan_id, base.version)
    for l in langs:
        p.versions[l] = copy.deepcopy(base.versions[l])
    edit(p)
    return p


def sec(p, ref, lang="en"):
    for s in p.versions[lang]["sections"] + p.versions[lang]["annexes"]:
        if s.get("section_ref", s.get("annex_ref")) == ref:
            return s


def rep(p, ref, old, new, lang="en"):
    s = sec(p, ref, lang)
    assert old in s["text"], (ref, old)
    s["text"] = s["text"].replace(old, new)


def afs(A, p):
    sc = A.assess(p).scorecard
    assert A.adapter.validate("scorecard", sc) == []
    return [a["criterion"] for a in sc["automatic_fails"]], sc


GOOD_VARIANTS = {
    "triggers with 'where'": lambda p: rep(p, "3.1", " when ", " where "),
    "triggers with 'at a forecast of'": lambda p: rep(p, "3.1", "when the city meteorological service forecasts a maximum temperature of 46 °C or more",
                                                      "at a forecast maximum of 46 °C or more"),
    "declarers in lower case": lambda p: rep(p, "3.1", "declared by the Emergency Management Office Duty Officer",
                                             "declared by the duty officer of the Emergency Management Office"),
    "declared jointly by": lambda p: rep(p, "3.1", "is declared by the", "is declared jointly by the"),
    "inventory 'X and Y' (not a range)": lambda p: rep(p, "B", "(RES-0421)", "(RES-0421 and RES-0425)"),
    "pre-impact actions by organisations, no lead times": lambda p: rep(
        p, "3.3", sec(p, "3.3")["text"],
        "Pre-impact actions are tied to the forecast. On the first forecast of 46 °C or more, the Emergency Management Office briefs all entities "
        "and the Health Authority checks the register of residents aged over 65 who live alone. The Municipality prepares the 12 cooling centres "
        "and the Electricity Company postpones planned maintenance."),
    "mutual-aid agreement in the next sentence": lambda p: rep(
        p, "6.2", "and surge nursing staff from neighbouring health authorities under mutual-aid agreement MAA-HLT-2024-01, valid until 30 June 2027.",
        "and surge nursing staff from neighbouring health authorities. The nursing staff come under agreement MAA-HLT-2024-01, valid until 30 June 2027."),
    "hazard statement without the word heat": lambda p: rep(p, "1.2", "Hazard: extreme heat, alone or with high humidity.",
                                                            "Hazard: a prolonged hot spell of 48 degrees that pushes electricity demand on the grid to its limit."),
    "facilities named loosely in Annex C": lambda p: rep(p, "C", "AST-0002 Substation A and AST-0003 Substation B", "Substations A and B"),
    "review triggers phrased differently": lambda p: rep(p, "8.1", "It is reviewed earlier after", "Review triggers: it is also reviewed after"),
    "no annexes": lambda p: p.versions["en"].__setitem__("annexes", []),
}


@pytest.mark.parametrize("name", list(GOOD_VARIANTS))
def test_good_plan_variants_do_not_trip_code_fails(A, name):
    found, sc = afs(A, variant(A, GOOD_VARIANTS[name]))
    code_found = [a["criterion"] for a in sc["automatic_fails"] if a.get("source") == "found"]
    assert code_found == [], (name, code_found)


def test_explicitly_missing_mutual_aid_agreement_is_caught(A):
    p = variant(A, lambda p: rep(p, "6.2", "under mutual-aid agreement MAA-HLT-2024-01, valid until 30 June 2027.",
                                 "on request; mutual aid will be requested, but no mutual-aid agreement is in place yet."))
    found, _ = afs(A, p)
    assert "9.2" in found


@pytest.mark.parametrize("pid", ["PLN-HEAT-002", "PLN-WTR-001", "PLN-FLD-003", "PLN-HLT-004", "PLN-PWR-005"])
def test_arabic_only_plans_are_not_penalised_by_english_patterns(A, pid):
    base = A.adapter.find_plan(pid)
    p = Plan(base.plan_id, base.version)
    p.versions["ar"] = copy.deepcopy(base.versions["ar"])
    sc = A.assess(p).scorecard
    caps = [c for c in sc["code_checks"] if c["max_score"] is not None and c["criterion"] != "10.4"]
    assert caps == [], caps
    assert [a for a in sc["automatic_fails"] if a.get("source") == "found"] == []


def test_null_claim_value_is_a_note_not_a_flag(A):
    orig = A.adapter.links_for
    A.adapter.links_for = lambda plan: orig(plan) + [{"plan_id": "PLN-HEAT-002", "plan_version": "1.2", "section_ref": "3.5", "asset_id": "AST-0001",
                                                      "assumption": "x", "claim": {"field": "sub_asset:SA-RO.units", "value": None}, "reliance": "high"}]
    try:
        sc = A.assess(A.adapter.find_plan("PLN-HEAT-002")).scorecard
    finally:
        A.adapter.links_for = orig
    assert sc["facility_flags"] == [] and sc["facility_notes"]


def test_odd_fields_do_not_crash(A):
    def edit(p):
        p.versions["en"]["owner"] = None
        p.versions["en"]["expiry"] = None
        p.versions["en"]["risk_id"] = None
        p.versions["en"]["drafted_by_model"] = "Family C"
    sc = A.assess(variant(A, edit)).scorecard
    # The text still names the owner and the expiry date, so neither is a found failure.
    assert not {"10.1", "10.2"} & {a["criterion"] for a in sc["automatic_fails"] if a.get("source") == "found"}
    assert "C" not in [j["family"] for j in sc["judges"]]


MORE_GOOD = {
    "trigger in its own sentence": lambda p: rep(
        p, "3.1", sec(p, "3.1")["text"],
        "This plan has three activation levels. Level 1 (Heat Alert) is declared by the Emergency Management Office Duty Officer. "
        "Level 2 (Heat Emergency) is declared by the Emergency Operations Centre Manager. Level 3 (Severe Heat Emergency) is declared by the "
        "Director General of the Emergency Management Office. Triggers: Level 1 at a forecast maximum of 46 °C or more; Level 2 at a forecast "
        "maximum of 48 °C or more; Level 3 at a forecast maximum of 50 °C or more."),
    "declaring authority as 'rests with'": lambda p: rep(
        p, "3.1", sec(p, "3.1")["text"],
        "This plan has three activation levels. Level 1 (Heat Alert) is declared when the city meteorological service forecasts a maximum "
        "temperature of 46 °C or more for 2 or more consecutive days. Level 2 is declared when the forecast maximum reaches 48 °C or more. "
        "Level 3 is declared when the forecast maximum reaches 50 °C or more. The decision to declare each level rests with the Emergency "
        "Management Office Duty Officer (Level 1), the Emergency Operations Centre Manager (Level 2) and the Director General (Level 3)."),
    "agreement 'does not lapse'": lambda p: rep(p, "6.2", "valid until 30 June 2027.", "which does not lapse before 30 June 2027."),
    "mutual aid with a cost note": lambda p: rep(p, "6.2", "valid until 30 June 2027.", "valid until 30 June 2027, with no separate cost-recovery arrangement."),
    "mutual-aid agreement listed in Annex B": lambda p: (
        rep(p, "6.2", "and surge nursing staff from neighbouring health authorities under mutual-aid agreement MAA-HLT-2024-01, valid until 30 June 2027.",
            "and surge nursing staff from neighbouring health authorities (Annex B)."),
        rep(p, "B", "Cooling centres:", "Surge nursing staff: 40 nurses under MAA-HLT-2024-01. Cooling centres:")),
    "a 'preparedness' heading elsewhere": lambda p: (sec(p, "3.3").__setitem__("heading", "Before the heat arrives"),
                                                     sec(p, "8.3").__setitem__("heading", "Training, exercises and preparedness")),
}


@pytest.mark.parametrize("name", list(MORE_GOOD))
def test_more_good_variants(A, name):
    _, sc = afs(A, variant(A, MORE_GOOD[name]))
    assert [a["criterion"] for a in sc["automatic_fails"] if a.get("source") == "found"] == [], name


@pytest.mark.parametrize("stmt", ["Hazard: a sudden surge of patients after a major fire, an industrial accident or an aircraft crash.",
                                  "Hazard: a mass-casualty incident such as a building collapse or a port explosion."])
def test_consequence_plan_hazard_statements_are_not_a_scenario_fail(A, stmt):
    base = A.adapter.find_plan("PLN-HLT-004")
    p = Plan(base.plan_id, base.version)
    p.versions["en"] = copy.deepcopy(base.versions["en"])
    s = sec(p, "1.2")
    s["text"] = __import__("re").sub(r"Hazard:[^.]*\.", stmt, s["text"], count=1)
    sc = A.assess(p).scorecard
    assert "2.1" not in [a["criterion"] for a in sc["automatic_fails"] if a.get("source") == "found"]


@pytest.mark.parametrize("stmt", ["Hazard: failure of the desalination plant intake and loss of drinking water supply.",
                                  "Hazard: a city-wide blackout after a substation failure."])
def test_heat_plan_describing_another_scenario_is_caught(A, stmt):
    p = variant(A, lambda p: rep(p, "1.2", "Hazard: extreme heat, alone or with high humidity.", stmt))
    found, _ = afs(A, p)
    assert "2.1" in found
