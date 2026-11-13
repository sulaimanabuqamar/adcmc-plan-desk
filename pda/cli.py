"""Command line.

  python -m pda demo                 the worked example end to end (WTR-001), report + scorecard
  python -m pda assess <files|folder> [--lang ar]   assess any plan(s) in the standard format
  python -m pda tune                 choose the tie-break rule on the tuning half of the gold set
  python -m pda calibrate            gold set: tune/test split, kappa, confusion matrix, false passes
  python -m pda defects              every planted defect against its expected result
  python -m pda review <scorecard.json> <review.json>   apply a signed review, recompute, log overrides
  python -m pda check-keys           test the model connections with one tiny call each
  python -m pda all                  demo + defects + calibrate + summary (what the README runs)

Add --offline to any command to run from the call cache only (no network, no keys).
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

from .adapter import StarterPackAdapter
from .calibrate import append_overrides, metrics, to_markdown
from .pipeline import ROOT, Assessor, load_config, resolve
from .report import apply_review, write_report


def _out(cfg) -> Path:
    p = resolve(cfg.get("run", {}).get("output_dir", "runs"))
    p.mkdir(parents=True, exist_ok=True)
    return p


def _save(assessor: Assessor, a, out: Path, stem: str | None = None) -> tuple[Path, Path]:
    stem = stem or f"{a.scorecard['plan_id']}_{a.scorecard['plan_version']}"
    out.mkdir(parents=True, exist_ok=True)
    problems = assessor.adapter.validate("scorecard", a.scorecard)
    if problems:
        raise SystemExit(f"scorecard does not validate against the schema: {problems[:3]}")
    js = out / f"{stem}.scorecard.json"
    js.write_text(json.dumps(a.scorecard, ensure_ascii=False, indent=1), encoding="utf-8")
    html = write_report(out / f"{stem}.report.html", a.scorecard, a.plan, assessor.rubric)
    return js, html


def _summary_line(sc) -> str:
    af = ", ".join(x["criterion"] for x in sc["automatic_fails"]) or "none"
    ff = "; ".join(f"§{f['section_ref']} {f['claim']['field']}={f['claim']['value']} (record {f['record_value']})" for f in sc["facility_flags"]) or "none"
    rf = "; ".join(f"§{r['section_ref']} claims {r['claimed']:,.0f} {r['unit']}, records total {r['records_total']:,.0f}" for r in sc.get("resource_flags", []))
    return (f"{sc['plan_id']} v{sc['plan_version']}: total {sc['total']}, verdict proposed {sc['verdict_proposed']}; automatic fails: {af}; facility flags: {ff}"
            + (f"; resource arithmetic: {rf}" if rf else ""))


def cmd_demo(args, cfg) -> int:
    A = Assessor(cfg, offline=args.offline)
    plan = A.adapter.find_plan("PLN-WTR-001")
    print("Worked example — PLN-WTR-001, the desalination plant failure plan")
    ref = json.loads((A.adapter.root / "reference" / "PLN-WTR-001_reference_scores.json").read_text(encoding="utf-8"))
    r = A.assess(plan, reference_scores={c["id"]: c["score"] for c in ref["criteria"]})
    print(f"  from the assessors' reference scores: total {r.scorecard['total']}, domain 8 = {r.scorecard['domain_scores']['8']}, "
          f"verdict {r.scorecard['verdict_proposed']}, facility flag on §{r.scorecard['facility_flags'][0]['section_ref']}")
    t = time.time()
    a = A.assess(plan, lang=args.lang)
    js, html = _save(A, a, _out(cfg), "PLN-WTR-001_demo" + ("_ar" if args.lang == "ar" else ""))
    print("  from the judge panel:", _summary_line(a.scorecard))
    fab = [l for l in a.scorecard["trace"]["log"] if "fabricated" in l]
    print(f"  {len(a.scorecard['trace']['calls'])} model calls ({sum(1 for c in a.scorecard['trace']['calls'] if c.get('cached'))} from cache), "
          f"{len(fab)} fabricated quote(s) discarded, {time.time() - t:.0f}s")
    print(f"  scorecard: {js}\n  reviewer view: {html}")
    return 0


def cmd_city(args, cfg) -> int:
    """The other four city plans (two of them drafted by a model family: that family steps aside)."""
    A = Assessor(cfg, offline=args.offline)
    print("City plans:")
    for pid in ("PLN-HEAT-002", "PLN-FLD-003", "PLN-HLT-004", "PLN-PWR-005"):
        a = A.assess(A.adapter.find_plan(pid))
        _save(A, a, _out(cfg) / "city")
        print("  " + _summary_line(a.scorecard))
        for n in a.scorecard.get("panel_notes", []):
            print("     · " + n)
    return 0


def cmd_assess(args, cfg) -> int:
    A = Assessor(cfg, offline=args.offline)
    plans, singles = [], []
    for p in args.paths:
        pp = Path(p)
        if pp.is_dir():
            plans += A.adapter.discover_plans(pp, recursive=True)
        else:
            rec = json.loads(pp.read_text(encoding="utf-8"))
            if isinstance(rec, list):
                kind = A.adapter._record_kind(rec)   # plan links or reference records given on the command line
                if kind == "links":
                    A.adapter.add_links(rec)
                elif kind:
                    A.adapter.add_records(kind, rec)
            else:
                singles.append(pp)
    # Files given one by one: group the language versions of the same plan together.
    groups: dict = {}
    for f in singles:
        rec = json.loads(f.read_text(encoding="utf-8"))
        groups.setdefault((rec["plan_id"], str(rec["version"])), []).append(f)
    plans += [StarterPackAdapter.load_plan_files(fs) for fs in groups.values()]
    A.refresh_registry()
    if not args.paths:
        raise SystemExit("give plan files or a folder")
    out = _out(cfg)
    for plan in plans:
        a = A.assess(plan, lang=args.lang)
        js, html = _save(A, a, out)
        print(_summary_line(a.scorecard))
        print(f"  -> {js.name}, {html.name}")
    return 0


def _gold_pairs(A: Assessor, ids: list[str], save: bool = True) -> list[dict]:
    gold = json.loads((A.adapter.root / "gold" / "gold_scores.json").read_text(encoding="utf-8"))
    pairs = []
    for g in gold["plans"]:
        if g["plan_id"] not in ids:
            continue
        plan = A.adapter.load_plan_files([A.adapter.root / "gold" / f for f in g["files"]])
        a = A.assess(plan)
        if save:
            _save(A, a, _out(A.cfg) / "calibration")
        pairs.append({"plan_id": g["plan_id"], "human_scores": g["scores"],
                      "system_scores": {c["id"]: c["score"] for c in a.scorecard["criteria"]},
                      "human_verdict": g["verdict"], "system_verdict": a.scorecard["verdict_proposed"],
                      "human_total": g["total"], "system_total": a.scorecard["total"]})
        print(f"  {g['plan_id']}: human {g['verdict']} {g['total']} | system {a.scorecard['verdict_proposed']} {a.scorecard['total']}")
    return pairs


def cmd_tune(args, cfg) -> int:
    """Choose the tie-break rule on the TUNING half only (the held-out half is never used).
    Re-uses cached answers, so it costs no extra model calls after the first run."""
    cal = cfg.get("calibration", {})
    names = [j["name"] for j in cfg.get("judges", []) if j.get("role", "panel") == "panel"]
    options = ["down", "up"] + [f"judge:{n}" for n in names]
    rows = []
    for opt in options:
        c = json.loads(json.dumps(cfg))
        c["run"]["tie_break"] = opt
        A = Assessor(c, offline=args.offline)
        print(f"tie_break = {opt}:")
        m = metrics(_gold_pairs(A, cal.get("tune", []), save=False), A.rubric.criterion_ids())
        rows.append({"tie_break": opt, "false_pass_rate": m["false_pass_rate"], "verdict_exact": m["verdict_exact"],
                     "pooled_qwk": m["pooled"]["qwk"], "total_mae": m["total_mae"]})
    best = sorted(rows, key=lambda r: (r["false_pass_rate"], -r["verdict_exact"], -(r["pooled_qwk"] or 0), r["total_mae"]))[0]
    out = _out(cfg)
    (out / "tuning.json").write_text(json.dumps({"tie_break": best["tie_break"], "candidates": rows,
                                                 "split": "tune", "plans": cal.get("tune", [])}, indent=1), encoding="utf-8")
    for r in rows:
        print(f"  {r['tie_break']:<16} false-pass {r['false_pass_rate']:.0%}  verdict agreement {r['verdict_exact']:.0%}  "
              f"pooled QWK {r['pooled_qwk']}  total MAE {r['total_mae']}")
    print(f"chosen on the tuning half: tie_break = {best['tie_break']} -> {out / 'tuning.json'}")
    return 0


def cmd_calibrate(args, cfg) -> int:
    A = Assessor(cfg, offline=args.offline)
    cal = cfg.get("calibration", {})
    res = {}
    for split in ("tune", "test"):
        print(f"{split} half:")
        res[split] = metrics(_gold_pairs(A, cal.get(split, [])), A.rubric.criterion_ids())
    out = _out(cfg)
    (out / "calibration.json").write_text(json.dumps(res, indent=1), encoding="utf-8")
    (out / "calibration.md").write_text(to_markdown(res, "Calibration against the gold set"), encoding="utf-8")
    t = res["test"]
    print(f"held-out half: pooled QWK {t['pooled']['qwk']}, exact {t['pooled']['exact']:.0%}, within one {t['pooled']['within_one']:.0%}, "
          f"verdict agreement {t['verdict_exact']:.0%}, false-pass rate {t['false_pass_rate']:.0%}")
    print(f"  -> {out / 'calibration.md'}")
    return 0


def run_defects(A: Assessor) -> list[dict]:
    exp = json.loads((A.adapter.root / "defects" / "expected_results.json").read_text(encoding="utf-8"))
    rows = []
    for d in exp["defects"]:
        plan = A.adapter.load_plan_files([A.adapter.root / "defects" / f for f in d["files"]])
        a = A.assess(plan)
        sc = a.scorecard
        crit = {c["id"]: c for c in sc["criteria"]}
        t = d["expected_result_type"]
        if t == "automatic_fail":
            ok = any(x["criterion"] == d["criterion"] for x in sc["automatic_fails"])
        elif t == "max_score":
            s = crit[d["criterion"]]["score"]
            ok = s is not None and s <= d["max_score"]
        else:
            ok = bool(sc["facility_flags"]) and sc["verdict_proposed"] != "Pass"
        rows.append({"id": d["id"], "defect": d["defect"], "expected": d["expected_result"], "ok": ok, "verdict": sc["verdict_proposed"],
                     "total": sc["total"]})
        _save(A, a, _out(A.cfg) / "defects")
    return rows


def cmd_defects(args, cfg) -> int:
    A = Assessor(cfg, offline=args.offline)
    rows = run_defects(A)
    for r in rows:
        print(f"  {'PASS' if r['ok'] else 'FAIL'}  {r['id']}  {r['defect']:<62} expected: {r['expected']:<45} verdict {r['verdict']}")
    out = _out(cfg)
    (out / "defects.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")
    print(f"{sum(r['ok'] for r in rows)}/{len(rows)} planted defects produce their expected result")
    return 0 if all(r["ok"] for r in rows) else 1


def cmd_review(args, cfg) -> int:
    A = Assessor(cfg, clients=[])
    sc = json.loads(Path(args.scorecard).read_text(encoding="utf-8"))
    rv = json.loads(Path(args.review).read_text(encoding="utf-8"))
    try:
        final = apply_review(sc, rv, A.rubric)
    except ValueError as e:
        print(f"Review not applied: {e}", file=sys.stderr)
        return 1
    problems = A.adapter.validate("scorecard", final)
    if problems:
        raise SystemExit(f"final scorecard does not validate: {problems[:3]}")
    outp = Path(args.scorecard).with_name(Path(args.scorecard).name.replace(".scorecard.json", ".final.json"))
    outp.write_text(json.dumps(final, ensure_ascii=False, indent=1), encoding="utf-8")
    n = append_overrides(final, _out(cfg) / "overrides.jsonl")
    print(f"signed by {final['review']['reviewer']}: verdict {final['review']['verdict_final']} (rules after review: {final['verdict_after_review']}), "
          f"{len(final['review']['overrides'])} override(s) logged ({n} added to overrides.jsonl) -> {outp}")
    return 0


def cmd_check_keys(args, cfg) -> int:
    A = Assessor(cfg)
    ok = True
    for c in A.clients:
        try:
            text = c._with_retries("Reply with JSON only.", 'Return {"ok": true}', attempts=2)
            print(f"  OK    {c.spec.name:<12} {c.spec.model:<26} family {c.spec.family}  ({c.spec.role}) -> {text.strip()[:40]}")
        except Exception as e:  # noqa: BLE001
            print(f"  FAIL  {c.spec.name:<12} {c.spec.model:<26} ({c.spec.role}) -> {str(e)[:200]}")
            ok = ok and c.spec.role == "reserve"
            if c.spec.provider == "gemini" and "404" in str(e):
                try:
                    import os, urllib.request
                    req = urllib.request.Request("https://generativelanguage.googleapis.com/v1beta/models?pageSize=200",
                                                 headers={"x-goog-api-key": os.environ.get(c.spec.api_key_env or "", "")})
                    names = [m["name"].split("/")[-1] for m in json.loads(urllib.request.urlopen(req, timeout=30).read())["models"]]
                    print("        Gemini models your key can use (put one in config/default.toml):", ", ".join(n for n in names if "flash" in n))
                except Exception as e2:  # noqa: BLE001
                    print(f"        (could not list Gemini models: {e2})")
            if c.spec.provider == "anthropic" and ("404" in str(e) or "not_found" in str(e)):
                print("        Check the Claude model id in config/default.toml (e.g. claude-sonnet-5-5).")
    return 0 if ok else 1


def cmd_all(args, cfg) -> int:
    rc = cmd_tune(args, cfg)
    print()
    rc |= cmd_demo(args, cfg)
    print()
    rc |= cmd_city(args, cfg)
    print()
    rc |= cmd_defects(args, cfg)
    print()
    rc |= cmd_calibrate(args, cfg)
    from .summary import write_summary
    p = write_summary(_out(cfg), cfg)
    print(f"\nTechnical summary numbers -> {p}")
    return rc


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="pda", description="Plan Desk Assessment")
    ap.add_argument("--config", default=None)
    ap.add_argument("--offline", action="store_true", help="use the call cache only (no network, no API keys)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("demo")
    d.add_argument("--lang", default=None)
    s = sub.add_parser("assess")
    s.add_argument("paths", nargs="*")
    s.add_argument("--lang", default=None)
    sub.add_parser("calibrate")
    sub.add_parser("tune")
    sub.add_parser("defects")
    r = sub.add_parser("review")
    r.add_argument("scorecard")
    r.add_argument("review")
    sub.add_parser("check-keys")
    al = sub.add_parser("all")
    al.add_argument("--lang", default=None)
    args = ap.parse_args(argv)
    cfg = load_config(args.config)
    from .models import CacheMiss, ModelError
    try:
        return _dispatch(args, cfg)
    except CacheMiss as e:
        print(f"\nNot in the call cache: {e}\nSet the API keys (see README) and run again without --offline.", file=sys.stderr)
        return 2
    except ModelError as e:
        print(f"\nModel set-up problem: {e}", file=sys.stderr)
        return 2


def _dispatch(args, cfg) -> int:
    fn = {"demo": cmd_demo, "assess": cmd_assess, "calibrate": cmd_calibrate, "defects": cmd_defects, "review": cmd_review,
          "check-keys": cmd_check_keys, "all": cmd_all, "tune": cmd_tune}[args.cmd]
    return fn(args, cfg)


if __name__ == "__main__":
    sys.exit(main())
