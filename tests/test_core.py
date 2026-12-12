from dataclasses import replace

import pytest

from compute_passport import authentic, demo_ledgers, demo_report, load_contract, reconcile, sign
from store import Store


def test_contract_validates_schema():
    contract = load_contract()
    with pytest.raises(ValueError):
        replace(contract, rate_cents=True)
    with pytest.raises(ValueError):
        replace(contract, period="2026-13")


def test_signed_telemetry_and_tamper():
    provider, _, _, public = demo_ledgers(load_contract())
    event = provider[0]
    assert authentic(event, public)
    assert not authentic(replace(event, payload=replace(event.payload, hours=1)), public)
    assert not authentic(replace(event, signature="$$$$"), public)
    assert not authentic(event, {})


def test_exact_reconciliation():
    report = demo_report(load_contract())
    expected = {
        "original_hours": 10_000, "rejected_hours": 400, "recovered_hours": 800, "accepted_hours": 10_400,
        "original_cents": 3_000_000, "gross_cents": 3_120_000, "sla_credit_cents": 60_000,
        "payable_cents": 3_060_000, "buyer_protected_cents": 180_000, "recovered_cents": 240_000,
    }
    assert {key: report[key] for key in expected} == expected
    assert report["passport_id"] == demo_report(load_contract())["passport_id"]
    eligible = [item for item in report["decisions"] if item["stripe_eligible"]]
    assert [item["evidence_hash"] for item in eligible] == report["approved_evidence_hashes"]
    assert all(item["corroborating_hashes"] for item in eligible)


@pytest.mark.parametrize(("attack", "reason", "impact"), [
    ("Duplicate workload", "Duplicate workload", -120_000),
    ("Tampered signature", "Invalid signature", -150_000),
    ("Unauthorized region", "Region is outside", -120_000),
    ("Replay", "Replayed telemetry", -120_000),
    ("Missing evidence", "Missing or mismatched", -120_000),
])
def test_injected_event_rejected(attack, reason, impact):
    baseline = demo_report(load_contract())
    report = demo_report(load_contract(), attack)
    injected = [item for item in report["decisions"] if item["evidence"]["payload"]["source"] == "provider"][-1]
    assert reason in injected["reason"]
    assert injected["result"] == "rejected"
    assert injected["impact_cents"] == impact
    assert not injected["stripe_eligible"]
    assert report["payable_cents"] == baseline["payable_cents"]
    assert report["approved_evidence_hashes"] == baseline["approved_evidence_hashes"]


def test_recovery_requires_both_ledgers():
    contract = load_contract()
    provider, buyer, operations, public = demo_ledgers(contract)
    buyer = [item for item in buyer if item.payload.workload_id != "evaluation"]
    report = reconcile(contract, provider, buyer, operations, public)
    assert report["recovered_hours"] == 0
    assert report["accepted_hours"] == 9_600


def test_dedicated_requirement():
    from compute_passport import demo_keys

    contract = load_contract()
    provider, buyer, operations, public = demo_ledgers(contract)
    provider[0] = sign(replace(provider[0].payload, dedicated=False), demo_keys()["provider"])
    report = reconcile(contract, provider, buyer, operations, public)
    assert any(item["reason"] == "Dedicated infrastructure is required" for item in report["decisions"])
    assert report["accepted_hours"] == 3_200


def test_audit_is_persistent(tmp_path):
    path = tmp_path / "audit.sqlite3"
    baseline = demo_report(load_contract())
    injected = demo_report(load_contract(), "Replay")
    store = Store(path)
    store.save_passport(baseline)
    store.save_passport(injected, "Replay")
    reopened = Store(path)
    assert reopened.read_passport(baseline["passport_id"])["payable_cents"] == 3_060_000
    assert reopened.attacks()[0]["passport_id"] == injected["passport_id"]
