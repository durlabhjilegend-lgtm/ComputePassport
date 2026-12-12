from unittest.mock import Mock

import pytest

from billing import FALLBACK, METERED, Billing, BillingError, audit_receipt, request_key
from store import Store
from webhook import handle_event
from workload import execute, live_report


def test_measured_run_approves_one_signed_claim(tmp_path):
    store = Store(tmp_path / "run.sqlite3")
    instance = store.start_compute_instance()
    run_id = execute(store, instance)
    report = live_report(store, run_id)
    measurement = report["measurement"]
    assert measurement["result"] == "succeeded"
    assert measurement["elapsed_ns"] > 0
    assert len(measurement["result_digest"]) == 64
    assert len(set(report["registered_keys"].values())) == 2
    assert [decision["result"] for decision in report["decisions"]] == ["evidence", "accepted", "rejected"]
    assert report["decisions"][1]["corroborating_hashes"] == (report["decisions"][0]["evidence_hash"],)
    assert report["decisions"][2]["reason"] == "Replayed provider claim"
    assert len(report["approved_evidence_hashes"]) == 1
    assert report["payable_cents"] == report["accepted_quantity"] * 250
    store.terminate_compute_instance(instance)
    assert live_report(store, run_id) == report
    with pytest.raises(ValueError, match="running logical instance"):
        execute(store, instance)


def test_execution_failure_and_signature_tampering_cannot_bill(tmp_path, monkeypatch):
    store = Store(tmp_path / "failed.sqlite3")
    instance = store.start_compute_instance()

    def fail():
        raise RuntimeError("representative failure")

    failed = execute(store, instance, work=fail)
    api = Mock()
    billing = Billing(store, api, run_id=failed)
    assert billing.report["execution_error"] == "RuntimeError"
    assert billing.report["payable_cents"] == 0
    with pytest.raises(BillingError, match="approved compute-seconds"):
        billing.sync(FALLBACK)
    assert not api.mock_calls

    run_id = execute(store, instance, work=lambda: b"bounded test")
    run = store.compute_run(run_id)
    run["records"][0]["payload"]["elapsed_ns"] += 1
    monkeypatch.setattr(store, "compute_run", lambda _: run)
    report = live_report(store, run_id)
    assert report["decisions"][0]["reason"] == "Invalid signature or unregistered source"
    assert report["decisions"][1]["reason"] == "Missing matching signed observer receipt"
    assert report["approved_evidence_hashes"] == []


def test_local_invoice_uses_persisted_quantity_and_isolated_retry(tmp_path):
    store = Store(tmp_path / "billing.sqlite3")
    instance = store.start_compute_instance()
    run_id = execute(store, instance, work=lambda: b"test")
    api = Mock()
    local = Billing(store, api, run_id=run_id)
    enterprise = Billing(store, api)
    rehearsal = Billing(store, api, scenario="rehearsal")
    assert len({local.passport, enterprise.passport, rehearsal.passport}) == 3
    assert (rehearsal.quantity, rehearsal.report["payable_cents"]) == (10400, 2_436_000)
    with pytest.raises(BillingError, match="standalone invoice"):
        local.sync(METERED)
    assert not api.mock_calls

    invoice = {"id": "in_cpu", "customer": "cus_cpu", "status": "draft", "currency": "usd",
               "total": local.report["payable_cents"], "amount_due": local.report["payable_cents"],
               "amount_paid": 0, "amount_remaining": local.report["payable_cents"],
               "metadata": local._metadata(FALLBACK), "livemode": False, "object": "invoice"}
    opened = {**invoice, "status": "open"}
    line_items = {"data": [{"amount": local.report["gross_cents"], "quantity_decimal": str(local.quantity),
                            "pricing": {"unit_amount_decimal": "250"}}], "has_more": False}
    api.request.side_effect = [
        {"id": "acct_test"}, {"id": "cus_cpu"}, {"id": "cus_cpu"}, {"id": "in_cpu"}, invoice,
        {"id": "ii_cpu"}, invoice, line_items, opened, line_items,
        opened, {"data": [], "has_more": False}, line_items,
    ]
    assert local.sync(FALLBACK)["invoice_status"] == "open"
    call = next(call for call in api.request.call_args_list if call.args == ("post", "/v1/invoiceitems"))
    assert (call.kwargs["quantity"], call.kwargs["unit_amount_decimal"]) == (local.quantity, "250")
    assert call.kwargs["key"] == request_key("acct_test", local.passport, "invoice_fallback_usage_item")
    assert not store.billing(enterprise.passport)
    assert not store.billing(rehearsal.passport)
    assert store.billing(local.passport)["unit"] == "compute-second"
    assert audit_receipt(store, local.passport)["measurement"]["run_id"] == run_id

    api.reset_mock()
    api.request.side_effect = [{"id": "acct_test"}, opened, {"data": [], "has_more": False}, line_items]
    assert Billing(store, api, run_id=run_id).sync(FALLBACK)["invoice_id"] == "in_cpu"
    assert all(call.args[0] == "get" for call in api.request.call_args_list)

    api.request.side_effect = [{"id": "acct_test"},
                               {**opened, "metadata": {**invoice["metadata"], "unit": "GPU-hour"}}]
    with pytest.raises(BillingError, match="compute unit"):
        local.refresh()

    event = {"type": "invoice.finalized", "id": "evt_cpu", "created": 1, "data": {"object": opened}}
    event["data"]["object"] = {**opened, "metadata": {**opened["metadata"], "run_id": "another-run"}}
    assert handle_event(store, None, event) == "ignored"
    event["data"]["object"] = opened
    assert handle_event(store, None, event) == "accepted"
    assert handle_event(store, None, event) == "duplicate"
    receipt = audit_receipt(store, local.passport)
    assert receipt["verified_webhooks"][0]["invoice_id"] == "in_cpu"
    assert not receipt["stripe_sandbox"]["payment_verified"]


def test_metered_fallback_refuses_a_remote_finalized_renewal(tmp_path):
    store = Store(tmp_path / "switch.sqlite3")
    api = Mock()
    billing = Billing(store, api, scenario="rehearsal")
    store.save_billing(billing.passport, {
        "account": "acct_test", "mode": METERED, "subscription": "sub_original", "clock": "clock_original",
        "metered_customer": "cus_original",
    })
    api.request.side_effect = [
        {"id": "acct_test"},
        {"status": "ready", "frozen_time": 1},
        {"status": "active", "pause_collection": {"behavior": "keep_as_draft"}},
        {"data": [{"billing_reason": "subscription_cycle", "status": "open"}], "has_more": False},
    ]
    with pytest.raises(BillingError, match="held draft"):
        billing.sync(FALLBACK)
    assert all(call.args[0] == "get" for call in api.request.call_args_list)
    assert store.billing(billing.passport)["mode"] == METERED
