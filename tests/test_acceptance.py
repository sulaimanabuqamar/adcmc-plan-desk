"""The technical brief's acceptance tests, one by one."""
import copy
import json

import pytest

from conftest import PACK, make_assessor
from fakes import fabricator, lenient, oracle
from pda import scoring
from pda.adapter import StarterPackAdapter
from pda.models import ModelSpec, make_client
from pda.report import apply_review


# --- Verdict-rule tests (the brief's table) -------------------------------------------
@pytest.mark.parametrize("total,lowest,af,w4,flag,expected", [
    (82, 65, False, 25, False, "Pass"),
    (82, 55, False, 25, False, "Conditional"),
    (85, 70, False, 15, False, "Conditional"),
    (85, 70, False, 25, True, "Conditional"),
    (70, 45, False, 10, False, "Conditional"),
    (70, 35, False, 10, False, "Refused"),
    (90, 70, True, 30, False, "Refused"),
    (60, 50, False, 10, False, "Refused"),
])
def test_verdict_rules(rubric, total, lowest, af, w4, flag, expected):
    domains = {str(i): 90.0 for i in range(1, 11)}
    domains["1"] = float(lowest)
    assert scoring.verdict(rubric, total, domains, af, w4, flag) == expected


def test_two_domains_below_40_is_refused(rubric):
    domains = {str(i): 90.0 for i in range(1, 11)}
    domains["1"], domains["2"] = 35.0, 30.0
    assert scoring.verdict(rubric, 70, domains, False, 10, False) == "Refused"


# --- The rubric file ---------------------------------------------------------------------
def test_rubric_loads(rubric):
    assert len(rubric.domains) == 10
    assert len(rubric.criteria) == 44
    assert rubric.total_weight() == 100
    assert rubric.validate() == []
    for c in rubric.criteria.values():
        for lvl in "01234":
            assert c.anchors[lvl]["en"] and c.anchors[lvl]["ar"]
        assert c.text_en and c.text_ar


def test_changed_weight_changes_scores(tmp_path, reference):
    data = json.loads((PACK / "rubric" / "rubric_v1.0.json").read_text(encoding="utf-8"))
    data["domains"][7]["weight"] = 10   # domain 8: 8 -> 10
    data["domains"][8]["weight"] = 3    # domain 9: 5 -> 3
    from pda.rubric import Rubric
    r2 = Rubric(data)
    r1 = StarterPackAdapter(PACK).rubric()
    s = {c["id"]: c["score"] for c in reference["criteria"]}
    assert scoring.compute(r1, s).total == 71.15
    assert scoring.compute(r2, s).total != 71.15


# --- The worked example ------------------------------------------------------------------
def test_worked_example_from_reference(cfg, reference):
    A = make_assessor(cfg, [])
    plan = A.adapter.find_plan("PLN-WTR-001")
    a = A.assess(plan, reference_scores={c["id"]: c["score"] for c in reference["criteria"]})
    sc = a.scorecard
    exp = reference["expected_outputs"]
    assert sc["total"] == 71.15 == exp["total"]
    assert sc["domain_scores"]["8"] == 50.0
    assert sc["domain_scores"] == exp["domain_scores"]
    assert sc["facility_flags"] == exp["facility_flags"]
    assert sc["verdict_proposed"] == "Conditional"
    assert sc["automatic_fails"] == []
    assert sc["weight_scored_4_pct"] == exp["weight_scored_4_pct"]
    # The false intake claim is the first condition; the rest follow in the expected order.
    assert [c["text"] for c in sc["conditions"]] == [c["text"] for c in exp["conditions"]]
    assert [c["criterion"] for c in sc["conditions"]] == [c["criterion"] for c in exp["conditions"]]
    # Every expected untested assumption is listed.
    for u in exp["untested_assumptions"]:
        key = u.split()[0:3]
        assert any(all(w.lower() in x.lower() for w in key[:2]) for x in sc["untested_assumptions"]), u


def test_worked_example_through_the_panel(cfg, answers, reference):
    """Two judge families answering with the assessors' scores and quotes reproduce the
    worked example end to end through mapping, checks, quote verification and aggregation."""
    A = make_assessor(cfg, [oracle(answers, "j1", "A", cfg["run"]["cache_dir"]), oracle(answers, "j2", "B", cfg["run"]["cache_dir"], granularity="plan")])
    sc = A.assess(A.adapter.find_plan("PLN-WTR-001")).scorecard
    assert sc["total"] == 71.15 and sc["verdict_proposed"] == "Conditional"
    assert sc["facility_flags"][0]["section_ref"] == "3.2"
    assert A.adapter.validate("scorecard", sc) == []
    c32 = next(c for c in sc["criteria"] if c["id"] == "3.2")
    assert c32["score"] == 3 and c32["section_ref"] == "3.1" and c32["judge_scores"] == [3, 3]


def test_gold_totals_and_verdicts_reproduce(rubric, gold):
    for p in gold["plans"]:
        r = scoring.compute(rubric, p["scores"])
        afs = [c for c in p["scores"] if scoring.auto_fail_from_score(rubric, c, p["scores"][c], p["context"])]
        v = scoring.verdict(rubric, r.total, r.domain_scores, bool(afs), r.weight_scored_4_pct, bool(p["facility_flags"]))
        assert (r.total, v, r.domain_scores) == (p["total"], p["verdict"], p["domain_scores"]), p["plan_id"]


# --- Planted defects ----------------------------------------------------------------------
def test_every_planted_defect_even_with_lenient_judges(cfg, expected_defects):
    """Worst case: both judges give 4 to everything (with real quotes). Code alone must still
    produce every expected result."""
    A = make_assessor(cfg, [lenient("l1", "A", cfg["run"]["cache_dir"]), lenient("l2", "B", cfg["run"]["cache_dir"])])
    for d in expected_defects["defects"]:
        plan = A.adapter.load_plan_files([PACK / "defects" / f for f in d["files"]])
        sc = A.assess(plan).scorecard
        crit = {c["id"]: c for c in sc["criteria"]}
        if d["expected_result_type"] == "automatic_fail":
            assert any(x["criterion"] == d["criterion"] for x in sc["automatic_fails"]), d["id"]
            assert sc["verdict_proposed"] == "Refused", d["id"]
        elif d["expected_result_type"] == "max_score":
            assert crit[d["criterion"]]["score"] <= d["max_score"], d["id"]
        else:
            assert sc["facility_flags"] and sc["facility_flags"][0]["claim"] == d["indicative_facility_flags"][0]["claim"], d["id"]
            assert sc["verdict_proposed"] == "Conditional", d["id"]


def test_baseline_plan_has_no_false_alarms(cfg):
    A = make_assessor(cfg, [lenient("l1", "A", cfg["run"]["cache_dir"]), lenient("l2", "B", cfg["run"]["cache_dir"])])
    sc = A.assess(A.adapter.find_plan("PLN-HEAT-002")).scorecard
    assert sc["automatic_fails"] == [] and sc["facility_flags"] == []
    assert sc["verdict_proposed"] == "Pass"


# --- Quotes -------------------------------------------------------------------------------
def test_fabricated_quote_rejected_and_never_reaches_scorecard(cfg, answers):
    cache = cfg["run"]["cache_dir"]
    A = make_assessor(cfg, [oracle(answers, "j1", "A", cache), fabricator("liar", "B", cache), oracle(answers, "spare", "C", cache, role="reserve")])
    plan = A.adapter.find_plan("PLN-WTR-001")
    sc = A.assess(plan).scorecard
    # A judge whose quotes are all fabricated is not a usable second family: the reserve joins.
    assert any("joined" in n for n in sc["panel_notes"]) and sc["judges"][-1]["family"] == "C"
    log = sc["trace"]["log"]
    assert any("fabricated quote discarded" in l and "two intakes" in l for l in log)
    for c in sc["criteria"]:
        assert c["judge_scores"][1] is None                       # the liar's scores were discarded
        if c["quote"]:
            assert "two intakes" not in c["quote"]
            blk = plan.block(c["section_ref"])
            from pda.textnorm import quote_in_text
            assert quote_in_text(c["quote"], blk["text"]), c["id"]  # every quote on the card is verified


def test_arabic_quote_verification_tolerates_diacritics_and_letter_forms(adapter):
    from pda.textnorm import quote_in_text
    plan = adapter.find_plan("PLN-WTR-001")
    text = plan.block("3.1", "ar")["text"]
    assert quote_in_text("يعلن مدير المناوبة في هيئة مياه الساحل المستوى 1", text)
    assert quote_in_text("يُعلِنُ مُدِيرُ المناوبة في هيئة مياه الساحل المستوى ١", text)   # diacritics + Arabic-Indic digit
    assert quote_in_text("يعلن مدير المناوبه في هيئه مياه الساحل المستوى 1", text)        # ة -> ه
    assert not quote_in_text("يعلن مدير المحطة المستوى 1", text)


# --- Panel ---------------------------------------------------------------------------------
def test_panel_uses_two_families_and_drafting_family_never_judges(cfg, answers):
    cache = cfg["run"]["cache_dir"]
    A = make_assessor(cfg, [oracle(answers, "claude", "A", cache), oracle(answers, "gemini", "B", cache),
                            oracle(answers, "local", "C", cache, role="reserve")])
    plan = A.adapter.find_plan("PLN-HLT-004")          # drafted_by_model = family-A
    assert plan.get("drafted_by_model") == "family-A"
    sc = A.assess(plan).scorecard
    fams = [j["family"] for j in sc["judges"]]
    assert "A" not in fams and len(set(fams)) >= 2
    assert any("barred" in n for n in sc["panel_notes"])
    sc2 = A.assess(A.adapter.find_plan("PLN-WTR-001")).scorecard   # no drafting family: core panel only
    assert [j["family"] for j in sc2["judges"]] == ["A", "B"]


def test_model_added_by_configuration_only(tmp_path):
    spec = ModelSpec.from_dict({"name": "groq-llama", "provider": "openai_compat", "model": "llama-3.3-70b-versatile",
                                "family": "D", "base_url": "https://api.groq.com/openai/v1", "api_key_env": "GROQ_API_KEY"})
    c = make_client(spec, tmp_path)
    assert c.spec.family == "D" and type(c).__name__ == "OpenAICompatClient"


# --- Cache ---------------------------------------------------------------------------------
def test_rerun_with_cache_is_identical(cfg, answers):
    cache = cfg["run"]["cache_dir"]
    A = make_assessor(cfg, [oracle(answers, "j1", "A", cache), oracle(answers, "j2", "B", cache)])
    plan = A.adapter.find_plan("PLN-WTR-001")
    first = A.assess(plan).scorecard
    # Second run: replay clients that cannot call anything — every answer must come from the cache.
    replay = [make_client(ModelSpec("j1", "replay", "fake-j1", "A"), cache, offline=True),
              make_client(ModelSpec("j2", "replay", "fake-j2", "B"), cache, offline=True)]
    B = make_assessor(cfg, replay)
    second = B.assess(plan).scorecard
    # Identical scorecard: every field, the trace included, except the per-call "cached" marker.
    def strip(s):
        s = json.loads(json.dumps(s))
        for c in s["trace"]["calls"]:
            c.pop("cached", None)
        return s
    assert json.dumps(strip(first), sort_keys=True) == json.dumps(strip(second), sort_keys=True)
    assert all(c["cached"] for c in second["trace"]["calls"])


# --- Reviewer -------------------------------------------------------------------------------
def test_overrides_need_reasons_and_are_logged(cfg, answers, rubric, tmp_path):
    cache = cfg["run"]["cache_dir"]
    A = make_assessor(cfg, [oracle(answers, "j1", "A", cache), oracle(answers, "j2", "B", cache)])
    sc = A.assess(A.adapter.find_plan("PLN-WTR-001")).scorecard
    ids = {k: sc[k] for k in ("plan_id", "plan_version", "run_id")}
    with pytest.raises(ValueError):
        apply_review(sc, {**ids, "reviewer": "Assessor 1", "overrides": [{"criterion": "3.3", "to": 3, "reason": "  "}]}, rubric)
    with pytest.raises(ValueError):
        apply_review(sc, {**ids, "reviewer": "Assessor 1", "overrides": [{"criterion": "3.3", "to": 3, "reason": None}]}, rubric)
    with pytest.raises(ValueError):
        apply_review(sc, {**ids, "reviewer": "  ", "overrides": []}, rubric)
    with pytest.raises(ValueError):   # a review for another plan or run
        apply_review(sc, {"plan_id": "PLN-OTHER-999", "plan_version": "1", "run_id": "x", "reviewer": "A", "overrides": []}, rubric)
    with pytest.raises(ValueError):   # resolving a facility flag needs a reason
        apply_review(sc, {**ids, "reviewer": "A", "overrides": [], "resolved_facility_flags": [{"flag": "3.2|AST-0001", "reason": ""}]}, rubric)
    final = apply_review(sc, {**ids, "reviewer": "Assessor 1", "verdict_final": "Conditional",
                              "overrides": [{"criterion": "3.3", "to": 3, "reason": "Levels 2 and 3 are declared by the Incident Commander per 3.3"}]}, rubric)
    assert final["review"]["reviewer"] == "Assessor 1"
    assert final["review"]["overrides"][0]["reason"].startswith("Levels 2")
    assert final["review"]["overrides"][0]["from"] == 2 and final["review"]["overrides"][0]["to"] == 3
    assert final["total"] > sc["total"]
    assert A.adapter.validate("scorecard", final) == []
    from pda.calibrate import append_overrides
    assert append_overrides(final, tmp_path / "o.jsonl") == 1


def test_verdict_cannot_be_signed_against_the_rules_without_reason(cfg, answers, rubric):
    cache = cfg["run"]["cache_dir"]
    A = make_assessor(cfg, [oracle(answers, "j1", "A", cache), oracle(answers, "j2", "B", cache)])
    sc = A.assess(A.adapter.find_plan("PLN-WTR-001")).scorecard
    ids = {k: sc[k] for k in ("plan_id", "plan_version", "run_id")}
    with pytest.raises(ValueError):
        apply_review(sc, {**ids, "reviewer": "Assessor 1", "verdict_final": "Pass", "overrides": []}, rubric)
    with pytest.raises(ValueError):
        apply_review(sc, {**ids, "reviewer": "Assessor 1", "verdict_final": "Pass", "verdict_reason": None, "overrides": []}, rubric)
    # A flag resolved with a reason lifts the cap; a dismissed found fail needs a reason too.
    final = apply_review(sc, {**ids, "reviewer": "A", "overrides": [],
                              "resolved_facility_flags": [{"flag": "3.2|AST-0001", "reason": "Plan corrected to one intake in v1.0"}]}, rubric)
    assert final["review"]["resolved_facility_flags"][0]["reason"].startswith("Plan corrected")
    assert not any(c["criterion"] is None for c in final["conditions"])


# --- Schemas and adapters --------------------------------------------------------------------
def test_every_starter_pack_record_validates(adapter):
    import glob
    for f in glob.glob(str(PACK / "plans" / "*.json")) + glob.glob(str(PACK / "gold" / "plans" / "*.json")) + glob.glob(str(PACK / "defects" / "PLN-*.json")):
        assert adapter.validate("plan", json.loads(open(f, encoding="utf-8").read())) == [], f
    for l in adapter.plan_links():
        assert adapter.validate("plan_link", l) == []
    for r in adapter.inventory():
        assert adapter.validate("inventory", r) == []


def test_hidden_style_folder_loads_unchanged(cfg, tmp_path, answers):
    """A new folder of plans in the same formats (as the hidden test set will be) loads with no
    code change, plan links included."""
    import shutil
    hidden = tmp_path / "hidden"
    hidden.mkdir()
    for f in ("PLN-FLD-003.en.json", "PLN-FLD-003.ar.json"):
        shutil.copy(PACK / "plans" / f, hidden / f)
    links = [l for l in json.loads((PACK / "plan_links" / "plan_links.json").read_text(encoding="utf-8")) if l["plan_id"] == "PLN-FLD-003"]
    (hidden / "plan_links.json").write_text(json.dumps(links), encoding="utf-8")
    A = make_assessor(cfg, [lenient("l1", "A", cfg["run"]["cache_dir"]), lenient("l2", "B", cfg["run"]["cache_dir"])])
    plans = A.adapter.discover_plans(hidden)
    assert len(plans) == 1 and set(plans[0].versions) == {"en", "ar"}
    sc = A.assess(plans[0]).scorecard
    assert A.adapter.validate("scorecard", sc) == []


def test_second_plan_set_loads_through_the_adapter(adapter):
    plans = adapter.discover_plans(PACK / "gold" / "plans")
    assert len(plans) == 12


# --- Stretch goal 1: Arabic plans -------------------------------------------------------------
def test_arabic_plan_judged_and_arabic_quotes_verified(cfg):
    """The panel judges the Arabic version; quotes copied with added diacritics still verify,
    and an English quote cited against Arabic text is rejected."""
    import json as _json
    from pda.models import ScriptedClient
    from fakes import parse_prompt, spec

    def arabic_judge(system, user):
        _, ids, blocks = parse_prompt(user)
        ref = next(iter(blocks))
        words = blocks[ref].split()[:6]
        quote = " ".join(words).replace("ا", "اَ", 1)       # add a diacritic the plan does not have
        return _json.dumps({"scores": [{"criterion_id": c, "score": 3, "quote": quote, "section_ref": ref, "reason": "ar"} for c in ids]})

    def english_judge(system, user):
        _, ids, blocks = parse_prompt(user)
        ref = next(iter(blocks))
        return _json.dumps({"scores": [{"criterion_id": c, "score": 3, "quote": "This plan sets out how Madinat Al Sahil keeps drinking water",
                                        "section_ref": ref, "reason": "en"} for c in ids]})

    cache = cfg["run"]["cache_dir"]
    cfg["run"]["allow_partial_panel"] = True   # the English judge is meant to fail here
    A = make_assessor(cfg, [ScriptedClient(spec("ar1", "A"), arabic_judge, cache), ScriptedClient(spec("en1", "B"), english_judge, cache)])
    sc = A.assess(A.adapter.find_plan("PLN-WTR-001"), lang="ar").scorecard
    assert sc["plan_language_judged"] == "ar"
    judged = [c for c in sc["criteria"] if c["source"] != "code"]
    assert all(c["judge_scores"][0] == 3 for c in judged)      # Arabic quotes verified
    assert all(c["judge_scores"][1] is None for c in judged)   # English quote against Arabic text rejected
    assert A.adapter.validate("scorecard", sc) == []


def test_resource_arithmetic_flags_the_tanker_claim(cfg, answers):
    """Code adds up the inventory records a claim cites: WTR-001 claims 42,000 m3/day from
    RES-0417..0420, which total 31,500 m3/day. No other starter-pack plan raises a flag."""
    A = make_assessor(cfg, [oracle(answers, "j1", "A", cfg["run"]["cache_dir"]), oracle(answers, "j2", "B", cfg["run"]["cache_dir"])])
    sc = A.assess(A.adapter.find_plan("PLN-WTR-001")).scorecard
    rf = sc["resource_flags"]
    assert len(rf) == 1 and rf[0]["claimed"] == 42000 and rf[0]["records_total"] == 31500 and rf[0]["section_ref"] == "B"
    assert sc["total"] == 71.15                      # a resource flag informs; it never changes a score
    from pda.checks import run_checks
    for folder in ("plans", "gold/plans", "defects"):
        for plan in A.adapter.discover_plans(PACK / folder):
            rep = run_checks(plan, A.adapter.links_for(plan), A.adapter.inventory(), A.registry)
            assert (len(rep.resource_flags) == 1) == (plan.plan_id == "PLN-WTR-001"), plan.plan_id


def test_failed_judge_stops_the_run_instead_of_single_family_scoring(cfg, answers):
    """A judge that cannot answer (quota, server down, wrong model id) must not leave a
    one-family scorecard: a reserve takes its place, or the run stops."""
    from pda.models import ModelError, ModelSpec, ScriptedClient

    def broken(system, user):
        raise ModelError("HTTP 401 from test: invalid key")
    cache = cfg["run"]["cache_dir"]
    dead = ScriptedClient(ModelSpec("dead", "scripted", "fake-dead", "B"), broken, cache)
    A = make_assessor(cfg, [oracle(answers, "j1", "A", cache), dead])
    with pytest.raises(ModelError):
        A.assess(A.adapter.find_plan("PLN-WTR-001"))
    B = make_assessor(cfg, [oracle(answers, "j1", "A", cache), dead, oracle(answers, "spare", "C", cache, role="reserve")])
    sc = B.assess(B.adapter.find_plan("PLN-WTR-001")).scorecard
    assert any("joined because a panel judge gave too few usable answers" in n for n in sc["panel_notes"])
    assert sc["total"] == 71.15


def test_hidden_set_through_the_cli_with_its_own_links_and_records(cfg, tmp_path, monkeypatch, capsys):
    """A plan the system has never seen (new ID), with its plan links, an inventory record
    and a facility record shipped alongside it, assessed through the command line."""
    import pda.cli as cli
    hidden = tmp_path / "hidden"
    hidden.mkdir()
    for lang in ("en", "ar"):
        rec = json.loads((PACK / "plans" / f"PLN-FLD-003.{lang}.json").read_text(encoding="utf-8"))
        rec["plan_id"], rec["version"] = "PLN-TST-901", "1.0"
        for a in rec["annexes"]:
            if a["annex_ref"] == "B":
                a["text"] += " Sandbag stock: 5,000 bags (inventory record RES-9001)."
            if a["annex_ref"] == "C":
                a["text"] += " AST-0099 Coastal Pumping Shed: drainage."
        (hidden / f"PLN-TST-901.{lang}.json").write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
    links = [{"plan_id": "PLN-TST-901", "plan_version": "1.0", "section_ref": "1.2", "asset_id": "AST-0001", "assumption": "Seven RO trains run",
              "claim": {"field": "sub_asset:SA-RO.units", "value": 7}, "reliance": "high"},
             {"plan_id": "PLN-TST-901", "plan_version": "1.0", "section_ref": "1.2", "asset_id": "AST-0099", "assumption": "Shed pumps drain the coast road",
              "claim": None, "reliance": "medium"}]
    (hidden / "links.json").write_text(json.dumps(links), encoding="utf-8")
    (hidden / "inventory_extra.json").write_text(json.dumps([{"resource_id": "RES-9001", "owner": "Municipality", "type": "Sandbags", "quantity": 5000,
                                                              "unit": "bag", "location": "Depot", "readiness": "ready", "last_verified": "2026-10-01"}]), encoding="utf-8")
    (hidden / "facilities_extra.json").write_text(json.dumps([{"asset_id": "AST-0099", "name_en": "Coastal Pumping Shed", "name_ar": "مضخات الساحل", "category": 3,
                                                               "status": "operating"}]), encoding="utf-8")
    c = cfg["run"]["cache_dir"]
    A = make_assessor(cfg, [lenient("l1", "A", c), lenient("l2", "B", c)])
    monkeypatch.setattr(cli, "Assessor", lambda cfg, offline=False, clients=None: A)
    monkeypatch.setattr(cli, "load_config", lambda path=None: cfg)
    assert cli.main(["assess", str(hidden)]) == 0
    sc = json.loads((tmp_path / "runs" / "PLN-TST-901_1.0.scorecard.json").read_text(encoding="utf-8"))
    assert sc["facility_flags"] == [{"section_ref": "1.2", "asset_id": "AST-0001", "claim": {"field": "sub_asset:SA-RO.units", "value": 7}, "record_value": 5}]
    assert "5.1" not in [a["criterion"] for a in sc["automatic_fails"]]          # RES-9001 came with the hidden set
    assert any(f["asset_id"] == "AST-0099" and f["known"] for f in sc["relied_on_facilities"])
    assert sc["verdict_proposed"] == "Conditional"                             # capped by the facility flag
    assert (tmp_path / "runs" / "PLN-TST-901_1.0.report.html").exists()


def test_calibration_report_has_kappa_confusion_and_false_pass_rate(cfg, answers):
    """Calibration on the held-out half with imperfect judges (one scores a level high)."""
    from pda.calibrate import metrics, to_markdown
    from pda.cli import _gold_pairs
    c = cfg["run"]["cache_dir"]
    A = make_assessor(cfg, [oracle(answers, "j1", "A", c), oracle(answers, "j2", "B", c, shift=1), oracle(answers, "j3", "C", c, role="reserve")])
    m = metrics(_gold_pairs(A, cfg["calibration"]["test"], save=False), A.rubric.criterion_ids())
    assert m["n_plans"] == 6 and set(cfg["calibration"]["test"]).isdisjoint(cfg["calibration"]["tune"])
    assert len(m["per_criterion"]) == 44 and all({"qwk", "exact", "within_one"} <= set(v) for v in m["per_criterion"].values())
    assert sum(sum(r.values()) for r in m["verdict_confusion"].values()) == 6
    assert 0 <= m["false_pass_rate"] <= 1 and m["pooled"]["qwk"] is not None
    md = to_markdown({"test": m}, "Calibration")
    assert "False-pass rate" in md and "confusion matrix" in md
    # Calibration examples shown to judges never come from the held-out half.
    titles = {p["title_en"] for p in json.loads((PACK / "gold" / "gold_scores.json").read_text(encoding="utf-8"))["plans"]
              if p["plan_id"] in cfg["calibration"]["test"]}
    assert not any(e["plan_title"] in titles for ex in A.exemplars().values() for e in ex)


def test_highlight_spans_survive_normalisation(adapter):
    from pda.textnorm import find_span
    plan = adapter.find_plan("PLN-WTR-001")
    ar = plan.block("3.1", "ar")["text"]
    span = find_span("يُعلِنُ مُدِيرُ المناوبة في هيئة مياه الساحل المستوى ١", ar)
    assert span and ar[span[0]:span[1]].startswith("يعلن مدير المناوبة")
    en = plan.block("1.4", "en")["text"]
    span = find_span("Treated-water storage of 450,000 m3, equal to 24 hours of demand", en)
    assert span and en[span[0]:span[1]].endswith("24 hours of demand")


def test_failed_whole_plan_call_falls_back_to_per_domain_calls(cfg, answers):
    """A plan-granularity judge whose single big call fails (overload, timeout, truncated
    output) is retried as per-domain calls, so the plan is still judged by two families."""
    from pda.models import ModelError
    good = oracle(answers, "jfb", "B", cfg["run"]["cache_dir"], granularity="plan")
    inner = good.responder

    def flaky(system, user):
        import re
        n = int(re.search(r"Criteria to score \((\d+)\)", user).group(1))
        if n > 8:
            calls.append(n)
            raise ModelError("HTTP 400 from test: output too long")
        return inner(system, user)
    calls: list[int] = []
    good.responder = flaky
    A = make_assessor(cfg, [oracle(answers, "j1", "A", cfg["run"]["cache_dir"]), good])
    sc = A.assess(A.adapter.find_plan("PLN-WTR-001")).scorecard
    assert sc["total"] == 71.15 and sc["verdict_proposed"] == "Conditional"
    assert calls, "the whole-plan call was never attempted"


def test_spent_daily_quota_fails_fast_without_fallback(cfg, answers):
    """A free-tier daily quota (HTTP 429, requests per day) is not retried for minutes and
    does not trigger the per-domain fallback, which would only spend more of the quota."""
    from pda.models import ModelError, ModelSpec, ScriptedClient
    calls: list[int] = []

    def spent(system, user):
        calls.append(1)
        raise ModelError("HTTP 429 from test: Generate content requests per day limit exceeded on Free Tier")
    cache = cfg["run"]["cache_dir"]
    dead = ScriptedClient(ModelSpec("quota", "scripted", "fake-quota", "B", granularity="plan"), spent, cache)
    A = make_assessor(cfg, [oracle(answers, "j1", "A", cache), dead])
    with pytest.raises(ModelError, match="per day"):
        A.assess(A.adapter.find_plan("PLN-WTR-001"))
    assert len(calls) == 1
