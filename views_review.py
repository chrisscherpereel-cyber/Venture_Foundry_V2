"""
views_review.py — organized review of prior and current work, and summary reports.

Director:  **Work Review** — one team round by round (timeline, every kind of work,
           canvas version compare), one round across all teams, and summary reports
           (instructor or team version) to preview, download, send or zip.
Student:   **Team Report** — the team's own summary report and round timeline.

Everything here is read-only except "Send to the team's Inbox", which adds a message.
"""

import csv
import io
import re

import streamlit as st

import db
import guidance
import logic
import report


def _guide(what, steps=None):
    with st.expander("ℹ️ How this page works"):
        st.markdown(what)
        if steps:
            st.markdown("**What to do here**")
            st.markdown("\n".join(f"{i+1}. {s}" for i, s in enumerate(steps)))


# --------------------------------------------------------------------------- #
# Shared bits
# --------------------------------------------------------------------------- #
def _round_picker(key, cur, items, help_text=None):
    """Range of rounds to show (plus legacy 'not recorded' rows when there are any).
    Returns a sorted list of round numbers."""
    if cur > 1:
        lo, hi = st.select_slider("Rounds", options=list(range(1, cur + 1)), value=(1, cur),
                                  key=key, help=help_text or "Pick the span of rounds to review.")
        rounds = list(range(int(lo), int(hi) + 1))
    else:
        rounds = [1]
    if report.UNSTAMPED in report.rounds_present(items):
        if st.checkbox("Include work with no round recorded (created before round-stamping)",
                       value=True, key=f"{key}_legacy"):
            rounds = [report.UNSTAMPED] + rounds
    return rounds


def _render_item(i, private_journal=False):
    minor = "" if i["substantial"] else " <span style='opacity:.55'>(minor)</span>"
    meta = (i["meta"] or "").replace("<", "&lt;")
    head = f"**{_md(i['title'])}**" + (f" — {meta}" if meta else "")
    if not i["substantial"]:
        head = f"<span style='opacity:.6'>{head}</span>"
    st.markdown(head + minor, unsafe_allow_html=True)
    if private_journal and i["kind"] == "journal":
        return
    for ln in i["lines"]:
        st.caption("• " + ln)


def _md(s):
    # Keep user text from turning into Markdown/HTML in a heading line.
    return (s or "").replace("<", "&lt;").replace("*", "\\*").replace("_", "\\_")


def _render_round(items_by_kind, show_minor, private_journal=False):
    shown_any = False
    for k, lbl, icon in report.KINDS:
        its = items_by_kind.get(k, [])
        if not show_minor:
            its = [i for i in its if i["substantial"]]
        if not its:
            continue
        shown_any = True
        st.markdown(f"##### {icon} {lbl} ({len(its)})")
        for i in its:
            _render_item(i, private_journal)
    if not shown_any:
        st.caption("Nothing recorded" + ("" if show_minor else " (substantial)") + " in this round.")


def _round_expander_title(team_id, r, kinds, cur):
    n = sum(1 for its in kinds.values() for i in its if i["substantial"])
    stt = report.round_status(team_id, r)
    bits = [f"{n} substantial item(s)"]
    if stt["committed"] is not None:
        bits.append("✅ committed" if stt["committed"] else "❌ not committed")
    if stt["score"] is not None:
        bits.append(f"score {stt['score']:.0f}" + ("" if stt["finalized"] else " (live)"))
    return (f"{report.round_label(r)}" + (" — CURRENT" if r == cur else "")
            + " · " + " · ".join(bits))


def _items_csv(items):
    buf = io.StringIO()
    rows = [report.item_to_dict(i) for i in items]
    w = csv.DictWriter(buf, fieldnames=["round", "kind", "title", "detail", "lines", "substantial"])
    w.writeheader()
    w.writerows(rows)
    return buf.getvalue().encode("utf-8")


def _preview(rep):
    """In-app preview: the report's Markdown with headings stepped down two levels."""
    md = re.sub(r"^(#{1,4}) ", lambda m: "#" * (len(m.group(1)) + 2) + " ",
                report.to_markdown(rep), flags=re.M)
    with st.container(border=True):
        st.markdown(md)


def _report_downloads(rep, key):
    c1, c2 = st.columns(2)
    c1.download_button("⬇️ Download report (HTML — opens in a browser, print to PDF)",
                       report.to_html(rep).encode("utf-8"),
                       file_name=f"{rep['filename_stem']}.html", mime="text/html",
                       key=f"{key}_html", width="stretch")
    c2.download_button("⬇️ Download report (Markdown)", report.to_markdown(rep).encode("utf-8"),
                       file_name=f"{rep['filename_stem']}.md", mime="text/markdown",
                       key=f"{key}_md", width="stretch")


# --------------------------------------------------------------------------- #
# Director: Work Review
# --------------------------------------------------------------------------- #
WR_MODES = {"coach": "🧭 Coaching overview", "team": "👥 One team, round by round",
            "round": "🔁 One round, all teams", "reports": "📄 Summary reports"}


def open_team_in_review(team_id):
    """Callback: jump to Work Review → one team (Coaching tab first) for team_id."""
    st.session_state["instr_page"] = "Work Review"
    st.session_state["wr_mode"] = "team"
    st.session_state["wr_team"] = team_id


def work_review():
    st.subheader("🗂️ Work Review")
    _guide(
        "Start with the **Coaching overview**: every team sorted by how much attention it "
        "needs, with the main concern and whether you've sent feedback this round. Click "
        "**Review & coach** to open a team — its **Coaching** tab lists what's working, what "
        "to strengthen (each with a concrete *try this*), questions to ask, next steps and "
        "your own follow-ups, and drafts a feedback message you can edit and send to the "
        "team's Inbox. Use **◀ Previous / Next ▶** to walk through teams in order.\n\n"
        "The other tabs show everything a team produced, organized by round — **substantial** "
        "work first; minor items (withdrawn or practice evidence, unchanged canvas saves, "
        "short entries) appear with *Show minor items*. Ended rounds show the frozen score; "
        "the current round is a live estimate. Coaching is generated by rules from the "
        "record — guidance for you to confirm, not a verdict.",
        steps=["**Coaching overview** — see who needs you first.",
               "**One team** — Coaching tab → edit and send feedback; other tabs to look back "
               "at any round (Canvases compares any two versions).",
               "**One round** — compare what every team did in the same round.",
               "**Summary reports** — instructor or team report: download, send, or zip all."])
    teams = db.list_teams()
    if not teams:
        st.info("No teams yet. Create teams on the Team Setup page first.")
        return
    if st.session_state.get("wr_mode") not in WR_MODES:
        st.session_state["wr_mode"] = "coach"
    mode = st.radio("View", list(WR_MODES), format_func=WR_MODES.get, horizontal=True,
                    key="wr_mode", label_visibility="collapsed")
    {"coach": _coach_overview, "team": _review_team, "round": _review_round,
     "reports": _review_reports}[mode](teams)


def _team_select(teams, key):
    ids = [t["id"] for t in teams]
    names = {t["id"]: t["name"] for t in teams}
    if st.session_state.get(key) not in ids:
        st.session_state[key] = ids[0]
    return st.selectbox("Team", ids, format_func=lambda i: names[i], key=key)


def _step_team(key, ids, delta):
    cur = st.session_state.get(key, ids[0])
    i = ids.index(cur) if cur in ids else 0
    st.session_state[key] = ids[(i + delta) % len(ids)]


# --------------------------------------------------------------------------- #
# Coaching overview (cohort triage) + the Coaching tab
# --------------------------------------------------------------------------- #
def _coach_overview(teams):
    rnd = db.current_round()
    rows = []
    for t in teams:
        c = guidance.coaching(t["id"])
        rows.append((c["attention"]["score"], t, c))
    rows.sort(key=lambda r: (-r[0], r[1]["name"]))
    n_need = sum(1 for _s, _t, c in rows if c["attention"]["level"] == "Needs attention")
    n_sent = sum(1 for _s, t, _c in rows if guidance.feedback_sent_this_round(t["id"], rnd))
    m1, m2, m3 = st.columns(3)
    m1.metric("Teams", len(teams))
    m2.metric("Need attention", n_need)
    m3.metric(f"Feedback sent (Round {rnd})", f"{n_sent}/{len(teams)}")
    st.caption("Sorted by how much attention each team needs. 🔴 needs attention · 🟡 watch · "
               "🟢 on track — from rules over the record (untested high-risk assumptions, stale "
               "tests, one-sided evidence, unchanged model after learning, missed commits, …).")
    for _s, t, c in rows:
        a = c["attention"]
        sent = guidance.feedback_sent_this_round(t["id"], rnd)
        committed = bool((db.get_commitment(t["id"], rnd) or {}).get("committed"))
        with st.container(border=True):
            c1, c2 = st.columns([5, 2])
            c1.markdown(f"{a['icon']} **{t['name']}** · {a['level']}"
                        f" · {len(c['strengths'])} strength(s) · {len(c['growth'])} to strengthen"
                        f" · {'✅ committed' if committed else '⏳ not committed'}"
                        f" · {'💬 feedback sent' if sent else '— no feedback yet this round'}")
            if a["top"]:
                c1.caption("Main concern: " + a["top"])
            elif c["strengths"]:
                c1.caption("Highlight: " + c["strengths"][0])
            c2.button("Review & coach ▸", key=f"wr_open_{t['id']}", width="stretch",
                      type="primary" if a["level"] == "Needs attention" and not sent else "secondary",
                      on_click=open_team_in_review, args=(t["id"],))


def _coaching_tab(team, cur):
    tid = team["id"]
    c = guidance.coaching(tid)
    a = c["attention"]
    st.markdown(f"{a['icon']} **{a['level']}**" + (f" — {a['top']}" if a["top"] else ""))
    left, right = st.columns(2)
    with left:
        st.markdown("##### ✅ What's working")
        if c["strengths"]:
            for s in c["strengths"]:
                st.markdown(f"- {_md(s)}")
        else:
            st.caption("Nothing tested yet to point to.")
    with right:
        st.markdown("##### 🔧 What to strengthen")
        if c["growth"]:
            for g in c["growth"]:
                st.markdown(f"- {'●' * g['severity']} {_md(g['text'])}")
                st.caption(f"   Try: {g['try']}")
        else:
            st.caption("Nothing flagged.")
    q1, q2 = st.columns(2)
    with q1:
        st.markdown("##### ❓ Questions to ask")
        for q in c["questions"]:
            st.markdown(f"- {_md(q)}")
    with q2:
        st.markdown("##### 👉 Next steps for the team")
        for i, s in enumerate(c["next_steps"], 1):
            st.markdown(f"{i}. {s}")
    if c["instructor_actions"]:
        st.markdown("##### 📋 Your follow-ups for this team")
        for k, act in enumerate(c["instructor_actions"]):
            f1, f2 = st.columns([5, 1])
            f1.markdown(f"- {_md(act['text'])}")
            f2.button("Go ▸", key=f"wr_act_{tid}_{k}", on_click=_goto, args=(act["page"],))

    st.divider()
    st.markdown("##### ✉️ Feedback message to the team")
    st.caption("Drafted from the guidance above, in wording that names no individual. Edit "
               "freely — the team sees it in its Inbox and at the top of its Round Briefing.")
    sig = st.text_input("Sign as", value="Your instructor", key="wr_sig")
    subj0, body0 = guidance.feedback_draft(team, c, signature=sig or "Your instructor")
    bkey = f"wr_fb_body_{tid}_{cur}"
    if bkey not in st.session_state:
        st.session_state[bkey] = body0
    subj = st.text_input("Subject", value=subj0, key=f"wr_fb_subj_{tid}_{cur}")
    st.text_area("Message", key=bkey, height=360)
    b1, b2, b3 = st.columns(3)
    if b1.button("📨 Send to team Inbox", type="primary", key=f"wr_fb_send_{tid}"):
        body = st.session_state.get(bkey) or body0
        db.add_message(tid, subj or subj0, body, cur)
        st.success(f"Sent to {team['name']}.")
    b2.button("↺ Rebuild draft", key=f"wr_fb_reset_{tid}", on_click=_set_state,
              args=(bkey, body0), help="Discard edits and regenerate from the current record.")
    if logic.ai_available():
        b3.button("✨ Polish wording with AI", key=f"wr_fb_ai_{tid}", on_click=_ai_polish,
                  args=(bkey,), help="Rewrites the message more warmly; keeps every point.")
    hist = guidance.feedback_history(tid)
    if hist:
        with st.expander(f"🗂️ Feedback already sent ({len(hist)})"):
            for m in hist:
                st.markdown(f"**{m.get('subject')}** · Round {m.get('round') or '—'} · "
                            f"{(m.get('created_at') or '')[:16].replace('T', ' ')}"
                            + (" · read" if m.get("read") else " · unread"))
                st.text(m.get("body") or "")


def _goto(page):
    st.session_state["instr_page"] = page


def _set_state(key, value):
    st.session_state[key] = value


def _ai_polish(key):
    txt, err = logic.ai_comment(guidance.ai_polish_prompt(st.session_state.get(key, "")),
                                return_error=True)
    if txt:
        st.session_state[key] = txt.strip()
    else:
        st.session_state["wr_ai_err"] = err or "AI didn't respond."


def _review_team(teams):
    ids = [t["id"] for t in teams]
    tid = st.session_state.get("wr_team")
    n1, n2, n3 = st.columns([1, 3, 1])
    n1.button("◀ Previous team", key="wr_prev", width="stretch",
              on_click=_step_team, args=("wr_team", ids, -1))
    with n2:
        tid = _team_select(teams, "wr_team")
    n3.button("Next team ▶", key="wr_next", width="stretch",
              on_click=_step_team, args=("wr_team", ids, 1))
    team = next(t for t in teams if t["id"] == tid)
    c = guidance.coaching(tid)
    st.caption(f"Team {ids.index(tid) + 1} of {len(ids)} · {c['attention']['icon']} "
               f"{c['attention']['level']} · back to the **🧭 Coaching overview** with the "
               "view switch above.")
    if st.session_state.pop("wr_ai_err", None):
        st.warning("AI polishing didn't work — the draft is unchanged. Check the AI settings on "
                   "Round Control.")
    cur = report.team_current_round(tid)
    items = report.work_items(tid)
    with st.expander("🔎 Rounds shown in the work tabs", expanded=False):
        rounds = _round_picker("wr_rounds", cur, items)
        show_minor = st.toggle("Show minor items", value=False, key="wr_minor")
    sel = report.in_rounds(items, rounds)

    tabs = st.tabs(["🧭 Coaching", "📅 By round", "🗺️ Canvases", "🎯 Assumptions & tests",
                    "📒 Evidence", "📝 Journal", "⬇️ Export"])
    with tabs[0]:
        _coaching_tab(team, cur)
    tabs = tabs[1:]
    with tabs[0]:
        st.markdown("#### 📈 Timeline")
        st.caption("Counts are substantial items; (+N) are minor items logged the same round.")
        st.dataframe(report.timeline_rows(tid, sel, rounds), width="stretch", hide_index=True)
        grouped = report.by_round(sel)
        for r in sorted(rounds, reverse=True):
            kinds = grouped.get(r, {})
            with st.expander(_round_expander_title(tid, r, kinds, cur), expanded=(r == cur)):
                stt = report.round_status(tid, r)
                if stt.get("adjustment"):
                    st.caption(f"Score adjusted {stt['adjustment']:+g}: {stt.get('adjust_reason') or ''}")
                for code, c in (stt.get("criteria") or {}).items():
                    st.caption(f"{code} {c['name']} — level {c['level']}/4: " + "; ".join(c["reasons"]))
                _render_round(kinds, show_minor)
    with tabs[1]:
        _canvas_compare(tid, rounds)
    with tabs[2]:
        _assumptions_tab(tid, sel)
    with tabs[3]:
        ev = [i for i in sel if i["kind"] == "evidence" and (show_minor or i["substantial"])]
        if not ev:
            st.caption("No evidence in these rounds.")
        else:
            st.dataframe([{"Round": report.round_label(i["round"]), "Evidence": i["title"],
                           "Strength": i.get("strength"), "Direction": i.get("direction") or "",
                           "Review": i.get("label"), "Counted": "✅" if i.get("counted") else "—",
                           "Detail": " | ".join(i["lines"])} for i in ev],
                         width="stretch", hide_index=True)
            st.caption("Accept, downgrade or return items on **Evidence Review**.")
    with tabs[4]:
        _journal_tab(tid, sel, show_minor)
    with tabs[5]:
        st.download_button("⬇️ Items in these rounds (CSV)", _items_csv(sel),
                           file_name=f"team{tid}_work_items.csv", mime="text/csv",
                           key="wr_csv")
        st.download_button("⬇️ Items in these rounds (JSON)",
                           report.items_json(sel).encode("utf-8"),
                           file_name=f"team{tid}_work_items.json", mime="application/json",
                           key="wr_json")
        st.caption("For a formatted write-up, use **Summary reports** above.")


def _canvas_compare(tid, rounds):
    hist = report.canvas_history(tid)
    if not hist:
        st.caption("No canvas saved yet.")
        return
    types = [ct for ct in report.CANVAS_DEFS if ct in hist] + \
            [ct for ct in hist if ct not in report.CANVAS_DEFS]
    # Open on the canvas with the most history (where a comparison is most useful).
    busiest = max(types, key=lambda c: len(hist[c]))
    ct = st.selectbox("Canvas", types, index=types.index(busiest), key=f"wr_ctype_{tid}",
                      format_func=lambda c: report.CANVAS_DEFS.get(c, (c, []))[0])
    versions = hist[ct]
    vnums = [v["version"] for v in versions]
    st.markdown("**Version history**")
    st.dataframe([{"Version": f"v{v['version']}", "Round": report.round_label(report._round_of(v)),
                   "Label": v.get("label") or "", "Saved": (v.get("created_at") or "")[:16],
                   "Changed blocks": ("first draft" if v["first"] else
                                      (", ".join(d["label"] for d in v["diff"]) or "no change")),
                   "Note": v.get("note") or ""} for v in versions],
                 width="stretch", hide_index=True)
    if len(versions) < 2:
        st.caption("Only one version so far — nothing to compare.")
        v = versions[0]
        blocks = report.CANVAS_DEFS.get(ct, ("", []))[1]
        st.dataframe([{"Block": lbl, f"v{v['version']}": report._txt((v.get("data") or {}).get(k))}
                      for k, lbl, _h in blocks], width="stretch", hide_index=True)
        return
    # Default: the last version before the selected span vs. the latest in it.
    in_span = [v["version"] for v in versions if report._round_of(v) in set(rounds)]
    default_b = in_span[-1] if in_span else vnums[-1]
    before = [n for n in vnums if n < (in_span[0] if in_span else default_b)]
    default_a = before[-1] if before else vnums[max(0, vnums.index(default_b) - 1)]
    c1, c2 = st.columns(2)
    va = c1.selectbox("Compare version", vnums, index=vnums.index(default_a), key=f"wr_va_{ct}",
                      format_func=lambda n: f"v{n}")
    vb = c2.selectbox("with version", vnums, index=vnums.index(default_b), key=f"wr_vb_{ct}",
                      format_func=lambda n: f"v{n}")
    A = next(v for v in versions if v["version"] == va)
    B = next(v for v in versions if v["version"] == vb)
    diff = {d["key"]: d for d in report.canvas_diff(A.get("data"), B.get("data"), ct)}
    blocks = report.CANVAS_DEFS.get(ct, ("", []))[1]
    only_changed = st.checkbox("Only blocks that changed", value=True, key=f"wr_only_{ct}")
    rows = []
    for k, lbl, _h in blocks:
        if only_changed and k not in diff:
            continue
        rows.append({"Block": lbl, f"v{va} ({report.round_label(report._round_of(A))})":
                     report._txt((A.get("data") or {}).get(k)),
                     f"v{vb} ({report.round_label(report._round_of(B))})":
                     report._txt((B.get("data") or {}).get(k)),
                     "Change": diff[k]["change"] if k in diff else ""})
    if rows:
        st.dataframe(rows, width="stretch", hide_index=True)
    else:
        st.caption("These two versions are identical.")


def _assumptions_tab(tid, sel):
    assums = [i for i in sel if i["kind"] == "assumption"]
    exps = [i for i in sel if i["kind"] == "experiment"]
    st.markdown("**Assumptions named in these rounds**")
    if assums:
        st.dataframe([{"Round": report.round_label(i["round"]), "Assumption": i["title"],
                       "Importance": i.get("importance"), "Status": i.get("status"),
                       "Set by": i.get("status_source") or "", "Detail": " | ".join(i["lines"])}
                      for i in assums], width="stretch", hide_index=True)
    else:
        st.caption("None.")
    st.markdown("**Experiments designed in these rounds**")
    if exps:
        st.dataframe([{"Round": report.round_label(i["round"]), "Experiment": i["title"],
                       "Outcome": i.get("outcome"), "Detail": " | ".join(i["lines"])}
                      for i in exps], width="stretch", hide_index=True)
    else:
        st.caption("None.")
    st.caption("Status overrides live on **Evidence Review**. An experiment's result may be "
               "recorded in a later round than its design — shown in Detail.")


def _journal_tab(tid, sel, show_minor):
    js = [i for i in sel if i["kind"] == "journal" and (show_minor or i["substantial"])]
    if not js:
        st.caption("No journal entries in these rounds.")
        return
    names = sorted({i.get("student") or "(unnamed)" for i in js})
    pick = st.selectbox("Member", ["Everyone"] + names, key="wr_jmember")
    for i in sorted(js, key=lambda i: (-i["round"], i.get("student") or "")):
        if pick != "Everyone" and (i.get("student") or "(unnamed)") != pick:
            continue
        with st.container(border=True):
            st.markdown(f"**{_md(i['title'])}** · {report.round_label(i['round'])} · "
                        f"{i.get('words', 0)} words" + (f" · {i['meta']}" if i["meta"] else ""))
            for ln in i["lines"]:
                st.caption(ln)
    st.caption("Rate sampled entries on the **Gradebook** page.")


def _review_round(teams):
    gcur = db.current_round()
    rnd = int(st.number_input("Round", 1, max(1, gcur), gcur, key="wr_round",
                              help="Ended rounds show frozen scores; the current round is live."))
    show_minor = st.toggle("Show minor items", value=False, key="wr_round_minor")
    per_team = {}
    rows = []
    for t in teams:
        its = report.in_rounds(report.work_items(t["id"]), [rnd])
        per_team[t["id"]] = its
        r = report.timeline_rows(t["id"], its, [rnd])[0]
        r = {"Team": t["name"], **{k: v for k, v in r.items() if k != "Round"}}
        rows.append(r)
    st.dataframe(rows, width="stretch", hide_index=True)
    st.caption("Counts are substantial items; (+N) are minor items.")
    for t in teams:
        kinds = report.by_round(per_team[t["id"]]).get(rnd, {})
        with st.expander(f"{t['name']} — " + _round_expander_title(t["id"], rnd, kinds, gcur)):
            _render_round(kinds, show_minor)


def _review_reports(teams):
    c1, c2 = st.columns([1, 1])
    with c1:
        tid = _team_select(teams, "wr_rep_team")
    with c2:
        aud = st.radio("Version", ["Instructor", "Team"], horizontal=True, key="wr_rep_aud",
                       help="The team version leaves out instructor notes (participation, "
                            "review flags, points to discuss) and teammates' journal text.")
    cur = report.team_current_round(tid)
    items = report.work_items(tid)
    rounds = _round_picker("wr_rep_rounds", cur, items,
                           help_text="Rounds covered by the round-by-round section. Highlights "
                                     "and the business model always use the whole record.")
    rep = report.build_report(tid, aud.lower(), rounds)
    _report_downloads(rep, f"wr_rep_{tid}_{aud}")
    team = next(t for t in teams if t["id"] == tid)
    with st.expander("✉️ Send the TEAM version to the team's Inbox"):
        st.caption("Sends the team version (as plain text) for the rounds selected above. The "
                   "team can also open it any time on its **Team Report** page.")
        if st.button(f"Send to {team['name']}", key=f"wr_send_{tid}"):
            trep = report.build_report(tid, "team", rounds)
            db.add_message(tid, f"Summary report — {team['name']}", report.to_text(trep),
                           db.current_round())
            st.success(f"Sent “{trep['title']}” to {team['name']}'s Inbox.")
    with st.expander("📦 Every team's report (zip)"):
        zaud = st.radio("Version for the zip", ["Instructor", "Team"], horizontal=True,
                        key="wr_zip_aud")
        if st.button("Build zip", key="wr_zip_build"):
            with st.spinner("Building reports…"):
                st.session_state["wr_zip"] = (zaud, report.cohort_zip(
                    [t["id"] for t in teams], zaud.lower()))
        z = st.session_state.get("wr_zip")
        if z:
            st.download_button(f"⬇️ Download {z[0].lower()} reports (.zip)", z[1],
                               file_name=f"venture_foundry_{z[0].lower()}_reports_game"
                                         f"{db.active_game_id()}.zip",
                               mime="application/zip", key="wr_zip_dl")
            st.caption("Each team: an HTML file (print to PDF from a browser) and a Markdown file. "
                       "Covers every round so far.")
    _preview(rep)


# --------------------------------------------------------------------------- #
# Student: Team Report
# --------------------------------------------------------------------------- #
def team_report(team):
    st.subheader("📄 Team Report")
    st.caption("A summary of your team's substantial work — what you learned, how the "
               "business model changed, and what you did each round. Download it to share, "
               "or to prepare for Demo Day and your reflection.")
    with st.expander("ℹ️ How this page works"):
        st.markdown(
            "- **Substantial work** is listed: canvas versions that changed something, counted "
            "evidence, experiments with a hypothesis or result, assumptions that matter or were "
            "tested, pivots backed by evidence, complete concept answers and journal entries "
            "with real content. Minor items are counted at the end of each round.\n"
            "- Each teammate's journal text stays private; the report shows only who wrote an "
            "entry.\n"
            "- Ended rounds show the score frozen when the round closed (with any instructor "
            "adjustment); the current round is a live estimate.")
    tid = team["id"]
    cur = report.team_current_round(tid)
    items = report.work_items(tid)
    rounds = _round_picker("tr_rounds", cur, items)
    st.markdown("#### 📈 Our rounds at a glance")
    st.dataframe(report.timeline_rows(tid, report.in_rounds(items, rounds), rounds),
                 width="stretch", hide_index=True)
    rep = report.build_report(tid, "team", rounds)
    _report_downloads(rep, f"tr_{tid}")
    _preview(rep)


# --------------------------------------------------------------------------- #
# Instructor navigation: what needs you now
# --------------------------------------------------------------------------- #
def _open_todo(item):
    st.session_state["instr_page"] = item["page"]
    if item.get("mode"):
        st.session_state["wr_mode"] = item["mode"]
    if item.get("team_id"):
        st.session_state["wr_team"] = item["team_id"]


def director_todo_panel():
    """'What needs you now' — the Director's prioritized to-do with one-click links."""
    teams = db.list_teams()
    if not teams:
        return
    rnd = db.current_round()
    todo = guidance.director_todo(teams, rnd)
    st.markdown("### 📋 What needs you now")
    if not todo:
        st.success("Nothing is waiting on you this round. 🎉")
        return
    for k, it in enumerate(todo):
        with st.container(border=True):
            c1, c2 = st.columns([5, 1])
            c1.markdown(f"{it['icon']} **{it['label']}**")
            if it.get("detail"):
                c1.caption(it["detail"])
            c2.button("Go ▸", key=f"todo_{k}", width="stretch",
                      type="primary" if k == 0 else "secondary",
                      on_click=_open_todo, args=(it,))


def director_next_strip(page):
    """A thin strip on every Director page: where you are and the next thing to do."""
    teams = db.list_teams()
    if not teams:
        return
    rnd = db.current_round()
    todo = [t for t in guidance.director_todo(teams, rnd, include_coaching=False)
            if t["page"] != page]
    c1, c2, c3 = st.columns([6, 2, 2])
    if todo:
        it = todo[0]
        c1.caption(f"📍 Round {rnd} · {page}  ·  👉 **Next for you:** {it['icon']} {it['label']}"
                   + (f" (+{len(todo) - 1} more)" if len(todo) > 1 else ""))
        c2.button("Go ▸", key="dstrip_go", width="stretch", on_click=_open_todo, args=(it,))
    else:
        c1.caption(f"📍 Round {rnd} · {page}  ·  ✅ Nothing urgent is waiting on you.")
    c3.button("🏠 Start here", key="dstrip_home", width="stretch", on_click=_goto,
              args=("🏠 Start here",))


# --------------------------------------------------------------------------- #
# Student navigation: the round as a path, and the instructor's latest feedback
# --------------------------------------------------------------------------- #
_PAGE_ALIASES = {"Dashboard": "My Venture", "Progress": "My Venture"}


def _go_student(page):
    st.session_state["student_page"] = _PAGE_ALIASES.get(page, page)


def student_path_panel(team, pages):
    """Round Briefing: every step of the round in order, with where to do it."""
    rnd = db.current_round()
    steps = guidance.student_path(team, rnd)
    open_n = sum(1 for s in steps if not s["done"])
    work = [s for s in steps if s["kind"] != "commit"]
    wdone = sum(1 for s in work if s["done"])
    title = (f"🗺️ Your path through Round {rnd} — {wdone}/{len(work)} done, then commit"
             if open_n else f"🗺️ Round {rnd} path — everything done and committed ✅")
    with st.expander(title, expanded=open_n > 0):
        st.caption("Work top to bottom: unfinished work from earlier rounds first, then this "
                   "round, then each member's own journal entry, then commit. 👉 marks the "
                   "next step.")
        show_done = st.toggle("Show completed steps", value=False, key="path_show_done")
        section = None
        for s in steps:
            if s["done"] and not show_done:
                continue
            if s["section"] != section:
                section = s["section"]
                st.markdown(f"**{section}**")
            icon = "✅" if s["done"] else ("👉" if s["next"] else "⬜")
            c1, c2 = st.columns([5, 1])
            where = f" · *{s['tool']}*" if s.get("tool") else ""
            c1.markdown(f"{icon} {s['n']}. {s['label']}{where}")
            if s.get("detail"):
                c1.caption(s["detail"])
            target = _PAGE_ALIASES.get(s.get("tool"), s.get("tool"))
            if not s["done"] and target in pages:
                c2.button("Go ▸", key=f"path_go_{s['n']}", width="stretch",
                          type="primary" if s["next"] else "secondary",
                          on_click=_go_student, args=(target,))


def student_feedback_card(team):
    """Round Briefing: the instructor's latest coaching message (this or last round)."""
    rnd = db.current_round()
    m = guidance.latest_feedback(team["id"], rnd)
    if not m:
        return
    with st.expander(f"💬 Feedback from your instructor — {m.get('subject')}",
                     expanded=not m.get("read")):
        st.text(m.get("body") or "")
        st.caption("Also in your Inbox. Your Team Report has the Foundry's running summary of "
                   "what's working and what's next.")
        st.button("Open Team Report ▸", key="fb_to_report", on_click=_go_student,
                  args=("Team Report",))
