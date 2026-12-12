from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from compute_passport import demo_report, enterprise_contract
from integrity_lab import run_challenge
from store import Store


@pytest.mark.parametrize(("name", "stage", "decision", "claimed_delta", "payable_delta"), [
    ("duplicate", "Reconciliation", "rejected", 76_800, 0),
    ("omission", "Reconciliation", "recovered", -76_800, 0),
    ("tamper", "Signature Verification", "rejected", 19_200, -76_800),
    ("region", "Contract Validation", "rejected", 0, -76_800),
    ("corroboration", "Reconciliation", "rejected", 0, -76_800),
    ("replay", "Reconciliation", "rejected", 76_800, 0),
    ("sla", "Reconciliation", "credit", 0, -60_000),
])
def test_usage_challenge_reports_actual_verdict_and_amounts(name, stage, decision, claimed_delta, payable_delta):
    contract = enterprise_contract("rehearsal")
    run = run_challenge(contract, "rehearsal", name, 320)
    assert run.original.payload.hours == 320
    assert run.detected_at == stage
    assert run.decision["result"] == decision
    assert run.report["original_cents"] - run.baseline_cents == claimed_delta
    assert run.report["payable_cents"] - run.baseline_cents == payable_delta
    assert run.decision["stripe_eligible"] == (decision == "recovered")
    if name == "replay":
        assert run.focal == run.original
        assert "Replayed telemetry event ID" in run.decision["reason"]
    if name == "corroboration":
        assert not run.corroborating
    if name == "tamper":
        assert not run.signature_valid and run.focal.signature == run.original.signature


@pytest.mark.parametrize("name", ["timeout", "resubmit", "payment"])
def test_stripe_challenges_use_isolated_billing_state(name, tmp_path, monkeypatch):
    monkeypatch.setenv("CP_DB_PATH", str(tmp_path / "saved.sqlite"))
    contract = enterprise_contract("rehearsal")
    baseline = demo_report(contract)
    store = Store()
    store.save_passport(baseline)
    paid = {"stage": "payment_verified", "payment_verified": True}
    store.save_billing(baseline["passport_id"], paid)

    result = run_challenge(contract, "rehearsal", name, 400)
    assert result.detected_at == "Stripe Eligibility"
    assert result.report == baseline
    assert store.billing(baseline["passport_id"]) == paid
    details = result.stripe_result
    if name == "timeout":
        assert details["same_key_on_retry"]
        assert details["pending_writes_after_first_pass"] == 1
        assert details["pending_writes_after_retry"] == 0
        assert details["unique_meter_events"] == 4
    if name == "resubmit":
        assert details["requests_second_pass"] == 0
        assert details["metered_gpu_hours"] == 10_400
    if name == "payment":
        assert details["invoice_status"] == "open"
        assert details["amount_due_cents"] == baseline["payable_cents"]
        assert details["amount_paid_cents"] == 0
        assert not details["payment_verified"]


def test_lab_form_submits_new_quantity_and_resets_the_selected_challenge(tmp_path, monkeypatch):
    monkeypatch.setenv("CP_DB_PATH", str(tmp_path / "preview.sqlite"))
    monkeypatch.setenv("STRIPE_SECRET_KEY", "disabled")
    app = AppTest.from_file(str(Path(__file__).resolve().parents[1] / "app.py")).run()
    app.radio(key="navigation").set_value("Attack Simulator").run()
    app.selectbox(key="lab-challenge").set_value("omission")
    app.number_input(key="lab-hours").set_value(500)
    app.button[0].click().run()
    assert not app.exception
    assert next(metric.value for metric in app.metric if metric.label == "Revenue recovered") == "$1,200"
    app.button[1].click().run()
    assert not app.exception
    assert app.selectbox(key="lab-challenge").value == "duplicate"
    assert app.number_input(key="lab-hours").value == 400
    assert not app.metric
