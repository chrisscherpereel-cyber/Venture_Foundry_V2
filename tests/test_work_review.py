"""Work Review (Director) and Team Report (student): the per-round organization of a
team's work, the 'substantial' filter, canvas diffs, the two report versions and
their renderers, and headless renders of every view mode."""
import io
import os
import sys
import tempfile
import zipfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("VF_DB_PATH", os.path.join(tempfile.mkdtemp(), "test.db"))

import db       # noqa: E402
import logic    # noqa: E402
import content  # noqa: E402
import report   # noqa: E402

AppTest = pytest.importorskip("streamlit.testing.v1").AppTest


def _reset_storage():
    if db.IS_PG:
        conn = db.get_conn()
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")
        conn.commit()
        conn.close()
        return
    for suffix in ("", "-wal", "-shm"):
        p = db.DB_PATH + suffix
        if os.path.exists(p):
            os.remove(p)


def _at_round(gid, r):
    db.set_game_round(gid, r)
    db.invalidate_run_cache()


@pytest.fixture(scope="module")
def game():
    _reset_storage()
    db.end_request()
    db.init_db()
    gid = db.list_games()[0]["id"]
    db.set_active_game(gid)
    db.set_setting("strict_round_mode", "0")
    tids = []
    for name in ("Alpha", "Beta"):
        code = db.create_team(name, evidence_credits=40, game_id=gid)
        tids.append(db.get_team_by_code(code)["id"])
    db.set_game_rosters(gid, {tids[0]: [{"name": "Ana"}, {"name": "Ben"}]})
    a = tids[0]
    # Round 1: first canvas + an important assumption + a short journal entry
    _at_round(gid, 1)
    db.add_assumption(a, "Students will prepay a cooking kit", importance=5)
    db.add_assumption(a, "Minor idea", importance=2)
    aid = [x for x in db.list_assumptions(a) if x["importance"] == 5][0]["id"]
    db.save_canvas(a, "bmc", {"revenue_streams": "subscription",
                              "customer_segments": "dorm students"}, "v1", "first")
    db.add_reflection(a, {"student_name": "Ana", "round": 1, "expected": "ok"})
    db.add_reflection(a, {"student_name": "Ben", "round": 1,
                          "expected": "Most dorm students would want a weekly kit delivered",
                          "occurred": "Only a few cooked at all; most eat in the dining hall",
                          "differently": "Ask about the last time they cooked instead of "
                                         "whether they would like to cook more often"})
    # Round 2: changed canvas, an unchanged save, evidence (real + practice), experiment, pivot
    _at_round(gid, 2)
    db.save_canvas(a, "bmc", {"revenue_streams": "one-time kit $40",
                              "customer_segments": "dorm students"}, "v2", "price")
    db.save_canvas(a, "bmc", {"revenue_streams": "one-time kit $40",
                              "customer_segments": "dorm students"}, "v3", "resave")
    logic.log_evidence(a, "4 described binning food last week",
                       "Customer description of past behavior", "hall B", "past behavior",
                       assumption_id=aid, direction="Supports")
    logic.log_evidence(a, "Persona said yes", "Founder opinion", "AI", "practice",
                       origin="AI practice")
    ok, _m, eid = logic.purchase_experiment(
        a, content.EXPERIMENT_CARD_MAP["Preorder"], aid,
        "We believe 20% of dorm students will prepay", "deposits", ">=8", "<=3", "rule",
        predicted_outcome="Supported", confidence=70, success_value=8, failure_value=3,
        higher_is_better=True, request_key="wr1")
    assert ok
    logic.record_experiment_result(a, eid, observed_value=2, observed_n=52,
                                   result_text="2 of 52 prepaid", learned="price too high",
                                   decision="pivot")
    logic.log_mini_pivot(a, "prepay at $40", "only 2 of 52 prepaid", "test a $15 kit")
    _at_round(gid, 3)
    for t in tids:
        logic.finalize_round_result(t, 1)
        logic.finalize_round_result(t, 2)
    db.end_request()
    return gid, tids, aid


def test_items_are_stamped_and_grouped_by_round(game):
    gid, tids, _aid = game
    items = report.work_items(tids[0])
    rounds = report.by_round(items)
    assert set(rounds) >= {1, 2}
    assert {i["kind"] for i in rounds[1].values() for i in i} >= {"canvas", "assumption"}
    assert {"canvas", "evidence", "experiment", "pivot"} <= set(rounds[2])


def test_substantial_filter(game):
    gid, tids, _aid = game
    items = report.work_items(tids[0])
    canv = {i["version"]: i for i in items if i["kind"] == "canvas"}
    assert canv[1]["substantial"]             # first draft, 2 blocks filled
    assert canv[2]["substantial"]             # changed revenue streams
    assert not canv[3]["substantial"]         # identical re-save
    ev = {i["title"]: i for i in items if i["kind"] == "evidence"}
    assert ev["4 described binning food last week"]["substantial"]
    assert not ev["Persona said yes"]["substantial"]          # AI practice
    assums = {i["title"]: i for i in items if i["kind"] == "assumption"}
    assert assums["Students will prepay a cooking kit"]["substantial"]
    assert not assums["Minor idea"]["substantial"]


def test_canvas_diff_reports_before_and_after():
    d = report.canvas_diff({"revenue_streams": "a", "channels": "x"},
                           {"revenue_streams": "b", "key_partners": "p"}, "bmc")
    by = {x["key"]: x for x in d}
    assert by["revenue_streams"]["change"] == "edited"
    assert by["revenue_streams"]["before"] == "a" and by["revenue_streams"]["after"] == "b"
    assert by["channels"]["change"] == "removed"
    assert by["key_partners"]["change"] == "added"
    # block order follows the canvas definition
    order = [b[0] for b in content.BMC_BLOCKS]
    assert [x["key"] for x in d] == sorted((x["key"] for x in d), key=order.index)


def test_journal_privacy_in_team_report(game):
    gid, tids, _aid = game
    team_md = report.to_markdown(report.build_report(tids[0], "team"))
    inst_md = report.to_markdown(report.build_report(tids[0], "instructor"))
    assert "dining hall" not in team_md and "Ben" in team_md       # who, not what
    assert "dining hall" in inst_md
    assert "Journal participation" in inst_md


def test_timeline_has_a_row_per_round(game):
    gid, tids, _aid = game
    items = report.work_items(tids[0])
    rows = report.timeline_rows(tids[0], items, [1, 2, 3])
    assert [r["Round"] for r in rows] == ["Round 1", "Round 2", "Round 3 (current)"]
    assert rows[1]["🗺️ Canvas"] == "1 (+1)"     # v2 counted, v3 minor


def test_team_and_instructor_reports(game):
    gid, tids, _aid = game
    team = report.build_report(tids[0], "team")
    inst = report.build_report(tids[0], "instructor")
    tmd, imd = report.to_markdown(team), report.to_markdown(inst)
    for md in (tmd, imd):
        assert "At a glance" in md and "Key learning" in md and "Round by round" in md
        assert "We believe 20% of dorm students will prepay" in md
        assert "Refuted" in md                                   # settled by the experiment
        assert "test a $15 kit" in md                            # the pivot
        assert "Persona said yes" not in md                      # practice isn't substantial
    assert "Instructor notes" in imd and "Coaching guidance" in imd and "Your follow-ups" in imd
    assert "Instructor notes" not in tmd and "Open risks" in tmd
    assert "Feedback: what's working" in tmd and "Your follow-ups" not in tmd
    # Round-limited report keeps whole-record highlights but lists only that round
    r1 = report.to_markdown(report.build_report(tids[0], "team", [1]))
    assert "### Round 2" not in r1 and "### Round 1" in r1


def test_renderers_escape_user_text(game):
    gid, tids, aid = game
    b = tids[1]
    db.add_assumption(b, "<script>alert(1)</script> customers will pay", importance=5)
    db.end_request()
    rep = report.build_report(b, "instructor")
    h = report.to_html(rep)
    assert "<script>alert(1)</script>" not in h and "&lt;script&gt;" in h
    assert report.to_text(rep).startswith("BETA")


def test_cohort_zip_has_both_formats(game):
    gid, tids, _aid = game
    data = report.cohort_zip(tids, "instructor")
    names = zipfile.ZipFile(io.BytesIO(data)).namelist()
    assert len(names) == 2 * len(tids)
    assert any(n.endswith(".html") for n in names) and any(n.endswith(".md") for n in names)


# ---- headless page renders ------------------------------------------------- #
def _run(state, setup=None):
    at = AppTest.from_file(os.path.join(ROOT, "app.py"), default_timeout=60)
    for k, v in state.items():
        at.session_state[k] = v
    at.run()
    if setup:
        setup(at)
        at.run()
    return at


@pytest.mark.parametrize("mode", ["coach", "team", "round", "reports"])
def test_work_review_modes_render(game, mode):
    gid, tids, _aid = game
    at = _run({"role": "instructor", "instructor_ok": True, "instr_page": "Work Review",
               "active_game_id": gid, "wr_mode": mode, "wr_minor": True})
    assert not at.exception, at.exception


def test_work_review_sends_team_report_to_inbox(game):
    gid, tids, _aid = game
    n0 = len(db.list_messages(tids[0]))
    at = _run({"role": "instructor", "instructor_ok": True, "instr_page": "Work Review",
               "active_game_id": gid, "wr_mode": "reports",
               "wr_rep_team": tids[0]})
    at.button(key=f"wr_send_{tids[0]}").click().run()
    assert not at.exception
    db.end_request()
    msgs = db.list_messages(tids[0])
    assert len(msgs) == n0 + 1
    assert "Instructor notes" not in msgs[0]["body"]


def test_team_report_page_renders(game):
    gid, tids, _aid = game
    at = _run({"role": "student", "team_id": tids[0], "student_page": "Team Report"})
    assert not at.exception, at.exception
    assert any("At a glance" in m.value for m in at.markdown)


# ---- coaching + navigation (2026-12-07, second revision) ------------------ #
import guidance  # noqa: E402


def test_coaching_names_specific_strengths_and_growth(game):
    gid, tids, _aid = game
    c = guidance.coaching(tids[0])
    text = " ".join(c["strengths"])
    assert "refuted" in text.lower()                       # learned from a failed test
    assert any("prediction" in s.lower() for s in c["strengths"])
    assert c["questions"] and len(c["next_steps"]) <= 3
    for g in c["growth"]:
        assert g["try"] and 1 <= g["severity"] <= 3
    # Beta has an untested importance-5 assumption from Round 1 → flagged with a 'try'
    b = guidance.coaching(tids[1])
    assert any("hasn't been tested" in g["text"] for g in b["growth"])
    assert b["attention"]["level"] in ("Watch", "Needs attention")
    assert any("cheapest way" in q for q in b["questions"])


def test_feedback_draft_and_team_wording_name_no_member(game):
    gid, tids, _aid = game
    team = db.get_team(tids[0])
    c = guidance.coaching(tids[0])
    subj, body = guidance.feedback_draft(team, c, signature="Dr. S")
    assert subj.startswith(guidance.FEEDBACK_SUBJECT)
    assert "WHAT'S WORKING" in body and "NEXT STEPS" in body and body.rstrip().endswith("Dr. S")
    jg = [g for g in c["growth"] if g["key"] == "journal"]
    if jg:                              # instructor text names the member, team text doesn't
        assert "Ana" in jg[0]["text"] or "Ben" in jg[0]["text"]
        assert "Ana" not in jg[0]["team_text"] and "Ben" not in jg[0]["team_text"]
        assert "Ana" not in body.split("WHAT TO STRENGTHEN")[1].split("QUESTIONS")[0]


def test_director_todo_points_to_pages(game):
    gid, tids, _aid = game
    todo = guidance.director_todo(db.list_teams(gid), 3)
    assert todo and all(t["page"] for t in todo)
    assert todo == sorted(todo, key=lambda t: t["priority"])
    assert any(t["page"] == "Evidence Review" for t in todo)        # pending experiment item


def test_student_path_orders_and_ends_with_commit(game):
    gid, tids, _aid = game
    team = db.get_team(tids[0])
    steps = guidance.student_path(team, 3)
    assert steps[-1]["kind"] == "commit"
    assert [s["n"] for s in steps] == list(range(1, len(steps) + 1))
    assert sum(1 for s in steps if s["next"]) <= 1
    carried = [i for i, s in enumerate(steps) if s["carried"]]
    if carried:
        assert max(carried) < min(i for i, s in enumerate(steps) if not s["carried"])
    assert any("members" in (s.get("detail") or "") for s in steps)  # per-member journal


def test_coaching_send_and_student_sees_it(game):
    gid, tids, _aid = game
    tid = tids[1]
    at = _run({"role": "instructor", "instructor_ok": True, "instr_page": "Work Review",
               "active_game_id": gid, "wr_mode": "team", "wr_team": tid})
    assert not at.exception, at.exception
    at.button(key=f"wr_fb_send_{tid}").click().run()
    assert not at.exception
    db.end_request()
    assert guidance.feedback_sent_this_round(tid, 3)
    st_at = _run({"role": "student", "team_id": tid, "student_page": "Round Briefing"})
    assert not st_at.exception, st_at.exception
    assert any("Feedback from your instructor" in e.label for e in st_at.expander)
    assert any("path through Round 3" in e.label for e in st_at.expander)


def test_overview_button_opens_team(game):
    gid, tids, _aid = game
    at = _run({"role": "instructor", "instructor_ok": True, "instr_page": "Work Review",
               "active_game_id": gid, "wr_mode": "coach"})
    at.button(key=f"wr_open_{tids[0]}").click().run()
    assert not at.exception
    assert at.session_state["wr_mode"] == "team" and at.session_state["wr_team"] == tids[0]
    at.button(key="wr_next").click().run()
    assert at.session_state["wr_team"] == tids[1]


def test_director_home_todo_and_strip(game):
    gid, tids, _aid = game
    at = _run({"role": "instructor", "instructor_ok": True, "instr_page": "🏠 Start here",
               "active_game_id": gid})
    assert not at.exception, at.exception
    assert any("What needs you now" in m.value for m in at.markdown)
    at.button(key="todo_0").click().run()
    assert not at.exception
    assert at.session_state["instr_page"] != "🏠 Start here"
    at.button(key="dstrip_home").click().run()
    assert at.session_state["instr_page"] == "🏠 Start here"


def test_student_strip_home_and_todo_buttons(game):
    gid, tids, _aid = game
    at = _run({"role": "student", "team_id": tids[0], "student_page": "Canvases"})
    assert not at.exception, at.exception
    at.button(key="nextstrip_home").click().run()
    assert at.session_state["student_page"] == "Round Briefing"
