# ComputePassport

ComputePassport verifies which infrastructure usage is contractually billable before sending approved usage to Stripe. It reconciles signed provider and corroborating records, rejects unsupported charges, recovers omitted usage and applies SLA credits. Built for Make it Count, Usage-Based track.

## Hosted demo

Open [ComputePassport on Vercel](https://compute-passport.vercel.app/).

The public demo runs the reconciliation fixtures, Integrity Lab, measured CPU workload, and Audit Passport export. Demo runs use temporary storage and can reset when the host restarts. Stripe sandbox checkout and previously saved invoices require credentials and state from a local setup. Vercel runs the ASGI entry point in `server.py`. On Streamlit Community Cloud, use `app.py` as the entry point.

## Run on Windows

From PowerShell in the project directory:

~~~powershell
py -3.11 -m pip install -r requirements.txt
if (-not (Test-Path -LiteralPath '.env')) { Copy-Item .env.example .env }
notepad .env
py -3.11 -m pytest -q
py -3.11 -m streamlit run app.py --server.address 127.0.0.1
~~~

Open [localhost:8501](http://127.0.0.1:8501). For Stripe, put a test-mode secret key from the intended sandbox in STRIPE_SECRET_KEY. Local reconciliation and the CPU workload run without Stripe credentials. Keep .env and data/ private. The local database preserves passports, Stripe references and retry checkpoints.

## Demo paths

| Path | What to show |
| --- | --- |
| Live Payment Demo | A fresh, isolated $12.00 Stripe sandbox invoice for 3 simulated GPU-hours at $4.00 per GPU-hour. The run records signed evidence, reconciliation, Stripe's aggregate, hosted payment and an Audit Passport. |
| Sandbox payment rehearsal | The default view shows a fictional GPU contract at $2.40 per hour. The 10,400 approved GPU-hours produced a $24,960 gross metered invoice, less a $600 SLA credit. On the machine with the saved rehearsal, open **Stripe Billing** to see the verified $24,360 sandbox payment. |
| Enterprise fixture | Open the [enterprise scenario](http://127.0.0.1:8501/?scenario=enterprise) for signed simulated GPU usage for a fictional German buyer. $30,000 claimed, $31,200 verified gross, $600 SLA credit, $30,600 payable. Stripe aggregated 10,400 GPU-hours and created a draft. The configured sandbox's export cap blocked finalization. |
| ComputeCloud Sandbox | Start a logical instance and execute real local CPU work. Inspect measured duration, distinct signatures and a rejected replay. Approved usage rounds up to whole compute-seconds at $2.50 USD each. The instance controls and run history work locally. Each successful run can request its own standalone Stripe sandbox invoice. |

Open **Audit Passport** to download the selected GPU contract receipt. The **ComputeCloud Sandbox** page has a separate receipt for the selected CPU run. Receipts contain evidence hashes, reconciliation decisions, Stripe references and payment status. They exclude keys, the hosted invoice URL and live credentials.

**Overview** shows the invoice waterfall, a breakdown of accepted, recovered, and rejected GPU-hours, and the financial impact for the buyer and provider.

## Live Payment Demo walkthrough

1. Open [Live Payment Demo](http://127.0.0.1:8501/?page=live-payment-demo). Leave both fault toggles on and click **Launch Fresh Demo Run**. Reconciliation rejects 2 duplicate GPU-hours and recovers 1 omitted GPU-hour from matching buyer and operations evidence. The run URL resumes the same passport in this database.
2. Click **Sync Approved Usage**. Click again if the Stripe meter or test-clock renewal is still processing. Stripe must report 3 GPU-hours before ComputePassport allows the renewal invoice to proceed. If metered billing is blocked and a held renewal can be safely confirmed, **Direct-invoice fallback** → **Create Direct Sandbox Invoice** opens a standalone invoice for the verified usage.
3. Click **Open Stripe Hosted Invoice**. Enter `4242 4242 4242 4242`, a future expiry and any three-digit CVC on Stripe. Click Stripe's pay button. [Stripe test cards](https://docs.stripe.com/testing)
4. Return to ComputePassport and click **Refresh Payment Status**. Show the Stripe records, received signed webhook events when the listener is connected, and **Download Audit Passport**. Refresh reads directly from Stripe, and syncing a finalized run reuses that invoice.

## Stripe commands

~~~powershell
# Verify the original held draft without retrying finalization
py -3.11 billing.py inspect

# Show or resume the separate rehearsal invoice
py -3.11 billing.py sync --scenario rehearsal --wait-seconds 60 --show-link
py -3.11 billing.py refresh --scenario rehearsal

# Standalone rehearsal fallback, only if the metered draft cannot progress.
# The guard checks for an existing or unresolved finalized metered invoice.
py -3.11 billing.py fallback --scenario rehearsal --show-link

# Use the verified run ID from ComputeCloud, which also has equivalent UI controls
py -3.11 billing.py fallback --run-id RUN_ID --show-link
py -3.11 billing.py refresh --run-id RUN_ID
~~~

If Stripe reports a pending meter or renewal, retry the same command after a short wait. Keep the same SQLite database and Stripe sandbox. Active and unconfirmed write checkpoints protect retries. For hosted sandbox payment, use test card 4242 4242 4242 4242, a future expiry and any three-digit CVC. Refresh from Stripe after paying. [Stripe test cards](https://docs.stripe.com/testing)

## Local webhooks

Use the [Stripe CLI](https://docs.stripe.com/stripe-cli/install) authenticated to the same sandbox. Stripe forwards events to the local receiver, so the Dashboard destination form can be skipped. Start the receiver in one PowerShell and the CLI in another.

~~~powershell
py -3.11 webhook.py
~~~

~~~powershell
stripe listen --events invoice.finalized,invoice.paid,invoice.payment_succeeded,invoice.payment_failed,invoice.voided,invoice.marked_uncollectible --forward-to http://127.0.0.1:8765/stripe/webhook
~~~

Copy the listener's signing secret directly into STRIPE_WEBHOOK_SECRET in .env. The receiver reloads it on delivery. Look for a matching event ID on the invoice's Stripe Billing or ComputeCloud page. Only events signed for the active listener and bound to the selected sandbox invoice and passport count. API payment verification works independently.

See [DEMO_AND_SUBMISSION.md](docs/DEMO_AND_SUBMISSION.md) for the walkthrough, current evidence, architecture, competitor comparison and pitch.
