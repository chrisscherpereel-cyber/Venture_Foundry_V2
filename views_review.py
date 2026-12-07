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
def work_review():
    st.subheader("🗂️ Work Review")
    _guide(
        "Everything a team has produced, organized by the round it was done in — so you can "
        "look back at earlier rounds and the current one side by side. **Substantial** work "
        "is listed first: canvas versions that changed something, counted evidence, "
        "experiments with a hypothesis or result, assumptions that matter or were tested, "
        "pivots backed by evidence, complete concept answers and journal entries with real "
        "content. Minor items (withdrawn or practice evidence, unchanged canvas saves, short "
        "entries) are counted and can be shown with *Show minor items*.\n\n"
        "Ended rounds show the score frozen when the round closed; the current round is a "
        "live estimate. Work saved before the app stamped rounds appears as *Round not "
        "recorded*.",
        steps=["**One team** — pick a team and a span of rounds; read the timeline, then open "
               "a round or a tab (Canvases compares any two versions).",
               "**One round** — compare what every team did in the same round.",
               "**Summary reports** — preview the instructor or team report, download it, send "
               "the team version to the team's Inbox, or download every team's report as a zip."])
    teams = db.list_teams()
    if not teams:
        st.info("No teams yet. Create teams on the Team Setup page first.")
        return
    mode = st.radio("View", ["👥 One team, round by round", "🔁 One round, all teams",
                             "📄 Summary reports"], horizontal=True, key="wr_mode",
                    label_visibility="collapsed")
    if mode.startswith("👥"):
        _review_team(teams)
    elif mode.startswith("🔁"):
        _review_round(teams)
    else:
        _review_reports(teams)


def _team_select(teams, key):
    ids = [t["id"] for t in teams]
    names = {t["id"]: t["name"] for t in teams}
    return st.selectbox("Team", ids, format_func=lambda i: names[i], key=key)


def _review_team(teams):
    c1, c2 = st.columns([1, 2])
    with c1:
        tid = _team_select(teams, "wr_team")
    cur = report.team_current_round(tid)
    items = report.work_items(tid)
    with c2:
        rounds = _round_picker("wr_rounds", cur, items)
    show_minor = st.toggle("Show minor items", value=False, key="wr_minor")
    sel = report.in_rounds(items, rounds)

    st.markdown("#### 📈 Timeline")
    st.caption("Counts are substantial items; (+N) are minor items logged the same round.")
    st.dataframe(report.timeline_rows(tid, sel, rounds), width="stretch", hide_index=True)

    tabs = st.tabs(["📅 By round", "🗺️ Canvases", "🎯 Assumptions & tests", "📒 Evidence",
                    "📝 Journal", "⬇️ Export"])
    with tabs[0]:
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
