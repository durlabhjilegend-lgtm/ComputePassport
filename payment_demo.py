"""A small, reproducible GPU simulation with an isolated billing identity."""

from dataclasses import replace
from uuid import uuid4

from compute_passport import Usage, demo_keys, digest, enterprise_contract, reconcile, sign


def payment_demo_report(run_id, *, duplicate, missing):
    contract = replace(enterprise_contract(), contract_id=f"CP-{run_id}",
                       buyer="ComputePassport demo buyer (fictional)", rate_cents=400)
    keys = demo_keys()

    def entry(source, workload, hours, suffix=""):
        usage = Usage(f"{run_id}-{source}-{workload}{suffix}", source, contract.contract_id,
                      contract.version, contract.period, f"{run_id}-{workload}",
                      hours, contract.approved_region, True)
        return sign(usage, keys[source])

    provider = [entry("provider", "training", 2)]
    buyer = [entry("buyer", "training", 2), entry("buyer", "evaluation", 1)]
    operations = []
    if duplicate:
        provider.append(entry("provider", "training", 2, "-duplicate"))
    if missing:
        operations.append(entry("operations", "evaluation", 1))
    else:
        provider.append(entry("provider", "evaluation", 1))

    report = reconcile(contract, provider, buyer, operations,
                       {source: key.public_key() for source, key in keys.items()})
    report.pop("passport_id")
    report.update(scenario="live_payment_demo", run_id=run_id, unit="GPU-hour",
                  injected_failures={"duplicate": duplicate, "missing": missing})
    return {"passport_id": digest(report), **report}


def start_payment_demo(store, *, duplicate, missing):
    report = payment_demo_report(f"demo-{uuid4().hex}", duplicate=duplicate, missing=missing)
    store.save_passport(report)
    return report
