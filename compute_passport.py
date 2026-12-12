"""Deterministic contract reconciliation for the simulated November ledger."""

import base64
import binascii
import hashlib
import json
import re
from dataclasses import asdict, dataclass, replace
from datetime import date
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parent
POLICY_VERSION = "1.0"


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


@dataclass(frozen=True)
class Contract:
    contract_id: str
    version: int
    provider: str
    buyer: str
    buyer_country: str
    currency: str
    rate_cents: int
    approved_region: str
    dedicated_required: bool
    period: str
    sla_breach_code: str
    sla_credit_cents: int

    def __post_init__(self):
        for field in ("contract_id", "provider", "buyer", "sla_breach_code"):
            if not isinstance(value := getattr(self, field), str) or not value.strip():
                raise ValueError(f"{field} must be a nonempty string")
        for field in ("version", "rate_cents", "sla_credit_cents"):
            if type(value := getattr(self, field)) is not int or value <= 0:
                raise ValueError(f"{field} must be a positive integer")
        for field in ("buyer_country", "approved_region"):
            if not isinstance(value := getattr(self, field), str) or not re.fullmatch("[A-Z]{2}", value):
                raise ValueError(f"{field} must be a two-letter country code")
        if self.currency != "USD" or type(self.dedicated_required) is not bool:
            raise ValueError("This demo requires USD and a boolean dedicated infrastructure policy")
        if not isinstance(self.period, str) or not re.fullmatch(r"\d{4}-\d{2}", self.period):
            raise ValueError("period must use YYYY-MM")
        date.fromisoformat(f"{self.period}-01")


def load_contract(path=ROOT / "contract.json"):
    return Contract(**json.loads(Path(path).read_text(encoding="utf-8")))


def enterprise_contract(scenario="enterprise"):
    contract = load_contract()
    if scenario == "enterprise":
        return contract
    if scenario == "rehearsal":
        return replace(contract, contract_id=f"{contract.contract_id}-REHEARSAL", rate_cents=240)
    raise ValueError("Unknown enterprise scenario")


@dataclass(frozen=True)
class Usage:
    event_id: str
    source: str
    contract_id: str
    contract_version: int
    period: str
    workload_id: str
    hours: int
    region: str
    dedicated: bool
    kind: str = "usage"


@dataclass(frozen=True)
class Evidence:
    payload: Usage
    signature: str


@dataclass(frozen=True)
class Decision:
    evidence: Evidence
    evidence_hash: str
    result: str
    reason: str
    impact_cents: int
    stripe_eligible: bool = False
    corroborating_hashes: tuple[str, ...] = ()


def sign(payload, private_key):
    signature = private_key.sign(canonical(asdict(payload)))
    return Evidence(payload, base64.b64encode(signature).decode("ascii"))


def authentic(evidence, public_keys):
    key = public_keys.get(evidence.payload.source)
    if key is None:
        return False
    try:
        key.verify(base64.b64decode(evidence.signature, validate=True), canonical(asdict(evidence.payload)))
    except (InvalidSignature, binascii.Error, ValueError, TypeError):
        return False
    return True


def eligibility(event, contract):
    if (event.contract_id != contract.contract_id or type(event.contract_version) is not int
            or event.contract_version != contract.version or event.period != contract.period):
        return "Contract, version or billing period mismatch"
    if not all(isinstance(value, str) and value.strip() for value in (event.event_id, event.workload_id)):
        return "Missing evidence identifier"
    if event.region != contract.approved_region:
        return "Region is outside the contract"
    if type(event.dedicated) is not bool or (contract.dedicated_required and not event.dedicated):
        return "Dedicated infrastructure is required"
    if event.kind == "sla" and event.workload_id == contract.sla_breach_code and type(event.hours) is int and event.hours == 0:
        return None
    if event.kind != "usage" or type(event.hours) is not int or event.hours <= 0:
        return "Invalid usage quantity or event type"
    return None


def evidence_hash(evidence):
    return digest(asdict(evidence))


def same_measurement(left, right):
    fields = ("kind", "workload_id", "hours", "region", "dedicated")
    return all(getattr(left.payload, field) == getattr(right.payload, field) for field in fields)


def reconcile(contract, provider_ledger, buyer_ledger, operations_ledger, public_keys):
    decisions = []
    accepted = []
    seen_ids = set()
    seen_workloads = set()

    def record(evidence, result, reason, impact=0, billable=False, support=()):
        decisions.append(Decision(evidence, evidence_hash(evidence), result, reason, impact, billable,
                                  tuple(evidence_hash(item) for item in support)))
        if billable:
            accepted.append(evidence)

    def check(evidence, source):
        event = evidence.payload
        if event.source != source or not authentic(evidence, public_keys):
            return "Invalid signature or unregistered source"
        if reason := eligibility(event, contract):
            return reason
        identity = (source, event.event_id)
        if identity in seen_ids:
            return "Replayed telemetry event ID"
        seen_ids.add(identity)
        return None

    def corroboration_index(ledger, source):
        evidence_by_workload = {}
        conflicting_workloads = set()
        for evidence in ledger:
            event = evidence.payload
            key = (event.kind, event.workload_id)
            if reason := check(evidence, source):
                record(evidence, "rejected", reason)
            elif key in evidence_by_workload and not same_measurement(evidence, evidence_by_workload[key]):
                conflicting_workloads.add(key)
                record(evidence, "rejected", "Conflicting measurements from the same source")
            elif key in evidence_by_workload:
                record(evidence, "rejected", "Duplicate workload in corroborating ledger")
            else:
                evidence_by_workload[key] = evidence
                record(evidence, "evidence", "Authenticated corroborating record")
        for key in conflicting_workloads:
            del evidence_by_workload[key]
        return evidence_by_workload

    buyer = corroboration_index(buyer_ledger, "buyer")
    operations = corroboration_index(operations_ledger, "operations")
    original_hours = 0
    for evidence in provider_ledger:
        event = evidence.payload
        reported_hours = event.hours if event.kind == "usage" and type(event.hours) is int and event.hours > 0 else 0
        original_hours += reported_hours
        impact = reported_hours * contract.rate_cents
        if reason := check(evidence, "provider"):
            record(evidence, "rejected", reason, -impact)
        elif event.kind != "usage":
            record(evidence, "rejected", "The provider invoice accepts usage records only")
        elif event.workload_id in seen_workloads:
            record(evidence, "rejected", "Duplicate workload on the provider invoice", -impact)
        elif (match := buyer.get(("usage", event.workload_id))) is None or not same_measurement(evidence, match):
            record(evidence, "rejected", "Missing or mismatched buyer corroboration", -impact)
        else:
            seen_workloads.add(event.workload_id)
            record(evidence, "accepted", "Signed provider and buyer records agree", billable=True, support=(match,))

    recovered_hours = 0
    for (kind, workload), evidence in operations.items():
        if kind != "usage" or workload in seen_workloads:
            continue
        match = buyer.get(("usage", workload))
        if match is None or not same_measurement(evidence, match):
            record(evidence, "rejected", "Missing or mismatched buyer corroboration for recovery")
            continue
        recovered_hours += evidence.payload.hours
        record(evidence, "recovered", "Signed operations and buyer records agree on unbilled usage",
               evidence.payload.hours * contract.rate_cents, True, (match,))

    accepted_hours = sum(item.payload.hours for item in accepted)
    gross = accepted_hours * contract.rate_cents
    sla_key = ("sla", contract.sla_breach_code)
    breach, buyer_breach = operations.get(sla_key), buyer.get(sla_key)
    sla_credit = 0
    if breach and buyer_breach and same_measurement(breach, buyer_breach):
        sla_credit = min(contract.sla_credit_cents, gross)
        record(breach, "credit", "Operations and buyer attest to the contractual SLA breach",
               -sla_credit, support=(buyer_breach,))

    rejected_hours = original_hours - (accepted_hours - recovered_hours)
    report = {
        "simulation": True,
        "policy_version": POLICY_VERSION,
        "contract": asdict(contract),
        "original_hours": original_hours,
        "rejected_hours": rejected_hours,
        "accepted_hours": accepted_hours,
        "recovered_hours": recovered_hours,
        "original_cents": original_hours * contract.rate_cents,
        "gross_cents": gross,
        "sla_credit_cents": sla_credit,
        "payable_cents": gross - sla_credit,
        "buyer_protected_cents": rejected_hours * contract.rate_cents + sla_credit,
        "recovered_cents": recovered_hours * contract.rate_cents,
        "decisions": [asdict(item) for item in decisions],
        "approved_evidence_hashes": [evidence_hash(item) for item in accepted],
    }
    return {"passport_id": digest(report), **report}


def demo_keys():
    # Publicly reproducible simulation keys. Never use these seeds for real telemetry.
    return {source: Ed25519PrivateKey.from_private_bytes(
        hashlib.sha256(f"ComputePassport DEMO {source}".encode()).digest()
    ) for source in ("provider", "buyer", "operations")}


def demo_ledgers(contract):
    keys = demo_keys()

    def entry(source, identifier, workload, hours, kind="usage"):
        return sign(Usage(identifier, source, contract.contract_id, contract.version, contract.period,
                          workload, hours, "DE", True, kind), keys[source])

    billed = (("training", 7200), ("fine-tuning", 2000), ("inference", 400))
    provider = [entry("provider", f"p-{workload}", workload, hours) for workload, hours in billed]
    provider.append(entry("provider", "p-inference-copy", "inference", 400))
    buyer = [entry("buyer", f"b-{workload}", workload, hours) for workload, hours in billed]
    buyer.append(entry("buyer", "b-evaluation", "evaluation", 800))
    operations = [entry("operations", "o-evaluation", "evaluation", 800)]
    buyer.append(entry("buyer", "b-sla", contract.sla_breach_code, 0, "sla"))
    operations.append(entry("operations", "o-sla", contract.sla_breach_code, 0, "sla"))
    return provider, buyer, operations, {source: key.public_key() for source, key in keys.items()}


def demo_report(contract, attack=None):
    provider, buyer, operations, public_keys = demo_ledgers(contract)
    if attack:
        original = provider[2]
        payload = replace(original.payload, event_id=f"attack-{attack}")
        keys = demo_keys()
        if attack == "Duplicate workload":
            injected = sign(payload, keys["provider"])
        elif attack == "Tampered signature":
            injected = replace(sign(payload, keys["provider"]), payload=replace(payload, hours=500))
        elif attack == "Unauthorized region":
            injected = sign(replace(payload, region="US"), keys["provider"])
        elif attack == "Replay":
            injected = original
        elif attack == "Missing evidence":
            injected = sign(replace(payload, workload_id="uncorroborated"), keys["provider"])
        else:
            raise ValueError("Unknown simulation")
        provider.append(injected)
    return reconcile(contract, provider, buyer, operations, public_keys)
