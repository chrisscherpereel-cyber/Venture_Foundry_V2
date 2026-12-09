"""Changes from the student review of rounds 1–3 (2026-12-09):

1. AI log: Ctrl+Enter must not submit; a failed submit keeps what was typed; a
   successful one clears the text.
2. Canvases: a visible "saved / done for this round" cue after saving.
3. Evidence Ledger: every field resets after an item is logged.
4. Founder & Opportunity: opportunity territory comes before the founder card.
5. Decision Journal: switching student never shows the previous student's text.
6. AI log: "Which AI" / "How did you use it" start at the team's last choice.
7. AI log: fuller audit questions and answer wording.
8. Candidate ventures: "Venture name and one-line description".
"""
import datetime
import os
import sys
import tempfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("VF_DB_PATH", os.path.join(tempfile.mkdtemp(), "test.db"))

import content  # noqa: E402
import db       # noqa: E402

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


@pytest.fixture(scope="module")
def game():
    _reset_storage()
    db.end_request()
    db.init_db()
    gid = db.list_games()[0]["id"]
    db.set_active_game(gid)
    db.set_setting("strict_round_mode", "0")
    code = db.create_team("Alpha", evidence_credits=40, game_id=gid)
    tid = db.get_team_by_code(code)["id"]
    db.set_game_rosters(gid, {tid: [{"name": "Ada Lovelace"}, {"name": "Alan Turing"}]})
    db.set_game_round(gid, 3)      # canvases + Evidence Ledger open in Round 3
    db.end_request()
    return gid, tid


def _student(tid, page, **extra):
    at = AppTest.from_file(os.path.join(ROOT, "app.py"), default_timeout=60)
    at.session_state["role"] = "student"
    at.session_state["team_id"] = tid
    at.session_state["student_page"] = page
    for k, v in extra.items():
        at.session_state[k] = v
    at.run()
    assert not at.exception, at.exception
    return at


def _source(name):
    return open(os.path.join(ROOT, name), encoding="utf-8").read()


# 1 ------------------------------------------------------------------------ #
def test_ai_log_form_does_not_submit_on_enter_or_lose_text():
    src = _source("views_student.py")
    assert 'st.form(f"ai_full_{key}", clear_on_submit=False, enter_to_submit=False)' in src


def test_ai_log_failed_submit_keeps_text_and_success_clears_it(game):
    gid, tid = game
    at = _student(tid, "AI Assist Log")
    keys = [ta.key for ta in at.text_area if ta.key and ta.key.startswith("af_p_")]
    assert keys, "AI log form not found on the AI Assist Log page"
    k = keys[0].removeprefix("af_p_")
    n0 = len(db.list_ai_logs(tid))
    at.text_area(key=f"af_p_{k}").input("List risks for a meal-kit startup")
    [b for b in at.button if b.label == "Log AI use"][0].click().run()   # response missing
    assert any("required" in e.value for e in at.error)
    assert at.text_area(key=f"af_p_{k}").value == "List risks for a meal-kit startup"
    at.text_area(key=f"af_o_{k}").input("Students won't pay more than $10 a week.")
    [b for b in at.button if b.label == "Log AI use"][0].click().run()
    assert not at.exception
    db.end_request()
    assert len(db.list_ai_logs(tid)) == n0 + 1
    assert not at.text_area(key=f"af_p_{k}").value


def test_ai_log_verified_needs_a_real_world_check(game):
    gid, tid = game
    at = _student(tid, "AI Assist Log")
    k = [ta.key for ta in at.text_area if ta.key and ta.key.startswith("af_p_")][0][5:]
    n0 = len(db.list_ai_logs(tid))
    at.text_area(key=f"af_p_{k}").input("Estimate the market size")
    at.text_area(key=f"af_o_{k}").input("There are 2 million potential customers.")
    at.selectbox(key=f"af_s_{k}").select("Verified")
    [b for b in at.button if b.label == "Log AI use"][0].click().run()
    db.end_request()
    assert len(db.list_ai_logs(tid)) == n0
    assert any("Verified" in e.value for e in at.error)


# 6 ------------------------------------------------------------------------ #
def test_ai_log_starts_at_last_model_and_use(game):
    gid, tid = game
    db.add_ai_log(tid, {"round": 3, "tool_area": "Other", "ai_model": "Claude (Anthropic)",
                        "use_type": "Critique or check our work", "prompt": "p",
                        "ai_output": "o", "status": "Unverified"})
    db.end_request()
    at = _student(tid, "AI Assist Log")
    k = [ta.key for ta in at.text_area if ta.key and ta.key.startswith("af_p_")][0][5:]
    assert at.selectbox(key=f"af_model_{k}").value == "Claude (Anthropic)"
    assert at.selectbox(key=f"af_use_{k}").value == "Critique or check our work"


# 7 ------------------------------------------------------------------------ #
def test_ai_audit_questions_are_full_questions(game):
    gid, tid = game
    at = _student(tid, "AI Assist Log")
    labels = [sb.label for sb in at.selectbox]
    for q, _help in content.AI_AUDIT_QUESTIONS.values():
        assert q in labels
    assert "Is the AI assuming" in content.AI_AUDIT_QUESTIONS["a"][0]
    assert "How will YOU check" in content.AI_AUDIT_QUESTIONS["v"][0]
    # every stored option has on-screen wording (old logs still read correctly)
    for opts in (content.AI_AUDIT_ASSUMPTIONS, content.AI_AUDIT_UNSUPPORTED,
                 content.AI_DATA_SOURCES, content.AI_VERIFY_METHODS, content.AI_STATUS_OPTIONS):
        assert all(o in content.AI_AUDIT_DISPLAY for o in opts)


# 2 ------------------------------------------------------------------------ #
def test_canvas_save_shows_done_cue(game):
    gid, tid = game
    at = _student(tid, "Canvases")
    btn = [b for b in at.button if b.label.startswith("Save new")]
    assert btn, "no canvas save button"
    btn[0].click().run()
    assert not at.exception
    assert any("Saved Customer Profile version 1" in s.value for s in at.success)
    assert any("Canvas work for Round 3 is done" in s.value for s in at.success)
    db.end_request()
    at2 = _student(tid, "Canvases")
    sel = [sb for sb in at2.selectbox if sb.label == "Canvas type"][0]
    assert any(o.startswith("✅") for o in sel.options)


# 3 ------------------------------------------------------------------------ #
def test_evidence_form_resets_every_field_after_logging(game):
    gid, tid = game
    at = _student(tid, "Evidence Ledger")
    at.text_input(key="ev_desc").input("5 of 8 parents timed a 14-minute recipe search")
    at.text_input(key="ev_src").input("8 working parents, Flagstaff")
    at.text_input(key="ev_just").input("Observed and timed while they searched")
    at.text_input(key="ev_lim").input("Small sample")
    at.number_input(key="ev_n").set_value(8)
    at.date_input(key="ev_date").set_value(datetime.date(2026, 11, 30))
    at.selectbox(key="ev_type").select_index(3)
    dims = [r for r in at.radio if r.key and r.key.startswith("ev_dim_")]
    for r in dims:
        r.set_value(r.options[1])
    at.run()
    [b for b in at.button if b.label == "Log evidence"][0].click().run()
    assert not at.exception
    assert not at.text_input(key="ev_desc").value
    assert not at.text_input(key="ev_src").value
    assert not at.text_input(key="ev_lim").value
    assert at.number_input(key="ev_n").value == 0
    assert at.selectbox(key="ev_type").index == 0
    assert at.date_input(key="ev_date").value != datetime.date(2026, 11, 30)
    for r in [r for r in at.radio if r.key and r.key.startswith("ev_dim_")]:
        assert r.index == 0


# 4 ------------------------------------------------------------------------ #
def test_territory_before_founder_card(game):
    gid, tid = game
    at = _student(tid, "Founder & Opportunity")
    heads = [m.value for m in at.markdown]
    i_t = next(i for i, v in enumerate(heads) if "Opportunity territory" in v)
    i_c = next(i for i, v in enumerate(heads) if "Your founder card" in v)
    assert i_t < i_c


# 5 ------------------------------------------------------------------------ #
def test_journal_switching_student_clears_fields(game):
    gid, tid = game
    at = _student(tid, "Decision Journal")
    names = [sb for sb in at.selectbox if sb.label == "Your name"][0]
    names.select("Ada Lovelace").run()
    ada = [ta for ta in at.text_area if ta.key and ta.key.startswith("jr_expected_")][0]
    ada.input("Ada expected strong demand from dorm students").run()
    assert "ada_lovelace" in ada.key
    [sb for sb in at.selectbox if sb.label == "Your name"][0].select("Alan Turing").run()
    assert not at.exception
    alan = [ta for ta in at.text_area if ta.key and ta.key.startswith("jr_expected_")][0]
    assert "alan_turing" in alan.key
    assert not alan.value


# 8 ------------------------------------------------------------------------ #
def test_venture_label():
    src = _source("views_student.py")
    assert '"Venture name and one-line description"' in src
    assert "Venture name / one-line description" not in src
