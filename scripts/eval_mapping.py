"""Developer tool: how often does the mapping step put the section the assessors quoted
in front of the judges? (Reference + 12 gold plans, every criterion scored 1 or more.)"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pda.adapter import StarterPackAdapter  # noqa: E402
from pda.mapping import Mapper  # noqa: E402

root = Path(__file__).resolve().parents[1] / "data" / "starter_pack"
a = StarterPackAdapter(root)
r = a.rubric()
gold = json.loads((root / "gold/gold_scores.json").read_text(encoding="utf-8"))
ref = json.loads((root / "reference/PLN-WTR-001_reference_scores.json").read_text(encoding="utf-8"))
sets = [(a.find_plan(p["plan_id"]), p["criteria"]) for p in gold["plans"]] + [(a.find_plan("PLN-WTR-001"), ref["criteria"])]
for k in (4, 6, 8):
    tot = per = dom = 0
    for plan, crits in sets:
        m = Mapper(plan, r, k=k)
        mp = m.map_all()
        union: dict[str, set] = {}
        for cid, bl in mp.items():
            union.setdefault(r.criteria[cid].domain, set()).update(b.ref for b in bl)
        for c in crits:
            if c.get("section_ref") and c["score"] >= 1:
                tot += 1
                per += c["section_ref"] in [b.ref for b in mp[c["id"]]]
                dom += c["section_ref"] in union[r.criteria[c["id"]].domain]
    print(f"k={k}: quoted section in the criterion's own top-{k}: {per / tot:.1%}; in the domain call the judge sees: {dom / tot:.1%} (n={tot})")
