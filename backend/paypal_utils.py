import os
import requests
from fastapi import HTTPException

PAYPAL_CLIENT_ID = os.getenv("PAYPAL_CLIENT_ID")
PAYPAL_CLIENT_SECRET = os.getenv("PAYPAL_CLIENT_SECRET")
# Sandbox for testing, Live for production. User should set PAYPAL_MODE=live in prod
PAYPAL_MODE = os.getenv("PAYPAL_MODE", "sandbox") 

BASE_URL = "https://api-m.sandbox.paypal.com" if PAYPAL_MODE == "sandbox" else "https://api-m.paypal.com"

def get_paypal_access_token():
    if not PAYPAL_CLIENT_ID or not PAYPAL_CLIENT_SECRET:
         raise HTTPException(status_code=500, detail="PayPal credentials not configured")

    url = f"{BASE_URL}/v1/oauth2/token"
    headers = {
        "Accept": "application/json",
        "Accept-Language": "en_US"
    }
    data = {
        "grant_type": "client_credentials"
    }
    
    try:
        response = requests.post(
            url, 
            auth=(PAYPAL_CLIENT_ID, PAYPAL_CLIENT_SECRET), 
            headers=headers, 
            data=data
        )
        response.raise_for_status()
        return response.json()["access_token"]
    except Exception as e:
        print(f"Error getting PayPal token: {e}")
        try:
             print(f"Response: {response.text}")
        except:
             pass
        raise HTTPException(status_code=500, detail="Failed to communicate with payment provider")

def verify_subscription(subscription_id: str):
    access_token = get_paypal_access_token()
    url = f"{BASE_URL}/v1/billing/subscriptions/{subscription_id}"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {access_token}"
    }
    
    try:
        response = requests.get(url, headers=headers)
        response.raise_for_status()
        return response.json()
    except Exception as e:
         print(f"Error verifying subscription: {e}")
         raise HTTPException(status_code=400, detail="Invalid subscription ID")

def get_subscription_transactions(subscription_id: str) -> list:
    """Fetch the transaction history for a subscription.
    Returns a list of completed transaction dicts, each with:
      id, status, amount_value, amount_currency, time
    """
    access_token = get_paypal_access_token()
    # PayPal API: list transactions for a subscription
    url = f"{BASE_URL}/v1/billing/subscriptions/{subscription_id}/transactions"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {access_token}",
    }
    # Query the last 30 days of transactions
    from datetime import datetime, timedelta
    end = datetime.utcnow()
    start = end - timedelta(days=30)
    params = {
        "start_time": start.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
        "end_time": end.strftime("%Y-%m-%dT%H:%M:%S.000Z"),
    }
    try:
        resp = requests.get(url, headers=headers, params=params)
        resp.raise_for_status()
        data = resp.json()
        txns = []
        for t in data.get("transactions", []):
            txns.append({
                "id": t.get("id"),
                "status": t.get("status"),
                "amount_value": t.get("amount_with_breakdown", {}).get("gross_amount", {}).get("value", "0.00"),
                "amount_currency": t.get("amount_with_breakdown", {}).get("gross_amount", {}).get("currency_code", "USD"),
                "time": t.get("time"),
            })
        return txns
    except Exception as e:
        print(f"Error fetching subscription transactions for {subscription_id}: {e}")
        return []


def verify_webhook_signature(request_headers, raw_body, webhook_id):
    """
    Verify PayPal Webhook Signature.
    """
    access_token = get_paypal_access_token()
    url = f"{BASE_URL}/v1/notifications/verify-webhook-signature"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {access_token}"
    }
    
    payload = {
        "auth_algo": request_headers.get("paypal-auth-algo"),
        "cert_url": request_headers.get("paypal-cert-url"),
        "transmission_id": request_headers.get("paypal-transmission-id"),
        "transmission_sig": request_headers.get("paypal-transmission-sig"),
        "transmission_time": request_headers.get("paypal-transmission-time"),
        "webhook_id": webhook_id,
        "webhook_event": raw_body # The raw JSON body as verified
    }
    
    try:
        response = requests.post(url, headers=headers, json=payload)
        response.raise_for_status()
        result = response.json()
        return result.get("verification_status") == "SUCCESS"
    except Exception as e:
        print(f"Signature verification failed: {e}")
        return False

def cancel_subscription(subscription_id: str, reason: str = "Resubscribed or Upgraded"):
    access_token = get_paypal_access_token()
    url = f"{BASE_URL}/v1/billing/subscriptions/{subscription_id}/cancel"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {access_token}"
    }
    data = {
        "reason": reason
    }
    
    try:
        response = requests.post(url, headers=headers, json=data)
        # 204 No Content means success
        if response.status_code == 204:
            return True
        elif response.status_code == 422:
             # Already cancelled or invalid state, considered success for our purpose
             return True
        
        response.raise_for_status()
        return True
    except Exception as e:
         print(f"Error cancelling subscription {subscription_id}: {e}")
         return False


def get_subscription_status(subscription_id: str) -> dict:
    """Get subscription status summary for diagnostics.
    Returns { status, plan_id, next_billing_time, last_payment, outstanding_balance }."""
    details = verify_subscription(subscription_id)
    billing_info = details.get("billing_info", {})
    last_payment = billing_info.get("last_payment", {})
    outstanding = billing_info.get("outstanding_balance", {})
    return {
        "status": details.get("status"),  # ACTIVE, SUSPENDED, CANCELLED, EXPIRED
        "plan_id": details.get("plan_id"),
        "next_billing_time": billing_info.get("next_billing_time"),
        "last_payment_amount": last_payment.get("amount", {}).get("value"),
        "last_payment_time": last_payment.get("time"),
        "outstanding_balance": outstanding.get("value", "0.00"),
        "failed_payments_count": billing_info.get("failed_payments_count", 0),
    }


# ─── Credits: PayPal Orders (one-time payments) ────────────────────

def create_credit_order(amount: float, description: str, custom_id: str, origin: str = "") -> dict:
    """Create a PayPal order for a one-time credit purchase.
    Returns { id, approval_url }."""
    access_token = get_paypal_access_token()
    url = f"{BASE_URL}/v2/checkout/orders"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {access_token}",
    }
    base_url = origin or os.getenv("FRONTEND_URL", "https://simple2world.com")
    payload = {
        "intent": "CAPTURE",
        "purchase_units": [
            {
                "amount": {
                    "currency_code": "USD",
                    "value": f"{amount:.2f}",
                },
                "description": description,
                "custom_id": custom_id,
            }
        ],
        "application_context": {
            "brand_name": "ProDraft",
            "landing_page": "NO_PREFERENCE",
            "user_action": "PAY_NOW",
            "return_url": f"{base_url}/pricing?credits=success",
            "cancel_url": f"{base_url}/pricing?credits=cancel",
        },
    }
    try:
        resp = requests.post(url, headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()

        approval_url = ""
        for link in data.get("links", []):
            if link.get("rel") == "approve":
                approval_url = link["href"]
                break

        return {"id": data["id"], "approval_url": approval_url}
    except Exception as e:
        print(f"Error creating PayPal order: {e}")
        raise HTTPException(status_code=500, detail="Failed to create payment order")


def capture_credit_order(order_id: str) -> dict:
    """Capture a previously approved PayPal order."""
    access_token = get_paypal_access_token()
    url = f"{BASE_URL}/v2/checkout/orders/{order_id}/capture"
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {access_token}",
    }
    try:
        resp = requests.post(url, headers=headers)
        resp.raise_for_status()
        return resp.json()
    except Exception as e:
        print(f"Error capturing PayPal order {order_id}: {e}")
        raise HTTPException(status_code=400, detail="Failed to capture payment")


# ─── Commission Payouts ────────────────────────────────────────

def send_payout(receiver_email: str, amount_usd: float, note: str, sender_item_id: str) -> dict:
    """
    PayPal Payouts API: send a payment to a PayPal email address.
    Docs: https://developer.paypal.com/docs/api/payments.payouts-batch/v1/
    """
    access_token = get_paypal_access_token()
    url = f"{BASE_URL}/v1/payments/payouts"

    payload = {
        "sender_batch_header": {
            "sender_batch_id": sender_item_id,
            "email_subject": "You have a payout!",
            "email_message": "Your referral commission has been paid out.",
        },
        "items": [
            {
                "recipient_type": "EMAIL",
                "amount": {
                    "value": f"{amount_usd:.2f}",
                    "currency": "USD",
                },
                "receiver": receiver_email,
                "note": note,
                "sender_item_id": sender_item_id,
            }
        ],
    }

    try:
        resp = requests.post(url, json=payload, headers={
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
        })
        resp.raise_for_status()
        return resp.json()
    except Exception as e:
        print(f"Error sending PayPal payout to {receiver_email}: {e}")
        try:
            print(f"Payout response: {resp.text}")
        except Exception:
            pass
        raise
