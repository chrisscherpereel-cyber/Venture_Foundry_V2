"""
guidance.py — "what should happen next" for the instructor and the team.

1. ``coaching(team_id)`` — constructive feedback read from a team's record:
   * **strengths** — specific things done well, named so the team repeats them;
   * **growth** — observation + a concrete "try this", with a severity (1–3);
   * **questions** — Socratic questions built from the team's own assumptions,
     experiments and evidence, to ask in class or a check-in;
   * **next_steps** — the few most useful moves for the coming round;
   * **instructor_actions** — things only the instructor can do for this team
     ({text, page}).
   Plus an **attention** level (On track / Watch / Needs attention) for triage.
   It is a set of rules over the record — instructional guidance, not a verdict —
   and every message is editable before anything is sent.

2. ``feedback_draft(team, c)`` — a ready-to-edit message built from (1).

3. ``director_todo(teams, rnd)`` — the instructor's prioritized to-do list, each
   item pointing to the page (and team) where it gets done.

4. ``student_path(team, rnd)`` — the team's ordered path through the round,
   including which members have written their own journal entry, ending at Commit.

Read-only, except where a view sends a message.
"""

import db
import logic
import report

FEEDBACK_SUBJECT = "Coaching feedback"
ATTENTION_LEVELS = [(6, "Needs attention", "🔴"), (3, "Watch", "🟡"), (0, "On track", "🟢")]


def _q(text, n=90):
    """Quote a piece of the team's own text, shortened."""
    return "“" + report._clip(text, n) + "”"


def _norm(name):
    return " ".join((name or "").lower().split())


# --------------------------------------------------------------------------- #
# Coaching
# --------------------------------------------------------------------------- #
@db.run_memo
def coaching(team_id):
    team = db.get_team(team_id) or {}
    cur = report.team_current_round(team_id)
    items = report.work_items(team_id)
    subst = [i for i in items if i["substantial"]]
    assums = [i for i in items if i["kind"] == "assumption"]
    exps_raw = db.list_experiments(team_id)
    counted = db.list_counted_evidence(team_id)
    scored = logic.scored_evidence(team_id)
    pivots = [i for i in items if i["kind"] == "pivot" and i["substantial"]]
    canv = [i for i in items if i["kind"] == "canvas" and i["substantial"]]
    strengths, growth, questions, actions = [], [], [], []

    def grow(sev, text, try_, team_text=None, key=""):
        growth.append({"severity": sev, "text": text, "try": try_,
                       "team_text": team_text or text, "key": key})

    # ---- what the record says --------------------------------------------
    settled = [a for a in assums if a.get("status") in ("Supported", "Refuted")]
    refuted = [a for a in settled if a["status"] == "Refuted"]
    resolved = [e for e in exps_raw if e.get("outcome") in report.RESOLVED]
    supports = [e for e in counted if e.get("direction") == "Supports"]
    contradicts = [e for e in counted if e.get("direction") == "Contradicts"]
    behavioral = sorted([e for e in scored if (e.get("strength") or 0) >= 6],
                        key=lambda e: -(e.get("strength") or 0))
    opinion = [e for e in scored if (e.get("strength") or 0) <= 2]
    high_untested = sorted([a for a in assums if a.get("importance", 0) >= 4
                            and a.get("status") in ("Untested", "Ignored")],
                           key=lambda a: (-a.get("importance", 0), a["round"] or 99))
    learn_rounds = sorted({a["round"] for a in refuted if a["round"]}
                          | {p["round"] for p in pivots if p["round"]}
                          | {e.get("result_round") or e.get("round") or 0
                             for e in resolved if e.get("outcome") == "Refuted"} - {0})

    # ---- strengths ---------------------------------------------------------
    for a in refuted[:1]:
        follow = ", and you changed course" if pivots else ""
        strengths.append(f"Let evidence overrule a hunch: {_q(a['title'])} was refuted{follow}. "
                         "Being wrong early and cheaply is exactly the point.")
    for a in [x for x in settled if x["status"] == "Supported"][:1]:
        strengths.append(f"Took {_q(a['title'])} all the way to a supported result.")
    if contradicts:
        strengths.append(f"Logged {len(contradicts)} piece(s) of evidence that cut against your "
                         "own assumptions — the honesty investors look for.")
    if behavioral:
        strengths.append(f"Gathered {len(behavioral)} behavioral evidence item(s) — what people "
                         f"did, not just said — e.g. {_q(behavioral[0].get('description'), 70)}.")
    prereg = [e for e in resolved if e.get("predicted_outcome")
              and (e.get("success_value") is not None or (e.get("success_threshold") or "").strip())]
    if prereg:
        strengths.append(f"Set a prediction and pass/fail thresholds before running "
                         f"{_q(prereg[0].get('hypothesis') or prereg[0].get('card_type'), 70)}.")
    cal = logic.calibration_summary(team_id)
    if cal["n"] >= 2 and cal["overconfidence_gap"] is not None and cal["overconfidence_gap"] <= 10:
        strengths.append(f"Well-calibrated predictions: {cal['hit_rate']:.0f}% came true at an "
                         f"average {cal['avg_confidence']:.0f}% confidence.")
    for p in pivots[:1]:
        because = next((ln for ln in p["lines"] if ln.startswith("Because")), "")
        strengths.append(f"Changed direction for a reason — {p['title']}"
                         + (f" ({because[len('Because: '):]})" if because else "") + ".")
    if learn_rounds:
        after = [c for c in canv if c["round"] and c["round"] >= learn_rounds[0]
                 and not c["title"].endswith("first draft")]
        if after:
            strengths.append(f"Updated the model after learning: {after[-1]['title']}.")
    streak = _commit_streak(team_id, cur)
    if streak >= 2:
        strengths.append(f"Committed on time {streak} rounds in a row.")
    partners = [i for i in items if i["kind"] == "partner" and i["substantial"]]
    if partners:
        strengths.append(f"Secured a partner commitment with evidence: {partners[0]['title']}.")
    ai_rate = logic.ai_verification_rate(team_id)
    if ai_rate is not None and ai_rate >= 0.7 and len(db.list_ai_logs(team_id)) >= 2:
        strengths.append(f"Checked AI output instead of trusting it ({ai_rate:.0%} of AI uses "
                         "verified, modified or rejected).")

    # ---- growth areas ------------------------------------------------------
    recent = [i for i in subst if i["round"] in (cur, cur - 1)]
    if cur >= 2 and not recent:
        grow(3, "Very little work is recorded in the last two rounds.",
             "Start with this round's path on the Round Briefing — finish one deliverable today.",
             key="quiet")
    for a in high_untested[:2]:
        old = a["round"] and a["round"] <= cur - 2
        grow(3 if old else 2,
             f"{_q(a['title'])} is rated importance {a.get('importance')}/5 but hasn't been tested"
             + (f" since Round {a['round']}." if old else "."),
             "Design the cheapest test that could prove it wrong — a few interviews about past "
             "behavior, or a simple landing page — and set pass/fail numbers before you run it.",
             key="untested")
    stale = [e for e in exps_raw if e.get("outcome") in ("Designed", "Running")
             and e.get("round") and e["round"] < cur]
    if stale:
        grow(2, f"{len(stale)} experiment(s) designed in an earlier round still have no result "
                f"(e.g. {_q(stale[0].get('hypothesis') or stale[0].get('card_type'), 70)}).",
             "Run it this round and record what happened — or retire it and note why.",
             key="stale")
    noreg = [e for e in exps_raw if e.get("round") and e.get("success_value") is None
             and not (e.get("predicted_outcome") or "").strip()]
    if noreg:
        grow(1, f"{len(noreg)} experiment(s) have no prediction or numeric threshold.",
             "Before running a test, write what you expect and the number that counts as a pass "
             "or a fail — it keeps you from explaining away the result.", key="noreg")
    if len(scored) >= 3 and len(opinion) / len(scored) >= 0.6:
        grow(2, f"Most of your accepted evidence ({len(opinion)} of {len(scored)}) is opinion or "
                "stated intent.",
             "Move up the evidence ladder: ask about the last time it happened, or ask for a "
             "small commitment — a sign-up, a deposit, their time.", key="ladder")
    if len(supports) >= 3 and not contradicts:
        grow(2, f"All {len(supports)} directional evidence items support your assumptions.",
             "For your most important assumption, write down the result that would change "
             "your mind — then go look for it.", key="onesided")
    if learn_rounds:
        k = learn_rounds[0]
        changed = [c for c in canv if c["round"] and c["round"] >= k
                   and not c["title"].endswith("first draft")]
        if not changed and canv:
            grow(2, f"You learned something important in Round {k} (a refuted assumption or a "
                    "pivot), but no canvas has changed since.",
                 "Update the blocks that depended on it — often Value Propositions, Customer "
                 "Segments or Revenue Streams — so the model matches what you now know.",
                 key="modelstale")
    if canv and cur >= 3:
        last = max((c["round"] for c in canv if c["round"]), default=0)
        if last and last <= cur - 2:
            grow(1, f"No canvas has been revised since Round {last}.",
                 "Revisit the Business Model Canvas with this round's evidence in hand.",
                 key="canvasold")
    prev = cur - 1
    if prev >= 1:
        row = db.get_commitment(team_id, prev)
        if not (row and row.get("committed")):
            grow(2, f"Round {prev} was not committed.",
                 "Commit before the deadline so your work is scored the way you intended.",
                 key="uncommitted")
    members = logic.team_member_names(team)
    if members and prev >= 1:
        wrote = {_norm(r.get("student_name")) for r in db.list_reflections(team_id)
                 if r.get("round") == prev}
        missing = [m for m in members if _norm(m) not in wrote]
        if missing:
            grow(1, f"No Round {prev} journal entry from: {', '.join(missing)}.",
                 "Each member writes their own short entry in the Decision Journal every round.",
                 team_text=f"Not every member wrote a journal entry in Round {prev}.",
                 key="journal")
    unv = logic.ai_unverified_count(team_id)
    if unv >= 2:
        grow(1, f"{unv} AI-assist logs are still unverified.",
             "Link each AI claim to a test or a source, then mark it verified, modified or "
             "rejected.", key="ai")
    linked = [e for e in counted if e.get("assumption_id") and (e.get("origin") in db.REAL_ORIGINS)]
    thin = [e for e in linked if not (e.get("interpretation") or "").strip()
            and not (e.get("limitations") or "").strip()]
    if len(linked) >= 2 and len(thin) / len(linked) >= 0.5:
        grow(1, f"{len(thin)} of {len(linked)} linked evidence items say nothing about what they "
                "mean or their limits.",
             "Add one line on what each item means for the assumption and one on what it can't "
             "tell you.", key="interpret")
    carried = logic.outstanding_prior(team_id, cur) if cur == db.current_round() else []
    if carried:
        grow(1, f"{len(carried)} item(s) from earlier rounds are unfinished.",
             "Finish carried-over work first — it's listed at the top of this round's path.",
             key="carried")

    # ---- questions to ask -------------------------------------------------
    if high_untested:
        questions.append(f"What must be true for {_q(high_untested[0]['title'])}? What is the "
                         "cheapest way to find out if it isn't?")
    ref_exp = [e for e in resolved if e.get("outcome") == "Refuted"]
    if ref_exp:
        e = ref_exp[0]
        questions.append(f"What did {_q(e.get('hypothesis') or e.get('card_type'), 70)} teach "
                         "you, and which part of your model changes because of it?")
    if len(supports) >= 3 and not contradicts:
        top = next((a for a in assums if a.get("status") == "Supported"), None) or \
            (assums[0] if assums else None)
        if top:
            questions.append(f"What result would make you abandon {_q(top['title'])}?")
    weak_top = sorted(counted, key=lambda e: -(e.get("strength") or 0))
    if weak_top and (weak_top[0].get("strength") or 0) <= 4:
        questions.append(f"Is {_q(weak_top[0].get('description'), 70)} evidence of what people "
                         "say, or of what they do?")
    if pivots:
        chg = pivots[0]["title"].split(": ", 1)[-1]
        questions.append(f"Which new assumptions does {_q(chg, 60)} create, and which is riskiest?")
    if cal["n"] >= 2 and (cal["overconfidence_gap"] or 0) > 20:
        questions.append(f"Your predictions ran about {cal['overconfidence_gap']:.0f} points more "
                         "confident than the results. What made you so sure?")
    for generic in ("Which assumption could invalidate the entire model?",
                    "What is the least expensive way to test it?",
                    "What result would cause you to change direction?"):
        if len(questions) >= 3:
            break
        questions.append(generic)

    # ---- instructor-only actions -------------------------------------------
    pending = [e for e in db.list_evidence(team_id)
               if e.get("review_status") in ("Pending review", "Needs artifact")]
    if pending:
        actions.append({"text": f"Review {len(pending)} evidence item(s) waiting on Evidence Review.", "page": "Evidence Review"})
    sub = [p for p in db.list_pivots(team_id) if p.get("status") == "Submitted"]
    if sub:
        actions.append({"text": f"Decide {len(sub)} pivot petition(s) on Pivot Committee.", "page": "Pivot Committee"})
    dup = [i for i in items if i["kind"] == "evidence" and i.get("similar_to")]
    if dup:
        actions.append({"text": f"Check {len(dup)} possible near-duplicate evidence item(s).", "page": "Evidence Review"})
    ovr = [i for i in items if i["kind"] == "experiment" and i.get("override")]
    if ovr:
        actions.append({"text": f"Look at {len(ovr)} experiment outcome(s) the team overrode "
                                f"(e.g. {_q(ovr[0]['title'], 60)}).", "page": "Evidence Review"})
    unrated = _unrated_samples(team, cur)
    if unrated:
        actions.append({"text": f"Rate {unrated} sampled journal entr"
                                f"{'y' if unrated == 1 else 'ies'} on the Gradebook.",
                        "page": "Gradebook"})

    # ---- next steps + attention -------------------------------------------
    growth.sort(key=lambda g: -g["severity"])
    next_steps = []
    seen = set()
    for g in growth:
        if g["try"] not in seen:
            next_steps.append(g["try"])
            seen.add(g["try"])
        if len(next_steps) >= 3:
            break
    if not next_steps:
        next_steps.append("Keep going: pick your next-riskiest assumption and design a test that "
                          "could prove it wrong.")
    score = sum(g["severity"] for g in growth)
    level, icon = next((lv, ic) for th, lv, ic in ATTENTION_LEVELS if score >= th)
    return {"team_id": team_id, "round": cur, "strengths": strengths[:6], "growth": growth,
            "questions": questions[:5], "next_steps": next_steps, "instructor_actions": actions,
            "attention": {"score": score, "level": level, "icon": icon,
                          "top": growth[0]["text"] if growth else ""}}


def _commit_streak(team_id, cur):
    n = 0
    for r in range(cur, 0, -1):
        c = db.get_commitment(team_id, r)
        if c and c.get("committed"):
            n += 1
        elif r == cur:
            continue          # the open round doesn't break a streak yet
        else:
            break
    return n


def _unrated_samples(team, cur):
    ratings = {r["reflection_id"] for r in db.list_reflection_ratings(team["id"])}
    names = logic.team_member_names(team) or sorted(
        {r["student_name"] for r in db.list_reflections(team["id"]) if r.get("student_name")})
    n = 0
    for nm in names:
        for r in logic.reflection_sample(team["id"], nm, cur - 1):
            if r["id"] not in ratings:
                n += 1
    return n


# --------------------------------------------------------------------------- #
# Feedback message
# --------------------------------------------------------------------------- #
def feedback_draft(team, c, signature="Your instructor"):
    """(subject, body) of an editable coaching message built from coaching()."""
    name = team.get("display_name") or team.get("name") or "team"
    lines = [f"Hi {name},", "",
             f"Here is some feedback on your work through Round {c['round']}.", ""]
    if c["strengths"]:
        lines.append("WHAT'S WORKING")
        lines += [f"• {s}" for s in c["strengths"][:4]]
        lines.append("")
    if c["growth"]:
        lines.append("WHAT TO STRENGTHEN")
        for g in c["growth"][:3]:
            lines.append(f"• {g['team_text']}")
            lines.append(f"  Try: {g['try']}")
        lines.append("")
    if c["questions"]:
        lines.append("QUESTIONS TO BRING TO YOUR NEXT TEAM MEETING")
        lines += [f"• {q}" for q in c["questions"][:3]]
        lines.append("")
    lines.append("NEXT STEPS")
    lines += [f"{i}. {s}" for i, s in enumerate(c["next_steps"], 1)]
    lines += ["", f"— {signature}"]
    return f"{FEEDBACK_SUBJECT} — Round {c['round']}", "\n".join(lines)


def feedback_history(team_id):
    """Coaching messages already sent to the team, newest first."""
    return [m for m in db.list_messages(team_id)
            if (m.get("subject") or "").startswith(FEEDBACK_SUBJECT)]


def feedback_sent_this_round(team_id, rnd):
    return any(m.get("round") == rnd for m in feedback_history(team_id))


def ai_polish_prompt(body):
    return ("Rewrite this feedback to a student venture team so it is warm, specific and "
            "encouraging but honest. Keep every concrete point, the section headings and the "
            "numbered next steps; do not add new claims or scores. Plain text only.\n\n" + body)


# --------------------------------------------------------------------------- #
# Instructor to-do
# --------------------------------------------------------------------------- #
def director_todo(teams, rnd, include_coaching=True):
    """Prioritized list of what the instructor should do now. Each item:
    {priority, icon, label, detail, page, team_id (optional), mode (optional)}."""
    ids = [t["id"] for t in teams]
    out = []
    if not teams:
        return [{"priority": 0, "icon": "👥", "label": "Create your teams",
                 "detail": "Nothing else works until teams exist.", "page": "Team Setup"}]
    waiting = logic.review_queue(ids, rnd)
    if waiting:
        out.append({"priority": 1, "icon": "🔎", "label": f"Review {len(waiting)} evidence item(s)",
                    "detail": "Credit is held until you accept, downgrade or return them.",
                    "page": "Evidence Review"})
    pend = sum(1 for t in teams for p in db.list_pivots(t["id"]) if p.get("status") == "Submitted")
    if pend:
        out.append({"priority": 1, "icon": "🔄", "label": f"Decide {pend} pivot petition(s)",
                    "detail": "Teams are waiting on the committee.", "page": "Pivot Committee"})
    if include_coaching and rnd >= 2:
        needs = [t for t in teams if coaching(t["id"])["attention"]["level"] == "Needs attention"
                 and not feedback_sent_this_round(t["id"], rnd)]
        if needs:
            out.append({"priority": 2, "icon": "🧭",
                        "label": f"Send feedback to {len(needs)} team(s) that need attention",
                        "detail": ", ".join(t["name"] for t in needs[:4])
                                  + ("…" if len(needs) > 4 else ""),
                        "page": "Work Review", "mode": "team", "team_id": needs[0]["id"]})
        rest = [t for t in teams if not feedback_sent_this_round(t["id"], rnd) and t not in needs]
        if rest and not needs:
            out.append({"priority": 3, "icon": "💬",
                        "label": f"Send coaching feedback ({len(rest)} team(s) not yet this round)",
                        "detail": "Drafts are ready on Work Review — edit and send.",
                        "page": "Work Review", "mode": "coach"})
    unrated = sum(_unrated_samples(t, rnd) for t in teams)
    if unrated:
        out.append({"priority": 3, "icon": "📝", "label": f"Rate {unrated} sampled journal entr"
                                                          f"{'y' if unrated == 1 else 'ies'}",
                    "detail": "Half of each student's reflection grade.", "page": "Gradebook"})
    not_c = [t for t in teams if not (db.get_commitment(t["id"], rnd) or {}).get("committed")]
    ds = logic.deadline_status(rnd)
    if not_c and not (ds["set"] and ds["passed"]):
        out.append({"priority": 4, "icon": "⏳",
                    "label": f"{len(not_c)} of {len(teams)} team(s) haven't committed Round {rnd}",
                    "detail": (f"Due {ds['due_text']} ({ds['remaining']})." if ds["set"]
                               else "No deadline set.") + " See who on Cohort Overview.",
                    "page": "Cohort Overview"})
    if rnd < logic.total_rounds() and not logic.recommended_automation_on() \
            and (not not_c or (ds["set"] and ds["passed"])):
        out.append({"priority": 2, "icon": "▶️", "label": f"Advance to Round {rnd + 1}",
                    "detail": "Every team has committed or the deadline has passed.",
                    "page": "🏠 Start here"})
    return sorted(out, key=lambda i: i["priority"])


# --------------------------------------------------------------------------- #
# Student / team path through the round
# --------------------------------------------------------------------------- #
def member_journals(team, rnd):
    """[(member, wrote_this_round)] for the roster (empty if no roster)."""
    wrote = {_norm(r.get("student_name")) for r in db.list_reflections(team["id"])
             if r.get("round") == rnd}
    return [(m, _norm(m) in wrote) for m in logic.team_member_names(team)]


def student_path(team, rnd):
    """The round as an ordered list of steps: carried-over work, this round's
    deliverables, concept checks, each member's journal, then Commit.
    Each step: {n, label, tool, done, carried, kind}. The first open step is 'next'."""
    cl = logic.round_checklist(team["id"], rnd)
    steps = []
    for section, bucket in (("Finish from earlier rounds", cl["carried"]),
                            ("This round", cl["decisions"]), ("This round", cl["questions"])):
        for it in bucket:
            steps.append({"label": it.get("label") or it.get("concept", ""),
                          "tool": it.get("tool", ""), "done": bool(it["done"]),
                          "carried": bool(it.get("carried")), "kind": it.get("kind", "decision"),
                          "section": section})
    mj = member_journals(team, rnd)
    if mj:
        done = sum(1 for _m, w in mj if w)
        detail = (f"{done}/{len(mj)} members: "
                  + " · ".join(f"{'✅' if w else '⬜'} {m}" for m, w in mj))
        js = [s for s in steps if s["tool"] == "Decision Journal" and not s["carried"]]
        if js:
            js[0]["detail"] = detail          # the round's own journal deliverable
        else:
            steps.append({"label": "Each member writes their own journal entry",
                          "tool": "Decision Journal", "done": done == len(mj),
                          "carried": False, "kind": "journal", "section": "This round",
                          "detail": detail})
    committed = bool((db.get_commitment(team["id"], rnd) or {}).get("committed"))
    steps.append({"label": f"Commit Round {rnd}", "tool": "", "done": committed,
                  "carried": False, "kind": "commit", "section": "Finish the round",
                  "detail": "Use ✅ Commit round in the sidebar when the work is ready."})
    nxt = next((i for i, s in enumerate(steps) if not s["done"]), None)
    for i, s in enumerate(steps):
        s["n"] = i + 1
        s["next"] = (i == nxt)
    return steps


def latest_feedback(team_id, rnd):
    """The newest coaching message from this or the previous round, if any."""
    for m in feedback_history(team_id):
        if (m.get("round") or 0) >= rnd - 1:
            return m
    return None
