# Plan Desk Assessment

**ADCMC × Khalifa University AI Innovation Challenge 2026 — Challenge 02.**

A first-pass reviewer for emergency response plans. Code checks everything code can check. A panel of independent AI judges from different model families scores the rest, and every mark must quote the plan word for word. The system checks the plan's claims about facilities against the facility records, and measures how often it wrongly passes a weak plan. It only proposes: a named human reviewer signs the verdict.

| | |
|---|---|
| Worked example (PLN-WTR-001) | **71.15, Conditional**, false "second intake" claim flagged on §3.2 and listed as the first condition — reproduced exactly |
| Planted defects | **10 / 10** produce their expected result — even when both judges are made to give every criterion a 4 |
| Calibration | Gold set split in half; kappa, exact and within-one agreement, verdict confusion matrix and false-pass rate reported on the held-out half → `runs/calibration.md` |
| Tests | 67 automated tests: every acceptance test in the brief (`tests/test_acceptance.py`), robustness tests on reworded and Arabic-only plans (`tests/test_robustness.py`), and the reviewer page checked against the Python review rules in a headless browser (`tests/test_reviewer_page.py`) |

---

## Run it — one command

```bash
./run.sh
```

This creates a virtual environment, installs the two dependencies, runs the test suite (`./run.sh test` stops there), then:

1. **tune** — picks the panel's tie-break rule on the *tuning* half of the gold set;
2. **demo** — the worked example end to end (PLN-WTR-001), writing the scorecard and the reviewer view;
3. **defects** — all ten planted-defect plans against their expected results;
4. **calibrate** — the gold set, reported on the held-out half;
5. writes the one-page technical summary with every number filled in (`docs/TECHNICAL_SUMMARY.md`).

Then open **`runs/PLN-WTR-001_demo.report.html`** in a browser.

**API keys.** Every model call is cached in `cache/`. The repository includes the cache from the submitted run, so `./run.sh` reproduces the submitted results, the demo, defects and calibration, with **no keys and no network**. To score a new plan (or the hidden test plans), set keys first:

```bash
export ANTHROPIC_API_KEY=...      # Claude — family A
export GEMINI_API_KEY=...         # Gemini — family B (free tier is enough)
python -m pda check-keys          # one tiny call per judge
```

**Reserve judge.** A reserve joins only when a plan was drafted by one of the panel's own families, or a panel judge fails to answer, so that two families always judge. Without a working reserve the run stops rather than publish a one-family scorecard. The reserves, tried in order, are:

- Llama 3.3 on Groq (family D), used only if `GROQ_API_KEY` is set, with a free key;
- a local open-weight model through [Ollama](https://ollama.com) (family C): `ollama pull qwen2.5:7b-instruct`.

Requires Python 3.11+.

### Other commands

```bash
python -m pda demo                       # the worked example
python -m pda demo --lang ar             # stretch goal 1: judge the Arabic version, verify Arabic quotes
python -m pda assess path/to/folder      # any plans in the standard format (e.g. the hidden test set)
python -m pda assess plan.en.json plan.ar.json
python -m pda defects
python -m pda tune
python -m pda calibrate
python -m pda review runs/X.scorecard.json review_X.json    # apply a signed review
python -m pda --offline all              # refuse any network call; replay the cache only
python -m pda --config config/offline.toml all              # stretch goal 2: fully offline panel
```

---

## How it works — the seven steps

```
plan (EN/AR) ─► 1 Intake ─► 2 Map ─► 3 Code checks ─► 4 Judge panel ─► 5 Aggregate ─► 6 Human review ─► 7 Scorecard + report
                pin plan,    BM25      facility claims,   ≥2 families,     median,         HTML: accept /     schema-valid JSON,
                rubric,      over EN   inventory, owner,  blind, temp 0,   flags,          override with      conditions, untested
                drafter      and AR    expiry, triggers…  quotes verified  code caps       reason, sign       assumptions
```

1. **Intake** (`pda/adapter.py`). One adapter loads every record; plan version, rubric version and the drafting model family are pinned to the run.
2. **Map** (`pda/mapping.py`). BM25 keyword search over every section and annex in both languages, boosted by per-criterion key terms. Local, no network. A criterion with nothing in the plan to point at scores 0 without a model call. Measured recall: the section the assessors quoted is in the judge's view for 99.3% of the 559 gold-set and reference criteria scored 1 or more (`scripts/eval_mapping.py`).
3. **Deterministic checks** (`pda/checks.py`, `pda/facility.py`). Code decides what code can decide, and passes verified facts to the judges:
   - **Facility check** — each plan-link claim (`sub_asset:SA-INTAKE.units = 2`) is resolved against the facility records and compared by code. A mismatch is a facility flag, which caps the verdict at Conditional and becomes the first condition. Relied-on facilities and their current scores are read for 8.4.
   - **Inventory** — every cited `RES-` ID (including ranges such as RES-0417 to RES-0420) must exist (5.1).
   - **Resource arithmetic** — when a sentence claims a quantity and cites inventory records, code adds up those records in the same unit and checks their readiness. The worked example's Annex B claims tankers deliver *42,000 m³/day* from RES-0417 to RES-0420. Those records add up to **31,500 m³/day**, and one of them has only limited readiness. This is raised for the reviewer and passed to the judges for 5.2 and 5.3. It is the only such flag across all 27 starter-pack plans, and it never changes a score by itself.
   - **Activation** — every level-declaration sentence is found; levels with no trigger (3.2) or no declaring position (3.3) are detected.
   - **Owner, expiry, review triggers** (10.1, 10.2); **roles held by positions** (4.3); **mutual aid with no agreement** (9.2); **pre-impact actions** for forecastable hazards (7.1); **the registered scenario** against the scope's hazard statement (2.1); **relied-on facilities named** (8.4).
   - **Arabic vs English** — every number compared section by section (10.4). Arabic-Indic digits, separators, and Arabic prefixes such as و are handled.
   - Whether a hazard can be forecast, and whether the plan relies on outside help, are inferred when no context is supplied. Both matched the sponsor's labels on all 12 gold plans.
   - Every detector was checked against all 27 starter-pack plans with known scores. It catches all 10 planted defects and all 3 gold-set automatic fails, with **zero false alarms** (`scripts/eval_checks.py`).
   - A code-found automatic fail forces Refused, so these checks fire only on strong evidence. Seventeen rewordings of a Pass plan, as a different author might write it, trip none of them (`tests/test_robustness.py`).
   - English-pattern checks never penalise an Arabic-only plan: those plans go to the judges.
4. **Judge panel** (`pda/judge.py`, `pda/models.py`). At least two model families, each in its own context and blind to the others, at temperature 0.
   - Each judge receives the criterion, its five anchors, the scoring notes, the code-verified facts, calibration examples from the tuning half of the gold set only, and the mapped sections.
   - Each judge returns `criterion_id, score, quote, section_ref, reason`.
   - Code checks every quote against the cited section, after normalising Arabic diacritics, letter forms (أ/إ/آ→ا, ة→ه, ى→ي), tatweel, digits and typography. A quote that is not there is discarded and logged as fabricated: **no quote, no score**. Judges get one repair round to copy the exact words.
   - A family that drafted a plan never judges it. A reserve family steps in so that two families always judge.
5. **Aggregate** (`pda/aggregate.py`).
   - The median of valid judge scores.
   - A criterion is flagged when judges differ by 2 or more.
   - The plan is flagged when its total is within 3 points of 65 or 80, or a domain is within 3 points of 40 or 60.
   - Code findings override the median: fixed scores, caps and floors. A *found* automatic fail fires whatever the score. A *model-proposed* automatic fail needs every judge to agree.
   - With two judges a level apart, the tie-break rule is chosen on the tuning half (`pda tune`). The default is round down, the safe side for false passes.
6. **Human review** (`pda/report.py`). One self-contained HTML file, bilingual (English/العربية, right-to-left).
   - It shows each criterion's proposed score, every judge's score and quote highlighted in the plan text, the contradicting sentence highlighted in red, and all the flags.
   - The reviewer accepts or overrides each score, can dismiss a code-found automatic fail, and can mark a facility flag resolved. An override or dismissal cannot be signed without a reason, both in the page and when `pda review` checks it again. The reviewer names themselves, sets an owner and due date for each condition, signs, and downloads `review.json`.
   - `pda review` recomputes everything in Python, writes the final scorecard, and appends every override to `runs/overrides.jsonl`, a growing labelled set.
7. **Output.** A scorecard per run that validates against `scorecard.schema.json`.
   - Fields are added, never renamed or dropped: per-judge evidence, code checks, flags, domain contributions and a full trace.
   - Conditions: facility flags first, then every criterion below 3, with the rubric's condition text in English and Arabic.
   - Untested assumptions are listed as exercise objectives.
   - Calibration (`pda/calibrate.py`) reports per-criterion and pooled quadratic weighted kappa, exact and within-one agreement, the verdict confusion matrix and the false-pass rate on the held-out half.

## Reuse requirements

| Requirement | How it is met | Where |
|---|---|---|
| Same data formats | Inputs read and outputs written in the brief's formats; every output validated against the JSON Schemas; extra fields only added | `pda/adapter.py`, `tests/test_acceptance.py::test_every_starter_pack_record_validates` |
| Rubric as data | Domains, weights, criteria, anchors (EN/AR), auto-fail rules and verdict rules all read from `rubric_v1.0.json` | `pda/rubric.py`, `test_changed_weight_changes_scores` |
| Data behind an adapter | One adapter class; a folder of new plans in the same format loads with no code change | `StarterPackAdapter`, `test_hidden_style_folder_loads_unchanged` |
| Any model can be swapped in | One interface; Claude, Gemini and any OpenAI-compatible endpoint (Ollama, LM Studio, vLLM, Groq, OpenRouter) added in `config/*.toml` only | `pda/models.py`, `test_model_added_by_configuration_only` |
| One-command run | `./run.sh` | |
| Permissive licences | See below | |
| Traceable | Every scorecard records plan version, rubric version, judges (model, family, local), prompt version, the cache key of every call, code findings and reviewer decisions; `run_id` is a hash of the inputs | `scorecard.trace` |

## Acceptance tests → automated tests

| Brief | Test |
|---|---|
| Verdict-rule table (8 rows) | `test_verdict_rules` (+ two domains below 40) |
| Rubric loads: 10 domains, 44 criteria, weights 100, anchors in both languages | `test_rubric_loads` |
| Worked example: 71.15, domain 8 at 50, facility flag §3.2, Conditional | `test_worked_example_from_reference`, `test_worked_example_through_the_panel` |
| Every planted defect produces its expected result | `test_every_planted_defect_even_with_lenient_judges` (+ `test_baseline_plan_has_no_false_alarms`) |
| A fabricated quote is rejected; no unverified quote reaches the scorecard | `test_fabricated_quote_rejected_and_never_reaches_scorecard`, `test_arabic_quote_verification_…`, `test_arabic_plan_judged_and_arabic_quotes_verified` |
| ≥ 2 families; the drafting family never judges | `test_panel_uses_two_families_and_drafting_family_never_judges`, `test_failed_judge_stops_the_run_instead_of_single_family_scoring` |
| Re-run with the cache gives an identical scorecard | `test_rerun_with_cache_is_identical` (every field compared) |
| Calibration on the held-out half | `test_calibration_report_has_kappa_confusion_and_false_pass_rate`; real figures from `python -m pda calibrate` → `runs/calibration.md` |
| Every override logged with a reason | `test_overrides_need_reasons_and_are_logged` |
| Outputs validate; hidden plans load unchanged | `test_hidden_set_through_the_cli_with_its_own_links_and_records` (a never-seen plan ID, its own plan links, inventory and facility records), `test_hidden_style_folder_loads_unchanged`, schema checks in every save |

## Licences

| Component | Licence |
|---|---|
| This code | Owned by ADCMC under the challenge terms |
| Python standard library | PSF |
| jsonschema | MIT |
| pytest (tests only) | MIT |
| Claude API (Anthropic) | Commercial API, used only on synthetic or public plans |
| Gemini API (Google) | Commercial API, used only on synthetic or public plans |
| Llama 3.3 on Groq (reserve, optional) | Llama 3.3 Community Licence |
| Qwen 2.5 (reserve / offline) | Apache 2.0 |
| Llama 3.1 (offline config) | Llama 3.1 Community Licence |
| Gemma 2 (offline config) | Gemma Terms of Use |

## Layout

```
pda/            the system (adapter, rubric, checks, facility, mapping, models, judge, aggregate, scoring, pipeline, report, calibrate, cli)
config/         default.toml (Claude + Gemini + local reserve), offline.toml (all local)
data/           the ADCMC starter pack, unchanged
tests/          acceptance tests and test doubles
scripts/        eval_checks.py, eval_mapping.py — the code checks and the mapping against every plan with known scores
cache/          every model call, keyed by a hash of the request
runs/           scorecards, reviewer views, calibration, defects
docs/           TECHNICAL_SUMMARY.md, DEMO_SCRIPT.md
```

## Rules this build keeps

- Only the starter pack's synthetic plans are sent to models. No real facilities, no restricted plans.
- Numbers come from code. A model proposes a 0–4 mark with a quote, and nothing else.
- Never self-certify. A drafting family never judges its plan, and no verdict is final without a named reviewer.
- **AI tools.** This code, its tests and documentation were written with Claude (Anthropic) as an AI coding assistant, directed and reviewed by the entrant (see `docs/TECHNICAL_SUMMARY.md`).
