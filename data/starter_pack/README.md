# Challenge 02 Starter Pack: Plan Desk Assessment

This pack holds the synthetic data promised in the technical brief. Everything is fictional and set in Madinat Al Sahil. The facility, sub-asset and score records for the facility check are in `data/` (`facilities.json`, `sub_assets.json`, and `scores.json`, which holds every facility's current score as of 10 September 2026).

**Challenge window:** Thursday 12 November 2026 to Friday 27 November 2026, 23:59 UAE time (GST, UTC+4).

All files are UTF-8 JSON. Field names follow the brief's Data section exactly. A `null` value means unknown or not stated.

## What each folder holds

| Folder | Contents |
|---|---|
| `briefs/` | The two-page challenge brief and the technical brief, with the current dates. |
| `data/` | Records for the facility check: `facilities.json`, `sub_assets.json`, `scores.json` (every facility's current score as of 10 September 2026) and `city.json`. |
| `rubric/rubric_v1.0.json` | Rubric version 1.0: 10 domains, 44 criteria, weights, automatic-fail rules, and anchors for scores 0 to 4 in English and Arabic. It also gives each criterion a short condition text, plus the verdict rules as data. Read the rubric from this file. Do not hard-code it. |
| `plans/` | Five city plans, each in English (`.en.json`) and Arabic (`.ar.json`): PLN-WTR-001 (desalination plant failure, version 0.9-review, the worked example), PLN-HEAT-002 (extreme heat), PLN-HLT-004 (hospital surge), PLN-FLD-003 (coastal flood and storm surge) and PLN-PWR-005 (prolonged grid outage). |
| `plan_links/plan_links.json` | Plan-link records for the city plans: which section relies on which facility, and what it claims. |
| `inventory/inventory.json` | 43 inventory records, the resources the plans cite. |
| `reference/PLN-WTR-001_reference_scores.json` | Reference scores for all 44 criteria of PLN-WTR-001 v0.9-review, each with the section and the exact quote that supports it. Also gives the expected outputs: domain scores, total 71.15, Conditional verdict, the facility flag on Section 3.2, the conditions in order and the untested assumptions. |
| `defects/` | Ten planted-defect copies of PLN-HEAT-002 v1.2, a plan that scores Pass, with one defect per copy. Also `defect_plan_links.json` and `expected_results.json`. |
| `gold/` | The gold set: 12 scored plans in `gold/plans/` (all in English, 3 also in Arabic), plus `gold_scores.json` and `gold_plan_links.json`. |
| `schemas/` | JSON Schemas (draft 2020-12) for plan, plan_link, inventory, rubric and scorecard. |
| `samples/sample_scorecard.json` | The brief's example scorecard, copied to show its shape. It is illustrative only, not a real run, and it validates against the scorecard schema. |

## File formats in brief

- **plan**: `plan_id`, `version`, `title_ar`, `title_en`, `language` (`en` or `ar`), `risk_id`, `approval_status`, `owner`, `expiry` (ISO date or null), `drafted_by_model` (null or a model family, such as `family-A`), `sections[{section_ref, heading, text}]` and `annexes[{annex_ref, heading, text}]`. Sections follow the brief's layout from 1 General to 8 Approvals. Annexes are A Contacts, B Resources, C Facilities relied on and D Distribution list. The two language versions of a plan share every section reference and every number.
- **plan_link**: `plan_id`, `plan_version`, `section_ref`, `asset_id`, `assumption`, `claim` (`{field, value}` or null) and `reliance` (`low`, `medium` or `high`).
- **inventory**: `resource_id`, `owner`, `type`, `quantity`, `unit`, `location`, `readiness` (`ready`, `limited` or `not_ready`) and `last_verified`. Tanker records give `quantity` as daily delivery in `m3/day`.

Some plans carry `drafted_by_model`. A model of that family must not judge that plan.

## Claim field paths

`claim.field` points into a facility or sub-asset record:

- `sub_asset:<sub_asset_id>.<field>`, for example `sub_asset:SA-INTAKE.units`
- `facility:<asset_id>.<dotted.field>`, for example `facility:AST-0001.continuity.buffer_hours`

Compare the claimed `value` with the record value in code. A mismatch is a facility flag. In this pack there is one deliberate mismatch among the city links: PLN-WTR-001, Section 3.2, claims 2 intakes, and the record says 1. Every other city claim is true.

## Automatic fails

Each criterion with an automatic fail has `auto_fail_max_score` in the rubric. A score at or below that value means the failure is present. The failure also fires when it is found in the text whatever the score, for example mutual aid relied on with no agreement (9.2). The 9.2 fail applies only when the plan relies on outside help. The `context` block in the reference and gold files says which applies to each plan.

Two conventions are also written into the rubric file under `scoring_notes`:

- **5.1, inventory links.** The 5.1 found fail fires only when a plan cites an inventory ID that does not exist. A resource relied on with no cited inventory record lowers the 5.1 score, but it is not an automatic fail.
- **7.1, hazards that cannot be forecast.** Where the hazard cannot be forecast (an equipment failure or a sudden release, for example), score 7.1 on the first actions triggered by an alarm or first report. These count as the pre-impact equivalent. The 7.1 automatic fail applies only to hazards that can be forecast.

## How to use the defects and the gold set

- **Defects**: `defects/expected_results.json` lists each copy's file, the defect, the sections changed and the expected result from the brief. That expected result is what your acceptance test should assert. The `indicative_*` fields show the knock-on effect on the total and verdict; they are a guide only. Defect D10 has both language versions, and only the Arabic one was changed. Defect D09's plan_link claims 6 reverse-osmosis trains, and the record says 5.
- **Gold set**: `gold/gold_scores.json` gives all 44 criterion scores for each plan, plus its automatic fails, domain scores, total and verdict. Under `criteria`, every criterion scored 1 or more carries its section and an exact supporting quote from the English plan. For 10.4 the quote may be null with a reason, because that score comes from comparing the two language files. The mix is 2 Pass, 5 Conditional and 5 Refused. Two plans are Refused only because of an automatic fail, despite totals above 65. The scores are a synthetic reference set from the ADCMC planning team, set by design and checked once by an independent second marker. Split the set in half as the brief says: tune on one half and report agreement, the confusion matrix and the false-pass rate on the other. Where a gold plan comes in English only, criterion 10.4 is scored 0, because only one language version exists.

## Not included

The hidden test plans are not in this pack. The sponsor holds them back for judging. They use the same formats, so if your system loads these files through your adapter, it will load them too.


## What is not in the pack

- **AI model access.** You need at least two model families for the judge panel. ADCMC does not provide model accounts or API keys: use your own access, or open-weight models run on your own machine. Only the synthetic plans in this pack and public plans may be sent to a model.
- **Your own tools.** Use any programming language and libraries, as long as dependencies are under MIT, BSD or Apache 2.0 licences. Python 3 is the common choice.
- **The hidden test set.** The organisers keep it for judging.
- **Mentor contact and submission method.** These are in the Key details table of your two-page brief (in `briefs/`).

## Questions

If something in the pack looks wrong or unclear, ask your ADCMC mentor before working around it.
