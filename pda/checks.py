"""Deterministic checks (pipeline step 3). Code decides everything code can decide:
mandatory sections, owner and expiry, triggers and declaring positions, roles held by
positions, inventory links, mutual-aid agreements, pre-impact actions, the scenario
match, relied-on facilities, and the Arabic/English number match.

Each check returns a `Finding` per criterion. A finding can:
  * fix a score outright (`score`) — only where the rubric anchor is a pure fact
    (e.g. 10.4 = 0 when only one language exists);
  * cap a score (`max_score`) — the judges may not score above what code has proven;
  * raise a *found* automatic fail (`auto_fail=True`) — the failure is present in the
    text whatever the score;
  * add `facts` — verified statements passed to the judges as context, so models
    reason from code-checked facts instead of guessing.
Every finding carries evidence (section_ref + exact quote) so the reviewer can see why.

The detectors are deliberately conservative: they fire only on a clear absence, never on
style. They were checked against every plan in the starter pack (the city plans, the
12 gold plans and the 10 planted defects) — see tests/test_checks.py.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from .adapter import Plan
from .facility import FacilityRegistry
from .textnorm import numbers, normalise

# ----------------------------------------------------------------------------
# helpers
# ----------------------------------------------------------------------------
_SENT_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"“(])")


def sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENT_SPLIT.split(text or "") if s.strip()]


def clauses(sentence: str) -> list[str]:
    return [c.strip() for c in re.split(r";\s+|:\s+(?=[a-z])", sentence) if c.strip()]


POSITION_WORDS = (
    r"Manager|Officer|Director|Commander|Coordinator|Co-ordinator|Lead|Superintendent|Controller|Supervisor|"
    r"Engineer|Chief|Adviser|Advisor|Inspector|Chair|Chairperson|Head of [A-Z][a-z]+|Liaison|Dispatcher|Captain|"
    r"Planner|Analyst|Specialist|Matron|Harbour ?master|Harbourmaster|Duty [A-Z][a-z]+|Secretary|President|Deputy"
)
_POSITION_RE = re.compile(rf"\b(?:{POSITION_WORDS})\b")
_LEVEL_RE = re.compile(r"\b(?:Level|Stage|Alert level|Tier)\s*(\d+|[IVX]+|one|two|three|four)\b", re.I)
_VAGUE = re.compile(r"situation requires|as (?:needed|required|appropriate|necessary)|when (?:needed|necessary|appropriate)|"
                    r"if (?:needed|necessary|required)|at (?:its|their|his|her) discretion|when deemed|as the situation", re.I)
_TRIGGER_CLAUSE = re.compile(r"\b(?:when|whenever|if|once|as soon as|on (?:the )?(?:first )?(?:forecast|detection|report|alarm|notification|receipt|confirmation|warning)|"
                             r"upon|after)\b", re.I)
_DECLARER = re.compile(r"\b(?:declared|activated|raised|called|ordered|issued)\s+by\s+(?:the\s+)?([A-Z][\w\- ,()]+?)(?=\s+(?:when|if|once|on|after|at|within|upon|as soon)\b|[.;,]|$)"
                       r"|\b(?:the\s+)?([A-Z][\w\- ()]+?)\s+(?:declares|activates|may declare|will declare|shall declare)\s+(?:the\s+|each\s+)?(?:Level|Stage|level|activation)", re.M)
_AGREEMENT_ID = re.compile(r"\b(?!PLN-|RSK-|AST-|RES-|SA-)[A-Z]{2,6}(?:-[A-Z0-9]{2,8}){1,4}-\d{2,4}(?:-\d{1,4})?\b")
_INVENTORY_ID = re.compile(r"\bRES-\d{3,5}\b")
_INVENTORY_RANGE = re.compile(r"\b(RES-(\d{3,5}))\s*(?:to|-|–|through)\s*(RES-(\d{3,5}))\b")
_ASSET_ID = re.compile(r"\bAST-\d{4}\b")
_LEAD_TIME = re.compile(r"\b(?:D|H|T)\s?-\s?\d+\b|\b\d+\s*(?:hours?|days?|minutes?)\s+(?:before|ahead|prior)\b|"
                        r"\bwithin\s+\d+\s*(?:hours?|minutes?|days?)\b|\bby\s+[DH]-\d+\b|\bat\s+[DH]-\d+\b", re.I)
_MUTUAL_AID = re.compile(r"mutual[- ]aid|neighbou?ring\s+[\w\s]{0,30}?(?:authorit|utilit|cit|emirate|municipal|service|hospital|force)|"
                         r"outside (?:help|support|assistance)|external (?:support|assistance|teams)", re.I)

# Hazard lexicon: hazard key -> words that signal it. Used for the scenario check (2.1)
# and to infer whether a hazard can be forecast (7.1) when no context is supplied.
HAZARDS: dict[str, dict[str, Any]] = {
    "heat":      {"words": ["extreme heat", "heatwave", "heat wave", "heat event", "high temperature", "°c", "hot spell", "degrees", "temperature", "heat"], "forecastable": True},
    "flood":     {"words": ["flood", "flooding", "flash flood", "wadi", "heavy rain", "rainfall", "rainwater", "storm surge", "inundation"], "forecastable": True},
    "dust":      {"words": ["dust storm", "sandstorm", "sand storm", "airborne dust", "dust"], "forecastable": True},
    "fog":       {"words": ["fog", "low visibility", "visibility"], "forecastable": True},
    "storm":     {"words": ["tropical storm", "cyclone", "high wind", "storm", "shamal", "high seas", "winds"], "forecastable": True},
    "epidemic":  {"words": ["epidemic", "pandemic", "outbreak", "infectious disease", "influenza", "virus", "dengue", "cholera", "measles", "transmitted"], "forecastable": True},
    "algal":     {"words": ["algal bloom", "red tide", "harmful algal"], "forecastable": True},
    "seismic":   {"words": ["earthquake", "seismic", "tremor", "aftershock", "quake"], "forecastable": False},
    "chemical":  {"words": ["chemical release", "hazardous material", "hazmat", "toxic", "gas leak", "ammonia", "chlorine"], "forecastable": False},
    "oil":       {"words": ["oil spill", "oil slick", "crude"], "forecastable": False},
    "fuel":      {"words": ["fuel shortage", "fuel supply", "fuel", "gasoline", "diesel", "petrol"], "forecastable": False},
    "power":     {"words": ["power outage", "grid outage", "blackout", "loss of power", "power failure", "grid", "generation", "transmission", "substation"], "forecastable": False},
    "telecom":   {"words": ["telecommunications", "telecom", "network outage", "communications outage", "mobile network", "core network"], "forecastable": False},
    "water":     {"words": ["desalination", "water supply", "drinking water", "intake", "water shortage"], "forecastable": False},
    "pump":      {"words": ["pump station", "pumping station", "pump failure"], "forecastable": False},
    "fire":      {"words": ["fire", "wildfire", "blaze"], "forecastable": False},
    "aviation":  {"words": ["aircraft", "airport", "air crash", "aviation"], "forecastable": False},
    "port":      {"words": ["port", "vessel", "harbour", "ship"], "forecastable": False},
    "cyber":     {"words": ["cyber", "ransomware", "malware"], "forecastable": False},
    "hospital":  {"words": ["mass casualty", "mass-casualty", "hospital surge", "patient surge", "surge of patients", "patients", "hospital"], "forecastable": False},
}
# Risk-ID codes seen in the pack, mapped to hazard keys (unknown codes fall back to the title).
RISK_CODES = {"HEAT": "heat", "FLD": "flood", "SND": "dust", "FOG": "fog", "EPI": "epidemic", "SEI": "seismic",
              "CHM": "chemical", "OIL": "oil", "FUE": "fuel", "PWR": "power", "TEL": "telecom", "WTR": "water",
              "PMP": "pump", "AIR": "aviation", "PRT": "port", "HLT": "hospital", "DST": "dust", "STM": "storm",
              "FIR": "fire", "CYB": "cyber"}


def hazard_hits(text: str) -> dict[str, int]:
    t = " " + normalise(text) + " "
    t = re.sub(r"\b[a-z]{2,4}-[a-z]{2,5}-\d{2,4}\b", " ", t)  # identifiers such as RSK-HEAT-002 are not hazard words
    hits = {}
    for key, h in HAZARDS.items():
        n = 0
        for w in h["words"]:
            n += len(re.findall(r"(?<![a-z])" + re.escape(w) + r"(?![a-z])", t))
        if n:
            hits[key] = n
    return hits


@dataclass
class Finding:
    criterion: str
    check: str
    message: str
    score: int | None = None          # fixed by code
    max_score: int | None = None      # cap
    min_score: int | None = None      # floor (code has proven at least this)
    auto_fail: bool = False           # found in the text
    section_ref: str | None = None
    quote: str | None = None
    facts: list[str] = field(default_factory=list)


@dataclass
class CheckReport:
    findings: list[Finding] = field(default_factory=list)
    resource_flags: list[dict] = field(default_factory=list)
    facility_flags: list[dict] = field(default_factory=list)
    facility_notes: list[dict] = field(default_factory=list)
    relied_on: list[dict] = field(default_factory=list)
    context: dict[str, Any] = field(default_factory=dict)
    facts: dict[str, list[str]] = field(default_factory=dict)  # criterion -> facts for judges
    log: list[str] = field(default_factory=list)

    def for_criterion(self, cid: str) -> list[Finding]:
        return [f for f in self.findings if f.criterion == cid]

    def add(self, f: Finding) -> None:
        self.findings.append(f)
        if f.facts:
            self.facts.setdefault(f.criterion, []).extend(f.facts)

    def fact(self, cid: str, text: str) -> None:
        self.facts.setdefault(cid, []).append(text)


# ----------------------------------------------------------------------------
# individual checks
# ----------------------------------------------------------------------------

def _all_sentences(plan: Plan, lang: str = "en") -> list[tuple[str, str]]:
    lang = lang if lang in plan.versions else plan.primary_lang
    out = []
    for b in plan.blocks(lang):
        for s in sentences(b["text"]):
            out.append((b["ref"], s))
    return out


_LEVEL_DECL = re.compile(
    r"\b(?:Level|Stage|Tier)\s*(?:\d+|[IVX]+|one|two|three|four)\b[^.;]{0,80}?\b(?:is|are|will be|shall be)\s+(?:declared|activated|raised|called|invoked)"
    r"|\b(?:declares?|activates?|may declare|will declare|shall declare|raises?)\s+(?:the\s+|each\s+)?(?:Level|Stage|Tier|level|activation level)", re.I)


def _level_sentences(plan: Plan) -> list[tuple[str, str]]:
    """Sentences in which an activation level is declared (not merely mentioned)."""
    return [(r, s) for r, s in _all_sentences(plan) if _LEVEL_DECL.search(s)]


_COND_WORDS = re.compile(r"\b(?:when|whenever|if|once|where|while|as soon as|upon|after|on (?:reaching|receipt|detection|the first)|"
                         r"at (?:a|the|any)?\s*(?:forecast|level|threshold|reading|temperature|depth|rate)|above|below|exceeds?|exceeding|"
                         r"reaches?|falls?|rises?|drops?|forecasts?|detected|reported|reports? of|threshold)\b", re.I)


def _without_levels(s: str) -> str:
    return _LEVEL_RE.sub(" ", s)


def check_triggers(plan: Plan, rep: CheckReport) -> None:
    """3.2: a trigger for each level. Found automatic fail only on very strong evidence:
    levels are declared, and no level-declaration sentence anywhere in the plan carries a
    number (other than the level number) or any condition word at all — or only vague
    wording ("when the situation requires")."""
    if "en" not in plan.versions:
        return  # English patterns; an Arabic-only plan is left to the judges
    lv = _level_sentences(plan)
    if not lv:
        rep.fact("3.2", "Code found no sentence that declares or activates a numbered level.")
        return
    quantified, conditioned, vague = [], [], []
    for ref, s in lv:
        rest = _without_levels(s)
        has_num = bool(re.search(r"\d", rest))
        has_cond = bool(_COND_WORDS.search(rest))
        if _VAGUE.search(rest) and not has_num:
            vague.append((ref, s))
            continue
        if has_num and has_cond:
            quantified.append((ref, s))
        if has_num or has_cond:
            conditioned.append((ref, s))
    levels = sorted({m.group(1).lower() for _, s in lv for m in _LEVEL_RE.finditer(s)})
    rep.fact("3.2", f"Code found {len(lv)} level-declaration sentences covering levels {', '.join(levels)}; "
                    f"{len(conditioned)} carry a trigger condition, {len(quantified)} of them quantified"
                    + (f"; {len(vague)} only vague ('when the situation requires')" if vague else "") + ".")
    if not conditioned:
        # Before failing, look wider: a trigger may sit in its own sentence ("Triggers: Level 1
        # at a forecast maximum of 46 °C") or in the activation section rather than the
        # declaring sentence.
        # A level tied to a measured threshold: "Level N ... when/if/above/at a forecast ... 46 °C".
        measure = (r"\d[\d,.]*\s*(?:°|%|mm\b|cm\b|m\b|km\b|knots|kt\b|hours? of|per (?:day|hour)|people|persons|patients|"
                   r"attendances|cases|metres|meters|m3|m³|litres|ppm|mg|µg|psi|bar\b|MW|kV|degrees|or more|or less|and above)")
        tied = re.compile(r"\b(?:Level|Stage|Tier)\s*(?:\d+|[IVX]+|one|two|three|four)\b[^.;]{0,100}?"
                          r"\b(?:when|whenever|if|once|where|above|below|exceeds?|exceeding|reaches?|falls?|rises?|drops?|on reaching|"
                          r"at (?:a|an|the)?\s*(?:forecast|measured|recorded|reading|level of|rate of|depth of))\b"
                          r"[^.;]{0,80}?" + measure, re.I)
        for ref2, s2 in _all_sentences(plan):
            if tied.search(s2) and not _VAGUE.search(s2):
                conditioned.append((ref2, s2))
    if not conditioned:
        ref, s = (vague or lv)[0]
        rep.add(Finding("3.2", "triggers", "No defined trigger: levels are declared, but no level has a trigger condition"
                        + (" (only vague wording)" if vague else ""), max_score=0 if not vague else 1, auto_fail=True,
                        section_ref=ref, quote=s))


_DECLARER_CI = re.compile(r"\b(?:declared|activated|raised|called|ordered|issued|invoked)\s+(?:\w+ly\s+)?by\s+(?:the\s+)?([\w][\w\- ,()]+?)"
                          r"(?=\s+(?:when|if|once|on|after|at|within|upon|as soon|where|for)\b|[.;,]|$)", re.I)
_DECLARES_CI = re.compile(r"\b(?:the\s+)?([\w][\w\- ()]{2,80}?)\s+(?:declares|activates|may declare|will declare|shall declare|decides)\s+"
                          r"(?:the\s+|each\s+|an?\s+)?(?:level|stage|activation)", re.I)


def check_declarers(plan: Plan, rep: CheckReport) -> None:
    """3.3: who declares each level. Found automatic fail only when no level-declaration
    sentence names anyone at all (no "by ...", no "<someone> declares")."""
    if "en" not in plan.versions:
        return  # English patterns; an Arabic-only plan is left to the judges
    lv = _level_sentences(plan)
    names = []
    for ref, s in lv:
        for m in list(_DECLARER_CI.finditer(s)) + list(_DECLARES_CI.finditer(s)):
            who = m.group(1).strip()
            if who and not _LEVEL_RE.fullmatch(who):
                names.append((ref, who, s))
    if lv:
        levels = sorted({m.group(1).lower() for _, s in lv for m in _LEVEL_RE.finditer(s)})
        with_decl = sorted({m.group(1).lower() for _, _, s in names for m in _LEVEL_RE.finditer(s)})
        rep.fact("3.3", f"Code found {len(levels)} declared level(s) ({', '.join(levels)}); a declarer is named in the sentences for "
                        f"level(s) {', '.join(with_decl) or 'none'}: " + ("; ".join(sorted({w for _, w, _ in names})) if names else "nobody") + ".")
    act = {b["ref"] for b in plan.blocks("en") if re.search(r"activation|trigger|levels?|declar", b["heading"], re.I)}
    declaring_positions = [s for r, s in _all_sentences(plan)
                           if re.search(r"\bdeclar(?:es?|ed|ing)\b[^.;]{0,40}\b(?:level|stage|tier)s?\b|\b(?:level|stage)s?\b[^.;]{0,60}\bdeclared\b|\bdecision to declare\b|\bdeclaring authority\b", s, re.I)
                           and re.search(rf"\b(?:{POSITION_WORDS})\b", s, re.I)]
    if lv and not names and not declaring_positions:
        ref, s = lv[0]
        rep.add(Finding("3.3", "declarers", "No one is named as declaring any level", max_score=0, auto_fail=True,
                        section_ref=ref, quote=s))
    elif names and not any(re.search(rf"\b(?:{POSITION_WORDS})\b", w, re.I) for _, w, _ in names):
        rep.add(Finding("3.3", "declarers", "Only organisations are named as declaring; no position", max_score=1,
                        section_ref=names[0][0], quote=names[0][2]))


def check_owner(plan: Plan, rep: CheckReport) -> None:
    """10.1: a named owner. Found automatic fail when the owner field is empty and the text names none."""
    owner = plan.get("owner")
    text_owner = [(r, s) for r, s in _all_sentences(plan) if re.search(r"\bplan owner\b|\bowner of (?:this|the) plan\b|\bowned by\b", s, re.I)]
    if owner:
        rep.fact("10.1", f"Owner field: {owner}.")
        if not re.search(POSITION_WORDS, owner, re.I):
            rep.fact("10.1", "Code note: the owner field may name an organisation rather than a position.")
    elif text_owner:
        rep.fact("10.1", "Owner field is empty, but the text names an owner.")
    else:
        rep.add(Finding("10.1", "owner", "No named owner: the owner field is empty and no section names one",
                        score=0, auto_fail=True))


def check_expiry(plan: Plan, rep: CheckReport) -> None:
    """10.2: an expiry date. Found automatic fail when the field is empty and the text gives no expiry date."""
    exp = plan.get("expiry")
    exp_sent = [(r, s) for r, s in _all_sentences(plan)
                if re.search(r"\bexpir|\bvalid until\b|\bin force until\b", s, re.I) and re.search(r"\b(19|20)\d{2}\b", s)
                and re.search(r"\bplan\b", s, re.I) and not _AGREEMENT_ID.search(s)]
    review_triggers = [(r, s) for r, s in _all_sentences(plan) if re.search(r"\breview", s, re.I)
                       and re.search(r"\bafter\b|\bfollowing\b|\bearlier\b|\bwhen(?:ever)?\b|\bon (?:any|each|every)\b|\btriggers?\b|\bif\b|\bany (?:activation|exercise|change)", s, re.I)]
    if exp:
        rep.fact("10.2", f"Expiry field: {exp}." + (" Review triggers are stated." if review_triggers else " Code found no review triggers."))
        if not review_triggers and "en" in plan.versions:
            rep.add(Finding("10.2", "expiry", "Expiry date set, but code found no review triggers", max_score=2))
    elif exp_sent:
        r, s = exp_sent[0]
        rep.fact("10.2", f"Expiry field is empty; Section {r} states an expiry.")
    else:
        rep.add(Finding("10.2", "expiry", "No expiry date: the expiry field is empty and no section states one",
                        max_score=1, auto_fail=True))


def check_inventory(plan: Plan, inventory: list[dict], rep: CheckReport) -> None:
    """5.1: every cited inventory ID must exist. Found automatic fail only when a plan cites an
    ID that does not exist (rubric scoring note)."""
    inv = {r["resource_id"]: r for r in inventory}
    cited: dict[str, tuple[str, str]] = {}
    for ref, s in _all_sentences(plan):
        for m in _INVENTORY_RANGE.finditer(s):
            a, b = int(m.group(2)), int(m.group(4))
            width = len(m.group(2))
            if 0 <= b - a <= 50:
                for n in range(a, b + 1):
                    cited.setdefault(f"RES-{n:0{width}d}", (ref, s))
        for m in _INVENTORY_ID.finditer(s):
            cited.setdefault(m.group(0), (ref, s))
    missing = {k: v for k, v in cited.items() if k not in inv}
    if not cited:
        rep.fact("5.1", "Code found no inventory record ID (RES-####) cited anywhere in the plan.")
        return
    parts = []
    for rid in sorted(cited):
        if rid in inv:
            r = inv[rid]
            parts.append(f"{rid} exists: {r.get('type')}, {r.get('quantity')} {r.get('unit')}, readiness {r.get('readiness')}, verified {r.get('last_verified')}")
        else:
            parts.append(f"{rid} DOES NOT EXIST in the inventory")
    rep.fact("5.1", "Inventory IDs cited by the plan, checked by code: " + "; ".join(parts) + ".")
    rep.facts.setdefault("5.2", []).append(rep.facts["5.1"][-1])
    rep.facts.setdefault("5.3", []).append(rep.facts["5.1"][-1])
    if missing:
        rid, (ref, s) = sorted(missing.items())[0]
        rep.add(Finding("5.1", "inventory", f"Cites inventory record(s) {', '.join(sorted(missing))} that do not exist",
                        max_score=3, auto_fail=True, section_ref=ref, quote=rid))


_UNIT_ALIASES = [
    (r"m(?:3|³)\s*(?:per|/)\s*day|cubic met(?:re|er)s? (?:per|a) day", "m3/day"),
    (r"lit(?:re|er)s?\b", "litre"), (r"\bunits?\b", "unit"), (r"\bsites?\b", "site"), (r"\bbeds?\b", "bed"),
    (r"\bteams?\b", "team"), (r"\bvehicles?\b", "vehicle"), (r"\bgenerators?\b", "unit"), (r"\bpumps?\b", "unit"),
    (r"\btankers?\b", "tanker"), (r"\bcentres?\b|\bcenters?\b", "site"), (r"\bpeople\b|\bpersons?\b", "person"),
]


def _unit(text: str) -> str | None:
    for pat, u in _UNIT_ALIASES:
        if re.search(pat, text, re.I):
            return u
    return None


def check_resource_claims(plan: Plan, inventory: list[dict], rep: CheckReport) -> None:
    """Resource arithmetic, by code: when a sentence claims a quantity and cites inventory
    records for it, the cited records must add up to at least the claim (same unit), and
    should be ready. A shortfall the plan does not state is raised as a resource flag for
    the reviewer and a fact for the judges (5.2/5.3). It does not change any score."""
    inv = {r["resource_id"]: r for r in inventory}
    for ref, s in _all_sentences(plan):
        ids: list[str] = []
        for m in _INVENTORY_RANGE.finditer(s):
            a, b = int(m.group(2)), int(m.group(4))
            if 0 <= b - a <= 50:
                ids += [f"RES-{n:0{len(m.group(2))}d}" for n in range(a, b + 1)]
        ids += [x for x in _INVENTORY_ID.findall(s) if x not in ids]
        ids = [i for i in ids if i in inv]
        if not ids:
            continue
        # The claimed quantity: the first number+unit before the inventory citation.
        head = s[: s.find(ids[0]) if ids[0] in s else len(s)]
        head = re.split(r"\b(?:inventory|record|RES-)", head)[0]
        # Prefer the stated available quantity ("need 12, available 8"): a declared shortfall is honest.
        m = re.search(r"\bavailable\s*:?\s*(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s*([^\d(;,]{0,25})", head, re.I) or \
            re.search(r"(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s*([^\d(;,]{0,25})", head)
        if not m or re.match(r"\s*(?:hours?|days?|minutes?|weeks?|months?|years?|%|per cent|km\b)", m.group(2), re.I):
            continue
        claimed = float(m.group(1).replace(",", ""))
        label = head[: m.start()].split(":")[-1] if ":" in head[: m.start()] else ""
        unit = _unit(m.group(2)) or _unit(label)
        recs = [inv[i] for i in ids]
        same = [r for r in recs if _unit(str(r.get("unit", ""))) == unit or str(r.get("unit")).lower() == (unit or "")]
        if not unit or not same or len(same) != len(recs):
            continue
        total = sum(float(r.get("quantity") or 0) for r in same)
        ready = sum(float(r.get("quantity") or 0) for r in same if r.get("readiness") == "ready")
        not_ready = [r["resource_id"] + f" ({r.get('readiness')})" for r in same if r.get("readiness") != "ready"]
        if claimed > total * 1.01:
            rep.resource_flags.append({"section_ref": ref, "claim": m.group(0).strip(), "claimed": claimed, "unit": unit,
                                       "records": ids, "records_total": total, "records_ready_total": ready,
                                       "not_ready": not_ready, "sentence": s})
            msg = (f"Section {ref} claims {claimed:,.0f} {unit} from {', '.join(ids)}, but those inventory records add up to "
                   f"{total:,.0f} {unit} ({ready:,.0f} ready" + (f"; not ready: {', '.join(not_ready)}" if not_ready else "") + ").")
            for cid in ("5.1", "5.2", "5.3"):
                rep.fact(cid, "Resource arithmetic by code: " + msg)
            rep.log.append("resource flag: " + msg)
        elif not_ready:
            rep.fact("5.2", f"Section {ref} relies on {', '.join(not_ready)} — not fully ready in the inventory.")


def check_mutual_aid(plan: Plan, rep: CheckReport) -> bool:
    """9.2: mutual aid relied on with no agreement is a found automatic fail.

    A mutual-aid reliance counts as covered when its own section (or the plan anywhere,
    tied to mutual-aid wording) cites an agreement reference or names an agreement. It is a
    found automatic fail only when the plan relies on mutual aid and nowhere ties it to an
    agreement — or says outright that no agreement is in place. A bare list label such as
    "Supplier and mutual-aid agreements" is not reliance.
    Returns whether the plan relies on outside help (context when none is supplied)."""
    relies = False
    unagreed, agreed, denied = [], [], []
    blocks = plan.blocks("en" if "en" in plan.versions else None)
    for b in blocks:
        sents = sentences(b["text"])
        for si, s in enumerate(sents):
            # An agreement cited in the next two sentences of the same section covers this reliance
            # ("…surge nurses from neighbouring authorities. They come under agreement MAA-…").
            following = " ".join(sents[si + 1: si + 3])
            follow_has = bool(_AGREEMENT_ID.search(following)) and bool(re.search(r"\bagreement|arrangement|under\b", following, re.I))
            for c in clauses(s):
                if not _MUTUAL_AID.search(c):
                    if re.search(r"\b(?:supplier|contracted|contractor|under agreement|supply agreement|hire|rental)\b", c, re.I):
                        relies = True
                    continue
                if re.search(r"not rel(?:y|ied)|\bno\s+(?:need|reliance)\b", c, re.I):
                    continue
                if len(c.split()) < 6 and re.search(r"agreements?$", c.strip(), re.I):
                    continue  # a heading-style label, not a reliance
                relies = True
                if not _AGREEMENT_ID.search(c) and re.search(
                        r"\bno\s+(?:mutual[- ]aid\s+|written\s+|formal\s+|signed\s+)?(?:agreement|arrangement)s?\s+(?:is|are|has been|have been|exists?|in place|yet)|"
                        r"\bwithout\s+(?:an?\s+|any\s+)?(?:mutual[- ]aid\s+|written\s+|formal\s+|signed\s+)?(?:agreement|arrangement)|"
                        r"\bnot\s+(?:yet\s+)?covered\s+by\s+(?:an?\s+|any\s+)?(?:agreement|arrangement)|"
                        r"\b(?:agreement|arrangement)\s+(?:is|has)\s+(?:not|yet to be)\s+(?:been\s+)?(?:signed|agreed|in place)", c, re.I):
                    denied.append((b["ref"], c))
                elif _AGREEMENT_ID.search(c) or re.search(r"\b(?:agreement|arrangement|memorandum|MoU|protocol|compact)\b", c, re.I):
                    agreed.append((b["ref"], c))
                elif follow_has:
                    agreed.append((b["ref"], c))
                else:
                    unagreed.append((b["ref"], c))
    # A mutual-aid agreement reference anywhere in the plan (e.g. listed in Annex B) covers a
    # reliance stated elsewhere without one.
    plan_text = plan.full_text("en" if "en" in plan.versions else None)
    if unagreed and (re.search(r"\bMAA-[A-Z0-9-]+", plan_text) or re.search(r"mutual[- ]aid agreement\s+[A-Z]{2,}-", plan_text, re.I)):
        agreed.append((unagreed[0][0], "plan-wide mutual-aid agreement reference"))
    if denied:
        ref, c = denied[0]
        rep.add(Finding("9.2", "mutual_aid", "Mutual aid with no agreement: the plan says no agreement is in place",
                        auto_fail=True, section_ref=ref, quote=c))
    elif unagreed and not agreed:
        ref, c = unagreed[0]
        rep.add(Finding("9.2", "mutual_aid", "Mutual aid with no agreement: the plan relies on mutual aid without naming an agreement",
                        auto_fail=True, section_ref=ref, quote=c))
    elif unagreed:
        rep.fact("9.2", f"Code note: Section {unagreed[0][0]} relies on mutual aid without citing an agreement there; "
                        f"an agreement is cited in Section {agreed[0][0]}.")
    return relies


def check_positions(plan: Plan, rep: CheckReport) -> None:
    """4.3: roles held by positions. Caps 4.3 at 1 when the plan names (almost) no positions.
    English position words only: an Arabic-only plan is left to the judges."""
    if "en" not in plan.versions:
        return
    text = plan.full_text("en")
    pos = {m.group(0) for m in _POSITION_RE.finditer(text)}
    hits = len(_POSITION_RE.findall(text))
    rep.fact("4.3", f"Code counted {hits} mentions of position titles ({len(pos)} distinct role words).")
    if hits <= 3:
        rep.add(Finding("4.3", "positions", "Roles are assigned to organisations only: the plan names almost no positions",
                        max_score=1))
        rep.add(Finding("4.4", "positions", "No positions, so no deputies for key positions can be named", max_score=1))


_ORG_WORDS = r"Municipality|Authority|Office|Company|Utility|Police|Civil Defence|Hospital|Hospitals|Centre|Service|Ministry|Department|Directorate|Council|Operator|Port|Airport|Team|Cell|Unit|Agency|Corporation|Station"
_ACTION_VERBS = re.compile(r"\b(?:orders?|opens?|prepares?|checks?|briefs?|issues?|deploys?|tops? up|places?|confirms?|closes?|moves?|"
                           r"pre-positions?|stocks?|tests?|evacuat\w*|warns?|sends?|starts?|activates?|postpones?|brings?|raises?|"
                           r"alerts?|notif\w+|inspects?|clears?|fills?|secures?|stages?|positions?|recalls?|cancels?|suspends?|reduces?|increases?|"
                           r"distributes?|publishes?|contacts?|calls?|arranges?|readies|readys?|restricts?|lowers?|shuts?|switches?)\b", re.I)


def check_preimpact(plan: Plan, rep: CheckReport, forecastable: bool) -> None:
    """7.1: pre-impact actions where the hazard can be forecast. Found automatic fail only
    when the forecastable plan's pre-impact phase holds no concrete action at all: no
    sentence with an action verb and an actor (a position or an organisation) or a lead time."""
    if "en" not in plan.versions:
        rep.fact("7.1", "Arabic-only plan: pre-impact actions are judged by the panel.")
        return
    blocks = plan.blocks("en")
    pre = [b for b in blocks if re.search(r"pre-impact|pre-event|phase 1\b|forecast|(?:watch|alert|warning)\s+phase|phase[^.]*\b(?:watch|alert|warning)\b", b["heading"], re.I)]
    concrete = []
    for b in pre:
        for s in sentences(b["text"]):
            actor = _POSITION_RE.search(s) or re.search(rf"\b(?:{_ORG_WORDS})\b", s) or re.search(r"\b(?:the )?[A-Z][a-z]+(?: [A-Z][a-z]+)+\b", s[1:])
            if _LEAD_TIME.search(s) or (_ACTION_VERBS.search(s) and actor and not (_VAGUE.search(s) and not _LEAD_TIME.search(s))):
                concrete.append((b["ref"], s))
    if not forecastable:
        rep.fact("7.1", "Code treats this hazard as one that cannot be forecast; score 7.1 on the first actions after an alarm or first report (rubric scoring note). No 7.1 automatic fail applies.")
        return
    rep.fact("7.1", f"Hazard can be forecast. Code found {len(pre)} pre-impact/phase-1 section(s) and {len(concrete)} concrete pre-impact action sentence(s) with an actor or lead time.")
    if pre and not concrete:
        b = pre[0]
        rep.add(Finding("7.1", "pre_impact", "A forecastable hazard with no pre-impact actions: the pre-impact phase lists no concrete action",
                        max_score=1, auto_fail=True, section_ref=b["ref"], quote=sentences(b["text"])[0] if b["text"] else None))
    elif not pre and not any(_LEAD_TIME.search(s) and re.search(r"before|ahead|D-\d|forecast", s, re.I) for _, s in _all_sentences(plan)):
        rep.fact("7.1", "Code found no pre-impact section and no forecast-linked action anywhere.")


def check_scenario(plan: Plan, rep: CheckReport) -> str | None:
    """2.1: the plan must answer the scenario registered for its risk.

    The registered hazard is read from the plan title (the risk register entry's name) and,
    failing that, the risk-ID code. The described hazard is the scope's "Hazard:" statement
    (or the first scope sentence). Found automatic fail only when both are recognised and
    share no hazard (or closely related hazard) at all — e.g. an Extreme Heat plan whose
    scope describes a dust storm."""
    risk_id = plan.get("risk_id") or ""
    code = risk_id.split("-")[1] if risk_id.count("-") >= 2 else None
    title_hits = hazard_hits(plan.get("title_en") or "")
    registered_set = set(title_hits) or ({RISK_CODES[code]} if code in RISK_CODES else set())
    registered = (max(title_hits, key=title_hits.get) if title_hits else RISK_CODES.get(code or ""))
    en = "en" if "en" in plan.versions else plan.primary_lang
    blocks = plan.blocks(en)
    scope = [b for b in blocks if re.search(r"scope|scenario", b["heading"], re.I)] or blocks[1:2]
    hazard_stmt, src = "", (scope[0] if scope else blocks[0])
    for b in scope:
        m = re.search(r"Hazards?:\s*([^.]+)\.", b["text"])
        if m:
            hazard_stmt, src = m.group(1), b
            break
    desc = hazard_stmt or (sentences(src["text"])[0] if src["text"] else "")
    hits = hazard_hits(desc)
    rep.context["registered_hazard"] = registered
    rep.context["described_hazards"] = hits
    if not registered_set:
        rep.fact("2.1", f"Code could not map risk {risk_id} or the title to a hazard; judges decide scenario fit.")
        return registered
    rep.fact("2.1", f"Code reads the registered hazard from the title/risk ID as {sorted(registered_set)}; the scope's hazard statement "
                    f"mentions {sorted(hits) or 'no recognised hazard'}.")
    related = {"dust": {"storm", "fog"}, "storm": {"dust", "flood", "fog"}, "flood": {"storm"}, "fog": {"dust", "storm"},
               "water": {"algal", "pump"}, "algal": {"water"}, "pump": {"water", "power", "flood"},
               "hospital": {"epidemic", "heat", "flood", "power", "water"}, "power": {"heat"}, "fuel": {"oil", "chemical", "fire"},
               "oil": {"fuel", "port"}, "chemical": {"fire", "fuel"}, "port": {"storm", "oil"}, "aviation": {"dust", "fog", "storm"},
               "heat": set()}
    near = set(registered_set)
    for r in registered_set:
        near |= related.get(r, set())
    # Strong evidence only: the registered hazard (or a close relative) must also be absent
    # from the whole purpose and scope text, not just from the hazard statement.
    purpose = [b for b in blocks if re.search(r"purpose", b["heading"], re.I)] or blocks[:1]
    wider = hazard_hits(" ".join(b["text"] for b in purpose + scope))
    # An explicit "Hazard:" statement is decisive; without one, the registered hazard must also
    # be absent from the whole purpose and scope text before code calls it a different scenario.
    # Consequence-type plans (a hospital surge, a water or power outage...) are caused by other
    # hazards by nature, so their hazard statement alone is never decisive.
    consequence = {"hospital", "water", "power", "telecom", "pump", "fuel", "port", "aviation"}
    decisive = bool(hazard_stmt) and not (set(registered_set) & consequence)
    if hits and not (set(hits) & near) and (decisive or not (set(wider) & set(registered_set))):
        quote = hazard_stmt.strip() if hazard_stmt else desc
        rep.add(Finding("2.1", "scenario", f"It covers a different scenario: risk {risk_id} ('{plan.get('title_en')}') is "
                        f"{'/'.join(sorted(registered_set))}, but the scope describes {', '.join(sorted(hits))}",
                        max_score=1, auto_fail=True, section_ref=src["ref"], quote=quote))
    return registered


def infer_forecastable(registered: str | None, plan: Plan) -> bool:
    """Used only when the caller supplies no context. A plan that itself plans a forecast or
    pre-impact phase is treated as facing a forecastable hazard (e.g. an algal bloom
    drifting toward a desalination intake)."""
    if any(re.search(r"pre-impact|forecast", b["heading"], re.I) for b in plan.blocks()):
        return True
    if registered and registered in HAZARDS:
        return bool(HAZARDS[registered]["forecastable"])
    t = (plan.get("title_en") or "") + " " + " ".join(b["text"] for b in plan.blocks()[:2])
    hits = hazard_hits(t)
    if hits:
        return bool(HAZARDS[max(hits, key=hits.get)]["forecastable"])
    return True  # unknown: be strict, the 7.1 fail can still only fire on a clear absence


def check_facilities(plan: Plan, links: list[dict], reg: FacilityRegistry, rep: CheckReport) -> None:
    """Facility claims (flags) and 8.4 relied-on facilities named in the text."""
    flags, notes = reg.check_links(links)
    rep.facility_flags = flags
    rep.facility_notes = notes
    relied = reg.relied_on(links)
    rep.relied_on = relied
    text = normalise(plan.full_text("en" if "en" in plan.versions else None))
    unnamed = []
    for f in relied:
        named = (f["asset_id"].lower() in text or (f.get("name_en") and normalise(f["name_en"]) in text)
                 or (f.get("name_ar") and any(normalise(f["name_ar"]) in normalise(plan.full_text(l)) for l in plan.versions)))
        f["named_in_plan"] = bool(named)
        if not named:
            unnamed.append(f)
    if relied:
        desc = "; ".join(f"{f['asset_id']} {f.get('name_en') or '?'}: current score {f.get('score')} ({f.get('band')}, as of "
                         f"{(f.get('computed_at') or '')[:10]}), {'named' if f['named_in_plan'] else 'NOT named'} in the plan"
                         for f in relied)
        rep.fact("8.4", "Facilities this plan relies on (from its plan links), checked by code: " + desc + ".")
        rep.fact("8.3", "Facilities relied on: " + ", ".join(f["asset_id"] for f in relied) + ".")
    if unnamed:
        # Name matching cannot be exhaustive ("Substations A and B"), so code does not fail the
        # plan here: it tells the judges and the reviewer, who decide.
        rep.fact("8.4", "Code could not find these relied-on facilities named in the plan text (by ID or name): "
                 + ", ".join(f"{f['asset_id']} {f.get('name_en') or ''}".strip() for f in unnamed) + ". Check before scoring 2 or more.")
        rep.log.append("8.4: relied-on facilities not found by name: " + ", ".join(f["asset_id"] for f in unnamed))
    for fl in flags:
        rep.log.append(f"facility flag: section {fl['section_ref']} claims {fl['claim']['field']} = {fl['claim']['value']}, record says {fl['record_value']}")


def check_bilingual(plan: Plan, rep: CheckReport) -> None:
    """10.4: Arabic and English consistency, by code. One language -> 0 (rubric note).
    Both -> compare every number section by section; any difference -> 1 at most."""
    if not ("en" in plan.versions and "ar" in plan.versions):
        rep.add(Finding("10.4", "bilingual", "Only one language version exists", score=0))
        return
    en = {b["ref"]: b for b in plan.blocks("en")}
    ar = {b["ref"]: b for b in plan.blocks("ar")}
    diffs = []
    for ref in sorted(set(en) | set(ar)):
        if ref not in en or ref not in ar:
            diffs.append((ref, "section present in one language only", None))
            continue
        ne, na = numbers(en[ref]["text"]), numbers(ar[ref]["text"])
        from collections import Counter
        ce, ca = Counter(ne), Counter(na)
        only_en, only_ar = list((ce - ca).elements()), list((ca - ce).elements())
        # Small whole numbers (< 10) are often written as words in Arabic ("the third level"),
        # so a small number present on one side only is not a contradiction. A number that
        # is *replaced* by a different one, or any larger number missing, is.
        def significant(xs):
            return [x for x in xs if not (x.isdigit() and int(x) < 10)]
        substituted = bool(only_en and only_ar)
        if substituted or significant(only_en) or significant(only_ar):
            diffs.append((ref, f"English has {only_en or 'nothing extra'}, Arabic has {only_ar or 'nothing extra'}", only_en))
    for k in ("owner", "expiry", "risk_id", "version"):
        if str(plan.versions["en"].get(k)) != str(plan.versions["ar"].get(k)) and k != "owner":
            diffs.append((k, f"field {k} differs", None))
    if diffs:
        ref, d, _ = diffs[0]
        rep.add(Finding("10.4", "bilingual", "Arabic and English versions differ in numbers: " +
                        "; ".join(f"section {r}: {d}" for r, d, _ in diffs[:6]), max_score=1, section_ref=ref if ref[0].isdigit() or len(ref) == 1 else None))
        rep.context["bilingual_diffs"] = [{"section_ref": r, "detail": d} for r, d, _ in diffs]
    else:
        rep.add(Finding("10.4", "bilingual", "Both language versions exist and every number matches, section by section", min_score=2,
                        facts=["Code compared the Arabic and English versions section by section: every number matches."]))


def check_sections(plan: Plan, rep: CheckReport) -> None:
    """Mandatory layout: 1 General ... 8 Approvals, and annexes. Reported as facts and log lines."""
    present = {b["ref"].split(".")[0] for b in plan.blocks() if b["kind"] == "section"}
    missing = [s for s in "12345678" if s not in present]
    if missing:
        rep.log.append(f"layout: top-level sections missing: {', '.join(missing)}")
    annexes = {b["ref"] for b in plan.blocks() if b["kind"] == "annex"}
    for a, name in (("A", "Contacts"), ("B", "Resources"), ("C", "Facilities relied on"), ("D", "Distribution list")):
        if a not in annexes:
            rep.log.append(f"layout: annex {a} ({name}) missing")
    if "D" not in annexes:
        rep.fact("10.3", "Code found no Annex D (distribution list).")


def check_facts(plan: Plan, rep: CheckReport) -> None:
    """Cheap, verifiable facts passed to the judges (never caps or fails)."""
    sents = _all_sentences(plan)
    blocks = plan.blocks("en" if "en" in plan.versions else None)
    d = next((b for b in blocks if b["kind"] == "annex" and re.search(r"distribution", b["heading"], re.I)), None)
    vh = [s for _, s in sents if re.search(r"version history|version control|\bversion \d", s, re.I)]
    rep.fact("10.3", ("A distribution list annex exists" if d else "Code found no distribution-list annex") +
             (f"; version history/control is stated ({len(re.findall(r'\d+\.\d+(?:-[\w]+)?\s*\(', ' '.join(vh)))} dated versions found)." if vh else "; code found no version history."))
    ex = [s for _, s in sents if re.search(r"\b(?:exercise|drill|tabletop|training)\b", s, re.I)]
    sched = [s for s in ex if re.search(r"\b(?:each|every|annual|yearly|twice|quarterly|next)\b", s, re.I)]
    rep.fact("10.5", f"Code found {len(ex)} sentence(s) about exercises/training; {len(sched)} state a schedule or the next date.")
    sd = [(r, s) for r, s in sents if re.search(r"stand[- ]?down|stands down|demobili", s, re.I)]
    if sd:
        rep.fact("8.2", f"Code found stand-down/demobilisation sentences in section(s) {', '.join(sorted({r for r, _ in sd}))}; judge whether their criteria are measurable.")
    else:
        rep.fact("8.2", "Code found no stand-down or demobilisation sentence.")
    asm = next((b for b in blocks if re.search(r"assumption", b["heading"], re.I)), None)
    if asm:
        items = [x for x in re.split(r"\s*\([a-z]\)\s*", asm["text"]) if len(x.split()) >= 4]
        tested = [x for x in items if re.search(r"tested in|validated|confirmed in|event of", x, re.I) and not re.search(r"\buntested\b", x, re.I)]
        untested = [x for x in items if re.search(r"\buntested\b|not (?:yet )?tested", x, re.I)]
        rep.fact("1.5", f"Section {asm['ref']} lists {len(items)} assumption(s); {len(tested)} cite a test/exercise/event, {len(untested)} are marked untested.")
    else:
        rep.fact("1.5", "Code found no section headed as planning assumptions.")
    aed = sorted({m.group(0) for _, s in sents for m in re.finditer(r"AED\s?[\d.,]+\s?(?:million|thousand|m|k)?", s, re.I)})
    if aed:
        rep.fact("9.1", "Spending limits stated: " + ", ".join(aed) + ".")
    media = [s for _, s in sents if re.search(r"pre-?scripted|media lines?|holding statement", s, re.I)]
    if media:
        rep.fact("6.3", f"Code found {len(media)} sentence(s) about pre-scripted media lines.")


# ----------------------------------------------------------------------------
def run_checks(plan: Plan, links: list[dict], inventory: list[dict], reg: FacilityRegistry,
               context: dict[str, Any] | None = None) -> CheckReport:
    rep = CheckReport()
    registered = check_scenario(plan, rep)
    ctx = dict(context or {})
    if "hazard_forecastable" not in ctx:
        ctx["hazard_forecastable"] = infer_forecastable(registered, plan)
        rep.log.append(f"context: hazard_forecastable inferred = {ctx['hazard_forecastable']}")
    relies = check_mutual_aid(plan, rep)
    if "relies_on_outside_help" not in ctx:
        # Every plan in the sponsor's reference and gold sets is marked as relying on outside
        # help, so the default is True unless the plan says it relies on none.
        explicit_none = any(re.search(r"\b(?:does not|will not|no)\s+(?:rely|need|require)\w*\s+(?:on\s+)?(?:any\s+)?(?:mutual aid|outside|external)", s, re.I)
                            for _, s in _all_sentences(plan))
        ctx["relies_on_outside_help"] = relies or not explicit_none
        rep.log.append(f"context: relies_on_outside_help inferred = {ctx['relies_on_outside_help']} (mutual aid/suppliers found: {relies})")
    rep.context.update(ctx)
    if not ctx.get("relies_on_outside_help"):
        rep.findings = [f for f in rep.findings if not (f.criterion == "9.2" and f.auto_fail)]
    check_sections(plan, rep)
    check_triggers(plan, rep)
    check_declarers(plan, rep)
    check_owner(plan, rep)
    check_expiry(plan, rep)
    check_inventory(plan, inventory, rep)
    check_resource_claims(plan, inventory, rep)
    check_positions(plan, rep)
    check_preimpact(plan, rep, bool(ctx.get("hazard_forecastable")))
    check_facilities(plan, links, reg, rep)
    check_bilingual(plan, rep)
    check_facts(plan, rep)
    return rep
