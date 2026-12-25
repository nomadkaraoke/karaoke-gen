"""Refund counts per customer for the admin users pages (store + Stripe)."""
import sys

import pytest
from google.cloud import firestore_v1

from backend.services.refund_stats import refund_stats_by_email, refund_stats_for
from backend.tests.test_revenuecat_webhook import (  # noqa: F401  (fixtures)
    EMAIL, _event, _post, _seed_user, client, db, referral, service, user_service,
)


def _stripe(db, doc_id, email=EMAIL, **over):  # noqa: F811
    db.collection("stripe_payments").document(doc_id).set({
        "customer_email": email, "amount_total": 1000, "credits_granted": 5, "refund_amount": 1000,
        "status": "refunded", "is_test": False, **over,
    })


def _refund_event(**over):
    return _event(type="CANCELLATION", cancel_reason="CUSTOMER_SUPPORT", price=-23.99, **over)


def test_replayed_store_refund_counts_once(client, db):  # noqa: F811
    _seed_user(db)
    _post(client, _event())
    for _ in range(3):
        assert _post(client, _refund_event()).status_code == 200
    stats = refund_stats_for(db, EMAIL)
    assert (stats.refund_count, stats.refunded_credits, stats.repeat_refunder) == (1, 3, False)


def test_store_and_stripe_refunds_add_up_and_flag(client, db):  # noqa: F811
    _seed_user(db)
    _post(client, _event())
    _post(client, _refund_event())
    _stripe(db, "cs_1")
    _stripe(db, "cs_2", refund_amount=0, status="succeeded")
    stats = refund_stats_for(db, EMAIL.upper())
    assert (stats.refund_count, stats.refunded_credits, stats.repeat_refunder) == (2, 8, True)


def test_partial_refund_counts_the_matching_share_of_credits(db):  # noqa: F811
    _stripe(db, "cs_1", refund_amount=500, status="partially_refunded")
    stats = refund_stats_for(db, EMAIL)
    assert (stats.refund_count, stats.refunded_credits) == (1, 2)


def test_test_payments_and_unmatched_purchases_are_left_out(db):  # noqa: F811
    _stripe(db, "cs_1", is_test=True)
    _stripe(db, "cs_2", email="")
    assert refund_stats_by_email(db) == {}


def test_customer_without_refunds(db):  # noqa: F811
    stats = refund_stats_for(db, EMAIL)
    assert (stats.refund_count, stats.refunded_credits, stats.repeat_refunder) == (0, 0, False)


class TestAdminEndpoints:
    @pytest.fixture
    def admin(self, db, user_service, monkeypatch):  # noqa: F811
        from fastapi import FastAPI
        from fastapi.testclient import TestClient

        from backend.api.dependencies import require_admin
        from backend.api.routes import users as users_routes
        from backend.services.user_service import get_user_service
        from backend.tests.test_kjbox_partner_api import FakeQuery

        # Other test modules leave a MagicMock here; the routes import FieldFilter from it.
        monkeypatch.setitem(sys.modules, "google.cloud.firestore_v1", firestore_v1)
        # The fake has no ordering; both pages only order what they show.
        monkeypatch.setattr(FakeQuery, "order_by", lambda self, *a, **k: self, raising=False)
        app = FastAPI()
        app.include_router(users_routes.router, prefix="/api")
        app.dependency_overrides[require_admin] = lambda: ("admin@nomadkaraoke.com", None, 1)
        app.dependency_overrides[get_user_service] = lambda: user_service
        return TestClient(app)

    def test_list_and_detail_show_refunds(self, admin, db):  # noqa: F811
        _seed_user(db, credits=-1, is_active=True)
        db.collection("gen_users").document("ok@example.com").set(
            {"email": "ok@example.com", "credits": 1, "is_active": True})
        _stripe(db, "cs_1")
        _stripe(db, "cs_2")

        rows = {u["email"]: u for u in admin.get("/api/users/admin/users").json()["users"]}
        assert rows[EMAIL]["refund_count"] == 2
        assert rows[EMAIL]["refunded_credits"] == 10
        assert rows[EMAIL]["repeat_refunder"] is True
        assert rows["ok@example.com"]["refund_count"] == 0
        assert rows["ok@example.com"]["repeat_refunder"] is False

        detail = admin.get(f"/api/users/admin/users/{EMAIL}/detail").json()
        assert (detail["refund_count"], detail["refunded_credits"], detail["repeat_refunder"]) == (2, 10, True)
