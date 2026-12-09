"""
views_instructor.py — Venture Foundry Director (instructor) console.

Like the student views, every screen has a "How this page works" panel and every
input carries a hover-help (ⓘ) tooltip so a first-time instructor can run the
whole simulation without a separate manual.
"""

import json
import random
from datetime import datetime, date, time

import streamlit as st

import db
import content
import logic


def _guide(what, steps=None, terms=None, expanded=False):
    """Plain-language 'How this page works' panel (see student views for details)."""
    with st.expander("ℹ️ How this page works", expanded=expanded):
        st.markdown(what)
        if steps:
            st.markdown("**What to do here**")
            st.markdown("\n".join(f"{i+1}. {s}" for i, s in enumerate(steps)))
        if terms:
            st.markdown("**Key terms**")
            st.markdown("\n".join(f"- **{t}** — {d}" for t, d in terms))


# --------------------------------------------------------------------------- #
# Sticky expander — Streamlit collapses an expander back to its default state on
# every rerun, so a selectbox/radio/button inside one snaps it shut. These helpers
# remember the open state in session_state and re-open it whenever a control inside
# is used (each such control passes on_change/on_click=_keep_open).
# --------------------------------------------------------------------------- #
def _keep_open(state_key):
    st.session_state[state_key] = True


def _sticky_expander(title, state_key, default=False):
    return st.expander(title, expanded=st.session_state.get(state_key, default))


def _ai_feedback_settings():
    """Optional bring-your-own-key AI comment. Deterministic feedback is always on;
    this only ADDS a richer comment when a key is supplied, and costs nothing otherwise."""
    cfg = logic.get_ai_config()
    title = "🤖 Optional AI feedback (bring your own key)"
    title += " · ON" if logic.ai_available() else " · off"
    _ok = "ai_fb_open"
    with _sticky_expander(title, _ok):
        st.caption("The simulation's feedback is always generated for free without any AI. This "
                   "adds an optional **richer AI comment** to feedback emails using a **free-tier "
                   "key you supply** (Groq or Google Gemini both have no-cost tiers). Leave it "
                   "off and everything still works — nothing depends on it.")
        provs = list(logic.AI_PROVIDERS.keys())
        prov = st.selectbox("Provider", provs,
                            index=provs.index(cfg["provider"]),
                            format_func=lambda k: logic.AI_PROVIDERS[k]["label"],
                            key="ai_prov_sel", on_change=_keep_open, args=(_ok,))
        pinfo = logic.AI_PROVIDERS[prov]
        _dm = pinfo["model"]
        _dm_note = (" (auto-tracks Google's current Flash model — never goes stale)"
                    if _dm.endswith("-latest") else "")
        st.caption(f"Get a free key: {pinfo['keys_url']}  ·  Default model: **{_dm}**{_dm_note}. "
                   "Leave the Model box on the default unless you need a specific version.")
        # When the provider changes, default the model/base to that provider's values
        # (per-provider widget keys keep each provider's fields independent).
        same = (prov == cfg["provider"])
        key = st.text_input("API key", value=(cfg["key"] if same else ""), type="password",
                            key=f"ai_key_{prov}", on_change=_keep_open, args=(_ok,),
                            help="Stored with the game settings. Use a free-tier key; treat it "
                                 "like a password.")
        c1, c2 = st.columns(2)
        model = c1.text_input("Model", value=(cfg["model"] if same else pinfo["model"]),
                              key=f"ai_model_{prov}", on_change=_keep_open, args=(_ok,),
                              help=f"Default for this provider: {pinfo['model']}")
        base = c2.text_input("Base URL (OpenAI-compatible only)",
                             value=(cfg["base"] if same else pinfo["base"]),
                             key=f"ai_base_{prov}", on_change=_keep_open, args=(_ok,))
        enabled = st.checkbox("Enable AI comments", value=(cfg["enabled"] if same else False),
                              key=f"ai_en_{prov}", on_change=_keep_open, args=(_ok,))
        st.caption("⚠️ When enabled, the team's summary metrics are sent to the provider to "
                   "generate the comment. Don't include student names; free tiers have rate limits.")
        b1, b2 = st.columns(2)
        if b1.button("Save AI settings", on_click=_keep_open, args=(_ok,)):
            logic.set_ai_config(provider=prov, enabled=enabled, key=key, model=model, base=base)
            st.success("Saved.")
            st.rerun()
        if b2.button("Test key", on_click=_keep_open, args=(_ok,)):
            logic.set_ai_config(provider=prov, enabled=True, key=key, model=model, base=base)
            ok, msg = logic.ai_test_key()
            (st.success if ok else st.error)(msg)


def _ai_comment_button(team_id, key, round_no=None, keep_open_key=None):
    """Show an 'add AI comment' button (only when configured); returns the comment text
    to append, or None. Caches per team/round in session so it isn't re-fetched."""
    if not logic.ai_available():
        return None
    cache = st.session_state.setdefault("_ai_comments", {})
    ck = (team_id, round_no or db.current_round())
    _btn_kw = {"on_click": _keep_open, "args": (keep_open_key,)} if keep_open_key else {}
    if st.button("✨ Add AI comment", key=f"aicmt_{key}",
                 help="Generate a richer comment with your configured AI key.", **_btn_kw):
        with st.spinner("Asking the AI…"):
            txt = logic.ai_round_comment(team_id, round_no)
        if txt:
            cache[ck] = txt
        else:
            st.warning("No AI comment (check your key in Round Control → AI feedback).")
    return cache.get(ck)


def _mail_settings():
    """Director control over the two mail tracks and how each is sent."""
    _ok = "mail_open"
    with _sticky_expander("✉️ Team mail — Foundry note + Managing Partner note", _ok):
        st.caption("Two messages can go to each team's Inbox after a round: a **deterministic "
                   "venture review from Venture Foundry** (always available) and an **optional "
                   "personal note from the Managing Partner (Vera Sloan)** written by AI (needs a "
                   "key in AI feedback above). Choose whether each **auto-sends when the round "
                   "advances** or waits for you to send it manually per team.")
        c1, c2 = st.columns(2)
        with c1:
            st.markdown("**Venture Foundry note** (deterministic)")
            f_auto = st.radio("Send this note…", ["Manually (I click send)", "Automatically on advance"],
                              index=1 if logic.mail_auto("foundry") else 0, key="mail_foundry_mode",
                              on_change=_keep_open, args=(_ok,))
        with c2:
            st.markdown("**Managing Partner note** (AI)")
            if logic.ai_available():
                m_auto = st.radio("Send this note… ", ["Manually (I click send)", "Automatically on advance"],
                                  index=1 if logic.mail_auto("mp") else 0, key="mail_mp_mode",
                                  on_change=_keep_open, args=(_ok,))
            else:
                m_auto = "Manually (I click send)"
                st.caption("➕ Add an AI key in **AI feedback** above to enable the Managing "
                           "Partner note.")
        if st.button("Save mail settings", on_click=_keep_open, args=(_ok,)):
            logic.set_mail_auto("foundry", f_auto.startswith("Automatically"))
            logic.set_mail_auto("mp", m_auto.startswith("Automatically"))
            st.success("Mail settings saved.")
            st.rerun()

        st.divider()
        st.markdown("**Send now** (manual) — for the round the cohort is currently on")
        teams = db.list_teams()
        rnd = db.current_round()
        s1, s2 = st.columns(2)
        if s1.button(f"📨 Send Foundry notes · Round {rnd}", disabled=not teams,
                     on_click=_keep_open, args=(_ok,)):
            for t in teams:
                logic.send_foundry_feedback(t["id"], rnd)
            st.success(f"Foundry venture-review notes sent to {len(teams)} team(s).")
        mp_disabled = not (teams and logic.ai_available())
        if s2.button(f"📨 Send Managing Partner notes · Round {rnd}", disabled=mp_disabled,
                     on_click=_keep_open, args=(_ok,),
                     help=None if logic.ai_available() else "Configure an AI key first."):
            queued = logic.send_managing_partner_notes_async(
                [t["id"] for t in teams], rnd, db.active_game_id())
            if queued:
                st.success(f"Writing Managing Partner notes for {queued} team(s) in the "
                           "background — they'll appear in each team's Inbox over the next "
                           "few minutes.")
            else:
                st.info("Managing Partner notes for this round are already being written.")
        _mp = logic.mp_job_status(db.active_game_id(), rnd)
        if _mp:
            st.caption(f"Managing Partner notes · Round {rnd}: {_mp}")
        if logic.mp_job_interrupted(db.active_game_id(), rnd) and logic.ai_available():
            st.warning("The Managing Partner notes job for this round was interrupted (the app "
                       "probably restarted). Resuming skips teams that already have their note.")
            if st.button("▶️ Resume Managing Partner notes", key=f"mp_resume_{rnd}"):
                logic.send_managing_partner_notes_async(
                    [t["id"] for t in teams], rnd, db.active_game_id())
                st.rerun()


def _pre_advance_checklist_ui(round_no):
    """A 'before you advance' checklist so nothing is forgotten on a manual advance."""
    chk = logic.pre_advance_checklist(round_no)
    with st.expander(f"✅ Before you advance — Round {chk['round']} checklist "
                     f"({chk['done']}/{chk['total']} ready)",
                     expanded=not chk["all_ok"]):
        st.caption("These are reminders, not hard blocks — you can advance whenever you want. "
                   "They just help make sure nothing for this round is left undone.")
        for it in chk["items"]:
            icon = "✅" if it["ok"] else "⬜"
            st.markdown(f"{icon} **{it['label']}** — {it['detail']}")
        if chk["all_ok"]:
            st.success("Everything's handled — good to advance.")


# --------------------------------------------------------------------------- #
# Start here — a first-run control center + setup wizard
# --------------------------------------------------------------------------- #
def _goto_page(page):
    """Navigate the Director console to `page` (used by shortcut buttons)."""
    st.session_state["instr_page"] = page


def _automation_toggle():
    """The one-switch 'run it for me' automation bundle for first-timers."""
    on = logic.recommended_automation_on()
    extra = " plus the Managing Partner's AI note" if logic.ai_available() else ""
    st.caption("**Run it for me (recommended for first-timers).** When on, each time you advance "
               "the round the app automatically **scores every team**, **issues a market event** "
               "aimed at each team's biggest untested risk, **decides pending pivots** by "
               f"recommendation, and **emails the Foundry venture review**{extra}. You keep final "
               "say — override anything on the individual pages.")
    new = st.toggle("Run it for me — automate scoring, events, pivots & feedback on advance",
                    value=on, key="auto_bundle")
    if new != on:
        logic.set_recommended_automation(new)
        st.success("Automation enabled — you can mostly just click Advance each week."
                   if new else "Automation off — you're in full manual control.")
        st.rerun()
    st.caption("💡 For fully hands-off advancing, also set date/times per round on "
               "**Schedule & Timing** — the round then advances on its own.")


def _setup_wizard(gid):
    st.markdown("### 👋 Let's get your game running — four quick steps")
    st.caption("You only do this once per game. After you add teams, this page becomes your "
               "week-to-week control center.")
    game = db.get_game(gid)

    with st.container(border=True):
        st.markdown("**1 · Name this game**")
        name = st.text_input("Game name", value=(game["name"] if game else "Game 1"),
                             key="wiz_name", label_visibility="collapsed")
        if st.button("Save name", key="wiz_savename"):
            db.rename_game(gid, name)
            st.success("Saved.")
            st.rerun()

    with st.container(border=True):
        st.markdown("**2 · Add teams** — pick the easier path for you")
        c1, c2 = st.columns(2)
        with c1:
            st.markdown("_Have a class roster?_")
            st.button("📥 Import a roster (.xlsx / .csv)", key="wiz_import",
                      on_click=_goto_page, args=("Team Setup",),
                      help="Upload a class contact list; the app builds games and teams for you.")
        with c2:
            st.markdown("_Just want teams now?_")
            n = st.number_input("Number of teams", 1, 40, 5, key="wiz_n")
            diff = st.selectbox("Difficulty", content.DIFFICULTY_ORDER,
                                index=content.DIFFICULTY_ORDER.index("Standard"), key="wiz_diff",
                                help="Sets starting resources; every team is equal.")
            if st.button("⚡ Create balanced teams", key="wiz_quick", type="primary"):
                created = logic.quick_setup_teams(int(n), diff)
                st.success(f"Created {len(created)} balanced teams at {diff} difficulty.")
                st.rerun()

    with st.container(border=True):
        st.markdown("**3 · Rounds & schedule**")
        st.caption(f"Your game currently runs **{logic.total_rounds()} rounds**. Change the "
                   "count, auto-balance the curriculum, and (optionally) set advance date/times.")
        st.button("🗓️ Open Schedule & Timing", key="wiz_sched",
                  on_click=_goto_page, args=("Schedule & Timing",))

    with st.container(border=True):
        st.markdown("**4 · How much should the app do for you?**")
        _automation_toggle()

    st.info("➕ **Next:** add teams above. As soon as a team exists, this page turns into your "
            "control center with the round status, checklist, and one-click Advance.")


def storage_banner():
    """Loud, always-visible warning when the app isn't on durable Neon Postgres."""
    s = db.storage_status()
    if s["neon"]:
        if not s["pooled"] or not s["sslmode_require"]:
            st.warning("Storage is Neon Postgres, but the connection string should use Neon's "
                       "**pooled** host (contains `-pooler`) with `sslmode=require`.")
        return
    if s["postgres"]:
        st.warning(f"Storage is Postgres, but not on Neon (host `{s['host']}`). If that's "
                   "intended, ignore this.")
        return
    st.error("⚠️ **Storage is a local SQLite file, not Postgres (Neon).** On Streamlit Community "
             "Cloud this file is erased when the app reboots, sleeps or is updated — student work "
             "can be lost. Fix: Streamlit Cloud → your app → **Settings → Secrets** → add a "
             "root-level line `DATABASE_URL = \"postgresql://…\"` with your Neon **pooled** "
             "connection string (`sslmode=require`), save, and reboot the app. To keep existing "
             "data, download a backup first (Backup & Restore) and restore it after the switch.")


def director_home():
    st.subheader("🏠 Start here")
    storage_banner()
    gid = db.active_game_id()
    teams = db.list_teams()
    if not teams:
        _setup_wizard(gid)
        return

    total = logic.total_rounds()
    cur = db.current_round()
    game = db.get_game(gid)
    st.markdown(f"#### {game['name'] if game else 'Your game'} · the week-to-week control center")
    backup_reminder()
    if logic.pin_is_default():
        st.error("🔓 The Director PIN is still the default. Anyone who knows it can open this "
                 "console — change it under **Round Control → Console settings**, or set "
                 "`VF_INSTRUCTOR_PIN` in the app's Secrets.")

    # ---- Status at a glance --------------------------------------------------
    committed = sum(1 for t in teams
                    if (db.get_commitment(t["id"], cur) or {}).get("committed"))
    m1, m2, m3, m4 = st.columns(4)
    m1.metric("Round", f"{cur} of {total}")
    m2.metric("Teams", len(teams))
    m3.metric("Committed this round", f"{committed}/{len(teams)}")
    m4.metric("Automation", "On" if logic.recommended_automation_on() else "Manual")

    nxt = logic.next_scheduled_advance()
    if nxt:
        st.caption(f"⏱️ Next automatic advance: Round {nxt[0]} at {nxt[1]}.")

    # ---- What needs you now (prioritized, one click to the right page) -------
    import views_review
    st.divider()
    views_review.director_todo_panel()

    # ---- The main action: advance -------------------------------------------
    st.divider()
    st.markdown("### ▶️ Advance the cohort")
    _pre_advance_checklist_ui(cur)
    if cur < total:
        ntitles = [t["title"] for t in logic.topics_for_round(cur + 1)]
        if ntitles:
            st.caption("Next round covers: **" + " + ".join(ntitles) + "**")
        if st.button(f"▶️ Advance to Round {cur + 1}", type="primary", key="home_advance",
                     help="Moves everyone forward, unlocks the next round's tools, and runs any "
                          "automation you've turned on."):
            res = logic.director_advance(cur + 1)
            msg = f"Advanced to Round {res['to']}."
            mail = res["mail"]
            if mail["foundry"] or mail["mp"]:
                msg += (f" Auto-sent {mail['foundry']} Foundry note(s)"
                        + (f"; writing {mail['mp']} Managing Partner note(s) in the background."
                           if mail["mp"] else "."))
            if res["autopilot"]:
                msg += " Auto-Director applied."
            st.success(msg)
            st.rerun()
    else:
        st.success(f"🏁 You're on the final round ({total}). Open Demo Day to run the finale.")

    # ---- Automation ----------------------------------------------------------
    st.divider()
    st.markdown("### ⚙️ How much the app does for you")
    _automation_toggle()

    # ---- Shortcuts -----------------------------------------------------------
    st.divider()
    st.markdown("### 🧭 Jump to…")
    st.caption("Everything else is optional. These are the pages most directors use.")
    g1, g2, g3 = st.columns(3)
    g1.button("👥 Teams", key="jt", on_click=_goto_page, args=("Team Setup",),
              help="Add, edit, or remove teams; preview welcome emails.")
    g2.button("🗓️ Schedule", key="js", on_click=_goto_page, args=("Schedule & Timing",),
              help="Rounds, curriculum order, advance times.")
    g3.button("🎛️ Round Control", key="jr", on_click=_goto_page, args=("Round Control",),
              help="Advance, mail settings, AI feedback, economy.")
    g4, g5, g6 = st.columns(3)
    g4.button("🏁 Score & feedback", key="jsc", on_click=_goto_page, args=("Round Scores",),
              help="Automated 0–100 grades; send each team its breakdown.")
    g5.button("🧭 Coach teams", key="jco", on_click=_goto_page, args=("Work Review",),
              help="Who needs attention, constructive feedback drafts, and every team's work "
                   "by round.")
    g6.button("🎤 Demo Day", key="jdd", on_click=_goto_page, args=("Demo Day",),
              help="Open the finale and set the investing rules.")


# --------------------------------------------------------------------------- #
# Auto-Director — automate scoring / events / pivots from team input, with override
# --------------------------------------------------------------------------- #
def auto_director():
    st.subheader("🤖 Auto-Director")
    _guide(
        "Let the app play Director. It reads what each team actually submitted this round "
        "(canvases, evidence, experiments, assumptions, auction, AI logs) and predicts their "
        "performance — turning that into suggested dashboard scores, a market event aimed at "
        "each team's biggest untested risk, and a recommended decision for any pending pivot. "
        "Nothing is final until you apply it: review the suggestions, override anything, then "
        "apply per team or all at once. You can also let it run automatically each time the "
        "round advances.",
        steps=[
            "Turn on the kinds of decisions you want automated.",
            "Click Compute suggestions to see predicted scores, events, and pivot calls.",
            "Override any value, then Apply per team — or Apply all suggestions.",
            "Optionally enable 'Run automatically on round advance'.",
        ],
        terms=[
            ("Predicted performance", "Scores the app derives from each team's submitted work."),
            ("Override", "Change any suggested value before it's applied — you have final say."),
            ("Auto-run on advance", "Apply enabled automation whenever the round moves forward."),
        ],
    )

    # ---- Automation settings ------------------------------------------------
    st.write("### Automation settings")
    s1, s2, s3 = st.columns(3)
    with s1:
        auto_scoring = st.checkbox("Auto scoring", value=logic.auto_flag("auto_scoring_on"),
                                   help="Predict dashboard scores from team input.")
        auto_events = st.checkbox("Auto events", value=logic.auto_flag("auto_events_on"),
                                  help="Issue a market event aimed at each team's biggest risk.")
    with s2:
        auto_pivots = st.checkbox("Auto pivots", value=logic.auto_flag("auto_pivots_on"),
                                  help="Decide pending pivot petitions by recommendation.")
        auto_feedback = st.checkbox("Auto feedback emails", value=logic.auto_flag("auto_feedback_on"),
                                    help="Send each team a venture-review email to their Inbox.")
    with s3:
        auto_run = st.checkbox("Run on advance",
                               value=logic.auto_flag("auto_run_on_advance", default=False),
                               help="Apply the enabled automation automatically whenever the "
                                    "round advances (manually or on schedule).")
    if st.button("Save automation settings"):
        logic.set_auto_flag("auto_scoring_on", auto_scoring)
        logic.set_auto_flag("auto_events_on", auto_events)
        logic.set_auto_flag("auto_pivots_on", auto_pivots)
        logic.set_auto_flag("auto_feedback_on", auto_feedback)
        logic.set_auto_flag("auto_run_on_advance", auto_run)
        st.success("Settings saved.")

    # ---- Tunable scoring weights -------------------------------------------
    with st.expander("⚖️ Scoring weights — tune how each dimension is scored"):
        st.caption("Each predicted score is the heuristic value × this weight (1.0 = default). "
                   "Set a dimension to 0 to ignore it, or above 1 to emphasize it. Changes "
                   "affect all predicted scores immediately.")
        weights = logic.get_score_weights()
        new_weights = {}
        wc = st.columns(2)
        for i, (dim, meaning) in enumerate(content.DASHBOARD_DIMENSIONS):
            with wc[i % 2]:
                new_weights[dim] = st.slider(dim, 0.0, 2.0, float(weights.get(dim, 1.0)), 0.1,
                                             help=meaning, key=f"wt_{dim}")
        b1, b2 = st.columns(2)
        if b1.button("Save weights"):
            logic.set_score_weights(new_weights)
            st.success("Scoring weights saved.")
            st.rerun()
        if b2.button("Reset weights to 1.0"):
            logic.set_score_weights(logic.default_score_weights())
            st.success("Weights reset.")
            st.rerun()

    teams = db.list_teams()
    if not teams:
        st.info("No teams yet. Create teams on the Team Setup page first.")
        return

    rnd = db.current_round()
    st.divider()
    hc1, hc2, hc3 = st.columns([2, 1, 1])
    hc1.write(f"### Suggestions for Round {rnd}")
    if hc2.button("✉️ Send feedback to all", help="Email a venture review to every team's Inbox."):
        for t in teams:
            logic.send_feedback(t["id"], rnd)
        st.success("Feedback emails sent to all teams.")
        st.rerun()
    if hc3.button("⚡ Apply ALL suggestions", help="Run enabled automation for every team now."):
        logic.run_autopilot(rnd)
        st.success("Applied enabled automation to all teams.")
        st.rerun()

    avail = logic.available_dimensions(rnd)
    not_yet = [d for d in content.DIMENSION_NAMES if d not in avail]
    st.caption(f"In play this round: {', '.join(avail)}."
               + (f"  Not yet introduced: {', '.join(not_yet)}." if not_yet else ""))
    events_open = rnd >= logic.page_unlock_round("Market Events")
    pivots_open = rnd >= logic.page_unlock_round("Pivot Petition")

    # ---- Per-team suggestions with override ---------------------------------
    for t in teams:
        sc = logic.auto_scores(t["id"], round_no=rnd)   # only in-play dimensions
        pred_val = logic.valuation_from_scores(t["id"], sc)
        with st.expander(f"{t['name']} — predicted valuation ${pred_val:,.0f}"):
            st.markdown("**Predicted dashboard scores** (only dimensions in play this round)")
            overrides = {}
            in_play = [(dim, m) for dim, m in content.DASHBOARD_DIMENSIONS if dim in sc]
            cols = st.columns(2)
            for i, (dim, _meaning) in enumerate(in_play):
                with cols[i % 2]:
                    overrides[dim] = st.slider(dim, 0, 100, int(sc[dim]),
                                               key=f"auto_sc_{t['id']}_{dim}")
            if not in_play:
                st.caption("No scored dimensions are in play yet at this round.")
            if in_play and st.button("Apply scores", key=f"auto_apply_sc_{t['id']}"):
                logic.apply_scores(t["id"], rnd, overrides)
                st.success(f"Scores applied to {t['name']} for Round {rnd}.")
                st.rerun()

            # Suggested event (only once market events are introduced)
            st.markdown("**Suggested market event**")
            if not events_open:
                st.caption(f"Market events are introduced in Round "
                           f"{logic.page_unlock_round('Market Events')} — none suggested yet.")
            else:
                ev = logic.suggest_event(t["id"], rnd)
                st.caption(ev["reason"])
                ecat = st.selectbox(
                    "Category", list(content.MARKET_EVENTS.keys()),
                    index=list(content.MARKET_EVENTS.keys()).index(ev["category"]),
                    key=f"auto_ecat_{t['id']}")
                opts = content.MARKET_EVENTS[ecat]
                texts = [o[0] for o in opts]
                default_i = texts.index(ev["text"]) if ev["text"] in texts else 0
                eidx = st.selectbox("Event", range(len(opts)),
                                    format_func=lambda i, o=opts: o[i][0],
                                    index=default_i, key=f"auto_eidx_{t['id']}")
                etext, eexp = opts[eidx]
                st.caption(f"Exposes: {eexp}")
                if st.button("Issue this event", key=f"auto_issue_{t['id']}"):
                    db.add_event(t["id"], rnd, ecat, etext, eexp)
                    st.success(f"Event issued to {t['name']}.")
                    st.rerun()

            # Feedback email — preview & send (deterministic; optional AI comment)
            st.markdown("**Feedback email (venture review)**")
            fb = logic.generate_feedback(t["id"], rnd, sc)
            _fbk = f"fbprev_{t['id']}"
            with _sticky_expander("Preview / edit", _fbk):
                subj = st.text_input("Subject", value=fb["subject"], key=f"fb_subj_{t['id']}",
                                     on_change=_keep_open, args=(_fbk,))
                ai_txt = _ai_comment_button(t["id"], f"auto_{t['id']}", rnd, keep_open_key=_fbk)
                default_body = fb["body"]
                if ai_txt:
                    default_body += f"\n\n✨ Coach's note:\n{ai_txt}"
                body = st.text_area("Body", value=default_body, height=280,
                                    key=f"fb_body_{t['id']}_{'ai' if ai_txt else 'plain'}",
                                    on_change=_keep_open, args=(_fbk,))
                if st.button("Send to team Inbox", key=f"fb_send_{t['id']}",
                             on_click=_keep_open, args=(_fbk,)):
                    db.add_message(t["id"], subj, body, rnd)
                    st.success("Sent.")
            if st.button("Send suggested feedback", key=f"fb_quick_{t['id']}"):
                logic.send_feedback(t["id"], rnd, sc)
                st.success(f"Feedback sent to {t['name']}.")

            # Pending pivots (only once pivots are introduced)
            pend = [p for p in db.list_pivots(t["id"]) if p["status"] == "Submitted"]
            if pend and pivots_open:
                st.markdown("**Pending pivot petitions**")
                for p in pend:
                    dec, note = logic.recommend_pivot(p)
                    st.write(f"“{p['proposed_change'][:60]}” → recommended: **{dec}**")
                    st.caption(note)
                    chosen = st.selectbox(
                        "Decision", content.PIVOT_DECISIONS,
                        index=content.PIVOT_DECISIONS.index(dec),
                        key=f"auto_pdec_{p['id']}")
                    if st.button("Apply decision", key=f"auto_papply_{p['id']}"):
                        db.decide_pivot(p["id"], chosen, "[auto] " + note)
                        if chosen in ("Approved", "Conditional") and (p["change_cost"] or 0):
                            db.adjust_resources(t["id"], money=-p["change_cost"], kind="pivot",
                                                description="Pivot change cost (auto)",
                                                allow_negative=True)
                        st.success("Decision recorded.")
                        st.rerun()


# --------------------------------------------------------------------------- #
# Schedule & timing — number of rounds, topic order, advance date/times
# --------------------------------------------------------------------------- #
def schedule():
    st.subheader("🗓️ Schedule & Timing")
    _guide(
        "Design the whole run here. Each round can cover ONE OR MORE pieces of material, so you "
        "can fit all of the curriculum into however many rounds your class actually meets — pack "
        "the 15 topics into 7 rounds, or spread them out, whatever fits. Add material to a round, "
        "remove it, or move it to a different round. Any topic not placed sits in the 'Unassigned "
        "material' pool at the bottom until you slot it in. You can also set a date/time for a "
        "round to begin (applied the next time the app is opened after that time).",
        steps=[
            "Set how many rounds your class runs and click Apply & auto-balance.",
            "Review the suggested balanced arrangement; Apply it if you like it.",
            "Fine-tune by moving individual concepts between rounds.",
            "Optionally set an advance date/time per round.",
        ],
        terms=[
            ("Material / topic", "One curriculum unit (e.g. 'Customer discovery'). A round can "
             "hold several."),
            ("Load", "How much material a round holds (its concepts + objectives). Balancing "
             "keeps the heaviest round as light as possible."),
            ("Balanced arrangement", "Splits the curriculum, in logical order, into even-load "
             "rounds so no round is heavier than another."),
            ("Advance at", "When the sim moves TO that round, applied on next app load."),
        ],
    )

    total = logic.total_rounds()
    c1, c2 = st.columns([1, 2])
    with c1:
        new_total = st.number_input(
            "Number of rounds", 1, 40, total,
            help="How many rounds your class runs. Default 15. Applying auto-balances the "
                 "curriculum across that many rounds so no round is overloaded.")
        if st.button("Apply & auto-balance"):
            n = int(new_total)
            logic.set_total_rounds(n)
            logic.apply_layout(logic.suggest_balanced_layout(n))
            st.success(f"Schedule set to {n} rounds and balanced by logical content.")
            st.rerun()
    with c2:
        unplaced = logic.unassigned_topics()
        st.caption(f"Current round: **{db.current_round()}** of {total}.")
        st.caption(f"Curriculum coverage: **{len(content.CURRICULUM_TOPICS) - len(unplaced)}"
                   f"/{len(content.CURRICULUM_TOPICS)}** topics placed.")
        loads = [logic.round_load(r["round"]) for r in logic.get_schedule()]
        if loads:
            st.caption(f"Round load — min {min(loads)}, max {max(loads)} "
                       f"(closer together = more balanced).")
        nxt = logic.next_scheduled_advance()
        if nxt:
            st.caption(f"⏱️ Next auto-advance: Round {nxt[0]} at {nxt[1]}.")

    # ---- Suggested balanced arrangement ------------------------------------
    st.divider()
    st.write("### ✨ Suggested balanced arrangement")
    st.caption("Keeps concepts in their logical order and splits them into even-load rounds so "
               "no round is heavier than another. Preview below — apply it, then move anything "
               "you want by hand.")
    suggestion = logic.suggest_balanced_layout(total)
    summary = logic.layout_load_summary(suggestion)
    st.dataframe(
        [{"Round": s["round"], "Material": s["titles"], "Concepts+objectives (load)": s["load"]}
         for s in summary],
        width="stretch", hide_index=True,
    )
    if summary:
        sload = [s["load"] for s in summary]
        st.caption(f"Suggested load spread: min {min(sload)}, max {max(sload)}.")
    if st.button("✨ Apply suggested balanced arrangement"):
        logic.apply_layout(suggestion)
        st.success("Applied the balanced arrangement. Move any concept below to fine-tune.")
        st.rerun()

    round_choices = list(range(1, total + 1))
    unplaced = logic.unassigned_topics()

    st.divider()
    st.write("### Rounds")
    for row in logic.get_schedule():
        rnd = row["round"]
        names = " + ".join(t["title"] for t in row["topics"]) or "— empty —"
        with st.expander(f"Round {rnd} · load {logic.round_load(rnd)} — {names}"):
            # Existing material: remove or move each item.
            if row["topics"]:
                for tp in row["topics"]:
                    mc1, mc2, mc3 = st.columns([3, 1.4, 1])
                    mc1.markdown(f"**{tp['title']}**")
                    mc1.caption(tp["class_focus"])
                    move_to = mc2.selectbox(
                        "Move to round", round_choices,
                        index=rnd - 1, key=f"move_{rnd}_{tp['key']}",
                        label_visibility="collapsed",
                        help="Send this material to a different round.")
                    if mc2.button("Move", key=f"movebtn_{rnd}_{tp['key']}"):
                        db.set_topic_placement(tp["key"], int(move_to))
                        st.rerun()
                    if mc3.button("Remove", key=f"rmvbtn_{rnd}_{tp['key']}",
                                  help="Unassign (moves it to the pool)."):
                        db.remove_round_topic(tp["key"])
                        st.rerun()
            else:
                st.caption("No material assigned to this round yet.")

            # Add material to this round (from the unassigned pool).
            if unplaced:
                ac1, ac2 = st.columns([3, 1])
                add_key = ac1.selectbox(
                    "Add material", [t["key"] for t in unplaced],
                    format_func=lambda k: content.CURRICULUM_BY_KEY[k]["title"],
                    key=f"add_{rnd}", label_visibility="collapsed",
                    help="Pick unassigned material to add to this round.")
                if ac2.button("Add", key=f"addbtn_{rnd}"):
                    db.set_topic_placement(add_key, rnd)
                    st.rerun()
            else:
                st.caption("All curriculum material is placed. ✔")

            # Advance date/time for this round.
            cur_dt = logic._parse_dt(row["advance_at"])
            set_time = st.checkbox("Schedule an advance date/time", value=cur_dt is not None,
                                   key=f"sch_chk_{rnd}",
                                   help="Tick to auto-advance TO this round at a set time.")
            if set_time:
                d = st.date_input("Advance date",
                                  value=(cur_dt.date() if cur_dt else date.today()),
                                  key=f"sch_date_{rnd}")
                t = st.time_input("Advance time",
                                  value=(cur_dt.time() if cur_dt else time(9, 0)),
                                  key=f"sch_time_{rnd}")
                if st.button("Save advance time", key=f"sch_save_{rnd}"):
                    db.set_schedule_advance(rnd, datetime.combine(d, t).isoformat(timespec="minutes"))
                    st.success(f"Round {rnd} advance time saved.")
                    st.rerun()
            elif cur_dt is not None and st.button("Clear advance time", key=f"sch_clr_{rnd}"):
                db.set_schedule_advance(rnd, None)
                st.rerun()

    # Unassigned material pool.
    st.divider()
    st.write("### Unassigned material")
    if not unplaced:
        st.success("Every curriculum topic is assigned to a round. ✔")
    else:
        st.caption("These topics are not yet in any round — place them so students see them.")
        for tp in unplaced:
            uc1, uc2, uc3 = st.columns([3, 1.4, 1])
            uc1.markdown(f"**{tp['title']}**")
            uc1.caption(", ".join(tp["concepts"]))
            to_round = uc2.selectbox(
                "Round", round_choices, key=f"place_{tp['key']}",
                label_visibility="collapsed")
            if uc3.button("Place", key=f"placebtn_{tp['key']}"):
                db.set_topic_placement(tp["key"], int(to_round))
                st.rerun()

    st.divider()
    if st.button("↩️ Reset to default (15 rounds, one topic each)"):
        logic.set_total_rounds(content.DEFAULT_TOTAL_ROUNDS)
        for tp in content.CURRICULUM_TOPICS:
            db.remove_round_topic(tp["key"])
        for i, key in enumerate(content.DEFAULT_TOPIC_ORDER):
            db.set_topic_placement(key, i + 1, 0)
            db.set_schedule_advance(i + 1, None)
        st.success("Schedule reset to the default order.")
        st.rerun()


# --------------------------------------------------------------------------- #
# Round control & semester map
# --------------------------------------------------------------------------- #
def round_control():
    st.subheader("🎛️ Round & Semester Control")
    _guide(
        "You are the Venture Foundry Director. **This is where you advance the cohort to the "
        "next round — which is what unlocks the next round's tools for every team.** There are "
        "two ways to advance: click the Advance button here whenever you're ready, or set a "
        "date/time on Schedule & Timing and let it advance automatically. The current round is "
        "stamped onto events, scores, and reflections.",
        steps=[
            "When the class is ready for the next week, click ▶️ Advance to the next round.",
            "Advancing unlocks that round's tools, applies learning, resets founder hours, and "
            "charges any specialist salaries.",
            "To move without going in order, use 'Jump to a specific round'.",
            "Prefer automatic? Set advance date/times on Schedule & Timing.",
        ],
        terms=[
            ("Advance", "Move the whole cohort to the next round and unlock its tools."),
            ("Round", "The current simulation week. Everything new is tagged with it."),
            ("Instructor PIN", "The password teams cannot see; it opens this Director console."),
        ],
    )
    cur = db.current_round()
    total = logic.total_rounds()

    # ---- Advance / rewind (the main action of this page) --------------------
    st.markdown(f"## 📍 Cohort is on **Round {cur} of {total}**")

    def _unlocks_for(rnd):
        tools = [p for p in logic.newly_unlocked(rnd) if p not in content.BASE_TOOLS]
        titles = [t["title"] for t in logic.topics_for_round(rnd)]
        return tools, titles

    # Before you advance — a completion checklist for the round about to close.
    _pre_advance_checklist_ui(cur)

    if cur < total:
        ntools, ntitles = _unlocks_for(cur + 1)
        st.markdown(f"### ▶️ Advance the cohort to Round {cur + 1}")
        if ntitles:
            st.caption("Next round covers: **" + " + ".join(ntitles) + "**")
        if ntools:
            st.caption("Unlocks these tools for every team: **" + ", ".join(ntools) + "**")
        else:
            st.caption("No new tools unlock next round — teams keep refining current work.")
        ac1, ac2 = st.columns([2, 3])
        if ac1.button(f"▶️ Advance to Round {cur + 1}", type="primary",
                      help="Moves the whole cohort forward one round and unlocks its tools."):
            res = logic.director_advance(cur + 1)
            msg = f"Advanced to Round {res['to']} — its tools are now unlocked for all teams."
            mail = res["mail"]
            if mail["foundry"] or mail["mp"]:
                bits = []
                if mail["foundry"]:
                    bits.append(f"{mail['foundry']} Foundry note(s)")
                if mail["mp"]:
                    bits.append(f"{mail['mp']} Managing Partner note(s) (being written in the "
                                "background)")
                msg += " Auto-sent " + " and ".join(bits) + "."
            if res["autopilot"]:
                msg += " Auto-Director applied."
            st.success(msg)
            st.rerun()
        ac2.caption("Do this once your class has finished the current round's work (and any "
                    "decision deadline has passed).")
    else:
        st.success(f"🏁 You're on the final round ({total}). Add more rounds on Schedule & "
                   "Timing if your course needs them.")

    with st.expander("↔️ Go back a round or jump to a specific round"):
        jc1, jc2 = st.columns(2)
        if cur > 1 and jc1.button(f"◀️ Back to Round {cur - 1}",
                                  help="Return the cohort to the previous round."):
            db.set_current_round(cur - 1)
            st.warning(f"Moved back to Round {cur - 1}.")
            st.rerun()
        with jc2:
            jump = st.number_input("Jump to round", 1, total, min(cur, total),
                                   help="Set any round directly (non-sequential).")
            if st.button("Set round", help="Apply this exact round to the whole cohort."):
                res = logic.director_advance(int(jump))
                msg = f"Round set to {jump}."
                if res["autopilot"]:
                    msg += " Auto-Director applied."
                st.success(msg)
                st.rerun()

    nxt = logic.next_scheduled_advance()
    if nxt:
        st.info(f"⏱️ **Automatic advance scheduled:** Round {nxt[0]} at {nxt[1]} — applies the "
                "next time the app is opened after that time. (You can still advance manually "
                "above at any point.)")
    else:
        st.caption("💡 No automatic advance is scheduled. Advance manually above, or set "
                   "date/times on **Schedule & Timing** to automate it.")

    # ---- Console settings ----------------------------------------------------
    st.divider()
    st.markdown("### ⚙️ Console settings")
    c2a, c2b = st.columns(2)
    with c2a:
        if logic.pin_from_secret():
            st.caption("🔐 The Instructor PIN is set by the app's deployment secret "
                       "(`VF_INSTRUCTOR_PIN`). Change it in Streamlit Cloud → Settings → Secrets.")
        else:
            pin = st.text_input(
                "New Instructor PIN", value="", type="password", key="new_pin",
                help="The password for this Director console (at least 6 characters). For a PIN "
                     "that survives a database reset, set VF_INSTRUCTOR_PIN in the app's Secrets.")
            if st.button("Update PIN", help="Save the new instructor PIN.",
                         disabled=len(pin.strip()) < 6):
                db.set_setting("instructor_pin", pin.strip())
                st.success("PIN updated.")
    with c2b:
        strict = st.checkbox(
            "Strict round mode", value=logic.strict_round_mode(),
            help="When on, students can only edit tools relevant to the current round; tools "
                 "from other rounds are view-only, and not-yet-introduced tools are locked. "
                 "Turn off to let teams edit any unlocked tool anytime.")
        if st.button("Save round mode"):
            logic.set_auto_flag("strict_round_mode", strict)
            st.success("Round mode saved.")

        gid = db.active_game_id()
        _pm = logic.perspective_mode(gid)
        pmode = st.radio(
            "Decision-Journal perspectives", ["Random (default)", "Team-controlled"],
            index=0 if _pm == "random" else 1,
            help="Random: the app assigns each roster member a rotating perspective (lens) per "
                 "round. Team-controlled: students pick their own perspective each round. "
                 "Without an imported roster, Random falls back to self-selection.")
        if st.button("Save perspective mode"):
            logic.set_perspective_mode(gid, "random" if pmode.startswith("Random") else "team")
            st.success("Perspective mode saved.")

    _ai_feedback_settings()
    _mail_settings()

    # ---- Economy & balance --------------------------------------------------
    with st.expander("💲 Economy & balance — tune the numbers"):
        st.caption("Adjust the simulation's costs without editing code. Changes apply "
                   "immediately to all teams.")
        econ = logic.get_economy()

        st.markdown("**Founder time**")
        e1, e2 = st.columns(2)
        cur_hpw = int(float(db.get_setting("econ_hours_per_week", "60") or 60))
        hpw = e1.number_input(
            "Founder-hours per WEEK (raw, all teams)",
            content.FULL_PRODUCTIVITY_HOURS, content.MAX_WEEKLY_HOURS, cur_hpw,
            help="Raw weekly hours (40–80). Resets each round — unused hours are lost. "
                 "Productivity drops past 40h, so effective time grows slowly.")
        train_mult = e2.number_input(
            "Training cost per level (hours × level)", 1, 60, int(econ["train_mult"]),
            help="Founder-hours to raise a skill = (target level) × this. Higher = training is "
                 "more of a commitment.")

        st.markdown("**Hiring — part-time specialist**")
        p1, p2, p3 = st.columns(3)
        pt_boost = p1.number_input("PT skill boost", 1, 5, int(econ["pt_boost"]), key="pt_b")
        pt_up = p2.number_input("PT upfront $", 0, 5000, int(econ["pt_upfront"]), step=50, key="pt_u")
        pt_pr = p3.number_input("PT salary $/round", 0, 2000, int(econ["pt_per_round"]), step=20, key="pt_p")

        st.markdown("**Hiring — full-time specialist**")
        f1, f2, f3 = st.columns(3)
        ft_boost = f1.number_input("FT skill boost", 1, 5, int(econ["ft_boost"]), key="ft_b")
        ft_up = f2.number_input("FT upfront $", 0, 8000, int(econ["ft_upfront"]), step=50, key="ft_u")
        ft_pr = f3.number_input("FT salary $/round", 0, 3000, int(econ["ft_per_round"]), step=20, key="ft_p")

        if st.button("Save economy settings"):
            logic.set_economy({
                "train_mult": train_mult,
                "pt_boost": pt_boost, "pt_upfront": pt_up, "pt_per_round": pt_pr,
                "ft_boost": ft_boost, "ft_upfront": ft_up, "ft_per_round": ft_pr,
            })
            db.set_setting("econ_hours_per_week", int(hpw))
            for t in db.list_teams():
                db.update_team(t["id"], hours_per_round=int(hpw))
            st.success("Economy settings saved and applied to all teams.")

        st.caption("Difficulty presets (starting weekly hours) live in content.py: "
                   + ", ".join(f"{k} {v['hours']}h" for k, v in content.DIFFICULTY_LEVELS.items()))

    st.divider()
    topics = logic.topics_for_round(cur)
    if topics:
        st.write(f"### This round's plan — Round {cur}")
        st.caption("Teach the concepts in the first session; the second session is the "
                   "simulation round. A round may cover several pieces of material.")
        for tp in topics:
            st.info(f"**{tp['title']}** — {tp['class_focus']}\n\n"
                    f"Task: {tp['sim_task']}  ·  Tool: {tp['tool']}")
            cc1, cc2 = st.columns(2)
            with cc1:
                st.markdown("**Learning objectives**")
                for o in tp["objectives"]:
                    st.markdown(f"- {o}")
            with cc2:
                st.markdown("**Concepts introduced**")
                for c in tp["concepts"]:
                    st.markdown(f"- {c}")
        newly = [p for p in logic.newly_unlocked(cur) if p not in content.BASE_TOOLS]
        if newly:
            st.success("🔓 Tools introduced to students this round: " + ", ".join(newly))
    else:
        st.warning("No material is assigned to this round. Add some on Schedule & Timing.")

    st.divider()
    st.write(f"### {total}-round map — what opens each round")
    st.caption("The full semester at a glance: what each round covers, the **new tools that "
               "unlock**, and the concepts introduced. Edit material, round count, and advance "
               "times on the **Schedule & Timing** page.")
    st.dataframe(
        [{"Round": r["round"],
          "Material": " + ".join(r["titles"]) or "—",
          "🔓 New tools this round": ", ".join(r["new_tools"]) or "—",
          "Concepts introduced": ", ".join(r["concepts"]) or "—",
          "Advance at": r["advance_at"] or "—"}
         for r in logic.round_map()],
        width="stretch", hide_index=True,
    )


# --------------------------------------------------------------------------- #
# Games — run several cohorts at once, each on its own round
# --------------------------------------------------------------------------- #
def games_console():
    st.subheader("🎮 Games")
    _guide(
        "Run several games at once — one per class, section, or cohort. Each game has its own "
        "teams and advances on its **own round**, independently of the others. Pick which game "
        "you're managing with the **Active game** selector in the sidebar; every other Director "
        "page (Team Setup, Round Control, scoring, etc.) then applies to that game.",
        terms=[
            ("Game", "An independent cohort of teams with its own round and timeline."),
            ("Active game", "The one you're currently managing (chosen in the sidebar)."),
        ],
    )
    with st.form("new_game", clear_on_submit=True):
        name = st.text_input("New game name", placeholder="e.g. MGT 301 · Section 3")
        if st.form_submit_button("➕ Create game") and name.strip():
            gid = db.create_game(name.strip())
            st.session_state["active_game_id"] = gid
            st.success(f"Created '{name.strip()}' and made it active.")
            st.rerun()

    st.divider()
    games = db.list_games()
    active = db.active_game_id()
    st.write(f"### {len(games)} game(s)")
    for g in games:
        teams = db.list_teams(g["id"])
        tag = " · **active**" if g["id"] == active else ""
        with st.expander(f"{g['name']} — Round {g['current_round']} · {len(teams)} teams{tag}"):
            c1, c2 = st.columns([3, 1])
            new_name = c1.text_input("Name", value=g["name"], key=f"gname_{g['id']}")
            if c1.button("Rename", key=f"grn_{g['id']}") and new_name.strip():
                db.rename_game(g["id"], new_name.strip())
                st.rerun()
            if teams:
                c2.caption("Teams: " + ", ".join(t["name"] for t in teams[:8])
                           + (" …" if len(teams) > 8 else ""))
            st.caption(f"Join codes: " + ", ".join(f"{t['name']}={t['join_code']}"
                                                    for t in teams[:12]) if teams else
                       "No teams yet — add them on Team Setup (or import a roster).")
            if len(games) > 1:
                if st.checkbox("Confirm delete this game and ALL its teams",
                               key=f"gdelchk_{g['id']}"):
                    if st.button("🗑️ Delete game", key=f"gdel_{g['id']}"):
                        db.delete_game(g["id"])
                        st.session_state.pop("active_game_id", None)
                        st.rerun()
            else:
                st.caption("You can't delete the only game.")


# --------------------------------------------------------------------------- #
# Misconception radar — where the cohort is struggling
# --------------------------------------------------------------------------- #
def misconception_radar():
    st.subheader("🔎 Misconception Radar")
    _guide(
        "Where THIS game's cohort is struggling, so you can reteach the exact shared gap. It "
        "uses the true/false understanding checks teams submit on the Concept Check page, plus "
        "how many important assumptions the cohort has left untested.",
        terms=[
            ("Wrong rate", "Share of teams that answered a concept's true/false incorrectly."),
            ("Untested", "Important assumptions still marked Untested/Ignored across all teams."),
        ],
    )
    rep = logic.misconception_report()
    st.caption(f"Across **{rep['teams']}** team(s) in the active game.")
    if rep["concepts"]:
        worst = [c for c in rep["concepts"] if c["wrong"] > 0][:3]
        if worst:
            st.warning("🎯 **Reteach first:** " + " · ".join(
                f"{c['concept']} ({c['wrong']}/{c['answered']} wrong, {c['wrong_rate']*100:.0f}%)"
                for c in worst))
        st.dataframe(
            [{"Concept": c["concept"], "Answered": c["answered"], "Wrong": c["wrong"],
              "Wrong rate": f"{c['wrong_rate']*100:.0f}%"} for c in rep["concepts"]],
            width="stretch", hide_index=True)
    else:
        st.info("No true/false answers recorded yet — they appear as teams do Concept Checks.")
    st.divider()
    st.write("### Assumption testing")
    t = rep["total_important"]
    u = rep["untested_important"]
    m1, m2 = st.columns(2)
    m1.metric("Important assumptions untested", f"{u}/{t}",
              help="Important assumptions the cohort has left Untested or Ignored.")
    m2.metric("Cohort test coverage", f"{(1 - u/t)*100:.0f}%" if t else "—")
    if t and u / t > 0.5:
        st.warning("More than half of the cohort's important assumptions are untested — a shared "
                   "blind spot worth a class nudge toward the Experiment Marketplace.")


# --------------------------------------------------------------------------- #
# Demo Day (Evidence Exchange) — Director control + results
# --------------------------------------------------------------------------- #
def demo_day_admin():
    st.subheader("🎤 Demo Day — Evidence Exchange")
    _guide(
        "Your capstone. Open the Evidence Exchange for this game and teams can submit a short "
        "pitch with their strongest evidence, then **invest a fixed fund** across each other's "
        "ventures. Allocating real (pretend) money — rather than a simple vote — forces teams to "
        "weigh evidence and spread their bets, making the finale an authentic investor moment.",
        steps=[
            "Set each team's investment fund and how many ventures they must spread it across.",
            "When the cohort is ready to present, click Open Demo Day.",
            "Teams submit pitches and allocate their fund on the student Demo Day page.",
            "Watch the live 'dollars raised' leaderboard here; close it when investing is done.",
        ],
    )
    gid = db.active_game_id()

    # ---- Investing rules the director configures ----------------------------
    cfg = logic.demo_config(gid)
    n_other = max(1, cfg["teams"] - 1)
    with st.expander("💰 Investing rules", expanded=True):
        st.caption("Each team receives this fund to invest across OTHER teams' pitches, and must "
                   "spread it across at least the minimum number of ventures (so they can't dump "
                   "it all on one favorite).")
        r1, r2 = st.columns(2)
        fund = r1.number_input("Investment fund per team ($)", 100, 100000, cfg["fund"], step=100,
                               help="How much 'money' each team gets to allocate.")
        min_teams = r2.number_input("Minimum ventures each team must back", 1, n_other,
                                    min(cfg["min_teams"], n_other),
                                    help="They must invest in at least this many different teams.")
        if st.button("Save investing rules"):
            logic.set_demo_config(gid, fund=fund, min_teams=min_teams)
            st.success("Saved.")
            st.rerun()

    open_now = logic.demo_is_open(gid)
    c1, c2 = st.columns([1, 2])
    if open_now:
        if c1.button("⏹️ Close Demo Day"):
            logic.set_demo_open(gid, False)
            st.rerun()
    else:
        if c1.button("▶️ Open Demo Day", type="primary"):
            logic.set_demo_open(gid, True)
            st.rerun()
    c2.metric("Status", "🟢 OPEN" if open_now else "⚪ Closed")

    st.divider()
    st.write("### Submitted pitches")
    pitches = db.list_pitches(gid)
    if not pitches:
        st.info("No pitches yet.")
    for p in pitches:
        t = db.get_team(p["team_id"])
        if not t:
            continue
        ident = logic.team_identity(t)
        with st.expander(f"{ident['mascot']} {ident['display']} — {p.get('headline') or 'Untitled'}"):
            st.write(p.get("pitch") or "_(no pitch text)_")
            if p.get("best_evidence"):
                st.caption(f"💪 Strongest evidence: {p['best_evidence']}")
            if p.get("ask"):
                st.caption(f"🙋 Ask: {p['ask']}")

    st.divider()
    st.write("### 🏆 Results — dollars raised")
    medals = {1: "🥇", 2: "🥈", 3: "🥉"}
    res = logic.demo_results(gid)
    rows = res["rows"]
    if not res["total_raised"]:
        st.caption("No investments made yet.")
    else:
        st.caption(f"Total invested across the cohort: **${res['total_raised']:,}**")
    for r in rows:
        ident = logic.team_identity(r["team"])
        st.markdown(f"{medals.get(r['rank'], '#'+str(r['rank']))} {ident['mascot']} "
                    f"**{ident['display']}** — **${r['raised']:,}** from {r['backers']} backer(s)")


# --------------------------------------------------------------------------- #
# Team setup
# --------------------------------------------------------------------------- #

def _roster_template_bytes():
    """The roster template is stored IN the database (table stored_files), so it is the
    same file for every login and survives restarts and redeploys."""
    data, _info = db.get_stored_file(db.ROSTER_TEMPLATE_NAME)
    return data


def _members_editor():
    """Add, move and remove team members for the ACTIVE game in one table."""
    gid = db.active_game_id()
    teams = db.list_teams(gid)
    st.write("### 👥 Team members")
    if not teams:
        st.caption("Create or import teams first — then manage their members here.")
        return
    st.caption("Edit the table, then click **Save member changes**. **Add** a member with the "
               "empty row at the bottom (choose a team). **Move** a member by changing their "
               "Team. **Remove** a member by selecting the row (left edge) and pressing Delete, or "
               "the 🗑️ icon. Only this game's teams are listed. A member's past journal entries "
               "stay with the team they wrote them in.")
    names = [t["name"] for t in teams]
    if len(set(names)) != len(names):
        st.warning("Two teams in this game share a name — rename one (expand it below) before "
                   "moving members between them.")
    members = logic.game_members(gid)
    counts = {n: 0 for n in names}
    for m in members:
        counts[m["team"]] = counts.get(m["team"], 0) + 1
    st.caption(" · ".join(f"**{n}**: {c}" for n, c in counts.items()))
    import pandas as pd
    df = pd.DataFrame([{"Name": m["name"], "Email": m["email"], "Team": m["team"]}
                       for m in members] or [], columns=["Name", "Email", "Team"])
    # The editor's key changes after each save, so it reloads from the database.
    ver = st.session_state.get("_members_ver", 0)
    edited = st.data_editor(
        df, num_rows="dynamic", hide_index=True, width="stretch",
        key=f"members_editor_{gid}_{ver}",
        column_config={
            "Name": st.column_config.TextColumn("Name", required=True),
            "Email": st.column_config.TextColumn("Email"),
            "Team": st.column_config.SelectboxColumn("Team", options=names, required=True),
        })
    c1, c2 = st.columns([1, 3])
    if c1.button("💾 Save member changes", type="primary", key="members_save"):
        rows = [{"name": str(r.get("Name") or ""), "email": str(r.get("Email") or ""),
                 "team": str(r.get("Team") or "")}
                for r in edited.fillna("").to_dict("records")]
        ok, msg, _chg = logic.save_game_members(gid, rows)
        if ok:
            st.session_state["_members_ver"] = ver + 1
            st.session_state["_members_flash"] = msg
            st.rerun()
        else:
            st.error(msg + " Nothing was saved — fix it and save again (your edits are kept).")
    flash = st.session_state.pop("_members_flash", None)
    if flash:
        c2.success(flash)


def team_setup():
    st.subheader("👥 Team Setup")
    _guide(
        "Create each student team here. A team gets an opportunity territory (a problem area, "
        "not a product), a founder card (their fixed skills and constraints), and starting "
        "resources. When you create a team the app generates a **join code** — give that code "
        "to the students so they can log in. You can also change a team's stage or risk penalty "
        "later in the list below.",
        steps=[
            "Type a team name.",
            "Pick an opportunity territory and a founder card (these fill in sensible defaults).",
            "Adjust starting capital, credits, hours, and market potential if you wish.",
            "Click Create team, then copy the join code to the students.",
            "Later, expand any team to change its stage or unresolved-risk penalty.",
        ],
        terms=[
            ("Opportunity territory", "The broad problem space the team explores."),
            ("Founder card", "The team's fixed skills, network, budget, and hours."),
            ("Join code", "The code students enter to access their team."),
            ("Market potential", "The dollar ceiling used in the valuation formula."),
            ("Unresolved-risk penalty", "A dollar amount subtracted from a team's valuation for "
             "risks they haven't retired."),
        ],
    )

    _active = db.get_game(db.active_game_id()) if db.active_game_id() else None
    if _active:
        st.info(f"🎮 New teams are added to the active game **{_active['name']}** "
                "(switch games in the sidebar). Imported rosters create their own games.")

    # ---- Import a class roster ----------------------------------------------
    st.write("### 📥 Import teams from a roster (.xlsx / .csv)")
    st.caption("Upload a class contact list. Each **Class + Section** becomes its own game, "
               "each **Team** number becomes a team, and the members are saved to that team's "
               "roster. Names in your file are only used as the roster.")
    _tpl = _roster_template_bytes()
    _, _tinfo = db.get_stored_file(db.ROSTER_TEMPLATE_NAME)
    if _tpl:
        st.download_button(
            "⬇️ Download example template (Example_Template.xlsx)", _tpl,
            db.ROSTER_TEMPLATE_NAME, mime=db.XLSX_MIME,
            help="Columns: FirstName, LastName, PrimaryEmail, Class, Section, Team (plus "
                 "helper columns that fill themselves in). Type Class and Section once in row "
                 "2; the rows below copy them.")
    else:
        st.warning("The example template is missing from the database — use Restore below.")
    with st.expander("Replace or restore the example template"):
        st.caption("The template is stored in the database, so it's the same for every login "
                   "and survives restarts. "
                   + (f"Current: **{_tinfo['source']}** version, saved {_tinfo['updated_at'][:16]}."
                      if _tinfo else ""))
        new_tpl = st.file_uploader("Upload a replacement template (.xlsx)", type=["xlsx"],
                                   key="tpl_upload")
        r1, r2 = st.columns(2)
        if new_tpl is not None and r1.button("Save as the example template", key="tpl_save"):
            try:
                hdrs, _rows = logic.read_table(new_tpl.getvalue(), new_tpl.name)
                need = {"firstname", "lastname", "class", "section", "team"}
                have = {h.strip().lower() for h in hdrs}
                missing = sorted(need - have)
            except Exception as exc:   # noqa: BLE001
                missing, hdrs = [f"(unreadable: {exc})"], []
            if missing:
                st.error("That file is missing required columns: " + ", ".join(missing))
            else:
                db.put_stored_file(db.ROSTER_TEMPLATE_NAME, new_tpl.getvalue(), "uploaded")
                st.success("Saved. Everyone now downloads this file.")
                st.rerun()
        if r2.button("Restore the original template", key="tpl_restore"):
            db.restore_shipped_file(db.ROSTER_TEMPLATE_NAME)
            st.success("Original template restored.")
            st.rerun()

    up = st.file_uploader("Roster file", type=["xlsx", "csv"], key="roster_upload")
    if up is not None:
        try:
            headers, rows = logic.read_table(up.getvalue(), up.name)
            parsed, warns = logic.parse_roster(headers, rows)
        except Exception as exc:   # noqa: BLE001
            st.error(f"Couldn't read that file: {exc}")
            parsed, warns = [], []
        if not parsed:
            st.warning("No teams found. Make sure the file has Class/Section and Team columns "
                       "(download the template above for the exact format).")
        else:
            st.markdown("**Preview**")
            for g in parsed:
                mem = sum(len(t["members"]) for t in g["teams"])
                st.write(f"- **{g['game']}** — {len(g['teams'])} teams · {mem} members")
            if warns:
                with st.expander(f"⚠️ {len(warns)} row(s) skipped"):
                    for w in warns[:50]:
                        st.caption(w)
            ic1, ic2, ic3 = st.columns(3)
            imp_diff = ic1.selectbox("Difficulty", list(content.DIFFICULTY_LEVELS.keys()),
                                     index=list(content.DIFFICULTY_LEVELS).index("Standard"),
                                     key="imp_diff")
            imp_opp = ic2.selectbox("Territories", ["distinct", "same"], key="imp_opp",
                                    format_func=lambda x: "Distinct per team" if x == "distinct"
                                    else "Same for all")
            imp_fnd = ic3.selectbox("Founder cards", ["balanced", "varied"], key="imp_fnd",
                                    format_func=lambda x: "Balanced (fair)" if x == "balanced"
                                    else "Varied archetypes")
            single = len(parsed) == 1
            merge = False
            if single and _active:
                merge = st.checkbox(f"Add these teams to the current game "
                                    f"(**{_active['name']}**) instead of a new game",
                                    value=False)
            if st.button("📥 Import teams", type="primary"):
                summ = logic.import_roster(
                    parsed, imp_diff, imp_opp, imp_fnd,
                    merge_into_game_id=(db.active_game_id() if merge else None))
                st.success(f"Imported {summ['teams']} teams across {max(summ['games'],1)} game(s) "
                           f"({summ['members']} members). Switch games in the sidebar to manage each.")
                st.rerun()

    st.divider()
    _members_editor()
    st.divider()

    # ---- Quick balanced setup ------------------------------------------------
    st.write("### ⚡ Quick balanced setup")
    st.caption("Create a whole cohort in one step. Every team gets IDENTICAL starting "
               "resources for the chosen difficulty, so all teams have the same opportunity "
               "for success. Territories and founder styles can vary for flavor without "
               "changing anyone's odds.")
    with st.form("quick_setup", clear_on_submit=False):
        q1, q2 = st.columns(2)
        n_teams = q1.number_input(
            "Number of teams", 1, 12, 4,
            help="How many teams to create. Each is named with the prefix below plus a number.")
        difficulty = q2.selectbox(
            "Difficulty level", content.DIFFICULTY_ORDER,
            index=content.DIFFICULTY_ORDER.index("Standard"),
            help="Sets the starting capital, credits, hours, and market ceiling for EVERY "
                 "team. Novice = generous; Expert = ruthless scarcity.")
        preset = content.DIFFICULTY_LEVELS[difficulty]
        st.info(
            f"**{difficulty}** — {preset['blurb']}\n\n"
            f"Each team starts with **${preset['capital']:,} capital · "
            f"{preset['credits']} Evidence Credits · {preset['hours']} founder-hours · "
            f"${preset['market_potential']:,} market potential.**")

        q3, q4 = st.columns(2)
        opp_mode_label = q3.radio(
            "Opportunity territories", ["Distinct per team", "Same for all teams"],
            help="Distinct = each team gets a different problem area, assigned at random "
                 "(no repeats until every territory is used). Same = every team tackles one "
                 "shared territory (maximum comparability). Odds of success are equal either way.")
        opp_mode = "same" if opp_mode_label == "Same for all teams" else "distinct"
        opp_choice = None
        if opp_mode == "same":
            _shared = q3.selectbox(
                "Shared territory", ["🎲 Pick one at random"] + content.OPPORTUNITY_TERRITORIES,
                help="The single territory all teams will work in.")
            opp_choice = None if _shared.startswith("🎲") else _shared
        founder_mode_label = q4.radio(
            "Founder cards", ["Same balanced card", "Varied archetypes"],
            help="Balanced = every team gets the same neutral, well-rounded founder card "
                 "(most equal). Varied = teams get different founder styles at random, but "
                 "their money and hours are still forced equal.")
        founder_mode = "balanced" if founder_mode_label == "Same balanced card" else "varied"

        q5, q6 = st.columns(2)
        prefix = q5.text_input(
            "Team name prefix", value="Team",
            help="Teams are named like 'Team 1', 'Team 2', …")
        clear_existing = q6.checkbox(
            "Delete existing teams first", value=False,
            help="Tick to start a clean cohort. WARNING: this permanently removes all current "
                 "teams and their data.")

        if st.form_submit_button("Generate balanced cohort",
                                 help="Create all teams at once with equal starting resources."):
            created = logic.quick_setup_teams(
                n_teams, difficulty, opp_mode, opp_choice, founder_mode, prefix, clear_existing)
            st.success(f"Created {len(created)} teams at **{difficulty}** difficulty. "
                       "Give each team its join code below.")
            st.table([{"Team": c["name"], "Join code": c["code"], "Territory": c["territory"]}
                      for c in created])

    st.divider()
    st.write("### ➕ Add a single team manually")
    # Start the dropdowns on a random territory (preferring one no team in this game has)
    # and a random founder card, instead of always the first of each.
    if "_manual_pick" not in st.session_state:
        _t = logic.shuffled_assignments(1, content.OPPORTUNITY_TERRITORIES,
                                        avoid=logic._game_territories())[0]
        _c = logic.shuffled_assignments(1, content.FOUNDER_CARDS)[0]["name"]
        st.session_state["_manual_pick"] = (content.OPPORTUNITY_TERRITORIES.index(_t),
                                            [c["name"] for c in content.FOUNDER_CARDS].index(_c))
    _ti, _ci = st.session_state["_manual_pick"]
    with st.form("create_team", clear_on_submit=True):
        name = st.text_input("Team name", help="A label for the team, e.g. 'Team Kestrel.'")
        c1, c2 = st.columns(2)
        opportunity = c1.selectbox(
            "Opportunity territory", content.OPPORTUNITY_TERRITORIES, index=_ti,
            help="Pre-selected at random (preferring a territory no team in this game has). "
                 "The problem area this team will explore; they invent their own products "
                 "inside it.")
        card_name = c2.selectbox(
            "Founder card", [c["name"] for c in content.FOUNDER_CARDS], index=_ci,
            help="Pre-selected at random. The team's fixed capabilities and constraints. "
                 "Selecting one fills in the default budget and hours below.")
        card = next(c for c in content.FOUNDER_CARDS if c["name"] == card_name)
        c3, c4, c5, c6 = st.columns(4)
        capital = c3.number_input(
            "Starting capital $", 0, 100000, int(card["budget"]),
            help="Simulated cash the team can spend on experiments and pivots.")
        credits = c4.number_input(
            "Evidence Credits", 0, 1000, 10,
            help="Starting Evidence Credits — the main currency. Teams earn more by logging "
                 "evidence.")
        hours = c5.number_input(
            "Founder-hours", 0, 1000, int(card["hours"]),
            help="The team's available time budget for the semester.")
        potential = c6.number_input(
            "Market potential $", 0, 100000000, 1000000, step=100000,
            help="The market-size ceiling used in the valuation formula.")
        if st.form_submit_button("Create team",
                                 help="Create the team and generate its join code.") and name:
            code = db.create_team(name, opportunity, card, capital, credits, hours, potential)
            new_team = db.get_team_by_code(code)
            b = logic.default_build(db.get_team(new_team["id"]))
            db.update_team(new_team["id"], build_budget=b, founder_hours=b)
            logic.send_welcome(new_team["id"])   # Round-1 welcome + hints in the Inbox
            st.session_state.pop("_manual_pick", None)    # next team gets a fresh random pick
            st.success(f"Team '{name}' created. Join code: **{code}** — give this to the students.")
            st.rerun()

    st.divider()
    st.write("### Teams")
    st.caption("Expand a team to change its stage or risk penalty, or to delete it.")
    teams = db.list_teams()
    if not teams:
        st.info("No teams yet. Create your first team with the form above.")
        return
    for t in teams:
        with st.expander(f"{t['name']}  ·  code {t['join_code']}  ·  ${t['capital']:,.0f} · "
                         f"{t['evidence_credits']:.1f} credits"):
            st.write(f"Territory: {t['opportunity']}")
            st.write(f"Stage: {t['stage']}")
            new_stage = st.selectbox(
                "Venture stage", content.VENTURE_STAGES,
                index=content.VENTURE_STAGES.index(t["stage"]) if t["stage"] in content.VENTURE_STAGES else 0,
                key=f"stage_{t['id']}",
                help="The team's current phase. Advance it as they progress through the semester.")
            new_risk = st.number_input(
                "Unresolved-risk penalty $", 0, 10000000,
                int(t["unresolved_risk"]), step=25000, key=f"risk_{t['id']}",
                help="Dollars subtracted from this team's valuation for risks they haven't yet "
                     "addressed. Raise it when big assumptions stay untested.")
            c1, c2 = st.columns(2)
            if c1.button("Save", key=f"savet_{t['id']}",
                         help="Save the stage and risk penalty for this team."):
                db.update_team(t["id"], stage=new_stage, unresolved_risk=new_risk)
                st.success("Saved.")
                st.rerun()
            if c2.button("Delete team", key=f"delt_{t['id']}",
                         help="Permanently remove this team and all its data."):
                db.delete_team(t["id"])
                st.rerun()

            # ---- Round-1 welcome email — preview, edit before students see it ----
            st.markdown("**Welcome email (Round-1 onboarding)**")
            st.caption("Auto-written from this team's founder card, territory, and Round-1 "
                       "hints. Preview and tweak the wording before it lands in their Inbox.")
            wsent = any("Welcome" in m["subject"] for m in db.list_messages(t["id"]))
            wel = logic.generate_welcome(t["id"])
            _welk = f"welprev_{t['id']}"
            with _sticky_expander("Preview / edit welcome email", _welk):
                wsubj = st.text_input("Subject", value=wel["subject"], key=f"wel_subj_{t['id']}",
                                      on_change=_keep_open, args=(_welk,))
                wbody = st.text_area("Body", value=wel["body"], height=340,
                                     key=f"wel_body_{t['id']}",
                                     on_change=_keep_open, args=(_welk,))
                st.caption("Preview:")
                st.markdown(wbody)
                if st.button("Send this welcome to the team Inbox", key=f"wel_send_{t['id']}",
                             on_click=_keep_open, args=(_welk,)):
                    db.add_message(t["id"], wsubj, wbody, 1)
                    st.success("Welcome email sent.")
                    st.rerun()
            wc1, wc2 = st.columns(2)
            if wc1.button("Resend suggested welcome", key=f"wel_quick_{t['id']}",
                          help="Send the auto-written welcome email as-is to this team's Inbox."):
                logic.send_welcome(t["id"])
                st.success("Welcome email sent.")
            wc2.caption("✅ Already sent" if wsent else "✉️ Not sent yet")


# --------------------------------------------------------------------------- #
# Resources (grant / deduct)
# --------------------------------------------------------------------------- #
def resources():
    st.subheader("💰 Grant / Deduct Resources")
    st.caption("🔧 Optional / manual — only needed if you want to hand out or claw back capital, "
               "credits, or hours. The simulation runs fine without ever using this page.")
    _guide(
        "Hand out or take back resources here — an investor round adds capital, a funding "
        "request adds credits, a penalty removes them. Enter positive numbers to give and "
        "negative numbers to take. Every change is logged in the team's transaction ledger, "
        "and the reason you type appears there, so keep it descriptive.",
        steps=[
            "Pick the team.",
            "Enter the change for capital, credits, and/or hours (negative = deduct).",
            "Type a short reason (it's recorded in the ledger).",
            "Apply the adjustment.",
        ],
        terms=[
            ("Δ (delta)", "The change to apply. +500 adds 500; −500 removes 500."),
            ("Reason", "A note stored in the team's transaction history for transparency."),
        ],
    )
    teams = db.list_teams()
    if not teams:
        st.info("No teams yet. Create teams on the Team Setup page first.")
        return
    team = st.selectbox("Team", teams, format_func=lambda t: t["name"],
                        help="Which team to adjust.")
    c1, c2, c3 = st.columns(3)
    c1.metric("Capital", f"${team['capital']:,.0f}")
    c2.metric("Evidence Credits", f"{team['evidence_credits']:.1f}")
    c3.metric("Founder-hours", f"{team['founder_hours']:.0f}")

    with st.form("adjust_res", clear_on_submit=True):
        cc1, cc2, cc3 = st.columns(3)
        money = cc1.number_input(
            "Δ Capital $", -100000, 100000, 0, step=100,
            help="Positive adds cash (investor round); negative removes it (penalty).")
        credits = cc2.number_input(
            "Δ Evidence Credits", -1000, 1000, 0,
            help="Positive grants credits (funding request); negative removes them.")
        hours = cc3.number_input(
            "Δ Founder-hours", -1000, 1000, 0,
            help="Positive adds time; negative removes it.")
        desc = st.text_input(
            "Reason", placeholder="Investor round, funding request, penalty…",
            help="A short note recorded in the team's transaction ledger.")
        if st.form_submit_button("Apply adjustment",
                                 help="Apply the change and log it to the team's ledger."):
            ok, msg = db.adjust_resources(team["id"], money=money, credits=credits, hours=hours,
                                          kind="director", description=desc, allow_negative=True)
            st.success("Applied.") if ok else st.error(msg)
            st.rerun()


# --------------------------------------------------------------------------- #
# Market events
# --------------------------------------------------------------------------- #
def events():
    st.subheader("📡 Issue Market Events")
    st.caption("🔧 Optional / manual — the Auto-Director issues these for you when automation is "
               "on. Use this page only to hand-pick or broadcast an event yourself.")
    _guide(
        "Market events are the twists you inject each round — a competitor move, a rule change, "
        "a cost shock. Every built-in event names the assumption it targets, so you can steer "
        "teams toward the risks they've been ignoring. Send an event to one team or broadcast "
        "to all. Start around week 7, one event per round. The dice button issues a random one "
        "if you're short on time.",
        steps=[
            "Pick a category, then a specific event (its exposed assumption is shown).",
            "Choose a target: one team, or 'All teams' to broadcast.",
            "Set the round, then click Issue event.",
            "Or click the 🎲 button to issue a random event to everyone.",
        ],
        terms=[
            ("Category", "The kind of shock: Customer, Competitive, Operational, Regulatory & "
             "Ethical, or Financial."),
            ("Exposed assumption", "The belief this event pressures — the teaching point."),
            ("Broadcast", "Send the same event to every team at once."),
        ],
    )
    teams = db.list_teams()

    with st.form("issue_event", clear_on_submit=True):
        category = st.selectbox(
            "Category", list(content.MARKET_EVENTS.keys()),
            help="The type of shock to introduce.")
        options = content.MARKET_EVENTS[category]
        idx = st.selectbox(
            "Event", range(len(options)), format_func=lambda i: options[i][0],
            help="The specific event. Each targets a common hidden assumption.")
        text, exposes = options[idx]
        st.caption(f"Exposes assumption: {exposes}")
        target = st.selectbox(
            "Target", ["All teams (broadcast)"] + [t["name"] for t in teams],
            help="Send to one team, or broadcast to the whole cohort.")
        rnd = st.number_input(
            "Round", 1, logic.total_rounds(), db.current_round(),
            help="Which round this event belongs to. Defaults to the current round.")
        if st.form_submit_button("Issue event",
                                 help="Send this event to the chosen target."):
            if target == "All teams (broadcast)":
                db.add_event(None, int(rnd), category, text, exposes)
            else:
                tid = next(t["id"] for t in teams if t["name"] == target)
                db.add_event(tid, int(rnd), category, text, exposes)
            st.success("Event issued.")
            st.rerun()

    if st.button("🎲 Issue a random event to all teams",
                 help="Pick a random category and event and broadcast it to everyone this round."):
        cat = random.choice(list(content.MARKET_EVENTS.keys()))
        text, exposes = random.choice(content.MARKET_EVENTS[cat])
        db.add_event(None, db.current_round(), cat, text, exposes)
        st.success(f"Random {cat} event issued.")
        st.rerun()

    st.divider()
    st.write("### Event history")
    st.caption("Everything you've issued so far.")
    for e in db.list_events(None):
        scope = "All" if e["team_id"] is None else (db.get_team(e["team_id"]) or {}).get("name", "?")
        st.write(f"- R{e['round']} · **{e['category']}** · {scope} · {e['text']}")


# --------------------------------------------------------------------------- #
# Pivot committee
# --------------------------------------------------------------------------- #
def pivot_committee():
    st.subheader("⚖️ Pivot Committee")
    st.caption("🔧 Optional / manual — the Auto-Director can decide pivot petitions by "
               "recommendation. Use this page only to review or override those decisions yourself.")
    _guide(
        "Teams can't just declare a pivot — they file a petition and you rule on it. Your job "
        "is to check that the change is driven by evidence, not by frustration. Read each "
        "petition, then choose a decision. Approving (or approving conditionally) can "
        "automatically charge the team the change cost they proposed. Use 'Random Change' when "
        "a pivot looks unjustified — that's a teaching signal, not just a rejection.",
        steps=[
            "Expand a pending petition and read all fields.",
            "Choose a decision from the dropdown.",
            "Add a committee note explaining your reasoning (students see this).",
            "Leave 'Charge the change cost' ticked to deduct the cost on approval.",
            "Click Record decision.",
        ],
        terms=[
            ("Approved / Conditional", "The pivot is justified (Conditional = with strings)."),
            ("Needs Evidence", "Promising, but come back with more proof first."),
            ("Rejected", "Not justified by the evidence provided."),
            ("Random Change", "Looks like swapping ideas without evidence — flagged as such."),
        ],
    )
    pivots = db.list_pivots(None)
    pending = [p for p in pivots if p["status"] == "Submitted"]
    st.write(f"**{len(pending)} pending petition(s)**")
    if not pivots:
        st.info("No pivot petitions submitted yet.")
    for p in pivots:
        team = db.get_team(p["team_id"]) or {}
        with st.expander(f"[{p['status']}] {team.get('name','?')} · {p['proposed_change'][:50]}"):
            st.write(f"**Original assumption:** {p['original_assum']}")
            st.write(f"**Challenging evidence:** {p['challenge_evid']}")
            st.write(f"**Affected block:** {p['affected_block']}")
            if p.get("pivot_type"):
                st.write(f"**Pivot type:** {p['pivot_type']}")
            st.write(f"**Proposed change:** {p['proposed_change']}")
            st.write(f"**Change cost:** ${p['change_cost']:,.0f}")
            st.write(f"**New assumptions:** {p['new_assumptions']}")
            st.write(f"**Evidence needed:** {p['evidence_needed']}")
            decision = st.selectbox(
                "Decision", content.PIVOT_DECISIONS, key=f"pdec_{p['id']}",
                help="Approved/Conditional = justified; NeedsEvidence = get more proof; "
                     "Rejected = not justified; RandomChange = unjustified idea-swap.")
            note = st.text_input(
                "Committee note", value=p["committee_note"] or "", key=f"pnote_{p['id']}",
                help="Your reasoning, shown to the team on their Pivot page.")
            charge = st.checkbox(
                "Charge the change cost on approval", value=True, key=f"pchg_{p['id']}",
                help="If ticked and you approve, the team's proposed change cost is deducted "
                     "from their capital.")
            if st.button("Record decision", key=f"pbtn_{p['id']}",
                         help="Save the decision (and charge the cost if applicable)."):
                db.decide_pivot(p["id"], decision, note)
                if decision in ("Approved", "Conditional") and charge and p["change_cost"]:
                    db.adjust_resources(p["team_id"], money=-p["change_cost"], kind="pivot",
                                        description="Pivot change cost", allow_negative=True)
                st.success("Decision recorded.")
                st.rerun()


# --------------------------------------------------------------------------- #
# Dashboard scoring
# --------------------------------------------------------------------------- #
def scoring():
    st.subheader("📊 Set Dashboard Scores")
    st.caption("🔧 Optional / manual — for hand-setting the ten dimension scores. Most directors "
               "use the automated **Round Scores** page instead and never open this one.")
    _guide(
        "Grade each team on ten performance dimensions, 0–100, once per round. These scores "
        "drive the student dashboard and — for three of them — the venture valuation. Hover any "
        "slider to see what that dimension means. Scores are stored per round, so you can track "
        "improvement over the semester.",
        steps=[
            "Pick the team and confirm the round.",
            "Set each dimension slider 0–100 (hover for its meaning).",
            "Click Save scores. The resulting valuation is shown below.",
        ],
        terms=[
            ("Dimension", "One quality being graded, e.g. Customer Insight or Evidence Strength."),
            ("Valuation drivers", "Evidence Strength, Business-Model Coherence, and Team "
             "Execution feed directly into the venture valuation."),
        ],
    )
    teams = db.list_teams()
    if not teams:
        st.info("No teams yet. Create teams on the Team Setup page first.")
        return
    team = st.selectbox("Team", teams, format_func=lambda t: t["name"],
                        help="Which team you're scoring.")
    current = db.latest_scores(team["id"])

    with st.form("score_form"):
        rnd = st.number_input(
            "Round", 1, logic.total_rounds(), db.current_round(),
            help="Which round these scores are for. Scores are kept per round.")
        new_scores = {}
        for name, meaning in content.DASHBOARD_DIMENSIONS:
            new_scores[name] = st.slider(
                name, 0, 100, int(current.get(name, 50)),
                help=meaning, key=f"sc_{team['id']}_{name}")
        if st.form_submit_button("Save scores",
                                 help="Store these scores for the selected round."):
            for name, val in new_scores.items():
                db.set_score(team["id"], int(rnd), name, val)
            st.success("Scores saved.")
            st.rerun()

    val = logic.compute_valuation(team["id"])
    st.metric("Resulting valuation", f"${val['valuation']:,.0f}",
              help="Recomputed from the latest scores using the valuation formula.")


# --------------------------------------------------------------------------- #
# Round Scores — one automated 0–100 grade per team for the committed round work
# --------------------------------------------------------------------------- #
def _round_score_email(team, rnd, rs):
    comp = rs["components"]
    _labels = {"commitment": "Commitment / completion", "evidence": "Evidence quality",
               "coherence": "Model coherence", "concepts": "Concept coverage",
               "ai_verification": "AI verification"}
    lines = [f"Round {rnd} score for {team['name']}: {rs['score']:.0f}/100 "
             f"({rs['grade']}).", "",
             "How it breaks down (only what you could do this round is counted):"]
    for k in logic.ROUND_SCORE_COMPONENTS:
        if comp[k] is None:
            lines.append(f"  • {_labels[k]}: not available this round (not counted)")
        else:
            lines.append(f"  • {_labels[k]}: {comp[k]:.0f}")
    if rs.get("concept_answered"):
        lines.append(f"    (of your concept answers, {rs['concept_aligned']}/"
                     f"{rs['concept_answered']} were tied to your territory/venture — "
                     "answers grounded in your business score higher)")
    if rs["penalty"]:
        lines.append(f"  • Risk penalty: -{rs['penalty']:.0f} "
                     f"({rs['exposed_assumptions']} important untested assumption(s))")
    lines += ["", ("You committed this round's work before scoring." if rs["committed"]
                   else "Note: this round was scored on your work as-is (not formally committed)."),
              "", "— The Venture Foundry Director"]
    return {"subject": f"Round {rnd} score — {team['name']}", "body": "\n".join(lines)}


def round_scores():
    st.subheader("🏁 Round Scores (out of 100)")
    _guide(
        "Each team gets a 0–100 round score built from three strands — **reasoning** (60), "
        "**completion** (25) and **reflection** (15) by default — following the course "
        "decision of 2026-11-11. Reasoning is the weighted level (0–4) of up to five "
        "criteria: R1 Claims, R2 Test design, R3 Interpretation, R4 Revision, R5 Pitch "
        "integrity; a criterion only counts once its tool is in play, and every level shows "
        "its reasons. Completion is the round's committed checklist plus concept coverage "
        "(first-attempt weighted). Reflection here is journal completion; your sampled ratings "
        "are added in the **Gradebook**. These are instructional estimates — adjust any "
        "finalized round with a reason.",
        steps=[
            "Set the strand weights for this section (they're normalized).",
            "Pick the round and read the table; expand a team to see each criterion's reasons.",
            "Correct a finalized round below if needed (reason required).",
            "Optionally email a team its breakdown.",
        ],
        terms=[
            ("Finalized", "Frozen when the round advanced — later work or settings don't change it."),
            ("Not counted", "A criterion whose tool isn't in play yet; weights renormalize."),
            ("Venture bonus", "Up to +5 by valuation rank tier in the section — Gradebook only."),
        ],
    )
    teams = db.list_teams()
    if not teams:
        st.info("No teams yet. Create teams on the Team Setup page first.")
        return

    cfg = logic.get_round_score_config()
    gcfg = logic.get_grade_config()

    # ---- Strand weights (per section) --------------------------------------
    st.markdown("### 🎚️ Strand weights (this section)")
    with st.form("grade_weights"):
        c1, c2, c3 = st.columns(3)
        wr = c1.number_input("Reasoning", 0, 100, int(gcfg["weights"]["reasoning"]))
        wc = c2.number_input("Completion", 0, 100, int(gcfg["weights"]["completion"]))
        wf = c3.number_input("Reflection", 0, 100, int(gcfg["weights"]["reflection"]))
        b1, b2 = st.columns(2)
        if b1.form_submit_button("Save weights"):
            logic.set_grade_config({"reasoning": wr, "completion": wc, "reflection": wf})
            st.rerun()
        if b2.form_submit_button("Reset to 60 / 25 / 15"):
            logic.set_grade_config(content.GRADE_WEIGHTS)
            st.rerun()
    st.caption("Changes apply to rounds that are still open; finalized rounds keep the weights "
               "they were frozen with.")

    # ---- Scores table --------------------------------------------------------
    st.markdown("### 📋 Scores")
    rnd = st.number_input("Round to score", 1, logic.total_rounds(), db.current_round(),
                          help="The current round is computed live. Rounds that have ended show "
                               "the score frozen when the round closed.")
    rnd = int(rnd)
    ds = logic.deadline_status(rnd)
    if ds["set"]:
        st.caption(f"⏰ Decisions due: **{ds['due_text']}** "
                   + ("· deadline passed" if ds["passed"] else f"· {ds['remaining']}"))
    else:
        st.caption("🗓️ No decision deadline is set for this round (set advance times on "
                   "**Schedule & Timing**).")

    def _cell(v):
        return "n/a" if v is None else v

    rows = []
    scored = {}
    for t in teams:
        rs = logic.round_score(t["id"], rnd, cfg)
        scored[t["id"]] = rs
        sd = rs.get("strands") or {}
        crit = sd.get("criteria") or {}
        rows.append({
            "Team": t["name"],
            "Status": "🔒 Finalized" if rs.get("finalized") else "Live",
            "Score /100": rs["score"],
            "Adj.": rs.get("adjustment", 0) or 0,
            "Grade": rs["grade"],
            "Commit": "✅" if rs["committed"] else "—",
            "Reasoning": _cell(sd.get("reasoning")),
            "Completion": _cell(sd.get("completion")),
            "Reflection": _cell(sd.get("reflection")),
            **{code: (crit[code]["level"] if code in crit else "n/a")
               for code, _n, _w in logic.REASONING_CRITERIA},
            "Rubric": rs.get("rubric_version") or content.ROUND_RUBRIC_VERSION,
        })
    st.dataframe(sorted(rows, key=lambda r: r["Score /100"], reverse=True),
                 width="stretch", hide_index=True)
    st.caption("R1–R5 are criterion levels (0–4); **n/a** = not in play this round (weights "
               "renormalize). Rounds frozen before Stage 2 (rubric rs-1) have no strands.")
    with st.expander("🔍 Why — criterion reasons by team"):
        for t in teams:
            sd = scored[t["id"]].get("strands") or {}
            st.markdown(f"**{t['name']}** — reasoning {sd.get('reasoning', 'n/a')}, "
                        f"completion {sd.get('completion', 'n/a')}, reflection {sd.get('reflection', 'n/a')}")
            for code, c in (sd.get("criteria") or {}).items():
                st.caption(f"{code} {c['name']} — level {c['level']}/4: " + "; ".join(c["reasons"]))
    if any(v.get("finalized") for v in scored.values()):
        st.caption("🔒 **Finalized** rounds show the score saved when the round closed — later "
                   "work and the sensitivity settings above don't change them. To correct one, "
                   "use *Correct a finalized score* below (a reason is required and kept).")
    else:
        st.caption("This round is still open: scores recompute live from current work and your "
                   "sensitivity settings above, and are frozen when the round advances.")
    st.caption("**Concept answers that reference the team's territory/venture score higher than "
               "generic ones.**")

    # ---- Corrections to a finalized round -----------------------------------
    if rnd < db.current_round():
        with st.expander("🛠️ Correct a finalized score"):
            st.caption("Adjust adds or removes points on top of the frozen automated score. "
                       "Recompute re-scores the round from the team's CURRENT work and current "
                       "settings (use sparingly — e.g. after you fix a data error). Both are "
                       "logged with your reason, and the team sees adjustments and reasons on "
                       "My Venture.")
            ct = st.selectbox("Team", teams, format_func=lambda t: t["name"], key="rs_fix_team")
            cur_rs = scored[ct["id"]]
            st.write(f"Automated: **{cur_rs.get('auto_score', cur_rs['score'])}** · adjustment "
                     f"**{cur_rs.get('adjustment', 0):+g}** · shown: **{cur_rs['score']}**")
            adj = st.number_input("Adjustment (points, replaces the current adjustment)",
                                  -100.0, 100.0, float(cur_rs.get("adjustment", 0) or 0), 1.0,
                                  key=f"rs_adj_{ct['id']}_{rnd}")
            why = st.text_input("Reason (required)", key=f"rs_why_{ct['id']}_{rnd}")
            b1, b2 = st.columns(2)
            if b1.button("Save adjustment", key=f"rs_adj_btn_{ct['id']}_{rnd}"):
                ok, msg = logic.adjust_round_result(ct["id"], rnd, adj, why)
                (st.success if ok else st.error)(msg)
                if ok:
                    st.rerun()
            if b2.button("Recompute from current work", key=f"rs_rec_btn_{ct['id']}_{rnd}"):
                ok, msg = logic.recompute_round_result(ct["id"], rnd, why)
                (st.success if ok else st.error)(msg)
                if ok:
                    st.rerun()
            hist = cur_rs.get("history") or []
            if hist:
                st.caption("History: " + " · ".join(
                    f"{h.get('at', '')[:16]} {h.get('action')}"
                    + (f" ({h['reason']})" if h.get("reason") else "") for h in hist))

    # ---- Per-team detail + email --------------------------------------------
    st.markdown("### ✉️ Send a score to a team")
    team = st.selectbox("Team", teams, format_func=lambda t: t["name"],
                        key="rs_team", help="Preview and send this team's score email.")
    rs = scored[team["id"]]
    m1, m2, m3 = st.columns(3)
    m1.metric("Round score", f"{rs['score']:.0f}/100", rs["grade"])
    m2.metric("Committed?", "Yes" if rs["committed"] else "No")
    m3.metric("Risk penalty", f"-{rs['penalty']:.0f}")
    email = _round_score_email(team, rnd, rs)
    _rsk = f"scoreprev_{team['id']}"
    with _sticky_expander("Preview / edit score email", _rsk):
        subj = st.text_input("Subject", value=email["subject"], key=f"rs_subj_{team['id']}",
                             on_change=_keep_open, args=(_rsk,))
        ai_txt = _ai_comment_button(team["id"], f"rs_{team['id']}", rnd, keep_open_key=_rsk)
        default_body = email["body"]
        if ai_txt:
            default_body += f"\n\n✨ Coach's note:\n{ai_txt}"
        body = st.text_area("Body", value=default_body, height=280,
                            key=f"rs_body_{team['id']}_{'ai' if ai_txt else 'plain'}",
                            on_change=_keep_open, args=(_rsk,))
        if st.button("Send to team Inbox", key=f"rs_send_{team['id']}",
                     on_click=_keep_open, args=(_rsk,)):
            db.add_message(team["id"], subj, body, rnd)
            st.success("Sent.")
    if st.button("Send suggested score to all teams", key="rs_send_all"):
        for t in teams:
            e = _round_score_email(t, rnd, scored[t["id"]])
            db.add_message(t["id"], e["subject"], e["body"], rnd)
        st.success(f"Sent Round {rnd} scores to every team.")


# --------------------------------------------------------------------------- #
# Gradebook — course-level grade per student (decided 2026-11-11):
#   reasoning 60 / completion 25 / reflection 15 + venture bonus up to 5 (rank tier).
# --------------------------------------------------------------------------- #
def gradebook_page():
    st.subheader("📒 Gradebook")
    _guide(
        "One row per student. **Reasoning** and **completion** are the team's averages over "
        "finished (frozen) rounds; **reflection** is the student's own: half journal "
        "completion (entries tied to an assumption count fully) and half your ratings of a "
        "sampled entry every few rounds. **Weighted** applies this section's strand weights "
        "(Round Scores page). The **venture bonus** adds up to 5 points by the team's "
        "simulated valuation rank in the section (top third +5, middle +2.5, bottom 0). All "
        "automated parts are instructional estimates you can adjust per round with a reason.",
        steps=["Rate the sampled journal entries below (Beginning / Proficient / Exemplary).",
               "Review the table; adjust any round on Round Scores if needed.",
               "Download the CSV for your LMS."],
    )
    rows = logic.gradebook()
    if not rows:
        st.info("No teams yet.")
        return
    if all(r["rounds"] == 0 for r in rows):
        st.info("No round has finished yet — the gradebook fills in as rounds are frozen.")
    st.dataframe([{"Team": r["team"], "Student": r["student"], "Reasoning": r["reasoning"],
                   "Completion": r["completion"], "Reflection": r["reflection"],
                   "Ratings": r["ratings"], "Round adj. (avg)": r["adjustment"],
                   "Weighted /100": r["weighted"], "Venture bonus": r["venture_bonus"],
                   "Final": r["final"]} for r in rows],
                 width="stretch", hide_index=True)
    import csv
    import io
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
    w.writeheader()
    w.writerows(rows)
    st.download_button("⬇️ Download gradebook (CSV)", buf.getvalue().encode("utf-8"),
                       file_name=f"gradebook_game{db.active_game_id()}.csv", mime="text/csv")

    st.divider()
    st.markdown("### 📝 Reflection reading (sampled)")
    st.caption(f"Rate one entry per student per {content.REFLECTION_SAMPLE_EVERY} rounds — the "
               "latest entry in each block is suggested. Ratings feed half of each student's "
               "reflection strand.")
    cur = db.current_round()
    teams = db.list_teams()
    team = st.selectbox("Team", teams, format_func=lambda t: t["name"], key="gb_team")
    ratings = {r["reflection_id"]: r for r in db.list_reflection_ratings(team["id"])}
    names = logic.team_member_names(team) or sorted(
        {r["student_name"] for r in db.list_reflections(team["id"]) if r.get("student_name")})
    if not names:
        st.caption("No journal entries yet.")
    for nm in names:
        for r in logic.reflection_sample(team["id"], nm, cur):
            done = ratings.get(r["id"])
            with st.expander(f"{nm} · Round {r['round']}"
                             + (f" · rated {done['rating']}" if done else " · not rated")):
                for lbl, k in (("Expected", "expected"), ("What happened", "occurred"),
                               ("Changed my mind?", "changed_mind"),
                               ("Do differently", "differently"), ("Contribution", "contribution")):
                    if (r.get(k) or "").strip():
                        st.write(f"**{lbl}:** {r[k]}")
                if r.get("assumption_id"):
                    a = db.get_assumption(team["id"], r["assumption_id"])
                    st.caption(f"About assumption: {(a or {}).get('text', '?')}")
                opts = list(content.REFLECTION_RATINGS)
                pick = st.radio("Rating", opts, horizontal=True, key=f"gb_r_{r['id']}",
                                index=opts.index(done["rating"]) if done else 1)
                note = st.text_input("Note (optional)", value=(done or {}).get("note") or "",
                                     key=f"gb_n_{r['id']}")
                if st.button("Save rating", key=f"gb_s_{r['id']}"):
                    db.rate_reflection(r["id"], team["id"], pick, note)
                    st.rerun()


# --------------------------------------------------------------------------- #
# Evidence Review — the short weekly queue that releases (or withholds) credit for
# strong or flagged evidence claims, plus assumption-status overrides.
# --------------------------------------------------------------------------- #
def _evidence_csv(teams):
    import csv
    import io
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["team", "evidence_id", "round", "origin", "type", "strength", "direction",
                "assumption_id", "who_context", "collected_on", "sample_n", "description",
                "justification", "limitations", "review_status", "review_note", "credits"])
    for t in teams:
        for e in db.list_evidence(t["id"]):
            w.writerow([t["name"], e["id"], e.get("round"), e.get("origin") or "Real-world (legacy)",
                        e["evidence_type"], e["strength"], e.get("direction"),
                        e.get("assumption_id"), e.get("source"), e.get("collected_on"),
                        e.get("sample_n"), e["description"], e.get("justification"),
                        e.get("limitations"), logic.evidence_review_label(e),
                        e.get("review_note"), e["credits_award"]])
    return buf.getvalue().encode("utf-8")


def evidence_review():
    st.subheader("🔎 Evidence Review")
    _guide(
        "Strong evidence claims (behavioral, strength "
        f"{content.EVIDENCE_AUTO_ACCEPT_MAX_STRENGTH + 1}+) and items whose wording was flagged "
        "wait here. A team gets a small base credit when it logs an item; the rest is released "
        "when you accept it. Your decision is final for that item's credits and is shown to the "
        "team with your note. Supporting and contradicting evidence are paid the same.",
        steps=[
            "Read the claim, who/context, sample, and the team's justification.",
            "Accept it, downgrade it to the evidence type it really is, ask for an artifact "
            "(e.g. the signed LOI or payment record), or mark it a duplicate.",
            "Use 'Accept all unflagged' to clear routine items quickly.",
            "Override an assumption's status below only when the automatic status is wrong.",
        ],
        terms=[
            ("Downgrade", "Re-rate to a lower ladder type; credits are settled to match."),
            ("Needs artifact", "Holds the release until the team shows proof; base credit kept."),
            ("Duplicate", "A re-log of an item already counted; all its credits are returned."),
            ("Legacy", "Items logged before reviews existed keep their original credits."),
        ],
    )
    teams = db.list_teams()
    if not teams:
        st.info("No teams yet. Create teams on the Team Setup page first.")
        return
    by_id = {t["id"]: t for t in teams}
    queue = logic.review_queue([t["id"] for t in teams], db.current_round())
    st.metric("Waiting for review", len(queue),
              help="Strength 7+ claims, flagged wording, possible duplicates, overridden "
                   "experiment outcomes, plus one random spot-check per team this round.")
    flash = st.session_state.pop("_rev_flash", None)
    if flash:
        st.success(flash)

    unflagged = [e for e in queue if e["review_status"] == "Pending review"
                 and not e.get("similar_to")
                 and not logic.evidence_flags(e["description"], e["source"], e["strength"])
                 and not (e.get("source") or "").startswith("Experiment #")]
    if unflagged:
        if st.button(f"✅ Accept all {len(unflagged)} unflagged pending item(s)",
                     help="Accepts every pending item whose wording raised no flag. Flagged "
                          "items and overridden experiment results still need a look."):
            n = 0
            for e in unflagged:
                ok, _, _ = logic.review_evidence(e["team_id"], e["id"], "accept",
                                                 "Accepted (bulk)")
                n += ok
            st.session_state["_rev_flash"] = f"Accepted {n} item(s)."
            st.rerun()

    ladder = [lbl for lbl, _ in content.EVIDENCE_LADDER]
    for e in queue:
        t = by_id.get(e["team_id"])
        if not t:
            continue
        efl = logic.evidence_flags(e["description"], e["source"], e["strength"])
        with st.expander(f"{'🎲' if e.get('_spot_check') else '⚠️' if efl else '•'} "
                         f"{t['name']} · #{e['id']} · "
                         f"[{e['strength']}/10] {e['description'][:70]}"
                         + (" · spot check" if e.get("_spot_check") else "")
                         + (" · needs artifact" if e["review_status"] == "Needs artifact" else "")):
            if e.get("_spot_check"):
                st.caption("🎲 Random spot-check of an auto-accepted item (already paid). Accept "
                           "if it holds up; downgrade or mark duplicate if not.")
            if e.get("similar_to"):
                sim = db.get_evidence(t["id"], e["similar_to"])
                st.warning(f"Possible duplicate of #{e['similar_to']}: "
                           f"“{(sim or {}).get('description', '?')[:90]}”")
            st.write(f"**Type:** {e['evidence_type']}  ·  **Who / context:** {e['source'] or '—'}"
                     + (f"  ·  **n =** {e['sample_n']}" if e.get("sample_n") else "")
                     + (f"  ·  **Collected:** {e['collected_on']}" if e.get("collected_on") else "")
                     + f"  ·  **Round:** {e.get('round') or '—'}")
            if e.get("assumption_id"):
                a = db.get_assumption(t["id"], e["assumption_id"])
                st.write(f"**Assumption:** {(a or {}).get('text', '?')} — "
                         f"*{e.get('direction') or 'no direction'}*")
            if e.get("interpretation"):
                st.write(f"**Interpretation:** {e['interpretation']}")
            st.write(f"**Team's justification:** {e.get('justification') or '—'}")
            if e.get("strength_reasons"):
                try:
                    st.caption("Strength reasons (from the team's four answers): "
                               + "; ".join(json.loads(e["strength_reasons"])))
                except (ValueError, TypeError):
                    pass
            if e.get("limitations"):
                st.write(f"**Limitations:** {e['limitations']}")
            for f in efl:
                st.warning("🔎 " + f + " *(wording heuristic — may be wrong)*")
            st.caption(f"Credits so far: {e['credits_award']} · accepting pays up to "
                       f"{content.EVIDENCE_BASE_CREDIT + logic.evidence_release(e['strength']):g} in total.")
            note = st.text_input("Note to the team (required for downgrade / artifact / duplicate)",
                                 key=f"rv_note_{e['id']}")
            c1, c2, c3, c4 = st.columns([1, 2, 1.3, 1])
            if c1.button("Accept", key=f"rv_acc_{e['id']}", type="primary"):
                ok, msg, d = logic.review_evidence(t["id"], e["id"], "accept", note)
                st.session_state["_rev_flash"] = f"#{e['id']}: {msg} ({d:+g} credits)" if ok else None
                (st.rerun() if ok else st.error(msg))
            lower = [lbl for lbl in ladder if content.EVIDENCE_LADDER_MAP[lbl] < (e["strength"] or 0)]
            if lower:
                nt = c2.selectbox("Downgrade to", lower, index=len(lower) - 1,
                                  key=f"rv_type_{e['id']}", label_visibility="collapsed")
                if c2.button("Downgrade", key=f"rv_dn_{e['id']}"):
                    ok, msg, d = logic.review_evidence(t["id"], e["id"], "downgrade", note, nt)
                    st.session_state["_rev_flash"] = f"#{e['id']}: {msg} ({d:+g} credits)" if ok else None
                    (st.rerun() if ok else st.error(msg))
            if c3.button("Needs artifact", key=f"rv_art_{e['id']}"):
                ok, msg, d = logic.review_evidence(t["id"], e["id"], "needs_artifact", note)
                st.session_state["_rev_flash"] = f"#{e['id']}: {msg}" if ok else None
                (st.rerun() if ok else st.error(msg))
            if c4.button("Duplicate", key=f"rv_dup_{e['id']}"):
                ok, msg, d = logic.review_evidence(t["id"], e["id"], "duplicate", note)
                st.session_state["_rev_flash"] = f"#{e['id']}: {msg} ({d:+g} credits)" if ok else None
                (st.rerun() if ok else st.error(msg))

    st.divider()
    st.markdown("### 🧪 Simulation pathway (per team)")
    st.caption("For teams that can't reach real customers in time. Enabled teams get a "
               "'Simulated run' on each experiment: results are generated from hidden "
               "territory parameters, labelled SIMULATION everywhere, can't be re-rolled, and "
               "count toward assumptions and venture value — never toward reasoning-quality "
               "evidence scores.")
    scols = st.columns(min(4, len(teams)) or 1)
    for i, t in enumerate(teams):
        on = logic.sim_enabled(t["id"])
        new = scols[i % len(scols)].checkbox(t["name"], value=on, key=f"sim_on_{t['id']}")
        if new != on:
            logic.set_sim_enabled(t["id"], new)
            st.rerun()

    st.divider()
    st.markdown("### Assumption status overrides")
    st.caption("Statuses are normally automatic: a resolved pre-registered experiment, or "
               f"{content.ASSUMPTION_SETTLE_MIN_ITEMS}+ accepted items pointing one way with "
               f"combined strength {content.ASSUMPTION_SETTLE_MIN_STRENGTH}+, sets Supported or "
               "Refuted. Override only when that's wrong; the team sees your reason.")
    team = st.selectbox("Team", teams, format_func=lambda t: t["name"], key="rv_ateam")
    assums = db.list_assumptions(team["id"])
    if not assums:
        st.caption("No assumptions yet.")
    for a in assums:
        src = a.get("status_source") or "legacy"
        c1, c2, c3, c4 = st.columns([4, 1.6, 2.4, 1])
        c1.write(f"[{a['status']} · {src}] {a['text'][:90]}")
        choice = c2.selectbox("Status", ["auto"] + content.ASSUMPTION_ALL_STATUSES,
                              key=f"rv_as_{a['id']}", label_visibility="collapsed",
                              help="'auto' releases an override back to the evidence rules.")
        why = c3.text_input("Reason", key=f"rv_asr_{a['id']}", label_visibility="collapsed",
                            placeholder="reason (required)")
        if c4.button("Set", key=f"rv_asb_{a['id']}"):
            ok, msg = logic.instructor_set_assumption_status(team["id"], a["id"], choice, why)
            (st.success if ok else st.error)(msg)
            if ok:
                st.rerun()

    st.divider()
    st.download_button("⬇️ Download all evidence (CSV)", _evidence_csv(teams),
                       file_name=f"evidence_game{db.active_game_id()}.csv", mime="text/csv",
                       help="Every item in this game, with origin, direction, review status and "
                            "credits — for your records or grading spreadsheet.")


# --------------------------------------------------------------------------- #
# Value Proposition Auction oversight
# --------------------------------------------------------------------------- #
def vp_auction():
    st.subheader("💠 VP Auction Oversight")
    st.caption("🔧 Optional / manual — quality-control for teams' self-reported evidence support. "
               "Safe to skip unless you want to override a team's proposition values.")
    _guide(
        "In the Value Proposition Auction, teams bet Venture Tokens on their competing ideas "
        "and the app automatically taxes overconfidence and rewards evidence-based redirection. "
        "Your role here is quality control: teams set each proposition's evidence support "
        "themselves, and you can override any value that doesn't match the real evidence — which "
        "changes the tax and dividend they receive next round.",
        steps=[
            "Pick the team.",
            "Review each proposition and its self-reported evidence support.",
            "Override any value that's inflated or understated, then click Override.",
            "Check the auction results table to see their alignment, tax, and dividend history.",
        ],
        terms=[
            ("Evidence support", "0–10 rating of how well real evidence backs a proposition."),
            ("Alignment", "Tokens weighted by evidence support; higher means better-justified bets."),
            ("Tax / Dividend", "Auto-applied credit penalty (overconfidence) or reward (learning)."),
        ],
    )
    teams = db.list_teams()
    if not teams:
        st.info("No teams yet. Create teams on the Team Setup page first.")
        return
    team = st.selectbox("Team", teams, format_func=lambda t: t["name"],
                        help="Which team's auction to review.")

    props = db.list_value_props(team["id"])
    if not props:
        st.info("This team has not created any value propositions yet.")
    else:
        st.write("### Propositions & evidence support")
        st.caption("Override a rating to match the real evidence quality; it affects the next "
                   "auction's tax and dividend.")
        for p in props:
            c1, c2 = st.columns([3, 2])
            c1.write(f"**{p['name']}** — {p['tokens']} tokens")
            c1.caption(p["description"] or "")
            new_ev = c2.slider(
                "Evidence support", 0, 10, int(p["evidence_strength"]),
                key=f"iv_vpev_{p['id']}",
                help="Your assessment of how well evidence backs this proposition, 0–10. "
                     "Overriding here overrules the team's self-rating.")
            if c2.button("Override", key=f"iv_vpupd_{p['id']}",
                         help="Save your evidence-support rating for this proposition."):
                db.update_value_prop(p["id"], evidence_strength=new_ev)
                st.rerun()

    st.divider()
    st.write("### Auction results")
    results = db.list_vp_results(team["id"])
    if results:
        st.dataframe(
            [{"When": r["created_at"], "Round": r["round"], "Tokens": r["total_tokens"],
              "Alignment": r["alignment"], "Prev": r["prev_alignment"],
              "Tax": r["tax"], "Dividend": r["dividend"], "Net": r["net_credits"]}
             for r in results],
            width="stretch", hide_index=True,
        )
    else:
        st.caption("No auction rounds run yet.")


# --------------------------------------------------------------------------- #
# Cohort overview & submissions
# --------------------------------------------------------------------------- #
def overview():
    st.subheader("🗺️ Cohort Overview")
    _guide(
        "Your at-a-glance view of every team: resources, valuation, evidence, and risk in one "
        "table. Use it to spot teams coasting on weak evidence or ignoring big risks. Below the "
        "table is a reminder of the multiple recognition categories (so one lucky idea can't "
        "dominate) and a per-team inspector for their canvases, assumptions, experiments, and "
        "reflections. Nothing to enter here — it's read-only.",
        terms=[
            ("Valuation", "The team's current simulated venture value."),
            ("Behavioral", "Count of strong (behavior-based) evidence items."),
            ("High-risk untested", "Important assumptions with no evidence — a red flag."),
            ("Recognition dimensions", "The several ways teams can 'win,' beyond raw score."),
        ],
    )
    teams = db.list_teams()
    if not teams:
        st.info("No teams yet. Create teams on the Team Setup page first.")
        return
    rows = []
    for t in teams:
        val = logic.compute_valuation(t["id"])
        esum = logic.evidence_summary(t["id"])
        arep = logic.assumption_risk_report(t["id"])
        eff = logic.experiment_efficiency(t["id"])
        flagged = sum(1 for e in db.list_counted_evidence(t["id"])
                      if logic.evidence_flags(e["description"], e["source"], e["strength"]))
        in_review = sum(1 for e in db.list_evidence(t["id"])
                        if e.get("review_status") in ("Pending review", "Needs artifact"))
        rows.append({
            "Team": f"{logic.team_identity(t)['mascot']} {logic.team_identity(t)['display']}",
            "Stage": t["stage"], "Capital": f"${t['capital']:,.0f}",
            "Credits": round(t["evidence_credits"], 1), "Valuation": f"${val['valuation']:,.0f}",
            "Evidence-backed": f"{val['evidence_coverage']*100:.0f}%",
            "Evidence items": esum["count"], "Behavioral": esum["behavioral"],
            "⚠️ Flagged evidence": flagged, "⏳ In review": in_review,
            "High-risk untested": len(arep["exposed"]), "Experiments": eff["experiments"],
        })
    st.dataframe(rows, width="stretch", hide_index=True)
    st.caption("**Evidence-backed** = how much of the venture's value is earned by evidence "
               "(tested important assumptions + evidence strength); it discounts the valuation, "
               "so early rounds are low by design. **⚠️ Flagged evidence** = items whose wording "
               "may not match the strength the team chose (likely opinion logged as behavior, or "
               "vice-versa) — a coaching signal, not an automatic penalty.")

    # ---- Perspective coverage (rotating Decision-Journal lenses) --------------
    st.markdown("### 🎭 Perspective coverage")
    _pm = logic.perspective_mode(db.active_game_id())
    st.caption(f"Which journal perspectives (lenses) each team has taken across all rounds — a "
               f"check that everyone is practising every lens, not just one. Assignment mode: "
               f"**{'Random' if _pm == 'random' else 'Team-controlled'}** (change it on Round "
               f"Control). Numbers are how many entries used that lens.")
    short = {"Venture Architect": "Architect", "Customer Advocate": "Customer",
             "Experiment Lead": "Experiment", "Financial Skeptic": "Finance",
             "Evidence Auditor": "Auditor", "Responsible Innovation Officer": "Responsible"}
    prows = []
    for t in teams:
        cov = logic.perspective_coverage(t["id"])
        row = {"Team": logic.team_identity(t)["display"],
               "Covered": f"{cov['covered']}/{cov['total']}"}
        for name, n in cov["counts"].items():
            row[short.get(name, name)] = int(n)   # keep the column numeric (0 = not taken)
        prows.append(row)
    st.dataframe(prows, width="stretch", hide_index=True)
    st.caption("A team stuck at a low 'Covered' number (or with all entries in one column) isn't "
               "rotating perspectives — nudge them to vary the lens each round.")

    # Fairness check — are all teams starting on equal footing?
    diff = db.get_setting("difficulty", "not set")
    bal = logic.cohort_balance(teams)
    if bal:
        if bal["balanced"]:
            st.success(f"⚖️ Balanced cohort — every team has identical starting resources "
                       f"(difficulty: **{diff}**). Equal opportunity for success.")
        else:
            st.warning(
                f"⚖️ Resources are uneven across teams (difficulty: **{diff}**). "
                f"Capital spread ${bal['capital']['spread']:,.0f}, "
                f"credits spread {bal['credits']['spread']}, "
                f"hours spread {bal['hours']['spread']}, "
                f"market-potential spread ${bal['market_potential']['spread']:,.0f}. "
                "This is expected once teams spend during play; large gaps at the START usually "
                "mean teams were created manually with different values — use Quick Setup for "
                "an equal-footing cohort.")

    st.divider()
    st.write("### Recognition dimensions")
    st.caption("The winner is not the highest simulated profit. Recognize across dimensions.")
    st.write(
        "- Strongest evidence-based venture\n- Most improved business model\n"
        "- Best customer insight\n- Most disciplined experiment portfolio\n"
        "- Best responsible pivot\n- Highest investor confidence\n- Best overall venture performance"
    )

    st.divider()
    st.write("### Submissions & artifacts")
    st.caption("Pick a team to inspect what they've produced across the four artifact types.")
    team = st.selectbox("Inspect team", teams, format_func=lambda t: t["name"], key="ov_team",
                        help="Which team's submitted work to review.")
    tab1, tab2, tab3, tab4, tab5 = st.tabs(
        ["Canvases", "Assumptions", "Experiments", "Reflections", "AI use"])
    with tab1:
        for c in db.list_canvases(team["id"]):
            st.write(f"**{c['ctype']} v{c['version']}** · {c['label']} · {c['created_at']}")
            if c["note"]:
                st.caption(c["note"])
    with tab2:
        for a in db.list_assumptions(team["id"]):
            st.write(f"- [{a['status']}] {a['text']} ({a['risk_type']}, importance {a['importance']})")
    with tab3:
        for e in db.list_experiments(team["id"]):
            st.write(f"- [{e['outcome']}] {e['card_type']}: {e['hypothesis'][:70]}")
    with tab4:
        for r in db.list_reflections(team["id"]):
            st.write(f"- {r['student_name']} (R{r['round']}): {r['contribution'][:80]}")
    with tab5:
        logs = db.list_ai_logs(team["id"])
        unv = sum(1 for l in logs if l["status"] == "Unverified")
        st.caption(f"{len(logs)} AI-assist entries · {unv} still unverified. Check that teams "
                   "verify AI output with real evidence rather than accepting it as fact.")
        for l in logs:
            st.write(f"- **[{l['status']}]** R{l['round']} · {l['tool_area']}: "
                     f"{(l['ai_output'] or '')[:70]}")
            if l["audit_i"]:
                st.caption(f"   Test designed: {l['audit_i'][:80]}")


# --------------------------------------------------------------------------- #
# Backup & restore — protects the semester against Community Cloud reboots.
# --------------------------------------------------------------------------- #
def _mark_backup_taken():
    db.set_setting("last_backup_at", db.now())


def backup_age_hours():
    """Hours since the last backup download, or None if never."""
    from datetime import datetime, timezone
    raw = db.get_setting("last_backup_at")
    if not raw:
        return None
    try:
        then = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return (datetime.now(timezone.utc) - then).total_seconds() / 3600


def backup_reminder():
    """Nudge on the home page when there is data worth protecting and no recent backup."""
    if not db.list_teams(None):
        return
    age = backup_age_hours()
    # On Postgres (Neon) data already survives app restarts; a weekly copy is a
    # safety net. On the local SQLite file it's the only protection, so nag daily.
    limit = 24 * 7 if db.IS_PG else 24
    if age is not None and age < limit:
        return
    when = "never" if age is None else f"{age / 24:.0f} day(s) ago"
    c1, c2 = st.columns([4, 1])
    if db.IS_PG:
        c1.info(f"💾 Last backup: **{when}**. Game data is stored in Postgres (Neon) and survives "
                "app restarts; a weekly downloaded copy is still a good safety net.")
    else:
        c1.warning(f"💾 Last backup: **{when}**. Streamlit Community Cloud can erase the game "
                   "database when the app restarts or is updated — download a backup after each "
                   "class.")
    c2.button("Back up now", key="home_backup", on_click=_goto_page,
              args=("Backup & Restore",), width="stretch")


def backup_restore():
    st.subheader("💾 Backup & Restore")
    st.caption(f"Storage: **{db.backend_name()}**")
    if db.IS_PG:
        st.info("Game data is stored in a Postgres database (Neon), so it survives app restarts "
                "and redeploys. Backups are a safety net against mistakes (e.g. a reset you "
                "didn't mean) — and a restore here is also how you move a game into this "
                "database from a backup file.")
    else:
        st.info("**Why this matters:** the app stores every game in a file on the hosting server. "
                "Streamlit Community Cloud does **not** keep that file when the app reboots, "
                "sleeps and is woken, or is redeployed after a code change. Download a backup "
                "after every class session; if the data ever disappears, restore the latest "
                "backup here. (Set `DATABASE_URL` in the app's Secrets to use Postgres instead.)")

    st.write("### ⬇️ Download a backup")
    age = backup_age_hours()
    st.caption("Last backup: " + ("never" if age is None else
                                  f"{age:.1f} hour(s) ago" if age < 48 else f"{age / 24:.0f} days ago"))
    stamp = db.now()[:16].replace(":", "").replace("T", "_")
    st.download_button(
        "⬇️ Download full backup (.db)", db.backup_bytes(),
        file_name=f"venture_foundry_backup_{stamp}.db",
        mime="application/vnd.sqlite3", type="primary",
        on_click=_mark_backup_taken,
        help="Every game, team, canvas, piece of evidence, message, and setting.")
    st.caption("The backup contains student names and work — store it somewhere private "
               "(e.g. your university OneDrive), not a public folder.")

    st.divider()
    st.write("### ⬆️ Restore from a backup")
    st.warning("Restoring **replaces all current data** (every game and team) with the backup's "
               "contents. Download a fresh backup first if there's anything you might want to keep.")
    up = st.file_uploader("Backup file (.db)", type=["db", "sqlite", "sqlite3"],
                          key="restore_upload")
    if up is not None:
        data = up.getvalue()
        ok, msg, summ = db.validate_backup(data)
        if not ok:
            st.error(msg)
            return
        st.success(f"Valid backup: {summ['games']} game(s), {summ['teams']} team(s).")
        sure = st.checkbox("I understand this replaces all current data.", key="restore_sure")
        if st.button("⬆️ Restore this backup", type="primary", disabled=not sure):
            ok, msg = db.restore_from_bytes(data)
            if ok:
                st.cache_data.clear()       # drop shared caches built from the old data
                st.session_state.pop("active_game_id", None)
                st.success("Backup restored.")
                st.rerun()
            else:
                st.error(msg)
