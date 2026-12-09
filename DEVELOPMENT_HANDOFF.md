# Venture Foundry — Development Handoff

_Last updated: 2026-12-09 · `main` = Stage 1, review fixes, Stage 2, roster editing, Work Review + summary reports, coaching guidance + navigation (`3566069`). **Student-review fixes (rounds 1–3) + random founder/territory assignment are on `dev/student-review-fixes` — NOT merged.**_

Planning documents (Claude Docs, in the "New Venture Foundry" project):
- *Venture Foundry V2 — Audit and Development Plan* (audit, backlog B1–B20)
- *Venture Foundry V2 — Learning and Simulation Design* (design spec, rubric, acceptance criteria L1–L26, stages)

## Current milestone — Stage 1 "Trustworthy record" (complete, merged to `main`)

The goal: credits, assumption statuses and grades reflect qualified evidence, and a closed round's score can't drift.

| Item | What was built | Where |
|---|---|---|
| L1 / B1 Atomic, retry-safe experiment purchase | The charge, experiment row, build-hours usage and assumption→Testing all happen in **one transaction**. A `request_key` (per form instance) makes a double-click or retry charge once; there is a unique index on `(team_id, request_key)`. | `db.purchase_experiment_tx`, `logic.purchase_experiment`, `views_student.experiments` |
| L3 / B3 Round stamping | New evidence, assumptions, experiments and canvases record their `round`. | `db.add_*`, `db.save_canvas`, `_stage1_schema` |
| L3 / B4 Deadline lock | `editing_locked` is now true for committed teams **and** once the deadline passes, whether or not the team committed. | `logic.editing_locked` |
| L2 / B2 Frozen round results | New `round_results` table. Rounds are frozen at advance (`on_round_change`). Older ended rounds are frozen lazily on first view (`source='backfill'`). `round_score` returns the frozen row for ended rounds. Corrections need a reason: adjust (± points) or recompute; both are kept in `history`. | `logic.round_score/finalize_round_result/adjust_round_result/recompute_round_result`, Round Scores page, My Venture "Past round scores" |
| L4 / B5 Evidence model + credit rules | Each item records origin (Real-world / AI practice; Simulation is reserved for the app), direction, collected_on, sample n, limitations, review status, a dedupe key and history. **Credits:** base 1 on logging; release of strength × 0.5 is automatic for strength ≤ 5 with no flag, otherwise it waits for instructor review. Contradicting evidence pays the same as supporting. Duplicates are refused. Cap of 30 per round. A team can withdraw an item (credits returned). Practice items earn 0 and cannot link to an assumption. | `logic.log_evidence/review_evidence/withdraw_evidence`, `db.insert_evidence_tx/evidence_tx`, `content.EVIDENCE_*`, Evidence Ledger, **Evidence Review** (new Director page) |
| L6 / B6 Assumption status from evidence | Teams can set only Untested / Testing / Ignored. Supported or Refuted comes from the latest resolved experiment, or from ≥ 2 accepted items in one direction with total strength ≥ 10. Instructors can override with a reason ("auto" releases the override). Every status records its source. | `logic.derived_assumption_status/refresh_assumption_status/set_assumption_status_by_team/instructor_set_assumption_status`, Assumption Map, Evidence Review |
| L8 / B7 Computed, locked experiment results | Numeric success/failure thresholds plus a direction (higher or lower is better). The outcome is computed from the observed value; an override needs a reason and routes the item to review. Saving creates exactly one linked evidence row, and re-saves never pay again. A result locks after its round. | `logic.compute_outcome/record_experiment_result/experiment_locked`, `db.record_experiment_result_tx`, Learning Card |
| L9 Inconclusive | Leaves the assumption at Testing and never counts as support. | same |
| Misc | The pre-advance checklist shows how many evidence items are still waiting for review. Cohort Overview has an "In review" column. Evidence CSV export is on Evidence Review. Counted evidence (real-world, not withdrawn/duplicate/practice) feeds summaries, deliverables, badges and valuation. | `logic.pre_advance_checklist`, `db.list_counted_evidence` |

### Decisions recorded (from the course owner, 2026-11-11)
1. Grade weights: **60 / 25 / 15** (reasoning / completion / reflection), plus a **venture-outcomes bonus of up to 5%**. *(Not implemented yet. That is Stage 3, L17.)*
2. Claims **reuse the `assumptions` table**.
3. Students see **reasons, not arithmetic**, for computed evidence strength. *(Applies when interpretive strength, L5, is built in Stage 2.)*
4. Legacy data is **grandfathered**:
    - Pre-Stage-1 evidence keeps its credits and is labelled "Legacy (pre-review)"; it can't be re-reviewed.
    - Hand-set Supported/Refuted statuses stay until evidence settles them.
    - Legacy experiments without numeric thresholds keep a manual outcome selector.

### Schema changes (all additive and repeatable; `init_db` applies them)
- **`evidence`** gains: `round, origin, direction, collected_on, sample_n, limitations, experiment_id, review_status, review_note, dedupe_key, history`. There is an index on `team_id`.
- **`experiments`** gains: `round, success_value, failure_value, higher_is_better, observed_value, observed_n, computed_outcome, override_reason, result_round, evidence_id, request_key`. There is a partial unique index `ux_experiments_request`.
- **`assumptions`** gains: `round_created, status_source, status_note`.
- **`canvases`** gains: `round`.
- **New table:** `round_results(team_id, round, game_id, score, result, config, rubric_version, source, finalized_at, adjustment, adjust_reason, adjusted_at, history)`.
- **Backfill:** `dedupe_key` is filled on legacy evidence rows (NULLs only).
- **Not changed:** no column or table is dropped or rewritten, and existing credits and balances are untouched.

## How to test
```bash
pip install -r requirements.txt pytest
pytest -q tests/                                   # SQLite (default)
DATABASE_URL="postgresql://user@host:port/db" pytest -q tests/   # same suite on Postgres
```
**Results on this branch (2026-11-11, Python 3.13, Streamlit 1.67.0), after the review fixes:**
- **SQLite:** 96 passed.
- **Local Postgres 16:** 94 passed, 2 skipped (the two SQLite-only tests).

**Load (`tools/load_test.py`, 2 vCPU sandbox, 35 users + 1 director, in-process AppTest):**
- **Writes:** p50 0.19 s / p95 1.31 s on SQLite; p50 0.12 s / p95 0.73 s on local Postgres.
- **Renders:** p50 13–20 s, harness-bound. The same read burst takes about the same on the pre-Stage-1 commit.
- **Integrity:** no lost updates, duplicate versions or negative balances; ledgers reconcile.
- **Errors:** only AppTest thread artifacts, which also occur on the old commit.
- **Not measured:** a real browser or Streamlit server, or Neon.

**Test files:**
- `tests/test_learning_integrity.py` (30): the evidence, review, experiment, status, frozen-score and deadline rules, including concurrency and retry cases.
- `tests/test_migration_legacy.py` (1): builds a database with the `70f5079` code from git history, migrates a **copy**, and checks rows, balances, statuses and repeatability.
- `tests/test_page_smoke.py` (37): headless `AppTest` renders of all 17 student and 17 Director pages, plus two click-through flows (Accept on Evidence Review; logging and the duplicate refusal on Evidence Ledger).

**Not done:**
- No browser test and no load test.
- Not run against Neon itself; Postgres was tested locally only.
- No performance re-measurement. The new pages add a few queries per render (e.g. per-assumption evidence lookups use the cached `list_evidence`).

## Migration, backup and rollback
1. **Before deploying:** Director → Backup & Restore → download a backup of the live database.
2. Deploy the branch. The first app load runs the additive migrations once per process (`init_db`).
3. **What changes for a live course:**
    - **New evidence follows the review rules:** strong claims wait for review, credits per item are lower than before, and contradicting evidence pays the same as supporting.
    - **Already-ended rounds are frozen** from current data the first time they're viewed (`source='backfill'`). If you want those frozen from a known state, view Round Scores for each ended round right after deploying.
4. **Rollback:** redeploy `main` (`70f5079`). The old code ignores the new columns and tables, so the database does **not** need restoring.
    - Behaviour after rollback: items logged under Stage 1 keep the credits they actually received. Old code would count "Withdrawn", "Duplicate" and "Practice" items as ordinary evidence.
    - For a clean rollback, restore the pre-deploy backup. That discards everything since deploy.
5. Never reset the database to apply this schema. `init_db` is idempotent, and `tests/test_migration_legacy.py` runs it twice.

## Pilot-readiness review (2026-11-11) — fixes merged to `main`
| Fix | Defect it closes | Where |
|---|---|---|
| Pending/needs-artifact items don't count toward scores, valuation, badges or the pitch's strongest evidence | A self-rated "binding payment" moved the round score's evidence component to 84 before any review | `logic.scored_evidence`, `evidence_summary`, `strongest_evidence`, `team_badges` |
| Retried/double advance is idempotent per team and round | A crash part-way through an advance, then a retry, charged one team's salary twice | `logic.on_round_change`, `db.apply_once_tx` |
| Atomic canvas versioning | 8 concurrent saves produced versions 1,1,1,2,2,… | `db.save_canvas` |
| Mini-pivot and partner rewards need evidence and pay at most once per round | Unlimited +3/+4 credits; double-clicks paid twice | `logic.log_mini_pivot`, `logic.log_partner_commitment` |
| Pivot autopilot requires disconfirming evidence on record | "we feel like it" was auto-Approved | `logic.recommend_pivot` |
| Wording flags catch conditional language and AI persona/tool mentions (routes to review) | "would have paid" logged as binding: no flag; "ChatGPT persona" logged as real: auto-accepted | `logic.evidence_flags` |
| Pitch Canvas CC BY-SA credit and a no-accepted-traction warning on the Pitch Builder | Required notice existed only in a code comment | `views_student._pitch_builder` |

Tests added: `tests/test_review_fixes.py` (12). Load-test tool: `tools/load_test.py`.

## Stage 2 — post-pilot backlog (on `dev/stage2-backlog`, not merged)

**Decisions (2026-11-11):**
- **Venture bonus:** rank tiers (top third +5, middle +2.5, bottom 0).
- **Simulation:** the instructor enables it per team.
- **Reflection grade:** half completion, half a sampled read.
- **Review:** sampled (strength ≥ 7, flagged, near-duplicates, overrides, plus 1 spot check per team per round).

| Backlog item | Built | Where |
|---|---|---|
| L22 per-game settings and layout (H1) | Scoped settings keys (`db.GAME_SCOPED_KEYS`, `<key>@g<id>`, global fallback); per-game `game_schedule` and `game_round_topics`, seeded once from the global tables; `set_total_rounds` clamps only the active game | `db.get_setting/set_setting`, `_ensure_game_layout`, schedule/topic helpers |
| L17 four-strand grade + Gradebook | `grade_strands` (R1–R5 levels with reasons; completion; reflection); per-student `gradebook` with venture bonus tiers and reflection ratings; Gradebook page with CSV; Round Scores shows strands/criteria; students see a "How this round is scored" explainer | `logic.grade_strands/gradebook/venture_bonus_tiers/reflection_sample`, `vi.gradebook_page`, `vs._score_explainer` |
| L15 sampled review + near-duplicates (M2) | Auto-accept ≤ 6; spot check (`spot_check_item`, seeded and remembered); word-overlap similarity ≥ 0.85 flags `similar_to` | `logic.review_queue/find_similar_evidence` |
| L19 pitch citations (M5) | Claim blocks cite ledger items (`canvas._cites`); uncited claims warned; traction must cite an accepted behavioral item; feeds R5 | `logic.pitch_citation_report`, `vs._pitch_builder` |
| L23 first-attempt concepts + quality bar (M7) | `round_answers.first_quiz` kept; radar and grade use the first attempt; "relevant" is now required | `db.set_round_answer`, `logic.answer_quality/_concepts_component/misconception_report` |
| Join-code limits (M8) | 8-character codes for new teams; per-session and per-process failed-join throttles | `db.create_team`, `app._join_failed` |
| L5 interpretive strength | Four TBI contrasts plus sample/limitations points, capped by type; LOI ≤ 7; reasons stored and shown, not arithmetic | `logic.interpretive_strength`, evidence form |
| Assumption-status history (L2) | `assumptions.status_history`; shown on the Assumption Map | `db.set_assumption_status` |
| Simulation pathway (M6) | Per-team switch on Evidence Review; `simulate_experiment` (seeded, one run, sample from card minimum to 200, % result); origin Simulation, counted but never scored | `logic.simulate_experiment/sim_enabled` |
| Evidence interpretation field | `evidence.interpretation`, required when linked (form path) | evidence form |
| Effectuation terminology | Article terms first, nicknames as glosses | Founder & Opportunity, Market Events |
| Streamlit deprecations (L5) | `use_container_width` → `width`; `components.html` → `st.iframe` | app-wide |
| Residual flag / MP resume (L4, L1) | Learning step claimed before applying (at most once); MP notes skip teams already noted; Resume button when interrupted | `logic.on_round_change`, `_has_mp_note`, `mp_job_interrupted` |
| VP auction resubmits | One submission per team per round | `logic.run_vp_auction` |
| Labels | "Venture Valuation (simulated)"; backend label distinguishes Neon | `vs.dashboard`, `db.backend_name` |

**Not buildable here:** item 10, the live-class performance check. It is in the pilot checklist.

**Tests (2026-11-11):**
- **SQLite:** 117 passed.
- **Local Postgres 16:** 115 passed, 2 skipped (SQLite-only).
- **New file:** `tests/test_stage2.py` (20 tests).

**Load** (35 + 1 users, 2 vCPU, in-process; see `tools/load_test.py`):
- **SQLite:** writes p50 0.37 s / p95 2.78 s.
- **Postgres:** writes p50 0.33 s / p95 1.74 s.
- **Integrity:** 0 lost updates, 0 duplicate versions, 0 negative balances.
- **Why writes are slower than Stage 1:** each evidence log now runs a near-duplicate check, and canvas saves lock the team row.
- **Renders:** unchanged and harness-bound.

**Migration:** additive only.
- **New tables:** `game_schedule`, `game_round_topics`, `reflection_ratings`.
- **New columns:**
    - `evidence`: `interpretation`, `strength_dims`, `ladder_strength`, `strength_reasons`, `similar_to`
    - `assumptions`: `status_history`
    - `experiments`: `simulated`
    - `round_answers`: `first_quiz`
    - `reflections`: `assumption_id`, `changed_mind`
- **Rounds** frozen under rs-1 keep their old rubric; new freezes use rs-2.

**Rollback:** redeploy `27e5c08`. Old code ignores the new tables and columns. One caveat: per-game settings written after deploy live under `<key>@g<id>` and are ignored by the old code, so a rollback reverts to the deployment-wide settings.

## Roster template + member editing (2026-11-13, branch `dev/roster-members`)

- `assets/Example_Template.xlsx` — the instructor's ContactList workbook, byte-for-byte except personal data: emails, mailto hyperlinks and author fields replaced with `student@example.edu` / "Venture Foundry" (public repo). Formatting, formulas, array formulas kept.
- New table `stored_files(name, data base64, mime, source, updated_at)`; seeded once from the asset on `init_db` (never overwrites). `db.get_stored_file / put_stored_file / restore_shipped_file`. Included in SQLite and Postgres backups (backup walks all tables).
- Team Setup: download button serves the DB copy as `Example_Template.xlsx`; expander to replace (header-checked) or restore it.
- `logic.parse_roster`: numeric cells normalized (1.0 → "1"), blank formula rows skipped, Class/Section carried down.
- Members editor: `logic.game_members`, `logic.save_game_members` (validates; returns added/moved/removed) → `db.set_game_rosters` (one locked transaction; rejects teams from another game). Rosters remain `teams.roster` JSON — no schema change to teams.
- Tests: `tests/test_roster.py` (11). Suite: 129 passed SQLite; 127 passed + 2 skipped on Postgres 16.

## Work Review + summary reports (2026-12-07, merged to `main` as `ae6ebfc`)

Request: let the instructor review prior and current work in an organized way, and have the Foundry generate a well-organized summary report of substantial work for the team and for the instructor.

| Piece | What it does | Where |
|---|---|---|
| Work items | Every kind of team work becomes one uniform, round-stamped item: canvas versions (with a block-level diff vs the previous version), assumptions, experiments, evidence, pivots, partner commitments, concept answers, journal entries, AI-assist logs. Each has a `substantial` flag. Rows with no round (pre-stamping) go to round 0, "Round not recorded" — never guessed. | `report.work_items`, `canvas_history`, `canvas_diff` |
| "Substantial" rules | Canvas: first draft with ≥ 2 blocks, or any later version that changed a block. Evidence: counted (not withdrawn / duplicate / AI practice). Experiment: has a result, or a hypothesis of ≥ 6 words. Assumption: importance ≥ 4, Testing/Supported/Refuted, or linked to evidence/tests. Pivot: formal, or mini with evidence. Partner: has evidence. Concept: complete. Journal: ≥ 15 words (≥ 8 if tied to an assumption). AI log: evaluated, or ≥ 2 AUDIT fields. Minor items are counted, not listed. | `report._*_items` |
| Director **Work Review** page (Run each round group) | **One team, round by round:** timeline (committed, frozen/live score, counts per kind), each round expanded with criterion reasons and items; tabs for canvas version compare (any two versions, changed blocks only), assumptions & tests, evidence, journal by member, CSV/JSON export. **One round, all teams.** **Summary reports:** instructor/team version, round span, HTML + Markdown download, send team version to Inbox (plain text), all-teams zip. | `views_review.work_review` |
| Student **Team Report** page (Track & finish) | Round timeline + the team version of the report, downloadable. | `views_review.team_report` |
| Report content | Header; at a glance; key learning (settled assumptions, experiments with results, strongest accepted evidence, pivots); the business model now (latest canvases); round by round (newest first, substantial only, ≤ 8 per kind); then **team:** open risks / next steps, or **instructor:** round scores with strands/R-levels/adjustments, evidence review status counts, journal participation grid, AI use, points to discuss (uncommitted rounds, near-duplicates, outcome overrides, instructor status overrides, untested high-importance assumptions, stale designed tests, pending review, all-supporting evidence). | `report.build_report`, `to_markdown/to_html/to_text`, `cohort_zip` |
| Privacy | The team version never includes teammates' journal text — only who wrote a substantive entry. User text is HTML-escaped in the HTML report and in the page's markup. | tests |

**No schema change, no writes** except "Send to the team's Inbox" (one `messages` row). Rollback = redeploy `f0ec0a1`.

**Performance note:** a report reads the team's lists once per render (run-memoized) and calls `round_score` per round — frozen rows for ended rounds (lazily backfilled the first time, as elsewhere), a live computation for the current round. "One round, all teams" and the zip build every team's items, so they scale with the section; the zip is built only on a button press.

**Tests (2026-12-07):** `tests/test_work_review.py` (13: grouping, substantial filter, canvas diff, timeline, both report versions, round-limited report, journal privacy, HTML escaping, zip, all three Work Review modes, Inbox send, Team Report page) + the two new pages in `tests/test_page_smoke.py`.
- **SQLite:** 144 passed.
- **Local Postgres 16:** 142 passed, 2 skipped (SQLite-only).
- Also checked in a real Streamlit server + Chrome (Work Review modes, canvas compare, Team Report, the HTML report). Not run against Neon.

## Coaching guidance + navigation (2026-12-07, merged to `main`)

Request: add recommended instructor guidance (points to discuss) that gives constructive feedback, and make the app easier to navigate for students, teams and the instructor ("easy to get lost and not know what to do next").

| Piece | What it does | Where |
|---|---|---|
| Coaching engine | Per team: **strengths** (specific, quoting the team's own work: refuted-and-pivoted, contradicting evidence, behavioral evidence, pre-registered predictions, calibration, evidence-backed pivots, model updated after learning, commit streak, partners, verified AI); **growth** items with observation + concrete *try*, severity 1–3, and team-safe wording (rules: quiet two rounds, untested importance ≥ 4, stale designed tests, no prediction/threshold, opinion-heavy evidence, one-sided evidence, model unchanged after a refutation/pivot, canvas not revised in 2+ rounds, last round uncommitted, members without a journal entry, unverified AI, evidence without interpretation/limits, carried-over work); **questions** built from the record (+ the Director's questions as fallback); **next steps** (top 3 tries); **instructor follow-ups** ({text, page}); **attention** = sum of severities (≥ 6 🔴, ≥ 3 🟡, else 🟢). | `guidance.coaching` |
| Feedback message | Editable draft (sign-as, subject, body); Send → team Inbox with subject "Coaching feedback — Round N"; Rebuild draft; ✨ AI polish only when `logic.ai_available()`; history of sent feedback. | `guidance.feedback_draft/feedback_history`, `views_review._coaching_tab` |
| Work Review | New default **🧭 Coaching overview** (teams sorted by attention, feedback-sent status, Review & coach ▸). Team view: ◀ Previous / Next ▶, **Coaching** tab first; round filters moved into a collapsed expander; timeline moved into *By round*. Modes keyed `coach/team/round/reports`. | `views_review.work_review` |
| Reports | Both versions now include coaching right after *At a glance* (instructor: "Coaching guidance" with attention and priorities; team: "Feedback: what's working and what's next", no member names). Instructor "Points to discuss" became **Your follow-ups**. | `report.coaching_blocks` |
| Director navigation | **📋 What needs you now** on Start here (prioritized, Go ▸ to page and team); a strip on every other Director page (*next for you* + 🏠 Start here). "Cohort Overview" shortcut on Start here became "🧭 Coach teams". | `guidance.director_todo`, `views_review.director_todo_panel/director_next_strip`, `app.instructor_shell` |
| Student/team navigation | Round Briefing: **💬 Feedback from your instructor** (latest coaching message, this or last round) and **🗺️ path through the round** (carried → this round → per-member journal detail → Commit; Go ▸ per open step). The old duplicate "To finish Round N" checklist became a one-line status pointing to the path. Every page except the briefing shows *Round › section › page*, next step and **🏠 This week**; sidebar to-do items are buttons. Fixed literal `**` in the briefing's next-step banner. | `guidance.student_path/member_journals/latest_feedback`, `views_review.student_path_panel/student_feedback_card`, `app._next_action_strip/_sidebar_todo`, `views_student.round_briefing` |

**No schema change.** Writes: only the coaching message (one `messages` row). Rollback = redeploy `main` (`327b1f8`).

**Cost:** `coaching()` is run-memoized; the Coaching overview and Start here compute it for every team once per render. The per-page Director strip skips coaching (cheap checks only).

**Tests (2026-12-07):** `tests/test_work_review.py` now 22 (+ coaching specifics, team-safe wording, director to-do, student path order, send-and-student-sees-it, overview → team → next, Start here to-do + strip, student strip home). **SQLite 153 passed; Postgres 16 151 passed, 2 skipped.** Checked in a real Streamlit server + Chrome. Not run against Neon.

## Student review of rounds 1–3 (2026-12-09, branch `dev/student-review-fixes`)

From the student reviewer's document *Review_rounds_1-3.docx*. Overall: "This part made sense, and it was easy to understand." Eight change requests, all made:

| # | Review comment | Cause | Change | Where |
|---|---|---|---|---|
| 1 | Ctrl+Enter in an AI log closes it | The log is an `st.form` inside a popover; Ctrl+Enter in a text area submitted the form, the rerun closed the popover, and `clear_on_submit=True` wiped the text if a required field was empty | `enter_to_submit=False`; `clear_on_submit=False`; text cleared only after a successful save; confirmation shown as a toast after the rerun; error says nothing was lost. Verified in Chrome: after Ctrl+Enter the popover stays open with the text kept | `views_student._ai_full_log`, `_ai_ack_popover` |
| 2 | No visual cue that the Customer Profile is done | The "Saved" message was written just before `st.rerun()`, so it vanished | Message carried across the rerun (banner + toast); a status box lists this round's canvas deliverables ✅/⬜ and turns green ("Canvas work for Round N is done") when all are done; the canvas picker marks canvases saved this round with ✅ | `views_student.canvases` |
| 3 | Evidence form keeps old answers | Only 7 of ~15 field keys were cleared | Every `ev_*` field resets after a successful log (type, date, sample n, the four strength questions, linked assumption, direction, origin…). A failed log still keeps everything | `views_student.evidence_ledger` |
| 4 | Put the opportunity territory above the founder card | — | Moved; guide step reworded | `views_student.founder_opportunity` |
| 5 | Switching student in the Decision Journal keeps the previous student's text | Widget keys were per round, not per student | Form and field keys include the student (`jr_<field>_<student>_<round>`) | `views_student.decision_journal` |
| 6 | Start "Which AI" / "How did you use it" on the previous answer | — | New logs default to the team's most recent log's model and use type (and those two are not cleared after saving) | `views_student._ai_full_log` |
| 7 | Audit dropdowns are unclear; students will click through | Two-word labels | Full questions (e.g. "Is the AI assuming things about your case or customer that nobody has confirmed?", "How will YOU check the AI's main claim in the real world (not by asking the AI again)?") with guidance in the help, and plain-language answers. **Stored values unchanged** (display only, via `content.AI_AUDIT_DISPLAY`), so older logs read the same. New rule: a log can't be marked Verified with "No plan yet" as the check | `content.AI_AUDIT_QUESTIONS/AI_AUDIT_DISPLAY`, `_ai_full_log` |
| 8 | "Venture name and one-line description" | — | Label changed | `views_student._venture_name_section` area (candidate ventures form) |

**Random founder cards and territories (follow-up request, same branch).** Before this, every path assigned by position: Quick setup and roster import gave team 1 territory #1, team 2 #2…, "Varied archetypes" cards likewise, roster "Same for all teams" always used territory #1, and the single-team form started on the first territory and card. Now `logic.shuffled_assignments` assigns at random (system RNG) with **no repeats in a section until every territory has been used**, and territories already held by teams in that game are used last (so adding teams later doesn't duplicate). "Same for all teams" picks one random territory per section (Quick setup's shared-territory list starts with "🎲 Pick one at random"). The single-team form pre-selects a random unused territory and a random card (new pick after each team is created). Equal resources per difficulty are unchanged. Tests: `tests/test_random_assignment.py` (8).

**No schema change.** Rollback = redeploy `3566069`.

**Tests (2026-12-09):** SQLite 171 passed; Postgres 16 169 passed, 2 skipped. `tests/test_review_feedback.py` (10), one per item (Ctrl+Enter behaviour checked in Chrome, since AppTest can't send key presses).

## Known limitations / unresolved
- **Experiment-result writes:** evidence and credit are atomic in one transaction. The follow-on assumption-status refresh is a separate write; it is idempotent and is recomputed on the next evidence or result event if it is ever interrupted.
- **Legacy experiments:** those without numeric thresholds keep a manual outcome, with no override reason required.
- **Legacy results** have no `result_round`, so they never lock.
- **Round freezing** happens at advance; a round is not frozen at its deadline if the Director never advances.
- **Live preview:** the Round Scores sensitivity sliders affect only the open round; ended rounds show frozen scores.
- **Evidence editing:** there is no edit-in-place. Teams withdraw and re-log, and history is kept.
- **Review is not sampled:** every strength ≥ 6 or flagged item is queued. Bulk "Accept all unflagged" keeps it fast; time it in class.
- **Simulation origin** is reserved but nothing creates simulated evidence yet (deferred, Stage 4).
- **Single-process scope:** schedule and grading settings are still global across games (B8, Stage 2). The advance lock is in-process only.
- **Deprecation warnings:** Streamlit 1.67 warns about `use_container_width` and `st.components.v1.html` (the latter is past its stated removal date). These predate this branch; check before bumping Streamlit.

## Backlog (next)
- **Stage 2 — Claims as the thread:**
    - L5 interpretive strength (TBI four dimensions; reasons shown, not arithmetic)
    - L7 dependency links and At-risk propagation
    - L13 canvas dual meters and Claims map
    - L14 VP support from Claims
    - L24 iteration availability
    - L22 / B8 per-game settings
    - L23 / B15 first-attempt concept checks
- **Stage 3 — Assessment:**
    - L15 sampled review
    - L16 exceptions panel
    - L17 four-strand rubric with the decided **60/25/15 + ≤ 5% venture bonus**
    - L18 reflection tied to Claims
    - L21 cap and qualify mini-pivot, partner and lemonade rewards (B11/B17)
    - L25 schedule presets
    - L26 no-AI baseline check
- **Stage 4:** L10 means inventory and loss cap; L11 commitments and surprises; L12 interview record and practice persona; L19/L20 pitch citations and investment rationale.
- **Deferred:** simulated market, AI personas beyond scripted, file uploads, individual logins.

## Next recommended task
0. **First:** review `dev/stage2-backlog` and, if accepted, merge to `main` after a backup. Then run the pilot checklist. With Stage 2 merged, multiple sections can run on their own schedules, so the one-section-per-deployment condition no longer applies.

Stage 2, starting with **L22 / B8 per-game settings**. Schedule, grading and automation settings are global today, so two sections can't run different deadlines or weights. Then **L5 interpretive strength**, which replaces the category-only strength that Stage 1 still uses for new items.
