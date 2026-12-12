"""Local Stripe CLI receiver. Verification uses the exact request bytes."""

import hashlib
import hmac
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from settings import setting
from store import Store

INVOICE_EVENTS = {
    "invoice.finalized", "invoice.paid", "invoice.payment_succeeded",
    "invoice.payment_failed", "invoice.voided", "invoice.marked_uncollectible",
}


def verified_event(payload, header, secret, *, now=None):
    if not secret.startswith("whsec_"):
        raise ValueError("Webhook signing secret is missing or invalid")
    parts = [part.strip().split("=", 1) for part in header.split(",") if "=" in part]
    timestamps = [value for key, value in parts if key == "t"]
    if len(timestamps) != 1 or not timestamps[0].isascii() or not timestamps[0].isdecimal():
        raise ValueError("Invalid webhook timestamp")
    timestamp = timestamps[0]
    now = int(time.time()) if now is None else now
    if abs(now - int(timestamp)) > 300:
        raise ValueError("Webhook timestamp is outside the five-minute tolerance")
    expected = hmac.new(secret.encode(), timestamp.encode() + b"." + payload, hashlib.sha256).hexdigest().encode()
    signatures = [value.encode() for key, value in parts if key == "v1"]
    if not any(hmac.compare_digest(value, expected) for value in signatures):
        raise ValueError("Invalid webhook signature")
    event = json.loads(payload)
    if (not isinstance(event, dict) or event.get("livemode") is not False
            or not isinstance(event.get("id"), str) or not event["id"].startswith("evt_")
            or not isinstance(event.get("type"), str) or type(event.get("created")) is not int):
        raise ValueError("Expected a Stripe sandbox event")
    return event


def handle_event(store, passport_id, event):
    if event["type"] not in INVOICE_EVENTS:
        return "ignored"
    data = event.get("data")
    invoice = data.get("object") if isinstance(data, dict) else None
    if not isinstance(invoice, dict) or invoice.get("object") != "invoice":
        return "ignored"
    metadata = invoice.get("metadata")
    if not isinstance(metadata, dict):
        return "ignored"
    declared_passport = metadata.get("passport_id")
    if not isinstance(declared_passport, str) or (passport_id is not None and declared_passport != passport_id):
        return "ignored"
    passport_id = declared_passport
    report = store.read_passport(passport_id)
    if not report:
        return "ignored"
    state = store.billing(passport_id)
    mode = state.get("mode")
    ids = {state.get("invoice_id"), state.get(f"{mode}_draft")}
    invoice_id = invoice.get("id")
    if not invoice_id or invoice_id not in ids or invoice.get("livemode") is not False:
        return "ignored"
    if mode and metadata.get("billing_mode") != mode:
        return "ignored"
    if report.get("scenario") == "local_cpu":
        if metadata.get("run_id") != report["measurement"]["run_id"] or metadata.get("unit") != report["unit"]:
            return "ignored"
    if report.get("scenario") == "live_payment_demo":
        if metadata.get("run_id") != report["run_id"] or metadata.get("unit") != report["unit"]:
            return "ignored"
    customer = state.get(f"{mode}_customer")
    if customer and invoice.get("customer") != customer:
        return "ignored"
    created = store.record_webhook(event["id"], invoice_id, event["type"], event["created"])
    # Evidence of delivery is recorded independently. Payment status is refreshed from Stripe's API.
    return "accepted" if created else "duplicate"


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/stripe/webhook":
            self.send_error(404)
            return
        secret = setting("STRIPE_WEBHOOK_SECRET")
        if not secret.startswith("whsec_"):
            self.send_error(503, "Webhook is not configured")
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 1_000_000:
                raise ValueError("Invalid body size")
            raw = self.rfile.read(size)
            if len(raw) != size:
                raise ValueError("Incomplete webhook body")
            event = verified_event(raw, self.headers.get("Stripe-Signature", ""), secret)
        except (ValueError, OverflowError):
            self.send_error(400, "Webhook verification failed")
            return
        outcome = handle_event(self.server.store, None, event)
        body = json.dumps({"result": outcome}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    with ThreadingHTTPServer(("127.0.0.1", 8765), Handler) as server:
        server.store = Store()
        print("Listening for Stripe sandbox webhooks on http://127.0.0.1:8765/stripe/webhook", flush=True)
        server.serve_forever()
