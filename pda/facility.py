"""The facility check. Plans make claims about facilities (plan_link records). Code — never
a model — resolves each claim path against the facility and sub-asset records and raises
a facility flag on any mismatch. It also reads each relied-on facility's current score
(criterion 8.4)."""
from __future__ import annotations

from typing import Any


class FacilityRegistry:
    def __init__(self, facilities: list[dict], sub_assets: list[dict], scores: list[dict]):
        self.facilities = {f["asset_id"]: f for f in facilities}
        self.sub_assets = {s["sub_asset_id"]: s for s in sub_assets}
        self.scores = {s["asset_id"]: s for s in scores}

    def resolve(self, field: str) -> tuple[bool, Any]:
        """Resolve `sub_asset:<id>.<field>` or `facility:<asset_id>.<dotted.field>`.
        Returns (found, value)."""
        try:
            kind, rest = field.split(":", 1)
            rid, path = rest.split(".", 1)
        except ValueError:
            return False, None
        table = self.sub_assets if kind == "sub_asset" else self.facilities if kind == "facility" else None
        if table is None or rid not in table:
            return False, None
        cur: Any = table[rid]
        for part in path.split("."):
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
                cur = cur[int(part)]
            else:
                return False, None
        return True, cur

    @staticmethod
    def same(claimed: Any, record: Any) -> bool:
        if isinstance(claimed, bool) or isinstance(record, bool):
            return claimed == record
        try:
            return abs(float(claimed) - float(record)) < 1e-9
        except (TypeError, ValueError):
            return str(claimed).strip().lower() == str(record).strip().lower()

    def check_links(self, links: list[dict]) -> tuple[list[dict], list[dict]]:
        """Return (facility_flags, notes). A flag is raised only for a resolvable claim whose
        value differs from the record. Unresolvable claim paths are reported as notes for
        the reviewer, not as flags (we cannot prove a contradiction)."""
        flags, notes = [], []
        for l in links:
            claim = l.get("claim")
            if not claim or claim.get("field") is None:
                continue
            if claim.get("value") is None:
                notes.append({"section_ref": l.get("section_ref"), "asset_id": l.get("asset_id"),
                              "note": f"claim on {claim['field']} has no value (unknown): nothing to compare"})
                continue
            found, rec_val = self.resolve(claim["field"])
            if not found:
                notes.append({"section_ref": l.get("section_ref"), "asset_id": l.get("asset_id"),
                              "note": f"claim path {claim['field']} not found in the facility records"})
                continue
            if not self.same(claim.get("value"), rec_val):
                flags.append({"section_ref": str(l.get("section_ref")), "asset_id": l.get("asset_id"),
                              "claim": {"field": claim["field"], "value": claim.get("value")},
                              "record_value": rec_val,
                              "assumption": l.get("assumption"), "reliance": l.get("reliance")})
        return flags, notes

    def relied_on(self, links: list[dict]) -> list[dict]:
        """Every facility the plan relies on (from its plan links), with its current score."""
        seen: dict[str, dict] = {}
        for l in links:
            aid = l.get("asset_id")
            if not aid or aid in seen:
                continue
            f = self.facilities.get(aid, {})
            s = self.scores.get(aid, {})
            seen[aid] = {"asset_id": aid, "name_en": f.get("name_en"), "name_ar": f.get("name_ar"),
                         "known": aid in self.facilities, "score": s.get("score"), "band": s.get("band"),
                         "confidence": s.get("confidence"), "computed_at": s.get("computed_at"),
                         "reliance": l.get("reliance")}
        return list(seen.values())
