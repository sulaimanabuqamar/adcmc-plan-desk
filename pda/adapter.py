"""The single data adapter. Every record enters the system through here, so a real
plan store (a database, a document system) can be plugged in later by writing one
new adapter class with the same methods — no change to core code.

`StarterPackAdapter` reads the ADCMC starter-pack layout, and also any folder that
follows the same file formats (e.g. the hidden test plans).
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from .rubric import Rubric

SCHEMA_FILES = {
    "plan": "plan.schema.json",
    "plan_link": "plan_link.schema.json",
    "inventory": "inventory.schema.json",
    "rubric": "rubric.schema.json",
    "scorecard": "scorecard.schema.json",
    "facility": "facility.schema.json",
    "sub_asset": "sub_asset.schema.json",
    "score": "score.schema.json",
}


def _load(path: Path) -> Any:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


@dataclass
class Plan:
    """One plan, possibly with both language versions."""
    plan_id: str
    version: str
    versions: dict[str, dict[str, Any]] = field(default_factory=dict)  # lang -> raw record
    paths: dict[str, str] = field(default_factory=dict)

    @property
    def primary_lang(self) -> str:
        return "en" if "en" in self.versions else next(iter(self.versions))

    @property
    def record(self) -> dict[str, Any]:
        return self.versions[self.primary_lang]

    def get(self, key: str, default: Any = None) -> Any:
        return self.record.get(key, default)

    def blocks(self, lang: str | None = None) -> list[dict[str, str]]:
        """Sections then annexes as uniform {ref, heading, text, kind}."""
        rec = self.versions[lang or self.primary_lang]
        out = [{"ref": s["section_ref"], "heading": s.get("heading", ""), "text": s.get("text", ""), "kind": "section"}
               for s in rec.get("sections", [])]
        out += [{"ref": a["annex_ref"], "heading": a.get("heading", ""), "text": a.get("text", ""), "kind": "annex"}
                for a in rec.get("annexes", [])]
        return out

    def block(self, ref: str, lang: str | None = None) -> dict[str, str] | None:
        for b in self.blocks(lang):
            if b["ref"] == ref:
                return b
        return None

    def full_text(self, lang: str | None = None) -> str:
        return "\n".join(f"{b['ref']} {b['heading']}\n{b['text']}" for b in self.blocks(lang))


class StarterPackAdapter:
    """Reads plans and reference records from a folder in the starter-pack layout."""

    def __init__(self, root: str | Path, schemas_dir: str | Path | None = None):
        self.root = Path(root)
        self.schemas_dir = Path(schemas_dir) if schemas_dir else self.root / "schemas"
        self._cache: dict[str, Any] = {}

    # ---- reference data ----------------------------------------------------
    def rubric(self, path: str | None = None) -> Rubric:
        p = Path(path) if path else self.root / "rubric" / "rubric_v1.0.json"
        return Rubric(_load(p))

    def _list(self, key: str, rel: str) -> list[dict[str, Any]]:
        if key not in self._cache:
            p = self.root / rel
            self._cache[key] = _load(p) if p.exists() else []
        return self._cache[key]

    def facilities(self) -> list[dict[str, Any]]:
        return self._list("facilities", "data/facilities.json")

    def sub_assets(self) -> list[dict[str, Any]]:
        return self._list("sub_assets", "data/sub_assets.json")

    def facility_scores(self) -> list[dict[str, Any]]:
        return self._list("scores", "data/scores.json")

    def inventory(self) -> list[dict[str, Any]]:
        return self._list("inventory", "inventory/inventory.json")

    def plan_links(self) -> list[dict[str, Any]]:
        if "links" not in self._cache:
            links: list[dict[str, Any]] = []
            for rel in ("plan_links/plan_links.json", "defects/defect_plan_links.json", "gold/gold_plan_links.json"):
                p = self.root / rel
                if p.exists():
                    links += _load(p)
            self._cache["links"] = links
        return self._cache["links"]

    def links_for(self, plan: Plan) -> list[dict[str, Any]]:
        return [l for l in self.plan_links() if l["plan_id"] == plan.plan_id and str(l["plan_version"]) == str(plan.version)]

    # ---- plans -------------------------------------------------------------
    @staticmethod
    def load_plan_files(files: Iterable[str | Path]) -> Plan:
        plan: Plan | None = None
        for f in files:
            rec = _load(Path(f))
            if plan is None:
                plan = Plan(rec["plan_id"], str(rec["version"]))
            if rec["plan_id"] != plan.plan_id or str(rec["version"]) != plan.version:
                raise ValueError(f"{f}: language files disagree on plan_id/version")
            plan.versions[rec.get("language", "en")] = rec
            plan.paths[rec.get("language", "en")] = str(f)
        if plan is None:
            raise ValueError("no plan files given")
        return plan

    def discover_plans(self, folder: str | Path, recursive: bool = False) -> list[Plan]:
        """Group every plan file in a folder by (plan_id, version). Any JSON list of
        plan_link records found alongside is registered too, whatever the file is called."""
        groups: dict[tuple[str, str], list[Path]] = {}
        files = sorted(Path(folder).rglob("*.json") if recursive else Path(folder).glob("*.json"))
        for p in files:
            try:
                rec = _load(p)
            except Exception:
                continue
            if isinstance(rec, list) and rec and all(isinstance(x, dict) for x in rec):
                kind = self._record_kind(rec)
                if kind == "links":
                    self.add_links(rec)
                elif kind:
                    self.add_records(kind, rec)
                continue
            if not isinstance(rec, dict) or "sections" not in rec or "plan_id" not in rec:
                continue
            groups.setdefault((rec["plan_id"], str(rec["version"])), []).append(p)
        return [self.load_plan_files(fs) for fs in groups.values()]

    @staticmethod
    def _record_kind(rec: list[dict[str, Any]]) -> str | None:
        keys = set().union(*(set(x) for x in rec))
        if {"plan_id", "section_ref", "asset_id"} <= keys:
            return "links"
        if "resource_id" in keys:
            return "inventory"
        if "sub_asset_id" in keys:
            return "sub_assets"
        if {"asset_id", "score", "band"} <= keys:
            return "scores"
        if {"asset_id", "name_en"} <= keys:
            return "facilities"
        return None

    def add_records(self, kind: str, recs: list[dict[str, Any]]) -> None:
        """Merge reference records shipped with a plan folder (inventory, facilities,
        sub-assets, facility scores). A record with the same ID replaces the pack's."""
        key = {"inventory": "resource_id", "sub_assets": "sub_asset_id", "scores": "asset_id", "facilities": "asset_id"}[kind]
        getter = {"inventory": self.inventory, "sub_assets": self.sub_assets, "scores": self.facility_scores,
                  "facilities": self.facilities}[kind]
        current = {r[key]: r for r in getter()}
        for r in recs:
            current[r[key]] = r
        self._cache[kind] = list(current.values())

    def add_links(self, links: list[dict[str, Any]]) -> None:
        known = self.plan_links()
        seen = {json.dumps(l, sort_keys=True) for l in known}
        for l in links:
            k = json.dumps(l, sort_keys=True)
            if k not in seen:
                known.append(l)
                seen.add(k)

    def find_plan(self, plan_id: str, version: str | None = None) -> Plan:
        for folder in ("plans", "gold/plans", "defects"):
            for plan in self.discover_plans(self.root / folder):
                if plan.plan_id == plan_id and (version is None or plan.version == version):
                    return plan
        raise KeyError(f"plan {plan_id} {version or ''} not found under {self.root}")

    # ---- schemas -------------------------------------------------------------
    def schema(self, name: str) -> dict[str, Any]:
        return _load(self.schemas_dir / SCHEMA_FILES[name])

    def validate(self, name: str, record: Any) -> list[str]:
        import jsonschema
        v = jsonschema.Draft202012Validator(self.schema(name))
        return [f"{'/'.join(map(str, e.path))}: {e.message}" for e in v.iter_errors(record)]
