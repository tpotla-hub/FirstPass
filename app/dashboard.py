"""firstpass dashboard: shadow-mode live feed, running precision vs the backtest, backtest tables, cost.

  uv run streamlit run app/dashboard.py

Reads the local Postgres (shadow_* tables, llm_calls) and results/*.json. Read-only.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from html import escape

import pandas as pd
import streamlit as st

from firstpass.config import PROJECT_ROOT, get_settings
from firstpass.db import connect
from firstpass.shadow import DAILY_CAP_USD, PIPELINE_VERSION, SHADOW_PURPOSE, summarize

RESULTS = PROJECT_ROOT / "results"
REPO = get_settings().target_repo
ISSUE_URL = f"https://github.com/{REPO}/issues/"

st.set_page_config(page_title="firstpass · shadow mode", page_icon="📮", layout="wide")

st.markdown("""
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
""", unsafe_allow_html=True)


# --------------------------------------------------------------------------
# Data
# --------------------------------------------------------------------------

@st.cache_data(ttl=60)
def q(sql: str, params: tuple = ()) -> pd.DataFrame:
    with connect(vector=False) as conn:
        cur = conn.execute(sql, params)
        cols = [c.name for c in cur.description]
        return pd.DataFrame(cur.fetchall(), columns=cols)


@st.cache_data(ttl=300)
def results(name: str) -> dict | None:
    p = RESULTS / name
    return json.loads(p.read_text()) if p.exists() else None


def pill(text: str, kind: str = "") -> str:
    return f'<span class="fp-pill {kind}">{escape(text)}</span>'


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


feed = q("""
    SELECT p.id, p.issue_number, p.title, p.mode, p.predicted_at, p.issue_created_at, p.plan, p.draft_reply,
           p.post, p.error, p.cost_usd, o.first_action_at, o.first_reply_at, o.first_reply_id, o.asked,
           o.triage_labels, o.labels_added, o.state, o.state_reason, s.final, s.reason, s.details
    FROM shadow_predictions p
    LEFT JOIN shadow_outcomes o ON o.issue_number = p.issue_number
    LEFT JOIN shadow_scores s ON s.prediction_id = p.id
    WHERE p.pipeline_version = %s
    ORDER BY p.issue_created_at DESC""", (PIPELINE_VERSION,))
state = q("SELECT key, value, updated_at FROM shadow_state")
state = {r.key: r.value for r in state.itertuples()}
calls = q("""SELECT date_trunc('day', called_at) AS day, purpose, count(*) AS calls, sum(cost_usd)::float AS cost,
                    sum(input_tokens + cache_read_input_tokens + cache_creation_input_tokens) AS input_tokens,
                    sum(output_tokens) AS output_tokens
             FROM llm_calls GROUP BY 1, 2 ORDER BY 1""")
budget = 3.00
spent = float(calls["cost"].sum()) if len(calls) else 0.0
today = pd.Timestamp.now(tz="UTC").normalize()
shadow_today = float(calls[(calls["day"] >= today) & calls["purpose"].str.startswith(SHADOW_PURPOSE)]["cost"].sum()) \
    if len(calls) else 0.0
scored = [dict(final=bool(r.final), details=r.details) for r in feed.itertuples() if r.details is not None]
live = summarize(scored) if scored else None
replies = results("replies.json")
backtest_policy = replies["held_out_policy"] if replies else None
analyzers = results("analyzers.json")

# --------------------------------------------------------------------------
# Header
# --------------------------------------------------------------------------

st.title("firstpass")
st.markdown(f'<div class="fp-sub">A read-only triage assistant for <a href="https://github.com/{REPO}">{REPO}</a>. '
            "It reads every new issue, drafts the first-pass comment a maintainer might want (labels, missing "
            "information), and <b>never posts</b>: in shadow mode each draft is compared with what the maintainers "
            "actually did.</div>", unsafe_allow_html=True)
last = state.get("last_run", {})
lst = state.get("issues_list", {})
st.markdown(
    pill(f"last poll {ago(pd.Timestamp(last['at']) if last.get('at') else None)}", "ok" if last else "wait")
    + pill(f"GitHub: GET only · {last.get('github_remaining', '–')} requests left this hour")
    + pill("last list request: 304 not modified" if lst.get("last_status") == 304 else
           f"last list request: HTTP {lst.get('last_status', '–')}")
    + pill(f"LLM today ${shadow_today:.3f} of ${DAILY_CAP_USD:.2f} cap", "ok" if shadow_today < DAILY_CAP_USD else "bad")
    + pill(f"pipeline {PIPELINE_VERSION.split(' ')[0]}"), unsafe_allow_html=True)

c1, c2, c3, c4, c5 = st.columns(5)
c1.metric("Issues watched", len(feed))
c2.metric("Draft comments", int(feed["post"].sum()) if len(feed) else 0,
          help="Issues where the policy let something through; the rest stay silent.")
c3.metric("Scored", f"{len(scored)}", help="Scored once a maintainer acted, or after 7 days.")
c4.metric("Label precision (shadow)", pct(live["label_precision"]) if live else "–",
          delta=(f"{(live['label_precision'] - backtest_policy['label_precision']) * 100:+.0f} pts vs backtest"
                 if live and live["label_precision"] is not None and backtest_policy else None),
          delta_color="normal")
c5.metric("Total LLM spend", f"${spent:.2f}", help=f"Hard budget ${budget:.2f} for the whole project.")

tab_feed, tab_shadow, tab_bt, tab_cost = st.tabs(["Live feed", "Shadow vs backtest", "Backtest results", "Cost"])

# --------------------------------------------------------------------------
# (a) Live feed
# --------------------------------------------------------------------------

with tab_feed:
    if feed.empty:
        st.info("No predictions yet. Run `uv run python scripts/shadow.py --once --backfill-days 14`.")
    f1, f2 = st.columns([1, 3])
    only_posts = f1.toggle("Only issues with a draft comment", value=False)
    for r in feed.itertuples():
        if only_posts and not r.post:
            continue
        plan = r.plan or {}
        with st.container(border=True):
            left, right = st.columns([3, 2], gap="large")
            with left:
                st.markdown(f'<div class="fp-title"><a href="{ISSUE_URL}{r.issue_number}" target="_blank">'
                            f'#{r.issue_number} · {escape(r.title or "")}</a></div>'
                            f'<div class="fp-meta">filed {r.issue_created_at:%Y-%m-%d %H:%M} UTC · '
                            f'{"live" if r.mode == "live" else "backfill"} · predicted from data before filing</div>',
                            unsafe_allow_html=True)
                chips = "".join(pill(f"{l['label']} {l['confidence']:.2f}", "label") for l in plan.get("labels", []))
                chips += "".join(pill(f"ask: {m['field']}") for m in plan.get("missing", []))
                if chips:
                    st.markdown(chips, unsafe_allow_html=True)
                if isinstance(r.draft_reply, str) and r.draft_reply:
                    st.markdown('<div class="fp-card"><h4>Draft comment (not posted)</h4>'
                                f'<div class="fp-reply">{escape(r.draft_reply).replace("&lt;sub&gt;", "<sub>").replace("&lt;/sub&gt;", "</sub>")}</div></div>',
                                unsafe_allow_html=True)
                else:
                    why = "; ".join(plan.get("skipped", [])[:3]) or "no component passed the policy"
                    if isinstance(r.error, str) and r.error:
                        why = r.error
                    st.markdown('<div class="fp-card"><h4>Stays silent</h4>'
                                f'<div class="fp-silent">{escape(why)}</div></div>', unsafe_allow_html=True)
            with right:
                did = []
                if r.first_reply_at is not None and not pd.isna(r.first_reply_at):
                    did.append(f'first reply <a href="{ISSUE_URL}{r.issue_number}#issuecomment-{int(r.first_reply_id)}" '
                               f'target="_blank">{ago(r.first_reply_at)}</a>'
                               + (f" asking for {', '.join(r.asked)}" if r.asked else ""))
                if r.labels_added:
                    did.append("labels " + " ".join(pill(x, "label") for x in r.labels_added))
                if r.state == "closed":
                    did.append(f"closed{' as ' + r.state_reason.replace('_', ' ') if r.state_reason else ''}")
                body = "<br>".join(did) if did else '<span style="color:#57606a">no maintainer action yet</span>'
                verdict = ""
                d = r.details
                if d:
                    for l, v in d["labels"].items():
                        verdict += pill(f"{l} ✓" if v["tp"] else f"{l} ✗", "ok" if v["tp"] else "bad")
                    if d["suggested"] and not d.get("has_truth"):
                        verdict += pill("labels unscored: no type label from a maintainer yet")
                    for a in d["asks"]:
                        verdict += pill(f"ask {a} ✓" if a in d["asked"] else f"ask {a}: not asked",
                                        "ok" if a in d["asked"] else "")
                    if d["missed"]:
                        verdict += pill("missed: " + ", ".join(d["missed"]), "wait")
                    verdict += pill("final" if r.final else "provisional (< 7 days)", "" if r.final else "wait")
                else:
                    verdict = pill("waiting for a maintainer", "wait")
                st.markdown(f'<div class="fp-card"><h4>What the maintainers did</h4>{body}'
                            f'<div style="margin-top:10px">{verdict}</div></div>', unsafe_allow_html=True)

# --------------------------------------------------------------------------
# (b) Shadow vs backtest
# --------------------------------------------------------------------------

with tab_shadow:
    st.subheader("Running shadow-mode precision vs the backtest")
    st.caption("Same definitions as docs/results.md: label truth = TRIAGE labels a maintainer set within 7 days "
               "(`upstream bug` counted as `bug`, as the policy suggests it); an ask is right if the maintainer's "
               "first reply asked for the same thing. Shadow numbers are provisional until 7 days after filing.")
    sample_file = (analyzers or {}).get("missing_info", {}).get("fields", {}).get("reproduction", {})
    rows = [
        ("Suggested labels that were right", live and live["label_precision"],
         live and f"{live['labels_right']}/{live['labels_suggested']}",
         backtest_policy and backtest_policy["label_precision"],
         backtest_policy and f"{backtest_policy['labels_right']}/{backtest_policy['labels_suggested']} (last 12 months, held out)"),
        ("Maintainer labels we suggested (recall)", live and live["label_recall"],
         live and f"{live['labels_right']}/{live['labels_right'] + sum(len(s['details']['missed']) for s in scored)}",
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
        per = [dict(Issue=f"#{r.issue_number}", Filed=r.issue_created_at.strftime("%Y-%m-%d"),
                    Suggested=", ".join(r.details["suggested"]) or "–", Maintainer=", ".join(r.details["truth"]) or "–",
                    Asks=", ".join(r.details["asks"]) or "–", Asked=", ".join(r.details["asked"]) or "–",
                    Status="final" if r.final else "provisional")
               for r in feed.itertuples() if r.details is not None]
        st.dataframe(pd.DataFrame(per), hide_index=True, use_container_width=True)

# --------------------------------------------------------------------------
# (c) Backtest results
# --------------------------------------------------------------------------

with tab_bt:
    st.subheader("Backtest (leak-free, every prediction uses only data from before the issue)")
    llm_lab = results("llm_labels_loose.json")
    base = results("backtest_loose.json")
    if base:
        preds = dict(base["labels"]["predictors"])
        if llm_lab:
            preds.update(llm_lab["labels"]["predictors"])
        sl = base["labels"]["slices"]
        st.markdown(f"**Label prediction** · {sl['all']['n']} issues (2019+), recent = last 12 months "
                    f"({sl['recent']['n']}), post-cutoff = after the LLM's training data ({sl['post_cutoff']['n']})")
        st.dataframe(pd.DataFrame([{
            "Setup": n, "Macro F1": round(p["slices"]["all"]["macro"]["f1"], 2),
            "Macro P": round(p["slices"]["all"]["macro"]["precision"], 2),
            "Macro R": round(p["slices"]["all"]["macro"]["recall"], 2),
            "Recent F1": round(p["slices"]["recent"]["macro"]["f1"], 2),
            "Post-cutoff F1": round(p["slices"]["post_cutoff"]["macro"]["f1"], 2),
            "bug+upstream merged F1": round(p["merged"]["slices"]["all"]["macro"]["f1"], 2) if p.get("merged") else None,
        } for n, p in preds.items()]).sort_values("Macro F1", ascending=False), hide_index=True, use_container_width=True)
    dup = results("llm_duplicates.json")
    if dup:
        names = {"llm": "LLM duplicate probability", "blend": "LLM + hybrid rank", "cosine": "Top-1 cosine"}
        st.markdown(f"**Duplicates** · {dup['n_pos']} known duplicates + {dup['n_neg']} non-duplicates, threshold "
                    f"chosen by leave-one-out. Original in the top 5 for {dup['ceiling']}/{dup['n_pos']}. "
                    "Decision: **stay silent** (precision at the real duplicate rate far below 0.5).")
        st.dataframe(pd.DataFrame([{
            "Method": names[k], "Precision": round(m["loo"]["cv"]["precision"], 2),
            "Recall": f"{m['loo']['cv']['correct']}/{m['loo']['cv']['n_pos']}",
            "False alarms": f"{m['loo']['cv']['false_alarms']}/{m['loo']['cv']['n_neg']}",
            "Suggestions / month": m["policy"]["point"]["suggestions_per_month"],
            "Precision at real rate": round(m["policy"]["point"]["precision"], 2),
        } for k, m in dup["methods"].items()]), hide_index=True, use_container_width=True)
    if analyzers:
        mi, fx = analyzers["missing_info"], analyzers["fixed_in"]
        a, b = st.columns(2)
        with a:
            st.markdown(f"**Missing information** · {mi['n']} bug reports; truth = maintainer's first reply asked")
            st.dataframe(pd.DataFrame([{"Field": v["name"], "Flagged": v["flagged"], "Asked": v["support"],
                                        "Precision": round(v["precision"], 2), "Recall": round(v["recall"], 2)}
                                       for v in mi["fields"].values()]), hide_index=True, use_container_width=True)
        with b:
            st.markdown(f"**Fixed in an earlier release** · {fx['n']} issues, {fx['n_truth_any']} answered that way")
            st.dataframe(pd.DataFrame([{"Variant": k, "Suggestions": v["fired"], "Right": v["right_any"],
                                        "Precision": round(v["precision_any"], 2)}
                                       for k, v in fx["variants"].items()]), hide_index=True, use_container_width=True)
    if replies:
        pol = replies["policy"]
        st.markdown("**Policy** · per-label thresholds tuned on older issues, checked on the last 12 months")
        st.dataframe(pd.DataFrame([{
            "Label": l, "Threshold": v["threshold"] if v["threshold"] is not None else "never",
            "Held-out precision": (round(v["held_out"]["precision"], 2)
                                   if v.get("held_out") and v["held_out"]["precision"] is not None else None),
            "Held-out correct / suggested": (f"{v['held_out']['tp']}/{v['held_out']['tp'] + v['held_out']['fp']}"
                                              if v.get("held_out") else "–"),
        } for l, v in pol["labels"].items()]), hide_index=True, use_container_width=True)
    st.caption("Full tables and caveats: docs/results.md.")

# --------------------------------------------------------------------------
# (d) Cost
# --------------------------------------------------------------------------

with tab_cost:
    st.subheader("LLM cost")
    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Total spend", f"${spent:.4f}")
    k2.metric("Project budget left", f"${budget - spent:.2f}")
    k3.metric("Shadow mode today", f"${shadow_today:.4f}", help=f"Hard daily cap ${DAILY_CAP_USD:.2f}")
    per_issue = float(feed["cost_usd"].astype(float).mean()) if len(feed) else None
    k4.metric("Per shadow issue", f"${per_issue:.5f}" if per_issue else "–",
              help="Labels + composer, as billed when first computed")
    st.progress(min(spent / budget, 1.0), text=f"${spent:.2f} of ${budget:.2f} project budget")
    st.progress(min(shadow_today / DAILY_CAP_USD, 1.0), text=f"${shadow_today:.4f} of ${DAILY_CAP_USD:.2f} daily shadow cap")
    if len(calls):
        by_purpose = (calls.groupby("purpose", as_index=False)
                      .agg(calls=("calls", "sum"), cost=("cost", "sum"), input_tokens=("input_tokens", "sum"),
                           output_tokens=("output_tokens", "sum")).sort_values("cost", ascending=False))
        by_purpose["cost"] = by_purpose["cost"].map(lambda x: f"${x:.4f}")
        a, b = st.columns([3, 2])
        with a:
            daily = calls.groupby("day", as_index=False)["cost"].sum()
            daily["day"] = daily["day"].dt.strftime("%Y-%m-%d")
            st.markdown("**Spend per day (USD)**")
            st.bar_chart(daily, x="day", y="cost", height=260)
        with b:
            st.markdown("**By purpose**")
            st.dataframe(by_purpose, hide_index=True, use_container_width=True)
    st.caption("Every call goes through firstpass/llm.py: disk cache, logged to llm_calls, refused before sending "
               "if it could exceed the project budget or the daily shadow cap. Model: claude-haiku-5-5.")
