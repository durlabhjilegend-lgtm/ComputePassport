from billing import Billing
from payment_demo import start_payment_demo
from store import Store


def test_fresh_payment_demo_rebuilds_independent_verified_run(tmp_path):
    store = Store(tmp_path / "passport.sqlite3")
    faulted = start_payment_demo(store, duplicate=True, missing=True)
    clean = start_payment_demo(store, duplicate=False, missing=False)

    assert faulted["run_id"] != clean["run_id"]
    assert faulted["passport_id"] != clean["passport_id"]
    assert faulted["rejected_hours"] == 2
    assert faulted["recovered_hours"] == 1
    assert clean["rejected_hours"] == clean["recovered_hours"] == 0

    for report in (faulted, clean):
        approved = [decision for decision in report["decisions"] if decision["stripe_eligible"]]
        assert {item["evidence_hash"] for item in approved} == set(report["approved_evidence_hashes"])
        assert [item["evidence"]["payload"]["hours"] for item in approved] == [2, 1]
        billing = Billing(store, None, demo_passport=report["passport_id"])
        assert billing.report == report
        assert billing.report["payable_cents"] == 1200
        assert billing.quantity == 3
