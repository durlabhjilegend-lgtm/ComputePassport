"""Isolated challenge fixtures for the existing reconciliation and billing engines."""

from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory

from billing import FALLBACK, Billing, BillingError
from compute_passport import Evidence, authentic, demo_keys, demo_ledgers, eligibility, evidence_hash, reconcile, sign
from store import Store


CHALLENGES = {
    "duplicate": "Duplicate usage event",
    "omission": "Missing legitimate billing event",
    "tamper": "Tampered signed workload duration",
    "region": "Unauthorized infrastructure region",
    "corroboration": "Missing corroborating evidence",
    "replay": "Replay of a previously processed event",
    "sla": "SLA violation triggering a contractual credit",
    "timeout": "Simulated Stripe API timeout",
    "resubmit": "Repeated Stripe usage submission",
    "payment": "Simulated payment failure",
}
STRIPE_CHALLENGES = ("timeout", "resubmit", "payment")
FIXED_QUANTITY_CHALLENGES = ("sla", *STRIPE_CHALLENGES)


@dataclass(frozen=True)
class ChallengeRun:
    name: str
    change: str
    original: Evidence
    focal: Evidence
    ledger: list[Evidence]
    corroborating: list[Evidence]
    signature_valid: bool
    policy_error: str | None
    decision: dict
    report: dict
    baseline_cents: int
    detected_at: str
    stripe_result: dict | None = None


def run_challenge(contract, scenario, name, hours):
    if name in STRIPE_CHALLENGES:
        return run_stripe_challenge(contract, scenario, name)

    provider, buyer, operations, public_keys = demo_ledgers(contract)
    keys = demo_keys()
    # The main demo contains several simultaneous discrepancies. Start each lab run clean.
    provider = provider[:3]
    original = sign(replace(provider[-1].payload, hours=hours), keys["provider"])
    provider[-1] = original
    buyer_usage = buyer[:3]
    buyer_usage[-1] = sign(replace(buyer_usage[-1].payload, hours=hours), keys["buyer"])
    baseline = reconcile(contract, provider, buyer_usage, [], public_keys)
    operations_usage = []
    focal = original
    if name == "duplicate":
        focal = sign(replace(original.payload, event_id="lab-duplicate"), keys["provider"])
        provider.append(focal)
        change = "Added a separately signed claim for the same workload."
    elif name == "omission":
        provider.pop()
        focal = sign(replace(original.payload, event_id="lab-operations", source="operations"), keys["operations"])
        operations_usage.append(focal)
        change = "Removed the valid provider claim. Buyer and operations records still match."
    elif name == "tamper":
        focal = replace(original, payload=replace(original.payload, hours=hours + max(1, hours // 4)))
        provider[-1] = focal
        change = "Increased the signed GPU-hours while retaining the original signature."
    elif name == "region":
        outside = "US" if contract.approved_region != "US" else "DE"
        focal = sign(replace(original.payload, region=outside), keys["provider"])
        provider[-1] = focal
        change = f"Replaced the claim with a validly signed record from {outside}."
    elif name == "corroboration":
        buyer_usage.pop()
        change = "Removed the matching buyer record. The provider claim is still present."
    elif name == "replay":
        provider.append(original)
        change = "Submitted the exact same signed event a second time in this run."
    elif name == "sla":
        buyer_usage.append(next(item for item in buyer if item.payload.kind == "sla"))
        focal = next(item for item in operations if item.payload.kind == "sla")
        operations_usage.append(focal)
        change = "Added matching buyer and operations evidence of the contractual SLA breach."
    else:
        raise ValueError(f"Unknown lab challenge: {name}")

    report = reconcile(contract, provider, buyer_usage, operations_usage, public_keys)
    return _result(name, change, original, focal, provider, buyer_usage + operations_usage,
                   public_keys, contract, report, baseline["payable_cents"])


def _result(name, change, original, focal, ledger, witnesses, public_keys, contract, report,
            baseline_cents, stripe_result=None):
    # Replays deliberately share a hash with the accepted claim. Use the last engine verdict.
    focal_hash = evidence_hash(focal)
    decision = next(item for item in reversed(report["decisions"]) if item["evidence_hash"] == focal_hash)
    corroborating = [item for item in witnesses if item.payload.workload_id == focal.payload.workload_id
                     and item.payload.kind == focal.payload.kind]
    signature_valid = authentic(focal, public_keys)
    policy_error = eligibility(focal.payload, contract) if signature_valid else None
    detected_at = "Reconciliation"
    if stripe_result is not None:
        detected_at = "Stripe Eligibility"
    elif not signature_valid:
        detected_at = "Signature Verification"
    elif policy_error:
        detected_at = "Contract Validation"
    return ChallengeRun(name, change, original, focal, ledger, corroborating, signature_valid, policy_error,
                        decision, report, baseline_cents, detected_at, stripe_result)


class LocalStripe:
    """Transport double with no Stripe client or credentials."""

    def __init__(self, timeout=False):
        self.timeout = timeout
        self.meter_requests = []
        self.events = {}
        self.responses = {}

    def request(self, method, path, *, key=None, **params):
        if (method, path) == ("get", "/v1/account"):
            return {"id": "acct_lab"}
        if (method, path) == ("post", "/v1/billing/meter_events"):
            self.meter_requests.append(key)
            if key in self.events and self.events[key] != params:
                raise BillingError("The simulated transport received different data for an existing key.")
            self.events[key] = params
            if self.timeout:
                self.timeout = False
                raise BillingError("Simulated Stripe API timeout after the local meter accepted the event.")
            return {"identifier": params["identifier"]}
        return self.responses[method, path]


def run_stripe_challenge(contract, scenario, name):
    api = LocalStripe(timeout=name == "timeout")
    with TemporaryDirectory(prefix="compute-passport-lab-") as temp:
        store = Store(Path(temp) / "lab.sqlite3")
        billing = Billing(store, api, scenario=scenario)
        billing._load()
        if name == "payment":
            details = _payment_failure(billing, api)
            change = "The simulated payment attempt failed. Refresh the local invoice through the billing engine."
        else:
            billing._save(cycle_start=0)
            error_message = None
            try:
                billing._send_events("cus_lab", "lab_gpu_hours")
            except BillingError as error:
                if name != "timeout" or not str(error).startswith("Simulated Stripe API timeout"):
                    raise
                error_message = str(error)
            initial_requests = len(api.meter_requests)
            pending = len(store.billing(billing.passport).get("pending_writes", {}))
            retry = Billing(store, api, scenario=scenario)
            retry._load()
            retry._send_events("cus_lab", "lab_gpu_hours")
            details = {
                "outcome": "Retry after simulated timeout" if error_message else "Repeated submission",
                "requests_first_pass": initial_requests,
                "requests_second_pass": len(api.meter_requests) - initial_requests,
                "unique_meter_events": len(api.events),
                "metered_gpu_hours": sum(int(event["payload"]["value"]) for event in api.events.values()),
                "pending_writes_after_first_pass": pending,
                "pending_writes_after_retry": len(retry.state.get("pending_writes", {})),
            }
            if error_message:
                details["fault"] = error_message
                details["same_key_on_retry"] = api.meter_requests[0] == api.meter_requests[initial_requests]
            change = ("Interrupted the first meter response after the local write, then retried from its checkpoint."
                      if error_message else "Submitted the same approved usage twice using separate billing instances.")
        report = billing.report
        provider, buyer, operations, public_keys = demo_ledgers(contract)
        original = provider[2]
    return _result(name, change, original, original, provider, buyer + operations, public_keys, contract,
                   report, report["payable_cents"], details)


def _payment_failure(billing, api):
    report = billing.report
    invoice_id = "in_lab"
    amount = report["payable_cents"]
    billing._save(invoice_id=invoice_id, mode=FALLBACK, invoice_fallback_customer="cus_lab")
    api.responses["get", f"/v1/invoices/{invoice_id}"] = {
        "id": invoice_id, "currency": billing.currency, "customer": "cus_lab",
        "total": amount, "amount_due": amount, "amount_paid": 0, "amount_remaining": amount,
        "status": "open", "attempted": True, "attempt_count": 1,
        "metadata": {"passport_id": billing.passport, "billing_mode": FALLBACK},
    }
    api.responses["get", "/v1/invoice_payments"] = {"data": [], "has_more": False}
    lines = [{"amount": report["gross_cents"], "quantity": billing.quantity}]
    if report["sla_credit_cents"]:
        lines.append({"amount": -report["sla_credit_cents"]})
    api.responses["get", f"/v1/invoices/{invoice_id}/lines"] = {"data": lines, "has_more": False}
    state = billing.refresh()
    return {
        "outcome": "Simulated payment failure", "invoice_status": state["invoice_status"],
        "payment_verified": state["payment_verified"], "amount_due_cents": state["amount_due_cents"],
        "amount_paid_cents": state["amount_paid_cents"], "verified_payments": len(state["payments"]),
    }
