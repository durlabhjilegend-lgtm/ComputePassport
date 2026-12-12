"""Measured CPU work and evidence for the local ComputeCloud testbed."""

import hashlib
import platform
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from uuid import uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from compute_passport import Decision, Evidence, POLICY_VERSION, authentic, digest, evidence_hash, sign

NANOSECONDS = 1_000_000_000
LOCAL_CONTRACT = {
    "contract_id": "CP-LOCAL-CPU",
    "version": 1,
    "buyer": "Rheinwerk AI GmbH (fictional)",
    "buyer_country": "DE",
    "provider": "ComputeCloud local testbed",
    "currency": "USD",
    "rate_cents": 250,
    "unit": "compute-second",
    "execution_scope": "local-workstation",
    "rounding": "Round positive measured wall-clock duration up to the next whole second.",
}


@dataclass(frozen=True)
class Measurement:
    source: str
    event_id: str
    contract_id: str
    contract_version: int
    instance_id: str
    run_id: str
    workload: str
    execution_scope: str
    hardware: str
    started_at: str
    finished_at: str
    elapsed_ns: int
    result: str
    result_digest: str | None
    unit: str


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def cpu_work():
    return hashlib.pbkdf2_hmac("sha256", b"ComputeCloud reproducible CPU workload",
                               b"ComputePassport local testbed v1", 750_000)


def execute(store, instance_id, *, work=cpu_work):
    instance = store.compute_instance(instance_id)
    if not instance or instance["terminated_at"]:
        raise ValueError("Start a running logical instance before submitting a workload.")
    run_id = uuid4().hex
    machine = platform.processor() or platform.machine() or "architecture unavailable"
    started_at = utc_now()
    started = time.perf_counter_ns()
    try:
        output = work()
    except Exception as exc:
        output, error = None, type(exc).__name__
    else:
        error = None
    elapsed = time.perf_counter_ns() - started
    finished_at = utc_now()
    result_digest = hashlib.sha256(output).hexdigest() if output is not None else None
    measurement = {
        "contract_id": LOCAL_CONTRACT["contract_id"],
        "contract_version": LOCAL_CONTRACT["version"],
        "instance_id": instance_id,
        "run_id": run_id,
        "workload": "PBKDF2-HMAC-SHA256, 750,000 iterations",
        "execution_scope": LOCAL_CONTRACT["execution_scope"],
        "hardware": f"CPU ({machine})",
        "started_at": started_at,
        "finished_at": finished_at,
        "elapsed_ns": elapsed,
        "result": "succeeded" if result_digest else "failed",
        "result_digest": result_digest,
        "unit": LOCAL_CONTRACT["unit"],
    }
    keys = {source: Ed25519PrivateKey.generate() for source in ("observer", "provider")}
    records = [asdict(sign(Measurement(source, f"{run_id}:{source}", **measurement), key))
               for source, key in keys.items()]
    store.save_compute_run({
        "measurement": measurement,
        "registered_keys": {source: key.public_key().public_bytes_raw().hex() for source, key in keys.items()},
        "records": [*records, records[-1]],
        "error": error,
    })
    return run_id


def live_report(store, run_id):
    run = store.compute_run(run_id)
    if not run:
        raise ValueError("No persisted ComputeCloud run matches this ID.")
    measurement = run["measurement"]
    public_keys = {source: Ed25519PublicKey.from_public_bytes(bytes.fromhex(key))
                   for source, key in run["registered_keys"].items()}
    instance = store.compute_instance(measurement["instance_id"])
    instance_matches = bool(instance and instance["id"] == measurement["instance_id"]
                            and instance["started_at"] <= measurement["started_at"]
                            and (not instance["terminated_at"]
                                 or instance["terminated_at"] >= measurement["started_at"]))
    valid_measurement = (
        measurement["run_id"] == run_id and instance_matches
        and measurement["contract_id"] == LOCAL_CONTRACT["contract_id"]
        and type(measurement["contract_version"]) is int
        and measurement["contract_version"] == LOCAL_CONTRACT["version"]
        and measurement["unit"] == LOCAL_CONTRACT["unit"]
        and measurement["execution_scope"] == LOCAL_CONTRACT["execution_scope"]
        and measurement["started_at"] <= measurement["finished_at"]
        and type(measurement["elapsed_ns"]) is int and measurement["elapsed_ns"] > 0
    )
    decisions = []
    approved = []
    seen = set()
    observer = None
    for record in run["records"]:
        evidence = Evidence(Measurement(**record["payload"]), record["signature"])
        content = asdict(evidence.payload)
        source, event_id = content.pop("source"), content.pop("event_id")
        record_hash = evidence_hash(evidence)
        support = ()
        if source not in ("observer", "provider") or not authentic(evidence, public_keys):
            result, reason = "rejected", "Invalid signature or unregistered source"
        elif content != measurement or event_id != f"{run_id}:{source}" or not valid_measurement:
            result, reason = "rejected", "Run, contract, instance, execution scope or unit mismatch"
        elif event_id in seen:
            result, reason = "rejected", "Replayed provider claim"
        elif source == "observer":
            result, reason = "evidence", "Authenticated observer receipt"
            observer = record_hash
        elif observer is None:
            result, reason = "rejected", "Missing matching signed observer receipt"
        elif measurement["result"] != "succeeded" or not measurement["result_digest"]:
            result, reason = "rejected", "Only successful workloads are billable"
        else:
            result, reason = "accepted", "Signed provider claim and observer receipt agree"
            support = (observer,)
            approved.append(record_hash)
        seen.add(event_id)
        decisions.append(asdict(Decision(evidence, record_hash, result, reason, 0, bool(support), support)))

    elapsed = measurement["elapsed_ns"]
    quantity = (elapsed + NANOSECONDS - 1) // NANOSECONDS if approved else 0
    payable = quantity * LOCAL_CONTRACT["rate_cents"]
    report = {
        "simulation": False,
        "scenario": "local_cpu",
        "policy_version": POLICY_VERSION,
        "contract": dict(LOCAL_CONTRACT),
        "unit": LOCAL_CONTRACT["unit"],
        "accepted_quantity": quantity,
        "gross_cents": payable,
        "sla_credit_cents": 0,
        "payable_cents": payable,
        "measurement": measurement,
        "registered_keys": run["registered_keys"],
        "execution_error": run["error"],
        "decisions": decisions,
        "approved_evidence_hashes": approved,
    }
    return {"passport_id": digest(report), **report}
