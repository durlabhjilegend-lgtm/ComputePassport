"""Real Stripe sandbox operations for the immutable demo passport."""

import argparse
import json
import re
import time
from datetime import datetime, timezone
from decimal import Decimal
from urllib.parse import urlsplit

from compute_passport import demo_report, enterprise_contract
from payment_demo import payment_demo_report
from settings import setting
from store import Store
from workload import live_report

API_VERSION = "2026-11-18.endive"
METERED = "metered"
FALLBACK = "invoice_fallback"


class BillingError(RuntimeError):
    pass


def request_key(account, passport_id, action):
    return f"computepassport:{account}:{passport_id}:{action}"


def sandbox_key(value):
    return bool(re.fullmatch(r"(sk|rk)_test_[A-Za-z0-9]+", value))


def sandbox_object(obj):
    if obj.get("livemode") is True:
        raise BillingError("Stripe returned a live-mode object. Billing stopped.")
    return obj


def stripe_error_detail(exc):
    message = str(exc).replace("\r", " ").replace("\n", " ")
    message = re.sub(r"(?:[srp]k_(?:test|live)_|whsec_|(?:pi|seti)_[A-Za-z0-9]+_secret_)[^\s\"']+",
                     "[redacted]", message)
    return message[:400]


class StripeAPI:
    def __init__(self, secret):
        if not sandbox_key(secret):
            raise BillingError("Set STRIPE_SECRET_KEY locally to a Stripe sandbox test key.")
        import stripe

        self.client = stripe.StripeClient(secret, stripe_version=API_VERSION, max_network_retries=2,
                                          http_client=stripe.RequestsClient(timeout=(5, 15)))

    def request(self, method, path, *, key=None, **params):
        import stripe

        options = {"idempotency_key": key} if key else {}
        try:
            response = self.client.raw_request(method, path, **options, **params)
        except stripe.StripeError as exc:
            code = getattr(exc, "code", None)
            if not isinstance(code, str) or not re.fullmatch(r"[a-z0-9_]+", code):
                code = type(exc).__name__
            parameter = getattr(exc, "param", None)
            if not isinstance(parameter, str) or not re.fullmatch(r"[a-z0-9_\[\]]+", parameter):
                parameter = "see Stripe Workbench"
            detail = stripe_error_detail(exc)
            raise BillingError(f"Stripe rejected {method.upper()} {path} ({code}, {parameter}). {detail}") from None
        return sandbox_object(json.loads(response.body))


class Billing:
    def __init__(self, store, api, *, scenario="enterprise", run_id=None, demo_passport=None):
        self.store = store
        self.api = api
        if sum((bool(run_id), bool(demo_passport), scenario != "enterprise")) > 1:
            raise ValueError("Select one billing scenario.")
        # Rebuild the billable report from trusted inputs on every entry point and retry.
        self.demo_run_id = None
        if demo_passport:
            saved = store.read_passport(demo_passport)
            if not saved or saved.get("scenario") != "live_payment_demo":
                raise BillingError("Live Payment Demo run not found.")
            self.demo_run_id = saved["run_id"]
            self.report = payment_demo_report(self.demo_run_id, **saved["injected_failures"])
            if self.report["passport_id"] != demo_passport:
                raise BillingError("Live Payment Demo evidence does not match the saved passport.")
        else:
            self.report = live_report(store, run_id) if run_id else demo_report(enterprise_contract(scenario))
        self.passport = self.report["passport_id"]
        self.contract = self.report["contract"]
        self.currency = self.contract["currency"].lower()
        self.quantity = self.report["accepted_quantity"] if run_id else self.report["accepted_hours"]
        self.unit = self.report["unit"] if run_id else "GPU-hour"
        self.run_id = run_id
        store.save_passport(self.report)

    def _load(self):
        self.state = self.store.billing(self.passport)
        account = self.api.request("get", "/v1/account")["id"]
        if self.state and self.state["account"] != account:
            raise BillingError("This passport is already bound to a different Stripe sandbox.")
        if not self.state:
            self._save(account=account, stage="ready")

    def _save(self, **changes):
        self.state.update(changes)
        self.store.save_billing(self.passport, self.state)

    def _post(self, action, path, **params):
        pending = dict(self.state.get("pending_writes", {}))
        now = int(time.time())
        started = pending.setdefault(action, now)
        if now - started >= 23 * 3600:
            raise BillingError("An unconfirmed Stripe write is past the safe retry window. Reconcile it in Stripe.")
        self._save(pending_writes=pending)
        key = request_key(self.state["account"], self.passport, action)
        return self.api.request("post", path, key=key, **params)

    def _complete(self, action, **changes):
        pending = dict(self.state.get("pending_writes", {}))
        pending.pop(action, None)
        self._save(pending_writes=pending, **changes)

    def _resource(self, storage_key, path, **params):
        if storage_key not in self.state:
            item = self._post(storage_key, path, **params)
            self._complete(storage_key, **{storage_key: item["id"]})
        return self.state[storage_key]

    def _list(self, path, **params):
        while True:
            page = self.api.request("get", path, limit=100, **params)
            for item in page["data"]:
                yield sandbox_object(item)
            if not page["has_more"]:
                return
            params["starting_after"] = page["data"][-1]["id"]

    def _invoice(self, invoice_id):
        return self.api.request("get", f"/v1/invoices/{invoice_id}")

    def _customer(self, mode, **params):
        customer = self._resource(f"{mode}_customer", "/v1/customers", name=self.contract["buyer"],
                                  address={"line1": "Unter den Linden 1", "city": "Berlin",
                                           "postal_code": "10117", "country": self.contract["buyer_country"]},
                                  metadata=self._metadata(mode), **params)
        # send_invoice requires an email. Update existing checkpoints without replaying customer creation.
        action = f"{mode}_invoice_email"
        if not self.state.get(action):
            email = "compute-demo@example.com" if self.demo_run_id else "rheinwerk-billing@example.com"
            self._post(action, f"/v1/customers/{customer}", email=email)
            self._complete(action, **{action: True})
        return customer

    def _metadata(self, mode):
        metadata = {"passport_id": self.passport, "billing_mode": mode}
        if run_id := self.run_id or self.demo_run_id:
            metadata.update(run_id=run_id, unit=self.unit)
        return metadata

    def _validate_invoice(self, invoice, mode, expected_credit=0):
        if invoice["currency"] != self.currency or invoice["customer"] != self.state[f"{mode}_customer"]:
            raise BillingError("Stripe invoice currency or customer does not match the passport.")
        if invoice["total"] != self.report["payable_cents"]:
            raise BillingError("Stripe invoice total differs from the passport. Finalization stopped.")
        due = self.report["payable_cents"] - expected_credit
        if invoice["amount_due"] != due or invoice.get("starting_balance", 0) != 0:
            raise BillingError("Stripe amount due or customer balance differs from the passport.")
        lines = list(self._list(f"/v1/invoices/{invoice['id']}/lines"))
        charges = [line for line in lines if line["amount"] > 0]
        if len(charges) != 1:
            raise BillingError("Expected exactly one verified usage charge.")
        charge = charges[0]
        quantity = charge.get("quantity_decimal") or charge.get("quantity")
        pricing = charge.get("pricing") or {}
        if (charge["amount"] != self.report["gross_cents"]
                or quantity is None or Decimal(str(quantity)) != self.quantity):
            raise BillingError(f"Stripe usage line amount or {self.unit} quantity differs from the passport.")
        if pricing.get("unit_amount_decimal") is not None:
            if Decimal(str(pricing["unit_amount_decimal"])) != self.contract["rate_cents"]:
                raise BillingError("Stripe usage line unit price differs from the passport.")
        if mode == METERED:
            price_id = (pricing.get("price_details") or {}).get("price")
            if price_id != self.state["price"] or (charge.get("parent") or {}).get("type") != "subscription_item_details":
                raise BillingError("Stripe usage line does not come from the metered subscription price.")
        credits = [line["amount"] for line in lines if line["amount"] < 0]
        if credits != ([-self.report["sla_credit_cents"]] if self.report["sla_credit_cents"] else []):
            raise BillingError("Stripe invoice SLA credit differs from the passport.")
        return invoice

    def _check_binding(self, invoice, mode):
        metadata = invoice.get("metadata") or {}
        if metadata.get("passport_id") != self.passport:
            raise BillingError("Stripe invoice is missing its passport binding.")
        if metadata.get("billing_mode", mode) != mode:
            raise BillingError("Stripe invoice billing mode differs from the passport.")
        if (self.run_id or self.demo_run_id) and any(
                metadata.get(key) != value for key, value in self._metadata(mode).items()):
            raise BillingError("Stripe invoice run ID or compute unit differs from the passport.")

    def _finalize(self, invoice_id, mode):
        action = f"{mode}_finalize"
        invoice = self._invoice(invoice_id)
        self._check_binding(invoice, mode)
        if invoice["status"] == "draft":
            self._validate_invoice(invoice, mode)
            self._save(draft_verified_at=datetime.now(timezone.utc).isoformat(),
                       draft_total_cents=invoice["total"], unit=self.unit)
            invoice = self._post(action, f"/v1/invoices/{invoice_id}/finalize", auto_advance=False)
        if invoice["status"] not in ("open", "paid"):
            raise BillingError("Stripe has not opened the validated invoice.")
        self._check_binding(invoice, mode)
        self._validate_invoice(invoice, mode)
        self._complete(action, invoice_id=invoice_id, mode=mode, stage="invoice_open")
        return self._refresh()

    def _credit_line(self, mode, customer, invoice_id):
        credit = self.report["sla_credit_cents"]
        if not credit:
            return
        self._resource(f"{mode}_sla_item", "/v1/invoiceitems", customer=customer, invoice=invoice_id,
                       currency=self.currency, amount=-credit, discountable=False,
                       description="Contractual SLA credit")

    def _fallback(self):
        mode = FALLBACK
        customer = self._customer(mode)
        usage_description = "Verified local CPU compute-seconds" if self.run_id else "Verified dedicated GPU-hours"
        if self.demo_run_id:
            usage_description = "Verified simulated GPU-hours"
        invoice_id = self._resource("invoice_fallback_draft", "/v1/invoices", customer=customer,
                                    currency=self.currency, collection_method="send_invoice", days_until_due=30,
                                    auto_advance=False, pending_invoice_items_behavior="exclude",
                                    payment_settings={"payment_method_types": ["card"]},
                                    description=f"{usage_description} · standalone sandbox invoice",
                                    metadata=self._metadata(mode))
        invoice = self._invoice(invoice_id)
        if invoice["status"] == "draft":
            self._resource("invoice_fallback_usage_item", "/v1/invoiceitems", customer=customer, invoice=invoice_id,
                           currency=self.currency, unit_amount_decimal=str(self.contract["rate_cents"]),
                           quantity=self.quantity, discountable=False,
                           description=usage_description)
            self._credit_line(mode, customer, invoice_id)
        return self._finalize(invoice_id, mode)

    def _meter_subscription(self, customer, price):
        if "subscription" in self.state:
            return self.state["subscription"]
        existing = [item for item in self._list("/v1/subscriptions", customer=customer, status="all")
                    if item.get("metadata", {}).get("passport_id") == self.passport]
        if len(existing) > 1:
            raise BillingError("More than one Stripe subscription matches this passport.")
        if existing:
            item = existing[0]
            if (item["status"] not in ("active", "trialing") or item["collection_method"] != "send_invoice"
                    or [entry["price"]["id"] for entry in item["items"]["data"]] != [price]):
                raise BillingError("Existing Stripe subscription does not match the passport.")
        else:
            item = self._post("subscription_with_email", "/v1/subscriptions", customer=customer,
                              items=[{"price": price}], collection_method="send_invoice", days_until_due=30,
                              payment_settings={"payment_method_types": ["card"]},
                              metadata=self._metadata(METERED) if self.demo_run_id else {"passport_id": self.passport})
        self._complete("subscription_with_email", subscription=item["id"])
        if "subscription" in self.state.get("pending_writes", {}):
            self._complete("subscription")
        return item["id"]

    def _meter_resources(self):
        if "clock_start" not in self.state:
            # One-hour-old start gives the sandbox event a historical timestamp inside the simulated cycle.
            self._save(clock_start=int(time.time()) // 3600 * 3600 - 3600)
        clock = self._resource("clock", "/v1/test_helpers/test_clocks", frozen_time=self.state["clock_start"],
                               name=f"ComputePassport {self.passport[:10]}")
        customer = self._customer(METERED, test_clock=clock)
        product = self._resource("product", "/v1/products", name="ComputePassport verified GPU-hour")
        name = f"cp_gpu_hours_{self.passport[:20]}"
        if "meter" not in self.state:
            existing = next((item for item in self._list("/v1/billing/meters", status="active")
                             if item["event_name"] == name), None)
            if existing:
                if (existing["default_aggregation"]["formula"] != "sum"
                        or existing["customer_mapping"]["event_payload_key"] != "stripe_customer_id"
                        or existing["value_settings"]["event_payload_key"] != "value"
                        or existing.get("event_time_window") is not None):
                    raise BillingError("Existing Stripe meter configuration is incompatible.")
                self._complete("meter", meter=existing["id"])
        meter = self._resource("meter", "/v1/billing/meters", event_name=name,
                               display_name="Verified GPU-hours", default_aggregation={"formula": "sum"})
        price = self._resource("price", "/v1/prices", currency=self.currency,
                               unit_amount=self.contract["rate_cents"], product=product,
                               recurring={"interval": "day", "usage_type": "metered", "meter": meter})
        sub = self._meter_subscription(customer, price)
        if "cycle_end" not in self.state:
            subscription = self.api.request("get", f"/v1/subscriptions/{sub}")
            item, = subscription["items"]["data"]
            self._save(subscription_item=item["id"], cycle_start=item["current_period_start"],
                       cycle_end=item["current_period_end"])
        if "draft_hold" not in self.state:
            self._post("draft_hold", f"/v1/subscriptions/{sub}", pause_collection={"behavior": "keep_as_draft"})
            self._complete("draft_hold", draft_hold=True)
        return customer, clock, sub, meter, name

    def _meter_event_time(self):
        return self.state["cycle_start"] + 60

    def _send_events(self, customer, name):
        submitted = dict(self.state.get("meter_events", {}))
        approved = self.report["approved_evidence_hashes"]
        events = [decision for decision in self.report["decisions"]
                  if decision["stripe_eligible"] and decision["evidence_hash"] in approved]
        if sum(item["evidence"]["payload"]["hours"] for item in events) != self.report["accepted_hours"]:
            raise BillingError("The approved evidence quantities do not match the passport.")
        timestamp = self._meter_event_time()
        for item in events:
            evidence = item["evidence_hash"]
            identifier = f"cp_{evidence[:40]}"
            if identifier in submitted:
                continue
            hours = item["evidence"]["payload"]["hours"]
            action = f"event_{identifier}"
            event = self._post(action, "/v1/billing/meter_events", event_name=name, identifier=identifier,
                               timestamp=timestamp, payload={"stripe_customer_id": customer, "value": str(hours)})
            if event["identifier"] != identifier:
                raise BillingError("Stripe returned an unexpected meter event identifier.")
            submitted[identifier] = hours
            self._complete(action, meter_events=submitted)

    def _meter_preview_quantity(self, customer, subscription):
        preview = self.api.request("post", "/v1/invoices/create_preview", customer=customer, subscription=subscription)
        lines = preview["lines"]
        if preview["customer"] != customer or preview["currency"] != self.currency or lines["has_more"]:
            return None
        usage = [line for line in lines["data"]
                 if (line.get("pricing") or {}).get("price_details", {}).get("price") == self.state["price"]
                 and (line.get("parent") or {}).get("type") == "subscription_item_details"]
        if len(usage) != 1:
            return None
        line = usage[0]
        quantity = line.get("quantity_decimal") or line.get("quantity")
        if quantity is None:
            return None
        value = Decimal(str(quantity))
        if value != value.to_integral_value() or line["amount"] != value * self.contract["rate_cents"]:
            raise BillingError("Stripe's subscription preview has unexpected metered pricing.")
        return int(value)

    def _metered(self):
        mode = METERED
        customer, clock, subscription, meter, name = self._meter_resources()
        self._send_events(customer, name)
        if "clock_advanced" not in self.state:
            start = self.state["cycle_start"] // 60 * 60
            end = min((self.state["cycle_end"] + 59) // 60 * 60, int(time.time()) // 60 * 60)
            quantity = sum(item["aggregated_value"] for item in self._list(
                f"/v1/billing/meters/{meter}/event_summaries", customer=customer, start_time=start, end_time=end))
            expected = self.report["accepted_hours"]
            source = "meter_summary"
            if quantity > expected:
                raise BillingError("Stripe aggregated more usage than approved. Invoice creation stopped.")
            frozen = self.api.request("get", f"/v1/test_helpers/test_clocks/{clock}")
            if frozen["status"] not in ("ready", "advancing"):
                raise BillingError("Stripe test clock encountered an error.")
            if quantity < expected and frozen["status"] == "ready":
                # Move past the recorded event time while staying within the subscription period.
                # The clock can temporarily hide events recorded just after its frozen time.
                target = self._meter_event_time() + 120
                if frozen["frozen_time"] < target < self.state["cycle_end"]:
                    self._post("clock_include_usage", f"/v1/test_helpers/test_clocks/{clock}/advance", frozen_time=target)
                    self._complete("clock_include_usage", aggregated_hours=quantity, stage="awaiting_meter")
                    return self.state
                if not self.demo_run_id:
                    preview_quantity = self._meter_preview_quantity(customer, subscription)
                    if preview_quantity is not None and preview_quantity > quantity:
                        quantity, source = preview_quantity, "subscription_preview"
            if quantity > expected:
                raise BillingError("Stripe previewed more usage than approved. Invoice creation stopped.")
            self._save(aggregated_hours=quantity, stage="awaiting_meter" if quantity < expected else "meter_verified")
            if quantity < expected or frozen["status"] == "advancing":
                return self.state
            self._save(aggregation_source=source)
            target = self.state["cycle_end"] + 60
            if frozen["frozen_time"] < target:
                self._post("advance", f"/v1/test_helpers/test_clocks/{clock}/advance", frozen_time=target)
            self._complete("advance", clock_advanced=True, stage="awaiting_renewal")
        current_clock = self.api.request("get", f"/v1/test_helpers/test_clocks/{clock}")
        clock_status = current_clock["status"]
        self._save(stripe_clock_status=clock_status, stripe_frozen_time=current_clock.get("frozen_time"))
        if clock_status == "advancing" and (not self.demo_run_id
                                            or current_clock["frozen_time"] < self.state["cycle_end"]):
            return self.state
        if clock_status not in ("ready", "advancing"):
            raise BillingError("Stripe test clock encountered an error.")
        invoice_id = self.state.get("metered_draft")
        if not invoice_id:
            renewal = next((item for item in self._list("/v1/invoices", customer=customer, subscription=subscription)
                            if item["billing_reason"] == "subscription_cycle"), None)
            if not renewal:
                return self.state
            if renewal["status"] != "draft" or renewal.get("auto_advance") is not False:
                raise BillingError("Stripe renewal was not held as a manual draft.")
            invoice_id = renewal["id"]
            self._save(metered_draft=invoice_id)
        invoice = self._invoice(invoice_id)
        if invoice["status"] == "draft":
            self._resource_meter_binding(invoice_id)
            self._credit_line(mode, customer, invoice_id)
        return self._finalize(invoice_id, mode)

    def _resource_meter_binding(self, invoice_id):
        if self.state.get("metered_bound"):
            return
        self._post("metered_bind", f"/v1/invoices/{invoice_id}", auto_advance=False,
                   metadata=self._metadata(METERED),
                   payment_settings={"payment_method_types": ["card"]})
        self._complete("metered_bind", metered_bound=True)

    def sync(self, mode=METERED):
        if mode not in (METERED, FALLBACK):
            raise ValueError("Unknown Stripe billing mode")
        if self.run_id and (mode != FALLBACK or self.quantity <= 0):
            raise BillingError("A local run requires approved compute-seconds and the standalone invoice path.")
        with self.store.billing_lock():
            self._load()
            if self.state.get("invoice_id"):
                return self._refresh()
            if self.state.get("mode") == FALLBACK and mode != FALLBACK:
                raise BillingError("Continue the already selected standalone invoice path.")
            if mode == FALLBACK:
                if "metered_finalize" in self.state.get("pending_writes", {}):
                    raise BillingError("Reconcile the metered finalization attempt before switching paths.")
                if draft := self.state.get("metered_draft"):
                    self._check_held_renewal(self._invoice(draft))
                elif self.state.get("subscription") and self.state.get("mode") != FALLBACK:
                    self._inspect_renewal()
            self._save(mode=mode, last_error=None)
            try:
                return self._metered() if mode == METERED else self._fallback()
            except BillingError as exc:
                self._save(last_error=str(exc))
                raise

    def _refresh(self):
        invoice_id = self.state.get("invoice_id")
        if not invoice_id:
            return self.state
        invoice = self._invoice(invoice_id)
        self._check_binding(invoice, self.state["mode"])
        payments = []
        payment_records = []
        succeeded_intents = set()
        for payment in self._list("/v1/invoice_payments", invoice=invoice_id):
            details = payment["payment"]
            intent_id = details.get("payment_intent")
            if self.demo_run_id:
                record = {"invoice_payment_id": payment["id"], "status": payment["status"],
                          "amount_cents": payment.get("amount_paid"), "payment_type": details["type"]}
                if intent_id:
                    intent = self.api.request("get", f"/v1/payment_intents/{intent_id}")
                    if (intent["id"] != intent_id or intent["currency"] != self.currency
                            or intent["customer"] != invoice["customer"]):
                        raise BillingError("Stripe PaymentIntent does not match the sandbox invoice.")
                    record.update(payment_intent_id=intent["id"], intent_status=intent["status"])
                    if intent["status"] == "succeeded":
                        succeeded_intents.add(intent_id)
                payment_records.append(record)
            if payment["status"] == "paid" and details["type"] == "payment_intent":
                payments.append({"invoice_payment_id": payment["id"], "payment_intent_id": intent_id,
                                 "amount_cents": payment["amount_paid"]})
        credit = invoice.get("pre_payment_credit_notes_amount", 0)
        expected = self.report["payable_cents"] - credit
        self._validate_invoice(invoice, self.state["mode"], expected_credit=credit)
        verified = (invoice["status"] == "paid" and invoice["amount_paid"] == expected
                    and invoice["amount_remaining"] == 0 and expected > 0
                    and sum(payment["amount_cents"] for payment in payments) == expected)
        if self.demo_run_id:
            verified = verified and all(payment["payment_intent_id"] in succeeded_intents for payment in payments)
        hosted_url = invoice.get("hosted_invoice_url")
        if hosted_url:
            parsed_url = urlsplit(hosted_url)
            if parsed_url.scheme != "https" or parsed_url.hostname != "invoice.stripe.com":
                hosted_url = None
        stage = "payment_verified" if verified else f"invoice_{invoice['status']}"
        paid_at = (invoice.get("status_transitions") or {}).get("paid_at")
        demo_details = {}
        if self.demo_run_id:
            statuses = dict.fromkeys(record.get("intent_status", record["status"]) for record in payment_records)
            payment_status = ", ".join(statuses) or "Awaiting payment"
            if verified:
                payment_status = "Paid · verified"
            demo_details = {"payment_records": payment_records, "payment_status": payment_status}
        self._save(stage=stage, invoice_status=invoice["status"], hosted_invoice_url=hosted_url,
                   amount_due_cents=invoice["amount_due"], amount_paid_cents=invoice["amount_paid"],
                   currency=invoice["currency"], payment_verified=verified, payments=payments,
                   stripe_pre_payment_credit_cents=credit, verified_at=datetime.now(timezone.utc).isoformat(),
                   paid_at=datetime.fromtimestamp(paid_at, timezone.utc).isoformat() if paid_at else None,
                   **demo_details)
        return self.state

    def refresh(self):
        with self.store.billing_lock():
            self._load()
            return self._refresh()

    def inspect(self):
        """Verify an existing Stripe draft without attempting finalization."""
        with self.store.billing_lock():
            self._load()
            if self.state.get("invoice_id"):
                return self._refresh()
            mode = self.state.get("mode")
            if mode == METERED and self.state.get("subscription") and not self.state.get("metered_draft"):
                self._inspect_renewal()
            if draft := self.state.get(f"{mode}_draft"):
                invoice = self._invoice(draft)
                if mode == METERED and not self.state.get("metered_bound"):
                    self._check_held_renewal(invoice)
                    return self.state
                self._check_binding(invoice, mode)
                if invoice["status"] != "draft":
                    raise BillingError("The checkpointed Stripe invoice is no longer a draft. Use its original sync path.")
                self._validate_invoice(invoice, mode)
                self._save(draft_verified_at=datetime.now(timezone.utc).isoformat(),
                           draft_total_cents=invoice["total"], unit=self.unit)
            return self.state

    @staticmethod
    def _check_held_renewal(invoice):
        if invoice["status"] != "draft" or invoice.get("auto_advance") is not False:
            raise BillingError("The metered renewal is not a held draft. Switching paths is blocked.")

    def _inspect_renewal(self):
        clock = self.api.request("get", f"/v1/test_helpers/test_clocks/{self.state['clock']}")
        subscription_id = self.state["subscription"]
        subscription = self.api.request("get", f"/v1/subscriptions/{subscription_id}")
        if (subscription.get("pause_collection") or {}).get("behavior") != "keep_as_draft":
            raise BillingError("The Stripe subscription does not hold renewals as drafts.")
        renewals = [invoice for invoice in self._list("/v1/invoices", customer=self.state["metered_customer"],
                                                     subscription=subscription_id)
                    if invoice["billing_reason"] == "subscription_cycle"]
        for invoice in renewals:
            self._check_held_renewal(invoice)
        details = {"stripe_clock_status": clock["status"], "stripe_frozen_time": clock["frozen_time"],
                   "stripe_subscription_status": subscription["status"]}
        if renewals:
            details["metered_draft"] = renewals[0]["id"]
        self._save(**details)

    def credit_note(self, cents, reference):
        """Record an approved post-finalization, pre-payment correction on an open invoice."""
        if type(cents) is not int or cents <= 0 or not re.fullmatch(r"[A-Za-z0-9_-]{1,48}", reference):
            raise BillingError("Use positive integer cents and a short unique adjustment reference.")
        with self.store.billing_lock():
            self._load()
            invoice_id = self.state.get("invoice_id")
            if not invoice_id:
                raise BillingError("Finalize and verify an invoice before adding a credit note.")
            notes = dict(self.state.get("credit_notes", {}))
            if reference in notes:
                if notes[reference]["amount_cents"] != cents:
                    raise BillingError("This credit note reference is already bound to another amount.")
                return self._refresh()
            action = f"credit_note_{reference}"
            existing = next((note for note in self._list("/v1/credit_notes", invoice=invoice_id)
                             if note.get("metadata", {}).get("adjustment_reference") == reference), None)
            if existing:
                if existing["amount"] != cents or existing["status"] != "issued":
                    raise BillingError("Existing Stripe credit note does not match this adjustment.")
                note = existing
            else:
                invoice = self._invoice(invoice_id)
                if invoice["status"] != "open" or not 0 < cents < invoice["amount_remaining"]:
                    raise BillingError("This demo only credits open invoices without closing the full balance.")
                note = self._post(action, "/v1/credit_notes", invoice=invoice_id, amount=cents, email_type="none",
                                  reason="order_change", memo="Approved post-invoice correction",
                                  metadata={"adjustment_reference": reference, "passport_id": self.passport})
            notes[reference] = {"id": note["id"], "amount_cents": cents}
            self._complete(action, credit_notes=notes)
            return self._refresh()


def public_state(state):
    return {key: value for key, value in state.items()
            if key not in {"pending_writes", "draft_hold", "metered_bound", "last_error"}
            and not key.endswith("_invoice_email")}


def audit_receipt(store, passport_id):
    snapshot = store.read_passport(passport_id)
    state = store.billing(passport_id)
    invoice_id = state.get("invoice_id") or state.get(f"{state.get('mode')}_draft")
    stripe = {key: val for key, val in public_state(state).items() if key != "hosted_invoice_url"}
    if not state.get("invoice_id") and state.get("draft_verified_at"):
        stripe.setdefault("invoice_status", "draft")
    if "export transaction" in (state.get("last_error") or ""):
        stripe["finalization_blocked_reason"] = "sandbox_export_limit"
    return {
        **snapshot,
        "billing_unit": snapshot.get("unit", "GPU-hour"),
        "stripe_sandbox": stripe,
        "verified_webhooks": store.webhooks(invoice_id),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="ComputePassport Stripe sandbox")
    parser.add_argument("action", choices=("sync", "fallback", "refresh", "inspect", "credit-note"))
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--scenario", choices=("enterprise", "rehearsal"), default="enterprise")
    selection.add_argument("--run-id", help="Use this persisted ComputeCloud CPU run.")
    parser.add_argument("--show-link", action="store_true", help="Show the hosted invoice URL in this terminal.")
    parser.add_argument("--cents", type=int)
    parser.add_argument("--reference", default="")
    parser.add_argument("--wait-seconds", type=int, default=0,
                        help="For sync, poll Stripe while metering or renewal is pending.")
    args = parser.parse_args()
    if not 0 <= args.wait_seconds <= 300:
        parser.error("--wait-seconds must be between 0 and 300")
    try:
        billing = Billing(Store(), StripeAPI(setting("STRIPE_SECRET_KEY")), scenario=args.scenario, run_id=args.run_id)
        if args.action == "credit-note":
            state = billing.credit_note(args.cents, args.reference)
        elif args.action == "refresh":
            state = billing.refresh()
        elif args.action == "inspect":
            state = billing.inspect()
        else:
            mode = FALLBACK if args.action == "fallback" else METERED
            deadline = time.monotonic() + args.wait_seconds
            state = billing.sync(mode)
            while (mode == METERED and state.get("stage") in {"awaiting_meter", "meter_verified", "awaiting_renewal"}
                   and time.monotonic() < deadline):
                time.sleep(min(5, max(0, deadline - time.monotonic())))
                state = billing.sync(mode)
        print(json.dumps({k: v for k, v in public_state(state).items()
                          if args.show_link or k != "hosted_invoice_url"}, indent=2))
    except Exception as exc:
        parser.exit(1, f"Stripe sandbox operation failed ({type(exc).__name__}): "
                       f"{exc if isinstance(exc, BillingError) else 'Check connectivity, permissions and Stripe Workbench.'}\n")
