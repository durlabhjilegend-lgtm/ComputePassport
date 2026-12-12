"""ComputePassport Streamlit demo."""

import json
from dataclasses import asdict
from itertools import accumulate

import plotly.graph_objects as go
import streamlit as st

from billing import FALLBACK, METERED, Billing, BillingError, StripeAPI, audit_receipt, public_state, sandbox_key
from compute_passport import demo_report, enterprise_contract, evidence_hash
from integrity_lab import CHALLENGES, FIXED_QUANTITY_CHALLENGES, run_challenge
from payment_demo_ui import live_payment_demo
from settings import setting
from store import Store
from workload import NANOSECONDS, execute, live_report

PAGES = ("Overview", "Live Payment Demo", "ComputeCloud Sandbox", "Contract", "Evidence Explorer", "Attack Simulator",
         "Reconciliation", "Stripe Billing", "Audit Passport")
PAGE_LABELS = {"Attack Simulator": "Integrity Lab"}
SCENARIOS = {"enterprise": "Enterprise fixture", "rehearsal": "Sandbox payment rehearsal"}
DEFAULT_SCENARIO = "rehearsal"
STAGES = {
    "ready": "Sandbox connected", "awaiting_meter": "Meter aggregation pending",
    "meter_verified": "Meter quantity verified", "awaiting_renewal": "Renewal draft pending",
    "invoice_open": "Invoice open", "invoice_paid": "Stripe reports paid · payment verification incomplete",
}

st.set_page_config(page_title="ComputePassport", page_icon="◈", layout="wide")
st.markdown("""
<style>
  .block-container {max-width: 1320px; padding: 3.5rem clamp(1rem, 3vw, 3rem) 2.5rem;}
  [data-testid="stMain"] {font-size: 14px; line-height: 20px;}
  [data-testid="stMain"] h1 {font-size: 32px; line-height: 36px; letter-spacing: -.035em;}
  [data-testid="stMain"] :is(h2, h3) {font-size: 20px; line-height: 26px; letter-spacing: -.015em;}
  [data-testid="stCaptionContainer"] {opacity: 1;}
  [data-testid="stCaptionContainer"] p {color: #b0c3d9; font-size: 13px; line-height: 18px;}
  [data-testid="stSidebar"] {border-right: 1px solid #23334a;}
  [data-testid="stSidebar"] [role="radiogroup"] {align-items: stretch;}
  [data-testid="stSidebar"] [role="radiogroup"] label {
    min-height: 36px; padding: 5px 10px; margin: 0; border-radius: 6px;
    border-left: 3px solid transparent; display: flex; align-items: center;
  }
  [data-testid="stSidebar"] [role="radiogroup"] label:has(input:checked) {
    background: #173634; border-left-color: #69e0d3;
  }
  :is(button, a, input, [role="combobox"]):focus-visible,
  [role="radiogroup"] label:has(input:focus-visible) {
    outline: 2px solid #69e0d3; outline-offset: 2px;
  }
  [data-testid="stMetric"] {background: #141f30; border: 1px solid #25374e;
    border-radius: 6px; padding: 18px;}
  [data-testid="stMetricValue"], [data-testid="stTable"] td {font-variant-numeric: tabular-nums;}
  [data-testid="stMetricValue"] {font-size: 26px; letter-spacing: -.025em; font-weight: 650;}
  [data-testid="stMetricValue"] > div {overflow-wrap: anywhere; white-space: normal;}
  .st-key-overview-payable [data-testid="stMetric"] {
    background: #102b2b; border-color: #28645e; border-left: 4px solid #69e0d3;
  }
  .st-key-overview-payable [data-testid="stMetricValue"] {font-size: 36px; line-height: 40px;}
  [data-testid="stMetric"] { transition: border-color .18s ease, background-color .18s ease; }
  [data-testid="stMetric"]:hover { border-color: #39756e; background: #172b35; }
  [data-testid="stSidebar"] [role="radiogroup"] label { transition: background-color .18s ease; }
  [data-testid="stSidebar"] [role="radiogroup"] label:hover { background: #172d32; }
  [data-testid="stMain"] h1 { font-weight: 700; }
  [data-testid="stCodeBlock"], [data-testid="stJson"] { font-family: ui-monospace, monospace; }
  @media (prefers-reduced-motion: reduce) { * { transition-duration: 0s !important; } }
  .st-key-passport-summary {padding-left: 12px; border-left: 3px solid #69e0d3;}
</style>
""", unsafe_allow_html=True)


def money(cents):
    sign = "−" if cents < 0 else ""
    dollars, remainder = divmod(abs(cents), 100)
    return f"{sign}${dollars:,}.{remainder:02}" if remainder else f"{sign}${dollars:,}"


def signed_money(cents):
    return f"+{money(cents)}" if cents > 0 else money(cents)


def stage(state):
    if state.get("payment_verified"):
        return "Payment verified"
    if "export transaction" in (state.get("last_error") or ""):
        return "Stripe draft blocked by sandbox export limit"
    key = state.get("stage", "")
    if key == "payment_verified":
        return "Awaiting payment verification"
    return STAGES.get(key, key.replace("_", " ").capitalize() or "Sandbox invoice pending")


def waterfall(report):
    rejected = report["rejected_hours"] * report["contract"]["rate_cents"]
    cents = (report["original_cents"], -rejected, report["recovered_cents"],
             -report["sla_credit_cents"], report["payable_cents"])
    steps = " ".join(f"{'−' if amount < 0 else '+'} {money(abs(amount))}" for amount in cents[1:-1])
    st.caption(f"USD · {money(cents[0])} {steps} = **{money(cents[-1])}**")
    running = list(accumulate(cents[:-1]))
    categories = ["Provider claim", "Duplicate removed", "Usage recovered", "SLA credit", "Verified payable"]
    chart = go.Figure(go.Waterfall(
        x=categories,
        y=[amount / 100 for amount in cents[:-1]] + [0],
        measure=["absolute", "relative", "relative", "relative", "total"],
        text=[money(cents[0]), *(signed_money(amount) for amount in cents[1:-1]), money(cents[-1])],
        textposition="outside", cliponaxis=False, textfont={"size": 12},
        increasing={"marker": {"color": "#64e8bd"}}, decreasing={"marker": {"color": "#f59d8a"}},
        totals={"marker": {"color": "#69e0d3"}}, connector={"line": {"color": "#64748b", "dash": "dot"}},
        hovertemplate="%{x}<br>%{text}<extra></extra>",
    ))
    chart.update_layout(height=260, margin={"t": 12, "b": 42, "l": 8, "r": 8},
                        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
                        font={"color": "#e8eff9"},
                        xaxis={"tickangle": 0, "tickvals": categories, "tickfont": {"size": 11},
                               "ticktext": [label.replace(" ", "<br>", 1) for label in categories]},
                        yaxis={"tickprefix": "$", "gridcolor": "#23334a", "nticks": 5,
                               "range": [min(0, *running) / 100 * 1.15, max(100, *running) / 100 * 1.20]})
    st.plotly_chart(chart, width="stretch", config={"displayModeBar": False}, key="reconciliation-waterfall")


def usage_breakdown(report):
    approved = report["accepted_hours"]
    recovered = report["recovered_hours"]
    rejected = report["rejected_hours"]
    from_claim = approved - recovered
    st.caption(f"{approved + rejected:,} GPU-hours reviewed across claims and recovered usage")
    chart = go.Figure(go.Pie(
        labels=["Accepted from claim", "Recovered", "Rejected from claim"],
        values=[from_claim, recovered, rejected],
        hole=0.72, sort=False, direction="clockwise", textinfo="none",
        marker={"colors": ["#69e0d3", "#64e8bd", "#f59d8a"], "line": {"color": "#0b1220", "width": 2}},
        hovertemplate="%{label}<br>%{value:,} GPU-hours · %{percent}<extra></extra>",
    ))
    chart.update_layout(
        height=180, margin={"t": 3, "b": 3, "l": 0, "r": 0}, showlegend=False,
        paper_bgcolor="rgba(0,0,0,0)", font={"color": "#e8eff9"},
        annotations=[{"text": f"<b>{approved:,}</b><br>approved GPU-hours", "showarrow": False,
                      "x": 0.5, "y": 0.5, "font": {"size": 14}}],
    )
    st.plotly_chart(chart, width="stretch", config={"displayModeBar": False}, key="usage-donut")
    st.markdown(f":blue[●] **{from_claim:,}** accepted from claim  \n"
                f":green[●] **{recovered:,}** recovered  \n"
                f":orange[●] **{rejected:,}** rejected from claim")


def financial_impact(report):
    net = report["payable_cents"] - report["original_cents"]
    st.caption(f"Net change to provider claim · **{signed_money(net)} USD**")
    impacts = (-report["buyer_protected_cents"], report["recovered_cents"])
    dollars = [amount / 100 for amount in impacts]
    extent = max(1, *(abs(amount) for amount in dollars)) * 1.45
    chart = go.Figure(go.Bar(
        x=dollars, y=["Buyer protection", "Provider recovery"], orientation="h",
        marker_color=["#f59d8a", "#64e8bd"], width=0.52,
        text=[signed_money(amount) for amount in impacts], textposition="outside", cliponaxis=False,
        hovertemplate="%{y}<br>%{text} USD<extra></extra>",
    ))
    chart.update_layout(
        height=166, margin={"t": 8, "b": 28, "l": 8, "r": 8},
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)", font={"color": "#e8eff9"},
        xaxis={"range": [-extent, extent], "tickprefix": "$", "nticks": 5,
               "gridcolor": "#23334a", "zerolinecolor": "#64748b"},
        yaxis={"autorange": "reversed", "automargin": True},
    )
    st.plotly_chart(chart, width="stretch", config={"displayModeBar": False}, key="financial-impact-bars")


def overview(report, state, scenario):
    heading, action = st.columns([3, 1], vertical_alignment="center")
    with heading:
        st.title("Usage analytics")
        st.caption(f"{SCENARIOS[scenario]} · {report['contract']['period']} · Simulated GPU usage")
        st.write("Verify signed usage against contract terms before approved charges reach Stripe.")
        st.badge(stage(state), color="green" if state.get("payment_verified") else "gray")
    action.button("Open Integrity Lab", type="primary", on_click=st.session_state.update,
                  args=({"navigation": "Attack Simulator"},))
    payable, buyer, provider = st.columns([2, 1, 1])
    with payable.container(key="overview-payable"):
        st.metric("Verified payable", f"{money(report['payable_cents'])} USD")
        st.caption(f"Provider claim {money(report['original_cents'])} USD")
    buyer.metric("Buyer protected", money(report["buyer_protected_cents"]))
    provider.metric("Provider revenue recovered", money(report["recovered_cents"]))
    left, right = st.columns([1.8, 1], gap="medium")
    with left.container(border=True):
        st.subheader("Invoice reconciliation")
        waterfall(report)
    with right.container(border=True):
        st.subheader("GPU-hour breakdown")
        usage_breakdown(report)
    impact, billing = st.columns([1.8, 1], gap="medium")
    with impact.container(border=True):
        st.subheader("Buyer and provider impact")
        financial_impact(report)
    with billing.container(border=True):
        st.subheader("Billing totals")
        st.markdown(f"**{money(report['gross_cents'])} USD** verified gross  \n"
                    f"**{money(report['sla_credit_cents'])} USD** SLA credit")


def contract_page(report):
    st.title("Contract")
    contract = report["contract"]
    st.caption(f"{contract['contract_id']} · Version {contract['version']} · {contract['period']}")
    left, right = st.columns(2)
    left.markdown(f"**Provider** · {contract['provider']}")
    right.markdown(f"**Buyer** · {contract['buyer']}")
    region = "Germany (DE)" if contract["approved_region"] == "DE" else contract["approved_region"]
    infrastructure = "Dedicated" if contract["dedicated_required"] else "Any"
    st.markdown(f"**{money(contract['rate_cents'])} {contract['currency']} / GPU-hour** · "
                f"{region} · {infrastructure} · {money(contract['sla_credit_cents'])} SLA credit")
    st.table([
        {"Term": "Unit price", "Requirement": f"{money(contract['rate_cents'])} USD per GPU-hour"},
        {"Term": "Region", "Requirement": region},
        {"Term": "Infrastructure", "Requirement": infrastructure},
        {"Term": "Contractual SLA credit", "Requirement": f"{money(contract['sla_credit_cents'])} USD"},
    ])
    with st.expander("Contract JSON"):
        st.json(contract)


def row(decision):
    payload = decision["evidence"]["payload"]
    return {"Decision": decision["result"].capitalize(),
            "Stripe eligible": "Yes" if decision["stripe_eligible"] else "No",
            "Record": payload["event_id"], "Source": payload["source"], "GPU-hours": payload["hours"],
            "Workload": payload["workload_id"], "Reason": decision["reason"]}


def evidence_page(report):
    st.title("Evidence Explorer")
    st.caption("Simulated ledgers · Ed25519 signatures · SHA-256 evidence hashes")
    ledger, inspector = st.columns([1, 2])
    source = ledger.selectbox("Ledger", ("All", "provider", "buyer", "operations"), key="evidence-ledger")
    decision_order = {"rejected": 0, "recovered": 1, "credit": 2, "accepted": 3, "evidence": 4}
    ordered = sorted(enumerate(report["decisions"]), key=lambda entry: decision_order.get(entry[1]["result"], 5))
    decisions = {}
    for index, item in ordered:
        payload = item["evidence"]["payload"]
        if source == "All" or payload["source"] == source:
            # The same event can be shown as supporting evidence and as a billing decision.
            record = (payload["source"], payload["event_id"], item["result"], index)
            decisions[record] = item
    if not decisions:
        st.info("No evidence records in this ledger.")
        return
    if st.session_state.get("evidence-record") not in decisions:
        st.session_state["evidence-record"] = next(iter(decisions))
    selection = inspector.selectbox("Inspect record", list(decisions), key="evidence-record",
                                    format_func=lambda record: f"{record[1]} · {record[2]}")
    st.dataframe([row(item) for item in decisions.values()], hide_index=True, width="stretch", height=280,
                 column_config={"Decision": "Decision", "Stripe eligible": st.column_config.TextColumn(width=95),
                                "GPU-hours": st.column_config.NumberColumn(format="localized", width=86),
                                "Workload": st.column_config.TextColumn(width=132)})
    decision = decisions[selection]
    st.markdown(f"**{decision['result'].capitalize()}** · {decision['reason']}")
    with st.expander("Selected record JSON"):
        st.json(decision, expanded=False)


def reconciliation(report):
    st.title("Reconciliation")
    st.markdown(f"**Verified payable · {money(report['payable_cents'])} {report['contract']['currency']}**")
    st.subheader("Financial adjustments")
    rate = report["contract"]["rate_cents"]
    rows = []
    for label, hours, amount in (
        ("Provider claim", report["original_hours"], report["original_cents"]),
        ("Duplicate GPU-hours removed", -report["rejected_hours"], -report["rejected_hours"] * rate),
        ("Corroborated usage recovered", report["recovered_hours"], report["recovered_cents"]),
        ("Verified consumption and gross", report["accepted_hours"], report["gross_cents"]),
        ("Contractual SLA credit", None, -report["sla_credit_cents"]),
        ("Final payable", None, report["payable_cents"]),
    ):
        recovered = label == "Corroborated usage recovered"
        quantity = "—"
        if hours is not None:
            quantity = f"{hours:+,}" if recovered and hours else f"{hours:,}"
        rows.append({"Reconciliation step": label, "GPU-hours": quantity,
                     "USD": signed_money(amount) if recovered else money(amount)})
    st.table(rows)
    st.subheader("Evidence decisions")
    st.dataframe([row(item) for item in report["decisions"] if item["result"] != "evidence"],
                 hide_index=True, width="stretch",
                 column_order=("Decision", "Reason", "Record", "Source", "GPU-hours", "Workload", "Stripe eligible"),
                 column_config={"Reason": st.column_config.TextColumn(width="large"),
                                "Record": st.column_config.TextColumn(width=122),
                                "Workload": st.column_config.TextColumn(width=125),
                                "GPU-hours": st.column_config.NumberColumn(format="localized", width=86)})


def challenge_pipeline(run):
    stages = ("Usage Claim", "Signature Verification", "Contract Validation", "Reconciliation", "Stripe Eligibility")
    st.subheader("Verification pipeline")
    st.caption(" → ".join(stages))
    if run is None:
        return
    eligible = run.decision["stripe_eligible"]
    policy = "Passed"
    reconciliation = run.decision["result"].capitalize()
    stripe = "Eligible" if eligible else "Ineligible"
    if not run.signature_valid:
        policy = reconciliation = "Skipped"
    elif run.policy_error:
        policy = "Failed"
        reconciliation = "Rejected at intake"
    if run.stripe_result:
        stripe = {"timeout": "Meter write timeout", "resubmit": "Repeat blocked",
                  "payment": "Payment unverified"}[run.name]
    signals = ("Received", "Valid" if run.signature_valid else "Invalid", policy, reconciliation, stripe)
    for column, label, signal in zip(st.columns(5, gap="small"), stages, signals):
        with column.container(border=True):
            st.caption(label)
            if label == run.detected_at:
                st.badge(signal, color="orange")
                st.caption("Detected here")
            else:
                st.write(signal)


def challenge_evidence(record):
    fields = record.payload
    return {"Record": fields.event_id, "Source": fields.source, "Workload": fields.workload_id,
            "GPU-hours": fields.hours, "Region": fields.region}


def reset_challenge():
    st.session_state["lab-challenge"] = "duplicate"
    st.session_state["lab-hours"] = 400
    st.session_state.pop("lab-result", None)


def show_stripe_challenge(details):
    st.subheader("Local Stripe simulation")
    result, primary, secondary = st.columns(3)
    if "invoice_status" in details:
        result.metric("Invoice status", details["invoice_status"].capitalize())
        primary.metric("Amount due", money(details["amount_due_cents"]))
        secondary.metric("Amount paid", money(details["amount_paid_cents"]))
        verified = "Yes" if details["payment_verified"] else "No"
        st.caption(f"Payment verified · {verified} · Verified payment records {details['verified_payments']}")
    else:
        result.metric("Unique meter events", details["unique_meter_events"])
        primary.metric("Second-pass requests", details["requests_second_pass"])
        secondary.metric("Metered GPU-hours", f"{details['metered_gpu_hours']:,}")
        if "fault" in details:
            reused = "Yes" if details["same_key_on_retry"] else "No"
            st.caption(f"{details['fault']} Same idempotency key on retry · {reused}")
    with st.expander("Simulated billing trace"):
        st.json(details)


def simulator(contract, scenario):
    st.title("Integrity Lab")
    st.caption(f"Isolated simulation · {money(contract.rate_cents)} USD per GPU-hour · No external Stripe requests")
    with st.form("integrity-challenge", border=False):
        selector, quantity = st.columns([2, 1])
        name = selector.selectbox("Challenge", list(CHALLENGES), format_func=CHALLENGES.__getitem__, key="lab-challenge")
        hours = quantity.number_input("Original GPU-hours", min_value=1, max_value=10_000, value=400,
                                      step=50, key="lab-hours", help="SLA and Stripe use a fixed fixture.")
        actions = st.columns([1, 1, 3], gap="small")
        submitted = actions[0].form_submit_button("Run Challenge", type="primary")
        actions[1].form_submit_button("Reset Scenario", on_click=reset_challenge)
    if submitted:
        with st.spinner("Running the challenge through the billing checks…"):
            run = run_challenge(contract, scenario, name, 400 if name in FIXED_QUANTITY_CHALLENGES else hours)
        st.session_state["lab-result"] = (contract.contract_id, run)
    stored = st.session_state.get("lab-result")
    run = stored[1] if stored and stored[0] == contract.contract_id else None
    challenge_pipeline(run)
    if run is None:
        return

    decision, report = run.decision, run.report
    st.subheader(CHALLENGES[run.name])
    amounts = st.columns(4)
    amounts[0].metric("Original claimed amount", money(report["original_cents"]))
    amounts[1].metric("Corrected payable", money(report["payable_cents"]))
    amounts[2].metric("Overbilling prevented", money(report["buyer_protected_cents"]))
    amounts[3].metric("Revenue recovered", money(report["recovered_cents"]))
    st.caption(f"Valid baseline payable · {money(run.baseline_cents)} USD · Buyer protection includes any SLA credit")
    st.write(run.change)
    st.markdown(f"**Engine decision · {decision['result'].capitalize()}** — {decision['reason']}")
    eligibility = "Yes, approved by reconciliation" if decision["stripe_eligible"] else "No"
    st.caption(f"Eligible for Stripe submission · {eligibility} · Lab uses local data only")
    if not run.signature_valid:
        st.caption("Contract policy evaluation · Skipped after signature verification failed")
    else:
        st.caption(f"Contract policy evaluation · {run.policy_error or 'Passed'}")
    if run.stripe_result:
        st.badge(run.stripe_result["outcome"], color="orange")
        show_stripe_challenge(run.stripe_result)

    st.subheader("Original and challenged records")
    st.table([{"Version": label, **challenge_evidence(record)}
              for label, record in (("Original valid claim", run.original), ("Challenge record", run.focal))])
    with st.expander("Signed record details"):
        st.json({"original": asdict(run.original), "challenge": asdict(run.focal)}, expanded=1)
    ledger, evidence = st.columns(2)
    with ledger:
        st.subheader("Modified provider ledger")
        st.dataframe([challenge_evidence(item) for item in run.ledger], hide_index=True)
    with evidence:
        st.subheader("Corroborating evidence")
        if run.corroborating:
            rows = []
            for item in run.corroborating:
                item_hash = evidence_hash(item)
                role = "Available"
                if item_hash == decision["evidence_hash"]:
                    role = "Decision record"
                elif item_hash in decision["corroborating_hashes"]:
                    role = "Matched in decision"
                rows.append({"Evidence role": role, **challenge_evidence(item)})
            st.dataframe(rows, hide_index=True)
        else:
            st.caption("No corroborating record is present for this workload.")


def billing_page(report, store, state, *, scenario="enterprise", run_id=None):
    if run_id:
        st.subheader("Stripe sandbox invoice")
    else:
        st.title("Stripe Billing")
    secret = setting("STRIPE_SECRET_KEY")
    configured = sandbox_key(secret)
    st.caption("Stripe sandbox · verified usage only")
    status_column, primary, secondary = st.columns([1.35, 1, 1], vertical_alignment="center")
    status = status_column.empty()
    if scenario == "rehearsal":
        st.info("Separate payment rehearsal contract at $2.40 USD per simulated GPU-hour. "
                "The original enterprise contract uses $3.00.")
    if not configured:
        with st.expander("Connection details"):
            st.write("Set STRIPE_SECRET_KEY in the local .env to connect to your Stripe sandbox.")
    amounts = st.columns(2 if run_id else 3)
    if run_id:
        mode = FALLBACK
        st.caption("Standalone verified-usage invoice · USD per compute-second")
    else:
        candidates = (METERED, FALLBACK) if state.get("mode") != FALLBACK else (FALLBACK,)
        mode = st.radio("Invoice path", candidates, horizontal=True, key=f"invoice-path-{scenario}",
                        format_func=lambda choice: "Metered subscription" if choice == METERED else "Standalone invoice fallback",
                        disabled=bool(state.get("invoice_id")))
        if mode == FALLBACK and state.get("mode") != FALLBACK:
            st.caption("Selecting standalone billing locks this passport to that path.")
    quantity = report["accepted_quantity"] if run_id else report["accepted_hours"]
    invoice_link = primary.empty()
    sync = False
    if not state.get("invoice_id"):
        sync = primary.button("Sync approved usage", type="primary", disabled=not configured or not quantity)
    refresh = secondary.button("Check payment status", disabled=not configured or not state.get("invoice_id"))
    error = None
    if sync or refresh:
        try:
            with st.spinner("Requesting Stripe sandbox."):
                billing = Billing(store, StripeAPI(secret), scenario=scenario, run_id=run_id)
                state = billing.sync(mode) if sync else billing.refresh()
            if sync and state.get("invoice_id"):
                st.rerun()
        except (BillingError, RuntimeError, ImportError) as exc:
            error = str(exc)
            state = store.billing(report["passport_id"])
    error = error or state.get("last_error")
    status_label = stage(state) if configured or state else "Sandbox connection required"
    with status.container():
        st.badge(status_label, color="green" if state.get("payment_verified") else "gray")
    if error:
        st.error(error)
        if scenario == "enterprise" and "export transaction" in error:
            st.info("Stripe verified this draft's usage and total. The sandbox export limit prevents finalization.")
            st.button("Open sandbox payment rehearsal", on_click=st.query_params.__setitem__,
                      args=("scenario", DEFAULT_SCENARIO), type="primary")
    elif state.get("stage") in ("awaiting_meter", "meter_verified", "awaiting_renewal"):
        st.info("Retry Sync approved usage after a few seconds.")
    amounts[0].metric("Approved compute-seconds" if run_id else "Approved GPU-hours", f"{quantity:,}")
    if not run_id:
        hours = state.get("aggregated_hours")
        label = ("Stripe preview GPU-hours" if state.get("aggregation_source") == "subscription_preview"
                 else "Stripe meter GPU-hours")
        if hours is not None:
            amounts[1].metric(label, f"{hours:,.0f}")
        elif state.get("mode", mode) == FALLBACK:
            amounts[1].metric(label, "Standalone invoice")
        else:
            value = "Pending aggregation" if state.get("stage") == "awaiting_meter" else "Awaiting sync"
            amounts[1].metric(label, value)
    if "amount_due_cents" in state:
        amount_label, shown_amount = "Stripe invoice amount", state["amount_due_cents"]
    elif "draft_total_cents" in state:
        amount_label, shown_amount = "Verified Stripe draft total", state["draft_total_cents"]
    else:
        amount_label, shown_amount = "Expected invoice amount", report["payable_cents"]
    amounts[-1].metric(amount_label, money(shown_amount))
    if state.get("invoice_status") in ("open", "paid") and state.get("hosted_invoice_url"):
        is_open = state["invoice_status"] == "open"
        invoice_link.link_button("Open sandbox invoice" if is_open else "Open paid invoice",
                                 state["hosted_invoice_url"], type="primary")
        if is_open:
            st.caption("Pay with Stripe test card 4242 4242 4242 4242, a future expiry and any three-digit CVC.")
        with st.expander("Copy hosted invoice link"):
            st.code(state["hosted_invoice_url"], language=None)
    if state.get("payment_verified"):
        st.success(f"Stripe verified sandbox payment of {money(state['amount_paid_cents'])} USD.")
        if state.get("paid_at"):
            clock_label = "Stripe test-clock payment time" if state.get("clock") else "Stripe payment time"
            st.caption(f"{clock_label} {state['paid_at']} · API verified at {state['verified_at']}")
    if state.get("invoice_status"):
        st.write(f"Stripe invoice status · {state['invoice_status']}")
    resources = {key: val for key, val in public_state(state).items()
                 if key in ("account", "product", "price", "meter", "subscription", "subscription_item",
                            "clock", "metered_customer", "invoice_fallback_customer", "meter_events",
                            "invoice_id", "metered_draft", "invoice_fallback_draft", "payments", "credit_notes")}
    if resources:
        with st.expander("Stripe resource IDs"):
            st.json(resources)
    st.subheader("Verified webhook activity")
    invoice_id = state.get("invoice_id") or state.get(f"{state.get('mode')}_draft")
    events = store.webhooks(invoice_id)
    if events:
        st.dataframe(events, hide_index=True, width="stretch")
    else:
        st.caption("No signed webhook deliveries recorded for this invoice.")


def audit(report, store, *, embedded=False):
    if embedded:
        st.subheader("Audit Passport")
    else:
        st.title("Audit Passport")
    receipt = audit_receipt(store, report["passport_id"])
    contract = receipt["contract"]
    state = receipt["stripe_sandbox"]
    if state.get("finalization_blocked_reason") == "sandbox_export_limit":
        payment_status = "Stripe draft blocked by sandbox export limit"
    else:
        payment_status = stage(state)
    quantity = receipt["accepted_quantity"] if embedded else receipt["accepted_hours"]
    unit = "compute-seconds" if receipt["billing_unit"] == "compute-second" else "GPU-hours"
    with st.container(key="passport-summary", border=True):
        amount, details = st.columns([1, 1.4])
        amount.metric("Verified payable", f"{money(receipt['payable_cents'])} {contract['currency']}")
        details.caption(f"{contract['contract_id']} · Version {contract['version']} · "
                        f"Passport {receipt['passport_id'][:12]}")
        details.markdown(f"**{quantity:,}** approved {unit}")
        details.badge(f"Stripe sandbox · {payment_status}",
                      color="green" if state.get("payment_verified") else "gray")
        st.download_button("Download JSON receipt", json.dumps(receipt, indent=2),
                           file_name=f"computepassport-{report['passport_id'][:12]}.json",
                           mime="application/json", type="primary")
    if not embedded:
        st.caption("Ed25519 signatures establish evidence origin and integrity. GPU measurements are simulated.")
    with st.expander("Receipt details"):
        st.code(report["passport_id"], language=None)
        st.json(receipt, expanded=1)


def start_compute_instance(store):
    st.session_state.pop("compute-instance", None)
    store.start_compute_instance()


def computecloud(store):
    st.title("ComputeCloud Sandbox")
    st.caption("Local CPU testbed · measured wall-clock time · logical instances")
    instances = {instance["id"]: instance for instance in store.compute_instances()}
    if not instances:
        st.button("Start logical instance", type="primary", on_click=start_compute_instance, args=(store,))
        st.caption("Start an instance to run a local CPU workload and collect its signed execution receipt.")
        return
    instance_id = st.selectbox("Logical instance", list(instances), key="compute-instance")
    instance = instances[instance_id]
    controls = st.columns([2, 2, 1.5, 1.5], vertical_alignment="center")
    status = "Terminated" if instance["terminated_at"] else "Running"
    if controls[3].button("Terminate instance", disabled=status == "Terminated"):
        store.terminate_compute_instance(instance_id)
        st.rerun()
    controls[0].markdown(f"Instance · **{status}**")
    controls[2].button("Start logical instance", on_click=start_compute_instance, args=(store,),
                       type="primary" if status == "Terminated" else "secondary")
    run_key = f"compute-run-{instance_id}"
    if controls[1].button("Run measured CPU workload", disabled=status == "Terminated",
                          type="primary" if status == "Running" else "secondary"):
        try:
            with st.spinner("Executing the local workload."):
                st.session_state[run_key] = execute(store, instance_id)
        except ValueError as exc:
            st.error(str(exc))
    runs = {run["run_id"]: run for run in store.compute_runs(instance_id)}
    if not runs:
        st.caption(f"Instance started at {instance['started_at']}")
        if instance["terminated_at"]:
            st.caption(f"Instance terminated at {instance['terminated_at']}")
        return
    run_id = st.selectbox("Run history", list(runs), key=run_key,
                          format_func=lambda key: f"{runs[key]['started_at']} · {runs[key]['result']} · {key[:10]}")
    report = live_report(store, run_id)
    store.save_passport(report)
    measurement = report["measurement"]
    st.subheader("Measured execution")
    st.write(f"{measurement['hardware']} · {measurement['workload']}")
    elapsed = measurement["elapsed_ns"] / NANOSECONDS
    quantity = report["accepted_quantity"]
    cards = st.columns(3)
    cards[0].metric("Measured CPU time", f"{elapsed:.9f} s")
    cards[1].metric("Billable compute-seconds", str(quantity))
    cards[2].metric("Verified payable", money(report["payable_cents"]))
    st.caption(f"{report['contract']['rounding']} {quantity} × {money(report['contract']['rate_cents'])} USD.")
    if report["execution_error"]:
        st.error(f"Execution failed ({report['execution_error']}).")
    with st.expander("Run details"):
        st.caption(f"Instance started at {instance['started_at']}")
        if instance["terminated_at"]:
            st.caption(f"Instance terminated at {instance['terminated_at']}")
        st.write(f"UTC start {measurement['started_at']} · UTC end {measurement['finished_at']}")
        if not report["execution_error"]:
            st.caption("Result digest (SHA-256)")
            st.code(measurement["result_digest"], language=None)
    st.subheader("Evidence reconciliation")
    st.dataframe([{"Source": decision["evidence"]["payload"]["source"], "Decision": decision["result"],
                   "Reason": decision["reason"], "Billable": decision["stripe_eligible"]}
                  for decision in report["decisions"]], hide_index=True)
    st.caption("The testbed signs the receipt and claim with separate keys on the same host. "
               "Production needs independently trusted sources.")
    billing_page(report, store, store.billing(report["passport_id"]), run_id=run_id)
    audit(report, store, embedded=True)


def main():
    with st.sidebar:
        st.markdown("### ◈ ComputePassport")
        st.caption("COMPUTE VERIFICATION · SANDBOX")
        initial = 1 if (st.query_params.get("page") == "live-payment-demo" or "payment_demo" in st.query_params) else 0
        page = st.radio("Navigation", PAGES, index=initial, label_visibility="collapsed", key="navigation",
                        format_func=lambda item: PAGE_LABELS.get(item, item))
    if page == "Live Payment Demo":
        live_payment_demo(Store())
        return
    if page == "ComputeCloud Sandbox":
        computecloud(Store())
        return
    scenario = st.query_params.get("scenario", DEFAULT_SCENARIO)
    if scenario not in SCENARIOS:
        scenario = DEFAULT_SCENARIO
    contract = enterprise_contract(scenario)
    with st.sidebar:
        st.divider()
        st.caption(f"{contract.contract_id} · {contract.period}  \nSimulated telemetry · Stripe sandbox")
    if page == "Attack Simulator":
        simulator(contract, scenario)
        return
    store = Store()
    report = demo_report(contract)
    store.save_passport(report)
    state = store.billing(report["passport_id"])
    handlers = {
        "Overview": lambda: overview(report, state, scenario),
        "Contract": lambda: contract_page(report),
        "Evidence Explorer": lambda: evidence_page(report),
        "Reconciliation": lambda: reconciliation(report),
        "Stripe Billing": lambda: billing_page(report, store, state, scenario=scenario),
        "Audit Passport": lambda: audit(report, store),
    }
    handlers[page]()


if __name__ == "__main__":
    main()
