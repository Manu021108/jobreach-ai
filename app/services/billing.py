from datetime import datetime, timezone
import hashlib
import hmac
import json
import secrets
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from sqlalchemy import select

from app.config import settings
from app.db.models import Entitlement, PaymentOrder, ProcessedWebhookEvent, YoupiPaymentOrder
from app.db.session import SessionLocal


HR_DATABASE = "hr_database"
PAID_EVENTS = {"checkout.session.completed", "checkout.session.async_payment_succeeded"}


class BillingError(Exception):
    pass


class PaymentVerificationError(BillingError):
    pass


def _value(obj, key, default=None):
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _client():
    if not settings.stripe_secret_key:
        raise BillingError("Payments are not configured.")
    try:
        import stripe
    except ImportError as exc:
        raise BillingError("The Stripe SDK is not installed.") from exc
    stripe.api_key = settings.stripe_secret_key
    return stripe


def _line_items():
    if settings.stripe_price_id:
        return [{"price": settings.stripe_price_id, "quantity": 1}]
    return [{
        "price_data": {
            "currency": settings.stripe_unlock_currency,
            "product_data": {"name": "JobReach AI HR Database Unlock"},
            "unit_amount": settings.stripe_unlock_amount,
        },
        "quantity": 1,
    }]


def has_entitlement(user_id, kind=HR_DATABASE):
    with SessionLocal() as db:
        row = db.scalar(select(Entitlement).where(Entitlement.user_id == int(user_id), Entitlement.kind == kind))
        return bool(row and row.active)


def grant_free_access(user_id, kind=HR_DATABASE):
    with SessionLocal() as db:
        entitlement = db.scalar(
            select(Entitlement).where(Entitlement.user_id == int(user_id), Entitlement.kind == kind)
        )
        if not entitlement:
            entitlement = Entitlement(user_id=int(user_id), kind=kind)
            db.add(entitlement)
        entitlement.active = True
        entitlement.order_id = None
        entitlement.revoked_at = None
        db.commit()
        db.refresh(entitlement)
        activated_at = entitlement.updated_at.isoformat() if entitlement.updated_at else None
    return {"unlocked": True, "kind": kind, "activated_at": activated_at, "free": True}


def entitlement_status(user_id, kind=HR_DATABASE):
    with SessionLocal() as db:
        row = db.scalar(select(Entitlement).where(Entitlement.user_id == int(user_id), Entitlement.kind == kind))
    return {
        "unlocked": bool(row and row.active),
        "kind": kind,
        "activated_at": row.updated_at.isoformat() if row and row.active and row.updated_at else None,
    }


def latest_order(user_id):
    with SessionLocal() as db:
        order = db.scalar(
            select(PaymentOrder).where(PaymentOrder.user_id == int(user_id)).order_by(PaymentOrder.created_at.desc())
        )
        youpi_order = db.scalar(
            select(YoupiPaymentOrder).where(YoupiPaymentOrder.user_id == int(user_id)).order_by(YoupiPaymentOrder.created_at.desc())
        )
    if youpi_order and (not order or youpi_order.created_at > order.created_at):
        order = youpi_order
        provider = "youpi"
    else:
        provider = "stripe"
    if not order:
        return None
    return {
        "status": order.status,
        "amount_total": order.amount_total,
        "currency": order.currency,
        "paid_at": order.paid_at.isoformat() if order.paid_at else None,
        "provider": provider,
    }


def create_youpi_checkout(user_id, email, name=""):
    if not settings.youpi_enabled or not settings.youpi_api_url or not settings.youpi_merchant_id:
        raise BillingError("YouPI payments are not configured.")
    if has_entitlement(user_id):
        raise BillingError("The database is already unlocked.")
    order_id = f"JR-{int(user_id)}-{secrets.token_urlsafe(18)}"
    amount_paise = int(settings.stripe_unlock_amount)
    with SessionLocal() as db:
        db.add(YoupiPaymentOrder(order_id=order_id, user_id=int(user_id), amount_total=amount_paise,
                                 currency="INR", status="creating"))
        db.commit()
    payload = {
        "orderId": order_id,
        "amount": f"{amount_paise / 100:.2f}",
        "currency": "INR",
        "customer": {"name": name or "JobReach customer", "email": email},
        "description": "JobReach AI HR Database Unlock",
        "returnUrl": f"{settings.frontend_url.rstrip('/')}/unlock?youpi=return&order_id={order_id}",
        "metadata": {"purpose": HR_DATABASE, "user_id": str(int(user_id))},
    }
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    request = Request(
        f"{settings.youpi_api_url.rstrip('/')}/api/v1/payments", data=body, method="POST",
        headers={"Content-Type": "application/json", "X-Merchant-Id": settings.youpi_merchant_id,
                 "Idempotency-Key": order_id},
    )
    try:
        with urlopen(request, timeout=15) as response:
            result = json.loads(response.read().decode("utf-8"))
    except (HTTPError, URLError, TimeoutError, ValueError) as exc:
        with SessionLocal() as db:
            order = db.scalar(select(YoupiPaymentOrder).where(YoupiPaymentOrder.order_id == order_id))
            if order and order.status == "creating":
                order.status = "failed"
                db.commit()
        raise BillingError("YouPI could not create a checkout session. Please try again.") from exc
    if not isinstance(result, dict):
        result = {}
    checkout_url = result.get("checkoutUrl")
    payment_id = result.get("paymentId")
    if (not isinstance(checkout_url, str) or not checkout_url.startswith(("https://", "http://"))
            or not payment_id or result.get("orderId") != order_id):
        with SessionLocal() as db:
            order = db.scalar(select(YoupiPaymentOrder).where(YoupiPaymentOrder.order_id == order_id))
            if order and order.status == "creating":
                order.status = "failed"
                db.commit()
        raise BillingError("YouPI returned an invalid checkout response.")
    with SessionLocal() as db:
        order = db.scalar(select(YoupiPaymentOrder).where(YoupiPaymentOrder.order_id == order_id))
        if not order:
            raise BillingError("YouPI order could not be saved.")
        order.payment_id = str(payment_id)
        order.status = "pending"
        db.commit()
    return {"url": checkout_url, "order_id": order_id}


def handle_youpi_webhook(payload, signature_header):
    if not settings.youpi_enabled or not settings.youpi_webhook_secret:
        raise BillingError("YouPI webhook verification is not configured.")
    signature = (signature_header or "").strip()
    if signature.lower().startswith("sha256="):
        signature = signature[7:]
    expected = hmac.new(settings.youpi_webhook_secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    if not signature or not hmac.compare_digest(expected, signature.lower()):
        raise PaymentVerificationError("Invalid YouPI webhook signature.")
    try:
        event = json.loads(payload)
    except (TypeError, ValueError) as exc:
        raise PaymentVerificationError("Invalid YouPI webhook payload.") from exc
    if not isinstance(event, dict):
        raise PaymentVerificationError("Invalid YouPI webhook payload.")
    event_type = str(event.get("event") or "")
    order_id = str(event.get("orderId") or "")
    if not order_id:
        return {"ignored": True, "reason": "missing order id"}
    # No browser return, generic SUCCESS, or observer event is settlement proof.
    dedupe_id = "youpi:" + hashlib.sha256(payload).hexdigest()
    with SessionLocal() as db:
        if db.get(ProcessedWebhookEvent, dedupe_id):
            return {"duplicate": True, "type": event_type}
        order = db.scalar(select(YoupiPaymentOrder).where(YoupiPaymentOrder.order_id == order_id))
        if order and event_type == "RECONCILED" and event.get("method") == "UPI" and event.get("settlementState") == "RECONCILED":
            amount_paise = event.get("amountPaise")
            try:
                amount_paise = int(amount_paise)
            except (TypeError, ValueError):
                amount_paise = -1
            event_payment_id = str(event.get("paymentId") or "")
            if ((not order.payment_id or event_payment_id == str(order.payment_id))
                    and amount_paise == order.amount_total
                    and str(event.get("currency") or "").upper() == "INR"):
                now = datetime.now(timezone.utc)
                order.status = "paid"
                order.payment_id = event_payment_id or order.payment_id
                order.paid_at = now
                entitlement = db.scalar(select(Entitlement).where(
                    Entitlement.user_id == order.user_id, Entitlement.kind == HR_DATABASE
                ))
                if not entitlement:
                    entitlement = Entitlement(user_id=order.user_id, kind=HR_DATABASE)
                    db.add(entitlement)
                entitlement.active = True
                entitlement.order_id = None
                entitlement.revoked_at = None
        elif order and event_type in {"FAILED", "EXPIRED", "CANCELLED", "MANUAL_REVIEW"}:
            order.status = event_type.lower()
        db.add(ProcessedWebhookEvent(event_id=dedupe_id, event_type=f"youpi:{event_type}"))
        db.commit()
    return {"processed": True, "type": event_type}


def create_checkout_session(user_id, email, idempotency_key: str | None = None):
    if has_entitlement(user_id):
        raise BillingError("The database is already unlocked.")
    stripe = _client()
    base_url = settings.frontend_url.rstrip("/")

    # Generate idempotency key if not provided
    if not idempotency_key:
        import secrets
        idempotency_key = f"jobreach_unlock_{user_id}_{secrets.token_urlsafe(16)}"

    session = stripe.checkout.Session.create(
        mode="payment",
        client_reference_id=str(user_id),
        customer_email=email,
        line_items=_line_items(),
        metadata={"user_id": str(user_id), "purpose": HR_DATABASE},
        success_url=f"{base_url}/?unlock=success&session_id={{CHECKOUT_SESSION_ID}}",
        cancel_url=f"{base_url}/?unlock=cancel",
        idempotency_key=idempotency_key,
    )
    session_id = str(_value(session, "id"))
    with SessionLocal() as db:
        order = db.scalar(select(PaymentOrder).where(PaymentOrder.stripe_session_id == session_id))
        if not order:
            order = PaymentOrder(user_id=int(user_id), stripe_session_id=session_id)
            db.add(order)
        order.user_id = int(user_id)
        if order.status in (None, "", "pending"):
            order.status = "pending"
        order.amount_total = int(_value(session, "amount_total", 0) or 0)
        order.currency = str(_value(session, "currency", "") or "").lower()
        db.commit()
    return {"url": str(_value(session, "url")), "session_id": session_id, "idempotency_key": idempotency_key}


def verify_webhook(payload, signature_header):
    if not settings.stripe_webhook_secret:
        raise BillingError("Webhook verification is not configured.")
    stripe = _client()
    try:
        return stripe.Webhook.construct_event(payload, signature_header, settings.stripe_webhook_secret)
    except Exception as exc:
        raise PaymentVerificationError("Invalid webhook signature or payload.") from exc


def _user_id_from_session(session):
    metadata = _value(session, "metadata") or {}
    raw = _value(metadata, "user_id") or _value(session, "client_reference_id")
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def handle_webhook(payload, signature_header):
    event = verify_webhook(payload, signature_header)
    event_id = str(_value(event, "id") or "")
    event_type = str(_value(event, "type") or "")
    data = _value(event, "data") or {}
    obj = _value(data, "object") or {}
    now = datetime.now(timezone.utc)

    with SessionLocal() as db:
        if event_id and db.get(ProcessedWebhookEvent, event_id):
            return {"duplicate": True, "type": event_type}

        # Handle all payment success events
        if event_type in PAID_EVENTS or event_type == "payment_intent.succeeded":
            # For checkout.session.completed, check payment_status
            # For payment_intent.succeeded, payment is confirmed
            payment_status = str(_value(obj, "payment_status") or "")
            if event_type != "payment_intent.succeeded" and payment_status and payment_status != "paid":
                return {"ignored": True, "type": event_type, "reason": "payment is not complete"}

            user_id = _user_id_from_session(obj)
            if not user_id:
                # Try to get from payment_intent metadata for payment_intent.succeeded
                pi_metadata = _value(obj, "metadata") or {}
                user_id_str = _value(pi_metadata, "user_id") or _value(pi_metadata, "client_reference_id")
                try:
                    user_id = int(user_id_str) if user_id_str else None
                except (TypeError, ValueError):
                    user_id = None

            session_id = str(_value(obj, "id") or "")  # checkout session id for checkout events
            payment_intent_id = str(_value(obj, "payment_intent") or "")  # payment intent id
            # For payment_intent.succeeded events, obj.id IS the payment intent id
            if event_type == "payment_intent.succeeded" and not payment_intent_id:
                payment_intent_id = session_id
                session_id = ""

            if not user_id:
                return {"ignored": True, "type": event_type, "reason": "missing user"}

            # Find or create order by session_id or payment_intent_id
            order = None
            if session_id:
                order = db.scalar(select(PaymentOrder).where(PaymentOrder.stripe_session_id == session_id))
            if not order and payment_intent_id:
                order = db.scalar(select(PaymentOrder).where(PaymentOrder.stripe_payment_intent_id == payment_intent_id))

            if not order:
                order = PaymentOrder(
                    user_id=user_id,
                    stripe_session_id=session_id if session_id else None,
                    stripe_payment_intent_id=payment_intent_id if payment_intent_id else None,
                )
                db.add(order)

            order.user_id = user_id
            if session_id:
                order.stripe_session_id = session_id
            if payment_intent_id:
                order.stripe_payment_intent_id = payment_intent_id
            order.amount_total = int(_value(obj, "amount_total") or 0)
            order.currency = str(_value(obj, "currency") or "").lower()
            order.status = "paid"
            order.paid_at = now
            db.flush()
            entitlement = db.scalar(
                select(Entitlement).where(Entitlement.user_id == user_id, Entitlement.kind == HR_DATABASE)
            )
            if not entitlement:
                entitlement = Entitlement(user_id=user_id, kind=HR_DATABASE)
                db.add(entitlement)
            entitlement.active = True
            entitlement.order_id = order.id
            entitlement.revoked_at = None

        elif event_type == "charge.refunded" and _value(obj, "refunded") is True:
            payment_intent = str(_value(obj, "payment_intent") or "")
            order = db.scalar(
                select(PaymentOrder).where(PaymentOrder.stripe_payment_intent_id == payment_intent)
            ) if payment_intent else None
            if order:
                order.status = "refunded"
                entitlement = db.scalar(
                    select(Entitlement).where(Entitlement.user_id == order.user_id, Entitlement.kind == HR_DATABASE)
                )
                if entitlement:
                    entitlement.active = False
                    entitlement.revoked_at = now

        if event_id:
            db.add(ProcessedWebhookEvent(event_id=event_id, event_type=event_type))
        db.commit()

    return {"processed": True, "type": event_type}
