"""Founder cards and opportunity territories are assigned at random — team 1 must not
always get the same territory — with no repeats in a section until every territory
has been used, and territories other teams in the section hold going last."""
import os
import random
import sys
import tempfile

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("VF_DB_PATH", os.path.join(tempfile.mkdtemp(), "test.db"))

import content  # noqa: E402
import db       # noqa: E402
import logic    # noqa: E402

TERR = content.OPPORTUNITY_TERRITORIES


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


@pytest.fixture()
def fresh():
    _reset_storage()
    db.end_request()
    db.init_db()
    gid = db.list_games()[0]["id"]
    db.set_active_game(gid)
    return gid


def test_shuffle_has_no_repeats_until_pool_used():
    picks = logic.shuffled_assignments(len(TERR), TERR, rng=random.Random(1))
    assert sorted(picks) == sorted(TERR)
    more = logic.shuffled_assignments(len(TERR) + 3, TERR, rng=random.Random(2))
    assert len(set(more[:len(TERR)])) == len(TERR)


def test_shuffle_order_varies_with_the_draw():
    firsts = {logic.shuffled_assignments(3, TERR, rng=random.Random(s))[0] for s in range(40)}
    assert len(firsts) > 3


def test_shuffle_puts_taken_items_last():
    taken = set(TERR[:3])
    picks = logic.shuffled_assignments(len(TERR) - 3, TERR, avoid=taken, rng=random.Random(3))
    assert not taken & set(picks)


def test_quick_setup_first_team_territory_is_not_fixed(fresh):
    firsts, cards = set(), set()
    for _ in range(8):
        created = logic.quick_setup_teams(4, "Standard", "distinct", None, "varied", "T",
                                          clear_existing=True)
        firsts.add(created[0]["territory"])
        assert len({c["territory"] for c in created}) == 4          # distinct in section
        t1 = [t for t in db.list_teams() if t["name"] == "T 1"][0]
        cards.add(db.get_founder_card(t1["id"]).get("name"))
    assert len(firsts) > 1, "Team 1 got the same territory every time"
    assert len(cards) > 1, "Team 1 got the same founder card every time"


def test_quick_setup_same_mode_without_choice_is_random_and_shared(fresh):
    shared = set()
    for _ in range(8):
        created = logic.quick_setup_teams(3, "Standard", "same", None, "balanced", "S",
                                          clear_existing=True)
        assert len({c["territory"] for c in created}) == 1
        shared.add(created[0]["territory"])
    assert len(shared) > 1


def test_quick_setup_adding_teams_avoids_territories_in_use(fresh):
    first = logic.quick_setup_teams(3, "Standard", "distinct", None, "balanced", "A")
    used = {c["territory"] for c in first}
    more = logic.quick_setup_teams(len(TERR) - 3, "Standard", "distinct", None,
                                   "balanced", "B")
    assert not used & {c["territory"] for c in more}


def test_roster_import_is_random_per_section(fresh):
    parsed = [{"game": "MGT 1", "teams": [{"label": f"Team {i}", "members": []}
                                          for i in range(1, 5)]}]
    firsts = set()
    for _ in range(6):
        summ = logic.import_roster(parsed, "Standard", "distinct", "varied")
        gid = summ["details"][0]["game_id"]
        teams = sorted(db.list_teams(gid), key=lambda t: t["name"])
        terr = [t["opportunity"] for t in teams]
        assert len(set(terr)) == len(terr)
        firsts.add(terr[0])
    assert len(firsts) > 1


def test_manual_add_form_starts_on_a_random_pick(fresh):
    AppTest = pytest.importorskip("streamlit.testing.v1").AppTest
    seen = set()
    for _ in range(8):
        at = AppTest.from_file(os.path.join(ROOT, "app.py"), default_timeout=60)
        at.session_state["role"] = "instructor"
        at.session_state["instructor_ok"] = True
        at.session_state["instr_page"] = "Team Setup"
        at.run()
        assert not at.exception, at.exception
        sb = [s for s in at.selectbox if s.label == "Opportunity territory"]
        assert sb
        seen.add(sb[0].value)
    assert len(seen) > 1
