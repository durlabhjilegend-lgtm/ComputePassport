# ComputePassport demo and submission

Make it Count · Usage-Based track · 12 December 2026 · 2:00 PM IST submission

## Run and rehearse

From PowerShell in C:\Projects\ComputePassport:

~~~powershell
py -3.11 -m pytest -q
py -3.11 -m streamlit run app.py
~~~

Open [ComputePassport on localhost](http://127.0.0.1:8501) for the default Sandbox payment rehearsal. The [enterprise scenario](http://127.0.0.1:8501/?scenario=enterprise) opens the original tariff and held draft. Keep the state in data/ on this machine for the verified payment. A fresh source checkout starts with a fresh database unless configured otherwise.

| Evidence | What passed |
| --- | --- |
| Local tests | 28 passed, with one dependency deprecation warning. Tests cover reconciliation, Stripe retries and amount checks, raw webhook signature and replay handling, CPU success and failure, unit isolation and audit binding. |
| Original enterprise fixture | 10,000 simulated GPU-hours claimed. A 400-hour duplicate was removed and 800 corroborated hours were recovered. The buyer was protected by $1,800 and the provider recovered $2,400. |
| Original Stripe draft | Stripe aggregated 10,400 GPU-hours. The draft reached $31,200 gross less $600 SLA credit, for $30,600 USD. Stripe imposed a limit of $27,053.75 on this export transaction. The held draft was preserved. [Stripe India export transaction limits](https://support.stripe.com/questions/export-%28international%29-transaction-limits-for-stripe-accounts-in-india) |
| Rehearsal Stripe invoice | Separate fictional contract with a $2.40 GPU-hour tariff. Four accepted meter events aggregated to 10,400 GPU-hours. The test-clock renewal invoice finalized with $24,960 gross, $600 SLA credit and $24,360 USD payable. |
| Rehearsal sandbox payment | Hosted test-card payment succeeded. A fresh Stripe API read at **11:28:11 AM IST on 12 December** returned paid, $24,360 USD and an associated paid Invoice Payment backed by a PaymentIntent. Stripe's simulated clock reported 13 December 04:01:00 UTC as paid_at. |
| Audit Passport | The selected rehearsal receipt contains the contract version, signed-record hashes, approved and rejected decisions, financial calculations, Stripe invoice and payment record. The CPU receipt ties the measured run to its signed records and its separate billable unit. |
| Local measured CPU | The demo run completed in 0.381357100 seconds on an AMD x86-64 CPU. The approved signed claim was one compute-second at $2.50 USD. Reconciliation rejected the replayed claim. |
| Local CPU Stripe invoice | A standalone invoice finalized and opened for $2.50 USD from the measured run. Payment was still open at verification. |
| Live webhook delivery | No signed delivery was recorded for either invoice. The GPU rehearsal payment was verified by a fresh API read. Local CLI forwarding is documented in the README. |

## Three-minute pitch

| Time | Screen | Talk track |
| --- | --- | --- |
| 0:00–0:35 | **Overview** | “A GPU cloud claims $24,000 for a German enterprise. The waterfall shows how we reconcile it, and the GPU-hour breakdown shows which usage passed, was recovered, or was rejected.” |
| 0:35–1:20 | **Open Integrity Lab**, then **Reconciliation** | Select **Duplicate usage event** and **Run Challenge** to show the $960 blocked charge and where the pipeline rejected it. On **Reconciliation**, show how the main fixture combines a duplicate, 800 recovered GPU-hours, and a $600 credit to reach $24,360 payable. |
| 1:20–2:20 | **Stripe Billing** | “Stripe aggregated all 10,400 approved hours, issued this $24,360 invoice, and verified the hosted test-card payment. We used the $2.40 rehearsal tariff after the sandbox export cap held the original $30,600 enterprise draft.” Open the paid invoice. |
| 2:20–3:00 | **Audit Passport**, then **ComputeCloud Sandbox** if ready | “This receipt connects the evidence and policy decision to the Stripe payment. ComputeCloud also executes a real CPU workload, signs a receipt and rejects a replay before billing. We would pilot this with revenue-operations teams at GPU clouds serving international enterprises.” |

If the paid link is unavailable during judging, use the saved Stripe invoice PDF plus the current **Stripe Billing** and **Audit Passport** views. The original draft remains an example of how Stripe's collection constraints can affect a valid contractual amount.

Integrity Lab runs on isolated synthetic data. Adjust **Original GPU-hours** for the usage challenges, and use **Reset Scenario** between demonstrations. Stripe challenges exercise the billing engine against a local transport double and a temporary database.

## Architecture

~~~mermaid
flowchart TD
    P["Provider claims"] --> C["Contract and signature checks"]
    X["Buyer and operations records"] --> C
    O["Local CPU observer receipt"] --> C
    C --> R["Deterministic reconciliation"]
    R --> A["Audit Passport"]
    R --> B["Stripe meter or verified invoice"]
    B --> H["Hosted sandbox payment"]
    H --> V["Stripe API read and signed webhooks"]
    V --> A
~~~

The enterprise fixture uses simulated region, allocation and GPU-hours. The local testbed measures wall-clock time for a fixed CPU task. It has a logical instance ID and does not allocate infrastructure. The observer and provider use distinct signing keys on one host. Production would need separately controlled collectors and secured keys. Contract SLA evidence is seeded and corroborated. Measuring actual availability is future work.

## Submission description

ComputePassport is a pre-billing evidence verifier for GPU cloud finance teams. It checks signed usage claims against buyer and operations records, applies region and dedicated-infrastructure policy, rejects duplicates, recovers legitimate unbilled usage and applies contractual credits. It sends approved usage to Stripe Billing and exports a decision trail through payment. The international scenario uses a fictional German enterprise billed in USD. The local ComputeCloud testbed adds measured CPU execution with a signed observer receipt and a separate provider claim.

## Competitors and positioning

Official product documentation accessed 12 December 2026.

| Product | Publicly documented scope |
| --- | --- |
| Rackworks | Reserved GPU capacity contract invoicing, delivery records, power overage and SLA credit lines. [Rackworks billing](https://rackworks.io/platform/metering-and-billing) |
| AWS Cost and Usage Reports | Detailed AWS usage and cost line items delivered to customer S3. [AWS documentation](https://docs.aws.amazon.com/cur/latest/userguide/what-is-cur.html) |
| Google Cloud Billing | BigQuery exports with usage, cost estimates and pricing data. [Google Cloud documentation](https://docs.cloud.google.com/billing/docs/how-to/export-data-bigquery) |
| Stripe Billing and Metronome | Stripe aggregates meter events for billing. Metronome offers usage-based billing and flexible enterprise pricing. [Stripe meter events](https://docs.stripe.com/billing/subscriptions/usage-based/recording-usage) · [Metronome](https://metronome.com/) |
| Orb | Usage-based metering and invoices built from event data, with support for corrections and backfills. [Orb billing engine](https://www.withorb.com/products/usage-based-billing-engine) |
| Finout and CloudZero | Cloud cost allocation and visibility. CloudZero documents unit-economics views by customer, transaction, feature and other dimensions. [Finout](https://www.finout.io/) · [CloudZero documentation](https://docs.cloudzero.com/docs/unit-economics) |

ComputePassport's proposed focus is evidence-backed eligibility and two-sided reconciliation before billing. Rackworks overlaps directly in traceable GPU invoices and contract credits. The proposed differentiator is checking each usage claim against separately signed records, recovering omitted usage and carrying the decisions into the buyer's Audit Passport.

## Likely jury questions

- **What actually ran?** Stripe handled the meter, metered price, subscription, test-clock renewal, SLA invoice line, hosted invoice and sandbox payment. The local CPU task actually executed. The enterprise GPU workloads and buyer records are simulated.
- **What do signatures prove?** They bind bytes to registered signer keys and detect changes. External measurement accuracy depends on trusted collectors. The two local signing roles run on the same host.
- **What is cross-border in this demo?** A fictional German buyer, Germany-only infrastructure terms and USD invoicing. The sandbox demonstrated test collection. Tax, currency conversion and international settlement were outside the demo.
- **Who would buy it?** The proposed first buyer is a GPU cloud revenue-operations team that reconciles international enterprise contracts manually. A pilot hypothesis is $1,500 per month for five contracts. Measure review time, unsupported charges, recovered revenue and dispute resolution time.
- **What would you integrate next?** AWS and Google Cloud billing exports, Kubernetes usage records, NVIDIA telemetry and customer-controlled collectors. Commercial terms, partner relationships and production attestation are future validation.

## Troubleshooting

- On the original export-limit error, click **Open sandbox payment rehearsal** to show the paid invoice.
- Use **Check payment status** or billing.py refresh --scenario rehearsal for a fresh Stripe read.
- If a payable rehearsal invoice has yet to be created in a fresh sandbox, start with sync --scenario rehearsal --wait-seconds 60 --show-link. Use fallback only after inspecting Stripe state and confirming the held or uncreated metered renewal. The same passport cannot produce two finalized invoices through these paths.
- If webhook forwarding is unavailable, use API refresh for payment and describe signed delivery as unverified. No public webhook host is required for local forwarding.
