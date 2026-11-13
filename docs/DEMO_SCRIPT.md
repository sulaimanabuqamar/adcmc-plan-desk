# Demo video script — 5 minutes or less, recorded on your own machine

**Format (ADCMC, 13 Nov):** a recorded video of no more than 5 minutes, showing the solution running the demo scenario from the README on your own machine. No live demonstration.

**Set up before recording:**
- Terminal in the repo folder, font large (Cmd + a few times).
- Browser closed, so the report opens fresh.
- Keys exported if you want live calls. The cache makes the run take seconds either way.
- Record with QuickTime (File → New Screen Recording), with the microphone on.

---

### 0:00–0:25 — The problem (camera on the terminal)

> "Emergency plans are checked by hand against long checklists, and gaps surface only in a real event. This plan for a desalination plant failure claims a second seawater intake can carry full load — but the plant has only one. My system is a first-pass reviewer: code checks everything it can, a panel of AI judges from different model families scores the rest with word-for-word evidence, and a human signs the verdict."

### 0:25–1:30 — One command

Run:

```bash
./run.sh
```

While it runs, say:

> "One command installs everything, runs 51 automated tests — every acceptance test in the brief plus robustness checks — then runs the demo scenario, the ten planted defects and the calibration."

Point at these lines as they print:
- **Tests:** `51 passed`.
- **Worked example:** "71.15, domain 8 at 50, Conditional, facility flag on section 3.2 — exactly the brief's numbers."
- **Defects:** "Ten out of ten. These are caught by code, not by models. I tested it with judges forced to give every criterion a 4, and code still catches every defect."
- **Calibration:** "On the held-out half of the gold set: kappa ___, false-pass rate ___." Read the numbers off the screen.

### 1:30–3:30 — The reviewer view (the heart of the demo)

Open `runs/PLN-WTR-001_demo.report.html`.

1. **Top cards:** "Proposed verdict Conditional, 71.15. The system only proposes — no verdict without a named reviewer."
2. **Facility flags:** "Code compared the plan's claim — 2 intakes — with the facility record — 1. It's a facility flag, it caps the verdict at Conditional and becomes the first condition." Scroll to §3.2 in the plan pane and show the sentence highlighted in red.
3. **Resource arithmetic:** "Code also added up the inventory records the plan cites for its tankers. The plan claims 42,000 cubic metres a day. The records it cites add up to 31,500, and one of them is only partly ready. No model did this sum — code did." Show Annex B, highlighted in amber.
4. **Click criterion 3.2.** "Each judge's quote is highlighted in the plan, in its own colour. Every quote was checked against the plan text by code. If a judge invents a sentence, it's thrown away — no quote, no score."
5. **Show a flag** ("judges disagree" or "close to a verdict line") and explain it in one sentence.
6. **Override.** Pick a criterion, choose *Override to*, and show that the sign button stays disabled until you type a reason. Type a reason, then watch the **live total** update.
7. **Arabic.** Click العربية: "The whole report is bilingual, right to left."
8. Type a reviewer name, then press **Sign**, and `review.json` downloads.

### 3:30–4:15 — Close the loop

Run:

```bash
python -m pda review runs/PLN-WTR-001_demo.scorecard.json ~/Downloads/review_*.json
```

> "The review is recomputed in code, the override is logged with its reason, and it joins a growing labelled set for retuning."

### 4:15–4:50 — Why it's built to be adopted

Show `config/default.toml` and say:

> "Any model is added here, with no code change: Claude, Gemini, or a local open-weight model. The family that drafted a plan never judges it — this hospital plan was drafted by family A, so Claude steps aside and a reserve model from another family joins. Every call is cached, so a re-run reproduces the scorecard byte for byte. The rubric is a data file: change a weight and the scores change. The hidden test plans load through the same adapter."

### 4:50–5:00 — Close

> "Code where code can decide, verified evidence where models judge, and a human who signs. Thank you."

---

**Before submitting:** check the video is under 5:00 and the numbers on screen match `docs/TECHNICAL_SUMMARY.md`.
