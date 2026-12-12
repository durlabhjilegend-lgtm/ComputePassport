"""Streamlit controls for the isolated Stripe sandbox walkthrough."""

import json
import time
from urllib.parse import quote

import streamlit as st

from billing import FALLBACK, METERED, Billing, BillingError, StripeAPI, audit_receipt, sandbox_key
from payment_demo import start_payment_demo
from settings import setting


def progress(report, state):
    stages = (
        ("Workload", True), ("Evidence", True), ("Verification", True),
        ("Meter", bool(state.get("aggregation_source"))),
        ("Invoice", bool(state.get("invoice_id"))),
        ("Payment", bool(state.get("payment_verified"))), ("Audit Passport", bool(state.get("payment_verified"))),
    )
    for column, (label, complete) in zip(st.columns(len(stages)), stages):
        skipped = label == "Meter" and state.get("mode") == FALLBACK and not complete
        column.badge(f"{'✓' if complete else '—' if skipped else '○'} {label}",
                     color="green" if complete else "gray")


def dashboard_records(state):
    dashboard = f"https://dashboard.stripe.com/{quote(state['account'], safe='')}/test"
    records = [
        ("Metered customer", state.get("metered_customer"), "customers"),
        ("Direct-invoice customer", state.get("invoice_fallback_customer"), "customers"),
        ("Billing meter", state.get("meter"), "meters"),
        ("Subscription", state.get("subscription"), "subscriptions"),
        ("Invoice", state.get("invoice_id"), "invoices"),
    ]
    if not state.get("invoice_id") and state.get("metered_draft"):
        records.append(("Held renewal draft", state["metered_draft"], "invoices"))
    for payment in state.get("payment_records", []):
        records.append(("Invoice payment", payment["invoice_payment_id"], None))
        records.append(("PaymentIntent", payment.get("payment_intent_id"), "payments"))
    for label, identifier, path in records:
        if identifier:
            target = f"[{identifier}]({dashboard}/{path}/{quote(identifier, safe='')})" if path else f"`{identifier}`"
            st.markdown(f"**{label}** · {target}")


def live_payment_demo(store):
    st.title("Live Payment Demo")
    st.caption("Simulated GPU usage · real Stripe sandbox API and hosted test-card payment")
    passport_id = st.query_params.get("payment_demo", "")
    report = store.read_passport(passport_id) if passport_id else None
    if not report or report.get("scenario") != "live_payment_demo":
        report = None

    with st.expander("New demonstration run", expanded=not report):
        with st.form("new-payment-demo"):
            duplicate = st.checkbox("Inject duplicate billing", value=True)
            missing = st.checkbox("Inject missing usage", value=True)
            st.write("3 simulated GPU-hours at $4.00 USD per GPU-hour · $12.00 after reconciliation")
            launch = st.form_submit_button("Launch Fresh Demo Run", type="primary")
        if launch:
            report = start_payment_demo(store, duplicate=duplicate, missing=missing)
            st.query_params["payment_demo"] = report["passport_id"]
            st.rerun()
    if not report:
        if passport_id:
            st.warning("This demonstration run was not found in the local database.")
        return

    passport_id = report["passport_id"]
    st.caption(f"Run `{report['run_id']}` · $4.00 USD per simulated GPU-hour")
    state = store.billing(passport_id)
    secret = setting("STRIPE_SECRET_KEY")
    configured = sandbox_key(secret)
    actions = st.columns(2)
    sync = actions[0].button("Sync Approved Usage", type="primary",
                             disabled=not configured or state.get("mode") == FALLBACK)
    refresh = actions[1].button("Refresh Payment Status", disabled=not configured or not state.get("invoice_id"))
    fallback = False
    if not state.get("invoice_id"):
        with st.expander("Direct-invoice fallback"):
            st.write("Use if the metered lifecycle is blocked. This opens a standalone sandbox invoice for the verified usage.")
            fallback = st.button("Create Direct Sandbox Invoice", disabled=not configured)
    if not configured:
        st.info("Set STRIPE_SECRET_KEY to the local sandbox key to connect Stripe.")

    error = None
    if sync or refresh or fallback:
        try:
            with st.spinner("Checking Stripe sandbox…"):
                billing = Billing(store, StripeAPI(secret), demo_passport=passport_id)
                mode = FALLBACK if fallback else METERED
                if refresh:
                    billing.refresh()
                else:
                    deadline = time.monotonic() + 24
                    state = billing.sync(mode)
                    while (mode == METERED and not state.get("invoice_id")
                           and time.monotonic() < deadline):
                        time.sleep(3)
                        state = billing.sync(mode)
            st.rerun()
        except (BillingError, RuntimeError, ImportError) as exc:
            error = str(exc)
            state = store.billing(passport_id)
    if error := error or state.get("last_error"):
        st.error(error)
    elif state.get("stage") in {"awaiting_meter", "meter_verified", "awaiting_renewal"}:
        st.info("Stripe is processing the meter or renewal. Click Sync Approved Usage again to continue this run.")
    if state.get("mode") == FALLBACK:
        st.warning("Direct-invoice fallback · standalone verified usage invoice")

    st.subheader("Progress")
    progress(report, state)
    evidence = st.columns(4)
    evidence[0].metric("Approved GPU-hours", report["accepted_hours"])
    evidence[1].metric("Rejected GPU-hours", report["rejected_hours"])
    evidence[2].metric("Recovered GPU-hours", report["recovered_hours"])
    evidence[3].metric("Stripe aggregate", state.get("aggregated_hours", "Pending"))
    if source := state.get("aggregation_source"):
        st.caption("Aggregate verified before renewal · " +
                   ("Stripe meter event summaries" if source == "meter_summary" else "Stripe subscription preview"))
    with st.expander("Signed evidence and reconciliation decisions"):
        st.dataframe([
            {"Source": entry["evidence"]["payload"]["source"],
             "Workload": entry["evidence"]["payload"]["workload_id"].rsplit("-", 1)[-1],
             "GPU-hours": entry["evidence"]["payload"]["hours"],
             "Decision": entry["result"], "Reason": entry["reason"], "Meter eligible": entry["stripe_eligible"]}
            for entry in report["decisions"]
        ], hide_index=True, width="stretch")

    if state.get("invoice_id"):
        st.subheader("Stripe sandbox payment")
        invoice = st.columns(4)
        currency = state.get("currency", "usd").upper()
        invoice[0].metric("Invoice status", state.get("invoice_status", "Pending"))
        for column, label, key in ((invoice[1], "Amount due", "amount_due_cents"),
                                   (invoice[2], "Amount paid", "amount_paid_cents")):
            amount = state.get(key)
            column.metric(label, f"{amount / 100:,.2f} {currency}" if amount is not None else "Pending")
        invoice[3].metric("Payment status", state.get("payment_status", "Refresh to verify"))
        st.caption(f"Last verified directly with Stripe · {state.get('verified_at', 'Pending')}")
        if url := state.get("hosted_invoice_url"):
            label = "Open Paid Stripe Invoice" if state.get("payment_verified") else "Open Stripe Hosted Invoice"
            st.link_button(label, url, type="primary")
            with st.expander("Hosted invoice URL"):
                st.code(url, language=None)
        if state.get("invoice_status") == "open":
            st.caption("Stripe test card 4242 4242 4242 4242 · future expiry · any three-digit CVC")

    if state.get("account"):
        with st.expander("Stripe Dashboard records", expanded=bool(state.get("invoice_id"))):
            dashboard_records(state)
    st.subheader("Webhook delivery")
    events = store.webhooks(state.get("invoice_id"))
    st.caption("Payment status comes from Stripe API polling when you click Refresh Payment Status.")
    if events:
        st.success("Signed Stripe sandbox deliveries verified")
        st.dataframe(events, hide_index=True, width="stretch")
    else:
        st.caption("No signed Stripe deliveries recorded for this invoice yet.")

    st.subheader("Audit Passport")
    if not state.get("payment_verified"):
        st.caption("Pre-payment snapshot. Refresh after paying to include the verified payment and signed deliveries.")
    st.code(passport_id, language=None)
    st.download_button("Download Audit Passport", json.dumps(audit_receipt(store, passport_id), indent=2),
                       file_name=f"computepassport-{report['run_id']}.json", mime="application/json")
