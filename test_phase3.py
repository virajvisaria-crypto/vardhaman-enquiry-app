"""
Phase 3 tests.
Run with: python3 -m pytest test_phase3.py -v
Uses an isolated temp DB for each test; never touches vardhaman.db or vardhaman-test.db.
"""

import os
import sys
import json
import sqlite3
import tempfile
import unittest
from datetime import date, timedelta

from werkzeug.security import generate_password_hash

# ---------------------------------------------------------------------------
# Base test case: each test gets a fresh temp DB with init_db() applied
# ---------------------------------------------------------------------------

class Phase3TestCase(unittest.TestCase):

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

        # Seed admin user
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

    def _add_enquiry(self, c, customer_name="Test Customer", partner_name="Admin",
                     items=None, extra_fields=None):
        """Helper to add an enquiry via the form."""
        tok = self._csrf_token(c)
        data = {
            "csrf_token": tok,
            "customer_name": customer_name,
            "phone": "9999999999",
            "partner_name": partner_name,
            "enquiry_date": "2026-01-15",
            "item_1_product_category": "Wheels",
            "item_1_rate": "1000",
            "item_1_quantity": "5",
        }
        if items:
            data.update(items)
        if extra_fields:
            data.update(extra_fields)
        return c.post("/enquiry/add", data=data, follow_redirects=True)

    def _get_latest_enquiry_id(self):
        db = self._get_db()
        row = db.execute("SELECT id FROM enquiries ORDER BY id DESC LIMIT 1").fetchone()
        db.close()
        return row["id"] if row else None


# ===========================================================================
# Tests
# ===========================================================================

class TestMigrations(Phase3TestCase):

    def test_enquiry_has_status_column(self):
        db = self._get_db()
        cols = {r["name"] for r in db.execute("PRAGMA table_info(enquiries)")}
        db.close()
        self.assertIn("status", cols)
        self.assertIn("is_legacy", cols)
        self.assertIn("next_followup_date", cols)
        self.assertIn("lost_reason_id", cols)
        self.assertIn("salesperson_id", cols)
        self.assertIn("enquiry_source_id", cols)
        self.assertIn("payment_terms", cols)

    def test_enquiry_items_has_phase3_columns(self):
        db = self._get_db()
        cols = {r["name"] for r in db.execute("PRAGMA table_info(enquiry_items)")}
        db.close()
        self.assertIn("confirmed_qty", cols)
        self.assertIn("unit_id", cols)
        self.assertIn("item_delivery_date", cols)
        self.assertIn("confirmed_rate", cols)
        self.assertIn("confirmed_quotation_id", cols)

    def test_new_tables_exist(self):
        db = self._get_db()
        tables = {r["name"] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        db.close()
        self.assertIn("quotations", tables)
        self.assertIn("quotation_items", tables)
        self.assertIn("enquiry_followups", tables)
        self.assertIn("dispatches", tables)
        self.assertIn("invoices", tables)
        self.assertIn("enquiry_reviews", tables)

    def test_default_settings_added(self):
        db = self._get_db()
        rows = {r["key"]: r["value"] for r in db.execute("SELECT key, value FROM settings")}
        db.close()
        self.assertIn("followup_days_after_sent", rows)
        self.assertIn("default_advance_pct", rows)
        self.assertIn("default_credit_days", rows)
        self.assertEqual(rows["followup_days_after_sent"], "3")
        self.assertEqual(rows["default_advance_pct"], "0")


class TestEnquiryCreate(Phase3TestCase):

    def test_enquiry_saves_customer_id_fk(self):
        """New enquiry creation saves customer_id FK when provided."""
        db = self._get_db()
        # Add a customer
        db.execute(
            "INSERT INTO customers (company_name, is_active, created_at, updated_at) VALUES ('Acme Corp',1,'2026-01-01','2026-01-01')"
        )
        db.commit()
        cid = db.execute("SELECT id FROM customers ORDER BY id DESC LIMIT 1").fetchone()["id"]
        db.close()

        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            data = {
                "csrf_token": tok,
                "customer_name": "Test",
                "phone": "9999999999",
                "partner_name": "Admin",
                "enquiry_date": "2026-01-15",
                "customer_id": str(cid),
                "item_1_product_category": "Wheels",
                "item_1_rate": "1000",
                "item_1_quantity": "5",
            }
            resp = c.post("/enquiry/add", data=data, follow_redirects=True)
            self.assertEqual(resp.status_code, 200)

        db = self._get_db()
        enq = db.execute("SELECT * FROM enquiries ORDER BY id DESC LIMIT 1").fetchone()
        db.close()
        self.assertEqual(enq["customer_id"], cid)

    def test_enquiry_has_qualified_status_by_default(self):
        with self.client as c:
            self._login(c)
            self._add_enquiry(c)

        db = self._get_db()
        enq = db.execute("SELECT * FROM enquiries ORDER BY id DESC LIMIT 1").fetchone()
        db.close()
        self.assertEqual(enq["status"], "qualified")

    def test_enquiry_saves_supply_type_and_unit_on_items(self):
        """Multiple product lines with supply_type_id and unit_id saved."""
        db = self._get_db()
        st = db.execute("SELECT id FROM supply_types LIMIT 1").fetchone()
        unit = db.execute("SELECT id FROM units LIMIT 1").fetchone()
        db.close()
        self.assertIsNotNone(st)
        self.assertIsNotNone(unit)

        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            data = {
                "csrf_token": tok,
                "customer_name": "Test",
                "phone": "9999",
                "partner_name": "Admin",
                "enquiry_date": "2026-01-15",
                "item_1_product_category": "Wheels",
                "item_1_rate": "1000",
                "item_1_quantity": "5",
                "item_1_supply_type_id": str(st["id"]),
                "item_1_unit_id": str(unit["id"]),
            }
            resp = c.post("/enquiry/add", data=data, follow_redirects=True)
            self.assertEqual(resp.status_code, 200)

        db = self._get_db()
        item = db.execute("SELECT * FROM enquiry_items ORDER BY id DESC LIMIT 1").fetchone()
        db.close()
        self.assertEqual(item["supply_type_id"], st["id"])
        self.assertEqual(item["unit_id"], unit["id"])

    def test_enquiry_create_logged_in_audit(self):
        with self.client as c:
            self._login(c)
            self._add_enquiry(c)

        db = self._get_db()
        audit = db.execute(
            "SELECT * FROM audit_log WHERE action='enquiry_create' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        db.close()
        self.assertIsNotNone(audit)


class TestCustomerSearchAPI(Phase3TestCase):

    def test_customer_search_returns_json(self):
        db = self._get_db()
        db.execute(
            "INSERT INTO customers (company_name, is_active, created_at, updated_at) VALUES ('Acme Corp',1,'2026-01-01','2026-01-01')"
        )
        db.commit()
        db.close()

        with self.client as c:
            self._login(c)
            resp = c.get("/api/customers/search?q=acme")
            self.assertEqual(resp.status_code, 200)
            data = json.loads(resp.data)
            self.assertIsInstance(data, list)
            self.assertTrue(len(data) > 0)
            self.assertEqual(data[0]["company_name"], "Acme Corp")

    def test_customer_search_empty_q_returns_empty(self):
        with self.client as c:
            self._login(c)
            resp = c.get("/api/customers/search?q=")
            self.assertEqual(resp.status_code, 200)
            data = json.loads(resp.data)
            self.assertEqual(data, [])

    def test_customer_search_requires_login(self):
        resp = self.client.get("/api/customers/search?q=test")
        # Should redirect to login
        self.assertIn(resp.status_code, [302, 303])


class TestCustomerQuickAdd(Phase3TestCase):

    def _post_json(self, c, url, payload):
        tok = self._csrf_token(c)
        return c.post(
            url,
            data=json.dumps(payload),
            content_type="application/json",
            headers={"X-CSRF-Token": tok},
        )

    def test_quick_add_creates_customer(self):
        with self.client as c:
            self._login(c)
            resp = self._post_json(c, "/api/customers/quick-add",
                                   {"company_name": "New Corp"})
            self.assertEqual(resp.status_code, 201)
            data = json.loads(resp.data)
            self.assertIn("id", data)
            self.assertEqual(data["company_name"], "New Corp")

    def test_quick_add_prevents_case_insensitive_duplicate(self):
        with self.client as c:
            self._login(c)
            # Add once
            self._post_json(c, "/api/customers/quick-add", {"company_name": "Acme Corp"})
            # Try again with different case
            resp = self._post_json(c, "/api/customers/quick-add", {"company_name": "acme corp"})
            self.assertEqual(resp.status_code, 409)

    def test_quick_add_prevents_alias_conflict(self):
        db = self._get_db()
        db.execute(
            "INSERT INTO customers (company_name, is_active, created_at, updated_at) VALUES ('Parent Co',1,'2026-01-01','2026-01-01')"
        )
        db.commit()
        cid = db.execute("SELECT id FROM customers ORDER BY id DESC LIMIT 1").fetchone()["id"]
        db.execute("INSERT INTO customer_aliases (customer_id, alias) VALUES (?, 'sub alias')", (cid,))
        db.commit()
        db.close()

        with self.client as c:
            self._login(c)
            resp = self._post_json(c, "/api/customers/quick-add", {"company_name": "sub alias"})
            self.assertEqual(resp.status_code, 409)

    def test_quick_add_requires_company_name(self):
        with self.client as c:
            self._login(c)
            resp = self._post_json(c, "/api/customers/quick-add", {"company_name": ""})
            self.assertEqual(resp.status_code, 400)


class TestEnquiryStatusTransitions(Phase3TestCase):

    def setUp(self):
        super().setUp()
        # Create a base enquiry
        with self.client as c:
            self._login(c)
            self._add_enquiry(c)
        self.eid = self._get_latest_enquiry_id()

    def _action(self, c, action, extra=None):
        tok = self._csrf_token(c)
        data = {"csrf_token": tok, "action": action}
        if extra:
            data.update(extra)
        return c.post(f"/enquiry/{self.eid}/action", data=data, follow_redirects=True)

    def test_mark_sent_changes_status(self):
        with self.client as c:
            self._login(c)
            resp = self._action(c, "mark_sent", {"sent_date": "2026-01-20"})
            self.assertEqual(resp.status_code, 200)

        db = self._get_db()
        enq = db.execute("SELECT status, next_followup_date FROM enquiries WHERE id=?", (self.eid,)).fetchone()
        db.close()
        self.assertEqual(enq["status"], "quotation_sent")
        self.assertIsNotNone(enq["next_followup_date"])

    def test_record_followup(self):
        with self.client as c:
            self._login(c)
            self._action(c, "mark_sent")
            resp = self._action(c, "record_followup", {
                "outcome": "interested",
                "notes": "They want samples",
                "next_followup_date": "2026-02-01",
            })
            self.assertEqual(resp.status_code, 200)

        db = self._get_db()
        enq = db.execute("SELECT status FROM enquiries WHERE id=?", (self.eid,)).fetchone()
        fu = db.execute("SELECT * FROM enquiry_followups WHERE enquiry_id=?", (self.eid,)).fetchone()
        db.close()
        self.assertEqual(enq["status"], "follow_up")
        self.assertIsNotNone(fu)
        self.assertEqual(fu["outcome"], "interested")

    def test_postpone_requires_future_date(self):
        with self.client as c:
            self._login(c)
            # Past date should fail
            resp = self._action(c, "postpone", {"postponed_until": "2020-01-01"})
            self.assertEqual(resp.status_code, 200)

        db = self._get_db()
        enq = db.execute("SELECT status FROM enquiries WHERE id=?", (self.eid,)).fetchone()
        db.close()
        # Status should not change to postponed
        self.assertNotEqual(enq["status"], "postponed")

    def test_postpone_with_valid_future_date(self):
        future = (date.today() + timedelta(days=30)).isoformat()
        with self.client as c:
            self._login(c)
            resp = self._action(c, "postpone", {"postponed_until": future})
            self.assertEqual(resp.status_code, 200)

        db = self._get_db()
        enq = db.execute("SELECT status, postponed_until FROM enquiries WHERE id=?", (self.eid,)).fetchone()
        db.close()
        self.assertEqual(enq["status"], "postponed")
        self.assertEqual(enq["postponed_until"], future)

    def test_mark_lost_requires_reason(self):
        with self.client as c:
            self._login(c)
            # No lost_reason_id - should fail
            resp = self._action(c, "mark_lost", {})
            self.assertEqual(resp.status_code, 200)

        db = self._get_db()
        enq = db.execute("SELECT status FROM enquiries WHERE id=?", (self.eid,)).fetchone()
        db.close()
        self.assertNotEqual(enq["status"], "lost")

    def test_mark_lost_with_valid_reason(self):
        db = self._get_db()
        lr = db.execute("SELECT id FROM lost_reasons LIMIT 1").fetchone()
        db.close()
        self.assertIsNotNone(lr)

        with self.client as c:
            self._login(c)
            resp = self._action(c, "mark_lost", {"lost_reason_id": str(lr["id"])})
            self.assertEqual(resp.status_code, 200)

        db = self._get_db()
        enq = db.execute("SELECT status, lost_reason_id FROM enquiries WHERE id=?", (self.eid,)).fetchone()
        db.close()
        self.assertEqual(enq["status"], "lost")
        self.assertEqual(enq["lost_reason_id"], lr["id"])

    def test_reopen_from_lost(self):
        db = self._get_db()
        lr = db.execute("SELECT id FROM lost_reasons LIMIT 1").fetchone()
        db.close()

        with self.client as c:
            self._login(c)
            self._action(c, "mark_lost", {"lost_reason_id": str(lr["id"])})
            resp = self._action(c, "reopen")
            self.assertEqual(resp.status_code, 200)

        db = self._get_db()
        enq = db.execute("SELECT status FROM enquiries WHERE id=?", (self.eid,)).fetchone()
        db.close()
        self.assertEqual(enq["status"], "qualified")

    def test_reopen_available_to_non_admin(self):
        """Any logged-in partner can reopen - not admin-only."""
        db = self._get_db()
        lr = db.execute("SELECT id FROM lost_reasons LIMIT 1").fetchone()
        db.close()

        with self.client as c:
            self._login(c)  # admin marks lost
            self._action(c, "mark_lost", {"lost_reason_id": str(lr["id"])})

        with self.client as c:
            self._login_non_admin(c)
            tok = self._csrf_token(c)
            resp = c.post(f"/enquiry/{self.eid}/action",
                         data={"csrf_token": tok, "action": "reopen"},
                         follow_redirects=True)
            self.assertEqual(resp.status_code, 200)

        db = self._get_db()
        enq = db.execute("SELECT status FROM enquiries WHERE id=?", (self.eid,)).fetchone()
        db.close()
        self.assertEqual(enq["status"], "qualified")

    def test_status_change_logged_in_audit(self):
        db = self._get_db()
        lr = db.execute("SELECT id FROM lost_reasons LIMIT 1").fetchone()
        db.close()

        with self.client as c:
            self._login(c)
            self._action(c, "mark_lost", {"lost_reason_id": str(lr["id"])})

        db = self._get_db()
        audit = db.execute(
            "SELECT * FROM audit_log WHERE action='enquiry_mark_lost' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        db.close()
        self.assertIsNotNone(audit)


class TestWorkingDaysCalculation(Phase3TestCase):

    def test_next_working_days_basic(self):
        import app as _app
        # From Monday, 3 working days -> Thursday
        monday = date(2026, 1, 5)  # Monday
        result = _app._next_working_days(monday, 3)
        self.assertEqual(result.weekday(), 3)  # Thursday

    def test_next_working_days_skips_weekend(self):
        import app as _app
        # From Friday, 1 working day -> Monday
        friday = date(2026, 1, 9)  # Friday
        result = _app._next_working_days(friday, 1)
        self.assertEqual(result.weekday(), 0)  # Monday

    def test_next_working_days_string_input(self):
        import app as _app
        result = _app._next_working_days("2026-01-05", 1)
        self.assertIsNotNone(result)

    def test_next_working_days_zero_days(self):
        import app as _app
        d = date(2026, 1, 5)
        result = _app._next_working_days(d, 0)
        self.assertEqual(result, d)


class TestQuotations(Phase3TestCase):

    def setUp(self):
        super().setUp()
        with self.client as c:
            self._login(c)
            self._add_enquiry(c)
        self.eid = self._get_latest_enquiry_id()

    def _save_quotation(self, c, notes="Test note"):
        tok = self._csrf_token(c)
        return c.post(f"/enquiry/{self.eid}/quotation/save",
                      data={"csrf_token": tok, "notes": notes, "payment_terms": "30 days"},
                      follow_redirects=True)

    def test_quotation_save_creates_new_version(self):
        with self.client as c:
            self._login(c)
            resp = self._save_quotation(c)
            self.assertEqual(resp.status_code, 200)

        db = self._get_db()
        q = db.execute("SELECT * FROM quotations WHERE enquiry_id=?", (self.eid,)).fetchone()
        db.close()
        self.assertIsNotNone(q)
        self.assertEqual(q["version"], 1)
        self.assertEqual(q["status"], "draft")

    def test_second_save_increments_version_and_supersedes_prior(self):
        with self.client as c:
            self._login(c)
            self._save_quotation(c, "first")
            self._save_quotation(c, "second")

        db = self._get_db()
        qs = db.execute("SELECT * FROM quotations WHERE enquiry_id=? ORDER BY version", (self.eid,)).fetchall()
        db.close()
        self.assertEqual(len(qs), 2)
        self.assertEqual(qs[0]["status"], "superseded")
        self.assertEqual(qs[1]["version"], 2)
        self.assertEqual(qs[1]["status"], "draft")

    def test_mark_quotation_sent(self):
        with self.client as c:
            self._login(c)
            self._save_quotation(c)
            db = self._get_db()
            qid = db.execute("SELECT id FROM quotations WHERE enquiry_id=?", (self.eid,)).fetchone()["id"]
            db.close()

            tok = self._csrf_token(c)
            resp = c.post(f"/enquiry/{self.eid}/quotation/{qid}/mark-sent",
                         data={"csrf_token": tok, "sent_date": "2026-01-20"},
                         follow_redirects=True)
            self.assertEqual(resp.status_code, 200)

        db = self._get_db()
        q = db.execute("SELECT * FROM quotations WHERE id=?", (qid,)).fetchone()
        enq = db.execute("SELECT status FROM enquiries WHERE id=?", (self.eid,)).fetchone()
        db.close()
        self.assertEqual(q["status"], "sent")
        self.assertEqual(q["sent_date"], "2026-01-20")
        self.assertEqual(enq["status"], "quotation_sent")

    def test_view_quote_does_not_mark_sent(self):
        """Opening quote page does NOT mark quotation as sent."""
        with self.client as c:
            self._login(c)
            self._save_quotation(c)
            db = self._get_db()
            qid = db.execute("SELECT id FROM quotations WHERE enquiry_id=?", (self.eid,)).fetchone()["id"]
            db.close()

            # View the quotation
            resp = c.get(f"/enquiry/{self.eid}/quotation/{qid}")
            self.assertEqual(resp.status_code, 200)

        db = self._get_db()
        q = db.execute("SELECT status FROM quotations WHERE id=?", (qid,)).fetchone()
        db.close()
        # Status should still be draft (not sent)
        self.assertEqual(q["status"], "draft")

    def test_whatsapp_does_not_mark_sent(self):
        """WhatsApp link does NOT mark quotation as sent."""
        with self.client as c:
            self._login(c)
            self._save_quotation(c)
            db = self._get_db()
            qid = db.execute("SELECT id FROM quotations WHERE enquiry_id=?", (self.eid,)).fetchone()["id"]
            db.close()

        # GET the quotation view page - this is what WhatsApp button does
        with self.client as c:
            self._login(c)
            c.get(f"/enquiry/{self.eid}/quotation/{qid}")

        db = self._get_db()
        q = db.execute("SELECT status FROM quotations WHERE id=?", (qid,)).fetchone()
        db.close()
        self.assertEqual(q["status"], "draft")

    def test_quotation_audit_logged(self):
        with self.client as c:
            self._login(c)
            self._save_quotation(c)

        db = self._get_db()
        audit = db.execute(
            "SELECT * FROM audit_log WHERE action='quotation_save' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        db.close()
        self.assertIsNotNone(audit)


class TestFollowUps(Phase3TestCase):

    def setUp(self):
        super().setUp()
        with self.client as c:
            self._login(c)
            self._add_enquiry(c)
        self.eid = self._get_latest_enquiry_id()

    def test_followup_created_and_next_date_updated(self):
        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            resp = c.post(f"/enquiry/{self.eid}/action",
                         data={"csrf_token": tok, "action": "record_followup",
                               "outcome": "interested", "notes": "Looking good",
                               "next_followup_date": "2026-02-10"},
                         follow_redirects=True)
            self.assertEqual(resp.status_code, 200)

        db = self._get_db()
        fu = db.execute("SELECT * FROM enquiry_followups WHERE enquiry_id=?", (self.eid,)).fetchone()
        enq = db.execute("SELECT next_followup_date FROM enquiries WHERE id=?", (self.eid,)).fetchone()
        db.close()
        self.assertIsNotNone(fu)
        self.assertEqual(fu["outcome"], "interested")
        self.assertEqual(fu["notes"], "Looking good")
        self.assertEqual(enq["next_followup_date"], "2026-02-10")

    def test_followup_audit_logged(self):
        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            c.post(f"/enquiry/{self.eid}/action",
                  data={"csrf_token": tok, "action": "record_followup",
                        "outcome": "noted", "next_followup_date": "2026-02-10"},
                  follow_redirects=True)

        db = self._get_db()
        audit = db.execute(
            "SELECT * FROM audit_log WHERE action='enquiry_followup' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        db.close()
        self.assertIsNotNone(audit)


class TestConfirmOrder(Phase3TestCase):

    def setUp(self):
        super().setUp()
        with self.client as c:
            self._login(c)
            self._add_enquiry(c, items={
                "item_1_product_category": "Wheels",
                "item_1_rate": "1000",
                "item_1_quantity": "10",
            })
        self.eid = self._get_latest_enquiry_id()
        db = self._get_db()
        self.item_id = db.execute("SELECT id FROM enquiry_items WHERE enquiry_id=?", (self.eid,)).fetchone()["id"]
        db.close()

    def _confirm(self, c, qty=5, delivery_date="2026-03-01", payment_terms="30 days"):
        tok = self._csrf_token(c)
        return c.post(f"/enquiry/{self.eid}/confirm-order",
                     data={
                         "csrf_token": tok,
                         f"confirm_item_{self.item_id}_qty": str(qty),
                         f"confirm_item_{self.item_id}_delivery_date": delivery_date,
                         "payment_terms": payment_terms,
                     },
                     follow_redirects=True)

    def test_partial_confirmation_saves_confirmed_qty(self):
        with self.client as c:
            self._login(c)
            resp = self._confirm(c, qty=5)
            self.assertEqual(resp.status_code, 200)

        db = self._get_db()
        item = db.execute("SELECT * FROM enquiry_items WHERE id=?", (self.item_id,)).fetchone()
        enq = db.execute("SELECT status FROM enquiries WHERE id=?", (self.eid,)).fetchone()
        db.close()
        self.assertEqual(item["confirmed"], 1)
        self.assertEqual(item["confirmed_qty"], 5.0)
        self.assertIn(enq["status"], ("confirmed", "partially_confirmed"))

    def test_confirmed_qty_cannot_exceed_quoted_qty(self):
        with self.client as c:
            self._login(c)
            resp = self._confirm(c, qty=15)  # Quoted is only 10
            self.assertEqual(resp.status_code, 200)

        db = self._get_db()
        item = db.execute("SELECT confirmed FROM enquiry_items WHERE id=?", (self.item_id,)).fetchone()
        db.close()
        # Should NOT be confirmed since qty exceeded
        self.assertEqual(item["confirmed"], 0)

    def test_duplicate_confirmation_is_idempotent(self):
        """If item is already confirmed, re-submitting skips it with a warning."""
        with self.client as c:
            self._login(c)
            self._confirm(c, qty=5)
            resp = self._confirm(c, qty=5)  # Second time should skip
            self.assertEqual(resp.status_code, 200)

        db = self._get_db()
        item = db.execute("SELECT confirmed_qty FROM enquiry_items WHERE id=?", (self.item_id,)).fetchone()
        db.close()
        # Confirmed qty should still be 5 (not doubled)
        self.assertEqual(item["confirmed_qty"], 5.0)

    def test_payment_terms_saved_on_enquiry(self):
        with self.client as c:
            self._login(c)
            self._confirm(c, qty=5, payment_terms="45 days credit")

        db = self._get_db()
        enq = db.execute("SELECT payment_terms FROM enquiries WHERE id=?", (self.eid,)).fetchone()
        db.close()
        self.assertEqual(enq["payment_terms"], "45 days credit")

    def test_confirm_order_audit_logged(self):
        with self.client as c:
            self._login(c)
            self._confirm(c, qty=5)

        db = self._get_db()
        audit = db.execute(
            "SELECT * FROM audit_log WHERE action='enquiry_confirm_order' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        db.close()
        self.assertIsNotNone(audit)


class TestDispatches(Phase3TestCase):

    def setUp(self):
        super().setUp()
        # Create and confirm an enquiry item
        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            self._add_enquiry(c, items={
                "item_1_product_category": "Wheels",
                "item_1_rate": "1000",
                "item_1_quantity": "10",
            })
        self.eid = self._get_latest_enquiry_id()
        db = self._get_db()
        self.item_id = db.execute("SELECT id FROM enquiry_items WHERE enquiry_id=?", (self.eid,)).fetchone()["id"]
        db.close()

        # Confirm the item
        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            c.post(f"/enquiry/{self.eid}/confirm-order",
                   data={"csrf_token": tok,
                         f"confirm_item_{self.item_id}_qty": "10",
                         "payment_terms": "30 days"},
                   follow_redirects=True)

    def _dispatch(self, c, qty=5, dispatch_ref="REF001"):
        tok = self._csrf_token(c)
        return c.post(f"/enquiry/{self.eid}/dispatch",
                     data={
                         "csrf_token": tok,
                         "item_id": str(self.item_id),
                         "dispatch_date": "2026-03-01",
                         "quantity": str(qty),
                         "dispatch_ref": dispatch_ref,
                     },
                     follow_redirects=True)

    def test_dispatch_record_created(self):
        with self.client as c:
            self._login(c)
            resp = self._dispatch(c, qty=5)
            self.assertEqual(resp.status_code, 200)

        db = self._get_db()
        d = db.execute("SELECT * FROM dispatches WHERE enquiry_item_id=?", (self.item_id,)).fetchone()
        db.close()
        self.assertIsNotNone(d)
        self.assertEqual(d["quantity"], 5.0)

    def test_dispatch_exceeding_confirmed_qty_rejected(self):
        with self.client as c:
            self._login(c)
            resp = self._dispatch(c, qty=15)  # Confirmed is only 10
            self.assertEqual(resp.status_code, 200)

        db = self._get_db()
        count = db.execute("SELECT COUNT(*) c FROM dispatches WHERE enquiry_item_id=?", (self.item_id,)).fetchone()["c"]
        db.close()
        self.assertEqual(count, 0)

    def test_multiple_dispatches_cumulative_check(self):
        """Two dispatches summing over confirmed_qty should fail on second."""
        with self.client as c:
            self._login(c)
            self._dispatch(c, qty=6)  # OK
            resp = self._dispatch(c, qty=6, dispatch_ref="REF002")  # Exceeds 10
            self.assertEqual(resp.status_code, 200)

        db = self._get_db()
        total = db.execute(
            "SELECT COALESCE(SUM(quantity),0) t FROM dispatches WHERE enquiry_item_id=?",
            (self.item_id,)
        ).fetchone()["t"]
        db.close()
        # Only 6 should be recorded (second rejected)
        self.assertEqual(total, 6.0)

    def test_full_dispatch_sets_dispatched_flag(self):
        with self.client as c:
            self._login(c)
            self._dispatch(c, qty=10)

        db = self._get_db()
        item = db.execute("SELECT dispatched FROM enquiry_items WHERE id=?", (self.item_id,)).fetchone()
        db.close()
        self.assertEqual(item["dispatched"], 1)

    def test_dispatch_audit_logged(self):
        with self.client as c:
            self._login(c)
            self._dispatch(c, qty=5)

        db = self._get_db()
        audit = db.execute(
            "SELECT * FROM audit_log WHERE action='dispatch_add' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        db.close()
        self.assertIsNotNone(audit)


class TestInvoices(Phase3TestCase):

    def setUp(self):
        super().setUp()
        with self.client as c:
            self._login(c)
            self._add_enquiry(c)
        self.eid = self._get_latest_enquiry_id()

    def _add_invoice(self, c, invoice_number="INV-001"):
        tok = self._csrf_token(c)
        return c.post(f"/enquiry/{self.eid}/invoices",
                     data={
                         "csrf_token": tok,
                         "invoice_number": invoice_number,
                         "invoice_date": "2026-03-01",
                         "invoice_amount": "50000",
                     },
                     follow_redirects=True)

    def test_invoice_add(self):
        with self.client as c:
            self._login(c)
            resp = self._add_invoice(c, "INV-001")
            self.assertEqual(resp.status_code, 200)

        db = self._get_db()
        inv = db.execute("SELECT * FROM invoices WHERE enquiry_id=?", (self.eid,)).fetchone()
        db.close()
        self.assertIsNotNone(inv)
        self.assertEqual(inv["invoice_number"], "INV-001")
        self.assertEqual(inv["invoice_amount"], 50000.0)
        self.assertEqual(inv["is_legacy"], 0)

    def test_multiple_invoices_per_enquiry(self):
        with self.client as c:
            self._login(c)
            self._add_invoice(c, "INV-001")
            self._add_invoice(c, "INV-002")

        db = self._get_db()
        count = db.execute("SELECT COUNT(*) c FROM invoices WHERE enquiry_id=?", (self.eid,)).fetchone()["c"]
        db.close()
        self.assertEqual(count, 2)

    def test_legacy_invoice_backfilled_from_migration(self):
        """Legacy invoice row is inserted from tax_invoice_no during migration backfill."""
        # Insert a legacy enquiry with tax_invoice_no, then force migration 16 to re-run
        # by removing its schema_migrations record. This simulates a pre-migration DB state.
        db = self._get_db()
        db.execute(
            "INSERT INTO enquiries (customer_name, phone, partner_name, created_at, updated_at, enquiry_date, tax_invoice_no, tax_invoice_date) "
            "VALUES ('LegacyCust','9999','Admin','2026-01-01','2026-01-01','2026-01-01','LEGACYINV-001','2026-01-15')"
        )
        # Remove any existing invoice rows for this number and roll back migration 16
        db.execute("DELETE FROM invoices WHERE invoice_number='LEGACYINV-001'")
        db.execute("DELETE FROM schema_migrations WHERE version=16")
        db.commit()
        db.close()

        import app as _app
        _app.DB_PATH = self._db_path
        _app.init_db()

        db = self._get_db()
        inv = db.execute("SELECT * FROM invoices WHERE invoice_number='LEGACYINV-001'").fetchone()
        db.close()
        self.assertIsNotNone(inv)
        self.assertEqual(inv["is_legacy"], 1)

    def test_invoice_audit_logged(self):
        with self.client as c:
            self._login(c)
            self._add_invoice(c)

        db = self._get_db()
        audit = db.execute(
            "SELECT * FROM audit_log WHERE action='invoice_add' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        db.close()
        self.assertIsNotNone(audit)


class TestReconcileEnquiries(Phase3TestCase):

    def setUp(self):
        super().setUp()
        # Create a legacy enquiry
        db = self._get_db()
        db.execute(
            "INSERT INTO enquiries (customer_name, phone, partner_name, created_at, updated_at, enquiry_date, is_legacy, status) "
            "VALUES ('LegacyCo','9999','Admin','2026-01-01','2026-01-01','2026-01-01',1,'qualified')"
        )
        db.commit()
        self.eid = db.execute("SELECT id FROM enquiries ORDER BY id DESC LIMIT 1").fetchone()["id"]
        db.close()

    def test_reconcile_list_accessible(self):
        with self.client as c:
            self._login(c)
            resp = c.get("/reconcile/enquiries")
            self.assertEqual(resp.status_code, 200)

    def test_review_saved_and_status_updated(self):
        db = self._get_db()
        lr = db.execute("SELECT id FROM lost_reasons LIMIT 1").fetchone()
        db.close()

        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            resp = c.post(f"/reconcile/enquiries/{self.eid}/review",
                         data={
                             "csrf_token": tok,
                             "action": "lost",
                             "lost_reason_id": str(lr["id"]),
                             "notes": "Old enquiry, never converted",
                         },
                         follow_redirects=True)
            self.assertEqual(resp.status_code, 200)

        db = self._get_db()
        review = db.execute("SELECT * FROM enquiry_reviews WHERE enquiry_id=?", (self.eid,)).fetchone()
        enq = db.execute("SELECT status FROM enquiries WHERE id=?", (self.eid,)).fetchone()
        db.close()
        self.assertIsNotNone(review)
        self.assertEqual(review["action"], "lost")
        self.assertEqual(enq["status"], "lost")

    def test_review_audit_logged(self):
        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            c.post(f"/reconcile/enquiries/{self.eid}/review",
                  data={
                      "csrf_token": tok,
                      "action": "still_active",
                      "notes": "Still relevant",
                  },
                  follow_redirects=True)

        db = self._get_db()
        audit = db.execute(
            "SELECT * FROM audit_log WHERE action='enquiry_review' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        db.close()
        self.assertIsNotNone(audit)


class TestCSRFProtection(Phase3TestCase):

    def setUp(self):
        super().setUp()
        with self.client as c:
            self._login(c)
            self._add_enquiry(c)
        self.eid = self._get_latest_enquiry_id()

    def test_enquiry_action_blocked_without_csrf(self):
        with self.client as c:
            self._login(c)
            resp = c.post(f"/enquiry/{self.eid}/action",
                         data={"action": "mark_sent"},
                         follow_redirects=False)
            self.assertEqual(resp.status_code, 403)

    def test_confirm_order_blocked_without_csrf(self):
        with self.client as c:
            self._login(c)
            resp = c.post(f"/enquiry/{self.eid}/confirm-order",
                         data={"payment_terms": "30 days"},
                         follow_redirects=False)
            self.assertEqual(resp.status_code, 403)

    def test_dispatch_blocked_without_csrf(self):
        with self.client as c:
            self._login(c)
            resp = c.post(f"/enquiry/{self.eid}/dispatch",
                         data={"item_id": "1", "quantity": "5"},
                         follow_redirects=False)
            self.assertEqual(resp.status_code, 403)

    def test_invoices_blocked_without_csrf(self):
        with self.client as c:
            self._login(c)
            resp = c.post(f"/enquiry/{self.eid}/invoices",
                         data={"invoice_number": "X"},
                         follow_redirects=False)
            self.assertEqual(resp.status_code, 403)


class TestFollowUpsPage(Phase3TestCase):

    def test_followups_page_loads(self):
        with self.client as c:
            self._login(c)
            resp = c.get("/followups")
            self.assertEqual(resp.status_code, 200)


class TestPaymentTerms(Phase3TestCase):

    def test_payment_terms_saved_and_retrieved(self):
        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            data = {
                "csrf_token": tok,
                "customer_name": "Test",
                "phone": "9999999999",
                "partner_name": "Admin",
                "enquiry_date": "2026-01-15",
                "item_1_product_category": "Wheels",
                "item_1_rate": "1000",
                "item_1_quantity": "5",
            }
            c.post("/enquiry/add", data=data, follow_redirects=True)
        eid = self._get_latest_enquiry_id()

        db = self._get_db()
        item_id = db.execute("SELECT id FROM enquiry_items WHERE enquiry_id=?", (eid,)).fetchone()["id"]
        db.close()

        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            c.post(f"/enquiry/{eid}/confirm-order",
                  data={
                      "csrf_token": tok,
                      f"confirm_item_{item_id}_qty": "5",
                      "payment_terms": "60 days net",
                  },
                  follow_redirects=True)

        db = self._get_db()
        enq = db.execute("SELECT payment_terms FROM enquiries WHERE id=?", (eid,)).fetchone()
        db.close()
        self.assertEqual(enq["payment_terms"], "60 days net")


class TestItemOrderUpdateNoCascade(Phase3TestCase):
    """Phase 3: forward cascade removed from item_order_update."""

    def setUp(self):
        super().setUp()
        with self.client as c:
            self._login(c)
            self._add_enquiry(c)
        self.eid = self._get_latest_enquiry_id()
        db = self._get_db()
        self.item_id = db.execute("SELECT id FROM enquiry_items WHERE enquiry_id=?", (self.eid,)).fetchone()["id"]
        db.close()

    def test_dispatched_does_not_auto_set_advance_received(self):
        """Ticking 'dispatched' WITHOUT ticking 'advance_received' should NOT auto-set advance_received.
        Phase 3 removes the forward cascade: each flag is set independently."""
        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            # Tick confirmed and dispatched, but NOT advance_received
            resp = c.post(f"/enquiry/{self.eid}/item/{self.item_id}/order",
                         data={
                             "csrf_token": tok,
                             "confirmed": "1",
                             "dispatched": "1",
                             # advance_received intentionally not sent
                         },
                         follow_redirects=True)
            self.assertEqual(resp.status_code, 200)

        db = self._get_db()
        item = db.execute("SELECT * FROM enquiry_items WHERE id=?", (self.item_id,)).fetchone()
        db.close()
        # Cascade removed: advance_received should NOT be set automatically
        self.assertEqual(item["dispatched"], 1)
        self.assertEqual(item["advance_received"], 0,
                         "Phase 3: forward cascade removed; dispatched should not auto-set advance_received")


# ---------------------------------------------------------------------------
# Phase 1+2 regression: import and run them
# ---------------------------------------------------------------------------

class TestPhase1Regression(unittest.TestCase):
    """Ensure Phase 3 changes don't break Phase 1 tests (run them here as a check)."""

    def test_phase1_all_pass(self):
        """Run phase1 tests as a subprocess to check for regressions."""
        import subprocess
        result = subprocess.run(
            ["python3", "test_phase1.py"],
            capture_output=True, text=True,
            cwd=os.path.dirname(os.path.abspath(__file__)),
        )
        self.assertIn("0 failed", result.stdout,
                      f"Phase 1 tests failed:\n{result.stdout}\n{result.stderr}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
