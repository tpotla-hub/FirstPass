"""Rendering for the Triagist dashboard, shared by the local app (app/dashboard.py) and the public snapshot
app (public_dashboard/app.py).

Imports only streamlit and pandas, never the triagist package, so the public app can run without it.
Both apps build the same plain-dict "view" (see triagist/dashboard_data.py for its fields) and call render().
With live=True the page also shows things that only make sense against the running poller (last poll,
requests left, today's spend against the daily cap).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from html import escape

import pandas as pd
import streamlit as st

CSS = """
<style>
  .block-container {padding-top: 2.2rem; max-width: 1280px;}
  h1, h2, h3 {letter-spacing: -0.01em;}
  .fp-sub {color: #57606a; font-size: 1.02rem; margin-top: -0.6rem; margin-bottom: 1.1rem;}
  .fp-pill {display: inline-block; padding: 2px 10px; border-radius: 999px; font-size: 0.78rem;
            margin: 0 6px 6px 0; border: 1px solid #d0d7de; background: #f6f8fa; color: #24292f;}
  .fp-pill.ok {background: #dafbe1; border-color: #aceebb; color: #116329;}
  .fp-pill.bad {background: #ffebe9; border-color: #ffcecb; color: #a40e26;}
  .fp-pill.wait {background: #fff8c5; border-color: #f2e08a; color: #7d4e00;}
  .fp-pill.label {background: #ddf4ff; border-color: #b6e3ff; color: #0550ae;}
  .fp-card {border: 1px solid #d0d7de; border-radius: 10px; padding: 14px 16px; background: #ffffff;
            height: 100%;}
  .fp-card h4 {margin: 0 0 6px 0; font-size: 0.82rem; text-transform: uppercase; letter-spacing: .04em;
               color: #57606a;}
  .fp-reply {border-left: 3px solid #0969da; background: #f6f8fa; padding: 10px 14px; border-radius: 6px;
             font-size: 0.93rem; white-space: pre-wrap;}
  .fp-silent {border-left: 3px solid #8c959f; background: #f6f8fa; padding: 10px 14px; border-radius: 6px;
              color: #57606a; font-size: 0.93rem;}
  .fp-title a {color: #24292f; text-decoration: none; font-weight: 600; font-size: 1.05rem;}
  .fp-title a:hover {color: #0969da;}
  .fp-meta {color: #57606a; font-size: 0.82rem; margin: 2px 0 8px 0;}
  div[data-testid="stMetricValue"] {font-size: 1.7rem;}
</style>
"""

DUP_NAMES = {"llm": "LLM duplicate probability", "blend": "LLM + hybrid rank", "cosine": "Top-1 cosine"}


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def pill(text: str, kind: str = "") -> str:
    return f'<span class="fp-pill {kind}">{escape(text)}</span>'


def ts(x) -> pd.Timestamp | None:
    """ISO string (or timestamp) -> UTC timestamp; None for missing values."""
    if x is None or (not isinstance(x, str) and pd.isna(x)):
        return None
    return pd.Timestamp(x)


def ago(t) -> str:
    if t is None or pd.isna(t):
        return "never"
    d = datetime.now(timezone.utc) - t
    if d < timedelta(minutes=1):
        return "just now"
    if d < timedelta(hours=1):
        return f"{int(d.total_seconds() // 60)} min ago"
    if d < timedelta(days=1):
        return f"{int(d.total_seconds() // 3600)} h ago"
    return f"{d.days} d ago"


def pct(x) -> str:
    return "–" if x is None else f"{x:.0%}"


# --------------------------------------------------------------------------
# Backtest tables (pure functions of results/*.json; also used by the snapshot export)
# --------------------------------------------------------------------------

def backtest_tables(base: dict | None, llm_lab: dict | None, dup: dict | None, analyzers: dict | None,
                    replies: dict | None) -> dict:
    """The tables the "Backtest results" tab shows, as rows of display columns."""
    out: dict = {}
    if base:
        preds = dict(base["labels"]["predictors"])
        if llm_lab:
            preds.update(llm_lab["labels"]["predictors"])
        sl = base["labels"]["slices"]
        out["labels"] = dict(n_all=sl["all"]["n"], n_recent=sl["recent"]["n"], n_post_cutoff=sl["post_cutoff"]["n"],
                             rows=[{
                                 "Setup": n, "Macro F1": round(p["slices"]["all"]["macro"]["f1"], 2),
                                 "Macro P": round(p["slices"]["all"]["macro"]["precision"], 2),
                                 "Macro R": round(p["slices"]["all"]["macro"]["recall"], 2),
                                 "Recent F1": round(p["slices"]["recent"]["macro"]["f1"], 2),
                                 "Post-cutoff F1": round(p["slices"]["post_cutoff"]["macro"]["f1"], 2),
                                 "bug+upstream merged F1": (round(p["merged"]["slices"]["all"]["macro"]["f1"], 2)
                                                            if p.get("merged") else None),
                             } for n, p in preds.items()])
    if dup:
        out["duplicates"] = dict(n_pos=dup["n_pos"], n_neg=dup["n_neg"], ceiling=dup["ceiling"], rows=[{
            "Method": DUP_NAMES[k], "Precision": round(m["loo"]["cv"]["precision"], 2),
            "Recall": f"{m['loo']['cv']['correct']}/{m['loo']['cv']['n_pos']}",
            "False alarms": f"{m['loo']['cv']['false_alarms']}/{m['loo']['cv']['n_neg']}",
            "Suggestions / month": m["policy"]["point"]["suggestions_per_month"],
            "Precision at real rate": round(m["policy"]["point"]["precision"], 2),
        } for k, m in dup["methods"].items()])
    if analyzers:
        mi, fx = analyzers["missing_info"], analyzers["fixed_in"]
        out["missing_info"] = dict(n=mi["n"], rows=[{
            "Field": v["name"], "Flagged": v["flagged"], "Asked": v["support"],
            "Precision": round(v["precision"], 2), "Recall": round(v["recall"], 2)} for v in mi["fields"].values()])
        out["fixed_in"] = dict(n=fx["n"], n_truth_any=fx["n_truth_any"], rows=[{
            "Variant": k, "Suggestions": v["fired"], "Right": v["right_any"],
            "Precision": round(v["precision_any"], 2)} for k, v in fx["variants"].items()])
        sf = mi.get("fields", {}).get("reproduction", {})
        out["sample_file"] = dict(precision=sf.get("precision"), tp=sf.get("tp"), flagged=sf.get("flagged")) if sf else {}
    if replies:
        out["policy"] = [{
            "Label": l, "Threshold": v["threshold"] if v["threshold"] is not None else "never",
            "Held-out precision": (round(v["held_out"]["precision"], 2)
                                   if v.get("held_out") and v["held_out"]["precision"] is not None else None),
            "Held-out correct / suggested": (f"{v['held_out']['tp']}/{v['held_out']['tp'] + v['held_out']['fp']}"
                                              if v.get("held_out") else "–"),
        } for l, v in replies["policy"]["labels"].items()]
        hp = replies["held_out_policy"]
        out["held_out_policy"] = {k: hp[k] for k in ("label_precision", "labels_right", "labels_suggested", "posted", "n")}
    return out


# --------------------------------------------------------------------------
# Page
# --------------------------------------------------------------------------

def render(v: dict, *, live: bool, snapshot_note: str | None = None) -> None:
    """Draw the whole dashboard from a view dict. live=False hides live-only pills and metrics."""
    repo = v["repo"]
    issue_url = f"https://github.com/{repo}/issues/"
    issues = v["issues"]
    summary = v["summary"]
    tables = v["tables"]
    backtest_policy = tables.get("held_out_policy")
    budget, cap = v["budget"], v["daily_cap"]
    spent = v["spent"]
    scored = [i for i in issues if i.get("score")]
    calls = pd.DataFrame(v["llm_calls"], columns=["day", "purpose", "calls", "cost", "input_tokens", "output_tokens"])

    st.markdown(CSS, unsafe_allow_html=True)

    # Header
    st.title("Triagist")
    st.markdown(f'<div class="fp-sub">A read-only triage assistant for <a href="https://github.com/{repo}">{repo}</a>. '
                "It reads every new issue, drafts the first-pass comment a maintainer might want (labels, missing "
                "information), and <b>never posts</b>: in shadow mode each draft is compared with what the maintainers "
                "actually did.</div>", unsafe_allow_html=True)
    if snapshot_note:
        st.markdown(f'<div class="fp-sub">{snapshot_note}</div>', unsafe_allow_html=True)
    pills = ""
    if live:
        status = v["status"]
        shadow_today = v["shadow_today"]
        pills += (pill(f"last poll {ago(ts(status['last_poll_at']))}", "ok" if status["has_run"] else "wait")
                  + pill(f"GitHub: GET only · {status['github_remaining']} requests left this hour")
                  + pill("last list request: 304 not modified" if status["last_list_status"] == 304 else
                         f"last list request: HTTP {status['last_list_status']}")
                  + pill(f"LLM today ${shadow_today:.3f} of ${cap:.2f} cap", "ok" if shadow_today < cap else "bad"))
    else:
        pills += pill("GitHub: GET only")
    pills += pill(f"pipeline {v['pipeline']}")
    st.markdown(pills, unsafe_allow_html=True)

    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("Issues watched", len(issues))
    c2.metric("Draft comments", sum(1 for i in issues if i["post"]),
              help="Issues where the policy let something through; the rest stay silent.")
    c3.metric("Scored", f"{len(scored)}", help="Scored once a maintainer acted, or after 7 days.")
    c4.metric("Label precision (shadow)", pct(summary["label_precision"]) if summary else "–",
              delta=(f"{(summary['label_precision'] - backtest_policy['label_precision']) * 100:+.0f} pts vs backtest"
                     if summary and summary["label_precision"] is not None and backtest_policy else None),
              delta_color="normal")
    c5.metric("Total LLM spend", f"${spent:.2f}", help=f"Hard budget ${budget:.2f} for the whole project.")

    tab_feed, tab_shadow, tab_bt, tab_cost = st.tabs(["Live feed", "Shadow vs backtest", "Backtest results", "Cost"])

    with tab_feed:
        _feed(issues, issue_url, live)
    with tab_shadow:
        _shadow(issues, scored, summary, backtest_policy, tables.get("sample_file") or {})
    with tab_bt:
        _backtest(tables)
    with tab_cost:
        _cost(v, calls, issues, live)


def _feed(issues: list[dict], issue_url: str, live: bool) -> None:
    if not issues:
        st.info("No predictions yet. Run `uv run python scripts/shadow.py --once --backfill-days 14`.")
    f1, f2 = st.columns([1, 3])
    only_posts = f1.toggle("Only issues with a draft comment", value=False)
    for r in issues:
        if only_posts and not r["post"]:
            continue
        plan = r.get("plan") or {}
        m = r.get("maintainer") or {}
        with st.container(border=True):
            left, right = st.columns([3, 2], gap="large")
            with left:
                st.markdown(f'<div class="fp-title"><a href="{issue_url}{r["issue_number"]}" target="_blank">'
                            f'#{r["issue_number"]} · {escape(r.get("title") or "")}</a></div>'
                            f'<div class="fp-meta">filed {ts(r["issue_created_at"]):%Y-%m-%d %H:%M} UTC · '
                            f'{"live" if r["mode"] == "live" else "backfill"} · predicted from data before filing</div>',
                            unsafe_allow_html=True)
                chips = "".join(pill(f"{l['label']} {l['confidence']:.2f}", "label") for l in plan.get("labels", []))
                chips += "".join(pill(f"ask: {x['field']}") for x in plan.get("missing", []))
                if chips:
                    st.markdown(chips, unsafe_allow_html=True)
                draft = r.get("draft_reply")
                if isinstance(draft, str) and draft:
                    st.markdown('<div class="fp-card"><h4>Draft comment (not posted)</h4>'
                                f'<div class="fp-reply">{escape(draft).replace("&lt;sub&gt;", "<sub>").replace("&lt;/sub&gt;", "</sub>")}</div></div>',
                                unsafe_allow_html=True)
                else:
                    why = "; ".join(plan.get("skipped", [])[:3]) or "no component passed the policy"
                    err = r.get("error")
                    if isinstance(err, str) and err:
                        why = err
                    st.markdown('<div class="fp-card"><h4>Stays silent</h4>'
                                f'<div class="fp-silent">{escape(why)}</div></div>', unsafe_allow_html=True)
            with right:
                did = []
                first_reply_at = ts(m.get("first_reply_at"))
                if first_reply_at is not None:
                    when = ago(first_reply_at) if live else f"on {first_reply_at:%Y-%m-%d}"
                    did.append(f'first reply <a href="{escape(m["first_reply_url"])}" target="_blank">{when}</a>'
                               + (f" asking for {', '.join(m['asked'])}" if m.get("asked") else ""))
                if m.get("labels_added"):
                    did.append("labels " + " ".join(pill(x, "label") for x in m["labels_added"]))
                if m.get("state") == "closed":
                    reason = m.get("state_reason")
                    did.append(f"closed{' as ' + reason.replace('_', ' ') if reason else ''}")
                body = "<br>".join(did) if did else '<span style="color:#57606a">no maintainer action yet</span>'
                verdict = ""
                s = r.get("score")
                d = s and s.get("details")
                if d:
                    for l, x in d["labels"].items():
                        verdict += pill(f"{l} ✓" if x["tp"] else f"{l} ✗", "ok" if x["tp"] else "bad")
                    if d["suggested"] and not d.get("has_truth"):
                        verdict += pill("labels unscored: no type label from a maintainer yet")
                    for a in d["asks"]:
                        verdict += pill(f"ask {a} ✓" if a in d["asked"] else f"ask {a}: not asked",
                                        "ok" if a in d["asked"] else "")
                    if d["missed"]:
                        verdict += pill("missed: " + ", ".join(d["missed"]), "wait")
                    verdict += pill("final" if s["final"] else "provisional (< 7 days)", "" if s["final"] else "wait")
                else:
                    verdict = pill("waiting for a maintainer", "wait")
                st.markdown(f'<div class="fp-card"><h4>What the maintainers did</h4>{body}'
                            f'<div style="margin-top:10px">{verdict}</div></div>', unsafe_allow_html=True)


def _shadow(issues, scored, live, backtest_policy, sample_file) -> None:
    st.subheader("Running shadow-mode precision vs the backtest")
    st.caption("Same definitions as docs/results.md: label truth = TRIAGE labels a maintainer set within 7 days "
               "(`upstream bug` counted as `bug`, as the policy suggests it); an ask is right if the maintainer's "
               "first reply asked for the same thing. Shadow numbers are provisional until 7 days after filing.")
    rows = [
        ("Suggested labels that were right", live and live["label_precision"],
         live and f"{live['labels_right']}/{live['labels_suggested']}",
         backtest_policy and backtest_policy["label_precision"],
         backtest_policy and f"{backtest_policy['labels_right']}/{backtest_policy['labels_suggested']} (last 12 months, held out)"),
        ("Maintainer labels we suggested (recall)", live and live["label_recall"],
         live and f"{live['labels_right']}/{live['labels_right'] + sum(len(s['score']['details']['missed']) for s in scored)}",
         None, None),
        ("Issues with a maintainer type label (scored for labels)", live and (live["with_truth"] / live["n"]),
         live and f"{live['with_truth']}/{live['n']}", None, None),
        ("Sample-file asks the maintainer also made", live and live["ask_precision"],
         live and f"{live['ask_hits']}/{live['asks']}", sample_file.get("precision"),
         sample_file and f"{sample_file['tp']}/{sample_file['flagged']} (2019+)"),
        ("Issues that get a comment", live and (live["posted"] / live["n"]), live and f"{live['posted']}/{live['n']}",
         backtest_policy and backtest_policy["posted"] / backtest_policy["n"],
         backtest_policy and f"{backtest_policy['posted']}/{backtest_policy['n']}"),
    ]
    st.dataframe(pd.DataFrame([dict(Metric=m, Shadow=pct(a), **{"Shadow (n)": b or "–"}, Backtest=pct(c),
                                    **{"Backtest (n)": d or "–"}) for m, a, b, c, d in rows]),
                 hide_index=True, use_container_width=True)
    if live and live["n"] < 30:
        st.info(f"Only {live['n']} scored issues so far ({live['final']} final); expect ±15–20 points of noise "
                "until a few dozen issues have come in.")
    if scored:
        st.markdown("**Per issue**")
        per = [dict(Issue=f"#{r['issue_number']}", Filed=ts(r["issue_created_at"]).strftime("%Y-%m-%d"),
                    Suggested=", ".join(d["suggested"]) or "–", Maintainer=", ".join(d["truth"]) or "–",
                    Asks=", ".join(d["asks"]) or "–", Asked=", ".join(d["asked"]) or "–",
                    Status="final" if r["score"]["final"] else "provisional")
               for r in scored for d in [r["score"]["details"]]]
        st.dataframe(pd.DataFrame(per), hide_index=True, use_container_width=True)


def _backtest(tables: dict) -> None:
    st.subheader("Backtest (leak-free, every prediction uses only data from before the issue)")
    lab = tables.get("labels")
    if lab:
        st.markdown(f"**Label prediction** · {lab['n_all']} issues (2019+), recent = last 12 months "
                    f"({lab['n_recent']}), post-cutoff = after the LLM's training data ({lab['n_post_cutoff']})")
        st.dataframe(pd.DataFrame(lab["rows"]).sort_values("Macro F1", ascending=False), hide_index=True,
                     use_container_width=True)
    dup = tables.get("duplicates")
    if dup:
        st.markdown(f"**Duplicates** · {dup['n_pos']} known duplicates + {dup['n_neg']} non-duplicates, threshold "
                    f"chosen by leave-one-out. Original in the top 5 for {dup['ceiling']}/{dup['n_pos']}. "
                    "Decision: **stay silent** (precision at the real duplicate rate far below 0.5).")
        st.dataframe(pd.DataFrame(dup["rows"]), hide_index=True, use_container_width=True)
    mi, fx = tables.get("missing_info"), tables.get("fixed_in")
    if mi and fx:
        a, b = st.columns(2)
        with a:
            st.markdown(f"**Missing information** · {mi['n']} bug reports; truth = maintainer's first reply asked")
            st.dataframe(pd.DataFrame(mi["rows"]), hide_index=True, use_container_width=True)
        with b:
            st.markdown(f"**Fixed in an earlier release** · {fx['n']} issues, {fx['n_truth_any']} answered that way")
            st.dataframe(pd.DataFrame(fx["rows"]), hide_index=True, use_container_width=True)
    if tables.get("policy"):
        st.markdown("**Policy** · per-label thresholds tuned on older issues, checked on the last 12 months")
        st.dataframe(pd.DataFrame(tables["policy"]), hide_index=True, use_container_width=True)
    st.caption("Full tables and caveats: docs/results.md.")


def _cost(v: dict, calls: pd.DataFrame, issues: list[dict], live: bool) -> None:
    budget, cap, spent = v["budget"], v["daily_cap"], v["spent"]
    st.subheader("LLM cost")
    costs = [float(i["cost_usd"]) for i in issues if i.get("cost_usd") is not None]
    per_issue = sum(costs) / len(costs) if costs else None
    if live:
        shadow_today = v["shadow_today"]
        k1, k2, k3, k4 = st.columns(4)
        k3.metric("Shadow mode today", f"${shadow_today:.4f}", help=f"Hard daily cap ${cap:.2f}")
    else:
        k1, k2, k4 = st.columns(3)
    k1.metric("Total spend", f"${spent:.4f}")
    k2.metric("Project budget left", f"${budget - spent:.2f}")
    k4.metric("Per shadow issue", f"${per_issue:.5f}" if per_issue else "–",
              help="Labels + composer, as billed when first computed")
    st.progress(min(spent / budget, 1.0), text=f"${spent:.2f} of ${budget:.2f} project budget")
    if live:
        st.progress(min(shadow_today / cap, 1.0), text=f"${shadow_today:.4f} of ${cap:.2f} daily shadow cap")
    if len(calls):
        by_purpose = (calls.groupby("purpose", as_index=False)
                      .agg(calls=("calls", "sum"), cost=("cost", "sum"), input_tokens=("input_tokens", "sum"),
                           output_tokens=("output_tokens", "sum")).sort_values("cost", ascending=False))
        by_purpose["cost"] = by_purpose["cost"].map(lambda x: f"${x:.4f}")
        a, b = st.columns([3, 2])
        with a:
            daily = calls.groupby("day", as_index=False)["cost"].sum()
            st.markdown("**Spend per day (USD)**")
            st.bar_chart(daily, x="day", y="cost", height=260)
        with b:
            st.markdown("**By purpose**")
            st.dataframe(by_purpose, hide_index=True, use_container_width=True)
    st.caption("Every call goes through triagist/llm.py: disk cache, logged to llm_calls, refused before sending "
               "if it could exceed the project budget or the daily shadow cap. Model: claude-haiku-5-5.")
