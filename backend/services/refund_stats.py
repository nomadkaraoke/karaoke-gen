"""How many purchases each customer had refunded, for the admin users pages.

Counted from the payment records (``stripe_payments`` and ``store_payments``),
one document per purchase, instead of a counter on the user: a replayed refund
webhook rewrites the same document, so it can never count twice. Several
partial refunds of one Stripe payment are one refund.

``refunded_credits`` is how many credits the refunded purchases had bought (for
a partial refund, the matching share, rounded down). It is not a balance change:
store refunds and refunds issued from the admin payments page take credits back,
a refund issued in the Stripe dashboard does not.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional

from google.cloud.firestore_v1 import FieldFilter

from backend.services.stripe_admin_service import REVENUE_COLLECTIONS

REPEAT_REFUND_THRESHOLD = 2


@dataclass
class RefundStats:
    refund_count: int = 0
    refunded_credits: int = 0

    @property
    def repeat_refunder(self) -> bool:
        return self.refund_count >= REPEAT_REFUND_THRESHOLD

    def as_fields(self) -> dict:
        return {
            "refund_count": self.refund_count,
            "refunded_credits": self.refunded_credits,
            "repeat_refunder": self.repeat_refunder,
        }


def _refunded_credits(payment: dict) -> int:
    credits = int(payment.get("credits_granted") or 0)
    total = int(payment.get("amount_total") or 0)
    refunded = int(payment.get("refund_amount") or 0)
    if total <= 0 or refunded >= total:
        return credits
    return credits * refunded // total


def refund_stats_by_email(db, email: Optional[str] = None) -> Dict[str, RefundStats]:
    """Refund stats keyed by lower-case email, for everyone or just ``email``.

    Test and sandbox payments, and purchases not matched to an account, are left out.
    """
    stats: Dict[str, RefundStats] = {}
    for name in REVENUE_COLLECTIONS:
        # One single-field filter each, so no composite index is needed.
        if email:
            query = db.collection(name).where(filter=FieldFilter("customer_email", "==", email.lower()))
        else:
            query = db.collection(name).where(filter=FieldFilter("refund_amount", ">=", 1))
        for doc in query.stream():
            payment = doc.to_dict()
            customer = (payment.get("customer_email") or "").lower()
            if not customer or payment.get("is_test") or not (payment.get("refund_amount") or 0) > 0:
                continue
            entry = stats.setdefault(customer, RefundStats())
            entry.refund_count += 1
            entry.refunded_credits += _refunded_credits(payment)
    return stats


def refund_stats_for(db, email: str) -> RefundStats:
    return refund_stats_by_email(db, email).get(email.lower(), RefundStats())
