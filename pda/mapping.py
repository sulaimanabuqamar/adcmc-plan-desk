"""Pipeline step 2 — map each criterion to the plan sections meant to satisfy it.

Keyword search (BM25 over every section and annex, in English and Arabic), boosted by
per-criterion key terms and the standard plan layout. Fully local: no model call and no
network. A criterion with nothing in the plan to point at (no block shares a single
search term with it) scores 0 without any model call.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass

from .adapter import Plan
from .rubric import Rubric
from .textnorm import normalise, tokens

# Key terms per criterion (English stems + Arabic): a boost on top of BM25.
KEY_TERMS: dict[str, list[str]] = {
    "1.1": ["regulation", "law", "decree", "article", "legal", "issued under", "power", "قانون", "لائحة", "مرسوم", "المادة", "تشريع"],
    "1.2": ["standard", "binds", "binding", "guideline", "code of practice", "معيار", "المعيار"],
    "1.3": ["delegat", "power", "authority", "تفويض", "صلاحي"],
    "1.4": ["scope", "area", "population", "time frame", "hazard", "residents", "النطاق", "السكان"],
    "1.5": ["assum", "افتراض"],
    "2.1": ["risk register", "rsk-", "scenario", "risk", "hazard", "سجل المخاطر", "سيناريو"],
    "2.2": ["phase", "unfold", "hours", "days", "stage", "مرحل"],
    "2.3": ["rated", "risk is", "tolerable", "tolerance", "severity", "likelihood", "high", "medium", "low", "مقبول", "تصنيف"],
    "2.4": ["knock-on", "cascad", "compound", "secondary", "also", "متتالي", "مركب"],
    "3.1": ["level", "activation", "مستوى", "تفعيل"],
    "3.2": ["trigger", "when", "threshold", "declared", "level", "محفز", "عند", "عتبة"],
    "3.3": ["declare", "declared", "declaration", "يعلن", "إعلان", "اعلان"],
    "3.4": ["notif", "inform", "communicat", "passed to", "sends", "declaration", "sms", "email", "إبلاغ", "تبليغ"],
    "3.5": ["national", "escalat", "وطني", "تصعيد"],
    "4.1": ["lead", "lead entity", "responsible", "الجهة الرئيسية", "القيادة"],
    "4.2": ["support", "entities", "tasks", "مساند", "مهام"],
    "4.3": ["position", "manager", "officer", "director", "commander", "role", "منصب", "مدير", "ضابط"],
    "4.4": ["deputy", "alternate", "نائب", "بديل"],
    "4.5": ["commit", "resources", "authority to", "may commit", "تخصيص", "الموارد"],
    "5.1": ["res-", "inventory", "resource", "سجل الموارد", "الموارد"],
    "5.2": ["need", "available", "shortfall", "ideal", "missing", "resource", "عجز", "متاح", "الاحتياج"],
    "5.3": ["shortfall", "gap", "short", "عجز", "نقص"],
    "5.4": ["shortfall", "close", "hire", "procure", "owner", "عجز", "سد"],
    "6.1": ["coordinat", "meeting", "operations centre", "تنسيق", "اجتماع"],
    "6.2": ["communicat", "report", "radio", "information", "channel", "situation report", "اتصال", "تقرير"],
    "6.3": ["public", "warning", "media", "message", "alert", "إنذار", "الإعلام", "رسائل", "تحذير"],
    "6.4": ["vulnerab", "elderly", "disab", "language", "english", "non-arabic", "aged", "الفئات", "لغ"],
    "6.5": ["national", "liaison", "national emergency authority", "الوطني", "الوطنية"],
    "7.1": ["pre-impact", "forecast", "before", "watch", "d-", "prepare", "alarm", "first report", "ما قبل", "توقع"],
    "7.2": ["phase", "protracted", "recovery", "مرحل", "مطول"],
    "7.3": ["decision point", "hand-off", "handoff", "hands", "handover", "decision", "نقطة قرار", "تسليم"],
    "7.4": ["h+", "within", "by h", "hours", "minutes", "at h", "خلال", "ساعة"],
    "8.1": ["continuity", "critical service", "recovery", "restor", "استمرار", "التعافي"],
    "8.2": ["stand-down", "stand down", "stands down", "demobil", "release", "إنهاء", "تسريح"],
    "8.3": ["facility plan", "continuity plan", "pln-", "own plan", "خطة"],
    "8.4": ["ast-", "facilit", "relied", "plant", "hospital", "substation", "منشأ"],
    "9.1": ["spending", "procurement", "aed", "budget", "finance", "approve", "إنفاق", "مشتريات"],
    "9.2": ["agreement", "mutual", "supplier", "contract", "maa-", "sup-", "اتفاقي", "مورد"],
    "9.3": ["record", "log", "kept", "سجل"],
    "10.1": ["owner", "owned", "مالك"],
    "10.2": ["expire", "expiry", "review", "valid until", "انتهاء", "مراجعة"],
    "10.3": ["distribution", "version", "copies", "توزيع", "إصدار", "نسخ"],
    "10.4": ["arabic", "english", "authoritative", "language", "العربية", "الإنجليزية"],
    "10.5": ["exercise", "training", "drill", "tabletop", "تمرين", "تدريب"],
}

# Typical section numbers in the standard layout per domain (a boost, not a filter).
DOMAIN_HINTS: dict[str, tuple[str, ...]] = {
    "1": ("1",), "2": ("1", "2"), "3": ("3",), "4": ("4", "7"), "5": ("6", "B"), "6": ("5", "7"),
    "7": ("3",), "8": ("3", "C", "8"), "9": ("6",), "10": ("8", "D"),
}


@dataclass
class MappedBlock:
    ref: str
    heading: str
    text: str
    score: float


class Mapper:
    def __init__(self, plan: Plan, rubric: Rubric, k: int = 5):
        self.plan, self.rubric, self.k = plan, rubric, k
        self.langs = list(plan.versions)
        self.blocks = plan.blocks(plan.primary_lang)
        # Index both languages: a block's tokens are the union of its EN and AR tokens.
        self.docs: list[list[str]] = []
        self.norm_text: list[str] = []
        for b in self.blocks:
            text = b["heading"] + " " + b["text"]
            for lang in self.langs:
                if lang != plan.primary_lang:
                    ob = plan.block(b["ref"], lang)
                    if ob:
                        text += " " + ob["heading"] + " " + ob["text"]
            self.docs.append(tokens(text))
            self.norm_text.append(normalise(text))
        self.N = len(self.docs)
        self.avgdl = sum(len(d) for d in self.docs) / max(1, self.N)
        df: Counter = Counter()
        for d in self.docs:
            df.update(set(d))
        self.idf = {t: math.log(1 + (self.N - n + 0.5) / (n + 0.5)) for t, n in df.items()}
        self.tf = [Counter(d) for d in self.docs]

    def bm25(self, query: list[str], i: int, k1: float = 1.4, b: float = 0.75) -> float:
        tf, dl = self.tf[i], len(self.docs[i])
        s = 0.0
        for q in set(query):
            if q in tf:
                s += self.idf.get(q, 0) * tf[q] * (k1 + 1) / (tf[q] + k1 * (1 - b + b * dl / self.avgdl))
        return s

    def key_hits(self, cid: str, i: int) -> int:
        t = self.norm_text[i]
        return sum(1 for term in KEY_TERMS.get(cid, []) if normalise(term) in t)

    def map(self, cid: str) -> list[MappedBlock]:
        c = self.rubric.criteria[cid]
        q = tokens(" ".join([c.text_en, c.text_ar, c.condition_en or "", c.auto_fail_en or "",
                             c.anchors.get("3", {}).get("en", ""), c.anchors.get("4", {}).get("en", ""),
                             " ".join(KEY_TERMS.get(cid, []))]))
        hints = DOMAIN_HINTS.get(c.domain, ())
        scored = []
        for i, blk in enumerate(self.blocks):
            hits = self.key_hits(cid, i)
            s = self.bm25(q, i) + 0.6 * hits
            if s <= 0:
                continue
            if blk["ref"].split(".")[0] in hints:
                s *= 1.35
            scored.append((s, i))
        scored.sort(reverse=True)
        return [MappedBlock(self.blocks[i]["ref"], self.blocks[i]["heading"], self.blocks[i]["text"], round(s, 3))
                for s, i in scored[: self.k]]

    def map_all(self) -> dict[str, list[MappedBlock]]:
        return {cid: self.map(cid) for cid in self.rubric.criterion_ids()}
