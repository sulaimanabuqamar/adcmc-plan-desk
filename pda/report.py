"""Pipeline step 6 — the reviewer view, and step 7's bilingual report.

`write_report` produces one self-contained HTML file (no server, no internet): the
proposed scorecard, every judge's score and quote highlighted in the plan text, and the
flags. The reviewer accepts or overrides each score — an override cannot be saved without
a reason — names themselves, signs the verdict, and downloads `review.json`.
`apply_review` then recomputes everything in Python and writes the final scorecard with
the review block filled in. Every override is logged with its reason.
"""
from __future__ import annotations

import datetime as dt
import html
import json
from pathlib import Path
from typing import Any

from . import scoring
from .adapter import Plan
from .rubric import Rubric

TZ = dt.timezone(dt.timedelta(hours=4))

LABELS = {
    "en": {"title": "Plan Desk Assessment — reviewer view", "proposed": "Proposed verdict", "total": "Total", "domains": "Domains",
           "flags": "Facility flags", "rflags": "Resource arithmetic (checked by code)", "autofails": "Automatic fails", "planflags": "Close to a verdict line", "conditions": "Conditions",
           "untested": "Untested assumptions", "criteria": "Criteria", "accept": "Accept", "override": "Override to",
           "reason": "Reason (required for an override)", "reviewer": "Reviewer name", "sign": "Sign verdict and download review.json",
           "final": "Final verdict (reviewer)", "plan": "Plan text", "judges": "Judges", "none": "None", "code": "Code checks",
           "live": "Live total with your overrides", "notice": "The system only proposes. A named reviewer issues the verdict."},
    "ar": {"title": "تقييم الخطط المكتبي — واجهة المراجع", "proposed": "الحكم المقترح", "total": "المجموع", "domains": "المجالات",
           "flags": "تنبيهات المنشآت", "rflags": "حساب الموارد (تحقق برمجي)", "autofails": "الرسوب التلقائي", "planflags": "قريب من حد الحكم", "conditions": "الشروط",
           "untested": "افتراضات غير مختبرة", "criteria": "المعايير", "accept": "قبول", "override": "تعديل إلى",
           "reason": "السبب (مطلوب عند التعديل)", "reviewer": "اسم المراجع", "sign": "اعتماد الحكم وتنزيل ملف المراجعة",
           "final": "الحكم النهائي (المراجع)", "plan": "نص الخطة", "judges": "المحكّمون", "none": "لا يوجد", "code": "فحوص برمجية",
           "live": "المجموع مع تعديلاتك", "notice": "النظام يقترح فقط، والحكم يصدره مراجع مسمّى."},
}


def _esc(x: Any) -> str:
    return html.escape("" if x is None else str(x))


def write_report(path: str | Path, scorecard: dict[str, Any], plan: Plan, rubric: Rubric) -> Path:
    path = Path(path)
    lang_texts = {lang: {b["ref"]: {"heading": b["heading"], "text": b["text"]} for b in plan.blocks(lang)} for lang in plan.versions}
    rub = {"domains": {d.id: {"name_en": d.name_en, "name_ar": d.name_ar, "weight": d.weight,
                              "criteria": [c.id for c in d.criteria]} for d in rubric.domains.values()},
           "criteria": {c.id: {"text_en": c.text_en, "text_ar": c.text_ar, "domain": c.domain,
                               "anchors": {k: v for k, v in c.anchors.items()}, "af": c.auto_fail_max_score,
                               "af_when": c.auto_fail_applies_when, "cond_en": c.condition_en, "cond_ar": c.condition_ar}
                        for c in rubric.criteria.values()},
           "verdict_rules": rubric.verdict_rules, "version": rubric.version}
    data = {"scorecard": scorecard, "plan": lang_texts, "rubric": rub, "labels": LABELS,
            "plan_title": {"en": plan.get("title_en"), "ar": plan.get("title_ar")}}
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(TEMPLATE.replace("__DATA__", payload), encoding="utf-8")
    return path


def _txt(x: Any) -> str:
    return "" if x is None else str(x).strip()


def apply_review(scorecard: dict[str, Any], review: dict[str, Any], rubric: Rubric) -> dict[str, Any]:
    """Recompute the scorecard with the reviewer's decisions. Raises if an override has no
    reason or the review is unsigned."""
    if not _txt(review.get("reviewer")):
        raise ValueError("the review is not signed: a named reviewer is required")
    review = dict(review, reviewer=_txt(review.get("reviewer")))
    for k in ("plan_id", "plan_version", "run_id"):
        if review.get(k) != scorecard.get(k):
            raise ValueError(f"this review is for {k} {review.get(k)!r}, but the scorecard is {scorecard.get(k)!r}")
    final = json.loads(json.dumps(scorecard))
    overrides = []
    by_id = {c["id"]: c for c in final["criteria"]}
    for o in review.get("overrides", []):
        cid = str(o["criterion"])
        if not _txt(o.get("reason")):
            raise ValueError(f"override of {cid} has no reason")
        to = int(o["to"])
        if not 0 <= to <= 4:
            raise ValueError(f"override of {cid}: score {to} out of range")
        frm = by_id[cid]["score"]
        # An override to the same score is still a reviewer decision (e.g. confirming an
        # automatic fail that only some judges proposed): it is logged and re-decided below.
        by_id[cid]["score"] = to
        by_id[cid]["flags"] = list(by_id[cid].get("flags", [])) + [f"reviewer override {frm} -> {to}: {o['reason']}"]
        overrides.append({"criterion": cid, "from": frm if frm is not None else 0, "to": to, "reason": _txt(o["reason"]),
                          "reviewer": review["reviewer"], "at": review.get("signed_at") or dt.datetime.now(TZ).replace(microsecond=0).isoformat()})
    scores = {c["id"]: c["score"] for c in final["criteria"]}
    sr = scoring.compute(rubric, scores)
    # Automatic fails. The system's decisions stand for criteria the reviewer did not touch
    # (including "proposed by some judges only: not applied"); for an overridden criterion the
    # reviewer's score decides. A code-found fail stays unless the reviewer dismisses it with a reason.
    ctx = final.get("context", {})
    overridden = {o["criterion"] for o in overrides}
    dismissed = {}
    for d in review.get("dismissed_auto_fails", []) or []:
        if not _txt(d.get("reason")):
            raise ValueError(f"dismissal of the {d.get('criterion')} automatic fail has no reason")
        dismissed[str(d["criterion"])] = _txt(d["reason"])
    afs = []
    for a in final.get("automatic_fails", []):
        if not isinstance(a, dict):
            continue
        cid = a["criterion"]
        if cid in dismissed:
            continue
        if a.get("source") != "found" and cid in overridden:
            continue  # re-decided from the reviewer's score below
        afs.append(a)
    for cid in overridden:
        if scoring.auto_fail_from_score(rubric, cid, scores.get(cid), ctx) and cid not in dismissed and not any(a["criterion"] == cid for a in afs):
            afs.append({"criterion": cid, "reason": rubric.criteria[cid].auto_fail_en or "automatic fail", "source": "reviewer score"})
    resolved_raw = review.get("resolved_facility_flags", []) or []
    resolved, resolved_log = set(), []
    for r in resolved_raw:
        key, why = (r.get("flag"), _txt(r.get("reason"))) if isinstance(r, dict) else (r, "")
        if not why:
            raise ValueError(f"facility flag {key} marked resolved without a reason")
        resolved.add(key)
        resolved_log.append({"flag": key, "reason": why})
    open_flags = [f for f in final.get("facility_flags", []) if f"{f['section_ref']}|{f['asset_id']}" not in resolved]
    recomputed = scoring.verdict(rubric, sr.total, sr.domain_scores, bool(afs), sr.weight_scored_4_pct, bool(open_flags))
    final.update({"domain_scores": sr.domain_scores, "total": sr.total, "automatic_fails": afs,
                  "weight_scored_4_pct": sr.weight_scored_4_pct, "domain_contributions": sr.domain_contributions})
    final["verdict_after_review"] = recomputed
    verdict_final = review.get("verdict_final") or recomputed
    if verdict_final not in ("Pass", "Conditional", "Refused"):
        raise ValueError(f"unknown verdict {verdict_final!r}")
    if verdict_final != recomputed and not _txt(review.get("verdict_reason")):
        raise ValueError("the signed verdict differs from the rules' verdict: a reason is required")
    # Conditions follow the reviewed scores: criteria raised to 3+ drop out, criteria lowered
    # below 3 join; facility-flag conditions stay unless the reviewer resolved the flag.
    if verdict_final in ("Pass", "Conditional"):
        keep = [{"criterion": None,
                 "text": f"Correct the claim in Section {fl['section_ref']}: the plan states {fl['claim']['field']} = "
                         f"{fl['claim']['value']}, but the facility record for {fl['asset_id']} says {fl['record_value']}",
                 "owner": None, "due": None, "facility_flag": {"section_ref": fl["section_ref"], "asset_id": fl["asset_id"]}}
                for fl in open_flags]
        low = [cid for cid in rubric.criterion_ids() if (scores.get(cid) or 0) < 3]
        if open_flags and "8.4" in low:
            low.remove("8.4")
            low.insert(0, "8.4")
        for cid in low:
            crit = rubric.criteria[cid]
            keep.append({"criterion": cid, "text": crit.condition_en or f"Raise criterion {cid} to at least 3",
                         "text_ar": crit.condition_ar, "owner": None, "due": None})
        final["conditions"] = keep
    else:
        final["conditions"] = []
    owners = {str(k): v for k, v in (review.get("conditions") or {}).items()}
    for c in final.get("conditions", []):
        ff = c.get("facility_flag") or {}
        key = str(c.get("criterion") or f"facility:{ff.get('section_ref')}|{ff.get('asset_id')}")
        if key in owners:
            c["owner"] = owners[key].get("owner")
            c["due"] = owners[key].get("due")
    final["review"] = {"reviewer": review["reviewer"], "verdict_final": verdict_final, "overrides": overrides,
                       "dismissed_auto_fails": [{"criterion": k, "reason": v} for k, v in dismissed.items()],
                       "resolved_facility_flags": resolved_log,
                       "signed_at": review.get("signed_at") or dt.datetime.now(TZ).replace(microsecond=0).isoformat(),
                       "verdict_reason": _txt(review.get("verdict_reason")) or None, "accepted": review.get("accepted", [])}
    return final


TEMPLATE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Plan Desk Assessment</title>
<style>
:root{--ink:#14213d;--mut:#5c677d;--line:#e3e7ee;--bg:#f7f8fb;--card:#fff;--pass:#1b7f4a;--cond:#b26b00;--ref:#b42318;--a:#2f6fed;--b:#9b51e0;--c:#0e9384;--hl:#fff3bf}
*{box-sizing:border-box}body{margin:0;font:14px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,"Noto Sans Arabic",sans-serif;color:var(--ink);background:var(--bg)}
header{background:var(--ink);color:#fff;padding:14px 22px;display:flex;gap:16px;align-items:center;flex-wrap:wrap}
header h1{font-size:17px;margin:0;font-weight:600}header .sp{flex:1}
button,select,input,textarea{font:inherit}
.btn{border:1px solid var(--line);background:#fff;border-radius:6px;padding:6px 10px;cursor:pointer}.btn.pri{background:var(--a);color:#fff;border-color:var(--a)}
.wrap{display:grid;grid-template-columns:minmax(0,1.25fr) minmax(0,1fr);gap:16px;padding:16px 22px}
@media(max-width:1100px){.wrap{grid-template-columns:1fr}}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px;margin-bottom:14px}
.card h2{font-size:14px;margin:0 0 10px;text-transform:uppercase;letter-spacing:.04em;color:var(--mut)}
.kpis{display:flex;gap:12px;flex-wrap:wrap}.kpi{flex:1;min-width:140px;border:1px solid var(--line);border-radius:8px;padding:10px}
.kpi b{display:block;font-size:22px}.v-Pass{color:var(--pass)}.v-Conditional{color:var(--cond)}.v-Refused{color:var(--ref)}
.bars .row{display:grid;grid-template-columns:200px 1fr 54px;gap:8px;align-items:center;margin:3px 0;font-size:13px}
.bar{height:10px;background:#edf0f5;border-radius:5px;position:relative;overflow:hidden}.bar i{position:absolute;inset:0 auto 0 0;background:var(--a)}
.bar .l40,.bar .l60{position:absolute;top:0;bottom:0;width:1px;background:#99a}.l40{left:40%}.l60{left:60%}
ul.clean{margin:0;padding-left:18px}.tag{display:inline-block;font-size:11px;padding:1px 6px;border-radius:9px;background:#eef2ff;color:#334;margin:1px 2px}
.tag.warn{background:#fff4e5;color:#8a4b00}.tag.bad{background:#fde8e7;color:#912018}.tag.ok{background:#e7f6ec;color:#155c37}
table{width:100%;border-collapse:collapse}td,th{border-top:1px solid var(--line);padding:8px 6px;vertical-align:top;text-align:start}
th{font-size:12px;color:var(--mut);font-weight:600}
.crit{cursor:pointer}.crit:hover{background:#f3f6fd}.crit.sel{background:#eaf1ff}
.score{font-weight:700;font-size:16px}.js{display:inline-block;min-width:22px;text-align:center;border-radius:4px;padding:0 4px;color:#fff;font-weight:600;margin-inline-end:3px}
.j0{background:var(--a)}.j1{background:var(--b)}.j2{background:var(--c)}.jx{background:#98a2b3}
.quote{color:#333;font-style:italic}.small{font-size:12px;color:var(--mut)}
.plan{max-height:78vh;overflow:auto}.sec{margin:0 0 12px}.sec h3{font-size:13px;margin:0 0 3px}.sec p{margin:0;white-space:pre-wrap}
mark.ff{background:#fde8e7;border-bottom:2px solid var(--ref)}
mark.rf{background:#fff4e5;border-bottom:2px solid var(--cond)}
mark{background:var(--hl);border-bottom:2px solid #f2c94c;padding:0 1px}mark.m0{border-color:var(--a)}mark.m1{border-color:var(--b)}mark.m2{border-color:var(--c)}
.sec.focus{outline:2px solid var(--a);outline-offset:4px;border-radius:4px}
.rv{display:flex;gap:6px;align-items:center;flex-wrap:wrap;margin-top:6px}.rv textarea{width:100%;min-height:38px}
.notice{font-size:12px;color:#fff;opacity:.85}
[dir=rtl] .bars .row{grid-template-columns:200px 1fr 54px}
</style></head>
<body>
<header><h1 id="h-title"></h1><span class="notice" id="h-notice"></span><span class="sp"></span>
<button class="btn" id="langbtn">العربية</button></header>
<div class="wrap">
 <div>
  <div class="card"><div class="kpis" id="kpis"></div></div>
  <div class="card"><h2 id="l-domains"></h2><div class="bars" id="bars"></div></div>
  <div class="card" id="alerts"></div>
  <div class="card"><h2 id="l-criteria"></h2><table id="crit"><thead><tr><th>#</th><th></th><th id="th-score"></th><th id="th-judges"></th><th></th></tr></thead><tbody></tbody></table></div>
  <div class="card" id="signcard"></div>
 </div>
 <div><div class="card"><h2 id="l-plan"></h2><div class="plan" id="plan"></div></div></div>
</div>
<script>
const D = __DATA__;
const SC = D.scorecard, R = D.rubric;
let L = 'en';
// Reviewer decisions. Every decision that changes the outcome needs a reason.
const state = {overrides:{}, reviewer:'', verdict:'', verdictReason:'', resolved:{}, cond:{}, dismissed:{}};
const lab = k => D.labels[L][k] || k;
const esc = s => (s==null?'':String(s)).replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const judgeNames = SC.judges.map(j => j.name || j.model);
const flagKey = f => f.section_ref+'|'+f.asset_id;
function critText(id){const c=R.criteria[id];return L==='ar'?c.text_ar:c.text_en}
// Python's round(x, 2): decided on the exact binary value, half to even only on exact halves.
function r2(x){const t=Math.abs(x).toFixed(20);const i=t.indexOf('.');const tail=t.slice(i+3);
 if(/^50*$/.test(tail)){const v=Math.floor(Math.abs(x)*100);const r=(v%2===0?v:v+1)/100;return x<0?-r:r}
 return Number(x.toFixed(2))}
function finalScores(){const s={};SC.criteria.forEach(c=>{s[c.id]=state.overrides[c.id]?state.overrides[c.id].to:c.score});return s}
function compute(s){const out={dom:{},total:0,w4:0};let totw=0;
 for(const [id,d] of Object.entries(R.domains)){const v=d.criteria.map(c=>s[c]==null?0:s[c]);const m=v.reduce((a,b)=>a+b,0)/v.length;
  out.dom[id]=r2(100*m/4);out.total+=d.weight*m/4;totw+=d.weight;d.criteria.forEach(c=>{if(s[c]===4)out.w4+=d.weight/d.criteria.length})}
 out.total=r2(out.total);out.w4=r2(100*out.w4/totw);return out}
const isDismissed = id => state.dismissed[id]!=null && state.dismissed[id].trim()!=='';
const isResolved = f => state.resolved[flagKey(f)]!=null && state.resolved[flagKey(f)].trim()!=='';
const openFlags = () => SC.facility_flags.filter(f=>!isResolved(f));
// The same rules as pda/report.py apply_review: the system's automatic fails stand for criteria
// the reviewer did not override; an overridden criterion is re-decided from the reviewer's score.
function scoreAF(id,s){const k=R.criteria[id];if(k.af==null||s[id]==null)return false;if(k.af_when&&SC.context&&SC.context[k.af_when]===false)return false;return s[id]<=k.af}
function autoFails(s){const out=[];SC.automatic_fails.forEach(a=>{if(isDismissed(a.criterion))return;if(a.source!=='found'&&state.overrides[a.criterion])return;out.push(a.criterion)});
 Object.keys(state.overrides).forEach(id=>{if(!isDismissed(id)&&scoreAF(id,s)&&!out.includes(id))out.push(id)});return out}
function verdict(c,s){const vr=R.verdict_rules||{};const P=vr.Pass||{},C=vr.Conditional||{};
 const low=Math.min(...Object.values(c.dom));
 if(autoFails(s).length)return'Refused';
 if(c.total>=(P.min_total||80)&&low>=(P.min_domain_score||60)&&c.w4>=(P.min_weight_scored_4_pct||20)&&!openFlags().length)return'Pass';
 if(c.total>=(C.min_total||65)&&low>=(C.min_domain_score||40))return'Conditional';return'Refused'}
// Conditions follow the reviewed scores, exactly as apply_review rebuilds them.
function liveConditions(v,s){if(v!=='Pass'&&v!=='Conditional')return[];const out=[];
 openFlags().forEach(f=>out.push({key:'facility:'+flagKey(f),criterion:null,text:`Correct the claim in Section ${f.section_ref}: the plan states ${f.claim.field} = ${f.claim.value}, but the facility record for ${f.asset_id} says ${f.record_value}`}));
 let low=SC.criteria.map(c=>c.id).filter(id=>(s[id]==null?0:s[id])<3);
 if(openFlags().length&&low.includes('8.4')){low=low.filter(x=>x!=='8.4');low.unshift('8.4')}
 low.forEach(id=>out.push({key:id,criterion:id,text:L==='ar'?R.criteria[id].cond_ar:R.criteria[id].cond_en}));return out}
function problems(v){const p=[];
 Object.entries(state.overrides).forEach(([id,o])=>{if(!o.reason||!o.reason.trim())p.push('reason for override '+id)});
 Object.entries(state.dismissed).forEach(([id,r])=>{if(!r||!r.trim())p.push('reason for dismissing the '+id+' automatic fail')});
 Object.entries(state.resolved).forEach(([k,r])=>{if(!r||!r.trim())p.push('reason for resolving facility flag '+k)});
 if(!state.reviewer||!state.reviewer.trim())p.push('reviewer name');
 if(state.verdict&&state.verdict!==v&&!state.verdictReason.trim())p.push('reason the signed verdict differs from the rules');
 return p}
function renderTop(){document.documentElement.lang=L;document.documentElement.dir=L==='ar'?'rtl':'ltr';
 document.getElementById('h-title').textContent=lab('title')+' — '+SC.plan_id+' v'+SC.plan_version+' · '+(D.plan_title[L]||D.plan_title.en);
 document.getElementById('h-notice').textContent=lab('notice');document.getElementById('langbtn').textContent=L==='en'?'العربية':'English';
 ['domains','criteria','plan'].forEach(k=>document.getElementById('l-'+k).textContent=lab(k));
 document.getElementById('th-score').textContent=lab('proposed');document.getElementById('th-judges').textContent=lab('judges');
 const s=finalScores(),c=compute(s),v=verdict(c,s);
 document.getElementById('kpis').innerHTML=`<div class="kpi">${lab('proposed')}<b class="v-${SC.verdict_proposed}">${SC.verdict_proposed}</b></div>
  <div class="kpi">${lab('total')}<b>${SC.total}</b><span class="small">4s cover ${SC.weight_scored_4_pct}% of weight</span></div>
  <div class="kpi">${lab('live')}<b>${c.total}</b><span class="small v-${v}">${v}</span></div>
  <div class="kpi">${lab('judges')}<b style="font-size:13px">${SC.judges.map((j,i)=>`<span class="js j${i}">${esc(j.name||j.model)}</span> ${esc(j.model)} · family ${esc(j.family)}${j.local?' · local':''}`).join('<br>')}</b></div>`;
 document.getElementById('bars').innerHTML=Object.entries(R.domains).map(([id,d])=>`<div class="row"><span>${id}. ${esc(L==='ar'?d.name_ar:d.name_en)} <span class="small">(${d.weight})</span></span><div class="bar"><i style="width:${c.dom[id]}%;background:${c.dom[id]<40?'var(--ref)':c.dom[id]<60?'var(--cond)':'var(--a)'}"></i><span class="l40"></span><span class="l60"></span></div><b>${c.dom[id]}</b></div>`).join('');
 const af=SC.automatic_fails.length?SC.automatic_fails.map(a=>{const d=state.dismissed[a.criterion];return `<li><b>${esc(a.criterion)}</b> ${esc(a.reason)} <span class="tag">${esc(a.source)}</span>${a.quote?` <span class="quote">“${esc(a.quote)}”</span>`:''}
   <div class="rv"><label class="small"><input type="checkbox" data-dis="${esc(a.criterion)}" ${d!=null?'checked':''}> dismiss (reviewer)</label>${d!=null?`<textarea placeholder="Reason for dismissing this automatic fail" data-diswhy="${esc(a.criterion)}">${esc(d)}</textarea>`:''}</div></li>`}).join(''):`<li>${lab('none')}</li>`;
 const ff=SC.facility_flags.length?SC.facility_flags.map(f=>{const k=flagKey(f);const r=state.resolved[k];return `<li>§${esc(f.section_ref)} · ${esc(f.asset_id)}: <code>${esc(f.claim.field)}</code> = ${esc(f.claim.value)}, record = <b>${esc(f.record_value)}</b>
   <div class="rv"><label class="small"><input type="checkbox" data-res="${esc(k)}" ${r!=null?'checked':''}> resolved (reviewer)</label>${r!=null?`<textarea placeholder="How was it resolved?" data-reswhy="${esc(k)}">${esc(r)}</textarea>`:''}</div></li>`}).join(''):`<li>${lab('none')}</li>`;
 const rf=(SC.resource_flags||[]).length?SC.resource_flags.map(r=>`<li>§${esc(r.section_ref)}: the plan claims <b>${Number(r.claimed).toLocaleString()} ${esc(r.unit)}</b> from ${esc(r.records.join(', '))}; those inventory records add up to <b>${Number(r.records_total).toLocaleString()} ${esc(r.unit)}</b> (${Number(r.records_ready_total).toLocaleString()} ready${r.not_ready.length?'; not ready: '+esc(r.not_ready.join(', ')):''}).</li>`).join(''):`<li>${lab('none')}</li>`;
 const pf=(SC.plan_flags||[]).length?SC.plan_flags.map(x=>`<li>${esc(x)}</li>`).join(''):`<li>${lab('none')}</li>`;
 const lc=liveConditions(v,s);
 const conds=lc.length?lc.map(x=>{const o=state.cond[x.key]||{};return `<li><b>${esc(x.criterion||'facility')}</b> ${esc(x.text)}<div class="rv"><input placeholder="owner" data-cown="${esc(x.key)}" value="${esc(o.owner||'')}"><input type="date" data-cdue="${esc(x.key)}" value="${esc(o.due||'')}"></div></li>`}).join(''):`<li>${lab('none')}</li>`;
 const un=SC.untested_assumptions.length?SC.untested_assumptions.map(x=>`<li>${esc(x)}</li>`).join(''):`<li>${lab('none')}</li>`;
 document.getElementById('alerts').innerHTML=`<h2>${lab('autofails')}</h2><ul class="clean">${af}</ul><h2 style="margin-top:12px">${lab('flags')}</h2><ul class="clean">${ff}</ul>
  <h2 style="margin-top:12px">${lab('rflags')}</h2><ul class="clean">${rf}</ul>
  <h2 style="margin-top:12px">${lab('planflags')}</h2><ul class="clean">${pf}</ul><h2 style="margin-top:12px">${lab('conditions')}</h2><ul class="clean">${conds}</ul>
  <h2 style="margin-top:12px">${lab('untested')}</h2><ul class="clean">${un}</ul>`;
 document.querySelectorAll('[data-res]').forEach(el=>el.onchange=()=>{if(el.checked)state.resolved[el.dataset.res]='';else delete state.resolved[el.dataset.res];render()});
 document.querySelectorAll('[data-reswhy]').forEach(el=>el.onchange=()=>{state.resolved[el.dataset.reswhy]=el.value;render()});
 document.querySelectorAll('[data-reswhy]').forEach(el=>el.oninput=()=>{state.resolved[el.dataset.reswhy]=el.value;renderSign()});
 document.querySelectorAll('[data-dis]').forEach(el=>el.onchange=()=>{if(el.checked)state.dismissed[el.dataset.dis]='';else delete state.dismissed[el.dataset.dis];render()});
 document.querySelectorAll('[data-diswhy]').forEach(el=>el.onchange=()=>{state.dismissed[el.dataset.diswhy]=el.value;render()});
 document.querySelectorAll('[data-diswhy]').forEach(el=>el.oninput=()=>{state.dismissed[el.dataset.diswhy]=el.value;renderSign()});
 document.querySelectorAll('[data-cown]').forEach(el=>el.onchange=()=>{(state.cond[el.dataset.cown]=state.cond[el.dataset.cown]||{}).owner=el.value});
 document.querySelectorAll('[data-cdue]').forEach(el=>el.onchange=()=>{(state.cond[el.dataset.cdue]=state.cond[el.dataset.cdue]||{}).due=el.value});
 renderSign(v)}
let selected=null;
function renderCriteria(){const tb=document.querySelector('#crit tbody');tb.innerHTML='';
 SC.criteria.forEach(c=>{const o=state.overrides[c.id];const tr=document.createElement('tr');tr.className='crit'+(selected===c.id?' sel':'');
  const js=c.judge_scores.map((s,i)=>`<span class="js ${s==null?'jx':'j'+i}" title="${esc(judgeNames[i])}">${s==null?'–':s}</span>`).join('');
  const flags=(c.flags||[]).map(f=>`<span class="tag ${/fabricated|disagree|no verified|automatic fail/.test(f)?'warn':''}">${esc(f)}</span>`).join(' ');
  tr.innerHTML=`<td><b>${c.id}</b></td><td>${esc(critText(c.id))}<div class="quote">${c.quote?'“'+esc(c.quote)+'” <span class="small">§'+esc(c.section_ref)+'</span>':''}</div><div>${flags}</div>
   <div class="rv" onclick="event.stopPropagation()"><label><input type="radio" name="r${c.id}" ${!o?'checked':''} data-acc="${c.id}"> ${lab('accept')}</label>
   <label><input type="radio" name="r${c.id}" ${o?'checked':''} data-ovr="${c.id}"> ${lab('override')}</label>
   <select data-sel="${c.id}" ${o?'':'disabled'}>${[0,1,2,3,4].map(k=>`<option ${o&&o.to===k?'selected':''}>${k}</option>`).join('')}</select>
   ${o?`<textarea placeholder="${esc(lab('reason'))}" data-why="${c.id}">${esc(o.reason||'')}</textarea>`:''}</div></td>
   <td class="score">${c.score==null?'–':c.score}${o?` → <span style="color:var(--a)">${o.to}</span>`:''}</td><td>${js}</td><td class="small">${esc(c.source||'')}</td>`;
  tr.onclick=()=>{selected=c.id;renderCriteria();renderPlan(c)};tb.appendChild(tr)});
 tb.querySelectorAll('[data-acc]').forEach(el=>el.onchange=()=>{delete state.overrides[el.dataset.acc];render()});
 tb.querySelectorAll('[data-ovr]').forEach(el=>el.onchange=()=>{const id=el.dataset.ovr;const c=SC.criteria.find(x=>x.id===id);state.overrides[id]={to:c.score==null?0:c.score,reason:''};render()});
 tb.querySelectorAll('[data-sel]').forEach(el=>el.onchange=()=>{state.overrides[el.dataset.sel].to=+el.value;render()});
 tb.querySelectorAll('[data-why]').forEach(el=>el.oninput=()=>{state.overrides[el.dataset.why].reason=el.value;renderSign()})}
// Highlights: split the text at every span boundary so overlapping quotes from several judges all show.
function highlight(text,spans){if(!spans.length)return esc(text);const cuts=new Set([0,text.length]);spans.forEach(([a,b])=>{cuts.add(Math.max(0,a));cuts.add(Math.min(text.length,b))});
 const pts=[...cuts].sort((x,y)=>x-y);let out='';
 for(let i=0;i<pts.length-1;i++){const a=pts[i],b=pts[i+1];const on=spans.filter(([s0,s1])=>s0<=a&&s1>=b);let seg=esc(text.slice(a,b));
  on.forEach(([s0,s1,cls,title])=>{seg=`<mark class="${cls}" title="${esc(title)}">${seg}</mark>`});out+=seg}return out}
function renderPlan(c){const lang=(L==='ar'&&D.plan.ar)?'ar':(SC.plan_language_judged||'en');const P=D.plan[lang]||D.plan[Object.keys(D.plan)[0]];
 const el=document.getElementById('plan');el.dir=lang==='ar'?'rtl':'ltr';
 const judged=(SC.plan_language_judged||'en'), base=(SC.languages_supplied||[]).includes('en')?'en':judged;
 el.innerHTML=Object.entries(P).map(([ref,b])=>{const spans=[];
  if(c&&lang===judged){Object.entries(c.judge_evidence||{}).forEach(([name,e])=>{if(e&&e.span&&e.section_ref===ref&&e.status==='verified')spans.push([e.span[0],e.span[1],'m'+judgeNames.indexOf(name),name+': '+e.score])})}
  if(lang===base){(SC.facility_flag_details||[]).forEach(fd=>{if(fd.section_ref===ref&&fd.span)spans.push([fd.span[0],fd.span[1],'ff','Facility flag: contradicts the record for '+fd.asset_id])});
   (SC.resource_flags||[]).forEach(rf=>{if(rf.section_ref===ref&&rf.span)spans.push([rf.span[0],rf.span[1],'rf','Inventory records add up to '+rf.records_total+' '+rf.unit])})}
  const ffl=(SC.facility_flags||[]).some(f=>f.section_ref===ref);
  return `<div class="sec ${spans.some(x=>x[2][0]==='m')?'focus':''}" id="sec-${esc(ref)}"><h3>${esc(ref)} ${esc(b.heading)} ${ffl?'<span class="tag bad">facility flag</span>':''}</h3><p>${highlight(b.text,spans)}</p></div>`}).join('');
 const f=el.querySelector('.focus');if(f)f.scrollIntoView({block:'center'})}
function renderSign(v){const s=finalScores(),c=compute(s);v=v||verdict(c,s);
 const card=document.getElementById('signcard');const pr=problems(v);
 card.innerHTML=`<h2>${lab('final')}</h2><div class="rv"><input id="rvname" placeholder="${esc(lab('reviewer'))}" value="${esc(state.reviewer)}">
  <select id="rvverdict">${['','Pass','Conditional','Refused'].map(x=>`<option ${state.verdict===x?'selected':''} value="${x}">${x||('rules: '+v)}</option>`).join('')}</select></div>
  ${state.verdict&&state.verdict!==v?`<textarea id="rvwhy" placeholder="Reason the signed verdict differs from the rules">${esc(state.verdictReason)}</textarea>`:''}
  <p class="small" id="rvmiss"></p><button class="btn pri" id="signbtn">${lab('sign')}</button>`;
 const refresh=()=>{const q=problems(v);document.getElementById('signbtn').disabled=q.length>0;
  document.getElementById('rvmiss').innerHTML=`${Object.keys(state.overrides).length} override(s). ${q.length?'<b style="color:var(--ref)">Still needed: '+esc(q.join(', '))+'</b>':''}`};
 refresh();
 document.getElementById('rvname').oninput=e=>{state.reviewer=e.target.value;refresh()};
 document.getElementById('rvverdict').onchange=e=>{state.verdict=e.target.value;renderSign()};
 const w=document.getElementById('rvwhy');if(w)w.oninput=e=>{state.verdictReason=e.target.value;refresh()};
 document.getElementById('signbtn').onclick=()=>{if(problems(v).length)return;const lc=liveConditions(v,s);
  const review={plan_id:SC.plan_id,plan_version:SC.plan_version,run_id:SC.run_id,reviewer:state.reviewer.trim(),
   verdict_final:state.verdict||v,verdict_reason:state.verdictReason.trim()||null,signed_at:new Date().toISOString(),
   overrides:Object.entries(state.overrides).map(([id,o])=>({criterion:id,from:SC.criteria.find(x=>x.id===id).score,to:o.to,reason:o.reason.trim()})),
   accepted:SC.criteria.filter(c=>!state.overrides[c.id]).map(c=>c.id),
   dismissed_auto_fails:Object.entries(state.dismissed).map(([id,r])=>({criterion:id,reason:r.trim()})),
   resolved_facility_flags:Object.entries(state.resolved).map(([k,r])=>({flag:k,reason:r.trim()})),
   conditions:Object.fromEntries(lc.map(x=>[x.key,state.cond[x.key]||{owner:null,due:null}]))};
  const a=document.createElement('a');a.href=URL.createObjectURL(new Blob([JSON.stringify(review,null,1)],{type:'application/json'}));
  a.download=`review_${SC.run_id}.json`;a.click()}}
function render(){renderTop();renderCriteria();if(selected)renderPlan(SC.criteria.find(c=>c.id===selected));else renderPlan(null)}
document.getElementById('langbtn').onclick=()=>{L=L==='en'?'ar':'en';render()};
render();
</script></body></html>"""
