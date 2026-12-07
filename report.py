"""
report.py — organized review of a team's work across rounds, and the summary report.

Two jobs, both read-only (nothing here writes to the database):

1. ``work_items(team_id)`` turns everything a team has produced — canvas versions
   (with what changed), assumptions, experiments, evidence, pivots, partners,
   Decision Journal entries, AI-assist logs and concept answers — into one list of
   uniform, round-stamped items. Each item carries a ``substantial`` flag so reviews
   and reports can lead with real work and only *count* the minor items (withdrawn or
   practice evidence, unchanged canvas saves, one-line journal entries, …).

2. ``build_report(team_id, audience)`` assembles a summary report from those items,
   for the TEAM or the INSTRUCTOR. Both share: at a glance, key learning, the
   business model as it stands, round-by-round substantial work, and open risks.
   The instructor version adds score history, review status, participation and
   points to discuss; the team version never shows other members' journal text.
   The report is a list of simple blocks rendered to Markdown, HTML or plain text.

Rounds: items use the round the app stamped when they were created. Rows created
before round-stamping existed have no round; they are grouped as "Round not
recorded" (round 0) rather than guessed.
"""

import html as _html
import io
import json
import re
import zipfile
from datetime import datetime

import content
import db
import logic


# --------------------------------------------------------------------------- #
# Vocabulary
# --------------------------------------------------------------------------- #
KINDS = [  # (key, plural label, icon) — also the display order within a round
    ("canvas", "Canvas revisions", "🗺️"),
    ("assumption", "Assumptions", "🎯"),
    ("experiment", "Experiments", "🧪"),
    ("evidence", "Evidence", "📒"),
    ("pivot", "Pivots & course corrections", "🔄"),
    ("partner", "Partner commitments", "🤝"),
    ("concept", "Concept answers", "💡"),
    ("journal", "Decision Journal", "📝"),
    ("ai", "AI-assist logs", "🤖"),
]
KIND_LABEL = {k: lbl for k, lbl, _i in KINDS}
KIND_SHORT = {"canvas": "Canvas", "assumption": "Assumptions", "experiment": "Tests",
              "evidence": "Evidence", "pivot": "Pivots", "partner": "Partners",
              "concept": "Concepts", "journal": "Journal", "ai": "AI logs"}
KIND_ICON = {k: i for k, _l, i in KINDS}
KIND_ORDER = {k: n for n, (k, _l, _i) in enumerate(KINDS)}

CANVAS_DEFS = {
    "customer_profile": ("Customer Profile", content.CUSTOMER_PROFILE_BLOCKS),
    "vpc": ("Value Proposition Canvas", content.VPC_BLOCKS),
    "bmc": ("Business Model Canvas", content.BMC_BLOCKS),
    "environment": ("Business Model Environment Canvas", content.ENVIRONMENT_BLOCKS),
}

UNSTAMPED = 0   # round bucket for legacy rows with no round recorded
RESOLVED = ("Supported", "Refuted", "Inconclusive")

# How many items of one kind a report lists per round before "…and N more".
REPORT_ITEMS_PER_KIND = 8


def round_label(r):
    return "Round not recorded" if not r else f"Round {r}"


# --------------------------------------------------------------------------- #
# Text helpers
# --------------------------------------------------------------------------- #
def _txt(v):
    """Flatten a stored value (str / list / dict / number) to one line of text."""
    if v is None:
        return ""
    if isinstance(v, str):
        return " ".join(v.split())
    if isinstance(v, (list, tuple)):
        return "; ".join(t for t in (_txt(x) for x in v) if t)
    if isinstance(v, dict):
        return "; ".join(t for t in (_txt(x) for x in v.values()) if t)
    return str(v)


def _clip(text, n=240):
    t = _txt(text)
    return t if len(t) <= n else t[: n - 1].rstrip() + "…"


def _words(*texts):
    return sum(len(_txt(t).split()) for t in texts)


def _round_of(row, col="round"):
    r = row.get(col)
    try:
        return int(r) if r is not None else UNSTAMPED
    except (TypeError, ValueError):
        return UNSTAMPED


def _item(kind, rnd, title, meta="", lines=None, substantial=True, ref=None, extra=None):
    return {"kind": kind, "round": rnd, "title": _clip(title, 200) or "(untitled)",
            "meta": meta, "lines": [ln for ln in (lines or []) if ln],
            "substantial": bool(substantial), "ref": ref, **(extra or {})}


# --------------------------------------------------------------------------- #
# Canvas history — every saved version, with what changed since the one before
# --------------------------------------------------------------------------- #
def canvas_diff(prev_data, data, ctype):
    """Blocks that differ between two versions of one canvas type.
    Returns a list of {key, label, before, after, change} in the canvas's block order
    (change is 'added', 'removed' or 'edited')."""
    blocks = CANVAS_DEFS.get(ctype, ("", []))[1]
    order = [b[0] for b in blocks]
    labels = {b[0]: b[1] for b in blocks}
    prev_data = prev_data or {}
    data = data or {}
    keys = order + sorted(k for k in set(prev_data) | set(data) if k not in labels)
    out = []
    for k in keys:
        a, b = _txt(prev_data.get(k)), _txt(data.get(k))
        if a == b:
            continue
        change = "added" if not a else ("removed" if not b else "edited")
        out.append({"key": k, "label": labels.get(k, k.replace("_", " ").title()),
                    "before": a, "after": b, "change": change})
    return out


def canvas_history(team_id):
    """{ctype: [version dicts oldest→newest, each with 'diff' vs the previous version]}."""
    out = {}
    prev = {}
    for c in sorted(db.list_canvases(team_id), key=lambda c: (c["ctype"], c["version"])):
        ct = c["ctype"]
        d = dict(c)
        d["diff"] = canvas_diff(prev.get(ct), c.get("data"), ct)
        d["first"] = ct not in prev
        d["filled"] = sum(1 for v in (c.get("data") or {}).values() if _txt(v))
        prev[ct] = c.get("data") or {}
        out.setdefault(ct, []).append(d)
    return out


def _canvas_items(team_id):
    items = []
    for ct, versions in canvas_history(team_id).items():
        name = CANVAS_DEFS.get(ct, (ct.replace("_", " ").title(), []))[0]
        for v in versions:
            diff = v["diff"]
            if v["first"]:
                title = f"{name} v{v['version']} — first draft ({v['filled']} block(s) filled)"
                lines = [f"{d['label']}: {_clip(d['after'], 160)}" for d in diff]
            else:
                title = (f"{name} v{v['version']} — changed "
                         + (", ".join(d["label"] for d in diff) if diff else "nothing"))
                lines = [f"{d['label']} ({d['change']}): "
                         + (f"“{_clip(d['before'], 90)}” → " if d["before"] else "")
                         + (f"“{_clip(d['after'], 140)}”" if d["after"] else "(cleared)")
                         for d in diff]
            if (v.get("note") or "").strip():
                lines.append(f"Note: {_clip(v['note'], 200)}")
            meta = (v.get("label") or "").strip()
            if meta.lower() in (f"v{v['version']}", f"version {v['version']}"):
                meta = ""
            substantial = (v["filled"] >= 2) if v["first"] else bool(diff)
            items.append(_item("canvas", _round_of(v), title, meta, lines, substantial,
                               ref=v["id"], extra={"ctype": ct, "version": v["version"]}))
    return items


# --------------------------------------------------------------------------- #
# The other kinds of work
# --------------------------------------------------------------------------- #
def _assumption_items(team_id, ev_by_assum, exp_by_assum):
    items = []
    for a in db.list_assumptions(team_id):
        n_ev = len(ev_by_assum.get(a["id"], []))
        n_ex = len(exp_by_assum.get(a["id"], []))
        src = a.get("status_source")
        status = a.get("status") or "Untested"
        meta = (f"{a.get('risk_type') or '—'} · importance {a.get('importance', 3)}/5 · "
                f"**{status}**" + (f" ({src})" if src and status in ("Supported", "Refuted")
                                   else ""))
        lines = []
        if n_ev or n_ex:
            lines.append(f"Linked: {n_ex} experiment(s), {n_ev} evidence item(s)")
        if (a.get("status_note") or "").strip():
            lines.append(f"Status note: {_clip(a['status_note'], 200)}")
        substantial = (status in ("Testing", "Supported", "Refuted")
                       or (a.get("importance") or 0) >= 4 or n_ev or n_ex)
        items.append(_item("assumption", _round_of(a, "round_created"), a.get("text"), meta,
                           lines, substantial, ref=a["id"],
                           extra={"status": status, "importance": a.get("importance") or 0,
                                  "status_source": src}))
    return items


def _experiment_items(team_id, assum_text):
    items = []
    for e in db.list_experiments(team_id):
        outcome = e.get("outcome") or "Designed"
        hyp = e.get("hypothesis") or ""
        title = f"{e.get('card_type') or 'Experiment'}: {hyp or '(no hypothesis)'}"
        meta = f"**{outcome}**" + (" · simulated" if e.get("simulated") else "")
        lines = []
        if e.get("assumption_id") in assum_text:
            lines.append(f"Tests: {_clip(assum_text[e['assumption_id']], 160)}")
        if e.get("metric"):
            lines.append(f"Metric: {_clip(e['metric'], 120)} · success "
                         f"{e.get('success_threshold') or e.get('success_value') or '—'} · failure "
                         f"{e.get('failure_threshold') or e.get('failure_value') or '—'}")
        if e.get("predicted_outcome"):
            lines.append(f"Predicted: {e['predicted_outcome']}"
                         + (f" ({e['confidence']}% confident)" if e.get("confidence") else ""))
        if e.get("observed_value") is not None:
            lines.append(f"Observed: {e['observed_value']:g}"
                         + (f" (n={e['observed_n']})" if e.get("observed_n") else ""))
        if (e.get("result") or "").strip():
            lines.append(f"Result: {_clip(e['result'], 200)}")
        if (e.get("learned") or "").strip():
            lines.append(f"Learned: {_clip(e['learned'], 220)}")
        if (e.get("decision") or "").strip():
            lines.append(f"Decision: {_clip(e['decision'], 120)}")
        if e.get("override_reason"):
            lines.append(f"Outcome override (computed {e.get('computed_outcome') or '—'}): "
                         f"{_clip(e['override_reason'], 160)}")
        rr = e.get("result_round")
        if rr and rr != e.get("round"):
            lines.append(f"Result recorded in Round {rr}")
        substantial = outcome in RESOLVED or _words(hyp) >= 6
        items.append(_item("experiment", _round_of(e), title, meta, lines, substantial,
                           ref=e["id"], extra={"outcome": outcome,
                                               "override": bool(e.get("override_reason"))}))
    return items


def _evidence_items(team_id, assum_text):
    items = []
    for e in db.list_evidence(team_id):
        label = logic.evidence_review_label(e)
        counted = ((e.get("origin") in db.COUNTED_ORIGINS)
                   and e.get("review_status") not in db.EVIDENCE_EXCLUDED_STATUSES)
        origin = e.get("origin") or "Real-world"
        meta = (f"{e.get('evidence_type') or '—'} · strength {e.get('strength') or 0}"
                + (f" · {e['direction']}" if e.get("direction") else "")
                + (f" · {origin}" if origin != "Real-world" else "")
                + f" · {label}")
        lines = []
        if e.get("source"):
            lines.append(f"Source: {_clip(e['source'], 120)}"
                         + (f" (n={e['sample_n']})" if e.get("sample_n") else ""))
        if e.get("assumption_id") in assum_text:
            lines.append(f"About: {_clip(assum_text[e['assumption_id']], 160)}")
        if (e.get("interpretation") or "").strip():
            lines.append(f"Interpretation: {_clip(e['interpretation'], 200)}")
        if (e.get("limitations") or "").strip():
            lines.append(f"Limitations: {_clip(e['limitations'], 160)}")
        if (e.get("review_note") or "").strip():
            lines.append(f"Review note: {_clip(e['review_note'], 160)}")
        items.append(_item("evidence", _round_of(e), e.get("description"), meta, lines,
                           counted, ref=e["id"],
                           extra={"strength": e.get("strength") or 0,
                                  "review_status": e.get("review_status"), "label": label,
                                  "counted": counted, "similar_to": e.get("similar_to"),
                                  "direction": e.get("direction")}))
    return items


def _pivot_items(team_id):
    items = []
    for p in db.list_pivots(team_id):
        mini = (p.get("kind") or "formal") == "mini"
        kind_lbl = "Mini-pivot" if mini else "Pivot petition"
        title = f"{kind_lbl}: {_txt(p.get('proposed_change')) or '(no change described)'}"
        meta = (p.get("pivot_type") or "") + ("" if mini else f" · **{p.get('status')}**")
        lines = [f"From: {_clip(p.get('original_assum'), 160)}" if p.get("original_assum") else "",
                 f"Because: {_clip(p.get('challenge_evid'), 200)}" if p.get("challenge_evid") else "",
                 f"Affects: {_clip(p.get('affected_block'), 80)}" if p.get("affected_block") else "",
                 f"Committee: {_clip(p.get('committee_note'), 160)}" if p.get("committee_note") else ""]
        substantial = (not mini) or bool(_txt(p.get("challenge_evid")))
        items.append(_item("pivot", _round_of(p), title, meta.strip(" ·"), lines, substantial,
                           ref=p["id"], extra={"mini": mini, "status": p.get("status")}))
    return items


def _partner_items(team_id):
    items = []
    for p in db.list_partners(team_id):
        lines = [f"Commitment: {_clip(p.get('commitment'), 200)}" if p.get("commitment") else "",
                 f"Evidence: {_clip(p.get('evidence'), 200)}" if p.get("evidence") else ""]
        items.append(_item("partner", _round_of(p), p.get("name"), "", lines,
                           bool(_txt(p.get("evidence"))), ref=p["id"]))
    return items


_JOURNAL_FIELDS = (("Expected", "expected"), ("What happened", "occurred"),
                   ("Assumption", "assumption"), ("Changed my mind", "changed_mind"),
                   ("Overlooked", "overlooked"), ("Do differently", "differently"),
                   ("Contribution", "contribution"), ("Focus", "focus_answer"))


def _journal_items(team_id, assum_text):
    items = []
    for r in db.list_reflections(team_id):
        texts = [r.get(k) for _l, k in _JOURNAL_FIELDS]
        lines = [f"{lbl}: {_clip(r.get(k), 220)}" for lbl, k in _JOURNAL_FIELDS
                 if _txt(r.get(k))]
        if r.get("assumption_id") in assum_text:
            lines.insert(0, f"About assumption: {_clip(assum_text[r['assumption_id']], 140)}")
        meta = (r.get("perspective") or "")
        items.append(_item("journal", _round_of(r), f"{r.get('student_name') or '(unnamed)'}",
                           meta, lines,
                           _words(*texts) >= 15 or (bool(r.get("assumption_id"))
                                                    and _words(*texts) >= 8),
                           ref=r["id"],
                           extra={"student": r.get("student_name") or "",
                                  "words": _words(*texts)}))
    return items


def _ai_items(team_id):
    items = []
    for log in db.list_ai_logs(team_id):
        audits = [log.get(k) for k in ("audit_a", "audit_u", "audit_d", "audit_i", "audit_t")]
        filled = sum(1 for a in audits if _txt(a))
        status = log.get("status") or "Unverified"
        title = (f"{log.get('tool_area') or 'AI assist'}"
                 + (f" — {log['use_type']}" if log.get("use_type") else ""))
        meta = f"**{status}** · AUDIT {filled}/5" + (f" · {log['ai_model']}" if log.get("ai_model") else "")
        lines = [f"Prompt: {_clip(log.get('prompt'), 160)}" if log.get("prompt") else "",
                 f"Verify plan: {_clip(log.get('verify_plan'), 160)}" if log.get("verify_plan") else ""]
        substantial = status in ("Verified", "Rejected", "Modified") or filled >= 2
        items.append(_item("ai", _round_of(log), title, meta, lines, substantial, ref=log["id"],
                           extra={"status": status}))
    return items


def _concept_items(team_id, upto_round):
    items = []
    for r in range(1, upto_round + 1):
        answers = db.get_round_answers(team_id, r)
        for concept, raw in answers.items():
            stt = logic.concept_answer_status(team_id, r, concept, answers)
            if not stt["text"] and stt["quiz"] is None:
                continue
            meta = "✅ complete" if stt["done"] else "incomplete"
            items.append(_item("concept", r, concept, meta,
                               [_clip(stt["text"], 300)] if stt["text"] else [],
                               bool(stt["done"]), extra={"done": bool(stt["done"])}))
    return items


# --------------------------------------------------------------------------- #
# Public: all items, grouped views
# --------------------------------------------------------------------------- #
def team_current_round(team_id):
    return logic._team_game_round(team_id)


def work_items(team_id):
    """Every piece of the team's work as a uniform item, sorted by round then kind."""
    cur = team_current_round(team_id)
    assums = db.list_assumptions(team_id)
    assum_text = {a["id"]: a.get("text") or "" for a in assums}
    ev_by, ex_by = {}, {}
    for e in db.list_evidence(team_id):
        if e.get("assumption_id"):
            ev_by.setdefault(e["assumption_id"], []).append(e)
    for e in db.list_experiments(team_id):
        if e.get("assumption_id"):
            ex_by.setdefault(e["assumption_id"], []).append(e)
    items = (_canvas_items(team_id) + _assumption_items(team_id, ev_by, ex_by)
             + _experiment_items(team_id, assum_text) + _evidence_items(team_id, assum_text)
             + _pivot_items(team_id) + _partner_items(team_id)
             + _concept_items(team_id, cur) + _journal_items(team_id, assum_text)
             + _ai_items(team_id))
    items.sort(key=lambda i: (i["round"], KIND_ORDER[i["kind"]], str(i.get("ref") or "")))
    return items


def in_rounds(items, rounds):
    """Filter items to a set of rounds (None = all). Round-0 (not recorded) items are
    kept only when the filter includes 0."""
    if rounds is None:
        return list(items)
    rs = set(rounds)
    return [i for i in items if i["round"] in rs]


def by_round(items):
    """{round: {kind: [items]}} with rounds ascending."""
    out = {}
    for i in items:
        out.setdefault(i["round"], {}).setdefault(i["kind"], []).append(i)
    return dict(sorted(out.items()))


def round_counts(items):
    """{round: {kind: (substantial, total)}}."""
    out = {}
    for r, kinds in by_round(items).items():
        out[r] = {k: (sum(1 for i in v if i["substantial"]), len(v)) for k, v in kinds.items()}
    return out


@db.run_memo
def round_status(team_id, rnd):
    """Commitment + score for one round (frozen for ended rounds, live for the current)."""
    if not rnd:
        return {"committed": None, "score": None, "grade": None, "finalized": None}
    cur = team_current_round(team_id)
    if rnd > cur:
        return {"committed": None, "score": None, "grade": None, "finalized": None}
    row = db.get_commitment(team_id, rnd)
    rs = logic.round_score(team_id, rnd)
    sd = rs.get("strands") or {}
    return {"committed": bool(row and row.get("committed")),
            "committed_at": (row or {}).get("committed_at"),
            "score": rs.get("score"), "grade": rs.get("grade"),
            "finalized": bool(rs.get("finalized")),
            "adjustment": rs.get("adjustment") or 0, "adjust_reason": rs.get("adjust_reason"),
            "reasoning": sd.get("reasoning"), "completion": sd.get("completion"),
            "reflection": sd.get("reflection"), "criteria": sd.get("criteria") or {}}


def timeline_rows(team_id, items, rounds):
    """One row per round for an overview table."""
    counts = round_counts(items)
    cur = team_current_round(team_id)
    # Only the kinds of work that appear somewhere, so the table stays readable.
    used = {k for c in counts.values() for k in c} or {"canvas", "evidence"}
    rows = []
    for r in rounds:
        c = counts.get(r, {})
        stt = round_status(team_id, r)
        row = {"Round": round_label(r) + (" (current)" if r == cur else ""),
               "Committed": ("—" if stt["committed"] is None
                             else ("✅" if stt["committed"] else "❌"))}
        if stt["score"] is not None:
            row["Score"] = f"{stt['score']:.0f}" + ("" if stt["finalized"] else " (live)")
        else:
            row["Score"] = "—"
        for k, _lbl, icon in KINDS:
            if k not in used:
                continue
            s, t = c.get(k, (0, 0))
            row[f"{icon} {KIND_SHORT[k]}"] = (f"{s}" if s == t else f"{s} (+{t - s})") if t else ""
        rows.append(row)
    return rows


def rounds_present(items):
    return sorted({i["round"] for i in items})


# --------------------------------------------------------------------------- #
# Report — built as simple blocks, then rendered
#   ("h1"|"h2"|"h3"|"p"|"note", text)
#   ("kv", [(label, value), ...])
#   ("table", headers, rows)
#   ("items", [(title, meta, [lines]), ...])
#   ("bullets", [text, ...])
# --------------------------------------------------------------------------- #
def _team_header(team_id):
    t = db.get_team(team_id) or {}
    g = db.get_game(t.get("game_id")) if t.get("game_id") else None
    vn = (db.get_venture_name(team_id) or {}).get("name") or ""
    return t, g, vn


def _settled_assumptions(items):
    return [i for i in items if i["kind"] == "assumption"
            and i.get("status") in ("Supported", "Refuted")]


def _glance(team_id, items):
    subst = [i for i in items if i["substantial"]]

    def n(kind, pred=lambda i: True):
        return sum(1 for i in subst if i["kind"] == kind and pred(i))
    assums = [i for i in items if i["kind"] == "assumption"]
    exps = [i for i in items if i["kind"] == "experiment"]
    evs = [i for i in items if i["kind"] == "evidence"]
    val = logic.compute_valuation(team_id) or {}
    return [
        ("Assumptions named", f"{len(assums)} ({sum(1 for a in assums if a.get('status') == 'Supported')} "
                              f"supported, {sum(1 for a in assums if a.get('status') == 'Refuted')} "
                              f"refuted, {sum(1 for a in assums if a.get('status') == 'Testing')} testing)"),
        ("Experiments", f"{len(exps)} designed, {sum(1 for e in exps if e.get('outcome') in RESOLVED)} "
                        "with results"),
        ("Evidence items counted", f"{sum(1 for e in evs if e.get('counted'))} "
                                   f"(of {len(evs)} logged; "
                                   f"{sum(1 for e in evs if e.get('counted') and (e.get('strength') or 0) >= 6)} "
                                   "behavioral)"),
        ("Canvas revisions with changes", str(n("canvas"))),
        ("Pivots / course corrections", str(n("pivot"))),
        ("Journal entries (substantive)", str(n("journal"))),
        ("Simulated venture value", f"${val.get('valuation', 0):,.0f}" if val else "—"),
    ]


def _highlights(items):
    """Key learning: settled assumptions with what settled them, resolved experiments,
    strongest counted evidence, and pivots — the substance of the record."""
    blocks = []
    settled = _settled_assumptions(items)
    if settled:
        blocks.append(("h3", "Assumptions the evidence has settled"))
        blocks.append(("items", [(i["title"], i["meta"], i["lines"]) for i in settled]))
    resolved = [i for i in items if i["kind"] == "experiment" and i.get("outcome") in RESOLVED]
    if resolved:
        blocks.append(("h3", "Experiments with results"))
        blocks.append(("items", [(i["title"], f"{round_label(i['round'])} · {i['meta']}",
                                  [ln for ln in i["lines"] if ln.startswith(
                                      ("Observed", "Learned", "Decision", "Result"))])
                                 for i in resolved[-REPORT_ITEMS_PER_KIND:]]))
    strong = sorted([i for i in items if i["kind"] == "evidence" and i.get("counted")
                     and i.get("review_status") not in ("Pending review", "Needs artifact")],
                    key=lambda i: -(i.get("strength") or 0))[:5]
    if strong:
        blocks.append(("h3", "Strongest evidence on record"))
        blocks.append(("items", [(i["title"], f"{round_label(i['round'])} · {i['meta']}",
                                  [ln for ln in i["lines"] if ln.startswith(("Source", "About"))])
                                 for i in strong]))
    piv = [i for i in items if i["kind"] == "pivot" and i["substantial"]]
    if piv:
        blocks.append(("h3", "How the venture changed direction"))
        blocks.append(("items", [(i["title"], f"{round_label(i['round'])}"
                                  + (f" · {i['meta']}" if i["meta"] else ""), i["lines"])
                                 for i in piv]))
    if not blocks:
        blocks.append(("p", "No assumption has been settled and no experiment has a result yet."))
    return blocks


def _current_model(team_id):
    blocks = []
    for ct in content.CANVAS_TYPES:
        latest = db.latest_canvas(team_id, ct)
        if not latest:
            continue
        name, defs = CANVAS_DEFS.get(ct, (ct, []))
        data = latest.get("data") or {}
        rows = [(lbl, _clip(data.get(k), 260)) for k, lbl, _h in defs if _txt(data.get(k))]
        if rows:
            blocks.append(("h3", f"{name} (v{latest['version']}, {round_label(_round_of(latest))})"))
            blocks.append(("kv", rows))
    if not blocks:
        blocks.append(("p", "No canvas has been saved yet."))
    return blocks


def _open_items(team_id, items, cur):
    out = []
    for i in items:
        if i["kind"] == "assumption" and i.get("importance", 0) >= 4 \
                and i.get("status") in ("Untested", "Ignored"):
            out.append(f"High-importance assumption still {i['status'].lower()}: {i['title']}")
    for i in items:
        if i["kind"] == "experiment" and i.get("outcome") in ("Designed", "Running") \
                and i["round"] and i["round"] < cur:
            out.append(f"Experiment designed in {round_label(i['round'])} with no result yet: "
                       f"{i['title']}")
    for i in items:
        if i["kind"] == "evidence" and i.get("review_status") in ("Pending review", "Needs artifact"):
            out.append(f"Evidence waiting for review ({i['review_status']}): {i['title']}")
    return out


def _round_blocks(team_id, items, rounds, audience, cur):
    blocks = []
    grouped = by_round(items)
    for r in sorted(rounds, reverse=True):
        kinds = grouped.get(r, {})
        stt = round_status(team_id, r)
        head = round_label(r) + (" — current round" if r == cur else "")
        blocks.append(("h3", head))
        bits = []
        if stt["committed"] is not None:
            bits.append("committed" if stt["committed"] else "not committed")
        if stt["score"] is not None:
            bits.append(f"score {stt['score']:.0f}/100"
                        + (" (frozen)" if stt["finalized"] else " (live estimate)"))
        if bits:
            blocks.append(("note", " · ".join(bits)))
        any_listed = False
        minor = []
        for k, lbl, icon in KINDS:
            its = kinds.get(k, [])
            if not its:
                continue
            subst = [i for i in its if i["substantial"]]
            n_minor = len(its) - len(subst)
            if n_minor:
                minor.append(f"{lbl} ({n_minor})")
            if k == "journal" and audience == "team":
                # Teammates' journal text stays private to each student and the instructor.
                if subst:
                    names = sorted({i.get("student") or "?" for i in subst})
                    blocks.append(("p", f"{icon} **{lbl}:** {len(subst)} substantive "
                                        f"entr{'y' if len(subst) == 1 else 'ies'} "
                                        f"({', '.join(names)})"))
                    any_listed = True
                continue
            if not subst:
                continue
            shown = subst[:REPORT_ITEMS_PER_KIND]
            blocks.append(("p", f"{icon} **{lbl}** ({len(subst)})"))
            blocks.append(("items", [(i["title"], i["meta"], i["lines"][:8]) for i in shown]))
            if len(subst) > len(shown):
                blocks.append(("note", f"…and {len(subst) - len(shown)} more."))
            any_listed = True
        if not any_listed:
            blocks.append(("p", "No substantial work recorded in this round."))
        if minor:
            blocks.append(("note", "Also logged (not counted as substantial): "
                                   + ", ".join(minor) + "."))
    return blocks


def _instructor_blocks(team_id, items, rounds, cur):
    blocks = [("h2", "Instructor notes")]
    # Scores
    rows = []
    for r in [x for x in sorted(rounds) if x and x <= cur]:
        stt = round_status(team_id, r)
        crit = stt.get("criteria") or {}
        rows.append([str(r), "yes" if stt["committed"] else "no",
                     "—" if stt["score"] is None else f"{stt['score']:.1f}"
                     + ("" if stt["finalized"] else " live"),
                     _fmt(stt.get("reasoning")), _fmt(stt.get("completion")),
                     _fmt(stt.get("reflection")),
                     " ".join(f"{c}:{v['level']}" for c, v in crit.items()) or "—",
                     (f"{stt['adjustment']:+g} ({stt['adjust_reason']})"
                      if stt.get("adjustment") else "")])
    if rows:
        blocks.append(("h3", "Round scores"))
        blocks.append(("table", ["Round", "Committed", "Score", "Reasoning", "Completion",
                                 "Reflection", "R1–R5 levels", "Adjustment"], rows))
    # Review status
    evs = [i for i in items if i["kind"] == "evidence"]
    counts = {}
    for e in evs:
        counts[e.get("label")] = counts.get(e.get("label"), 0) + 1
    if counts:
        blocks.append(("h3", "Evidence review status"))
        blocks.append(("kv", sorted(((k, str(v)) for k, v in counts.items()),
                                    key=lambda kv: -int(kv[1]))))
    # Participation
    t = db.get_team(team_id) or {}
    members = logic.team_member_names(t)
    journal = [i for i in items if i["kind"] == "journal"]
    names = sorted(set(members) | {i.get("student") for i in journal if i.get("student")})
    jr = [r for r in sorted(rounds) if r and r <= cur]
    if names and jr:
        prow = []
        for nm in names:
            mine = {i["round"]: i for i in journal if i.get("student") == nm}
            prow.append([nm] + [("✓" if mine[r]["substantial"] else "·") if r in mine else "—"
                                for r in jr]
                        + [str(sum(i.get("words", 0) for i in mine.values()))])
        blocks.append(("h3", "Journal participation"))
        blocks.append(("note", "✓ substantive entry · · short entry · — none"))
        blocks.append(("table", ["Member"] + [f"R{r}" for r in jr] + ["Words"], prow))
    # AI use
    ai = [i for i in items if i["kind"] == "ai"]
    if ai:
        decided = sum(1 for i in ai if i.get("status") in ("Verified", "Rejected", "Modified"))
        blocks.append(("h3", "AI use"))
        blocks.append(("p", f"{len(ai)} AI-assist log(s); {decided} evaluated "
                            f"(verified / rejected / modified), {len(ai) - decided} unverified."))
    # Instructor-only follow-ups (the coaching guidance itself is near the top)
    import guidance
    pts = [a["text"] for a in guidance.coaching(team_id)["instructor_actions"]]
    for i in items:
        if i["kind"] == "evidence" and i.get("similar_to"):
            pts.append(f"Possible near-duplicate evidence (similar to item #{i['similar_to']}): "
                       f"{i['title']}")
        if i["kind"] == "assumption" and i.get("status_source") == "instructor":
            pts.append(f"Assumption status set by instructor: {i['title']} ({i.get('status')})")
    blocks.append(("h3", "Your follow-ups"))
    blocks.append(("bullets", pts) if pts else ("p", "Nothing waiting on you for this team."))
    return blocks


def coaching_blocks(team_id, audience):
    """Constructive feedback (see guidance.coaching): strengths, what to strengthen with a
    concrete 'try', questions to discuss and next steps. The team version uses wording
    that names no individual member."""
    import guidance
    c = guidance.coaching(team_id)
    inst = audience == "instructor"
    blocks = [("h2", "Coaching guidance" if inst else "Feedback: what's working and what's next")]
    if inst:
        a = c["attention"]
        blocks.append(("p", f"{a['icon']} **{a['level']}**"
                            + (f" — {a['top']}" if a["top"] else "")))
    else:
        blocks.append(("note", "Generated from your record by the Foundry. Your instructor may "
                               "add to it or send you their own notes."))
    blocks.append(("h3", "What's working"))
    blocks.append(("bullets", c["strengths"]) if c["strengths"]
                  else ("p", "Not enough tested work yet to point to — the first resolved "
                             "experiment will change that."))
    if c["growth"]:
        blocks.append(("h3", "What to strengthen"))
        blocks.append(("items", [((g["text"] if inst else g["team_text"]),
                                  ("priority " + "●" * g["severity"]) if inst else "",
                                  [f"Try: {g['try']}"]) for g in c["growth"]]))
    blocks.append(("h3", "Questions to discuss" if inst else "Questions for your next team meeting"))
    blocks.append(("bullets", c["questions"]))
    blocks.append(("h3", "Next steps"))
    blocks.append(("bullets", c["next_steps"]))
    return blocks


def _fmt(v):
    return "—" if v is None else f"{v:g}" if isinstance(v, (int, float)) else str(v)


def build_report(team_id, audience="team", rounds=None):
    """The summary report for one team as a dict: {title, filename_stem, blocks}.

    audience: "team" or "instructor". rounds: iterable of round numbers to cover in
    the round-by-round section (default: every round so far, plus "not recorded").
    Highlights, the current model and open items always reflect the whole record."""
    audience = "instructor" if audience == "instructor" else "team"
    t, g, vn = _team_header(team_id)
    cur = team_current_round(team_id)
    all_items = work_items(team_id)
    present = rounds_present(all_items)
    if rounds is None:
        rounds = sorted(set(range(1, cur + 1)) | ({UNSTAMPED} if UNSTAMPED in present else set()))
    rounds = sorted(set(rounds))
    covered = in_rounds(all_items, rounds)
    real = [r for r in rounds if r]
    span = (f"Rounds {min(real)}–{max(real)}" if len(real) > 1
            else (f"Round {real[0]}" if real else "All rounds"))

    who = "Instructor report" if audience == "instructor" else "Team report"
    title = f"{t.get('name', 'Team')} — {who}"
    members = logic.team_member_names(t)
    blocks = [("h1", title),
              ("kv", [("Venture", vn or "(not named yet)"),
                      ("Section / game", (g or {}).get("name", "—")),
                      ("Members", ", ".join(members) if members else "—"),
                      ("Stage", t.get("stage") or "—"),
                      ("Covers", f"{span} · current round {cur} of {logic.total_rounds()}"),
                      ("Generated", datetime.now().strftime("%Y-%m-%d %H:%M"))]),
              ("h2", "At a glance"), ("kv", _glance(team_id, all_items))]
    blocks += coaching_blocks(team_id, audience)
    blocks += [("h2", "Key learning")] + _highlights(all_items)
    blocks += [("h2", "The business model now")] + _current_model(team_id)
    blocks += [("h2", "Round by round")]
    blocks += [("note", "Substantial work only: canvas versions that changed something, counted "
                        "evidence, experiments with a hypothesis or result, assumptions that "
                        "matter or were tested, pivots backed by evidence, complete concept "
                        "answers and journal entries with real content. Minor items are counted "
                        "at the end of each round.")]
    blocks += _round_blocks(team_id, covered, rounds, audience, cur)
    opens = _open_items(team_id, all_items, cur)
    if audience == "team":
        blocks += [("h2", "Open risks and next steps")]
        blocks += ([("bullets", opens)] if opens
                   else [("p", "No high-importance assumption is untested and nothing is waiting.")])
    else:
        blocks += _instructor_blocks(team_id, all_items, rounds, cur)
    stem = re.sub(r"[^A-Za-z0-9_-]+", "_", f"{t.get('name', 'team')}_{audience}_report").strip("_")
    return {"title": title, "filename_stem": stem, "blocks": blocks, "audience": audience}


# --------------------------------------------------------------------------- #
# Renderers
# --------------------------------------------------------------------------- #
def _md_cell(s):
    return _txt(s).replace("|", "\\|")


def _md_text(s):
    # User text: keep it on one line and stop it from starting a heading/list.
    t = _txt(s)
    return re.sub(r"^([#>\-*+]|\d+\.)", r"\\\1", t)


def to_markdown(rep):
    out = []
    for b in rep["blocks"]:
        kind = b[0]
        if kind == "h1":
            out.append(f"# {_md_text(b[1])}\n")
        elif kind == "h2":
            out.append(f"\n## {b[1]}\n")
        elif kind == "h3":
            out.append(f"\n### {_md_text(b[1])}\n")
        elif kind == "p":
            out.append(f"{b[1]}\n")
        elif kind == "note":
            out.append(f"_{b[1]}_\n")
        elif kind == "kv":
            out.extend(f"- **{_md_text(k)}:** {_md_text(v)}" for k, v in b[1])
            out.append("")
        elif kind == "table":
            heads, rows = b[1], b[2]
            out.append("| " + " | ".join(heads) + " |")
            out.append("|" + "---|" * len(heads))
            out.extend("| " + " | ".join(_md_cell(c) for c in r) + " |" for r in rows)
            out.append("")
        elif kind == "bullets":
            out.extend(f"- {_md_text(x)}" for x in b[1])
            out.append("")
        elif kind == "items":
            for title, meta, lines in b[1]:
                out.append(f"- **{_md_text(title)}**" + (f" — {meta}" if meta else ""))
                out.extend(f"    - {_md_text(ln)}" for ln in lines)
            out.append("")
    return "\n".join(out).strip() + "\n"


def _strip_md(s):
    return re.sub(r"\*\*(.+?)\*\*", r"\1", _txt(s))


def to_text(rep):
    """Plain text (for the team Inbox, which shows messages as plain text)."""
    out = []
    for b in rep["blocks"]:
        kind = b[0]
        if kind == "h1":
            out += [b[1].upper(), "=" * min(70, len(b[1])), ""]
        elif kind == "h2":
            out += ["", b[1].upper(), "-" * min(70, len(b[1]))]
        elif kind == "h3":
            out += ["", b[1]]
        elif kind in ("p", "note"):
            out.append(_strip_md(b[1]))
        elif kind == "kv":
            out.extend(f"  {k}: {_strip_md(v)}" for k, v in b[1])
        elif kind == "table":
            out.append("  " + " | ".join(b[1]))
            out.extend("  " + " | ".join(_txt(c) for c in r) for r in b[2])
        elif kind == "bullets":
            out.extend(f"  • {_txt(x)}" for x in b[1])
        elif kind == "items":
            for title, meta, lines in b[1]:
                out.append(f"  • {_txt(title)}" + (f" — {_strip_md(meta)}" if meta else ""))
                out.extend(f"      {_txt(ln)}" for ln in lines)
    return "\n".join(out).strip() + "\n"


_CSS = """
body{font-family:-apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;color:#1f2933;
 max-width:860px;margin:32px auto;padding:0 24px;line-height:1.45;font-size:14px}
h1{font-size:24px;margin:0 0 8px;color:#102a43}
h2{font-size:18px;margin:28px 0 8px;padding-bottom:4px;border-bottom:2px solid #d9e2ec;color:#102a43}
h3{font-size:15px;margin:18px 0 6px;color:#243b53}
p{margin:6px 0}.note{color:#627d98;font-size:12.5px;font-style:italic}
dl.kv{display:grid;grid-template-columns:max-content 1fr;gap:3px 14px;margin:6px 0}
dl.kv dt{font-weight:600;color:#486581}dl.kv dd{margin:0}
ul.items{margin:4px 0 10px;padding-left:18px}ul.items>li{margin:5px 0}
ul.items .meta{color:#486581;font-size:12.5px}
ul.items ul{margin:2px 0;padding-left:16px;color:#334e68;font-size:13px;list-style:circle}
table{border-collapse:collapse;margin:6px 0 12px;font-size:12.5px;width:100%}
th,td{border:1px solid #d9e2ec;padding:4px 6px;text-align:left;vertical-align:top}
th{background:#f0f4f8}
@media print{body{margin:0;max-width:none}h2{break-after:avoid}h3{break-after:avoid}
 ul.items>li,tr{break-inside:avoid}}
"""


def _h(s):
    return _html.escape(_txt(s))


def _h_md(s):
    """Escape, then honour the **bold** used in generated (not user) meta strings."""
    return re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", _h(s))


def to_html(rep):
    out = [f"<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
           f"<title>{_h(rep['title'])}</title><style>{_CSS}</style></head><body>"]
    for b in rep["blocks"]:
        kind = b[0]
        if kind in ("h1", "h2", "h3"):
            out.append(f"<{kind}>{_h(b[1])}</{kind}>")
        elif kind == "p":
            out.append(f"<p>{_h_md(b[1])}</p>")
        elif kind == "note":
            out.append(f"<p class='note'>{_h_md(b[1])}</p>")
        elif kind == "kv":
            out.append("<dl class='kv'>" + "".join(f"<dt>{_h(k)}</dt><dd>{_h(v)}</dd>"
                                                   for k, v in b[1]) + "</dl>")
        elif kind == "table":
            out.append("<table><tr>" + "".join(f"<th>{_h(x)}</th>" for x in b[1]) + "</tr>"
                       + "".join("<tr>" + "".join(f"<td>{_h(c)}</td>" for c in r) + "</tr>"
                                 for r in b[2]) + "</table>")
        elif kind == "bullets":
            out.append("<ul class='items'>" + "".join(f"<li>{_h(x)}</li>" for x in b[1]) + "</ul>")
        elif kind == "items":
            lis = []
            for title, meta, lines in b[1]:
                sub = ("<ul>" + "".join(f"<li>{_h(ln)}</li>" for ln in lines) + "</ul>") if lines else ""
                lis.append(f"<li><strong>{_h(title)}</strong>"
                           + (f" <span class='meta'>— {_h_md(meta)}</span>" if meta else "")
                           + sub + "</li>")
            out.append("<ul class='items'>" + "".join(lis) + "</ul>")
    out.append("<p class='note'>Generated by Venture Foundry. Scores and strengths are "
               "instructional estimates from the team's record.</p></body></html>")
    return "\n".join(out)


def cohort_zip(team_ids, audience="instructor", rounds=None):
    """A .zip of every listed team's report (HTML + Markdown), as bytes."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for tid in team_ids:
            rep = build_report(tid, audience, rounds)
            zf.writestr(f"{rep['filename_stem']}.html", to_html(rep))
            zf.writestr(f"{rep['filename_stem']}.md", to_markdown(rep))
    return buf.getvalue()


def item_to_dict(i):
    """JSON-safe export of an item (for CSV/JSON downloads)."""
    return {"round": i["round"], "kind": KIND_LABEL[i["kind"]], "title": i["title"],
            "detail": _strip_md(i["meta"]), "lines": " | ".join(i["lines"]),
            "substantial": i["substantial"]}


def items_json(items):
    return json.dumps([item_to_dict(i) for i in items], indent=2)
