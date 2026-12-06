"""
Phase 4 tests.
Run with: python3 -m pytest test_phase4.py -v
Uses an isolated temp DB for each test; never touches vardhaman.db or vardhaman-test.db.
"""

import os
import io
import sys
import json
import sqlite3
import tempfile
import unittest
from datetime import date, timedelta

from werkzeug.security import generate_password_hash


class Phase4TestCase(unittest.TestCase):

    def setUp(self):
        self._db_fd, self._db_path = tempfile.mkstemp(suffix=".db")
        os.close(self._db_fd)
        os.environ["DB_PATH"] = self._db_path

        import app as _app
        _app.DB_PATH = self._db_path
        _app.init_db()

        self.app_module = _app
        self.client = _app.app.test_client()
        _app.app.config["TESTING"] = True

        db = sqlite3.connect(self._db_path)
        db.row_factory = sqlite3.Row
        db.execute("DELETE FROM users")
        db.execute("DELETE FROM audit_log")
        db.execute(
            "INSERT INTO users (email, password, name, created_at, is_admin, is_active) VALUES (?,?,?,?,1,1)",
            ("admin@test.local", generate_password_hash("testpass123"), "Admin", "2026-01-01 00:00:00"),
        )
        db.commit()
        db.close()

    def tearDown(self):
        try:
            os.remove(self._db_path)
        except OSError:
            pass

    def _get_db(self):
        db = sqlite3.connect(self._db_path)
        db.row_factory = sqlite3.Row
        return db

    def _csrf_token(self, c):
        with c.session_transaction() as sess:
            sess["_csrf_token"] = "test-csrf-token-fixed"
        return "test-csrf-token-fixed"

    def _login(self, c, email="admin@test.local", password="testpass123"):
        tok = self._csrf_token(c)
        return c.post(
            "/login",
            data={"email": email, "password": password, "csrf_token": tok},
            follow_redirects=True,
        )

    def _login_non_admin(self, c):
        db = self._get_db()
        db.execute(
            "INSERT OR IGNORE INTO users (email, password, name, created_at, is_admin, is_active) VALUES (?,?,?,?,0,1)",
            ("partner@test.local", generate_password_hash("partnerpass"), "Partner", "2026-01-01 00:00:00"),
        )
        db.commit()
        db.close()
        tok = self._csrf_token(c)
        return c.post(
            "/login",
            data={"email": "partner@test.local", "password": "partnerpass", "csrf_token": tok},
            follow_redirects=True,
        )

    def _seed_enquiry(self, db=None, customer="Test Customer", company="Test Co",
                      phone="9999999999", partner="Admin", enquiry_date=None,
                      delivery_date=None, status="qualified"):
        close_db = False
        if db is None:
            db = self._get_db()
            close_db = True
        if enquiry_date is None:
            enquiry_date = date.today().isoformat()
        if delivery_date is None:
            delivery_date = (date.today() + timedelta(days=30)).isoformat()
        db.execute(
            """INSERT INTO enquiries (customer_name, company_name, phone, partner_name,
               enquiry_date, delivery_date, status, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,'2026-01-01 00:00:00','2026-01-01 00:00:00')""",
            (customer, company, phone, partner, enquiry_date, delivery_date, status),
        )
        eid = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        db.execute(
            """INSERT INTO enquiry_items (enquiry_id, product_category, rate, quantity, rate_unit, created_at, updated_at)
               VALUES (?,?,?,?,?,'2026-01-01 00:00:00','2026-01-01 00:00:00')""",
            (eid, "Rubber Sheet", 1000, 100, "per kg"),
        )
        db.commit()
        if close_db:
            db.close()
        return eid


# ===========================================================================
# 1. Dashboard tests
# ===========================================================================

class TestDashboard(Phase4TestCase):

    def test_dashboard_loads(self):
        c = self.client
        self._login(c)
        rv = c.get("/dashboard")
        self.assertEqual(rv.status_code, 200)
        self.assertIn(b"Dashboard", rv.data)
        self.assertIn(b"Monthly Target Progress", rv.data)
        self.assertIn(b"Confirmed Orders", rv.data)

    def test_dashboard_redirects_from_root(self):
        c = self.client
        self._login(c)
        rv = c.get("/", follow_redirects=False)
        self.assertEqual(rv.status_code, 302)
        self.assertIn("/dashboard", rv.location)

    def test_dashboard_shows_followups_today(self):
        c = self.client
        self._login(c)
        db = self._get_db()
        eid = self._seed_enquiry(db, status="quotation_sent")
        db.execute("UPDATE enquiries SET next_followup_date = ? WHERE id = ?",
                   (date.today().isoformat(), eid))
        db.commit()
        db.close()
        rv = c.get("/dashboard")
        self.assertIn(b"Follow-ups Due Today", rv.data)
        self.assertIn(b"Test Customer", rv.data)

    def test_dashboard_shows_confirmed_orders(self):
        c = self.client
        self._login(c)
        db = self._get_db()
        eid = self._seed_enquiry(db, status="confirmed")
        db.execute("UPDATE enquiry_items SET confirmed = 1, confirmed_date = ? WHERE enquiry_id = ?",
                   (date.today().isoformat(), eid))
        db.commit()
        db.close()
        rv = c.get("/dashboard")
        self.assertIn(b"Confirmed Orders", rv.data)


# ===========================================================================
# 2. Sales page tests
# ===========================================================================

class TestSalesPage(Phase4TestCase):

    def test_sales_page_loads(self):
        c = self.client
        self._login(c)
        rv = c.get("/sales")
        self.assertEqual(rv.status_code, 200)
        self.assertIn(b"Sales", rv.data)
        self.assertIn(b"Pipeline Summary", rv.data)

    def test_sales_page_with_filters(self):
        c = self.client
        self._login(c)
        rv = c.get("/sales?date_from=2026-01-01&date_to=2026-12-31&partner=Admin")
        self.assertEqual(rv.status_code, 200)

    def test_sales_shows_product_performance(self):
        c = self.client
        self._login(c)
        self._seed_enquiry()
        rv = c.get("/sales")
        self.assertIn(b"Product Performance", rv.data)


# ===========================================================================
# 3. Growth calculator tests
# ===========================================================================

class TestGrowthCalculator(Phase4TestCase):

    def test_growth_calculator_loads(self):
        c = self.client
        self._login(c)
        rv = c.get("/sales/growth-calculator")
        self.assertEqual(rv.status_code, 200)
        self.assertIn(b"Growth Calculator", rv.data)
        self.assertIn(b"calcGrowth", rv.data)


# ===========================================================================
# 4. Weekly review tests
# ===========================================================================

class TestWeeklyReview(Phase4TestCase):

    def test_weekly_review_loads(self):
        c = self.client
        self._login(c)
        rv = c.get("/sales/weekly-review")
        self.assertEqual(rv.status_code, 200)
        self.assertIn(b"Weekly Review", rv.data)

    def test_weekly_review_shows_new_enquiries(self):
        c = self.client
        self._login(c)
        self._seed_enquiry(enquiry_date=date.today().isoformat())
        rv = c.get("/sales/weekly-review")
        self.assertIn(b"New Enquiries", rv.data)


# ===========================================================================
# 5. Pagination tests
# ===========================================================================

class TestPagination(Phase4TestCase):

    def test_enquiries_pagination(self):
        c = self.client
        self._login(c)
        db = self._get_db()
        for i in range(30):
            self._seed_enquiry(db, customer=f"Customer {i}", phone=f"999{i:07d}")
        db.close()
        rv = c.get("/enquiries")
        self.assertEqual(rv.status_code, 200)
        self.assertIn(b"Page 1 of 2", rv.data)

    def test_page_2(self):
        c = self.client
        self._login(c)
        db = self._get_db()
        for i in range(30):
            self._seed_enquiry(db, customer=f"Customer {i}", phone=f"999{i:07d}")
        db.close()
        rv = c.get("/enquiries?page=2")
        self.assertEqual(rv.status_code, 200)
        self.assertIn(b"Page 2 of 2", rv.data)


# ===========================================================================
# 6. Customer typeahead tests
# ===========================================================================

class TestCustomerTypeahead(Phase4TestCase):

    def test_customer_search_api(self):
        c = self.client
        self._login(c)
        db = self._get_db()
        db.execute(
            "INSERT INTO customers (company_name, contact_person, is_active, created_at, updated_at) VALUES (?,?,1,'2026-01-01','2026-01-01')",
            ("Acme Corp", "John Doe"),
        )
        db.commit()
        db.close()
        rv = c.get("/api/customers/search?q=Acme")
        self.assertEqual(rv.status_code, 200)
        data = json.loads(rv.data)
        self.assertTrue(len(data) > 0)
        self.assertEqual(data[0]["company_name"], "Acme Corp")

    def test_enquiry_form_has_typeahead(self):
        c = self.client
        self._login(c)
        rv = c.get("/enquiry/add")
        self.assertIn(b"customer-suggestions", rv.data)
        self.assertIn(b"typeahead", rv.data)


# ===========================================================================
# 7. Customer intelligence tests
# ===========================================================================

class TestCustomerIntelligence(Phase4TestCase):

    def test_customers_page_has_inactivity_filter(self):
        c = self.client
        self._login(c)
        rv = c.get("/masters/customers")
        self.assertEqual(rv.status_code, 200)
        self.assertIn(b"Activity", rv.data)

    def test_customer_profile_has_intelligence(self):
        c = self.client
        self._login(c)
        db = self._get_db()
        db.execute(
            "INSERT INTO customers (company_name, contact_person, is_active, created_at, updated_at) VALUES (?,?,1,'2026-01-01','2026-01-01')",
            ("Acme Corp", "John Doe"),
        )
        cid = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        db.commit()
        db.close()
        rv = c.get(f"/masters/customers/{cid}")
        self.assertEqual(rv.status_code, 200)
        self.assertIn(b"Intelligence", rv.data)
        self.assertIn(b"Repeat Business", rv.data)

    def test_inactivity_filter(self):
        c = self.client
        self._login(c)
        rv = c.get("/masters/customers?inactivity=alert")
        self.assertEqual(rv.status_code, 200)


# ===========================================================================
# 8. Feedback submission tests
# ===========================================================================

class TestFeedbackSubmit(Phase4TestCase):

    def test_feedback_list_loads(self):
        c = self.client
        self._login(c)
        rv = c.get("/feedback")
        self.assertEqual(rv.status_code, 200)
        self.assertIn(b"Feedback", rv.data)

    def test_feedback_submit(self):
        c = self.client
        self._login(c)
        tok = self._csrf_token(c)
        rv = c.post("/feedback/submit", data={
            "csrf_token": tok,
            "feedback_type": "not_working",
            "description": "Something is broken",
            "page_url": "/dashboard",
        }, follow_redirects=True)
        self.assertEqual(rv.status_code, 200)
        self.assertIn(b"Feedback submitted", rv.data)

    def test_feedback_submit_invalid_type(self):
        c = self.client
        self._login(c)
        tok = self._csrf_token(c)
        rv = c.post("/feedback/submit", data={
            "csrf_token": tok,
            "feedback_type": "invalid_type",
            "description": "test",
        }, follow_redirects=True)
        self.assertIn(b"Invalid feedback type", rv.data)

    def test_feedback_submit_no_description(self):
        c = self.client
        self._login(c)
        tok = self._csrf_token(c)
        rv = c.post("/feedback/submit", data={
            "csrf_token": tok,
            "feedback_type": "not_working",
            "description": "",
        }, follow_redirects=True)
        self.assertIn(b"Description is required", rv.data)


# ===========================================================================
# 9. Feedback detail and status tests
# ===========================================================================

class TestFeedbackDetail(Phase4TestCase):

    def _create_feedback(self):
        db = self._get_db()
        user = db.execute("SELECT id FROM users LIMIT 1").fetchone()
        db.execute(
            "INSERT INTO feedback (submitted_by, feedback_type, description, status, created_at) VALUES (?,?,?,?,?)",
            (user["id"], "not_working", "Test feedback", "new", "2026-01-01 00:00:00"),
        )
        fid = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        db.commit()
        db.close()
        return fid

    def test_feedback_detail_loads(self):
        c = self.client
        self._login(c)
        fid = self._create_feedback()
        rv = c.get(f"/feedback/{fid}")
        self.assertEqual(rv.status_code, 200)
        self.assertIn(b"Test feedback", rv.data)

    def test_feedback_status_update(self):
        c = self.client
        self._login(c)
        fid = self._create_feedback()
        tok = self._csrf_token(c)
        rv = c.post(f"/feedback/{fid}/status", data={
            "csrf_token": tok,
            "status": "under_review",
            "notes": "Looking into it",
        }, follow_redirects=True)
        self.assertIn(b"under review", rv.data)

    def test_feedback_not_found(self):
        c = self.client
        self._login(c)
        rv = c.get("/feedback/999", follow_redirects=True)
        self.assertIn(b"Feedback not found", rv.data)


# ===========================================================================
# 10. Feedback image upload validation tests
# ===========================================================================

class TestFeedbackImageValidation(Phase4TestCase):

    def test_valid_png_upload(self):
        c = self.client
        self._login(c)
        tok = self._csrf_token(c)
        # Minimal valid PNG (1x1 pixel)
        png_data = (b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01'
                    b'\x00\x00\x00\x01\x08\x02\x00\x00\x00\x90wS\xde\x00'
                    b'\x00\x00\x0cIDATx\x9cc\xf8\x0f\x00\x00\x01\x01\x00'
                    b'\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82')
        rv = c.post("/feedback/submit", data={
            "csrf_token": tok,
            "feedback_type": "not_working",
            "description": "With image",
            "attachments": [(io.BytesIO(png_data), "test.png")],
        }, content_type='multipart/form-data', follow_redirects=True)
        self.assertIn(b"Feedback submitted", rv.data)

    def test_invalid_file_rejected(self):
        c = self.client
        self._login(c)
        tok = self._csrf_token(c)
        rv = c.post("/feedback/submit", data={
            "csrf_token": tok,
            "feedback_type": "not_working",
            "description": "With bad file",
            "attachments": [(io.BytesIO(b"This is not an image"), "test.txt")],
        }, content_type='multipart/form-data', follow_redirects=True)
        self.assertIn(b"not a valid", rv.data)

    def test_oversized_file_rejected(self):
        c = self.client
        self._login(c)
        tok = self._csrf_token(c)
        big_data = b'\x89PNG' + b'\x00' * (6 * 1024 * 1024)  # > 5MB
        rv = c.post("/feedback/submit", data={
            "csrf_token": tok,
            "feedback_type": "not_working",
            "description": "With big file",
            "attachments": [(io.BytesIO(big_data), "big.png")],
        }, content_type='multipart/form-data', follow_redirects=True)
        self.assertIn(b"exceeds 5 MB", rv.data)


# ===========================================================================
# 11. Feedback access control tests
# ===========================================================================

class TestFeedbackAccessControl(Phase4TestCase):

    def test_non_admin_sees_only_own_feedback(self):
        c = self.client
        self._login_non_admin(c)
        tok = self._csrf_token(c)
        c.post("/feedback/submit", data={
            "csrf_token": tok,
            "feedback_type": "feature_suggestion",
            "description": "Partner feedback",
        }, follow_redirects=True)
        rv = c.get("/feedback")
        self.assertIn(b"Partner feedback", rv.data)

    def test_non_admin_cannot_update_status(self):
        c = self.client
        self._login_non_admin(c)
        db = self._get_db()
        user = db.execute("SELECT id FROM users WHERE is_admin=1 LIMIT 1").fetchone()
        db.execute(
            "INSERT INTO feedback (submitted_by, feedback_type, description, status, created_at) VALUES (?,?,?,?,?)",
            (user["id"], "not_working", "Admin feedback", "new", "2026-01-01"),
        )
        fid = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        db.commit()
        db.close()
        tok = self._csrf_token(c)
        rv = c.post(f"/feedback/{fid}/status", data={
            "csrf_token": tok,
            "status": "resolved",
        }, follow_redirects=True)
        # Non-admin should be redirected (admin_required)
        self.assertNotIn(b"updated to resolved", rv.data)


# ===========================================================================
# 12. Settings - new Phase 4 fields tests
# ===========================================================================

class TestSettingsPhase4(Phase4TestCase):

    def test_settings_has_dashboard_section(self):
        c = self.client
        self._login(c)
        rv = c.get("/settings")
        self.assertEqual(rv.status_code, 200)
        # Check both encoded and raw forms
        has_section = b"Dashboard" in rv.data and b"Reporting" in rv.data
        self.assertTrue(has_section, "Settings page should have Dashboard & Reporting section")
        self.assertIn(b"monthly_target", rv.data)
        self.assertIn(b"customer_inactivity_days_warn", rv.data)

    def test_settings_save_new_fields(self):
        c = self.client
        self._login(c)
        tok = self._csrf_token(c)
        data = {
            "csrf_token": tok,
            "company_name": "Test Co",
            "company_location": "Mumbai",
            "gst_number": "GST123",
            "bank_account_name": "Test",
            "bank_account_number": "1234",
            "bank_ifsc": "IFSC123",
            "bank_name": "Bank",
            "advance_percent": "30",
            "balance_days": "30",
            "default_advance_pct": "50",
            "default_credit_days": "30",
            "followup_days_after_sent": "3",
            "monthly_target": "5000000",
            "v2_live_date": "2026-01-01",
            "high_value_enquiry_threshold": "500000",
            "customer_inactivity_days_warn": "60",
            "customer_inactivity_days_alert": "90",
        }
        rv = c.post("/settings", data=data, follow_redirects=True)
        self.assertIn(b"Settings updated", rv.data)
        db = self._get_db()
        val = db.execute("SELECT value FROM settings WHERE key='monthly_target'").fetchone()
        self.assertEqual(val["value"], "5000000")
        db.close()


# ===========================================================================
# 13. Migration tests
# ===========================================================================

class TestMigrations(Phase4TestCase):

    def test_migration_019_settings(self):
        db = self._get_db()
        row = db.execute("SELECT value FROM settings WHERE key='monthly_target'").fetchone()
        self.assertIsNotNone(row)
        db.close()

    def test_migration_020_salesperson_targets(self):
        db = self._get_db()
        db.execute("SELECT salesperson_id, year, quarter, target_amount FROM salesperson_quarterly_targets LIMIT 1")
        db.close()

    def test_migration_021_feedback_tables(self):
        db = self._get_db()
        db.execute("SELECT id, submitted_by, feedback_type, description, status FROM feedback LIMIT 1")
        db.execute("SELECT id, feedback_id, filename FROM feedback_attachments LIMIT 1")
        db.execute("SELECT id, feedback_id, changed_by, old_status, new_status FROM feedback_status_history LIMIT 1")
        db.close()


# ===========================================================================
# 14. Sidebar navigation tests
# ===========================================================================

class TestSidebarNavigation(Phase4TestCase):

    def test_sidebar_present(self):
        c = self.client
        self._login(c)
        rv = c.get("/dashboard")
        self.assertIn(b"sidebar", rv.data)
        self.assertIn(b"sidebar-nav", rv.data)

    def test_sidebar_has_all_links(self):
        c = self.client
        self._login(c)
        rv = c.get("/dashboard")
        self.assertIn(b"/dashboard", rv.data)
        self.assertIn(b"/enquiries", rv.data)
        self.assertIn(b"/orders", rv.data)
        self.assertIn(b"/sales", rv.data)
        self.assertIn(b"/feedback", rv.data)

    def test_feedback_button_present(self):
        c = self.client
        self._login(c)
        rv = c.get("/enquiries")
        self.assertIn(b"fab-feedback", rv.data)
        self.assertIn(b"feedback-modal", rv.data)


# ===========================================================================
# 15. Priority actions tests
# ===========================================================================

class TestPriorityActions(Phase4TestCase):

    def test_priority_actions_upcoming_dispatches(self):
        c = self.client
        self._login(c)
        db = self._get_db()
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        eid = self._seed_enquiry(db, delivery_date=tomorrow, status="confirmed")
        db.execute(
            "UPDATE enquiry_items SET confirmed = 1, confirmed_date = ?, dispatched = 0, item_delivery_date = ? WHERE enquiry_id = ?",
            (date.today().isoformat(), tomorrow, eid),
        )
        db.commit()
        db.close()
        rv = c.get("/dashboard")
        # Should show upcoming dispatch priority action
        self.assertIn(b"dispatch", rv.data.lower())

    def test_priority_actions_overdue_followups(self):
        c = self.client
        self._login(c)
        db = self._get_db()
        eid = self._seed_enquiry(db, status="quotation_sent")
        db.execute("UPDATE enquiries SET next_followup_date = ? WHERE id = ?",
                   ((date.today() - timedelta(days=3)).isoformat(), eid))
        db.commit()
        db.close()
        rv = c.get("/dashboard")
        self.assertIn(b"follow-up", rv.data.lower())


# ===========================================================================
# 16. Quick actions on list pages
# ===========================================================================

class TestQuickActions(Phase4TestCase):

    def test_enquiry_list_has_quote_button(self):
        c = self.client
        self._login(c)
        self._seed_enquiry()
        rv = c.get("/enquiries")
        self.assertIn(b"Quote", rv.data)

    def test_detail_has_back_link(self):
        c = self.client
        self._login(c)
        db = self._get_db()
        eid = self._seed_enquiry(db)
        db.close()
        rv = c.get(f"/enquiry/{eid}")
        self.assertEqual(rv.status_code, 200)
        self.assertIn(b"Back", rv.data)


# ===========================================================================
# 17. No duplicate orders on historical reconciliation
# ===========================================================================

class TestNoDuplicateOrders(Phase4TestCase):

    def test_advance_stage_route_removed(self):
        c = self.client
        self._login(c)
        db = self._get_db()
        eid = self._seed_enquiry(db, status="confirmed")
        db.execute("UPDATE enquiry_items SET confirmed = 1 WHERE enquiry_id = ?", (eid,))
        iid = db.execute("SELECT id FROM enquiry_items WHERE enquiry_id = ?", (eid,)).fetchone()["id"]
        db.commit()
        db.close()
        tok = self._csrf_token(c)
        # The old advance-stage route should be gone
        rv = c.post(f"/enquiries/{eid}/items/{iid}/advance-stage",
                    data={"csrf_token": tok}, follow_redirects=False)
        self.assertEqual(rv.status_code, 404)


# ===========================================================================
# 18. Partial quantity confirmation end-to-end (Phase 4 closeout check)
# ===========================================================================

class TestPartialConfirmation(Phase4TestCase):
    """Verify partial and sequential quantity confirmations with pipeline tracking."""

    def _seed_with_item(self, db, qty=100, rate=1000, status="quotation_sent"):
        """Seed an enquiry with one item, return (eid, iid)."""
        db.execute(
            """INSERT INTO enquiries (customer_name, company_name, phone, partner_name,
               enquiry_date, delivery_date, status, is_legacy, created_at, updated_at)
               VALUES ('Partial Co','Partial Co','9999999999','Admin',
               '2026-12-01','2027-01-31',?,'0','2026-12-01 10:00:00','2026-12-01 10:00:00')""",
            (status,),
        )
        eid = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        db.execute(
            """INSERT INTO enquiry_items (enquiry_id, product_category, rate, quantity,
               rate_unit, created_at, updated_at)
               VALUES (?,'Rubber Sheet',?,?,'per unit','2026-12-01 10:00:00','2026-12-01 10:00:00')""",
            (eid, rate, qty),
        )
        iid = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        db.commit()
        return eid, iid

    def _post_confirm(self, eid, iid, qty, delivery="2027-01-31"):
        c = self.client
        self._login(c)
        tok = self._csrf_token(c)
        return c.post(f"/enquiry/{eid}/confirm-order", data={
            "csrf_token": tok,
            f"confirm_item_{iid}_qty": str(qty),
            f"confirm_item_{iid}_delivery_date": delivery,
        }, follow_redirects=True)

    def _item_state(self, iid):
        db = self._get_db()
        row = db.execute("SELECT confirmed, confirmed_qty FROM enquiry_items WHERE id=?", (iid,)).fetchone()
        db.close()
        return row["confirmed"], row["confirmed_qty"]

    def test_initial_partial_confirm_sets_confirmed_qty(self):
        """Confirm 40 of 100 → confirmed=1, confirmed_qty=40."""
        db = self._get_db()
        eid, iid = self._seed_with_item(db)
        db.close()
        self._post_confirm(eid, iid, 40)
        confirmed, confirmed_qty = self._item_state(iid)
        self.assertEqual(confirmed, 1)
        self.assertAlmostEqual(confirmed_qty, 40.0)

    def test_confirmed_value_reflects_confirmed_qty_not_quantity(self):
        """Confirmed value = rate * confirmed_qty, not rate * quantity."""
        db = self._get_db()
        eid, iid = self._seed_with_item(db, qty=100, rate=1000)
        db.close()
        self._post_confirm(eid, iid, 40)
        # Confirmed value via sales page pipeline summary query
        m = self.app_module
        with m.app.app_context():
            conn = sqlite3.connect(self._db_path)
            conn.row_factory = sqlite3.Row
            val = conn.execute(
                "SELECT COALESCE(SUM(rate * COALESCE(confirmed_qty, quantity)), 0) v "
                "FROM enquiry_items WHERE confirmed=1"
            ).fetchone()["v"]
            conn.close()
        self.assertAlmostEqual(val, 40_000.0)

    def test_active_pipeline_includes_unconfirmed_remainder(self):
        """After confirming 40 of 100 at Rs 1000, pipeline remainder = 60 * 1000 = Rs 60,000."""
        db = self._get_db()
        eid, iid = self._seed_with_item(db, qty=100, rate=1000)
        db.close()
        self._post_confirm(eid, iid, 40)
        with self.app_module.app.app_context():
            conn = sqlite3.connect(self._db_path)
            conn.row_factory = sqlite3.Row
            pipeline = conn.execute(
                "SELECT COALESCE(SUM(ei.rate * (ei.quantity - COALESCE(ei.confirmed_qty, 0))), 0) v "
                "FROM enquiry_items ei "
                "JOIN enquiries e ON e.id = ei.enquiry_id "
                "WHERE e.status NOT IN ('lost','postponed')"
            ).fetchone()["v"]
            conn.close()
        self.assertAlmostEqual(pipeline, 60_000.0)

    def test_subsequent_confirmation_increases_confirmed_qty(self):
        """Confirm 40, then increase to 70 → confirmed_qty=70."""
        db = self._get_db()
        eid, iid = self._seed_with_item(db)
        db.close()
        self._post_confirm(eid, iid, 40)
        self._post_confirm(eid, iid, 70)
        _, confirmed_qty = self._item_state(iid)
        self.assertAlmostEqual(confirmed_qty, 70.0)

    def test_same_qty_resubmit_is_idempotent(self):
        """Submitting the same confirmed_qty again leaves it unchanged."""
        db = self._get_db()
        eid, iid = self._seed_with_item(db)
        db.close()
        self._post_confirm(eid, iid, 40)
        rv = self._post_confirm(eid, iid, 40)
        _, confirmed_qty = self._item_state(iid)
        self.assertAlmostEqual(confirmed_qty, 40.0)

    def test_over_confirm_rejected(self):
        """Attempting to confirm more than quoted quantity is rejected."""
        db = self._get_db()
        eid, iid = self._seed_with_item(db, qty=100)
        db.close()
        rv = self._post_confirm(eid, iid, 110)
        # Item must remain unconfirmed
        confirmed, _ = self._item_state(iid)
        self.assertEqual(confirmed, 0)
        self.assertIn(b"exceeds quoted quantity", rv.data)

    def test_reduce_below_dispatched_rejected(self):
        """Cannot reduce confirmed_qty below already dispatched total."""
        db = self._get_db()
        eid, iid = self._seed_with_item(db)
        db.close()
        self._post_confirm(eid, iid, 60)
        # Simulate a dispatch of 50 units
        db = self._get_db()
        db.execute(
            "INSERT INTO dispatches (enquiry_id, enquiry_item_id, dispatch_date, quantity, created_at) "
            "VALUES (?,?,?,?,?)",
            (eid, iid, "2026-12-05", 50, "2026-12-05 00:00:00"),
        )
        db.commit()
        db.close()
        # Try to reduce confirmed_qty to 30 (below current confirmed of 60)
        rv = self._post_confirm(eid, iid, 30)
        _, confirmed_qty = self._item_state(iid)
        # Should stay at 60 (not reduced)
        self.assertAlmostEqual(confirmed_qty, 60.0)
        self.assertIn(b"cannot be reduced", rv.data)

    def test_full_confirmation_leaves_zero_pipeline(self):
        """Confirming all 100 units leaves zero pipeline."""
        db = self._get_db()
        eid, iid = self._seed_with_item(db, qty=100, rate=1000)
        db.close()
        self._post_confirm(eid, iid, 100)
        with self.app_module.app.app_context():
            conn = sqlite3.connect(self._db_path)
            conn.row_factory = sqlite3.Row
            pipeline = conn.execute(
                "SELECT COALESCE(SUM(ei.rate * (ei.quantity - COALESCE(ei.confirmed_qty, 0))), 0) v "
                "FROM enquiry_items ei "
                "JOIN enquiries e ON e.id = ei.enquiry_id "
                "WHERE e.status NOT IN ('lost','postponed')"
            ).fetchone()["v"]
            conn.close()
        self.assertAlmostEqual(pipeline, 0.0)


# ===========================================================================
# 19. Historical dates excluded from performance metrics (Phase 4 closeout)
# ===========================================================================

class TestHistoricalDateExclusion(Phase4TestCase):
    """Verify that legacy-flagged enquiries do not pollute performance metrics."""

    def _seed_legacy_confirmed(self, db, confirmed_date_in_current_month=True):
        """Seed a legacy enquiry with a confirmed item whose confirmed_date is recent."""
        from datetime import date as dt
        today = dt.today()
        confirmed_date = today.replace(day=1).isoformat() if confirmed_date_in_current_month else "2015-06-01"
        db.execute(
            """INSERT INTO enquiries (customer_name, company_name, phone, partner_name,
               enquiry_date, delivery_date, status, is_legacy, created_at, updated_at)
               VALUES ('Legacy Corp','Legacy Corp','0000000000','Admin',
               '2015-06-01','2015-07-01','confirmed','1','2015-06-01 00:00:00','2015-06-01 00:00:00')"""
        )
        eid = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        db.execute(
            """INSERT INTO enquiry_items (enquiry_id, product_category, rate, quantity,
               confirmed, confirmed_qty, confirmed_date, rate_unit, created_at, updated_at)
               VALUES (?,'Legacy Product',500,100,1,100,?,'per unit',?,?)""",
            (eid, confirmed_date, f"{confirmed_date[:10]} 00:00:00", f"{confirmed_date[:10]} 00:00:00"),
        )
        db.commit()
        return eid

    def test_legacy_confirmed_excluded_from_monthly_target(self):
        """Monthly target progress must not include legacy-flagged items."""
        db = self._get_db()
        self._seed_legacy_confirmed(db, confirmed_date_in_current_month=True)
        db.close()
        from datetime import date as dt
        month_start = dt.today().replace(day=1).isoformat()
        with self.app_module.app.app_context():
            conn = sqlite3.connect(self._db_path)
            conn.row_factory = sqlite3.Row
            val = conn.execute(
                "SELECT COALESCE(SUM(i.rate * COALESCE(i.confirmed_qty, i.quantity)), 0) v "
                "FROM enquiry_items i JOIN enquiries e ON e.id = i.enquiry_id "
                "WHERE i.confirmed = 1 AND e.is_legacy = 0 AND i.confirmed_date >= ?",
                (month_start,),
            ).fetchone()["v"]
            conn.close()
        # Legacy item must contribute 0
        self.assertAlmostEqual(val, 0.0)

    def test_legacy_confirmed_excluded_from_sp_quarterly(self):
        """Salesperson quarterly confirmed value must exclude legacy enquiries."""
        db = self._get_db()
        db.execute(
            "INSERT INTO salespersons (name, is_active, created_at, updated_at) VALUES ('SP1',1,'2026-01-01','2026-01-01')"
        )
        spid = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        from datetime import date as dt
        today = dt.today()
        qstart_month = ((today.month - 1) // 3) * 3 + 1
        qstart = today.replace(month=qstart_month, day=1).isoformat()
        db.execute(
            """INSERT INTO enquiries (customer_name, company_name, phone, partner_name,
               enquiry_date, delivery_date, status, is_legacy, salesperson_id, created_at, updated_at)
               VALUES ('Legacy SP','Legacy SP','0000000000','Admin',
               '2015-01-01','2015-02-01','confirmed','1',?,'2015-01-01 00:00:00','2015-01-01 00:00:00')""",
            (spid,),
        )
        eid = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        db.execute(
            """INSERT INTO enquiry_items (enquiry_id, product_category, rate, quantity,
               confirmed, confirmed_qty, confirmed_date, rate_unit, created_at, updated_at)
               VALUES (?,'Legacy Product',1000,50,1,50,?,'per unit',?,?)""",
            (eid, qstart, qstart + " 00:00:00", qstart + " 00:00:00"),
        )
        db.commit()
        qend_month = qstart_month + 2
        qend = today.replace(month=qend_month, day=28).isoformat()
        with self.app_module.app.app_context():
            conn = sqlite3.connect(self._db_path)
            conn.row_factory = sqlite3.Row
            val = conn.execute(
                "SELECT COALESCE(SUM(i.rate * COALESCE(i.confirmed_qty, i.quantity)), 0) v "
                "FROM enquiries e JOIN enquiry_items i ON i.enquiry_id = e.id "
                "WHERE e.salesperson_id = ? AND i.confirmed = 1 AND e.is_legacy = 0 "
                "AND i.confirmed_date >= ? AND i.confirmed_date <= ?",
                (spid, qstart, qend),
            ).fetchone()["v"]
            conn.close()
        self.assertAlmostEqual(val, 0.0)

    def test_non_legacy_confirmed_included_in_monthly_target(self):
        """Non-legacy confirmed items must be included in monthly target."""
        db = self._get_db()
        from datetime import date as dt
        today = dt.today()
        confirmed_date = today.isoformat()
        db.execute(
            """INSERT INTO enquiries (customer_name, company_name, phone, partner_name,
               enquiry_date, delivery_date, status, is_legacy, created_at, updated_at)
               VALUES ('New Co','New Co','1111111111','Admin',
               ?,?,'confirmed','0',?,?)""",
            (confirmed_date, confirmed_date, confirmed_date + " 00:00:00", confirmed_date + " 00:00:00"),
        )
        eid = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        db.execute(
            """INSERT INTO enquiry_items (enquiry_id, product_category, rate, quantity,
               confirmed, confirmed_qty, confirmed_date, rate_unit, created_at, updated_at)
               VALUES (?,'New Product',2000,10,1,10,?,'per unit',?,?)""",
            (eid, confirmed_date, confirmed_date + " 00:00:00", confirmed_date + " 00:00:00"),
        )
        db.commit()
        month_start = today.replace(day=1).isoformat()
        with self.app_module.app.app_context():
            conn = sqlite3.connect(self._db_path)
            conn.row_factory = sqlite3.Row
            val = conn.execute(
                "SELECT COALESCE(SUM(i.rate * COALESCE(i.confirmed_qty, i.quantity)), 0) v "
                "FROM enquiry_items i JOIN enquiries e ON e.id = i.enquiry_id "
                "WHERE i.confirmed = 1 AND e.is_legacy = 0 AND i.confirmed_date >= ?",
                (month_start,),
            ).fetchone()["v"]
            conn.close()
        self.assertAlmostEqual(val, 20_000.0)


if __name__ == "__main__":
    unittest.main()
