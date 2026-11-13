"""The rubric is data. Nothing about domains, weights, criteria, anchors or verdict
rules is hard-coded: change the file and the scores change."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class Criterion:
    id: str
    domain: str
    text_en: str
    text_ar: str
    anchors: dict[str, dict[str, str]]
    condition_en: str | None = None
    condition_ar: str | None = None
    auto_fail_en: str | None = None
    auto_fail_ar: str | None = None
    auto_fail_max_score: int | None = None
    auto_fail_applies_when: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def has_auto_fail(self) -> bool:
        return self.auto_fail_max_score is not None or bool(self.auto_fail_en)


@dataclass
class Domain:
    id: str
    name_en: str
    name_ar: str
    weight: float
    criteria: list[Criterion] = field(default_factory=list)


class Rubric:
    def __init__(self, data: dict[str, Any]):
        self.data = data
        self.version: str = str(data["version"])
        self.verdict_rules: dict[str, Any] = data.get("verdict_rules", {})
        self.scoring_notes: list[dict[str, Any]] = data.get("scoring_notes", [])
        self.scale = data.get("scale", [])
        self.domains: dict[str, Domain] = {}
        for d in data["domains"]:
            self.domains[str(d["id"])] = Domain(str(d["id"]), d.get("name_en", ""), d.get("name_ar", ""), float(d["weight"]))
        self.criteria: dict[str, Criterion] = {}
        for c in data["criteria"]:
            crit = Criterion(
                id=str(c["id"]), domain=str(c["domain"]), text_en=c.get("text_en", ""), text_ar=c.get("text_ar", ""),
                anchors=c.get("anchors", {}), condition_en=c.get("condition_en"), condition_ar=c.get("condition_ar"),
                auto_fail_en=c.get("auto_fail_en"), auto_fail_ar=c.get("auto_fail_ar"),
                auto_fail_max_score=c.get("auto_fail_max_score"), auto_fail_applies_when=c.get("auto_fail_applies_when"), raw=c,
            )
            self.criteria[crit.id] = crit
            self.domains[crit.domain].criteria.append(crit)

    # ---- derived quantities -------------------------------------------------
    def criterion_ids(self) -> list[str]:
        return sorted(self.criteria, key=lambda i: tuple(int(x) for x in i.split(".")))

    def domain_ids(self) -> list[str]:
        return sorted(self.domains, key=int)

    def criterion_weight(self, cid: str) -> float:
        d = self.domains[self.criteria[cid].domain]
        return d.weight / len(d.criteria)

    def total_weight(self) -> float:
        return sum(d.weight for d in self.domains.values())

    def scoring_note(self, cid: str, lang: str = "en") -> str | None:
        for n in self.scoring_notes:
            if str(n.get("criterion")) == cid:
                return n.get(lang)
        return None

    def validate(self) -> list[str]:
        """Return a list of problems (empty when the rubric is sound)."""
        problems = []
        if abs(self.total_weight() - 100) > 1e-6:
            problems.append(f"domain weights sum to {self.total_weight()}, not 100")
        for d in self.domains.values():
            if not d.criteria:
                problems.append(f"domain {d.id} has no criteria")
        for c in self.criteria.values():
            for lvl in ("0", "1", "2", "3", "4"):
                a = c.anchors.get(lvl)
                if not a or not a.get("en") or not a.get("ar"):
                    problems.append(f"criterion {c.id} anchor {lvl} missing en/ar")
        return problems
