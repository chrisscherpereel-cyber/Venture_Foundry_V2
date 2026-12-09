"""
logic.py — Shared game logic: valuation, evidence economy, dashboard aggregation,
and the editable schedule (round -> topic -> advance time).

Kept free of Streamlit so it can be unit-tested and reused.
"""

import hmac
import json
import os
import random
import re
import threading
from datetime import datetime, timezone

import db
import content


# --------------------------------------------------------------------------- #
# Schedule: number of rounds, topic per round, advance datetimes, auto-advance
# --------------------------------------------------------------------------- #
def total_rounds():
    try:
        return int(db.get_setting("total_rounds", content.DEFAULT_TOTAL_ROUNDS))
    except (TypeError, ValueError):
        return content.DEFAULT_TOTAL_ROUNDS


def _copy_schedule(rows):
    # Same shape the original returned: fresh outer dicts/lists, shared (read-only)
    # curriculum topic dicts from content.py — avoids deep-copying the curriculum.
    return [dict(r, topics=list(r["topics"])) for r in rows]


@db.run_memo(copier=_copy_schedule)
def get_schedule():
    """Return the ordered schedule: each round with its LIST of topic dicts.

    A round may cover several pieces of material, which lets a full 15-topic
    curriculum be compressed into fewer rounds.
    """
    placements = db.get_round_topics()          # ordered by round, position
    adv = {r["round"]: r["advance_at"] for r in db.get_schedule_rows()}
    by_round = {}
    for p in placements:
        by_round.setdefault(p["round"], []).append(p["topic_key"])
    out = []
    n = total_rounds()
    for rnd in range(1, n + 1):
        keys = by_round.get(rnd, [])
        topics = [content.CURRICULUM_BY_KEY[k] for k in keys if k in content.CURRICULUM_BY_KEY]
        out.append({"round": rnd, "topics": topics, "advance_at": adv.get(rnd)})
    return out


def unassigned_topics():
    """Curriculum topics not placed in any round within range (the 'pool')."""
    n = total_rounds()
    placed = {p["topic_key"] for p in db.get_round_topics() if p["round"] and p["round"] <= n}
    return [t for t in content.CURRICULUM_TOPICS if t["key"] not in placed]


# --------------------------------------------------------------------------- #
# Balanced auto-arrangement
#   Each topic has a "load" (how much material it is). We split the ordered
#   curriculum into as many contiguous groups as there are rounds, minimizing the
#   heaviest round — so related concepts stay together and no round is overloaded.
# --------------------------------------------------------------------------- #
def topic_load(topic):
    """A rough effort weight for a topic: its concepts plus objectives."""
    if not topic:
        return 0
    return len(topic.get("concepts", [])) + len(topic.get("objectives", []))


def _balanced_group_sizes(weights, k):
    """Split a sequence of weights into k contiguous groups minimizing the max
    group sum (classic linear-partition DP). Returns a list of k group sizes.
    """
    n = len(weights)
    if k <= 1:
        return [n]
    if k >= n:
        return [1] * n + [0] * (k - n)
    prefix = [0]
    for w in weights:
        prefix.append(prefix[-1] + w)
    INF = float("inf")
    dp = [[INF] * (k + 1) for _ in range(n + 1)]
    back = [[0] * (k + 1) for _ in range(n + 1)]
    dp[0][0] = 0
    for i in range(1, n + 1):
        for j in range(1, min(i, k) + 1):
            for p in range(j - 1, i):
                seg = prefix[i] - prefix[p]
                cost = max(dp[p][j - 1], seg)
                if cost < dp[i][j]:
                    dp[i][j] = cost
                    back[i][j] = p
    sizes, i, j = [], n, k
    while j > 0:
        p = back[i][j]
        sizes.append(i - p)
        i, j = p, j - 1
    sizes.reverse()
    return sizes


def suggest_balanced_layout(n_rounds=None, order=None):
    """Suggest a balanced arrangement: {round: [topic_key, ...]}.

    Topics are taken in their logical curriculum order and split into contiguous
    groups so that related concepts stay together and the heaviest round is as
    light as possible.
    """
    n_rounds = int(n_rounds or total_rounds())
    order = order or content.DEFAULT_TOPIC_ORDER
    weights = [topic_load(content.CURRICULUM_BY_KEY[k]) for k in order]
    sizes = _balanced_group_sizes(weights, n_rounds)
    layout, idx = {}, 0
    for r, size in enumerate(sizes, start=1):
        layout[r] = order[idx:idx + size]
        idx += size
    return layout


def layout_load_summary(layout):
    """For a {round:[keys]} layout, return [{round, titles, load, count}]."""
    out = []
    for r in sorted(layout):
        keys = layout[r]
        out.append({
            "round": r,
            "titles": " + ".join(content.CURRICULUM_BY_KEY[k]["title"] for k in keys) or "—",
            "load": sum(topic_load(content.CURRICULUM_BY_KEY[k]) for k in keys),
            "count": len(keys),
        })
    return out


def apply_layout(layout):
    """Replace the whole schedule assignment with the given {round:[keys]} layout."""
    for tp in content.CURRICULUM_TOPICS:
        db.remove_round_topic(tp["key"])
    for r in sorted(layout):
        for pos, key in enumerate(layout[r]):
            db.set_topic_placement(key, r, pos)


def round_load(rnd):
    """Total load currently assigned to a round."""
    return sum(topic_load(t) for t in topics_for_round(rnd))


def set_total_rounds(n):
    """Change how many rounds the simulation runs.

    Growing adds empty rounds. Shrinking moves any material from removed rounds
    onto the last remaining round, so no topic is ever lost. Never lets
    current_round exceed the new max.
    """
    n = max(1, int(n))
    # Move orphaned material (round > n) onto the last round.
    for p in db.get_round_topics():
        if p["round"] and p["round"] > n:
            db.set_topic_placement(p["topic_key"], n)
    # Ensure advance-time rows exist for each round; drop extras.
    existing = {r["round"] for r in db.get_schedule_rows()}
    for rnd in range(1, n + 1):
        if rnd not in existing:
            db.upsert_schedule_row(rnd, None, None)
    db.delete_schedule_rows_above(n)
    db.set_setting("total_rounds", n)
    # Clamp the round to the new maximum — only for the game whose layout changed
    # (each game has its own schedule); with no game context, every game.
    gid = db.active_game_id()
    for g in db.list_games():
        if (gid is None or g["id"] == gid) and int(g["current_round"]) > n:
            db.set_game_round(g["id"], n)


def topics_for_round(rnd):
    """The list of curriculum topics covered in a given round."""
    for row in get_schedule():
        if row["round"] == rnd:
            return row["topics"]
    return []


def newly_unlocked(rnd):
    """Student tools first introduced at this round, across all its topics."""
    intro = []
    for topic in topics_for_round(rnd):
        for p in topic.get("introduces", []):
            if p not in intro:
                intro.append(p)
    if rnd == 1:
        intro = content.BASE_TOOLS + [p for p in intro if p not in content.BASE_TOOLS]
    return intro


def round_map(highlight_new=True):
    """A detailed, per-round map of the whole semester: what's covered, what NEW
    tools/canvases open that round, and the concepts introduced. Used for the
    student & director round maps so nothing new goes unnoticed."""
    out = []
    for row in get_schedule():
        rnd = row["round"]
        topics = row["topics"]
        titles = [t["title"] for t in topics]
        concepts, tasks, tools_focus = [], [], []
        for t in topics:
            concepts += [c for c in t.get("concepts", []) if c not in concepts]
            if t.get("sim_task"):
                tasks.append(t["sim_task"])
            if t.get("tool"):
                tools_focus.append(t["tool"])
        new_tools = [p for p in newly_unlocked(rnd) if p not in content.BASE_TOOLS]
        if rnd == 1:
            new_tools = [p for p in newly_unlocked(rnd)]   # show the base toolkit too
        out.append({
            "round": rnd, "titles": titles, "concepts": concepts,
            "new_tools": new_tools, "tasks": tasks, "tools_focus": tools_focus,
            "advance_at": row.get("advance_at"),
        })
    return out


def page_unlock_round(page):
    """Earliest round that introduces a page (1 for base tools / unscheduled)."""
    if page in content.BASE_TOOLS:
        return 1
    for row in get_schedule():
        for topic in row["topics"]:
            if page in topic.get("introduces", []):
                return row["round"]
    return 1  # never explicitly scheduled => always available


def canvas_unlock_round(canvas_type):
    """Earliest round whose material focuses on a given canvas type."""
    for row in get_schedule():
        for topic in row["topics"]:
            cs = topic.get("canvases") or ([topic["canvas"]] if topic.get("canvas") else [])
            if canvas_type in cs:
                return row["round"]
    return 1


def canvas_focus_for_round(rnd):
    """List of canvas types in focus this round (a round may cover several)."""
    focuses = []
    for topic in topics_for_round(rnd):
        cs = topic.get("canvases") or ([topic["canvas"]] if topic.get("canvas") else [])
        for c in cs:
            if c and c not in focuses:
                focuses.append(c)
    return focuses


def _total_rounds():
    sched = get_schedule()
    return max((row["round"] for row in sched), default=1)


def active_rounds_for_page(page):
    """Every round in which a tool is the active task (ignores carried-over work)."""
    return [r for r in range(1, _total_rounds() + 1)
            if page in active_tools(r, team_id=None)]


def active_rounds_for_canvas(ctype):
    """Every round in which a specific canvas is in focus."""
    return [r for r in range(1, _total_rounds() + 1)
            if ctype in canvas_focus_for_round(r)]


def rounds_for_topic(topic_key):
    """Every round whose material includes a given curriculum topic key."""
    out = []
    for row in get_schedule():
        if any(tp.get("key") == topic_key for tp in row["topics"]):
            out.append(row["round"])
    return out


def rounds_phrase(rounds):
    """Human phrase for a list of round numbers: 'Round 3', 'Rounds 3 and 5', etc."""
    rounds = sorted(set(rounds))
    if not rounds:
        return "a later round"
    if len(rounds) == 1:
        return f"Round {rounds[0]}"
    if len(rounds) == 2:
        return f"Rounds {rounds[0]} and {rounds[1]}"
    return "Rounds " + ", ".join(str(r) for r in rounds[:-1]) + f", and {rounds[-1]}"


# --------------------------------------------------------------------------- #
# Round deliverables, completion, and tool gating
# --------------------------------------------------------------------------- #
def _deliverable_done(team_id, check, rnd):
    if check == "always":
        return True
    if check == "ack_founder_review":
        return db.has_ack(team_id, "founder_review")
    if check == "time_plan_set":
        return db.has_ack(team_id, "time_plan_set")
    if check == "ventures_ge_3":
        return len(db.get_ventures(team_id)) >= 3
    if check == "cp_ge_1":
        return len(db.list_canvases(team_id, "customer_profile")) >= 1
    if check == "cp_ge_2":
        return len(db.list_canvases(team_id, "customer_profile")) >= 2
    if check == "vpc_ge_1":
        return len(db.list_canvases(team_id, "vpc")) >= 1
    if check == "bmc_ge_1":
        return len(db.list_canvases(team_id, "bmc")) >= 1
    if check == "bmc_ge_2":
        return len(db.list_canvases(team_id, "bmc")) >= 2
    if check == "bmc_ge_3":
        return len(db.list_canvases(team_id, "bmc")) >= 3
    if check == "env_ge_1":
        return len(db.list_canvases(team_id, "environment")) >= 1
    if check == "evidence_ge_2":
        return len(db.list_counted_evidence(team_id)) >= 2
    if check == "evidence_ge_4":
        return len(db.list_counted_evidence(team_id)) >= 4
    if check == "vps_ge_3":
        return len(db.list_value_props(team_id)) >= 3
    if check == "vp_results_ge_1":
        return len(db.list_vp_results(team_id)) >= 1
    if check == "assumptions_ge_5":
        return len(db.list_assumptions(team_id)) >= 5
    if check == "experiments_ge_2":
        return len(db.list_experiments(team_id)) >= 2
    if check == "experiment_results_ge_1":
        return any(e["outcome"] in ("Supported", "Refuted")
                   for e in db.list_experiments(team_id))
    if check == "pricing_exp":
        return any(("price" in (e["card_type"] or "").lower()
                    or "preorder" in (e["card_type"] or "").lower())
                   for e in db.list_experiments(team_id))
    if check == "pivots_ge_1":
        return len(db.list_pivots(team_id)) >= 1
    if check == "reflection_this_round":
        return any(r["round"] == rnd for r in db.list_reflections(team_id))
    if check == "ai_log_this_round":
        return any(l["round"] == rnd for l in db.list_ai_logs(team_id))
    return False


def round_requirements(rnd):
    """Deliverables a team must complete to finish this round (de-duplicated)."""
    reqs, seen = [], set()
    for tp in topics_for_round(rnd):
        for d in content.TOPIC_DELIVERABLES.get(tp["key"], []):
            if d["label"] not in seen:
                seen.add(d["label"])
                reqs.append(d)
    u = content.UNIVERSAL_DELIVERABLE
    if u["label"] not in seen:
        reqs.append(u)
    return reqs


def round_progress(team_id, rnd):
    """This round's own deliverables (decisions), each with a done flag."""
    return [{**d, "done": _deliverable_done(team_id, d["check"], rnd), "kind": "decision"}
            for d in round_requirements(rnd)]


# ---- Concept coverage (every concept covered by a decision or a question) --- #
def round_concepts(rnd):
    seen = []
    for tp in topics_for_round(rnd):
        for c in tp["concepts"]:
            if c not in seen:
                seen.append(c)
    return seen


# ---- Written-answer quality + concept quiz --------------------------------- #
_ANSWER_EVIDENCE_WORDS = {
    "evidence", "customer", "customers", "interview", "interviews", "test", "tested", "data",
    "tried", "paid", "signed", "observed", "survey", "result", "results", "behavior",
    "behaviour", "willingness", "preorder", "pilot", "experiment", "experiments", "proof",
}


def _quality_feedback(checks):
    msg = []
    if not checks["complete"]:
        msg.append("Write a bit more — a full sentence or two.")
    if not checks["meaningful"]:
        msg.append("Say something specific — this reads like filler or repetition.")
    if not checks["uses_concepts"]:
        msg.append("Use the round's concepts/terms (e.g. evidence, assumption, value, segment).")
    if not checks["relevant"]:
        msg.append("Tie it to YOUR venture/territory or to the concept itself.")
    if not checks["evidence_based"]:
        msg.append("Ground it in evidence — what customers did or said, a test, or data.")
    return msg


def answer_quality(text, concept="", team_id=None):
    """Check an open answer is complete, meaningful, concept-using, relevant, and
    evidence-based. Returns per-criterion flags + an overall ok. Pass rule: it must
    be complete and meaningful, and meet at least two of the three substance checks."""
    text = (text or "").strip()
    words = re.findall(r"[a-z']+", text.lower())
    n = len(words)
    uniq = set(words)
    checks = {}
    checks["complete"] = n >= 8
    checks["meaningful"] = (len(uniq) >= 5 and (len(uniq) / n if n else 0) > 0.4
                            and not re.search(r"(.)\1{4,}", text.lower()))
    checks["uses_concepts"] = bool(uniq & content.sim_vocab())
    ctx = _context_terms(team_id) if team_id is not None else set()
    cwords = set(re.findall(r"[a-z']{4,}", concept.lower()))
    checks["relevant"] = bool(uniq & ctx) or bool(uniq & cwords)
    checks["evidence_based"] = bool(uniq & _ANSWER_EVIDENCE_WORDS)
    substance = (checks["uses_concepts"] + checks["relevant"] + checks["evidence_based"])
    # Pass = a real, on-topic sentence: complete + meaningful + RELEVANT (to the concept
    # or the team's venture) + at least one more substance signal. (Raised in Stage 2:
    # a string of course vocabulary alone no longer passes.)
    ok = (checks["complete"] and checks["meaningful"] and checks["relevant"]
          and (checks["uses_concepts"] or checks["evidence_based"]))
    return {"ok": ok, "checks": checks, "passed": sum(checks.values()), "total": 5,
            "feedback": _quality_feedback(checks)}


def answer_grade(text, concept="", team_id=None):
    """Accurate, graded feedback for a written concept answer — distinguishing blank,
    not-meaningful, developing, acceptable, and strong, instead of a generic 'almost'."""
    q = answer_quality(text, concept, team_id)
    c = q["checks"]
    t = (text or "").strip()
    if not t:
        return {"level": "blank", "icon": "⬜", "ok": False, "quality": q,
                "headline": "Blank — nothing written yet. Add a sentence or two applying "
                            "the idea to your venture."}
    if not c["complete"]:
        return {"level": "incomplete", "icon": "⬜", "ok": False, "quality": q,
                "headline": "Incomplete — too short. Give a full sentence or two."}
    if not c["meaningful"]:
        return {"level": "not_meaningful", "icon": "⚠️", "ok": False, "quality": q,
                "headline": "This isn't meaningful yet — it reads like filler or repeated "
                            "words. Say something specific about your venture."}
    substance = c["uses_concepts"] + c["relevant"] + c["evidence_based"]
    if substance == 0:
        return {"level": "developing", "icon": "🟡", "ok": False, "quality": q,
                "headline": "Getting there — now connect it to the course concepts, YOUR "
                            "venture, or your evidence."}
    missing = [lbl for k, lbl in (("uses_concepts", "the course concepts"),
                                  ("relevant", "your own venture"),
                                  ("evidence_based", "evidence")) if not c[k]]
    if not missing:
        return {"level": "strong", "icon": "🌟", "ok": True, "quality": q,
                "headline": "Excellent — complete, specific, and evidence-based."}
    if len(missing) == 1:
        join = missing[0]
    elif len(missing) == 2:
        join = " and ".join(missing)
    else:
        join = ", ".join(missing[:-1]) + ", and " + missing[-1]
    return {"level": "acceptable", "icon": "✅", "ok": True, "quality": q,
            "headline": "Acceptable — this counts. You could strengthen it by referencing "
                        + join + "."}


def _parse_concept_response(raw):
    """A stored concept answer may be JSON {quiz:[...], text:...} or legacy plain text."""
    raw = (raw or "").strip()
    if not raw:
        return {"quiz": None, "text": ""}
    if raw.startswith("{"):
        try:
            d = json.loads(raw)
            return {"quiz": d.get("quiz"), "text": d.get("text", "")}
        except (ValueError, TypeError):
            pass
    return {"quiz": None, "text": raw}


def concept_quiz_correct(concept, quiz_answers):
    """Whether the team's true/false picks match the concept's quiz (True if no quiz)."""
    qs = content.CONCEPT_QUIZ.get(concept)
    if not qs:
        return True
    if not quiz_answers or len(quiz_answers) != len(qs):
        return False
    return all(bool(a) == bool(truth) for (_, truth), a in zip(qs, quiz_answers))


def concept_answer_status(team_id, rnd, concept, answers=None):
    """Full status of a written concept: parsed response, quiz correctness, answer
    quality, and whether it's DONE (quiz correct AND answer passes quality)."""
    if answers is None:
        answers = db.get_round_answers(team_id, rnd)
    r = _parse_concept_response(answers.get(concept))
    quality = answer_quality(r["text"], concept, team_id)
    quiz_ok = concept_quiz_correct(concept, r["quiz"])
    return {"text": r["text"], "quiz": r["quiz"], "quiz_ok": quiz_ok,
            "quality": quality, "done": quiz_ok and quality["ok"]}


def concept_progress(team_id, rnd):
    """Each concept this round with how it's covered.

    A concept that maps to a decision (CONCEPT_CHECKS) is covered the moment that
    decision is done — no written answer required. Concepts with no such decision
    are checked with a short true/false quiz plus a quality-checked applied answer."""
    answers = db.get_round_answers(team_id, rnd)
    reqs = {d["check"]: d for d in round_requirements(rnd)}
    out = []
    for c in round_concepts(rnd):
        chk = content.CONCEPT_CHECKS.get(c)
        if chk:
            d = reqs.get(chk, {})
            out.append({"concept": c, "label": c, "kind": "decision", "check": chk,
                        "tool": d.get("tool", ""), "action": d.get("label", ""),
                        "needs_question": False, "must_update": True,
                        "done": _deliverable_done(team_id, chk, rnd)})
        else:
            stt = concept_answer_status(team_id, rnd, c, answers)
            out.append({"concept": c, "label": f"Concept check — {c}",
                        "tool": "Concept Check", "kind": "question",
                        "needs_question": True, "must_update": True,
                        "has_quiz": bool(content.CONCEPT_QUIZ.get(c)),
                        "done": stt["done"]})
    return out


# ---- Carry-forward of unfinished prior work -------------------------------- #
@db.run_memo
def outstanding_prior(team_id, rnd):
    """Incomplete deliverables AND unanswered concept-checks from earlier rounds."""
    out = []
    for r in range(1, rnd):
        for d in round_requirements(r):
            if not _deliverable_done(team_id, d["check"], r):
                out.append({**d, "round": r, "carried": True, "done": False,
                            "kind": "decision"})
        answers = db.get_round_answers(team_id, r)
        for c in round_concepts(r):
            # Concepts covered by a decision are carried via that decision above —
            # only genuine open-ended questions are carried here.
            if content.CONCEPT_CHECKS.get(c):
                continue
            if not concept_answer_status(team_id, r, c, answers)["done"]:
                out.append({"concept": c, "label": f"Concept check — {c}",
                            "tool": "Concept Check", "round": r, "carried": True,
                            "kind": "question", "must_update": True, "done": False})
    return out


@db.run_memo
def round_checklist(team_id, rnd):
    """Everything a team must finish THIS round: this round's decisions and concept
    questions, plus any unfinished work carried over from earlier rounds."""
    return {
        "decisions": round_progress(team_id, rnd),
        "questions": concept_progress(team_id, rnd),
        "carried": outstanding_prior(team_id, rnd),
    }


def round_complete(team_id, rnd):
    cl = round_checklist(team_id, rnd)
    items = cl["decisions"] + cl["questions"] + cl["carried"]
    return all(i["done"] for i in items) if items else True


def round_progress_counts(team_id, rnd):
    """(done, total) across everything the team must finish this round."""
    cl = round_checklist(team_id, rnd)
    items = cl["decisions"] + cl["questions"] + cl["carried"]
    return sum(1 for i in items if i["done"]), len(items)


def next_action(team_id, rnd):
    """The single most important thing to do next this round, or None if all done.

    Priority: clear carried-over backlog first, then this round's decisions, then any
    concept questions — so a team always has one clear next move."""
    cl = round_checklist(team_id, rnd)
    for bucket in (cl["carried"], cl["decisions"], cl["questions"]):
        for it in bucket:
            if not it["done"]:
                return {"label": it.get("label", it.get("concept", "")),
                        "tool": it.get("tool", ""), "carried": bool(it.get("carried"))}
    return None


def strict_round_mode():
    """When on (default), tools not relevant to the current round are view-only."""
    return auto_flag("strict_round_mode", default=True)


def active_tools(rnd, team_id=None):
    """Student tools that are editable/relevant this round (incl. carried-over work)."""
    tools = set(content.ALWAYS_ACTIVE_TOOLS)
    for tp in topics_for_round(rnd):
        if tp.get("tool"):
            tools.add(tp["tool"])
        for p in tp.get("introduces", []):
            tools.add(p)
        if tp.get("canvas"):
            tools.add("Canvases")
        for d in content.TOPIC_DELIVERABLES.get(tp["key"], []):
            if d.get("tool"):
                tools.add(d["tool"])
    if team_id is not None:
        for d in outstanding_prior(team_id, rnd):
            if d.get("tool"):
                tools.add(d["tool"])
    return tools


def tool_state(page, rnd, team_id=None):
    """'locked' (not introduced), 'active' (relevant now / carried work), or 'reference'."""
    if page_unlock_round(page) > rnd:
        return "locked"
    if page in active_tools(rnd, team_id):
        return "active"
    return "reference"


def tool_editable(page, rnd, team_id=None):
    state = tool_state(page, rnd, team_id)
    if state == "locked":
        return False
    if state == "reference":
        return not strict_round_mode()
    return True


# ---- Per-canvas gating: a canvas is editable only in its own round --------- #
_CHECK_CANVAS = {
    "cp_ge_1": "customer_profile", "cp_ge_2": "customer_profile",
    "vpc_ge_1": "vpc",
    "bmc_ge_1": "bmc", "bmc_ge_2": "bmc", "bmc_ge_3": "bmc",
    "env_ge_1": "environment",
}


def editable_canvas_types(team_id, rnd):
    """Canvas types the team may edit this round: this round's focus canvases plus
    any canvas whose deliverable is still carried over from an earlier round."""
    types = set(canvas_focus_for_round(rnd))
    if team_id is not None:
        for d in outstanding_prior(team_id, rnd):
            c = _CHECK_CANVAS.get(d.get("check"))
            if c:
                types.add(c)
    return types


def canvas_unlock_round_for(ctype):
    return canvas_unlock_round(ctype)


def canvas_editable(ctype, rnd, team_id=None):
    """Whether a specific canvas type can be edited this round."""
    if not tool_editable("Canvases", rnd, team_id):
        return False
    if not strict_round_mode():
        return True
    return ctype in editable_canvas_types(team_id, rnd)


# ---- Founder / team skills ------------------------------------------------- #
def hire_boost(team_id):
    """Total hired boost per skill key."""
    out = {}
    for h in db.list_hires(team_id):
        out[h["skill_key"]] = out.get(h["skill_key"], 0) + (h["boost"] or 0)
    return out


def effective_skill(team_id, skill_key, skills=None, boosts=None):
    """Founder level + hired boost for a skill, capped at HIRE_SKILL_CAP."""
    skills = skills if skills is not None else db.get_team_skills(team_id)
    boosts = boosts if boosts is not None else hire_boost(team_id)
    return min(content.HIRE_SKILL_CAP, skills.get(skill_key, 0) + boosts.get(skill_key, 0))


def skill_bonus(team_id):
    """Score bonus per dashboard dimension from EFFECTIVE skills (founder + hires)."""
    bonus = {}
    skills = db.get_team_skills(team_id)
    boosts = hire_boost(team_id)
    for s in content.FOUNDER_SKILLS:
        lvl = effective_skill(team_id, s["key"], skills, boosts)
        bonus[s["dimension"]] = bonus.get(s["dimension"], 0) + lvl * 3
    return bonus


# ---- Economy / balance settings (Director-tunable, with defaults) ---------- #
_ECON_DEFAULTS = {
    "train_mult": 10.0,
    "pt_boost": 2, "pt_upfront": 150.0, "pt_per_round": 80.0,
    "ft_boost": 3, "ft_upfront": 400.0, "ft_per_round": 200.0,
}


def _econ(key):
    raw = db.get_setting("econ_" + key)
    if raw in (None, ""):
        return _ECON_DEFAULTS[key]
    try:
        return type(_ECON_DEFAULTS[key])(float(raw))
    except (TypeError, ValueError):
        return _ECON_DEFAULTS[key]


def get_economy():
    """Current economy config (Director overrides merged over defaults)."""
    return {k: _econ(k) for k in _ECON_DEFAULTS}


def set_economy(values):
    for k in _ECON_DEFAULTS:
        if k in values and values[k] is not None:
            db.set_setting("econ_" + k, values[k])


def hire_options():
    """Hire options built from the current economy settings."""
    e = get_economy()
    return {
        "part_time": {"label": "Part-time", "boost": int(e["pt_boost"]),
                      "upfront": e["pt_upfront"], "per_round": e["pt_per_round"]},
        "full_time": {"label": "Full-time", "boost": int(e["ft_boost"]),
                      "upfront": e["ft_upfront"], "per_round": e["ft_per_round"]},
    }


def skill_train_cost(level):
    """Founder-hours to raise a skill from `level` to level+1 (rising cost)."""
    return int((level + 1) * _econ("train_mult"))


def cost_to_next(level):
    """Effective hours to raise a skill from `level` to level+1."""
    return skill_train_cost(level)


def skill_progress(team_id, skill_key):
    """(current_level, banked_xp_hours, cost_to_next_level)."""
    lvl = db.get_team_skills(team_id).get(skill_key, 0)
    xp = db.get_skill_xp(team_id, skill_key)
    return lvl, xp, cost_to_next(lvl)


# Skill XP/level updates are read-compute-write; serialize them (one server
# process) and read live values, so two teammates training at once can't
# overwrite each other's progress.
_SKILL_LOCK = threading.RLock()


def add_skill_progress(team_id, skill_key, eff_hours):
    """Bank effective-hours of progress toward a skill; level up while it covers the
    cost. Partial progress is kept (never wasted). Returns levels gained."""
    with _SKILL_LOCK:
        db.invalidate_run_cache()
        return _add_skill_progress(team_id, skill_key, eff_hours)


def _add_skill_progress(team_id, skill_key, eff_hours):
    xp = db.get_skill_xp(team_id, skill_key) + eff_hours
    lvl = db.get_team_skills(team_id).get(skill_key, 0)
    gained = 0
    while lvl < content.SKILL_MAX and xp >= cost_to_next(lvl):
        xp -= cost_to_next(lvl)
        lvl += 1
        gained += 1
    if lvl >= content.SKILL_MAX:
        xp = 0
    db.set_skill_level(team_id, skill_key, lvl)
    db.set_skill_xp(team_id, skill_key, xp)
    return gained


def invest_training(team_id, skill_key, hours):
    """Assign founder time to training a skill. The hours count toward this round's
    effort (capped at 80) and bank exactly as XP toward the next level — partial
    effort carries over to future rounds. Returns (ok, message)."""
    hours = int(hours)
    if hours <= 0:
        return False, "Enter a positive number of hours."
    lvl = db.get_team_skills(team_id).get(skill_key, 0)
    if lvl >= content.SKILL_MAX:
        return False, "Already at maximum level."
    room = effort_headroom(db.get_team(team_id))
    if hours > room:
        return False, (f"That would push the founder over 80 hours. Only {room}h of effort "
                       "left this week — free some up or work fewer tasks.")
    _add_usage(team_id, "spent_train", hours)
    gained = add_skill_progress(team_id, skill_key, hours)
    name = content.FOUNDER_SKILL_BY_KEY[skill_key]["name"]
    _, xp, nxt = skill_progress(team_id, skill_key)
    if gained:
        return True, f"Assigned {hours}h — {name} rose {gained} level(s)! ({xp}/{nxt} toward next)."
    return True, f"Assigned {hours}h — banked toward {name} ({xp}/{nxt} to next level)."


def _card_base_level(team_id, skill_key):
    card = db.get_founder_card(team_id)
    return content.card_skill_levels(card.get("name", "")).get(skill_key, 1)


def untrain_skill(team_id, skill_key):
    """Change your mind: first drop any banked (not-yet-levelled) training progress
    for this skill, freeing that effort back up; otherwise revert one trained level
    (down to the founder card's starting level). Learning-by-doing and starting
    levels are kept."""
    with _SKILL_LOCK:
        db.invalidate_run_cache()
        return _untrain_skill(team_id, skill_key)


def _untrain_skill(team_id, skill_key):
    lvl = db.get_team_skills(team_id).get(skill_key, 0)
    xp = db.get_skill_xp(team_id, skill_key)
    base = _card_base_level(team_id, skill_key)
    name = content.FOUNDER_SKILL_BY_KEY[skill_key]["name"]
    if xp > 0:
        # free the effort back (reduce this round's training usage)
        freed = min(int(db.get_team(team_id).get("spent_train") or 0), xp)
        if freed:
            _add_usage(team_id, "spent_train", -freed)
        db.set_skill_xp(team_id, skill_key, 0)
        return True, f"Dropped {xp}h of banked training for {name} (freed {freed}h of effort)."
    if lvl > base:
        db.set_skill_level(team_id, skill_key, lvl - 1)
        return True, f"{name} reverted to level {lvl - 1}."
    return False, "Nothing to undo — this is the founder's starting level."


# ---- Hiring ---------------------------------------------------------------- #
def hire_specialist(team_id, skill_key, kind):
    """Hire a specialist. Costs money (upfront) AND founder time (recruiting), and
    adds an ongoing salary (money) plus management time (hours) each round."""
    opt = hire_options().get(kind)
    if not opt:
        return False, "Unknown employment type."
    role = content.SPECIALIST_ROLES.get(skill_key, "Specialist")
    recruit = content.HIRE_OPTIONS[kind].get("recruit_hours", 0)
    manage = content.HIRE_OPTIONS[kind].get("manage_hours", 0)
    ok, msg = db.adjust_resources(
        team_id, money=-opt["upfront"], hours=-recruit, kind="hire",
        description=f"Hired {opt['label']} {role}")
    if not ok:
        return False, f"{msg} (hiring needs ${opt['upfront']:.0f} and {recruit}h to recruit.)"
    db.add_hire(team_id, skill_key, role, kind, opt["boost"], opt["per_round"], manage)
    if recruit:
        _add_usage(team_id, "spent_other", recruit)
    return True, (f"Hired a {opt['label'].lower()} {role} (+{opt['boost']} {role}). "
                  f"Ongoing: ${opt['per_round']:.0f}/round and {manage}h/round to manage.")


def fire_specialist(hire_id):
    db.remove_hire(hire_id)


def management_hours(team_id):
    """Founder hours per round consumed managing current hires."""
    return sum((h.get("manage_hours") or 0) for h in db.list_hires(team_id))


def skills_needed_this_round(rnd):
    """Founder skills the current round leans on most (union across its topics)."""
    needs = []
    for tp in topics_for_round(rnd):
        for k in content.TOPIC_SKILL_NEEDS.get(tp["key"], []):
            if k not in needs:
                needs.append(k)
    return needs


# ---- Hours model: weekly budget, reset each round, diminishing returns ------ #
def productive_hours(raw):
    """Effective founder-hours from a raw weekly figure. Hours up to 40 are fully
    productive; each hour beyond 40 (to a max of 80) counts for less."""
    raw = max(0, min(content.MAX_WEEKLY_HOURS, raw or 0))
    if raw <= content.FULL_PRODUCTIVITY_HOURS:
        return int(round(raw))
    over = raw - content.FULL_PRODUCTIVITY_HOURS
    return int(round(content.FULL_PRODUCTIVITY_HOURS + over * content.OVERWORK_PRODUCTIVITY))


# --------------------------------------------------------------------------- #
# Time model — the founder's weekly EFFORT is an OUTPUT of how the team assigns
# time to tasks, not a chosen slider. Effort = admin (grows with rounds) +
# managing hires + business-development budget + training + hiring time. It is
# hard-capped at 80 hours and colour-coded (green ≤40, yellow ≤60, red ≤80).
# --------------------------------------------------------------------------- #
def admin_hours(team):
    """Unavoidable admin/overhead time this round — grows as the venture (round)
    gets more complex."""
    rnd = db.current_round()
    return int(min(content.ADMIN_MAX_HOURS, content.ADMIN_BASE_HOURS + (rnd - 1) // 2))


def build_budget(team):
    """Hours the team has committed to business development (experiments) this round."""
    b = team.get("build_budget")
    return int(b) if b is not None else default_build(team)


def current_effort(team):
    """Total founder hours committed this round (the dynamic 'effort')."""
    return int(admin_hours(team) + management_hours(team["id"]) + build_budget(team)
               + (team.get("spent_train") or 0) + (team.get("spent_other") or 0))


def effort_headroom(team):
    """Founder hours still available before hitting the 80-hour cap."""
    return max(0, content.MAX_WEEKLY_HOURS - current_effort(team))


def max_build(team):
    """Largest business-dev budget that keeps total effort within 80 hours."""
    return max(0, content.MAX_WEEKLY_HOURS - admin_hours(team)
               - int(management_hours(team["id"])) - int(team.get("spent_train") or 0)
               - int(team.get("spent_other") or 0))


def default_build(team):
    """A sensible starting business-dev budget (keeps effort near the green line)."""
    fixed = admin_hours(team) + int(management_hours(team["id"]))
    return max(0, min(max_build(team), content.EFFORT_GREEN - fixed))


def effort_color(effort):
    """(css_color, emoji, label) for a total effort level."""
    if effort <= content.EFFORT_GREEN:
        return "#2b9d8f", "🟢", "sustainable"
    if effort <= content.EFFORT_YELLOW:
        return "#e0a000", "🟡", "stretched"
    return "#d9534f", "🔴", "overwork"


def set_build_budget(team_id, hours):
    """Commit business-development hours this round (capped so effort ≤ 80)."""
    db.invalidate_run_cache()        # read the live spent_build, not this run's copy
    team = db.get_team(team_id)
    hours = int(max(0, min(max_build(team), hours)))
    spent_b = int(team.get("spent_build") or 0)
    db.update_team(team_id, build_budget=hours,
                   founder_hours=max(0, hours - spent_b), hours_round=db.current_round())
    db.set_ack(team_id, "time_plan_set")


def sync_round_hours(team):
    """Reset the round: default the business-dev budget, refill building hours, and
    clear per-round usage counters (unused hours are lost). Runs once per round."""
    cur = db.current_round()
    if int(team.get("hours_round") or 0) != cur:
        b = default_build(team)
        db.update_team(team["id"], build_budget=b, founder_hours=b, hours_round=cur,
                       spent_build=0, spent_train=0, spent_other=0)
        return db.get_team(team["id"])
    return team


def _add_usage(team_id, field, hours):
    """Increment a per-round hours-usage counter (spent_build/train/other)."""
    db.increment_team_field(team_id, field, hours)


def hours_breakdown(team):
    """The founder's committed week by task (sums to current effort), plus each
    hire's own working hours. Returns [(label, hours)]."""
    cats = [
        ("Admin", admin_hours(team)),
        ("Managing hires", int(management_hours(team["id"]))),
        ("Business dev", build_budget(team)),
        ("Training", int(team.get("spent_train") or 0)),
        ("Hiring", int(team.get("spent_other") or 0)),
    ]
    for h in db.list_hires(team["id"]):
        kind = "FT" if h["kind"] == "full_time" else "PT"
        cats.append((f"{kind} {h['role']}",
                     int(content.HIRE_OPTIONS.get(h["kind"], {}).get("work_hours", 0))))
    return cats


# Legacy aliases kept so other modules/founder card keep working.
def weekly_hours(team):
    return current_effort(team)


def round_hours_budget(team):
    return build_budget(team)


# ---- Founder learning-by-doing --------------------------------------------- #
def round_own_complete(team_id, rnd):
    """Whether a team finished THAT round's own decisions and concept checks
    (ignoring backlog carried from earlier rounds)."""
    items = round_progress(team_id, rnd) + concept_progress(team_id, rnd)
    return all(i["done"] for i in items) if items else False


def _apply_round_learning(team_id, completed_round):
    """Founder learns by running the business: doing a round's own work grows the
    founder skills that round leaned on (learning tied to the team's progress)."""
    if not round_own_complete(team_id, completed_round):
        return
    for k in skills_needed_this_round(completed_round):
        add_skill_progress(team_id, k, content.LEARNING_HOURS_PER_ROUND)


# ---- Per-round reset, salary, and learning --------------------------------- #
def on_round_change(new_round):
    """When the round advances: apply learning for each completed round, RESET each
    team's founder-hours to this week's budget (no carryover — unused hours are
    lost), and charge specialist salaries. Idempotent via a per-game marker."""
    gid = db.active_game_id()
    if gid:
        marker = db.get_game_marker(gid)
    else:
        try:
            marker = int(db.get_setting("hours_marker", "1"))
        except (TypeError, ValueError):
            marker = 1
    if new_round <= marker:
        return
    # Each (team, closed round) is processed once even if an advance is retried after
    # a crash part-way through: finalize and snapshots are upserts/first-write-wins,
    # the salary is charged through apply_once_tx (tagged with the round), and the
    # learning step is guarded by a per-team, per-round flag set right after it.
    for t in db.list_teams():   # active game's teams (or all, if no game context)
        for r in range(marker, new_round):
            # Freeze the round's score FIRST, from the work as it stands at close.
            finalize_round_result(t["id"], r, source="advance")
            # Snapshot learning metrics BEFORE applying new learning (trend charts).
            snapshot_metrics(t["id"], r)
            salary = sum((h["per_round"] or 0) for h in db.list_hires(t["id"]))
            if salary:
                db.apply_once_tx(t["id"], "salary", f"salary g{gid} r{r}", money=-salary,
                                 description=f"Specialist salaries (round {r})")
            flag = f"round_learning:{gid}:{t['id']}:{r}"
            if db.get_setting(flag) != "1":
                # Claim the step BEFORE applying it: a crash in between skips one round's
                # small learning bonus rather than applying it twice (at-most-once).
                db.set_global_setting(flag, "1")
                _apply_round_learning(t["id"], r)
        # (available hours reset lazily via sync_round_hours when a team next loads)
    if gid:
        db.set_game_marker(gid, new_round)
    else:
        db.set_setting("hours_marker", new_round)


def _parse_dt(text):
    if not text:
        return None
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


# --------------------------------------------------------------------------- #
# Round-advance serialization
#   Streamlit runs every session in one process, so a per-game lock stops several
#   sessions that load at the same moment (e.g. a whole class right after a
#   scheduled advance time) from each advancing the round, double-charging
#   salaries, double-applying learning, or double-sending round mail.
# --------------------------------------------------------------------------- #
_ADVANCE_LOCKS = {}
_ADVANCE_LOCKS_GUARD = threading.Lock()


def advance_lock(game_id):
    with _ADVANCE_LOCKS_GUARD:
        return _ADVANCE_LOCKS.setdefault(game_id, threading.RLock())


def sync_active_game():
    """Apply date-based auto-advance and round-change side effects for the active
    game, exactly once across concurrent sessions. If another session is already
    advancing this game, don't wait (that work can include slow AI mail) — just
    render with the current round; the next interaction picks up the result."""
    lock = advance_lock(db.active_game_id())
    if not lock.acquire(blocking=False):
        return db.current_round()
    try:
        db.invalidate_run_cache()          # re-read round/marker inside the lock
        prev = db.current_round()
        new = maybe_auto_advance()
        on_round_change(new)
        if new != prev and auto_flag("auto_run_on_advance", default=False):
            run_autopilot(new)
        return new
    finally:
        lock.release()


def director_advance(target):
    with advance_lock(db.active_game_id()):
        db.invalidate_run_cache()
        return _director_advance(target)


def _director_advance(target):
    """The single, canonical 'advance the cohort' action used by both Round Control
    and the Start-here home. Advancing from the current round to `target`:
      • moves the round and applies learning / resets hours / charges salaries,
      • auto-delivers any switched-on mail for each round that just closed,
      • runs the Auto-Director for the new round if that's enabled.
    Returns a summary for the UI to report."""
    cur = db.current_round()
    target = int(target)
    db.set_current_round(target)
    on_round_change(target)
    mail = {"foundry": 0, "mp": 0}
    autopilot = False
    if target > cur:
        for ended in range(cur, target):
            m = deliver_round_mail(ended)
            mail["foundry"] += m["foundry"]
            mail["mp"] += m["mp"]
        if auto_flag("auto_run_on_advance", default=False):
            run_autopilot(target)
            autopilot = True
    return {"from": cur, "to": target, "mail": mail, "autopilot": autopilot}


# Recommended "run it for me" automation bundle — lets a first-time director put the
# whole simulation on rails with one switch.
RECOMMENDED_AUTOMATION = ("auto_scoring_on", "auto_events_on", "auto_pivots_on",
                          "auto_run_on_advance")


def recommended_automation_on():
    """True when the full recommended automation bundle (incl. Foundry mail) is on."""
    return all(auto_flag(k, default=False) for k in RECOMMENDED_AUTOMATION) and mail_auto("foundry")


def set_recommended_automation(on):
    """Turn the whole recommended bundle on or off in one call."""
    for k in RECOMMENDED_AUTOMATION:
        set_auto_flag(k, bool(on))
    set_mail_auto("foundry", bool(on))
    if on and ai_available():
        set_mail_auto("mp", True)


def pre_advance_checklist(round_no=None):
    """A director's 'before you advance' checklist for the round about to close, so
    nothing is forgotten when advancing manually. Each item: label, ok (bool),
    detail, and required (a hard vs. soft gate)."""
    rnd = round_no or db.current_round()
    teams = db.list_teams()
    n = len(teams)
    items = []

    # 1) Commitments
    committed = sum(1 for t in teams
                    if (db.get_commitment(t["id"], rnd) or {}).get("committed"))
    items.append({
        "label": "Teams committed their round",
        "ok": n > 0 and committed == n,
        "detail": f"{committed}/{n} teams have committed Round {rnd}." if n else "No teams yet.",
        "required": False,
    })

    # 2) Deadline
    ds = deadline_status(rnd)
    if ds["set"]:
        items.append({"label": "Decision deadline passed",
                      "ok": ds["passed"],
                      "detail": (f"Due {ds['due_text']} — passed." if ds["passed"]
                                 else f"Due {ds['due_text']} ({ds['remaining']})."),
                      "required": False})
    else:
        items.append({"label": "Decision deadline set",
                      "ok": False,
                      "detail": "No advance time scheduled for this round (optional).",
                      "required": False})

    # 3) Pending pivot petitions
    pend = 0
    for t in teams:
        pend += sum(1 for p in db.list_pivots(t["id"]) if p["status"] == "Submitted")
    if rnd >= page_unlock_round("Pivot Petition"):
        items.append({"label": "Pivot petitions decided",
                      "ok": pend == 0,
                      "detail": (f"{pend} petition(s) awaiting your decision."
                                 if pend else "No pending petitions."),
                      "required": False})

    # 4) Market events issued (if events are in play and auto-events is off)
    if rnd >= page_unlock_round("Market Events") and not auto_flag("auto_events_on"):
        have = sum(1 for t in teams
                   if any(e["round"] == rnd for e in db.list_events(t["id"],
                                                                    include_broadcast=False)))
        items.append({"label": "Market events issued",
                      "ok": have == n and n > 0,
                      "detail": f"{have}/{n} teams have a Round {rnd} event.",
                      "required": False})

    # 4b) Evidence waiting for review (releases credit before the round is frozen)
    waiting = len(review_queue([t["id"] for t in teams]))
    items.append({"label": "Evidence reviewed",
                  "ok": waiting == 0,
                  "detail": (f"{waiting} item(s) waiting on Evidence Review." if waiting
                             else "Nothing waiting for review."),
                  "required": False})

    # 5) Round mail
    gid = db.active_game_id()
    f_sent = db.get_setting(_mail_sent_flag(gid, rnd, "foundry"), "0") == "1"
    items.append({
        "label": "Foundry feedback sent",
        "ok": f_sent or mail_auto("foundry"),
        "detail": ("Auto-send is on — it will post on advance." if mail_auto("foundry")
                   else ("Sent." if f_sent else "Not sent — send manually or turn on auto.")),
        "required": False,
    })
    if ai_available():
        m_sent = db.get_setting(_mail_sent_flag(gid, rnd, "mp"), "0") == "1"
        items.append({
            "label": "Managing Partner note sent",
            "ok": m_sent or mail_auto("mp"),
            "detail": ("Auto-send is on — it will post on advance." if mail_auto("mp")
                       else ("Sent." if m_sent else "Optional AI note not sent.")),
            "required": False,
        })

    done = sum(1 for i in items if i["ok"])
    return {"round": rnd, "items": items, "done": done, "total": len(items),
            "all_ok": done == len(items)}


def maybe_auto_advance():
    """Advance the current round if a scheduled advance time has passed.

    The app has no background scheduler, so this runs on page load: current_round
    becomes the highest round whose advance_at is in the past (never going backward,
    never exceeding total_rounds). Returns the (possibly unchanged) current round.
    """
    now = datetime.now(timezone.utc)
    cur = db.current_round()
    target = cur
    for row in get_schedule():
        dt = _parse_dt(row["advance_at"])
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            if dt <= now and row["round"] > target:
                target = row["round"]
    if target != cur:
        db.set_current_round(target)
        # Deliver any auto-switched mail for each round that just closed.
        for ended in range(cur, target):
            try:
                deliver_round_mail(ended)
            except Exception:   # noqa: BLE001 — mail must never block an advance
                pass
    return target


def next_scheduled_advance():
    """Return (round, datetime_text) for the next future advance, or None."""
    now = datetime.now(timezone.utc)
    for row in get_schedule():
        dt = _parse_dt(row["advance_at"])
        if dt is not None:
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            if dt > now:
                return row["round"], row["advance_at"]
    return None


# --------------------------------------------------------------------------- #
# Decision deadlines & round commitments
#   A round's decisions are due when the NEXT round begins (its scheduled advance
#   time). If that time isn't set, the deadline is "unspecified" and the round
#   never auto-locks — the Director decides when to move on.
# --------------------------------------------------------------------------- #
def _aware(dt):
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def decision_due_at(rnd):
    """ISO text of when round `rnd`'s decisions are due, or None if unspecified.

    Uses the start time of the next round (round rnd+1's advance_at)."""
    for row in get_schedule():
        if row["round"] == rnd + 1:
            return row["advance_at"]
    return None


def decision_due_dt(rnd):
    return _aware(_parse_dt(decision_due_at(rnd)))


def deadline_status(rnd):
    """Human-friendly deadline info for a round.

    Returns a dict: {set: bool, due_at: iso|None, due_text: str, passed: bool,
    remaining: str}."""
    due = decision_due_dt(rnd)
    if due is None:
        return {"set": False, "due_at": None,
                "due_text": "No deadline set — decisions stay open until your instructor "
                            "advances the round.",
                "passed": False, "remaining": ""}
    now = datetime.now(timezone.utc)
    passed = due <= now
    if passed:
        remaining = "past due"
    else:
        delta = due - now
        days = delta.days
        hours = delta.seconds // 3600
        mins = (delta.seconds % 3600) // 60
        remaining = (f"{days}d {hours}h left" if days else
                     (f"{hours}h {mins}m left" if hours else f"{mins}m left"))
    return {"set": True, "due_at": decision_due_at(rnd),
            "due_text": due.astimezone().strftime("%a %b %d, %Y at %I:%M %p"),
            "passed": passed, "remaining": remaining}


def commitment_snapshot(team_id, rnd):
    """A compact record of what is / isn't done for this round, for scoring."""
    cl = round_checklist(team_id, rnd)
    items = cl["decisions"] + cl["questions"] + cl["carried"]
    done = sum(1 for i in items if i["done"])
    return {"total": len(items), "done": done,
            "labels_done": [i.get("label") for i in items if i["done"]],
            "labels_open": [i.get("label") for i in items if not i["done"]]}


def commitment_state(team_id, rnd):
    """Full commit state for a team+round: committed?, locked (past due)?, snapshot."""
    row = db.get_commitment(team_id, rnd)
    ds = deadline_status(rnd)
    committed = bool(row and row["committed"])
    # Once the deadline passes, a team can no longer change its commitment.
    locked = ds["set"] and ds["passed"]
    return {"committed": committed, "locked": locked,
            "committed_at": (row or {}).get("committed_at"),
            "deadline": ds}


def editing_locked(team_id, rnd=None):
    """True when the team's work is frozen for the round: they've committed, OR the
    round's decision deadline has passed (committed or not).

    While committed, every tool is view-only so a team can't quietly change committed
    work and forget to re-commit. Withdrawing (before the deadline) unlocks editing.
    After the deadline nobody can edit that round's work; the next round opens when
    the schedule (or the Director) advances."""
    rnd = db.current_round() if rnd is None else rnd
    st_ = commitment_state(team_id, rnd)
    return st_["committed"] or st_["locked"]


def commit_round(team_id, rnd):
    """Team locks in this round's work. No-op if the deadline has passed already."""
    st = commitment_state(team_id, rnd)
    if st["locked"]:
        return False, "The deadline has passed — this round is locked."
    snap = commitment_snapshot(team_id, rnd)
    db.set_commitment(team_id, rnd, True, decision_due_at(rnd), json.dumps(snap))
    return True, "Committed."


def decommit_round(team_id, rnd):
    """Team withdraws its commitment to keep editing — only before the deadline."""
    st = commitment_state(team_id, rnd)
    if st["locked"]:
        return False, "The deadline has passed — you can no longer withdraw."
    db.set_commitment(team_id, rnd, False, decision_due_at(rnd), None)
    return True, "Commitment withdrawn — you can keep editing."


# --------------------------------------------------------------------------- #
# Evidence economy
# --------------------------------------------------------------------------- #
def credits_for_evidence(strength):
    """Evidence Credits earned for a logged piece of evidence of a given strength."""
    return round(strength * content.CREDITS_PER_STRENGTH, 1)


# Language cues used to sanity-check how a team rated a piece of evidence.
# Behavior beats opinion: the ladder pays for what customers DID, not what they SAID.
_OPINION_CUES = [
    "would", "could", "might", "may ", "think", "thinks", "thought", "believe",
    "like the idea", "love the idea", "likes it", "loved it", "interested",
    "sounds ", "seems ", "probably", "maybe", "i'd", "they'd", "we'd",
    "would pay", "would buy", "would use", "would try", "plan to", "planning to",
    "intend", "intention", "hypothetical", "in theory", "cool", "nice idea",
    "great idea", "said they", "told us they", "wants ", "want to", "hope",
]
_BEHAVIOR_CUES = [
    "paid", "pay us", "bought", "purchase", "purchased", "signed", "sign-up",
    "signed up", "preorder", "pre-order", "pre-ordered", "preordered", "deposit",
    "subscribed", "subscription", "returned", "reordered", "used it", "trial",
    "trialed", "downloaded", "installed", "committed", "letter of intent", "loi",
    "invoice", "wired", "venmo", "credit card", "put down", "gave us money",
]


_CONDITIONAL_CUES = [
    "would have", "would've", "'d have", "if it existed", "if we had", "if there was",
    "if there were", "if we built", "if you built", "hypothetically", "would pay",
    "would buy", "would sign", "said they would", "said they'd",
]
_AI_CUES = ["chatgpt", "gpt-", "gpt4", "gpt 4", "ai persona", "persona", "ai-generated",
            "ai generated", "generated interview", "simulated interview", "synthetic",
            "gemini", "copilot", "claude.ai", "llm"]


def _has_cue(text, cues):
    t = (text or "").lower()
    return any(c in t for c in cues)


def evidence_flags(description, source, strength):
    """Heuristic misclassification check comparing the WORDS to the claimed strength.

    Returns a list of gentle warning strings (empty if nothing looks off). The goal
    is to make teams practice telling behavior from opinion — the core skill — not to
    block them."""
    flags = []
    text = f"{description or ''} {source or ''}"
    opinion = _has_cue(text, _OPINION_CUES)
    behavior = _has_cue(text, _BEHAVIOR_CUES)
    # Claimed as behavioral/committal but the wording reads like a stated intention.
    if strength >= 6 and opinion and not behavior:
        flags.append(
            "This reads like something a customer **said** or **would** do, not something "
            f"they actually did — behavioral evidence (strength {strength}) usually describes "
            "an action taken (paid, signed, pre-ordered, used). Double-check the rating, or "
            "add what they physically did.")
    # A hypothetical/intention rating is fine, but nudge toward stronger tests.
    if strength <= 2 and behavior and not opinion:
        flags.append(
            "This describes a real action, which is usually **stronger** than a strength-"
            f"{strength} opinion — you may be under-crediting it. Re-check the ladder.")
    # Conditional / hypothetical wording even when action words appear
    # ("she would have paid", "he'd have signed if…") — an intention, not an action.
    if strength >= 4 and not flags and _has_cue(text, _CONDITIONAL_CUES):
        flags.append(
            "This uses conditional or hypothetical wording (\"would have\", \"if it "
            "existed\") — that describes an intention, even if it mentions paying or "
            f"signing. Strength {strength} needs something the customer actually did.")
    # AI personas / generated interviews presented as real research.
    if _has_cue(text, _AI_CUES):
        flags.append(
            "This mentions an AI tool or persona. AI-generated interviews and personas are "
            "practice material, not customer evidence — log them as **AI practice**.")
    # High strength claimed with no concrete action words at all.
    if strength >= 8 and not behavior:
        flags.append(
            f"Strength {strength} is near the top of the ladder (a binding commitment). Make "
            "sure the description names the concrete commitment (a signed LOI, a payment, a "
            "paid trial) — reviewers and your instructor will look for it.")
    return flags


# --------------------------------------------------------------------------- #
# Stage 1 evidence model — origin, direction, review-gated credit.
#   These are Venture Foundry's own simulation rules (constants in content.py),
#   not rules prescribed by the source books. The wording flags above remain a
#   COACHING heuristic: they never change credits directly; they only route an
#   item to instructor review instead of auto-acceptance.
# --------------------------------------------------------------------------- #
QUALIFIED_STATUSES = ("Auto-accepted", "Accepted", "Downgraded")


def evidence_release(strength):
    """Credits released when an item of this strength is accepted (beyond the base)."""
    return round(max(0, strength or 0) * content.EVIDENCE_RELEASE_PER_STRENGTH, 1)


def evidence_is_qualified(e):
    """Counts toward settling an assumption: real-world and accepted (auto or by review)."""
    return (e.get("origin") in db.REAL_ORIGINS) and e.get("review_status") in QUALIFIED_STATUSES


def evidence_review_label(e):
    """Short label for an item's review state (legacy rows have none)."""
    if (e.get("origin") or "") == "AI practice":
        return "Practice (not evidence)"
    return e.get("review_status") or "Legacy (pre-review)"


def _today():
    return datetime.now(timezone.utc).date().isoformat()


def interpretive_strength(evidence_type, dims, sample_n=None, limitations=None):
    """Strength of an item from TBI's four contrasts (as picked by the team), capped by
    the evidence type they chose and by known ceilings (e.g. letters of intent are
    usually not binding). Returns (strength, reasons) — reasons are plain-language
    statements; the arithmetic is deliberately not shown to students."""
    ladder = content.EVIDENCE_LADDER_MAP.get(evidence_type, 0)
    reasons = []
    pts = 0
    for key, _q, _opts, (weak, strong) in content.STRENGTH_DIMENSIONS:
        if dims.get(key):
            pts += 2
            reasons.append(f"it rests on {strong}")
        else:
            reasons.append(f"it rests on {weak}")
    if sample_n and int(sample_n) >= content.STRENGTH_SAMPLE_BONUS_N:
        pts += 1
        reasons.append(f"it covers {int(sample_n)} people/observations")
    if (limitations or "").strip():
        pts += 1
        reasons.append("you named its limitations")
    strength = min(10, pts, ladder)
    if strength == ladder and pts > ladder:
        reasons.append(f"the type you chose (\"{evidence_type}\") sets its ceiling")
    cap = content.NONBINDING_TYPES.get(evidence_type)
    if cap is not None and strength > cap:
        strength = cap
        reasons.append("letters of intent are usually not binding, so they're counted below "
                       "an actual payment")
    return int(strength), reasons


def _word_set(text):
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(w) > 2}


def find_similar_evidence(team_id, description, source):
    """An existing counted item whose wording overlaps this one heavily (a likely
    re-log with small edits), or None. Similarity = shared words / all words."""
    words = _word_set(f"{description} {source}")
    if len(words) < 3:
        return None
    best, best_sim = None, 0.0
    for e in db.list_counted_evidence(team_id):
        other = _word_set(f"{e['description']} {e.get('source') or ''}")
        if not other:
            continue
        sim = len(words & other) / len(words | other)
        if sim > best_sim:
            best, best_sim = e, sim
    return best if best_sim >= content.NEAR_DUPLICATE_SIMILARITY else None


def log_evidence(team_id, description, evidence_type, source, justification,
                 assumption_id=None, direction=None, origin="Real-world",
                 collected_on=None, sample_n=None, limitations=None,
                 interpretation=None, dims=None):
    """Validate and log one evidence item; pay its credit per the Stage 1 rules.

    Returns a dict: ok, message, evidence_id, paid, status, pending, flags, strength.
    Real-world items pay EVIDENCE_BASE_CREDIT at once. Items at or below
    EVIDENCE_AUTO_ACCEPT_MAX_STRENGTH with no wording flag are auto-accepted and
    also receive their release; stronger or flagged items wait for review.
    AI-practice items are stored for rehearsal only: no credit, no assumption link."""
    description = (description or "").strip()
    justification = (justification or "").strip()
    out = {"ok": False, "evidence_id": None, "paid": 0, "status": None, "pending": False,
           "flags": [], "strength": 0}
    if not description:
        out["message"] = "Describe what you observed (one line of facts, numbers or a quote)."
        return out
    if not justification:
        out["message"] = "Add the one-line justification: why is this that strength?"
        return out
    if origin not in content.EVIDENCE_ORIGINS:
        out["message"] = "Choose where this came from: Real-world or AI practice."
        return out
    if evidence_type not in content.EVIDENCE_LADDER_MAP:
        out["message"] = "Pick an evidence type from the ladder."
        return out
    practice = origin == "AI practice"
    if practice and assumption_id is not None:
        out["message"] = ("AI-practice material can't be linked to an assumption — it is "
                          "rehearsal, not customer evidence. Remove the link or log real evidence.")
        return out
    if assumption_id is not None and direction not in content.EVIDENCE_DIRECTIONS:
        out["message"] = ("Say whether this supports, contradicts, or is inconclusive for the "
                          "linked assumption.")
        return out
    if (assumption_id is not None and dims is not None and not practice
            and not (interpretation or "").strip()):
        out["message"] = ("Add your interpretation: what does this observation mean for the "
                          "linked assumption? (Keep it separate from what you observed.)")
        return out
    reasons = []
    ladder = content.EVIDENCE_LADDER_MAP[evidence_type]
    if practice:
        strength = 0
    elif dims is not None:
        strength, reasons = interpretive_strength(evidence_type, dims, sample_n, limitations)
    else:
        strength = ladder                         # API/back-compat path: type value
    flags = [] if practice else evidence_flags(description, source, strength)
    similar = None if practice else find_similar_evidence(team_id, description, source)
    if similar is not None:
        flags = flags + [f"This looks very similar to evidence item #{similar['id']} you already "
                         "logged. If it's the same observation, withdraw one; if it's new, "
                         "say what's different."]
    if practice:
        status, award = "Practice", 0.0
    elif (strength < content.EVIDENCE_REVIEW_MIN_STRENGTH and not flags):
        status = "Auto-accepted"
        award = content.EVIDENCE_BASE_CREDIT + evidence_release(strength)
    else:
        status, award = "Pending review", content.EVIDENCE_BASE_CREDIT
    fields = {
        "description": description, "evidence_type": evidence_type, "strength": strength,
        "source": (source or "").strip(), "assumption_id": assumption_id,
        "justification": justification, "origin": origin,
        "direction": direction if assumption_id is not None else None,
        "collected_on": collected_on or _today(),
        "sample_n": int(sample_n) if sample_n else None,
        "limitations": (limitations or "").strip() or None,
        "review_status": status,
        "dedupe_key": db._normalize_dedupe(description, source),
        "interpretation": (interpretation or "").strip() or None,
        "strength_dims": json.dumps(dims) if dims is not None else None,
        "ladder_strength": ladder,
        "strength_reasons": json.dumps(reasons) if reasons else None,
        "similar_to": similar["id"] if similar is not None else None,
    }
    rnd = db.current_round()
    kind, val, paid = db.insert_evidence_tx(team_id, fields, award,
                                            content.EVIDENCE_CREDIT_CAP_PER_ROUND, rnd)
    if kind == "duplicate":
        out["message"] = (f"This looks like a copy of evidence item #{val} already in your "
                          "ledger, so it wasn't logged again (and no credits were paid). If it "
                          "is genuinely new, describe what's different about it.")
        out["evidence_id"] = val
        out["status"] = "duplicate"
        return out
    if kind == "error":
        out["message"] = val
        return out
    out.update({"ok": True, "evidence_id": val, "paid": paid, "status": status,
                "pending": status == "Pending review", "flags": flags, "strength": strength,
                "reasons": reasons})
    if practice:
        out["message"] = "Saved as AI practice — useful rehearsal, but it earns no credit."
    elif status == "Pending review":
        out["message"] = (f"Logged. +{paid} credit now; +{evidence_release(strength)} more is "
                          "released when your instructor accepts it.")
    else:
        out["message"] = f"Logged and accepted. +{paid} Evidence Credits."
    if paid < award and not practice:
        out["message"] += (f" (This round's evidence-credit cap of "
                           f"{content.EVIDENCE_CREDIT_CAP_PER_ROUND:.0f} limited the payout.)")
    if assumption_id is not None:
        refresh_assumption_status(team_id, assumption_id)
    return out


def log_evidence_and_award(team_id, description, evidence_type, source,
                           assumption_id=None, justification=None, direction=None):
    """Backward-compatible wrapper around log_evidence. Returns (credits_paid, strength)."""
    res = log_evidence(team_id, description, evidence_type, source,
                       justification or "(no justification given)",
                       assumption_id=assumption_id,
                       direction=direction or ("Supports" if assumption_id else None))
    return res["paid"], res["strength"]


REVIEW_ACTIONS = ("accept", "downgrade", "needs_artifact", "duplicate", "reopen")


def _review_target(row, others, base_strength):
    base = content.EVIDENCE_BASE_CREDIT
    room = max(0.0, content.EVIDENCE_CREDIT_CAP_PER_ROUND - others)
    return min(base + evidence_release(base_strength), room)


def review_evidence(team_id, evidence_id, action, reason="", new_type=None, actor="Director"):
    """Instructor review of one evidence item. Settles its credits so the item's total
    award matches the decision (idempotent). Legacy (pre-review) and practice items
    are not reviewable here. Returns (ok, message, credit_delta)."""
    if action not in REVIEW_ACTIONS:
        return False, "Unknown review action.", 0
    if action == "downgrade" and new_type not in content.EVIDENCE_LADDER_MAP:
        return False, "Choose the evidence type it should have been.", 0
    if action in ("downgrade", "duplicate", "needs_artifact") and not (reason or "").strip():
        return False, "Add a short reason the team will see.", 0

    def decide(row, others):
        st0 = row.get("review_status")
        if st0 is None:
            raise _ReviewRefused("Legacy items logged before reviews existed keep their "
                                 "original credits and aren't re-reviewed.")
        if st0 in ("Practice", "Withdrawn"):
            raise _ReviewRefused(f"This item is {st0.lower()} and can't be reviewed.")
        base = content.EVIDENCE_BASE_CREDIT
        room = max(0.0, content.EVIDENCE_CREDIT_CAP_PER_ROUND - others)
        if action == "accept":
            target, upd = _review_target(row, others, row["strength"]), {"review_status": "Accepted"}
        elif action == "downgrade":
            ns = content.EVIDENCE_LADDER_MAP[new_type]
            target = _review_target(row, others, ns)
            upd = {"review_status": "Downgraded", "evidence_type": new_type, "strength": ns}
        elif action == "needs_artifact":
            target, upd = min(base, room), {"review_status": "Needs artifact"}
        elif action == "duplicate":
            target, upd = 0.0, {"review_status": "Duplicate"}
        else:   # reopen → back to pending
            target, upd = min(base, room), {"review_status": "Pending review"}
        upd["review_note"] = (reason or "").strip() or None
        if (upd.get("review_status") == st0 and round(target, 1) == round(row["credits_award"] or 0, 1)
                and upd.get("strength", row["strength"]) == row["strength"]):
            return None
        return {"updates": upd, "target_award": target, "action": action, "note": reason}

    try:
        ok, msg, delta = db.evidence_tx(team_id, evidence_id, decide, actor=actor)
    except _ReviewRefused as exc:
        return False, str(exc), 0
    if ok:
        e = db.get_evidence(team_id, evidence_id)
        if e and e.get("assumption_id"):
            refresh_assumption_status(team_id, e["assumption_id"])
    return ok, msg, delta


def withdraw_evidence(team_id, evidence_id, reason=""):
    """A team retracts one of its own items (e.g. mislabelled). Its credits are
    returned; it stops counting; it stays visible in the ledger with its history.
    The team can then log a corrected item. Returns (ok, message, delta)."""
    def decide(row, others):
        if row.get("review_status") in (None,):
            raise _ReviewRefused("Legacy items can't be withdrawn here — ask your instructor.")
        if row.get("review_status") in ("Withdrawn", "Duplicate"):
            return None
        return {"updates": {"review_status": "Withdrawn",
                            "review_note": (reason or "").strip() or "Withdrawn by team"},
                "target_award": 0.0, "action": "withdrawn by team", "note": reason}
    try:
        ok, msg, delta = db.evidence_tx(team_id, evidence_id, decide, actor="team")
    except _ReviewRefused as exc:
        return False, str(exc), 0
    if ok:
        e = db.get_evidence(team_id, evidence_id)
        if e and e.get("assumption_id"):
            refresh_assumption_status(team_id, e["assumption_id"])
    return ok, ("Withdrawn — credits returned. Log a corrected item if needed." if delta or ok
                else msg), delta


class _ReviewRefused(Exception):
    pass


def spot_check_item(team_id, round_no):
    """One auto-accepted real-world item per team per round, picked at random (seeded,
    so the pick is stable) for the instructor to spot-check. Returns the item while
    it is still un-reviewed, else None. The pick is remembered once made."""
    key = f"spotcheck:{team_id}:{round_no}"
    picked = db.get_setting(key)
    if picked:
        e = db.get_evidence(team_id, int(picked))
        return e if e and e.get("review_status") == "Auto-accepted" else None
    pool = [e for e in db.list_evidence(team_id)
            if e.get("round") == round_no and e.get("review_status") == "Auto-accepted"
            and (e.get("origin") in db.REAL_ORIGINS)]
    if not pool:
        return None
    import random as _r
    choice = _r.Random(f"{team_id}:{round_no}").choice(sorted(pool, key=lambda e: e["id"]))
    db.set_global_setting(key, choice["id"])
    return choice


def review_queue(team_ids, round_no=None):
    """Evidence awaiting the instructor, oldest first: everything Pending review or
    Needs artifact (strength 7+, flagged, near-duplicates, outcome overrides), plus a
    seeded random spot-check of one auto-accepted item per team for the round."""
    out = []
    for tid in team_ids:
        for e in db.list_evidence(tid):
            if e.get("review_status") in ("Pending review", "Needs artifact"):
                out.append(e)
        if round_no is not None:
            sc = spot_check_item(tid, round_no)
            if sc is not None:
                out.append({**sc, "_spot_check": True})
    return sorted(out, key=lambda e: e["id"])


# --------------------------------------------------------------------------- #
# Assumption (Claim) status — derived from evidence, not typed in.
# --------------------------------------------------------------------------- #
def derived_assumption_status(team_id, assum_id):
    """What the evidence says the status should be, or None if it doesn't decide.

    1. The most recent experiment on it with a Supported/Refuted outcome decides.
    2. Otherwise ≥ ASSUMPTION_SETTLE_MIN_ITEMS qualified items in one direction with
       combined strength ≥ ASSUMPTION_SETTLE_MIN_STRENGTH settle it (if both
       directions qualify, it stays Testing — the evidence conflicts).
    3. Otherwise, any experiment or linked evidence means Testing."""
    exps = [e for e in db.list_experiments(team_id) if e["assumption_id"] == assum_id]
    resolved = sorted((e for e in exps if e["outcome"] in ("Supported", "Refuted")),
                      key=lambda e: e["id"])
    if resolved:
        return resolved[-1]["outcome"]
    ev = [e for e in db.list_evidence(team_id)
          if e.get("assumption_id") == assum_id and evidence_is_qualified(e)]
    def settles(d):
        items = [e for e in ev if e.get("direction") == d]
        return (len(items) >= content.ASSUMPTION_SETTLE_MIN_ITEMS
                and sum(e["strength"] or 0 for e in items) >= content.ASSUMPTION_SETTLE_MIN_STRENGTH)
    sup, con = settles("Supports"), settles("Contradicts")
    if sup and not con:
        return "Supported"
    if con and not sup:
        return "Refuted"
    any_linked = exps or [e for e in db.list_evidence(team_id)
                          if e.get("assumption_id") == assum_id
                          and e.get("review_status") not in db.EVIDENCE_EXCLUDED_STATUSES]
    return "Testing" if any_linked else None


def refresh_assumption_status(team_id, assum_id):
    """Re-derive an assumption's status after new evidence/results. Instructor
    overrides are never touched. Legacy hand-set Supported/Refuted statuses are kept
    unless the evidence now settles the assumption. Returns the status."""
    a = db.get_assumption(team_id, assum_id)
    if not a:
        return None
    src = a.get("status_source")
    if src == "instructor":
        return a["status"]
    derived = derived_assumption_status(team_id, assum_id)
    cur = a["status"]
    if derived in ("Supported", "Refuted"):
        new = derived
    elif cur in ("Supported", "Refuted") and src in (None, "legacy", "student"):
        return cur                       # grandfathered — evidence hasn't settled it yet
    elif derived == "Testing":
        new = "Testing"
    elif cur in ("Supported", "Refuted"):
        new = "Testing" if src == "derived" else cur   # derived result went away
    else:
        return cur                       # Untested / Ignored stay as the team set them
    note = "Set automatically from experiment results/evidence"
    exps = sorted((e for e in db.list_experiments(team_id)
                   if e["assumption_id"] == assum_id and e["outcome"] in ("Supported", "Refuted")),
                  key=lambda e: e["id"])
    if new in ("Supported", "Refuted") and exps and exps[-1].get("simulated"):
        note = "Set by a SIMULATED test (simulation pathway) — not real-world evidence"
    if new != cur or src != "derived" or (a.get("status_note") or "") != note:
        db.set_assumption_status(team_id, assum_id, new, "derived", note)
    return new


def set_assumption_status_by_team(team_id, assum_id, status):
    """Teams may only mark Untested / Testing / Ignored. Supported and Refuted come
    from evidence (or an instructor). Returns (ok, message)."""
    a = db.get_assumption(team_id, assum_id)
    if not a:
        return False, "Assumption not found for your team."
    if status not in content.ASSUMPTION_MANUAL_STATUSES:
        return False, ("Supported and Refuted are set automatically when a test resolves or "
                       "reviewed evidence settles the assumption.")
    if a.get("status_source") == "instructor":
        return False, "Your instructor set this status; ask them to change it."
    if a["status"] in ("Supported", "Refuted") and a.get("status_source") == "derived":
        return False, ("This status comes from your evidence. Log new evidence (or run a test) "
                       "if you think it has changed.")
    db.set_assumption_status(team_id, assum_id, status, "student", None)
    return True, "Status updated."


def instructor_set_assumption_status(team_id, assum_id, status, reason):
    """Director override (or release of an override with status='auto')."""
    if not (reason or "").strip():
        return False, "Add a reason the team will see."
    if status == "auto":
        db.set_assumption_status(team_id, assum_id,
                                 (db.get_assumption(team_id, assum_id) or {}).get("status", "Untested"),
                                 "derived", None)
        return True, f"Released to automatic: now {refresh_assumption_status(team_id, assum_id)}."
    if status not in content.ASSUMPTION_ALL_STATUSES:
        return False, "Unknown status."
    n = db.set_assumption_status(team_id, assum_id, status, "instructor", reason.strip())
    return (True, "Override saved.") if n else (False, "Assumption not found for that team.")


# --------------------------------------------------------------------------- #
# Experiment purchasing and results (Stage 1: atomic, pre-registered, computed)
# --------------------------------------------------------------------------- #
def validate_thresholds(success_value, failure_value, higher_is_better=True):
    """None if the numeric thresholds are coherent, else a helpful message."""
    if success_value is None or failure_value is None:
        return "Enter a number for both the success and failure thresholds."
    if higher_is_better and not success_value > failure_value:
        return ("When higher is better, the success threshold must be ABOVE the failure "
                "threshold (the gap between them is the 'inconclusive' zone).")
    if not higher_is_better and not success_value < failure_value:
        return ("When lower is better, the success threshold must be BELOW the failure "
                "threshold (the gap between them is the 'inconclusive' zone).")
    return None


def compute_outcome(exp, observed_value):
    """Compare an observed value to the pre-registered numeric thresholds.
    Returns Supported / Refuted / Inconclusive, or None if the experiment has no
    numeric thresholds (legacy) or no observation yet."""
    sv, fv = exp.get("success_value"), exp.get("failure_value")
    if sv is None or fv is None or observed_value is None:
        return None
    hib = exp.get("higher_is_better")
    hib = True if hib is None else bool(hib)
    v = float(observed_value)
    if hib:
        return "Supported" if v >= sv else ("Refuted" if v <= fv else "Inconclusive")
    return "Supported" if v <= sv else ("Refuted" if v >= fv else "Inconclusive")


def experiment_locked(exp, current_round=None):
    """A recorded result locks once the round it was recorded in has ended."""
    rr = exp.get("result_round")
    cur = db.current_round() if current_round is None else current_round
    return rr is not None and rr < cur


def purchase_experiment(team_id, card, assumption_id, hypothesis, metric,
                        success_threshold, failure_threshold, decision_rule,
                        predicted_outcome=None, confidence=None, success_value=None,
                        failure_value=None, higher_is_better=None, request_key=None):
    """Charge the team and record a designed experiment — atomically.

    Captures the team's PREDICTION and confidence up front (calibration loop) and,
    for new experiments, NUMERIC success/failure thresholds so the outcome can be
    computed from the observed result. A retried submit with the same request_key
    never charges twice. Returns (ok, message, experiment_id|None)."""
    if success_value is not None or failure_value is not None:
        err = validate_thresholds(success_value, failure_value,
                                  True if higher_is_better is None else bool(higher_is_better))
        if err:
            return False, err, None
    plan = {"hypothesis": hypothesis, "metric": metric, "success_threshold": success_threshold,
            "failure_threshold": failure_threshold, "decision_rule": decision_rule,
            "predicted_outcome": predicted_outcome, "confidence": confidence,
            "success_value": success_value, "failure_value": failure_value,
            "higher_is_better": (None if higher_is_better is None else int(bool(higher_is_better)))}
    ok, msg, exp_id, _created = db.purchase_experiment_tx(
        team_id, card, assumption_id, plan, request_key=request_key,
        round_no=db.current_round())
    return ok, msg, exp_id


_OUTCOME_DIRECTION = {"Supported": "Supports", "Refuted": "Contradicts",
                      "Inconclusive": "Inconclusive"}


def record_experiment_result(team_id, exp_id, observed_value=None, observed_n=None,
                             result_text="", learned="", decision="", outcome=None,
                             override_reason="", _simulated=False):
    """Save a Learning Card. With numeric thresholds the outcome is COMPUTED from the
    observed value; choosing a different outcome needs a written reason (and sends
    the resulting evidence to instructor review). A resolved result (Supported,
    Refuted or Inconclusive) creates exactly one linked evidence item, paid by the
    same rules as any evidence — contradicting results earn the same as supporting.
    Results lock when the round they were recorded in ends.
    Returns (ok, message)."""
    exp = next((e for e in db.list_experiments(team_id) if e["id"] == exp_id), None)
    if not exp:
        return False, "Experiment not found for your team."
    if experiment_locked(exp):
        return False, ("This result was recorded in an earlier round and is now locked. "
                       "Ask your instructor if it needs correcting.")
    computed = compute_outcome(exp, observed_value)
    override_reason = (override_reason or "").strip()
    if outcome is None:
        outcome = computed
    if outcome is None:
        return False, "Enter the observed value (or choose an outcome)."
    if computed and outcome in _OUTCOME_DIRECTION and outcome != computed and not override_reason:
        return False, (f"Your thresholds say this result is **{computed}**. To record "
                       f"**{outcome}** instead, explain why in the override box.")
    if (outcome in _OUTCOME_DIRECTION and computed is None
            and not (result_text or "").strip() and observed_value is None):
        return False, "Describe what you observed before recording an outcome."
    resolved = outcome in _OUTCOME_DIRECTION
    exp_updates = {"result": result_text, "learned": learned, "decision": decision,
                   "outcome": outcome, "observed_value": observed_value,
                   "observed_n": int(observed_n) if observed_n else None,
                   "computed_outcome": computed,
                   "override_reason": override_reason or None}
    if resolved and exp.get("result_round") is None:
        exp_updates["result_round"] = db.current_round()
    if _simulated:
        exp_updates["simulated"] = 1
    ev_fields = None
    award = 0.0
    if resolved:
        strength = int(exp.get("evidence_strength") or 0)
        obs = (f"{observed_value:g}" if observed_value is not None else "")
        desc = (f"{exp['card_type']} result — {exp.get('metric') or 'metric'}: {obs} "
                f"{('(n=' + str(int(observed_n)) + ') ') if observed_n else ''}"
                f"{('— ' + result_text.strip()) if (result_text or '').strip() else ''}").strip()
        overridden = bool(computed and outcome != computed)
        ev_fields = {"description": desc[:500], "direction": _OUTCOME_DIRECTION[outcome],
                     "justification": (learned or "").strip() or "Pre-registered test result",
                     "sample_n": int(observed_n) if observed_n else None}
        if not exp.get("evidence_id"):
            auto = ((strength <= content.EVIDENCE_AUTO_ACCEPT_MAX_STRENGTH or _simulated)
                    and not overridden)
            ev_fields.update({
                "evidence_type": f"Experiment result: {exp['card_type']}", "strength": strength,
                "source": (f"Experiment #{exp_id} (SIMULATED run)" if _simulated
                           else f"Experiment #{exp_id} (pre-registered test)"),
                "assumption_id": exp["assumption_id"],
                "origin": "Simulation" if _simulated else "Real-world",
                "collected_on": _today(),
                "review_status": "Auto-accepted" if auto else "Pending review",
                "dedupe_key": f"experiment {exp_id}"})
            award = content.EVIDENCE_BASE_CREDIT + (evidence_release(strength) if auto else 0)
        elif overridden:
            ev_fields["review_status"] = "Pending review"
    ok, msg, ev_id = db.record_experiment_result_tx(
        team_id, exp_id, exp_updates, ev_fields, award,
        content.EVIDENCE_CREDIT_CAP_PER_ROUND, db.current_round())
    if not ok:
        return False, msg
    if exp["assumption_id"]:
        refresh_assumption_status(team_id, exp["assumption_id"])
    if not resolved:
        return True, "Saved."
    note = {"Supported": "Your thresholds were met.",
            "Refuted": "The result crossed your failure threshold — a clear answer is "
                       "valuable learning; use your decision rule.",
            "Inconclusive": "The result landed between your thresholds — the assumption "
                            "stays 'Testing'. Consider a stronger or better-targeted test."}[outcome]
    return True, f"Learning Card saved as **{outcome}**. {note}"


# --------------------------------------------------------------------------- #
# Instructor-enabled simulation pathway (Venture Foundry's own simulation rule).
#   For teams that can't reach real customers in time. Each assumption has a hidden
#   "true" rate drawn once from the team's territory; a simulated run samples n
#   simulated customers and reports the % who responded. Weak (opinion-style) cards
#   over-state interest, just as stated intentions do in real life. Results are
#   labelled SIMULATION everywhere, count toward deliverables, assumption status and
#   venture value, and never toward the reasoning-quality evidence scores.
# --------------------------------------------------------------------------- #
def sim_enabled(team_id):
    return db.get_setting(f"sim_enabled:{team_id}", "0") == "1"


def set_sim_enabled(team_id, on):
    db.set_global_setting(f"sim_enabled:{team_id}", "1" if on else "0")


def _sim_true_rate(team_id, assumption_id):
    import hashlib
    import random as _r
    t = db.get_team(team_id) or {}
    seed = hashlib.sha256(f"{team_id}:{assumption_id}:{t.get('opportunity', '')}".encode()).hexdigest()
    return _r.Random(seed).uniform(0.02, 0.40)


def card_min_sample(card_name):
    card = content.EXPERIMENT_CARD_MAP.get(card_name) or {}
    m = re.search(r"\d+", str(card.get("sample", "")))
    return int(m.group()) if m else 10


def simulate_experiment(team_id, exp_id, n):
    """Run a SIMULATED version of an experiment with sample size n. Only for teams the
    instructor enabled; one run per experiment (no re-rolling). The observed value
    is the % of the simulated sample that responded, so thresholds must be % values.
    Returns (ok, message)."""
    if not sim_enabled(team_id):
        return False, "The simulation pathway isn't enabled for your team (ask your instructor)."
    exp = next((e for e in db.list_experiments(team_id) if e["id"] == exp_id), None)
    if not exp:
        return False, "Experiment not found for your team."
    if exp.get("observed_value") is not None or exp.get("simulated"):
        return False, "This experiment already has a result — simulated runs can't be re-rolled."
    if exp.get("success_value") is None or exp.get("failure_value") is None:
        return False, "Simulated runs need numeric thresholds (as % values)."
    n = int(n or 0)
    lo = card_min_sample(exp["card_type"])
    if n < lo or n > content.SIM_MAX_SAMPLE:
        return False, f"Choose a sample between {lo} (this card's minimum) and {content.SIM_MAX_SAMPLE}."
    import random as _r
    p = _sim_true_rate(team_id, exp["assumption_id"])
    if int(exp.get("evidence_strength") or 0) < 5:
        p = min(0.95, p * 1.35)          # stated interest over-states real behaviour
    rng = _r.Random(f"sim:{team_id}:{exp_id}")
    hits = sum(1 for _ in range(n) if rng.random() < p)
    observed = round(100.0 * hits / n, 1)
    return record_experiment_result(
        team_id, exp_id, observed_value=observed, observed_n=n,
        result_text=f"SIMULATED: {hits} of {n} simulated customers responded ({observed}%).",
        learned="", decision="", outcome=None, _simulated=True)


# --------------------------------------------------------------------------- #
# Valuation
#   Potential value = Market Potential x Evidence Confidence x BM Coherence
#                     x Execution Factor              (what it COULD be worth)
#   Venture value   = Potential value x Evidence Coverage - Unresolved Risk
#   Each index runs 0.50–1.50 and is derived from dashboard scores (0–100).
#   Evidence coverage (0–1) discounts the opportunity by how much of the model
#   the team has actually BACKED WITH EVIDENCE — so an unproven idea is worth
#   little in week 1 and its value is EARNED as evidence comes in.
# --------------------------------------------------------------------------- #
def _index_from_score(score, default=0.90):
    """Map a 0–100 dashboard score onto a 0.50–1.50 index."""
    if score is None:
        return default
    return round(0.50 + (max(0.0, min(100.0, score)) / 100.0), 3)


# Evidence-coverage tuning.
COVERAGE_FLOOR = 0.0           # an unproven venture is worth NOTHING until work is done
COVERAGE_STRENGTH_TARGET = 40  # total evidence strength that counts as "well evidenced"
COVERAGE_IMPORTANCE_MIN = 3    # assumptions this important+ count toward coverage
COVERAGE_BUILD_TARGET = 8      # canvas versions + assumptions that count as "model built"


def evidence_coverage(team_id):
    """0–1 factor: how much of the venture is actually WORTH so far.

    Starts at exactly 0 for a brand-new team (a good idea with no work is worth
    nothing) and rises with the decisions they make and the evidence they gather:
      • model-building work — drafting canvases and naming assumptions (small)
      • tested important assumptions — reducing real uncertainty (large)
      • the strength of the evidence portfolio — behaviour beats opinion (large)
    """
    assums = db.list_assumptions(team_id)
    important = [a for a in assums if a["importance"] >= COVERAGE_IMPORTANCE_MIN]
    if important:
        tested = sum(1 for a in important if a["status"] in ("Supported", "Refuted"))
        tested_ratio = tested / len(important)
    else:
        tested_ratio = 0.0
    ev = evidence_summary(team_id)
    strength_factor = min(1.0, ev["total_strength"] / COVERAGE_STRENGTH_TARGET)
    # Model-development signal: building canvases and identifying assumptions is real
    # work that earns a little value even before anything is tested.
    build_units = len(db.list_canvases(team_id)) + len(assums)
    build_factor = min(1.0, build_units / COVERAGE_BUILD_TARGET)
    coverage = 0.5 * tested_ratio + 0.35 * strength_factor + 0.15 * build_factor
    return round(max(COVERAGE_FLOOR, min(1.0, coverage)), 3)


def compute_valuation(team_id):
    """Return a dict with the valuation and its components."""
    team = db.get_team(team_id)
    if not team:
        return None
    scores = db.latest_scores(team_id)

    market_potential = team["market_potential"] or 0
    evidence_conf = _index_from_score(scores.get("Evidence Strength"))
    bm_coherence = _index_from_score(scores.get("Business-Model Coherence"))
    execution = _index_from_score(scores.get("Team Execution"))
    unresolved_risk = team["unresolved_risk"] or 0

    potential = market_potential * evidence_conf * bm_coherence * execution
    coverage = evidence_coverage(team_id)
    value = potential * coverage - unresolved_risk
    return {
        "market_potential": market_potential,
        "evidence_confidence": evidence_conf,
        "bm_coherence": bm_coherence,
        "execution_factor": execution,
        "unresolved_risk": unresolved_risk,
        "evidence_coverage": coverage,
        "potential_valuation": round(potential, 0),
        "valuation": round(value, 0),
    }


# --------------------------------------------------------------------------- #
# Evidence-portfolio analytics
# --------------------------------------------------------------------------- #
def scored_evidence(team_id):
    """Evidence whose STRENGTH may influence scores, valuation and badges: counted
    evidence that isn't still waiting for review. A self-rated strong claim affects
    nothing until the instructor accepts it (it still counts toward 'log N items')."""
    return [e for e in db.list_counted_evidence(team_id)
            if e.get("review_status") not in ("Pending review", "Needs artifact")
            and e.get("origin") in db.REAL_ORIGINS]          # simulated items never score


def evidence_summary(team_id):
    # Only scored evidence: real-world, not withdrawn/duplicate/practice, not pending.
    ev = scored_evidence(team_id)
    total_strength = sum(e["strength"] for e in ev)
    total_credits = sum(e["credits_award"] for e in ev)
    behavioral = sum(1 for e in ev if e["strength"] >= 6)
    opinion = sum(1 for e in ev if e["strength"] <= 2)
    return {
        "count": len(ev),
        "total_strength": total_strength,
        "total_credits": round(total_credits, 1),
        "behavioral": behavioral,
        "opinion": opinion,
        "avg_strength": round(total_strength / len(ev), 1) if ev else 0,
    }


def assumption_risk_report(team_id):
    """Flag high-importance untested assumptions — the ones that can kill a venture."""
    assums = db.list_assumptions(team_id)
    exposed = [a for a in assums
               if a["importance"] >= 4 and a["status"] in ("Untested", "Ignored")]
    return {
        "total": len(assums),
        "untested": sum(1 for a in assums if a["status"] == "Untested"),
        "supported": sum(1 for a in assums if a["status"] == "Supported"),
        "refuted": sum(1 for a in assums if a["status"] == "Refuted"),
        "exposed": exposed,
    }


# --------------------------------------------------------------------------- #
# Productive failure — mini-pivots (available from round 1) and evidence-driven
# course-correction counts. Changing your mind early, cheaply, is rewarded.
# --------------------------------------------------------------------------- #
MINI_PIVOT_CREDIT = 3   # Evidence Credits for logging a course-correction (learning reward)


def log_mini_pivot(team_id, original, evidence, change, pivot_type=""):
    """Record a lightweight, self-approved course-correction and reward the learning.

    Unlike the formal Pivot Petition (a late-round committee process), a mini-pivot
    is available from the very first round so productive failure is normalised early,
    when the cost of being wrong is low."""
    rnd = db.current_round()
    db.add_pivot(team_id,
                 {"original_assum": original, "challenge_evid": evidence,
                  "proposed_change": change, "pivot_type": pivot_type},
                 kind="mini", status="Logged", round_no=rnd)
    # The learning reward needs the evidence that changed your mind, and is paid at
    # most once per round (so repeated or double-clicked logs don't farm credits).
    if not (evidence or "").strip():
        return 0
    paid = db.apply_once_tx(team_id, "learning", f"mini-pivot r{rnd}",
                            credits=MINI_PIVOT_CREDIT,
                            description="Mini-pivot logged — learning from evidence")
    return MINI_PIVOT_CREDIT if paid else 0


# --------------------------------------------------------------------------- #
# Effectuation mechanics — put Sarasvathy's principles into the game:
#   • affordable loss  — frame spend against the "loss you can afford" (the card)
#   • crazy quilt      — self-selected partners who pre-commit unlock a reward
#   • lemonade         — turn a market-event surprise into an opportunity
# --------------------------------------------------------------------------- #
PARTNER_CREDIT = 4      # a real pre-commitment is a strong effectual signal
LEMONADE_CREDIT = 2     # reframing a setback as opportunity earns learning


def affordable_loss_status(team):
    """The team's 'affordable loss' framing: the loss they set out able to absorb
    (the founder card's budget) vs. the capital they still hold."""
    card = db.get_founder_card(team["id"]) or {}
    cap = float(card.get("budget") or 0)
    remaining = float(team.get("capital") or 0)
    spent = max(0.0, cap - remaining)
    return {"cap": cap, "remaining": remaining, "spent": spent,
            "within": remaining >= 0}


def log_partner_commitment(team_id, name, commitment, evidence):
    """Record a self-selected partner who has pre-committed (crazy quilt) and reward
    the learning. Returns the Evidence-Credit reward."""
    rnd = db.current_round()
    db.add_partner(team_id, name, commitment, evidence, round_no=rnd)
    # Reward at most once per round, and only with something checkable as evidence.
    if not (evidence or "").strip():
        return 0
    paid = db.apply_once_tx(team_id, "learning", f"partner r{rnd}", credits=PARTNER_CREDIT,
                            description=f"Partner pre-commitment secured: {name}")
    return PARTNER_CREDIT if paid else 0


def exploit_event(team_id, event_id, text):
    """Log how a team turns a market event into an opportunity (lemonade). Rewards
    once per event. Returns the reward (0 if already rewarded)."""
    ev = db.get_event(event_id)
    already = bool(ev and (ev.get("exploit") or "").strip())
    db.set_event_exploit(event_id, text)
    if not already:
        db.adjust_resources(team_id, credits=LEMONADE_CREDIT, kind="learning",
                            description="Turned a market event into opportunity (lemonade)",
                            allow_negative=True)
        return LEMONADE_CREDIT
    return 0


def evidence_based_pivots(team_id):
    """How much the team has changed its mind based on evidence."""
    pivots = db.list_pivots(team_id)
    mini = sum(1 for p in pivots if (p.get("kind") or "formal") == "mini")
    approved = sum(1 for p in pivots
                   if (p.get("kind") or "formal") == "formal"
                   and p["status"] in ("Approved", "Conditional"))
    refuted = sum(1 for a in db.list_assumptions(team_id) if a["status"] == "Refuted")
    return {"mini": mini, "approved_formal": approved, "refuted": refuted,
            "total": mini + approved + refuted}


def sync_ai_logs(team_id):
    """Auto-verify AI logs whose linked test has resolved, so 'verification' is a real
    action the team already takes, not extra paperwork.

    A linked experiment/assumption that came back Supported verifies the AI's claim;
    Refuted rejects it. Only touches logs still 'Unverified'. Returns count changed."""
    exps = {e["id"]: e for e in db.list_experiments(team_id)}
    assums = {a["id"]: a for a in db.list_assumptions(team_id)}
    changed = 0
    for l in db.list_ai_logs(team_id):
        if l["status"] != "Unverified":
            continue
        outcome = None
        if l.get("experiment_id") and l["experiment_id"] in exps:
            outcome = exps[l["experiment_id"]]["outcome"]
        elif l.get("assumption_id") and l["assumption_id"] in assums:
            outcome = assums[l["assumption_id"]]["status"]
        if outcome == "Supported":
            db.update_ai_log(l["id"], status="Verified")
            changed += 1
        elif outcome == "Refuted":
            db.update_ai_log(l["id"], status="Rejected")
            changed += 1
    return changed


def ai_verification_rate(team_id):
    """Share of AI-assist logs the team actually EVALUATED (reached a decided status),
    rather than leaving as raw 'Unverified'. Rewards verification, not usage.

    Returns None when the team hasn't logged any AI use (so non-use isn't penalised)."""
    logs = db.list_ai_logs(team_id)
    if not logs:
        return None
    decided = sum(1 for l in logs if l["status"] in ("Verified", "Rejected", "Modified"))
    return decided / len(logs)


def ai_unverified_count(team_id):
    return sum(1 for l in db.list_ai_logs(team_id) if l["status"] == "Unverified")


# --------------------------------------------------------------------------- #
# Learning metrics — a per-round snapshot the team can watch trend over time.
# --------------------------------------------------------------------------- #
def learning_metrics(team_id):
    ev = evidence_summary(team_id)
    total_ev = ev["count"]
    assums = db.list_assumptions(team_id)
    important = [a for a in assums if a["importance"] >= COVERAGE_IMPORTANCE_MIN]
    tested = sum(1 for a in important if a["status"] in ("Supported", "Refuted"))
    piv = evidence_based_pivots(team_id)
    airate = ai_verification_rate(team_id)
    return {
        "behavioral": ev["behavioral"],
        "opinion": ev["opinion"],
        "evidence_items": total_ev,
        "behavioral_ratio": round(ev["behavioral"] / total_ev, 3) if total_ev else 0.0,
        "avg_strength": ev["avg_strength"],
        "test_coverage": round(tested / len(important), 3) if important else 0.0,
        "evidence_coverage": evidence_coverage(team_id),
        "pivots_evidence": piv["total"],
        "ai_verification": round(airate, 3) if airate is not None else None,
    }


def snapshot_metrics(team_id, rnd=None):
    rnd = db.current_round() if rnd is None else rnd
    db.save_metrics_snapshot(team_id, rnd, json.dumps(learning_metrics(team_id)))


def metrics_trend(team_id):
    """The team's learning metrics per round (stored history + a live point for the
    current round), oldest first."""
    out = []
    for h in db.list_metrics_history(team_id):
        try:
            m = json.loads(h["metrics"])
        except (ValueError, TypeError):
            m = {}
        m["round"] = h["round"]
        out.append(m)
    cur = db.current_round()
    if not any(o.get("round") == cur for o in out):
        m = learning_metrics(team_id)
        m["round"] = cur
        out.append(m)
    return sorted(out, key=lambda o: o["round"])


# --------------------------------------------------------------------------- #
# Engagement — team identity, badges/streaks/levels, and the narrative arc
# --------------------------------------------------------------------------- #
def team_identity(team):
    """Display name, colour, and mascot for a team (with sensible defaults)."""
    return {
        "display": (team.get("display_name") or team.get("name") or "Team"),
        "color": team.get("color") or content.DEFAULT_TEAM_COLOR,
        "mascot": team.get("mascot") or content.DEFAULT_TEAM_MASCOT,
    }


# --------------------------------------------------------------------------- #
# Rotating perspectives (the six roles as reflection lenses).
#   mode "random" (default) — the app randomly assigns each roster member a
#        perspective per round (stable per team+round, re-rolled each round).
#   mode "team" — the student team picks perspectives themselves.
# --------------------------------------------------------------------------- #
def perspective_mode(game_id=None):
    gid = game_id if game_id is not None else db.active_game_id()
    m = db.get_setting(f"perspective_mode:{gid}", "random")
    return m if m in ("random", "team") else "random"


def set_perspective_mode(game_id, mode):
    gid = game_id if game_id is not None else db.active_game_id()
    db.set_setting(f"perspective_mode:{gid}", "team" if mode == "team" else "random")


def assigned_perspective(team, member_name, round_no):
    """The randomly-assigned perspective for a named roster member in a round.
    Deterministic per (team, round) so it doesn't churn on reruns, but re-rolled each
    round. Returns a perspective dict, or None if the member isn't on a known roster."""
    names = team_member_names(team)
    if not names or member_name not in names:
        return None
    import random as _r
    order = list(range(len(content.PERSPECTIVES)))
    _r.Random(f"{team['id']}-{round_no}").shuffle(order)
    idx = names.index(member_name)
    return content.PERSPECTIVES[order[idx % len(order)]]


def perspective_coverage(team_id):
    """Which perspectives a team has used across all journal entries, and how often —
    for the instructor coverage readout."""
    counts = {p["name"]: 0 for p in content.PERSPECTIVES}
    for r in db.list_reflections(team_id):
        name = (r.get("perspective") or "").strip()
        if name in counts:
            counts[name] += 1
    covered = sum(1 for v in counts.values() if v)
    return {"counts": counts, "covered": covered, "total": len(content.PERSPECTIVES)}


def perspectives_used_this_round(team_id, round_no):
    used = set()
    for r in db.list_reflections(team_id):
        if r["round"] == round_no and (r.get("perspective") or "").strip():
            used.add(r["perspective"])
    return used


def team_member_names(team):
    """The roster member names for a team (from an imported class list), if any."""
    import json as _json
    raw = team.get("roster") if isinstance(team, dict) else None
    if not raw:
        return []
    try:
        roster = raw if isinstance(raw, list) else _json.loads(raw)
    except Exception:   # noqa: BLE001
        return []
    names = []
    for m in roster or []:
        nm = (m.get("name") or "").strip() if isinstance(m, dict) else str(m).strip()
        if nm:
            names.append(nm)
    return names


# --------------------------------------------------------------------------- #
# Venture name evaluation — a deterministic creativity / brand-fit score, with an
# optional richer AI critique when a key is configured. Always-on and free.
# --------------------------------------------------------------------------- #
_GENERIC_NAME_WORDS = {"app", "solutions", "technologies", "tech", "systems", "global",
                       "inc", "llc", "co", "company", "the", "group", "services",
                       "platform", "digital", "online", "smart", "best", "pro", "plus",
                       "hub", "world", "world", "ventures", "labs", "software"}


def evaluate_venture_name(name, team_id=None, use_ai=True):
    """Score a venture name on creativity, brand strength, and fit with the customer /
    venture. Returns a dict of 0–5 subscores, an overall, notes, and optional AI text."""
    raw = (name or "").strip()
    words = [w for w in re.split(r"[\s\-_]+", raw) if w]
    lower = raw.lower()
    letters = re.sub(r"[^a-z]", "", lower)

    # --- Creativity: distinctive, coined, memorable (not generic filler) -------
    creativity = 2.0
    if raw:
        distinct = [w for w in words if w.lower() not in _GENERIC_NAME_WORDS]
        generic = [w for w in words if w.lower() in _GENERIC_NAME_WORDS]
        if len(words) == 1 and 4 <= len(letters) <= 12:
            creativity += 1.2        # a single coined word tends to brand well
        if any(w.lower() not in _ENGLISH_HINT for w in words) and letters:
            creativity += 0.6        # looks invented / not a dictionary phrase
        if _has_sound_play(lower):
            creativity += 0.8        # alliteration / internal rhyme
        creativity -= 0.9 * len(generic)
        if not distinct:
            creativity -= 1.0
    creativity = max(0.0, min(5.0, creativity))

    # --- Brand value: length, pronounceability, cleanliness --------------------
    brand = 3.0
    if raw:
        if 3 <= len(letters) <= 14:
            brand += 0.8
        if len(words) <= 2:
            brand += 0.6
        if len(letters) > 18 or len(words) >= 4:
            brand -= 1.2
        if re.search(r"\d", raw):
            brand -= 0.6              # numbers/hyphens hurt recall
        if _vowel_ratio(letters) < 0.25 or _vowel_ratio(letters) > 0.7:
            brand -= 0.6             # hard to pronounce
        if lower in _GENERIC_NAME_WORDS:
            brand -= 1.5
    brand = max(0.0, min(5.0, brand))

    # --- Fit: does the name echo the venture / territory / customer? -----------
    fit = 2.5
    notes = []
    if team_id is not None and raw:
        team = db.get_team(team_id)
        context_terms = set()
        for src in (team.get("opportunity") or "",):
            context_terms |= {w.lower() for w in re.split(r"[^a-zA-Z]+", src) if len(w) > 3}
        # venture description / candidate ventures add context
        for v in db.get_ventures(team_id):
            for w in re.split(r"[^a-zA-Z]+", (v.get("name") or "")):
                if len(w) > 3:
                    context_terms.add(w.lower())
        hit = any(w.lower() in context_terms for w in words) if context_terms else False
        if hit:
            fit += 1.5
            notes.append("Echoes your territory/venture — helps customers 'get it' fast.")
        elif context_terms:
            fit += 0.3
            notes.append("Abstract vs. your territory — fine if you'll build the meaning, but it "
                         "won't explain itself.")
    fit = max(0.0, min(5.0, fit))

    if not raw:
        return {"name": raw, "creativity": 0, "brand": 0, "fit": 0, "overall": 0,
                "notes": ["Enter a name to score it."], "ai": None}

    overall = round((creativity + brand + fit) / 3, 1)
    if creativity >= 3.5:
        notes.append("Distinctive and memorable.")
    if brand < 2.5:
        notes.append("Consider something shorter and easier to say aloud.")
    if len(words) >= 4:
        notes.append("Long names are hard to recall — try to get it to one or two words.")

    ai_text = None
    if use_ai and ai_available():
        sys = ("You are a brand strategist. In 2–3 sentences, critique this startup name for "
               "memorability, brand strength, and how well it fits the customer/venture. Be "
               "specific and honest; suggest one improvement. No lists, under 60 words.")
        ctx = f"Venture name: “{raw}”."
        if team_id is not None:
            t = db.get_team(team_id)
            ctx += f" Opportunity territory: {t.get('opportunity','')}."
        ai_text = ai_comment(ctx, system=sys)

    return {"name": raw, "creativity": round(creativity, 1), "brand": round(brand, 1),
            "fit": round(fit, 1), "overall": overall, "notes": notes, "ai": ai_text}


# tiny helpers for the name scorer (kept local & dependency-free)
_ENGLISH_HINT = {"food", "waste", "care", "home", "meal", "green", "health", "learn",
                 "study", "market", "shop", "ride", "pet", "farm", "clean", "water"}


def _has_sound_play(s):
    toks = [t for t in re.split(r"[\s\-_]+", s) if t]
    if len(toks) >= 2 and len({t[0] for t in toks}) == 1:
        return True                      # alliteration
    return bool(re.search(r"(.)\1", s))  # doubled letter / playful


def _vowel_ratio(letters):
    if not letters:
        return 0.5
    return sum(c in "aeiou" for c in letters) / len(letters)


def commit_streak(team_id):
    """Consecutive most-recent rounds the team committed (an on-time streak)."""
    cur = db.current_round()
    streak = 0
    for r in range(cur, 0, -1):
        c = db.get_commitment(team_id, r)
        if c and c["committed"]:
            streak += 1
        else:
            break
    return streak


def founder_level(team_id):
    """A team 'founder level' that grows with skill (training + learning by doing).
    Returns (level, total_effective_skill)."""
    skills, boosts = db.get_team_skills(team_id), hire_boost(team_id)   # read once
    total = sum(effective_skill(team_id, k, skills, boosts)
                for k in content.FOUNDER_SKILL_KEYS)
    return 1 + int(total // 6), total


def team_badges(team_id):
    """Set of badge codes the team has EARNED, computed from current state."""
    codes = set()
    ev = scored_evidence(team_id)
    es = evidence_summary(team_id)
    if db.list_counted_evidence(team_id):
        codes.add("first_evidence")
    # A paying-customer badge needs an ACCEPTED (or legacy) top-of-ladder item —
    # a self-rated claim still awaiting review doesn't earn it.
    if any((e["strength"] or 0) >= 9 and (e.get("review_status") is None
                                          or evidence_is_qualified(e)) for e in ev):
        codes.add("paying_customer")
    if es["count"] >= 4 and es["behavioral"] / es["count"] >= 0.5:
        codes.add("behavior_beats_opinion")
    piv = evidence_based_pivots(team_id)
    if piv["refuted"] or any(a["status"] == "Refuted" for a in db.list_assumptions(team_id)):
        codes.add("killed_assumption")
    cal = calibration_summary(team_id)
    if cal["n"] >= 2 and cal["overconfidence_gap"] is not None \
            and abs(cal["overconfidence_gap"]) <= 10:
        codes.add("well_calibrated")
    ctypes = {c["ctype"] for c in db.list_canvases(team_id)}
    if {"customer_profile", "vpc", "bmc"} <= ctypes:
        codes.add("model_builder")
    if piv["mini"]:
        codes.add("course_corrector")
    if any(l["status"] == "Verified" for l in db.list_ai_logs(team_id)):
        codes.add("ai_auditor")
    if commit_streak(team_id) >= 3:
        codes.add("on_a_roll")
    if evidence_coverage(team_id) >= 0.6:
        codes.add("evidence_machine")
    return codes


def sync_badges(team_id):
    """Award any newly-earned badges; return the set earned THIS check (for a toast)."""
    earned = db.get_earned_badges(team_id)
    current = team_badges(team_id)
    new = current - earned
    for c in new:
        db.award_badge(team_id, c)
    return new


def badge_progress(team_id):
    """All badges with earned/locked state, for the trophy case."""
    earned = team_badges(team_id)
    out = []
    for code, name, emoji, desc in content.BADGES:
        out.append({"code": code, "name": name, "emoji": emoji, "desc": desc,
                    "earned": code in earned})
    return out


# ---- Narrative arc + investor persona -------------------------------------- #
def story_phase(rnd=None):
    rnd = db.current_round() if rnd is None else rnd
    return content.narrative_phase(rnd, total_rounds())


def investor_line(team_id):
    """Vera Sloan's in-character nudge, chosen by how the team is actually doing."""
    es = evidence_summary(team_id)
    risk = assumption_risk_report(team_id)
    piv = evidence_based_pivots(team_id)
    cov = evidence_coverage(team_id)
    lines = content.INVESTOR_LINES
    if cov >= 0.6:
        return lines["pitch_ready"]
    if risk["exposed"]:
        return lines["risky_untested"]
    if es["count"] == 0:
        return lines["no_evidence"]
    if es["count"] >= 3 and es["opinion"] > es["behavioral"]:
        return lines["opinion_heavy"]
    if piv["total"]:
        return lines["pivoted"]
    if es["behavioral"] >= 2:
        return lines["good_evidence"]
    return lines["no_evidence"]


def story_event_text(category, exposes):
    """Wrap a market event in the narrative voice while still naming the assumption."""
    intro = content.EVENT_STORY_INTRO.get(category, "A twist in the story:")
    tail = f" It puts pressure on your assumption: “{exposes}.”" if exposes else ""
    return intro, tail


# ---- Cohort leaderboard ---------------------------------------------------- #
LEADERBOARD_METRICS = {
    "round_score": "Round score",
    "valuation": "Venture valuation",
    "coverage": "Evidence coverage",
}


def leaderboard(game_id=None, metric="round_score"):
    """Ranked standings for a game's teams by the chosen metric (highest first)."""
    gid = game_id if game_id is not None else db.active_game_id()
    rnd = db.current_round()
    rows = []
    for t in db.list_teams(gid):
        rs = round_score(t["id"], rnd)
        val = compute_valuation(t["id"])
        rows.append({
            "team": t, "round_score": rs["score"], "valuation": val["valuation"],
            "coverage": val["evidence_coverage"], "badges": len(team_badges(t["id"])),
        })
    key = metric if metric in ("round_score", "valuation", "coverage") else "round_score"
    rows.sort(key=lambda r: r[key], reverse=True)
    for i, r in enumerate(rows):
        r["rank"] = i + 1
    return rows


# ---- Demo Day / Evidence Exchange ------------------------------------------ #
DEMO_VOTES_PER_TEAM = 3


def demo_is_open(game_id=None):
    gid = game_id if game_id is not None else db.active_game_id()
    return db.get_setting(f"demo_open:{gid}", "0") == "1"


def set_demo_open(game_id, on):
    db.set_setting(f"demo_open:{game_id}", "1" if on else "0")


def strongest_evidence(team_id):
    ev = scored_evidence(team_id)
    return max(ev, key=lambda e: e["strength"]) if ev else None


# --------------------------------------------------------------------------- #
# Pitch Canvas (Demo Day) — auto-fill blocks from the team's own accumulated work
# and score how complete the pitch is.
# --------------------------------------------------------------------------- #
def _canvas_block_text(team_id, ctype, block_key, limit=3):
    """Join the first few non-empty items of a canvas block into a readable string."""
    c = db.latest_canvas(team_id, ctype)
    if not c:
        return ""
    val = (c.get("data") or {}).get(block_key)
    if isinstance(val, (list, tuple)):
        items = [str(v).strip() for v in val if str(v).strip()]
        return "; ".join(items[:limit])
    return str(val).strip() if val else ""


def pitch_canvas_autofill(team_id):
    """Suggested Pitch Canvas content drawn from the team's real work. Only returns
    blocks it can populate; empty strings for the rest."""
    team = db.get_team(team_id)
    vn = db.get_venture_name(team_id).get("name") or team.get("name") or "our venture"
    territory = team.get("opportunity") or "this market"
    out = {}
    out["simple_statement"] = f"{vn} helps people in {territory} by turning a real, evidence-backed problem into a working solution."
    pains = _canvas_block_text(team_id, "customer_profile", "pains")
    if pains:
        out["pain_gain"] = f"The customer's biggest pains: {pains}. Relieving them lets the customer get their key job done with less cost and risk."
    prod = _canvas_block_text(team_id, "vpc", "products_services") or _canvas_block_text(team_id, "vpc", "pain_relievers")
    if prod:
        out["product"] = f"Our offer: {prod}."
    vp = _canvas_block_text(team_id, "bmc", "value_propositions")
    if vp:
        out["unique"] = f"What makes us different: {vp}."
    se = strongest_evidence(team_id)
    if se:
        out["traction"] = (f"Strongest evidence so far: {se['description']} "
                           f"({se.get('evidence_type','')}, strength {se['strength']}/10).")
    rev = _canvas_block_text(team_id, "bmc", "revenue_streams")
    if rev:
        out["business_model"] = f"How we get paid: {rev}."
    val = compute_valuation(team_id)
    out["investment"] = (f"We're raising to reach our next milestone. Current evidence-based "
                         f"valuation signal: ${val['valuation']:,.0f} at {val['evidence_coverage']*100:.0f}% evidence coverage.")
    members = team_member_names(team)
    card = db.get_founder_card(team_id) or {}
    if members or card:
        who = (", ".join(members) + ". ") if members else ""
        out["team"] = f"{who}{card.get('skills','Our founding team')}."
    return out


PITCH_CLAIM_BLOCKS = ["pain_gain", "product", "unique", "traction", "business_model"]


def pitch_citation_report(team_id):
    """How well the pitch's claim blocks are backed by the team's evidence ledger.
    None if the team has no pitch yet. A cited item counts if it is still counted
    evidence (not withdrawn/duplicate/practice); traction additionally needs an
    ACCEPTED behavioral item (strength 6+)."""
    canvas = db.get_pitch_canvas(team_id)
    if not canvas:
        return None
    cites = canvas.get("_cites") or {}
    counted = {e["id"]: e for e in db.list_counted_evidence(team_id)}
    filled = [k for k in PITCH_CLAIM_BLOCKS if (canvas.get(k) or "").strip()]
    cited = [k for k in filled if any(int(i) in counted for i in (cites.get(k) or []))]
    tr_ids = [int(i) for i in (cites.get("traction") or []) if int(i) in counted]
    tr_ok = any((counted[i]["strength"] or 0) >= 6 and counted[i].get("origin") in db.REAL_ORIGINS
                and (counted[i].get("review_status") is None or evidence_is_qualified(counted[i]))
                for i in tr_ids)
    return {"filled_claim_blocks": filled, "cited_blocks": cited,
            "uncited": [k for k in filled if k not in cited],
            "cited_share": (len(cited) / len(filled)) if filled else 0.0,
            "traction_filled": "traction" in filled, "traction_qualified": tr_ok}


def pitch_canvas_score(canvas):
    """How complete the Pitch Canvas is, overall and on the core blocks."""
    canvas = canvas or {}
    def filled(k):
        return bool((canvas.get(k) or "").strip())
    total = len(content.PITCH_CANVAS_BLOCKS)
    done = sum(1 for k, *_ in content.PITCH_CANVAS_BLOCKS if filled(k))
    core_done = sum(1 for k in content.PITCH_CORE_BLOCKS if filled(k))
    core_total = len(content.PITCH_CORE_BLOCKS)
    missing_core = [content.PITCH_CANVAS_BY_KEY[k][0] for k in content.PITCH_CORE_BLOCKS
                    if not filled(k)]
    pct = done / total if total else 0
    return {"done": done, "total": total, "core_done": core_done, "core_total": core_total,
            "missing_core": missing_core, "pct": pct,
            "ready": core_done == core_total}


# --------------------------------------------------------------------------- #
# The Mom Test — coach a customer-interview question toward real past behavior.
# --------------------------------------------------------------------------- #
def mom_test_check(question):
    """Flag weak interview-question patterns and reward behavior-grounded ones.
    Returns issues, positive signals, a 0–100 score, and a verdict."""
    q = (question or "").lower().strip()
    if not q:
        return {"issues": [], "good": [], "score": None, "verdict": ""}
    issues = []
    for pat, why, better in content.MOM_TEST_BAD_PATTERNS:
        if pat in q:
            issues.append({"pattern": pat, "why": why, "better": better})
    good = [s for s in content.MOM_TEST_GOOD_SIGNALS if s in q]
    score = 60
    score -= 22 * len(issues)
    score += 15 * min(len(good), 2)
    score = max(0, min(100, score))
    if issues and not good:
        verdict = "Rewrite — this asks for opinions or hypotheticals."
    elif issues:
        verdict = "Mixed — it touches real behavior but still leans on a hypothetical."
    elif good:
        verdict = "Strong — it digs into what actually happened."
    else:
        verdict = "Okay — try to anchor it to a specific past event."
    return {"issues": issues, "good": good, "score": score, "verdict": verdict}


def demo_config(game_id=None):
    """Director-configured Demo Day investing rules: how much each team invests and
    the minimum number of pitches they must spread it across."""
    gid = game_id if game_id is not None else db.active_game_id()
    n_teams = len(db.list_teams(gid))
    fund = int(db.get_setting(f"demo_fund:{gid}", "1000") or 1000)
    # Default minimum spread = half of the OTHER teams (rounded up), at least 1.
    default_min = max(1, (n_teams - 1 + 1) // 2)
    min_teams = int(db.get_setting(f"demo_min_teams:{gid}", str(default_min)) or default_min)
    min_teams = max(1, min(min_teams, max(1, n_teams - 1)))
    return {"fund": fund, "min_teams": min_teams, "teams": n_teams}


def set_demo_config(game_id, fund=None, min_teams=None):
    gid = game_id if game_id is not None else db.active_game_id()
    if fund is not None:
        db.set_setting(f"demo_fund:{gid}", str(int(fund)))
    if min_teams is not None:
        db.set_setting(f"demo_min_teams:{gid}", str(int(min_teams)))


def demo_investment_state(game_id, voter_team_id):
    """A voter's current allocation vs. the rules — used to validate before locking."""
    gid = game_id if game_id is not None else db.active_game_id()
    cfg = demo_config(gid)
    inv = db.investments_by_voter(gid, voter_team_id)
    spent = sum(v for v in inv.values() if v > 0)
    backed = sum(1 for v in inv.values() if v > 0)
    remaining = cfg["fund"] - spent
    ok = (spent <= cfg["fund"]) and (backed >= cfg["min_teams"]) and spent > 0
    return {"fund": cfg["fund"], "min_teams": cfg["min_teams"], "spent": spent,
            "remaining": remaining, "backed": backed, "invested": inv, "ok": ok,
            "over_budget": spent > cfg["fund"]}


def demo_results(game_id=None):
    """Investment tally (dollars raised) joined to teams, ranked. Falls back to raw
    vote counts if no dollar investments have been recorded yet."""
    gid = game_id if game_id is not None else db.active_game_id()
    dollars = db.investment_tally(gid)
    counts = db.vote_tally(gid)
    total = sum(dollars.values())
    rows = []
    for t in db.list_teams(gid):
        d = dollars.get(t["id"], 0)
        rows.append({"team": t, "raised": d, "votes": counts.get(t["id"], 0),
                     "backers": 0})
    # backers = number of distinct teams investing in each
    for t in rows:
        inv_rows = 0
        for other in db.list_teams(gid):
            if other["id"] == t["team"]["id"]:
                continue
            if db.investments_by_voter(gid, other["id"]).get(t["team"]["id"], 0) > 0:
                inv_rows += 1
        t["backers"] = inv_rows
    rows.sort(key=lambda r: (r["raised"], r["votes"]), reverse=True)
    for i, r in enumerate(rows):
        r["rank"] = i + 1
    return {"rows": rows, "total_raised": total}


# ---- Spaced retrieval ------------------------------------------------------ #
def spaced_review_concepts(rnd, n=2):
    """1–2 concepts from EARLIER rounds (with a quiz) to re-test for retrieval practice."""
    if rnd <= 1:
        return []
    pool = []
    for r in range(1, rnd):
        for c in round_concepts(r):
            if content.CONCEPT_QUIZ.get(c) and c not in pool:
                pool.append(c)
    if not pool:
        return []
    picks = []
    for i in range(min(n, len(pool))):
        picks.append(pool[(rnd * 7 + i * 3) % len(pool)])
    return list(dict.fromkeys(picks))


# ---- Instructor misconception radar ---------------------------------------- #
def misconception_report(game_id=None):
    """Which concepts teams get WRONG most (from stored true/false), plus how many
    important assumptions remain untested across the cohort."""
    gid = game_id if game_id is not None else db.active_game_id()
    teams = db.list_teams(gid)
    stats = {}
    for t in teams:
        for r in range(1, total_rounds() + 1):
            answers = db.get_round_answers(t["id"], r)
            for c, raw in answers.items():
                if not content.CONCEPT_QUIZ.get(c):
                    continue
                parsed = _parse_concept_response(raw)
                first = db.get_first_quizzes(t["id"]).get((r, c))
                quiz = first if first is not None else parsed["quiz"]
                if quiz is None:
                    continue
                s = stats.setdefault(c, {"answered": 0, "wrong": 0})
                s["answered"] += 1
                if not concept_quiz_correct(c, quiz):    # FIRST attempt
                    s["wrong"] += 1
    concepts = [{"concept": c, "answered": s["answered"], "wrong": s["wrong"],
                 "wrong_rate": (s["wrong"] / s["answered"] if s["answered"] else 0)}
                for c, s in stats.items()]
    concepts.sort(key=lambda x: (x["wrong_rate"], x["wrong"]), reverse=True)
    total_imp = untested = 0
    exposed_by_concept = {}
    for t in teams:
        for a in db.list_assumptions(t["id"]):
            if a["importance"] >= COVERAGE_IMPORTANCE_MIN:
                total_imp += 1
                if a["status"] in ("Untested", "Ignored"):
                    untested += 1
    return {"concepts": concepts, "teams": len(teams),
            "total_important": total_imp, "untested_important": untested}


# --------------------------------------------------------------------------- #
# Optional AI comment (bring-your-own-key) — deterministic feedback is always on;
# this ADDS a richer LLM comment only when an instructor supplies a key. It uses
# the standard library (no extra dependency) and degrades to None on any problem.
# --------------------------------------------------------------------------- #
AI_PROVIDERS = {
    "groq": {"label": "Groq — Llama 3.1 (fast, free tier)", "kind": "openai",
             "base": "https://api.groq.com/openai/v1", "model": "llama-3.1-8b-instant",
             "keys_url": "https://console.groq.com/keys"},
    "gemini": {"label": "Google Gemini (free tier)", "kind": "gemini",
               "base": "https://generativelanguage.googleapis.com/v1beta",
               # "-latest" alias tracks Google's current Flash model automatically, so
               # the default never goes stale when a version is retired.
               "model": "gemini-flash-latest", "keys_url": "https://aistudio.google.com/apikey"},
    "openai": {"label": "OpenAI-compatible (custom base URL)", "kind": "openai",
               "base": "https://api.openai.com/v1", "model": "gpt-4o-mini",
               "keys_url": "https://platform.openai.com/api-keys"},
}


def get_ai_config():
    prov = db.get_setting("ai_provider", "groq")
    if prov not in AI_PROVIDERS:
        prov = "groq"
    p = AI_PROVIDERS[prov]
    return {
        "provider": prov,
        "enabled": db.get_setting("ai_enabled", "0") == "1",
        "key": db.get_setting("ai_key", "") or "",
        "model": db.get_setting("ai_model", "") or p["model"],
        "base": db.get_setting("ai_base", "") or p["base"],
        "kind": p["kind"],
    }


def set_ai_config(provider=None, enabled=None, key=None, model=None, base=None):
    if provider is not None:
        db.set_setting("ai_provider", provider)
    if enabled is not None:
        db.set_setting("ai_enabled", "1" if enabled else "0")
    if key is not None:
        db.set_setting("ai_key", key)
    if model is not None:
        db.set_setting("ai_model", model)
    if base is not None:
        db.set_setting("ai_base", base)


def ai_available():
    cfg = get_ai_config()
    return bool(cfg["enabled"] and cfg["key"])


def _http_json(url, payload, headers, timeout=25):
    import urllib.request
    import urllib.error
    import json as _json
    data = _json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return _json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", "replace")[:300]
        except Exception:
            pass
        raise RuntimeError(f"HTTP {e.code} — {body or e.reason}")
    except urllib.error.URLError as e:
        raise RuntimeError(f"Network error — {getattr(e, 'reason', e)}")


def ai_comment(prompt, system=None, cfg=None, timeout=25, return_error=False):
    """Return an LLM comment, or None if AI isn't configured or anything fails.

    Deterministic feedback never depends on this — it's purely additive. When
    return_error=True, returns (text_or_None, error_message_or_None)."""
    cfg = cfg or get_ai_config()

    def _out(text, err):
        return (text, err) if return_error else text

    if not (cfg["enabled"] and cfg["key"]):
        return _out(None, "AI is off or no API key is set.")
    try:
        if cfg["kind"] == "gemini":
            url = f"{cfg['base'].rstrip('/')}/models/{cfg['model']}:generateContent"
            sys_txt = (system + "\n\n") if system else ""
            body = {"contents": [{"parts": [{"text": sys_txt + prompt}]}],
                    # Gemini 2.5 spends part of the output budget on hidden "thinking",
                    # so give ample room to avoid truncating the visible note.
                    "generationConfig": {"maxOutputTokens": 2048, "temperature": 0.6}}
            headers = {"Content-Type": "application/json", "x-goog-api-key": cfg["key"]}
            out = _http_json(url, body, headers, timeout)
            cands = out.get("candidates") or []
            if not cands:
                return _out(None, f"Model returned no text ({str(out)[:150]}).")
            parts = cands[0].get("content", {}).get("parts", [])
            text = "".join(p.get("text", "") for p in parts).strip()
            if not text and cands[0].get("finishReason") == "MAX_TOKENS":
                return _out(None, "Response was cut off (raise the model's token limit).")
            return _out(text or None, None if text else "Empty response from model.")
        # OpenAI-compatible (Groq / OpenAI / others)
        url = f"{cfg['base'].rstrip('/')}/chat/completions"
        msgs = ([{"role": "system", "content": system}] if system else []) \
            + [{"role": "user", "content": prompt}]
        body = {"model": cfg["model"], "messages": msgs,
                "max_tokens": 500, "temperature": 0.6}
        headers = {"Content-Type": "application/json",
                   "Authorization": f"Bearer {cfg['key']}"}
        out = _http_json(url, body, headers, timeout)
        return _out(out["choices"][0]["message"]["content"].strip(), None)
    except Exception as e:   # noqa: BLE001 — any failure degrades gracefully
        return _out(None, str(e))


def ai_test_key(cfg=None):
    """Quick round-trip to validate the key. Returns (ok, message) with the real error."""
    text, err = ai_comment("Reply with the single word: OK", cfg=cfg, timeout=20,
                           return_error=True)
    if text:
        return True, f"Working ✓ (model replied: “{text[:40]}”)"
    return False, err or "No response — check the key, model, and provider."


def ai_round_comment(team_id, round_no=None):
    """A short, in-character coaching comment grounded in the team's real state.
    Returns None if AI isn't configured."""
    if not ai_available():
        return None
    team = db.get_team(team_id)
    rnd = round_no or db.current_round()
    es = evidence_summary(team_id)
    risk = assumption_risk_report(team_id)
    val = compute_valuation(team_id)
    _pi, _pn, _pe, _pt = content.narrative_phase(rnd, total_rounds())
    facts = (f"Round {rnd} ({_pn} phase). Evidence items: {es['count']} "
             f"({es['behavioral']} behavioral, {es['opinion']} opinion, "
             f"avg strength {es['avg_strength']}/10). "
             f"Important untested assumptions: {len(risk['exposed'])}. "
             f"Evidence coverage: {val['evidence_coverage']*100:.0f}%. "
             f"Territory: {team['opportunity']}.")
    system = (f"You are {content.INVESTOR['name']}, {content.INVESTOR['title']} — sharp, warm, "
              "allergic to hype. Give a startup team 2–3 sentences of specific, honest coaching "
              "for this round. Reward evidence and behavior over opinion; name the single most "
              "useful next move. No lists, no preamble, under 70 words.")
    return ai_comment(facts, system=system)


def shuffled_assignments(n, pool, avoid=(), rng=None):
    """n picks from `pool` in RANDOM order, so team 1 doesn't always get the first
    territory or founder card. No repeats until the whole pool has been used; items in
    `avoid` (e.g. territories other teams in the same section already have) go last.
    Each further pass through the pool is reshuffled."""
    rng = rng or random.SystemRandom()
    pool = list(pool)
    if not pool or n <= 0:
        return []
    avoid = list(avoid)          # list, not set: founder cards are dicts
    fresh = [p for p in pool if p not in avoid]
    taken = [p for p in pool if p in avoid]
    rng.shuffle(fresh)
    rng.shuffle(taken)
    out = fresh + taken
    while len(out) < n:
        nxt = pool[:]
        rng.shuffle(nxt)
        out += nxt
    return out[:n]


def random_territory(rng=None):
    return (rng or random.SystemRandom()).choice(content.OPPORTUNITY_TERRITORIES)


def _game_territories(game_id="__active__"):
    """Territories already held by teams in one game (default: the active game)."""
    return {t.get("opportunity") for t in db.list_teams(game_id) if t.get("opportunity")}


def quick_setup_teams(n_teams, difficulty, opportunity_mode="distinct",
                      opportunity_choice=None, founder_mode="balanced",
                      name_prefix="Team", clear_existing=False):
    """Create a balanced cohort of teams in one step.

    Every team receives IDENTICAL starting resources and market potential (from the
    chosen difficulty preset), which is what equalizes their odds of success. Only
    flavor differs by option:
      opportunity_mode : "same"     -> all teams get opportunity_choice
                         "distinct" -> rotate distinct territories (still balanced)
      founder_mode     : "balanced" -> everyone gets the neutral balanced card
                         "varied"   -> rotate founder archetypes, but resources are
                                       still forced equal so no one is advantaged

    Returns a list of {name, code, territory} for the teams created.
    """
    preset = content.DIFFICULTY_LEVELS.get(difficulty, content.DIFFICULTY_LEVELS["Standard"])
    if clear_existing:
        for t in db.list_teams():
            db.delete_team(t["id"])
    db.set_setting("difficulty", difficulty)

    territories = content.OPPORTUNITY_TERRITORIES
    if opportunity_mode == "same" and not opportunity_choice:
        opportunity_choice = random_territory()
    n_teams = int(n_teams)
    # Random, not by position: no repeats in a section until every territory is used,
    # and territories existing teams already have are used last.
    terr_order = shuffled_assignments(n_teams, territories,
                                      avoid=() if clear_existing else _game_territories())
    card_order = shuffled_assignments(n_teams, content.FOUNDER_CARDS)

    created = []
    for i in range(n_teams):
        territory = (opportunity_choice if opportunity_mode == "same" else terr_order[i])
        if founder_mode == "varied":
            base_card = dict(card_order[i])
        else:
            base_card = dict(content.BALANCED_FOUNDER_CARD)
        # Force equal resources regardless of the card's own defaults => fair start.
        base_card["budget"] = preset["capital"]
        base_card["hours"] = preset["hours"]

        name = f"{name_prefix} {i + 1}"
        code = db.create_team(
            name, territory, base_card,
            capital=preset["capital"], evidence_credits=preset["credits"],
            founder_hours=preset["hours"], market_potential=preset["market_potential"],
            hours_per_round=preset["hours"],   # recommended weekly hours
        )
        # seed a default business-dev budget (effort starts near the green line)
        new_team = db.get_team_by_code(code)
        b = default_build(db.get_team(new_team["id"]))
        db.update_team(new_team["id"], build_budget=b, founder_hours=b)
        send_welcome(new_team["id"])   # Round-1 welcome + subtle hints in the Inbox
        created.append({"name": name, "code": code, "territory": territory})
    return created


# --------------------------------------------------------------------------- #
# Roster import — build games and teams from a class contact list (xlsx/csv).
#   A row is a student. Columns (case-insensitive, flexible):
#     Class, Section  -> which GAME the team belongs to
#     Team            -> which team within that game
#     FirstName, LastName, PrimaryEmail (or Email) -> the member
# --------------------------------------------------------------------------- #
_ROSTER_ALIASES = {
    "class": "class", "section": "section", "team": "team",
    "firstname": "first", "first name": "first", "first": "first",
    "lastname": "last", "last name": "last", "last": "last",
    "primaryemail": "email", "email": "email", "e-mail": "email",
}


def read_table(file_bytes, filename):
    """Return (headers, rows-as-dicts) from an .xlsx or .csv upload."""
    name = (filename or "").lower()
    if name.endswith(".csv") or name.endswith(".txt"):
        import csv
        import io
        text = file_bytes.decode("utf-8-sig", errors="replace")
        reader = csv.reader(io.StringIO(text))
        rows = [r for r in reader if any((c or "").strip() for c in r)]
        if not rows:
            return [], []
        headers = [str(h or "").strip() for h in rows[0]]
        data = [dict(zip(headers, r)) for r in rows[1:]]
        return headers, data
    # xlsx
    import io
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(file_bytes), data_only=True, read_only=True)
    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        return [], []
    headers = [str(h).strip() if h is not None else "" for h in rows[0]]
    data = []
    for r in rows[1:]:
        if not any(c is not None and str(c).strip() for c in r):
            continue
        data.append({headers[i]: r[i] for i in range(min(len(headers), len(r)))})
    return headers, data


def _norm_row(row):
    """Map a raw row's columns onto normalized keys via the aliases."""
    out = {}
    for k, v in row.items():
        key = _ROSTER_ALIASES.get(str(k).strip().lower())
        if key:
            out[key] = v
    return out


def parse_roster(headers, rows):
    """Group rows into games (Class + Section) → teams (Team #) → members.

    Returns a list of {"game": name, "teams": [{"label", "members":[{name,email}]}]}
    and a list of warnings."""
    warnings = []
    games = {}      # game_name -> {team_label -> [members]}
    order = []      # preserve game order
    last_cls = last_sec = ""
    for raw in rows:
        r = _norm_row(raw)
        cls = _cell_text(r.get("class"))
        section = _cell_text(r.get("section"))
        team = _cell_text(r.get("team"))
        first = _cell_text(r.get("first"))
        last = _cell_text(r.get("last"))
        email = _cell_text(r.get("email"))
        name = (first + " " + last).strip() or email
        if not name and not team:
            continue                     # an empty template row (formulas only) — ignore
        # The Example_Template carries Class/Section down from row 2 with formulas; if a
        # file was saved without calculated values, carry them down here the same way.
        cls = cls or last_cls
        section = section or last_sec
        last_cls, last_sec = cls, section
        if not (cls or section) or not team:
            warnings.append(f"Skipped a row missing Class/Section or Team: {name or raw}")
            continue
        game_name = cls if not section else f"{cls} · Section {section}"
        game_name = game_name.strip(" ·")
        if game_name not in games:
            games[game_name] = {}
            order.append(game_name)
        label = f"Team {team}"
        games[game_name].setdefault(label, [])
        if name:
            games[game_name][label].append({"name": name, "email": email})
    result = []
    for gname in order:
        teams = [{"label": lbl, "members": mem}
                 for lbl, mem in sorted(games[gname].items(),
                                        key=lambda kv: _team_sort_key(kv[0]))]
        result.append({"game": gname, "teams": teams})
    return result, warnings


def _cell_text(v):
    """A spreadsheet cell as clean text (1.0 → '1', None → '')."""
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip()


def game_members(game_id=None):
    """Every rostered member of a game's teams: [{name, email, team_id, team}]."""
    gid = game_id if game_id is not None else db.active_game_id()
    out = []
    for t in db.list_teams(gid):
        try:
            roster = json.loads(t.get("roster") or "[]") if not isinstance(t.get("roster"), list) \
                else t["roster"]
        except (ValueError, TypeError):
            roster = []
        for m in roster or []:
            if isinstance(m, dict):
                out.append({"name": (m.get("name") or "").strip(),
                            "email": (m.get("email") or "").strip(),
                            "team_id": t["id"], "team": t["name"]})
            elif str(m).strip():
                out.append({"name": str(m).strip(), "email": "", "team_id": t["id"],
                            "team": t["name"]})
    return out


def save_game_members(game_id, rows):
    """Validate and save an edited member list for one game (add / move / remove).
    rows = [{name, email, team}] where team is a team NAME in this game. Returns
    (ok, message, changes{added, moved, removed})."""
    teams = {t["name"]: t["id"] for t in db.list_teams(game_id)}
    before = {(m["name"].lower(), m["email"].lower()): m["team_id"] for m in game_members(game_id)}
    rosters = {tid: [] for tid in teams.values()}
    seen = set()
    for i, r in enumerate(rows, 1):
        name = (r.get("name") or "").strip()
        email = (r.get("email") or "").strip()
        team = (r.get("team") or "").strip()
        if not name and not email and not team:
            continue                                  # an empty new row
        if not name:
            return False, f"Row {i}: enter the member's name.", {}
        if team not in teams:
            return False, f"Row {i} ({name}): choose a team.", {}
        if email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            return False, f"Row {i} ({name}): '{email}' doesn't look like an email address.", {}
        key = (name.lower(), teams[team])
        if key in seen:
            return False, f"{name} is listed twice in {team}.", {}
        seen.add(key)
        rosters[teams[team]].append({"name": name, "email": email})
    after = {(m["name"].lower(), m["email"].lower()): tid
             for tid, ms in rosters.items() for m in ms}
    changes = {"added": sum(1 for k in after if k not in before),
               "removed": sum(1 for k in before if k not in after),
               "moved": sum(1 for k in after if k in before and before[k] != after[k])}
    db.set_game_rosters(game_id, rosters)
    db.invalidate_run_cache()
    return True, (f"Saved: {changes['added']} added, {changes['moved']} moved, "
                  f"{changes['removed']} removed."), changes


def _team_sort_key(label):
    digits = "".join(ch for ch in label if ch.isdigit())
    return (int(digits) if digits else 9999, label)


def import_roster(parsed, difficulty="Standard", opportunity_mode="distinct",
                  founder_mode="balanced", merge_into_game_id=None):
    """Create games and teams from a parsed roster. Returns a summary dict."""
    preset = content.DIFFICULTY_LEVELS.get(difficulty, content.DIFFICULTY_LEVELS["Standard"])
    db.set_setting("difficulty", difficulty)
    territories = content.OPPORTUNITY_TERRITORIES
    summary = {"games": 0, "teams": 0, "members": 0, "details": []}

    for gi, g in enumerate(parsed):
        if merge_into_game_id and len(parsed) == 1:
            gid = merge_into_game_id
        else:
            gid = db.create_game(g["game"])
            summary["games"] += 1
        db.set_active_game(gid)
        made = []
        # Random per section (see shuffled_assignments); "same" = one random territory
        # shared by the whole section.
        nt_ = len(g["teams"])
        shared = random_territory()
        terr_order = shuffled_assignments(nt_, territories, avoid=_game_territories(gid))
        card_order = shuffled_assignments(nt_, content.FOUNDER_CARDS)
        for ti, t in enumerate(g["teams"]):
            territory = shared if opportunity_mode == "same" else terr_order[ti]
            if founder_mode == "varied":
                base_card = dict(card_order[ti])
            else:
                base_card = dict(content.BALANCED_FOUNDER_CARD)
            base_card["budget"] = preset["capital"]
            base_card["hours"] = preset["hours"]
            code = db.create_team(
                t["label"], territory, base_card,
                capital=preset["capital"], evidence_credits=preset["credits"],
                founder_hours=preset["hours"], market_potential=preset["market_potential"],
                hours_per_round=preset["hours"], game_id=gid, roster=t["members"],
            )
            nt = db.get_team_by_code(code)
            b = default_build(db.get_team(nt["id"]))
            db.update_team(nt["id"], build_budget=b, founder_hours=b)
            send_welcome(nt["id"])
            made.append({"team": t["label"], "code": code, "members": len(t["members"])})
            summary["teams"] += 1
            summary["members"] += len(t["members"])
        summary["details"].append({"game": g["game"], "game_id": gid, "teams": made})
    return summary


def roster_template_workbook():
    """Build an example roster .xlsx (openpyxl Workbook) with the expected columns."""
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Roster"
    headers = ["FirstName", "LastName", "PrimaryEmail", "Class", "Section", "Team",
               "Team Member 1", "Team Member 2", "Team Member 3", "Team Member 4"]
    ws.append(headers)
    example = [
        ("Ada", "Lovelace", "ada@example.edu", "MGT 301", 1, 1),
        ("Alan", "Turing", "alan@example.edu", "MGT 301", 1, 1),
        ("Grace", "Hopper", "grace@example.edu", "MGT 301", 1, 2),
        ("Katherine", "Johnson", "kj@example.edu", "MGT 301", 1, 2),
        ("Mae", "Jemison", "mae@example.edu", "MGT 301", 2, 1),
        ("Sally", "Ride", "sally@example.edu", "MGT 301", 2, 1),
    ]
    # Fill the redundant "Team Member N" columns per team for readability.
    from collections import defaultdict
    teams = defaultdict(list)
    for f, l, e, c, s, tm in example:
        teams[(c, s, tm)].append(f"{f} {l}")
    for f, l, e, c, s, tm in example:
        members = teams[(c, s, tm)]
        row = [f, l, e, c, s, tm] + members[:4] + [""] * (4 - len(members[:4]))
        ws.append(row)
    for col in "ABCDEFGHIJ":
        ws.column_dimensions[col].width = 16
    return wb


def cohort_balance(team_list):
    """Report how equal the teams' starting resources are (fairness check).

    Returns a dict with the spread of capital, credits, hours, and market potential.
    A spread of 0 means a perfectly balanced cohort.
    """
    if not team_list:
        return None

    def spread(key):
        vals = [t[key] for t in team_list]
        return {"min": min(vals), "max": max(vals), "spread": round(max(vals) - min(vals), 2)}

    balanced = all(
        spread(k)["spread"] == 0
        for k in ("capital", "evidence_credits", "founder_hours", "market_potential")
    )
    return {
        "balanced": balanced,
        "capital": spread("capital"),
        "credits": spread("evidence_credits"),
        "hours": spread("founder_hours"),
        "market_potential": spread("market_potential"),
    }


def _alignment(props, key="tokens"):
    """Tokens-weighted average evidence support (0..1) for an allocation."""
    total = sum(max(0, p[key] or 0) for p in props)
    if total <= 0:
        return None  # no tokens allocated => undefined
    weighted = sum((p[key] or 0) * (p["evidence_strength"] or 0) / 10.0 for p in props)
    return weighted / total


def preview_vp_auction(team_id, allocations):
    """Compute (without committing) the auction outcome for a proposed allocation.

    allocations: {vp_id: tokens}. Returns a dict describing tax, dividend, net,
    and per-VP breakdown so the student can see consequences before submitting.
    """
    props = db.list_value_props(team_id)
    if not props:
        return {"ok": False, "reason": "No value propositions defined."}
    if len(props) < content.MIN_VALUE_PROPS:
        return {"ok": False,
                "reason": f"Field at least {content.MIN_VALUE_PROPS} value propositions "
                          f"(you have {len(props)})."}
    total = sum(max(0, int(allocations.get(p["id"], 0))) for p in props)
    if total <= 0:
        return {"ok": False, "reason": "Allocate at least some Venture Tokens."}
    if total > content.VENTURE_TOKEN_POOL:
        return {"ok": False,
                "reason": f"Allocation ({total}) exceeds the {content.VENTURE_TOKEN_POOL}-token pool."}

    proposed = [{**p, "tokens": int(allocations.get(p["id"], 0))} for p in props]
    alignment = _alignment(proposed, "tokens")

    # The "previous" allocation is the team's currently committed one (in `tokens`).
    # It is undefined (None) until the team has run at least one prior auction.
    prev_total = sum(max(0, p["tokens"] or 0) for p in props)
    prev_alignment = _alignment(props, "tokens") if prev_total > 0 else None

    tax = round((1 - alignment) * content.OVERCONFIDENCE_TAX_MAX, 1)
    if prev_alignment is None:
        dividend = 0.0
    else:
        dividend = round(max(0.0, alignment - prev_alignment) * content.LEARNING_DIVIDEND_MAX, 1)
    net = round(dividend - tax, 1)

    breakdown = []
    for p in proposed:
        support = (p["evidence_strength"] or 0) / 10.0
        breakdown.append({
            "id": p["id"], "name": p["name"], "tokens": p["tokens"],
            "evidence_strength": p["evidence_strength"] or 0,
            "unsupported_tokens": round(p["tokens"] * (1 - support), 1),
        })
    return {
        "ok": True, "total_tokens": total, "alignment": round(alignment, 3),
        "prev_alignment": None if prev_alignment is None else round(prev_alignment, 3),
        "tax": tax, "dividend": dividend, "net": net, "breakdown": breakdown,
    }


def run_vp_auction(team_id, allocations, round_no):
    """Commit an auction round: save allocations, apply the net credit change,
    snapshot prev_tokens, and record the result. Returns the preview dict plus
    a committed flag.
    """
    result = preview_vp_auction(team_id, allocations)
    if not result.get("ok"):
        return result
    # One auction per team per round: a double-click or resubmit would otherwise tax
    # (and re-snapshot) the same allocation twice.
    if any(r.get("round") == round_no for r in db.list_vp_results(team_id)):
        return {"ok": False, "committed": False,
                "reason": f"You've already submitted the auction for Round {round_no}. "
                          "You can submit again next round."}

    props = db.list_value_props(team_id)
    # Snapshot current tokens as prev, then store the new allocation.
    for p in props:
        new_tokens = int(allocations.get(p["id"], 0))
        db.update_value_prop(p["id"], prev_tokens=p["tokens"], tokens=new_tokens)

    note = (f"Alignment {result['alignment']} "
            f"(prev {result['prev_alignment']}); "
            f"tax {result['tax']}, dividend {result['dividend']}")
    db.record_vp_result(
        team_id, round_no, result["total_tokens"], result["alignment"],
        result["prev_alignment"], result["tax"], result["dividend"],
        result["net"], note,
    )
    if result["net"] != 0:
        db.adjust_resources(
            team_id, credits=result["net"], kind="vp_auction",
            description=note, allow_negative=True,
        )
    result["committed"] = True
    return result


def experiment_efficiency(team_id):
    """Learning (evidence strength) generated per dollar and founder-hour."""
    exps = db.list_experiments(team_id)
    strength = sum(e["evidence_strength"] for e in exps
                   if e["outcome"] in ("Supported", "Refuted"))
    money = sum(e["cost_money"] for e in exps)
    hours = sum(e["cost_time"] for e in exps)
    return {
        "experiments": len(exps),
        "resolved": sum(1 for e in exps if e["outcome"] in ("Supported", "Refuted")),
        "strength_per_dollar": round(strength / money, 3) if money else 0,
        "strength_per_hour": round(strength / hours, 3) if hours else 0,
    }


# ---- Calibration: did the team's forecasts match reality? ------------------ #
def prediction_correct(exp):
    """Whether a resolved experiment's outcome matched the team's prediction.
    Returns True/False, or None if not comparable (no prediction or not resolved)."""
    pred = (exp.get("predicted_outcome") or "").strip()
    actual = exp.get("outcome")
    if not pred or actual not in ("Supported", "Refuted", "Inconclusive"):
        return None
    return pred == actual


def calibration_summary(team_id):
    """Compare the team's up-front predictions with what actually happened.

    Overconfidence gap = average stated confidence − actual hit-rate. Positive means
    the team was more sure than it should have been — the lesson the loop teaches."""
    exps = db.list_experiments(team_id)
    scored = [e for e in exps if prediction_correct(e) is not None
              and e.get("confidence") is not None]
    if not scored:
        return {"n": 0, "correct": 0, "hit_rate": None, "avg_confidence": None,
                "overconfidence_gap": None}
    correct = sum(1 for e in scored if prediction_correct(e))
    hit = 100.0 * correct / len(scored)
    avg_conf = sum(float(e["confidence"]) for e in scored) / len(scored)
    return {"n": len(scored), "correct": correct, "hit_rate": round(hit, 0),
            "avg_confidence": round(avg_conf, 0),
            "overconfidence_gap": round(avg_conf - hit, 0)}


# --------------------------------------------------------------------------- #
# Auto-Director (autopilot)
#
# Derives the Director's per-round decisions from each team's actual round input
# (their canvases, evidence, experiments, assumptions, auction, AI logs, etc.):
#   • predicted dashboard scores (0–100) per dimension
#   • a suggested market event aimed at the team's biggest exposed risk
#   • a recommended decision for each pending pivot petition
# Every suggestion is just that — the Director can override before applying.
# --------------------------------------------------------------------------- #
def _clamp100(x):
    return int(max(0, min(100, round(x))))


def _filled_blocks(canvas):
    if not canvas:
        return 0, 0
    data = canvas.get("data", {}) or {}
    total = len(data)
    filled = sum(1 for v in data.values() if v and str(v).strip())
    return filled, total


def default_score_weights():
    """Per-dimension weight multipliers, default 1.0 for every dimension."""
    return {dim: 1.0 for dim in content.DIMENSION_NAMES}


def get_score_weights():
    """Load the Director's tunable per-dimension weights (1.0 = default)."""
    raw = db.get_setting("score_weights")
    weights = default_score_weights()
    if raw:
        try:
            saved = json.loads(raw)
            for dim in weights:
                if dim in saved:
                    weights[dim] = float(saved[dim])
        except (ValueError, TypeError):
            pass
    return weights


def set_score_weights(weights):
    clean = {dim: round(float(weights.get(dim, 1.0)), 2) for dim in content.DIMENSION_NAMES}
    db.set_setting("score_weights", json.dumps(clean))


# --------------------------------------------------------------------------- #
# Round score (0–100) — a single grade for the work a team committed this round.
#   Four merit components (each 0–100), blended by Director-tunable weights:
#     • Commitment  — how much of the round's required work is complete.
#     • Evidence    — strength/quality of the evidence gathered.
#     • Coherence   — business-model + value-proposition coherence.
#     • Concepts    — this round's concept-checks answered.
#   A risk penalty subtracts for important, still-untested assumptions.
#   A strictness dial then stretches (strict) or lifts (lenient) the result.
# --------------------------------------------------------------------------- #
ROUND_SCORE_COMPONENTS = ["commitment", "evidence", "coherence", "concepts",
                          "ai_verification"]
DEFAULT_ROUND_SCORE_WEIGHTS = {"commitment": 35, "evidence": 25, "coherence": 15,
                               "concepts": 15, "ai_verification": 10}
RISK_PENALTY_PER_ITEM = 5     # points lost per important untested assumption
RISK_PENALTY_CAP = 25


def default_round_score_config():
    return {"weights": dict(DEFAULT_ROUND_SCORE_WEIGHTS), "strictness": 50}


def get_round_score_config():
    """Director's round-score settings: component weights (0–100) + strictness (0–100)."""
    cfg = default_round_score_config()
    raw = db.get_setting("round_score_config")
    if raw:
        try:
            saved = json.loads(raw)
            for k in cfg["weights"]:
                if k in saved.get("weights", {}):
                    cfg["weights"][k] = float(saved["weights"][k])
            if "strictness" in saved:
                cfg["strictness"] = float(saved["strictness"])
        except (ValueError, TypeError):
            pass
    return cfg


def set_round_score_config(weights, strictness):
    cfg = {"weights": {k: round(float(weights.get(k, DEFAULT_ROUND_SCORE_WEIGHTS[k])), 1)
                       for k in ROUND_SCORE_COMPONENTS},
           "strictness": round(float(strictness), 1)}
    db.set_setting("round_score_config", json.dumps(cfg))


def _strictness_gamma(strictness):
    """Map a 0–100 strictness dial to a gamma exponent for the scoring curve.

    50 = neutral (gamma 1.0). Above 50 makes high scores harder to reach
    (gamma > 1); below 50 is more forgiving (gamma < 1)."""
    import math
    s = max(0.0, min(100.0, float(strictness)))
    return math.exp((s - 50.0) / 50.0 * 0.9)   # ~0.41 (lenient) .. 1.0 .. 2.46 (strict)


_ALIGN_STOPWORDS = set(
    "the a an and or of to for in on with your you our we are is it that this "
    "their they will can could would should about into from over under your "
    "customers customer business venture idea using make made need needs when "
    "what which where whom whose have will value team round".split())


def _context_terms(team_id):
    """Distinctive words from the team's territory + their own candidate ventures.

    These represent 'their business' — an answer that references them is grounded
    in the venture they're actually building, not generic boilerplate."""
    team = db.get_team(team_id)
    terms = set()
    if team:
        for w in re.findall(r"[A-Za-z]{4,}", team["opportunity"] or ""):
            terms.add(w.lower())
    for v in db.get_ventures(team_id):
        for field in (v.get("name", ""), v.get("notes", "")):
            for w in re.findall(r"[A-Za-z]{4,}", field or ""):
                terms.add(w.lower())
    return terms - _ALIGN_STOPWORDS


def _answer_aligned(answer, terms):
    if not answer or not terms:
        return False
    words = {w.lower() for w in re.findall(r"[A-Za-z]{4,}", answer)}
    return bool(words & terms)


def _concepts_component(team_id, rnd):
    """This round's concept coverage, crediting answers that ALIGN with the team's
    territory/venture more than generic ones.

    Each of this round's concepts scores: 1.0 if answered and aligned to their
    business, 0.6 if answered but generic, 0 if unanswered. Returns (score0_100,
    answered, aligned, total)."""
    cp = concept_progress(team_id, rnd)
    if not cp:
        return 100.0, 0, 0, 0
    answers = db.get_round_answers(team_id, rnd)
    total = len(cp)
    score_sum = 0.0
    answered = aligned = 0
    for c in cp:
        if not c.get("needs_question", True):
            # Concept demonstrated by a decision — full credit once that decision is done.
            if c["done"]:
                score_sum += 1.0
            continue
        stt = concept_answer_status(team_id, rnd, c["concept"], answers)
        if stt["done"]:
            first = db.get_first_quizzes(team_id).get((rnd, c["concept"]))
            first_ok = first is None or concept_quiz_correct(c["concept"], first)
            score_sum += 1.0 if first_ok else 0.7   # right only after the app said "not yet"
            answered += 1
            if stt["quality"]["checks"]["relevant"]:
                aligned += 1
        elif stt["text"].strip() or stt["quiz"] is not None:
            score_sum += 0.4                    # attempted but incomplete / wrong quiz
            answered += 1
    return 100.0 * score_sum / total, answered, aligned, total


def round_score_available(rnd):
    """Which score components are fair to grade in a given round — i.e. the tools
    they depend on have been introduced. Commitment and concepts are always fair
    (they concern this round's own tasks); evidence and coherence only once their
    tools exist, so teams are never marked down for things they couldn't do yet.
    AI verification is a base tool (always available) but only counts once a team
    has actually logged AI use — see round_score."""
    avail = {"commitment": True, "concepts": True, "ai_verification": True,
             "evidence": page_unlock_round("Evidence Ledger") <= rnd,
             "coherence": (canvas_unlock_round("vpc") <= rnd
                           or canvas_unlock_round("bmc") <= rnd)}
    return avail


def _team_game_round(team_id):
    """The current round of the TEAM'S game (not whatever game is active)."""
    t = db.get_team(team_id)
    g = db.get_game(t["game_id"]) if t and t.get("game_id") else None
    return int(g["current_round"]) if g else db.current_round()


def _frozen_view(fr):
    """Shape a stored round_results row like a live round_score result."""
    res = dict(fr["result"] or {})
    auto = float(fr["score"] or 0)
    adj = float(fr.get("adjustment") or 0)
    final = max(0.0, min(100.0, auto + adj))
    res.update({"finalized": True, "auto_score": round(auto, 1), "adjustment": round(adj, 1),
                "adjust_reason": fr.get("adjust_reason"), "score": round(final, 1),
                "grade": round_score_band(final), "finalized_at": fr.get("finalized_at"),
                "finalized_source": fr.get("source"), "rubric_version": fr.get("rubric_version"),
                "history": fr.get("history") or []})
    return res


def finalize_round_result(team_id, rnd, source="advance"):
    """Freeze a team's score for a closed round (first write wins). Returns the row."""
    existing = db.get_round_result(team_id, rnd)
    if existing:
        return existing
    cfg = get_round_score_config()
    live = _live_round_score(team_id, rnd, cfg)
    t = db.get_team(team_id) or {}
    db.insert_round_result(team_id, rnd, t.get("game_id"), live["score"], live, cfg,
                           content.ROUND_RUBRIC_VERSION, source)
    db.invalidate_run_cache()
    return db.get_round_result(team_id, rnd)


def recompute_round_result(team_id, rnd, reason):
    """Director correction: re-score a finalized round from the team's CURRENT work and
    current settings. Requires a reason; the previous score stays in the history."""
    if not (reason or "").strip():
        return False, "Give a reason for recomputing (it's kept in the score history)."
    if not db.get_round_result(team_id, rnd):
        finalize_round_result(team_id, rnd, source="recompute")
        return True, "Finalized."
    cfg = get_round_score_config()
    live = _live_round_score(team_id, rnd, cfg)
    db.update_round_result(team_id, rnd, "recompute", reason.strip(), score=live["score"],
                           result=live, config=cfg, source="recompute",
                           finalized_at=db.now())
    return True, f"Recomputed: {live['score']:.1f}."


def adjust_round_result(team_id, rnd, adjustment, reason):
    """Director adjustment (±points) on top of the frozen automated score."""
    if not (reason or "").strip():
        return False, "Give a reason for the adjustment (the team can see it)."
    if not db.get_round_result(team_id, rnd):
        finalize_round_result(team_id, rnd, source="adjust")
    db.update_round_result(team_id, rnd, "adjust", reason.strip(),
                           adjustment=float(adjustment), adjust_reason=reason.strip(),
                           adjusted_at=db.now())
    return True, "Adjustment saved."


def round_score(team_id, rnd, config=None, live=False):
    """A team's round score. Rounds that have ENDED return the frozen, stored result
    (finalized at advance, or lazily the first time an older round is viewed), so
    later work and later setting changes never rewrite history. The current round
    is computed live. Pass live=True to force a live computation (preview only)."""
    if not live:
        fr = db.get_round_result(team_id, rnd)
        if fr is None and rnd < _team_game_round(team_id):
            fr = finalize_round_result(team_id, rnd, source="backfill")
        if fr is not None:
            return _frozen_view(fr)
    res = _live_round_score(team_id, rnd, config)
    res["finalized"] = False
    return res


# --------------------------------------------------------------------------- #
# Stage 2 grade — three strands, decided 2026-11-11: reasoning 60 / completion 25 /
# reflection 15 (per-game editable), plus a venture-outcomes bonus of up to 5 points
# by rank tier within the section. Every criterion level comes with plain-language
# reasons. These are INSTRUCTIONAL ESTIMATES from the record, not validated
# measures of learning; the instructor can adjust any frozen round with a reason.
# --------------------------------------------------------------------------- #
REASONING_CRITERIA = [("R1", "Claims", 20), ("R2", "Test design", 25),
                      ("R3", "Interpretation", 25), ("R4", "Revision", 20),
                      ("R5", "Pitch integrity", 10)]


def get_grade_config():
    cfg = {"weights": dict(content.GRADE_WEIGHTS)}
    raw = db.get_setting("grade_config")
    if raw:
        try:
            saved = json.loads(raw)
            for k in cfg["weights"]:
                if k in saved.get("weights", {}):
                    cfg["weights"][k] = float(saved["weights"][k])
        except (ValueError, TypeError, AttributeError):
            pass
    return cfg


def set_grade_config(weights):
    db.set_setting("grade_config", json.dumps(
        {"weights": {k: float(weights.get(k, v)) for k, v in content.GRADE_WEIGHTS.items()}}))


def _upto(rows, rnd, col="round"):
    """Rows created by the end of round rnd (legacy rows without a round count)."""
    return [r for r in rows if r.get(col) is None or r.get(col) <= rnd]


def _specific(text):
    t = text or ""
    return len(t.split()) >= 6 and bool(re.search(r"\d|%|\$", t))


def _crit_claims(team_id, rnd):
    if page_unlock_round("Assumption Map") > rnd:
        return None
    assums = _upto(db.list_assumptions(team_id), rnd, "round_created")
    if not assums:
        return 0, ["No assumptions written yet."]
    imp = [a for a in assums if (a["importance"] or 0) >= 4] or assums
    spec = sum(1 for a in imp if _specific(a["text"])) / len(imp)
    ranked = len({a["importance"] for a in assums}) > 1
    reasons = [f"{len(assums)} assumption(s) written",
               f"{spec*100:.0f}% of the important ones are specific (who, what, how much)",
               "importance is ranked" if ranked else "all assumptions have the same importance"]
    lvl = 1
    if len(assums) >= 3:
        lvl = 2
        if spec >= 0.5:
            lvl = 3
            if spec >= 0.8 and ranked:
                lvl = 4
    return lvl, reasons


def _exp_quality(e):
    q, why = 0, []
    if e.get("success_value") is not None and e.get("failure_value") is not None:
        q += 1
    else:
        why.append("no numeric thresholds")
    if e.get("predicted_outcome") and e.get("confidence") is not None:
        q += 1
    else:
        why.append("no prediction")
    if len((e.get("decision_rule") or "").split()) >= 5:
        q += 1
    else:
        why.append("decision rule too thin")
    if (e.get("metric") or "").strip() and len((e.get("hypothesis") or "").split()) >= 8:
        q += 1
    else:
        why.append("hypothesis or metric too thin")
    if e.get("override_reason"):
        q = max(0, q - 1)
        why.append("outcome overridden against its own thresholds")
    return q, why


def _crit_tests(team_id, rnd):
    if page_unlock_round("Experiment Marketplace") > rnd:
        return None
    exps = _upto(db.list_experiments(team_id), rnd)
    if not exps:
        return 0, ["No experiment designed yet."]
    this = [e for e in exps if e.get("round") == rnd] or exps
    qs = [_exp_quality(e) for e in this]
    lvl = round(sum(q for q, _ in qs) / len(qs))
    gaps = sorted({w for _, why in qs for w in why})
    return lvl, [f"{len(this)} experiment(s) assessed"] + (
        ["gaps: " + ", ".join(gaps)] if gaps else ["thresholds, prediction, decision rule and "
                                                     "hypothesis all present"])


def _crit_interpretation(team_id, rnd):
    if page_unlock_round("Evidence Ledger") > rnd:
        return None
    items = [e for e in db.list_evidence(team_id)
             if e.get("round") == rnd and e.get("origin") in db.REAL_ORIGINS
             and e.get("review_status") not in ("Withdrawn", "Practice")]
    if not items:
        return 0, ["No real-world evidence logged this round."]
    total, notes = 0.0, {"downgraded": 0, "duplicate": 0}
    for e in items:
        if e.get("review_status") == "Duplicate":
            notes["duplicate"] += 1
            continue
        q = 0
        q += len((e.get("justification") or "").split()) >= 5
        q += bool((e.get("source") or "").strip())
        q += bool(e.get("sample_n") or (e.get("limitations") or "").strip())
        q += bool((e.get("interpretation") or "").strip()) if e.get("assumption_id") \
            else len((e.get("justification") or "").split()) >= 10
        if e.get("review_status") == "Downgraded":
            q = max(0, q - 1)
            notes["downgraded"] += 1
        total += q
    lvl = round(total / len(items))
    reasons = [f"{len(items)} item(s) logged this round"]
    if notes["downgraded"]:
        reasons.append(f"{notes['downgraded']} downgraded in review")
    if notes["duplicate"]:
        reasons.append(f"{notes['duplicate']} marked duplicate")
    reasons.append("judged on: justification, who/context, sample or limitations, "
                   "interpretation kept separate")
    return lvl, reasons


def _crit_revision(team_id, rnd):
    if page_unlock_round("Experiment Marketplace") > rnd:
        return None
    resolved = [e for e in db.list_experiments(team_id)
                if e["outcome"] in ("Supported", "Refuted", "Inconclusive")
                and (e.get("result_round") or 0) <= rnd]
    if not resolved:
        return None                      # nothing to revise yet — not counted
    decided = sum(1 for e in resolved if (e.get("decision") or "").strip()) / len(resolved)
    refuted = [e for e in resolved if e["outcome"] == "Refuted"]
    reasons = [f"decision recorded for {decided*100:.0f}% of resolved tests"]
    if refuted:
        pivots = db.list_pivots(team_id)
        canv = db.list_canvases(team_id)
        followed = 0
        for e in refuted:
            rr = e.get("result_round") or 0
            if ((e.get("decision") or "").startswith(("Pivot", "Run a stronger", "Stop"))
                    or any((p.get("round") or 0) >= rr for p in pivots)
                    or any((c.get("round") or 0) >= rr for c in canv)):
                followed += 1
        share = followed / len(refuted)
        reasons.append(f"{followed} of {len(refuted)} refuted result(s) followed by a change "
                       "(pivot, stronger test, or model revision)")
        lvl = round(4 * (0.5 * decided + 0.5 * share))
    else:
        lvl = round(4 * decided)
    return lvl, reasons


def _crit_pitch(team_id, rnd):
    rep_ = pitch_citation_report(team_id)
    if rep_ is None or rnd < page_unlock_round("Demo Day"):
        return None
    filled = rep_["filled_claim_blocks"]
    if not filled:
        return 0, ["Pitch claim blocks are empty."]
    share = rep_["cited_share"]
    lvl = round(4 * share)
    reasons = [f"{share*100:.0f}% of filled claim blocks cite evidence"]
    if rep_["traction_filled"] and not rep_["traction_qualified"]:
        lvl = min(lvl, 2)
        reasons.append("traction isn't backed by accepted behavioral evidence")
    return lvl, reasons


def _reflection_completion(team_id, rnd):
    team = db.get_team(team_id) or {}
    members = team_member_names(team)
    entries = [r for r in db.list_reflections(team_id) if r.get("round") == rnd]
    expected = max(1, len(members))
    linked = sum(1.0 if r.get("assumption_id") else 0.5 for r in entries)
    share = min(1.0, linked / expected)
    return 100.0 * share, [f"{len(entries)} journal entr{'y' if len(entries) == 1 else 'ies'} "
                           f"for {expected} member(s); entries tied to an assumption count fully"]


def grade_strands(team_id, rnd, completion_commitment):
    """The three strands for one team-round, each with reasons. Reasoning = weighted
    R1–R5 levels (only criteria in play that round); completion = commitment +
    concept coverage (first-attempt weighted); reflection = journal completion (the
    instructor's sampled ratings are added at course level in the Gradebook)."""
    crits = {}
    for code, name, w in REASONING_CRITERIA:
        fn = {"R1": _crit_claims, "R2": _crit_tests, "R3": _crit_interpretation,
              "R4": _crit_revision, "R5": _crit_pitch}[code]
        res = fn(team_id, rnd)
        if res is not None:
            lvl, why = res
            crits[code] = {"name": name, "weight": w, "level": int(max(0, min(4, lvl))),
                           "reasons": why}
    if crits:
        wsum = sum(c["weight"] for c in crits.values())
        reasoning = 100.0 * sum(c["weight"] * c["level"] / 4 for c in crits.values()) / wsum
    else:
        reasoning = None
    conc, _a, _al, _tot = _concepts_component(team_id, rnd)
    completion = (completion_commitment + conc) / 2
    refl, refl_why = _reflection_completion(team_id, rnd)
    cfg = get_grade_config()["weights"]
    parts = {"reasoning": reasoning, "completion": completion, "reflection": refl}
    used = {k: v for k, v in parts.items() if v is not None}
    wsum = sum(cfg[k] for k in used) or 1
    total = sum(cfg[k] * used[k] for k in used) / wsum
    return {"reasoning": None if reasoning is None else round(reasoning, 1),
            "completion": round(completion, 1), "reflection": round(refl, 1),
            "reflection_reasons": refl_why, "criteria": crits,
            "weights": cfg, "total": round(total, 1)}


def venture_bonus_tiers(game_id=None):
    """Bonus points by valuation rank within the section: top third / middle / bottom
    (content.VENTURE_BONUS_TIERS). Simulated venture value only — shown separately."""
    gid = game_id if game_id is not None else db.active_game_id()
    teams = db.list_teams(gid)
    vals = sorted(((compute_valuation(t["id"])["valuation"], t["id"]) for t in teams),
                  reverse=True)
    n = len(vals)
    out = {}
    for i, (_v, tid) in enumerate(vals):
        tier = 0 if i < -(-n // 3) else (1 if i < -(-2 * n // 3) else 2)
        out[tid] = content.VENTURE_BONUS_TIERS[tier]
    return out


def reflection_sample(team_id, student_name, upto_round):
    """Which of a student's entries the instructor should rate: one per block of
    REFLECTION_SAMPLE_EVERY rounds (the latest entry in each block)."""
    k = content.REFLECTION_SAMPLE_EVERY
    entries = [r for r in db.list_reflections(team_id)
               if r.get("student_name") == student_name and (r.get("round") or 0) <= upto_round]
    blocks = {}
    for r in entries:
        b = ((r.get("round") or 1) - 1) // k
        if b not in blocks or (r.get("round") or 0) > (blocks[b].get("round") or 0):
            blocks[b] = r
    return [blocks[b] for b in sorted(blocks)]


def gradebook(game_id=None):
    """Course-level grade per STUDENT (team strands + own reflection), using the frozen
    results of every finished round. Returns rows with all parts and reasons."""
    gid = game_id if game_id is not None else db.active_game_id()
    g = db.get_game(gid) if gid else None
    cur = int(g["current_round"]) if g else db.current_round()
    bonus = venture_bonus_tiers(gid)
    cfg = get_grade_config()["weights"]
    rows = []
    for t in db.list_teams(gid):
        frozen = [round_score(t["id"], r) for r in range(1, cur)]
        strands = [f.get("strands") or {} for f in frozen]
        reas = [s["reasoning"] for s in strands if s.get("reasoning") is not None]
        comp = [s["completion"] for s in strands if s.get("completion") is not None]
        team_reasoning = sum(reas) / len(reas) if reas else None
        team_completion = sum(comp) / len(comp) if comp else None
        adjust = sum((f.get("adjustment") or 0) for f in frozen) / len(frozen) if frozen else 0
        members = team_member_names(t) or sorted({r["student_name"] for r in db.list_reflections(t["id"])
                                                  if r.get("student_name")}) or ["(team)"]
        ratings = {r["reflection_id"]: r for r in db.list_reflection_ratings(t["id"])}
        for m in members:
            mine = [r for r in db.list_reflections(t["id"])
                    if r.get("student_name") == m and (r.get("round") or 0) < cur]
            rounds = max(1, cur - 1)
            done = sum(1.0 if r.get("assumption_id") else 0.5 for r in mine)
            refl_completion = 100.0 * min(1.0, done / rounds)
            rated = [content.REFLECTION_RATINGS.get(ratings[r["id"]]["rating"])
                     for r in mine if r["id"] in ratings]
            rated = [x for x in rated if x is not None]
            refl = (0.5 * refl_completion + 0.5 * (sum(rated) / len(rated))) if rated \
                else refl_completion
            parts = {"reasoning": team_reasoning, "completion": team_completion, "reflection": refl}
            used = {k: v for k, v in parts.items() if v is not None}
            wsum = sum(cfg[k] for k in used) or 1
            base = sum(cfg[k] * used[k] for k in used) / wsum + adjust
            rows.append({"team": t["name"], "team_id": t["id"], "student": m,
                         "reasoning": None if team_reasoning is None else round(team_reasoning, 1),
                         "completion": None if team_completion is None else round(team_completion, 1),
                         "reflection": round(refl, 1), "ratings": len(rated),
                         "adjustment": round(adjust, 1),
                         "weighted": round(max(0.0, min(100.0, base)), 1),
                         "venture_bonus": bonus.get(t["id"], 0.0),
                         "final": round(max(0.0, min(100.0, base)) + bonus.get(t["id"], 0.0), 1),
                         "rounds": cur - 1})
    return rows


def _live_round_score(team_id, rnd, config=None):
    """Return a 0–100 round score with its component breakdown.

    Only counts what the team could actually DO this round: commitment (this round's
    decisions) and concept coverage always count; evidence and business-model
    coherence count only once their tools are introduced. Concept answers that align
    with the team's territory/venture are credited more than generic ones. Scores the
    committed snapshot if committed, else the team's current state."""
    cfg = config or get_round_score_config()
    weights = cfg["weights"]
    avail = round_score_available(rnd)

    # --- Commitment completion (from committed snapshot if present) ----------
    cstate = commitment_state(team_id, rnd)
    row = db.get_commitment(team_id, rnd)
    snap = None
    if cstate["committed"] and row and row.get("snapshot"):
        try:
            snap = json.loads(row["snapshot"])
        except (ValueError, TypeError):
            snap = None
    if snap is None:
        snap = commitment_snapshot(team_id, rnd)
    commitment = 100.0 * (snap["done"] / snap["total"]) if snap["total"] else 100.0

    # --- Concept coverage this round (alignment-weighted) --------------------
    concepts, answered, aligned, concept_total = _concepts_component(team_id, rnd)

    # --- Evidence & coherence — only from tools available by this round ------
    raw = _raw_scores(team_id)
    comps = {"commitment": commitment, "concepts": concepts}
    if avail["evidence"]:
        comps["evidence"] = _clamp100(raw.get("Evidence Strength", 0))
    if avail["coherence"]:
        parts = []
        if canvas_unlock_round("vpc") <= rnd:
            parts.append(_clamp100(raw.get("Value Proposition Fit", 0)))
        if canvas_unlock_round("bmc") <= rnd:
            parts.append(_clamp100(raw.get("Business-Model Coherence", 0)))
        if parts:
            comps["coherence"] = sum(parts) / len(parts)

    # --- AI verification — rewards evaluating AI, only if they've used AI ------
    airate = ai_verification_rate(team_id)
    if airate is not None:
        comps["ai_verification"] = 100.0 * airate

    # --- Weighted blend over AVAILABLE components only (renormalized) ---------
    counted = [k for k in ROUND_SCORE_COMPONENTS if k in comps]
    wsum = sum(weights.get(k, 0) for k in counted) or 1.0
    base = sum(comps[k] * weights.get(k, 0) for k in counted) / wsum

    # --- Strictness curve -----------------------------------------------------
    gamma = _strictness_gamma(cfg["strictness"])
    curved = 100.0 * (max(0.0, base) / 100.0) ** gamma

    # --- Risk penalty (only once assumptions are a thing this round) ----------
    if page_unlock_round("Assumption Map") <= rnd:
        exposed = len(assumption_risk_report(team_id)["exposed"])
    else:
        exposed = 0
    penalty = min(RISK_PENALTY_CAP, exposed * RISK_PENALTY_PER_ITEM)

    legacy_final = max(0.0, min(100.0, curved - penalty))
    # --- Stage 2 grade: three strands (reasoning / completion / reflection) -------
    strands = grade_strands(team_id, rnd, commitment)
    final = strands["total"] if strands["total"] is not None else legacy_final
    return {
        "strands": strands,
        "legacy_score": round(legacy_final, 1),
        # None for a component means "not available this round — not counted".
        "components": {k: (round(comps[k], 1) if k in comps else None)
                       for k in ROUND_SCORE_COMPONENTS},
        "counted": counted,
        "weights": {k: weights.get(k, 0) for k in ROUND_SCORE_COMPONENTS},
        "concept_answered": answered,
        "concept_aligned": aligned,
        "concept_total": concept_total,
        "base": round(base, 1),
        "curved": round(curved, 1),
        "penalty": penalty,
        "exposed_assumptions": exposed,
        "committed": cstate["committed"],
        "strictness": cfg["strictness"],
        "gamma": round(gamma, 3),
        "score": round(final, 1),
        "grade": round_score_band(final),
    }


def round_score_band(score):
    if score >= 90:
        return "Exceptional"
    if score >= 75:
        return "Strong"
    if score >= 60:
        return "Solid"
    if score >= 45:
        return "Developing"
    return "Needs work"


def _raw_scores(team_id):
    """Compute the UNWEIGHTED heuristic score for each dimension (0..~100 floats)."""
    ev = evidence_summary(team_id)
    risk = assumption_risk_report(team_id)
    eff = experiment_efficiency(team_id)

    cp = db.latest_canvas(team_id, "customer_profile")
    vpc = db.latest_canvas(team_id, "vpc")
    bmc = db.latest_canvas(team_id, "bmc")
    cp_filled, _ = _filled_blocks(cp)
    vpc_filled, _ = _filled_blocks(vpc)
    bmc_filled, _ = _filled_blocks(bmc)

    cp_versions = len(db.list_canvases(team_id, "customer_profile"))
    all_versions = len(db.list_canvases(team_id))
    vp_results = db.list_vp_results(team_id)
    latest_align = vp_results[0]["alignment"] if vp_results else 0.0

    approved_pivots = sum(1 for p in db.list_pivots(team_id)
                          if p["status"] in ("Approved", "Conditional"))
    reflections = len(db.list_reflections(team_id))
    ai_logs = db.list_ai_logs(team_id)
    ai_verified = sum(1 for l in ai_logs if l["status"] in ("Verified", "Modified"))
    ai_rate = (ai_verified / len(ai_logs)) if ai_logs else None

    bmc_data = (bmc or {}).get("data", {}) if bmc else {}
    has_revenue = bool(str(bmc_data.get("revenue_streams", "")).strip())
    has_cost = bool(str(bmc_data.get("cost_structure", "")).strip())
    pricing_exps = sum(1 for e in db.list_experiments(team_id)
                       if "price" in (e["card_type"] or "").lower()
                       or "preorder" in (e["card_type"] or "").lower())

    raw = {}
    raw["Customer Insight"] = (50 * (cp_filled / 3) + min(20, max(0, cp_versions - 1) * 10)
                               + min(30, ev["behavioral"] * 5))
    raw["Value Proposition Fit"] = 50 * (vpc_filled / 6) + 50 * float(latest_align or 0)
    raw["Evidence Strength"] = ev["avg_strength"] * 8 + min(20, ev["behavioral"] * 4)
    raw["Business-Model Coherence"] = 100 * (bmc_filled / 9)
    raw["Experiment Efficiency"] = eff["resolved"] * 20 + (eff["experiments"] - eff["resolved"]) * 5
    raw["Financial Viability"] = ((25 if has_revenue else 0) + (25 if has_cost else 0)
                                  + min(30, risk["supported"] * 10) + (20 if pricing_exps else 0))
    raw["Adaptability"] = all_versions * 8 + approved_pivots * 20
    raw["Responsible Innovation"] = 50 + (50 * ai_rate if ai_rate is not None else 0)
    raw["Team Execution"] = reflections * 15 + min(40, (eff["experiments"] + ev["count"]) * 4)
    # Founder/team skills give a bonus to their mapped dimension.
    for dim, bonus in skill_bonus(team_id).items():
        if dim in raw:
            raw[dim] += bonus
    raw["Investor Confidence"] = (0.4 * raw["Evidence Strength"]
                                  + 0.3 * raw["Business-Model Coherence"]
                                  + 0.3 * raw["Value Proposition Fit"]
                                  - len(risk["exposed"]) * 5)
    return raw


# Each dashboard dimension only becomes fair to score once the tool it depends on
# has been introduced. This keeps Auto-Director recommendations aligned with the
# options actually available in a given round.
_DIMENSION_TOOL = {
    "Customer Insight": "Canvases",
    "Value Proposition Fit": "VP Auction",
    "Evidence Strength": "Evidence Ledger",
    "Experiment Efficiency": "Experiment Marketplace",
    "Financial Viability": "Experiment Marketplace",
    "Adaptability": "Pivot Petition",
    "Responsible Innovation": None,   # AI Assist is a base tool (always available)
    "Team Execution": None,           # Decision Journal is a base tool
}


def dimension_available(dim, round_no):
    """Is a dashboard dimension 'in play' (its tool introduced) by this round?"""
    if dim == "Business-Model Coherence":
        return round_no >= canvas_unlock_round("bmc")
    if dim == "Investor Confidence":
        return round_no >= canvas_unlock_round("bmc")   # needs a business model to judge
    page = _DIMENSION_TOOL.get(dim)
    return page is None or round_no >= page_unlock_round(page)


def available_dimensions(round_no):
    """Dimensions whose underlying tool has been introduced by this round."""
    return [d for d in content.DIMENSION_NAMES if dimension_available(d, round_no)]


def auto_scores(team_id, weights=None, round_no=None, only_available=True):
    """Predict 0–100 dashboard scores from a team's submitted work.

    Each dimension's raw heuristic score is multiplied by the Director's tunable
    weight (default 1.0) and clamped to 0–100. When `round_no` is given and
    `only_available` is True, only dimensions whose tools are introduced by that
    round are returned — so recommendations match what teams could actually do.
    """
    raw = _raw_scores(team_id)
    weights = weights or get_score_weights()
    scores = {dim: _clamp100(raw[dim] * weights.get(dim, 1.0))
              for dim in content.DIMENSION_NAMES}
    if round_no is not None and only_available:
        avail = set(available_dimensions(round_no))
        scores = {d: v for d, v in scores.items() if d in avail}
    return scores


def valuation_from_scores(team_id, scores):
    """Predicted valuation from a set of (possibly not-yet-saved) scores.

    Applies the same evidence-coverage discount as compute_valuation, so a
    predicted valuation can't run ahead of the evidence the team has gathered."""
    team = db.get_team(team_id)
    if not team:
        return None
    potential = (team["market_potential"]
                 * _index_from_score(scores.get("Evidence Strength"))
                 * _index_from_score(scores.get("Business-Model Coherence"))
                 * _index_from_score(scores.get("Team Execution")))
    value = potential * evidence_coverage(team_id) - (team["unresolved_risk"] or 0)
    return round(value, 0)


def apply_scores(team_id, round_no, scores):
    for dim, val in scores.items():
        db.set_score(team_id, round_no, dim, val)


# Map the risk type of a team's biggest exposed assumption to an event category.
_RISK_TO_EVENT = {
    "Desirability": "Customer",
    "Feasibility": "Operational",
    "Viability": "Financial",
    "Adaptability": "Competitive",
}


def suggest_event(team_id, round_no=None):
    """Suggest a market event aimed at the team's biggest exposed risk.

    Returns {category, text, exposes, reason}. Falls back to the round's topic
    when the team has no exposed assumption yet.
    """
    import random
    risk = assumption_risk_report(team_id)
    category = None
    reason = ""
    if risk["exposed"]:
        top = risk["exposed"][0]
        category = _RISK_TO_EVENT.get(top["risk_type"])
        reason = f"Targets untested {top['risk_type']} assumption: “{top['text']}”."
    if not category:
        # Fall back to the current round's canvas focus / topic flavor.
        rnd = round_no or db.current_round()
        focuses = canvas_focus_for_round(rnd)
        if "bmc" in focuses:
            category = "Competitive"
        elif focuses:
            category = "Customer"
        else:
            category = random.choice(list(content.MARKET_EVENTS.keys()))
        reason = "No high-risk untested assumption yet — chosen from this round's focus."
    text, exposes = random.choice(content.MARKET_EVENTS[category])
    return {"category": category, "text": text, "exposes": exposes, "reason": reason}


def _has_disconfirming_record(team_id):
    """A refuted assumption, or accepted evidence that contradicts an assumption."""
    if not team_id:
        return False
    if any(a["status"] == "Refuted" for a in db.list_assumptions(team_id)):
        return True
    return any(e.get("direction") == "Contradicts" and
               (e.get("review_status") is None or evidence_is_qualified(e))
               for e in db.list_counted_evidence(team_id))


def recommend_pivot(pivot):
    """Recommend a committee decision for a pivot petition. Beyond completeness, an
    approval requires disconfirming evidence ON RECORD (a refuted assumption or
    accepted contradicting evidence) — text in the petition alone isn't enough."""
    tid = pivot.get("team_id")
    if tid and (pivot.get("challenge_evid") or "").strip() \
            and (pivot.get("proposed_change") or "").strip() \
            and (pivot.get("original_assum") or "").strip() \
            and not _has_disconfirming_record(tid):
        return "NeedsEvidence", ("The petition cites evidence, but the team's ledger has no "
                                 "refuted assumption or accepted contradicting evidence yet — "
                                 "log it (or run the test) first.")
    has_evidence = bool((pivot.get("challenge_evid") or "").strip())
    has_change = bool((pivot.get("proposed_change") or "").strip())
    has_new = bool((pivot.get("new_assumptions") or "").strip())
    has_needed = bool((pivot.get("evidence_needed") or "").strip())
    if not has_change or not (pivot.get("original_assum") or "").strip():
        return "Rejected", "Missing the original assumption or a concrete proposed change."
    if not has_evidence:
        return "NeedsEvidence", "No challenging evidence cited — ask the team to test first."
    if has_evidence and has_new and has_needed:
        cost = pivot.get("change_cost") or 0
        if cost and cost > 1000:
            return "Conditional", "Evidence-based, but costly — approve subject to milestones."
        return "Approved", "Evidence cited and new assumptions/tests defined — disciplined pivot."
    return "Conditional", "Partly justified — approve conditionally and request the missing pieces."


# ---- Per-round feedback "email" ------------------------------------------- #
def generate_feedback(team_id, round_no=None, scores=None):
    """Compose a per-round feedback email for a team from its predicted performance.

    Returns {subject, body}. Highlights strengths and weak spots, evidence quality,
    exposed risks, the market event they face, and a concrete next step.
    """
    team = db.get_team(team_id)
    rnd = round_no or db.current_round()
    scores = scores or auto_scores(team_id, round_no=rnd)  # only dimensions in play
    ev = evidence_summary(team_id)
    risk = assumption_risk_report(team_id)

    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    strengths = [d for d, s in ranked[:3] if s >= 55]
    weak = [d for d, s in ranked[::-1][:3] if s <= 55]
    pred_val = valuation_from_scores(team_id, scores)

    _pi, _pn, _pe, _pt = content.narrative_phase(rnd, total_rounds())
    lines = [f"Hi {team['name']},", "",
             f"{_pe} Chapter {_pi + 1} — {_pn}. {_pt}", "",
             f"Here's your Round {rnd} venture review.", ""]
    lines.append(f"💬 {investor_line(team_id)}")
    lines.append("")
    lines.append(f"Predicted venture valuation: ${pred_val:,.0f}")
    lines.append("")
    if strengths:
        lines.append("What's working:")
        for d in strengths:
            lines.append(f"  • {d} ({scores[d]}/100)")
        lines.append("")
    if weak:
        lines.append("Where to focus next:")
        for d in weak:
            lines.append(f"  • {d} ({scores[d]}/100)")
        lines.append("")

    lines.append(f"Evidence: {ev['count']} logged, {ev['behavioral']} behavioral "
                 f"(avg strength {ev['avg_strength']}/10). "
                 + ("Strong behavioral base — keep it up."
                    if ev['behavioral'] >= 3 else
                    "Push for more behavioral evidence (trials, LOIs, preorders) over opinions."))
    lines.append("")

    if risk["exposed"]:
        lines.append("⚠️ High-risk assumptions you haven't tested yet:")
        for a in risk["exposed"][:3]:
            lines.append(f"  • {a['text']} ({a['risk_type']})")
        top = risk["exposed"][0]
        lines.append("")
        lines.append(f"Recommended next step: design the cheapest experiment that could "
                     f"disprove “{top['text']}”, set a success/failure threshold in advance, "
                     f"and run it before you invest further.")
    else:
        lines.append("Recommended next step: convert your latest learning into your next "
                     "canvas version and line up the next assumption to test.")

    # Reference the newest market event they were dealt, if any.
    events = [e for e in db.list_events(team_id) if e["round"] == rnd]
    if events:
        e = events[0]
        lines.append("")
        lines.append(f"Market watch ({e['category']}): {e['text']} "
                     f"This pressures the assumption: {e['exposes']}")

    hints = round_hints(rnd)
    if hints:
        lines.append("")
        lines.append(f"**To do well in Round {rnd}:**")
        for h in hints:
            lines.append(f"  • {h}")

    lines.append("")
    lines.append(content.INVESTOR["sign"])
    return {"subject": f"Round {rnd} venture review — {team['name']}",
            "body": "\n".join(lines)}


def send_feedback(team_id, round_no=None, scores=None):
    fb = generate_feedback(team_id, round_no, scores)
    db.add_message(team_id, fb["subject"], fb["body"], round_no or db.current_round())
    return fb


# ---- Round hints & the welcome email --------------------------------------- #
def round_hints(rnd):
    """Subtle 'how to do well' hints for the topics scheduled in a round."""
    out = []
    for tp in topics_for_round(rnd):
        h = content.round_hint(tp["key"])
        if h and h not in out:
            out.append(h)
    return out


def founder_tailored_hints(team_id):
    """A few hints tailored to the team's founder card — strengths to lean on and
    gaps to watch."""
    card = db.get_founder_card(team_id)
    levels = content.card_skill_levels(card.get("name", ""))
    lines = []
    if levels:
        strong = max(levels, key=levels.get)
        weak = min(levels, key=levels.get)
        if levels[strong] >= 3:
            s = content.FOUNDER_SKILL_BY_KEY[strong]
            lines.append(f"You're strong in **{s['name']}** — lean on it; it lifts your "
                         f"{s['dimension']}.")
        if levels[weak] <= 1:
            w = content.FOUNDER_SKILL_BY_KEY[weak]
            lines.append(f"You're thin on **{w['name']}** — plan to train it, or hire a "
                         f"{content.SPECIALIST_ROLES.get(weak,'specialist')} when a round leans on it.")
    if card.get("networks"):
        lines.append(f"Your network into {card['networks']} is a head start — begin customer "
                     "discovery with people you can already reach.")
    if card.get("budget"):
        lines.append(f"You can afford to lose ${card['budget']} — spend it on the cheapest tests "
                     "that produce the strongest evidence, not on polish.")
    return lines


def generate_welcome(team_id):
    """A warm Round-1 welcome email with founder- and territory-tailored, subtle hints."""
    team = db.get_team(team_id)
    territory = team["opportunity"] or "your opportunity territory"
    lines = [f"Welcome to Venture Foundry, {team['name']}! 🏭", "",
             "You've been accepted into the accelerator as founders — not with a finished "
             "product, but with an opportunity and a team. Here's the one rule that shapes "
             "everything: you earn resources by producing **credible evidence** that your "
             "business model could work, not by having a good idea or a polished pitch.", ""]
    lines.append(f"**Your opportunity:** {territory}.")
    guide = content.territory_guide(territory)
    if guide:
        lines.append("")
        lines.append("Getting started here — a map, not the answer (go let real customers redraw it):")
        lines.append(guide)
    lines.append("")
    lines.append("**Your founding team.** Read your founder card closely — it's your real "
                 "advantage and your real constraint:")
    for h in founder_tailored_hints(team_id):
        lines.append(f"  • {h}")
    lines.append("")
    hints = round_hints(db.current_round()) or round_hints(1)
    lines.append("**This round, to get off to a strong start:**")
    for h in hints:
        lines.append(f"  • {h}")
    lines.append("")
    lines.append("Set a sustainable time allocation on **Founder & Team**, review your card and "
                 "territory on **Founder & Opportunity**, and check your **Round Briefing** for "
                 "this round's tasks. Good luck — build the evidence.")
    lines.append("")
    lines.append("— The Venture Foundry Director")
    return {"subject": f"Welcome to Venture Foundry — {team['name']}",
            "body": "\n".join(lines)}


def send_welcome(team_id):
    w = generate_welcome(team_id)
    db.add_message(team_id, w["subject"], w["body"], 1, sender="Venture Foundry")
    return w


# --------------------------------------------------------------------------- #
# Round mail — two tracks the director controls independently:
#   • "foundry" : the deterministic venture-review note (always available)
#   • "mp"      : an optional personal note from the AI Managing Partner (Vera
#                 Sloan) — only when an AI key is configured.
# Each track has its own auto/manual switch. Auto-send fires once per round when
# the cohort advances; manual send is a button per team.
# --------------------------------------------------------------------------- #
MAIL_TRACKS = ("foundry", "mp")
_MAIL_FLAG = {"foundry": "mail_foundry_auto", "mp": "mail_mp_auto"}


def mail_auto(track):
    """Whether this mail track auto-sends when the round advances."""
    key = _MAIL_FLAG[track]
    # Back-compat: the retired single 'auto_feedback_on' flag maps to Foundry mail.
    if track == "foundry" and db.get_setting(key) is None:
        return auto_flag("auto_feedback_on", default=False)
    return auto_flag(key, default=False)


def set_mail_auto(track, on):
    db.set_setting(_MAIL_FLAG[track], "1" if on else "0")


def _mail_sent_flag(gid, round_no, track):
    return f"mail_sent:{gid}:{round_no}:{track}"


def send_foundry_feedback(team_id, round_no=None, scores=None):
    """Deterministic venture-review note, from Venture Foundry."""
    fb = generate_feedback(team_id, round_no, scores)
    db.add_message(team_id, fb["subject"], fb["body"], round_no or db.current_round(),
                   sender="Venture Foundry")
    return fb


def generate_managing_partner_note(team_id, round_no=None):
    """The AI Managing Partner's short personal note. None if AI isn't configured
    or the model returns nothing."""
    if not ai_available():
        return None
    txt = ai_round_comment(team_id, round_no)
    if not txt:
        return None
    rnd = round_no or db.current_round()
    body = f"{txt}\n\n{content.INVESTOR['sign']}"
    return {"subject": f"A note from the Managing Partner — Round {rnd}", "body": body}


def send_managing_partner_note(team_id, round_no=None):
    note = generate_managing_partner_note(team_id, round_no)
    if not note:
        return None
    db.add_message(team_id, note["subject"], note["body"], round_no or db.current_round(),
                   sender=f"{content.INVESTOR['name']} · {content.INVESTOR['title']}")
    return note


def deliver_round_mail(round_no, teams=None, force=False):
    """Auto-post whichever tracks are switched on, for the round that just ended.
    Idempotent per (game, round, track) so re-runs don't double-send."""
    teams = teams if teams is not None else db.list_teams()
    gid = db.active_game_id()
    summary = {"foundry": 0, "mp": 0}
    if mail_auto("foundry"):
        flag = _mail_sent_flag(gid, round_no, "foundry")
        if force or db.get_setting(flag, "0") != "1":
            for t in teams:
                send_foundry_feedback(t["id"], round_no)
                summary["foundry"] += 1
            db.set_setting(flag, "1")
    if mail_auto("mp") and ai_available():
        flag = _mail_sent_flag(gid, round_no, "mp")
        if force or db.get_setting(flag, "0") != "1":
            db.set_setting(flag, "1")      # claim first, so a re-run can't double-send
            summary["mp"] = send_managing_partner_notes_async(
                [t["id"] for t in teams], round_no, gid)
    return summary


# ---- Managing Partner notes in the background ------------------------------- #
#   Each note is an AI request that can take up to the 25 s timeout, and they ran
#   one team after another inside whichever page load triggered the advance — a
#   student could wait minutes. Now they're sent from a background thread; the
#   notes simply appear in each team's Inbox as they're written.
_MP_JOBS = set()
_MP_JOBS_GUARD = threading.Lock()


def _mp_job_key(game_id, round_no):
    return f"mp_job:{game_id}:{round_no}"


def mp_job_status(game_id, round_no):
    """'' if no job, else e.g. 'sending 3/10' or 'done 10/10'."""
    return db.get_setting(_mp_job_key(game_id, round_no), "") or ""


def _has_mp_note(team_id, round_no):
    who = content.INVESTOR["name"]
    return any(m.get("round") == round_no and (m.get("sender") or "").startswith(who)
               for m in db.list_messages(team_id))


def mp_job_interrupted(game_id, round_no):
    """True when a notes job for this round started but isn't running in this server
    process any more (e.g. the app restarted part-way) — it can be resumed safely."""
    status = mp_job_status(game_id, round_no)
    with _MP_JOBS_GUARD:
        running = (game_id, round_no) in _MP_JOBS
    return status.startswith("sending") and not running


def send_managing_partner_notes_async(team_ids, round_no, game_id):
    """Queue Managing Partner notes for these teams. Returns how many were queued
    (0 if a job for this game+round is already running)."""
    job = (game_id, round_no)
    with _MP_JOBS_GUARD:
        if job in _MP_JOBS or not team_ids:
            return 0
        _MP_JOBS.add(job)
    key = _mp_job_key(game_id, round_no)
    total = len(team_ids)

    def run():
        db.set_active_game(game_id)    # thread-local game context for this worker
        sent = 0
        try:
            db.set_setting(key, f"sending 0/{total}")
            for i, tid in enumerate(team_ids, 1):
                try:
                    if _has_mp_note(tid, round_no):     # resume-safe: skip teams already done
                        sent += 1
                    elif send_managing_partner_note(tid, round_no):
                        sent += 1
                except Exception:      # noqa: BLE001 — one failure mustn't stop the rest
                    pass
                db.set_setting(key, f"sending {i}/{total}")
            db.set_setting(key, f"done {sent}/{total}")
        finally:
            with _MP_JOBS_GUARD:
                _MP_JOBS.discard(job)

    threading.Thread(target=run, name=f"mp-notes-{game_id}-{round_no}", daemon=True).start()
    return total


# ---- Automation settings & batch run -------------------------------------- #
def auto_flag(key, default=True):
    val = db.get_setting(key)
    if val is None:
        return default
    return str(val) == "1"


def set_auto_flag(key, value):
    db.set_setting(key, "1" if value else "0")


def run_autopilot(round_no=None, teams=None):
    """Apply enabled automation for a round. Returns a per-team summary.

    Idempotent-ish: scores overwrite for the round; an event is only issued to a
    team that has none for that round; pending pivots are decided by recommendation.
    """
    rnd = round_no or db.current_round()
    teams = teams if teams is not None else db.list_teams()
    events_open = rnd >= page_unlock_round("Market Events")
    pivots_open = rnd >= page_unlock_round("Pivot Petition")
    summary = []
    for t in teams:
        entry = {"team": t["name"], "team_id": t["id"], "scored": False,
                 "event": None, "pivots": 0}
        if auto_flag("auto_scoring_on"):
            sc = auto_scores(t["id"], round_no=rnd)   # only dimensions in play this round
            apply_scores(t["id"], rnd, sc)
            entry["scored"] = True
        if auto_flag("auto_events_on") and events_open:
            existing = [e for e in db.list_events(t["id"], include_broadcast=False)
                        if e["round"] == rnd]
            if not existing:
                ev = suggest_event(t["id"], rnd)
                db.add_event(t["id"], rnd, ev["category"], ev["text"], ev["exposes"])
                entry["event"] = ev["category"]
        if auto_flag("auto_pivots_on") and pivots_open:
            for p in db.list_pivots(t["id"]):
                if p["status"] == "Submitted":
                    dec, note = recommend_pivot(p)
                    db.decide_pivot(p["id"], dec, "[auto] " + note)
                    if dec in ("Approved", "Conditional") and (p["change_cost"] or 0):
                        db.adjust_resources(t["id"], money=-p["change_cost"], kind="pivot",
                                            description="Pivot change cost (auto)",
                                            allow_negative=True)
                    entry["pivots"] += 1
        summary.append(entry)
    # Round mail is delivered separately by deliver_round_mail() on advance, so the
    # Foundry/Managing-Partner switches are the single source of truth for mail.
    return summary


# --------------------------------------------------------------------------- #
# Director PIN
#   An Instructor PIN set as a deployment secret (root-level `VF_INSTRUCTOR_PIN`
#   in Streamlit Cloud "Secrets", which Streamlit also exposes as an environment
#   variable) takes precedence and survives database loss. Otherwise the PIN
#   stored in the database is used (default "foundry" until changed).
# --------------------------------------------------------------------------- #
DEFAULT_PIN = "foundry"


def pin_from_secret():
    return (os.environ.get("VF_INSTRUCTOR_PIN") or "").strip() or None


def instructor_pin():
    return pin_from_secret() or db.get_setting("instructor_pin", DEFAULT_PIN)


def pin_is_default():
    return instructor_pin() == DEFAULT_PIN


def check_pin(candidate):
    """Constant-time comparison so response timing doesn't leak the PIN."""
    return hmac.compare_digest(str(candidate or "").encode(), str(instructor_pin()).encode())
