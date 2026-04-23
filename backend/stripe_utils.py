"""
Stripe utility module — parallel to paypal_utils.py.
Provides helpers for Checkout Sessions (payment & subscription),
customer management, subscription lifecycle, and webhook verification.
"""
import json
import stripe
import os
from fastapi import HTTPException

stripe.api_key = os.getenv("STRIPE_SECRET_KEY")
STRIPE_WEBHOOK_SECRET = os.getenv("STRIPE_WEBHOOK_SECRET")


# ── Customer Management ──

def get_or_create_customer(user) -> str:
    """Get or create a Stripe Customer. Returns customer_id.
    Caller is responsible for db.commit() after this call."""
    if user.stripe_customer_id:
        return user.stripe_customer_id
    customer = stripe.Customer.create(
        email=user.email,
        name=user.mobile or user.email,
        metadata={"user_id": str(user.id)},
    )
    user.stripe_customer_id = customer.id
    return customer.id


# ── One-time Payment (Checkout Session - payment mode) ──

def create_checkout_session_payment(
    customer_id: str,
    amount_cents: int,
    description: str,
    metadata: dict,
    success_url: str,
    cancel_url: str,
    receipt_email: str = None,
) -> dict:
    """Create a one-time payment Checkout Session using dynamic price_data.
    This means admin price changes in the DB take effect immediately without
    touching the Stripe Dashboard."""
    params = dict(
        customer=customer_id,
        mode="payment",
        line_items=[{
            "price_data": {
                "currency": "usd",
                "unit_amount": amount_cents,
                "product_data": {
                    "name": description,
                },
            },
            "quantity": 1,
        }],
        metadata=metadata,
        success_url=success_url,
        cancel_url=cancel_url,
    )
    if receipt_email:
        params["payment_intent_data"] = {"receipt_email": receipt_email}
    session = stripe.checkout.Session.create(**params)
    return {"session_id": session.id, "url": session.url}


# ── Subscription (Checkout Session - subscription mode) ──

def create_checkout_session_subscription(
    customer_id: str,
    price_id: str,
    metadata: dict,
    success_url: str,
    cancel_url: str,
    coupon_id: str = None,
    receipt_email: str = None,
) -> dict:
    """Create a subscription Checkout Session.
    Subscriptions require a predefined Price object on Stripe Dashboard."""
    params = dict(
        customer=customer_id,
        mode="subscription",
        line_items=[{"price": price_id, "quantity": 1}],
        metadata=metadata,
        success_url=success_url,
        cancel_url=cancel_url,
    )
    if coupon_id:
        params["discounts"] = [{"coupon": coupon_id}]
    if receipt_email:
        params["subscription_data"] = {"metadata": {"receipt_email": receipt_email}}

    session = stripe.checkout.Session.create(**params)
    return {"session_id": session.id, "url": session.url}


# ── Subscription Management ──

def cancel_subscription(subscription_id: str) -> bool:
    """Cancel subscription at period end."""
    stripe.Subscription.modify(
        subscription_id,
        cancel_at_period_end=True,
    )
    return True


def get_subscription(subscription_id: str) -> dict:
    """Retrieve subscription details as plain dict."""
    sub = stripe.Subscription.retrieve(subscription_id)
    return json.loads(json.dumps(sub.to_dict(), default=str))


# ── Webhook Signature Verification ──

def verify_webhook(payload: bytes, sig_header: str) -> dict:
    """Verify Stripe Webhook signature. Returns plain dict (not StripeObject)
    so that all .get() calls work regardless of SDK version."""
    try:
        # Validate signature (raises on failure)
        stripe.Webhook.construct_event(
            payload, sig_header, STRIPE_WEBHOOK_SECRET
        )
        # Return plain dict for compatibility with .get() calls
        return json.loads(payload)
    except stripe.error.SignatureVerificationError:
        raise HTTPException(status_code=400, detail="Invalid webhook signature")
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Webhook error: {str(e)}")
