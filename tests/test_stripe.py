"""Stripe response doubles are used only in tests."""

import hashlib
import hmac
import json
from unittest.mock import Mock

import pytest
import stripe

from billing import FALLBACK, METERED, Billing, BillingError, StripeAPI, request_key, stripe_error_detail
from store import Store
from webhook import handle_event, verified_event


def test_sandbox_key_guard():
    for unauthorized in ("", "sk_live_example", "rk_live_example", "pk_test_example"):
        with pytest.raises(BillingError, match="sandbox"):
            StripeAPI(unauthorized)


def test_stripe_error_detail_redacts_keys():
    error = RuntimeError("Invalid sk_test_unit and whsec_unit")
    assert stripe_error_detail(error) == "Invalid [redacted] and [redacted]"


def test_sdk_uses_idempotency_and_rejects_live_objects(monkeypatch):
    client = Mock()
    monkeypatch.setattr(stripe, "StripeClient", Mock(return_value=client))
    client.raw_request.return_value.body = '{"id":"cus_unit","livemode":false}'
    api = StripeAPI("sk_test_unit")
    assert api.request("post", "/v1/customers", key="unique", name="Test")["id"] == "cus_unit"
    client.raw_request.assert_called_once_with("post", "/v1/customers", idempotency_key="unique", name="Test")
    client.raw_request.return_value.body = '{"id":"cus_unit","livemode":true}'
    with pytest.raises(BillingError, match="live-mode"):
        api.request("get", "/v1/customers/cus_unit")


def test_idempotency_persists_after_ambiguous_network_failure(tmp_path):
    store = Store(tmp_path / "retry.sqlite3")
    api = Mock()
    api.request.side_effect = [{"id": "acct_unit"}, OSError("response interrupted"),
                               {"id": "acct_unit"}, {"id": "cus_unit"}]
    first = Billing(store, api)
    first._load()
    with pytest.raises(OSError):
        first._resource("customer", "/v1/customers", name="Buyer")
    restarted = Billing(store, api)
    restarted._load()
    assert restarted._resource("customer", "/v1/customers", name="Buyer") == "cus_unit"
    assert restarted._resource("customer", "/v1/customers", name="Buyer") == "cus_unit"
    writes = [call for call in api.request.call_args_list if call.args[0] == "post"]
    assert len(writes) == 2 and writes[0] == writes[1]
    assert writes[0].kwargs["key"] == request_key("acct_unit", first.passport, "customer")


def test_meter_submission_uses_only_approved_usage_and_checkpoints(tmp_path):
    store = Store(tmp_path / "events.sqlite3")
    api = Mock()
    api.request.side_effect = lambda method, path, **kwargs: {"identifier": kwargs["identifier"]}
    billing = Billing(store, api)
    billing.state = {"account": "acct_unit", "cycle_start": 100}
    billing._send_events("cus_unit", "unit_meter")
    billing._send_events("cus_unit", "unit_meter")
    events = api.request.call_args_list
    assert len(events) == 4
    assert [int(call.kwargs["payload"]["value"]) for call in events] == [7200, 2000, 400, 800]
    assert len({call.kwargs["identifier"] for call in events}) == 4


def test_subscription_recovery_checks_for_existing_stripe_resource(tmp_path):
    api = Mock()
    billing = Billing(Store(tmp_path / "subscription.sqlite3"), api)
    billing.state = {"account": "acct_unit", "pending_writes": {"subscription": 10}}
    api.request.side_effect = [{"data": [], "has_more": False}, {"id": "sub_unit"}]
    assert billing._meter_subscription("cus_unit", "price_unit") == "sub_unit"
    assert billing._meter_subscription("cus_unit", "price_unit") == "sub_unit"
    read, write = api.request.call_args_list
    assert read.args == ("get", "/v1/subscriptions")
    assert read.kwargs["customer"] == "cus_unit"
    assert write.kwargs["key"].endswith(":subscription_with_email")
    assert billing.state["pending_writes"] == {}


def make_invoice(billing, status="open", paid=0):
    return {"id": "in_unit", "currency": "usd", "customer": "cus_unit", "total": 3_060_000,
            "amount_due": 3_060_000, "amount_remaining": 3_060_000 - paid, "amount_paid": paid,
            "status": status, "metadata": {"passport_id": billing.passport},
            "hosted_invoice_url": "https://invoice.stripe.com/i/unit"}


def line_items(quantity="10400"):
    return [{"id": "il_usage", "amount": 3_120_000, "quantity_decimal": quantity,
             "pricing": {"price_details": {"price": "price_unit"}},
             "parent": {"type": "subscription_item_details"}},
            {"id": "il_credit", "amount": -60_000, "quantity": 1}]


def test_finalization_stops_on_mismatched_meter_quantity(tmp_path):
    api = Mock()
    billing = Billing(Store(tmp_path / "meter.sqlite3"), api)
    billing.state = {"account": "acct_unit", "metered_customer": "cus_unit", "price": "price_unit"}
    api.request.side_effect = [make_invoice(billing, "draft"), {"data": line_items("10000"), "has_more": False}]
    with pytest.raises(BillingError, match="GPU-hour quantity"):
        billing._finalize("in_unit", METERED)
    assert all(call.args[0] == "get" for call in api.request.call_args_list)


def test_meter_pauses_for_aggregation(tmp_path):
    api = Mock()
    billing = Billing(Store(tmp_path / "meter.sqlite3"), api)
    billing.state = {"account": "acct_unit", "cycle_start": 60, "cycle_end": 3600, "price": "price_unit"}
    billing._meter_resources = Mock(return_value=("cus_unit", "clock_unit", "sub_unit", "mtr_unit", "name"))
    billing._send_events = Mock()
    api.request.side_effect = [{"data": [{"aggregated_value": 9600}], "has_more": False},
                               {"status": "ready", "frozen_time": 240},
                               {"customer": "cus_unit", "currency": "usd",
                                "lines": {"data": [], "has_more": False}}]
    assert billing._metered()["stage"] == "awaiting_meter"
    assert "clock_advanced" not in billing.state
    assert api.request.call_count == 3


def test_meter_wait_advances_past_event_without_crossing_renewal(tmp_path):
    api = Mock()
    billing = Billing(Store(tmp_path / "clock.sqlite3"), api)
    billing.state = {"account": "acct_unit", "cycle_start": 60, "cycle_end": 3600}
    billing._meter_resources = Mock(return_value=("cus_unit", "clock_unit", "sub_unit", "mtr_unit", "name"))
    billing._send_events = Mock()
    api.request.side_effect = [{"data": [], "has_more": False}, {"status": "ready", "frozen_time": 60},
                               {"status": "advancing"}]
    assert billing._metered()["stage"] == "awaiting_meter"
    assert api.request.call_args.kwargs["frozen_time"] == 240
    assert "clock_advanced" not in billing.state


def test_meter_preview_reads_verified_subscription_price(tmp_path):
    api = Mock()
    billing = Billing(Store(tmp_path / "preview.sqlite3"), api)
    billing.state = {"price": "price_unit"}
    api.request.return_value = {"customer": "cus_unit", "currency": "usd",
                                "lines": {"data": line_items(), "has_more": False}}
    assert billing._meter_preview_quantity("cus_unit", "sub_unit") == 10400


def test_metered_renewal_verifies_summary_and_draft_before_finalizing(tmp_path):
    api = Mock()
    billing = Billing(Store(tmp_path / "renewal.sqlite3"), api)
    billing.state = {"account": "acct_unit", "metered_customer": "cus_unit", "price": "price_unit",
                     "cycle_start": 60, "cycle_end": 3600}
    billing._meter_resources = Mock(return_value=("cus_unit", "clock_unit", "sub_unit", "mtr_unit", "name"))
    billing._send_events = Mock()
    draft = {**make_invoice(billing, "draft"), "billing_reason": "subscription_cycle", "auto_advance": False}
    opened = make_invoice(billing)
    rows = {"data": line_items(), "has_more": False}
    api.request.side_effect = [
        {"data": [{"aggregated_value": 10400}], "has_more": False},
        {"status": "ready", "frozen_time": 60}, {"status": "advancing"}, {"status": "ready"},
        {"data": [draft], "has_more": False}, draft, draft, {"id": "ii_sla"}, draft, rows, opened,
        rows, opened, {"data": [], "has_more": False}, rows,
    ]
    state = billing._metered()
    assert state["aggregated_hours"] == 10400
    assert state["mode"] == METERED
    assert state["invoice_status"] == "open"
    assert state["amount_due_cents"] == 3_060_000
    paths = [call.args[1] for call in api.request.call_args_list]
    assert paths.index("/v1/billing/meters/mtr_unit/event_summaries") < paths.index("/v1/test_helpers/test_clocks/clock_unit/advance")
    assert paths.index("/v1/invoices/in_unit/lines") < paths.index("/v1/invoices/in_unit/finalize")


def test_fallback_draft_pay_and_refresh(tmp_path):
    api = Mock()
    billing = Billing(Store(tmp_path / "fallback.sqlite3"), api)
    draft = make_invoice(billing, "draft")
    opened = make_invoice(billing)
    rows = {"data": line_items(), "has_more": False}
    api.request.side_effect = [
        {"id": "acct_unit"}, {"id": "cus_unit"}, {"id": "cus_unit"}, {"id": "in_unit"}, draft,
        {"id": "ii_usage"}, {"id": "ii_sla"}, draft, rows, opened, rows,
        opened, {"data": [], "has_more": False}, rows,
    ]
    state = billing.sync(FALLBACK)
    assert state["invoice_status"] == "open"
    assert state["hosted_invoice_url"].startswith("https://invoice.stripe.com/")
    assert not state["payment_verified"]
    paths = [call.args[1] for call in api.request.call_args_list]
    email_update = next(call for call in api.request.call_args_list if call.args[1] == "/v1/customers/cus_unit")
    assert email_update.kwargs["email"] == "rheinwerk-billing@example.com"
    assert paths.index("/v1/invoices/in_unit/lines") < paths.index("/v1/invoices/in_unit/finalize")
    assert not any("meter" in path for path in paths)

    paid = make_invoice(billing, "paid", 3_060_000)
    api.request.side_effect = [{"id": "acct_unit"}, paid, {"data": [], "has_more": False}, rows]
    assert not billing.refresh()["payment_verified"]
    invoice_payment = {"id": "inpay_unit", "object": "invoice_payment", "status": "paid",
                       "payment": {"type": "payment_intent", "payment_intent": "pi_unit"},
                       "amount_paid": 3_060_000}
    api.request.side_effect = [{"id": "acct_unit"}, paid, {"data": [invoice_payment], "has_more": False}, rows]
    assert billing.refresh()["payment_verified"]


def test_webhook_signature_and_replay_protection(tmp_path):
    secret = "whsec_unit"
    now = 1_000_000
    store = Store(tmp_path / "webhooks.sqlite3")
    billing = Billing(store, Mock())
    invoice = {**make_invoice(billing), "object": "invoice", "livemode": False}
    store.save_billing(billing.passport, {"invoice_id": invoice["id"]})
    raw = json.dumps({"livemode": False, "id": "evt_unit", "type": "invoice.paid",
                      "created": now, "data": {"object": invoice}}).encode()
    signature = hmac.new(secret.encode(), str(now).encode() + b"." + raw, hashlib.sha256).hexdigest()
    header = f"t={now},v1=bad,v1={signature}"
    event = verified_event(raw, header, secret, now=now)
    assert handle_event(store, billing.passport, event) == "accepted"
    assert handle_event(store, billing.passport, event) == "duplicate"
    assert len(store.webhooks(invoice["id"])) == 1
    assert "payment_verified" not in store.billing(billing.passport)
    with pytest.raises(ValueError, match="signature"):
        verified_event(raw + b" ", header, secret, now=now)
    with pytest.raises(ValueError, match="tolerance"):
        verified_event(raw, header, secret, now=now + 301)
