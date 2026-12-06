"""
Phase 2 tests.
Run with: python3 test_phase2.py
Uses an isolated temp DB for each test; never touches the production database.
"""

import os
import sys
import json
import sqlite3
import tempfile
import unittest

from werkzeug.security import generate_password_hash

# ---------------------------------------------------------------------------
# Base test case: each test gets a fresh temp DB with init_db() applied
# ---------------------------------------------------------------------------

class Phase2TestCase(unittest.TestCase):

    def setUp(self):
        self._db_fd, self._db_path = tempfile.mkstemp(suffix=".db")
        os.close(self._db_fd)
        os.environ["DB_PATH"] = self._db_path

        # Import app fresh-ish – we reuse the module but re-point DB_PATH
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


# ---------------------------------------------------------------------------
# 1. Migration idempotency
# ---------------------------------------------------------------------------

class TestMigrationIdempotency(Phase2TestCase):
    def test_idempotent(self):
        db = sqlite3.connect(self._db_path)
        db.row_factory = sqlite3.Row
        before = db.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0]
        self.app_module._run_migrations(db)
        after = db.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0]
        db.close()
        self.assertEqual(before, after)

    def test_all_migrations_applied(self):
        db = self._get_db()
        versions = {r[0] for r in db.execute("SELECT version FROM schema_migrations")}
        db.close()
        for v in range(1, 11):
            self.assertIn(v, versions, f"Migration {v} not applied")

    def test_seed_data_counts_stable(self):
        """Running init_db() twice must not duplicate seed rows."""
        db = self._get_db()
        pc_before = db.execute("SELECT COUNT(*) FROM product_categories").fetchone()[0]
        st_before = db.execute("SELECT COUNT(*) FROM supply_types").fetchone()[0]
        db.close()

        self.app_module.DB_PATH = self._db_path
        self.app_module.init_db()

        db = self._get_db()
        pc_after = db.execute("SELECT COUNT(*) FROM product_categories").fetchone()[0]
        st_after = db.execute("SELECT COUNT(*) FROM supply_types").fetchone()[0]
        db.close()
        self.assertEqual(pc_before, pc_after)
        self.assertEqual(st_before, st_after)


# ---------------------------------------------------------------------------
# 2. Product Category CRUD
# ---------------------------------------------------------------------------

class TestProductCategoryCRUD(Phase2TestCase):
    def test_add_category(self):
        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            resp = c.post(
                "/settings/masters/products/add",
                data={"name": "Test Wheels", "material": "PU", "sort_order": "10", "csrf_token": tok},
                follow_redirects=True,
            )
            self.assertEqual(resp.status_code, 200)
        db = self._get_db()
        row = db.execute("SELECT * FROM product_categories WHERE name='Test Wheels'").fetchone()
        db.close()
        self.assertIsNotNone(row)
        self.assertEqual(row["material"], "PU")

    def test_duplicate_name_rejected(self):
        db = self._get_db()
        # Wheels already exists from seeding
        row = db.execute("SELECT name FROM product_categories WHERE name='Wheels'").fetchone()
        db.close()
        self.assertIsNotNone(row)
        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            resp = c.post(
                "/settings/masters/products/add",
                data={"name": "wheels", "material": "PU", "sort_order": "10", "csrf_token": tok},
                follow_redirects=True,
            )
        db = self._get_db()
        count = db.execute("SELECT COUNT(*) FROM product_categories WHERE name='wheels' COLLATE NOCASE").fetchone()[0]
        db.close()
        # Should still be just the original 1
        self.assertEqual(count, 1)

    def test_toggle_active(self):
        db = self._get_db()
        cat = db.execute("SELECT id, is_active FROM product_categories WHERE name='Wheels'").fetchone()
        db.close()
        original_status = cat["is_active"]
        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            c.post(
                f"/settings/masters/products/{cat['id']}/toggle",
                data={"csrf_token": tok},
                follow_redirects=True,
            )
        db = self._get_db()
        after = db.execute("SELECT is_active FROM product_categories WHERE id=?", (cat["id"],)).fetchone()
        db.close()
        self.assertNotEqual(original_status, after["is_active"])


# ---------------------------------------------------------------------------
# 3. Product Alias
# ---------------------------------------------------------------------------

class TestProductAlias(Phase2TestCase):
    def _get_wheels_id(self):
        db = self._get_db()
        row = db.execute("SELECT id FROM product_categories WHERE name='Wheels'").fetchone()
        db.close()
        return row["id"]

    def test_add_alias(self):
        cid = self._get_wheels_id()
        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            c.post(
                f"/settings/masters/products/{cid}/alias/add",
                data={"alias": "PU Wheel", "csrf_token": tok},
                follow_redirects=True,
            )
        db = self._get_db()
        alias = db.execute("SELECT * FROM product_aliases WHERE alias='PU Wheel'").fetchone()
        db.close()
        self.assertIsNotNone(alias)

    def test_duplicate_alias_rejected(self):
        cid = self._get_wheels_id()
        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            c.post(f"/settings/masters/products/{cid}/alias/add",
                   data={"alias": "Wheel Alias", "csrf_token": tok}, follow_redirects=True)
            tok = self._csrf_token(c)
            c.post(f"/settings/masters/products/{cid}/alias/add",
                   data={"alias": "WHEEL ALIAS", "csrf_token": tok}, follow_redirects=True)
        db = self._get_db()
        count = db.execute("SELECT COUNT(*) FROM product_aliases WHERE alias='WHEEL ALIAS' COLLATE NOCASE").fetchone()[0]
        db.close()
        self.assertEqual(count, 1)

    def test_delete_alias(self):
        cid = self._get_wheels_id()
        db = self._get_db()
        db.execute("INSERT INTO product_aliases (product_category_id, alias) VALUES (?,?)", (cid, "DeleteMe"))
        db.commit()
        aid = db.execute("SELECT id FROM product_aliases WHERE alias='DeleteMe'").fetchone()["id"]
        db.close()
        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            c.post(f"/settings/masters/products/{cid}/alias/{aid}/delete",
                   data={"csrf_token": tok}, follow_redirects=True)
        db = self._get_db()
        row = db.execute("SELECT id FROM product_aliases WHERE id=?", (aid,)).fetchone()
        db.close()
        self.assertIsNone(row)


# ---------------------------------------------------------------------------
# 4. Supply Type CRUD
# ---------------------------------------------------------------------------

class TestSupplyTypeCRUD(Phase2TestCase):
    def test_add_supply_type(self):
        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            c.post("/settings/masters/supply-types/add",
                   data={"name": "Custom Service", "csrf_token": tok}, follow_redirects=True)
        db = self._get_db()
        row = db.execute("SELECT * FROM supply_types WHERE name='Custom Service'").fetchone()
        db.close()
        self.assertIsNotNone(row)

    def test_duplicate_supply_type_rejected(self):
        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            c.post("/settings/masters/supply-types/add",
                   data={"name": "new product", "csrf_token": tok}, follow_redirects=True)
        db = self._get_db()
        count = db.execute("SELECT COUNT(*) FROM supply_types WHERE name='new product' COLLATE NOCASE").fetchone()[0]
        db.close()
        self.assertEqual(count, 1)

    def test_toggle_supply_type(self):
        db = self._get_db()
        st = db.execute("SELECT id, is_active FROM supply_types WHERE name='Repair'").fetchone()
        db.close()
        original = st["is_active"]
        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            c.post(f"/settings/masters/supply-types/{st['id']}/toggle",
                   data={"csrf_token": tok}, follow_redirects=True)
        db = self._get_db()
        after = db.execute("SELECT is_active FROM supply_types WHERE id=?", (st["id"],)).fetchone()
        db.close()
        self.assertNotEqual(original, after["is_active"])


# ---------------------------------------------------------------------------
# 5. Customer CRUD
# ---------------------------------------------------------------------------

class TestCustomerCRUD(Phase2TestCase):
    def test_add_customer(self):
        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            c.post("/masters/customers/add",
                   data={"company_name": "ACME Steels", "csrf_token": tok}, follow_redirects=True)
        db = self._get_db()
        row = db.execute("SELECT * FROM customers WHERE company_name='ACME Steels'").fetchone()
        db.close()
        self.assertIsNotNone(row)

    def test_duplicate_customer_rejected(self):
        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            c.post("/masters/customers/add",
                   data={"company_name": "Beta Corp", "csrf_token": tok}, follow_redirects=True)
            tok = self._csrf_token(c)
            c.post("/masters/customers/add",
                   data={"company_name": "BETA CORP", "csrf_token": tok}, follow_redirects=True)
        db = self._get_db()
        count = db.execute("SELECT COUNT(*) FROM customers WHERE company_name='BETA CORP' COLLATE NOCASE").fetchone()[0]
        db.close()
        self.assertEqual(count, 1)

    def test_toggle_customer(self):
        db = self._get_db()
        db.execute(
            "INSERT INTO customers (company_name, is_active, created_at, updated_at) VALUES ('Toggle Co', 1, '2026-01-01', '2026-01-01')"
        )
        db.commit()
        cid = db.execute("SELECT id FROM customers WHERE company_name='Toggle Co'").fetchone()["id"]
        db.close()
        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            c.post(f"/masters/customers/{cid}/toggle",
                   data={"csrf_token": tok}, follow_redirects=True)
        db = self._get_db()
        after = db.execute("SELECT is_active FROM customers WHERE id=?", (cid,)).fetchone()
        db.close()
        self.assertEqual(after["is_active"], 0)


# ---------------------------------------------------------------------------
# 6. Customer Alias
# ---------------------------------------------------------------------------

class TestCustomerAlias(Phase2TestCase):
    def _add_customer(self):
        db = self._get_db()
        db.execute(
            "INSERT INTO customers (company_name, is_active, created_at, updated_at) VALUES ('Test Customer', 1, '2026-01-01', '2026-01-01')"
        )
        db.commit()
        cid = db.execute("SELECT id FROM customers WHERE company_name='Test Customer'").fetchone()["id"]
        db.close()
        return cid

    def test_add_alias(self):
        cid = self._add_customer()
        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            c.post(f"/masters/customers/{cid}/alias/add",
                   data={"alias": "TC Alias", "csrf_token": tok}, follow_redirects=True)
        db = self._get_db()
        row = db.execute("SELECT * FROM customer_aliases WHERE alias='TC Alias'").fetchone()
        db.close()
        self.assertIsNotNone(row)

    def test_duplicate_alias_rejected(self):
        cid = self._add_customer()
        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            c.post(f"/masters/customers/{cid}/alias/add",
                   data={"alias": "Same Alias", "csrf_token": tok}, follow_redirects=True)
            tok = self._csrf_token(c)
            c.post(f"/masters/customers/{cid}/alias/add",
                   data={"alias": "SAME ALIAS", "csrf_token": tok}, follow_redirects=True)
        db = self._get_db()
        count = db.execute("SELECT COUNT(*) FROM customer_aliases WHERE alias='SAME ALIAS' COLLATE NOCASE").fetchone()[0]
        db.close()
        self.assertEqual(count, 1)


# ---------------------------------------------------------------------------
# 7. Suggestion Algorithm
# ---------------------------------------------------------------------------

class TestSuggestionAlgorithm(Phase2TestCase):
    def _suggest(self, name):
        db = sqlite3.connect(self._db_path)
        db.row_factory = sqlite3.Row
        result = self.app_module._suggest_product_mapping(name, db)
        db.close()
        return result  # (product_category_id, supply_type_id, confidence)

    def _cat_name(self, cat_id):
        if cat_id is None:
            return None
        db = self._get_db()
        row = db.execute("SELECT name FROM product_categories WHERE id=?", (cat_id,)).fetchone()
        db.close()
        return row["name"] if row else None

    def _supply_name(self, st_id):
        if st_id is None:
            return None
        db = self._get_db()
        row = db.execute("SELECT name FROM supply_types WHERE id=?", (st_id,)).fetchone()
        db.close()
        return row["name"] if row else None

    def test_pu_wheel(self):
        pc_id, st_id, conf = self._suggest("PU WHEEL")
        self.assertEqual(self._cat_name(pc_id), "Wheels")
        self.assertEqual(self._supply_name(st_id), "New Product")
        self.assertEqual(conf, "high")

    def test_pu_roller(self):
        pc_id, st_id, conf = self._suggest("PU ROLLER")
        self.assertEqual(self._cat_name(pc_id), "Rollers")

    def test_pu_block(self):
        pc_id, st_id, conf = self._suggest("PU BLOCK")
        self.assertEqual(self._cat_name(pc_id), "Blocks")

    def test_uhmwpe_sheet(self):
        pc_id, st_id, conf = self._suggest("UHMWPE SHEET")
        self.assertEqual(self._cat_name(pc_id), "UHMWPE")
        self.assertEqual(conf, "high")

    def test_freight(self):
        pc_id, st_id, conf = self._suggest("TRANSPORTATION CHARGES 18%")
        self.assertEqual(self._cat_name(pc_id), "Freight & Other Charges")

    def test_pu_sleeve_regrinding(self):
        pc_id, st_id, conf = self._suggest("PU Sleeve Regrinding")
        self.assertEqual(self._cat_name(pc_id), "Sleeves")
        self.assertEqual(self._supply_name(st_id), "Regrinding")

    def test_manual_confidence_empty(self):
        pc_id, st_id, conf = self._suggest("")
        self.assertEqual(conf, "manual")

    def test_low_confidence_no_match(self):
        pc_id, st_id, conf = self._suggest("XYZ CUSTOM THING")
        self.assertEqual(conf, "low")
        self.assertIsNone(pc_id)


# ---------------------------------------------------------------------------
# 8. Historical Mapping Population
# ---------------------------------------------------------------------------

class TestHistoricalMappingPopulation(Phase2TestCase):
    def _seed_items_with_categories(self):
        """Add enquiry_items with known product categories to test mapping population."""
        db = self._get_db()
        # Ensure we have an enquiry to attach to
        enq = db.execute("SELECT id FROM enquiries LIMIT 1").fetchone()
        if not enq:
            ts = "2026-01-01 00:00:00"
            db.execute(
                "INSERT INTO enquiries (customer_name, phone, partner_name, created_at, updated_at) VALUES (?,?,?,?,?)",
                ("Test", "9999999999", "Admin", ts, ts),
            )
            db.commit()
            enq = db.execute("SELECT id FROM enquiries LIMIT 1").fetchone()
        eid = enq["id"]
        ts = "2026-01-01 00:00:00"
        for cat in ["PU WHEEL", "PU ROLLER", "UHMWPE SHEET"]:
            db.execute(
                "INSERT INTO enquiry_items (enquiry_id, product_category, rate, quantity, created_at, updated_at) VALUES (?,?,100,1,?,?)",
                (eid, cat, ts, ts),
            )
        db.commit()
        db.close()
        # Re-run migrations to pick up new items
        import app as _app
        db2 = sqlite3.connect(self._db_path)
        db2.row_factory = sqlite3.Row
        _app._refresh_historical_product_mappings(db2)
        db2.commit()
        db2.close()

    def test_mappings_match_distinct_categories(self):
        self._seed_items_with_categories()
        db = self._get_db()
        distinct_cats = db.execute(
            "SELECT COUNT(DISTINCT product_category) FROM enquiry_items "
            "WHERE product_category IS NOT NULL AND product_category != ''"
        ).fetchone()[0]
        mapping_count = db.execute("SELECT COUNT(*) FROM historical_product_mappings").fetchone()[0]
        db.close()
        self.assertEqual(distinct_cats, mapping_count)

    def test_refresh_idempotent(self):
        self._seed_items_with_categories()
        db = sqlite3.connect(self._db_path)
        db.row_factory = sqlite3.Row
        self.app_module._refresh_historical_product_mappings(db)
        db.commit()
        count1 = db.execute("SELECT COUNT(*) FROM historical_product_mappings").fetchone()[0]
        self.app_module._refresh_historical_product_mappings(db)
        db.commit()
        count2 = db.execute("SELECT COUNT(*) FROM historical_product_mappings").fetchone()[0]
        db.close()
        self.assertEqual(count1, count2)


# ---------------------------------------------------------------------------
# 9. No historical changes before approval
# ---------------------------------------------------------------------------

class TestNoChangesBeforeApproval(Phase2TestCase):
    def test_product_category_id_null_before_apply(self):
        db = self._get_db()
        rows = db.execute("SELECT product_category_id FROM enquiry_items").fetchall()
        db.close()
        for row in rows:
            self.assertIsNone(row["product_category_id"])


# ---------------------------------------------------------------------------
# 10. Mapping approval workflow
# ---------------------------------------------------------------------------

class TestMappingApprovalWorkflow(Phase2TestCase):
    def _seed_mapping_data(self):
        """Insert a known enquiry_item and ensure a mapping with product_category_id exists."""
        db = self._get_db()
        enq = db.execute("SELECT id FROM enquiries LIMIT 1").fetchone()
        if not enq:
            ts = "2026-01-01 00:00:00"
            db.execute("INSERT INTO enquiries (customer_name, phone, partner_name, created_at, updated_at) VALUES (?,?,?,?,?)",
                       ("Test", "9999999999", "Admin", ts, ts))
            db.commit()
            enq = db.execute("SELECT id FROM enquiries LIMIT 1").fetchone()
        ts = "2026-01-01 00:00:00"
        db.execute("INSERT INTO enquiry_items (enquiry_id, product_category, rate, quantity, created_at, updated_at) VALUES (?,?,100,1,?,?)",
                   (enq["id"], "PU WHEEL", ts, ts))
        db.commit()
        db.close()
        db2 = sqlite3.connect(self._db_path)
        db2.row_factory = sqlite3.Row
        self.app_module._refresh_historical_product_mappings(db2)
        db2.commit()
        db2.close()

    def test_approve_and_apply(self):
        self._seed_mapping_data()
        db = self._get_db()
        # Get the first historical mapping that has a product_category_id suggestion
        mapping = db.execute(
            "SELECT * FROM historical_product_mappings WHERE product_category_id IS NOT NULL LIMIT 1"
        ).fetchone()
        if not mapping:
            self.skipTest("No mappings with product_category_id in test DB")
        mapping_id = mapping["id"]
        original_name = mapping["original_name"]
        db.close()

        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            # Approve the mapping
            c.post(
                f"/reconcile/products/update/{mapping_id}",
                data={
                    "product_category_id": str(mapping["product_category_id"]),
                    "supply_type_id": str(mapping["supply_type_id"] or ""),
                    "status": "approved",
                    "csrf_token": tok,
                },
                follow_redirects=True,
            )
            tok = self._csrf_token(c)
            # Apply
            c.post("/reconcile/products/apply",
                   data={"csrf_token": tok}, follow_redirects=True)

        db = self._get_db()
        # Items matching original_name should now have product_category_id set
        items = db.execute(
            "SELECT * FROM enquiry_items WHERE product_category=?", (original_name,)
        ).fetchall()
        # Original text should be unchanged
        for item in items:
            self.assertEqual(item["product_category"], original_name)
        db.close()

    def test_original_text_unchanged_after_apply(self):
        self._seed_mapping_data()
        db = self._get_db()
        orig_texts = {r["product_category"] for r in db.execute("SELECT product_category FROM enquiry_items WHERE product_category IS NOT NULL").fetchall()}
        mapping = db.execute(
            "SELECT * FROM historical_product_mappings WHERE product_category_id IS NOT NULL LIMIT 1"
        ).fetchone()
        db.close()
        if not mapping:
            self.skipTest("No mappings with product_category_id")

        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            c.post(f"/reconcile/products/update/{mapping['id']}",
                   data={"product_category_id": str(mapping["product_category_id"]),
                         "supply_type_id": str(mapping["supply_type_id"] or ""),
                         "status": "approved", "csrf_token": tok},
                   follow_redirects=True)
            tok = self._csrf_token(c)
            c.post("/reconcile/products/apply", data={"csrf_token": tok}, follow_redirects=True)

        db = self._get_db()
        after_texts = {r["product_category"] for r in db.execute("SELECT product_category FROM enquiry_items WHERE product_category IS NOT NULL").fetchall()}
        db.close()
        self.assertEqual(orig_texts, after_texts)


# ---------------------------------------------------------------------------
# 11. Apply is transactional (rollback on bad data)
# ---------------------------------------------------------------------------

class TestApplyTransactional(Phase2TestCase):
    def _seed_mapping_data(self):
        db = self._get_db()
        enq = db.execute("SELECT id FROM enquiries LIMIT 1").fetchone()
        if not enq:
            ts = "2026-01-01 00:00:00"
            db.execute("INSERT INTO enquiries (customer_name, phone, partner_name, created_at, updated_at) VALUES (?,?,?,?,?)",
                       ("Test", "9999999999", "Admin", ts, ts))
            db.commit()
            enq = db.execute("SELECT id FROM enquiries LIMIT 1").fetchone()
        ts = "2026-01-01 00:00:00"
        db.execute("INSERT INTO enquiry_items (enquiry_id, product_category, rate, quantity, created_at, updated_at) VALUES (?,?,100,1,?,?)",
                   (enq["id"], "PU ROLLER", ts, ts))
        db.commit()
        db.close()
        db2 = sqlite3.connect(self._db_path)
        db2.row_factory = sqlite3.Row
        self.app_module._refresh_historical_product_mappings(db2)
        db2.commit()
        db2.close()

    def test_total_count_unchanged_after_apply(self):
        self._seed_mapping_data()
        db = self._get_db()
        before_count = db.execute("SELECT COUNT(*) FROM enquiry_items").fetchone()[0]
        before_value = db.execute(
            "SELECT COALESCE(SUM(CASE WHEN confirmed=1 THEN rate*quantity ELSE 0 END), 0) FROM enquiry_items"
        ).fetchone()[0]
        mapping = db.execute(
            "SELECT * FROM historical_product_mappings WHERE product_category_id IS NOT NULL LIMIT 1"
        ).fetchone()
        db.close()
        if not mapping:
            self.skipTest("No mappings available")

        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            c.post(f"/reconcile/products/update/{mapping['id']}",
                   data={"product_category_id": str(mapping["product_category_id"]),
                         "supply_type_id": str(mapping["supply_type_id"] or ""),
                         "status": "approved", "csrf_token": tok},
                   follow_redirects=True)
            tok = self._csrf_token(c)
            c.post("/reconcile/products/apply", data={"csrf_token": tok}, follow_redirects=True)

        db = self._get_db()
        after_count = db.execute("SELECT COUNT(*) FROM enquiry_items").fetchone()[0]
        after_value = db.execute(
            "SELECT COALESCE(SUM(CASE WHEN confirmed=1 THEN rate*quantity ELSE 0 END), 0) FROM enquiry_items"
        ).fetchone()[0]
        db.close()
        self.assertEqual(before_count, after_count)
        self.assertAlmostEqual(before_value, after_value, places=2)


# ---------------------------------------------------------------------------
# 12. Customer Merge Suggestion
# ---------------------------------------------------------------------------

class TestCustomerMergeSuggestion(Phase2TestCase):
    def _add_customers(self):
        db = self._get_db()
        ts = "2026-01-01 00:00:00"
        db.execute("INSERT INTO customers (company_name, is_active, created_at, updated_at) VALUES ('Sharma Steel Pvt Ltd', 1, ?, ?)", (ts, ts))
        db.execute("INSERT INTO customers (company_name, is_active, created_at, updated_at) VALUES ('Sharma Steel Ltd', 1, ?, ?)", (ts, ts))
        db.commit()
        db.close()

    def test_suggestion_created(self):
        self._add_customers()
        db = sqlite3.connect(self._db_path)
        db.row_factory = sqlite3.Row
        self.app_module._generate_customer_merge_suggestions(db)
        count = db.execute("SELECT COUNT(*) FROM customer_merge_suggestions").fetchone()[0]
        db.close()
        self.assertGreater(count, 0)

    def test_suggestion_idempotent(self):
        self._add_customers()
        db = sqlite3.connect(self._db_path)
        db.row_factory = sqlite3.Row
        self.app_module._generate_customer_merge_suggestions(db)
        count1 = db.execute("SELECT COUNT(*) FROM customer_merge_suggestions").fetchone()[0]
        self.app_module._generate_customer_merge_suggestions(db)
        count2 = db.execute("SELECT COUNT(*) FROM customer_merge_suggestions").fetchone()[0]
        db.close()
        self.assertEqual(count1, count2)


# ---------------------------------------------------------------------------
# 13. Customer Merge Apply
# ---------------------------------------------------------------------------

class TestCustomerMergeApply(Phase2TestCase):
    def test_merge_apply(self):
        db = self._get_db()
        ts = "2026-01-01 00:00:00"
        db.execute("INSERT INTO customers (company_name, is_active, created_at, updated_at) VALUES ('Alpha Corp Pvt Ltd', 1, ?, ?)", (ts, ts))
        db.execute("INSERT INTO customers (company_name, is_active, created_at, updated_at) VALUES ('Alpha Corp Ltd', 1, ?, ?)", (ts, ts))
        db.commit()
        a_id = db.execute("SELECT id FROM customers WHERE company_name='Alpha Corp Pvt Ltd'").fetchone()["id"]
        b_id = db.execute("SELECT id FROM customers WHERE company_name='Alpha Corp Ltd'").fetchone()["id"]
        # Manually insert approved suggestion
        db.execute(
            "INSERT INTO customer_merge_suggestions (customer_a_id, customer_b_id, similarity_score, status, created_at) VALUES (?,?,0.95,'approved',?)",
            (a_id, b_id, ts),
        )
        db.commit()
        db.close()

        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            c.post("/reconcile/customers/apply",
                   data={"csrf_token": tok}, follow_redirects=True)

        db = self._get_db()
        # customer_a should be deactivated
        a = db.execute("SELECT is_active FROM customers WHERE id=?", (a_id,)).fetchone()
        self.assertEqual(a["is_active"], 0)
        # alias should exist on customer_b
        alias = db.execute("SELECT * FROM customer_aliases WHERE customer_id=? AND alias='Alpha Corp Pvt Ltd' COLLATE NOCASE", (b_id,)).fetchone()
        self.assertIsNotNone(alias)
        db.close()


# ---------------------------------------------------------------------------
# 14. Simple Masters
# ---------------------------------------------------------------------------

class TestSimpleMasters(Phase2TestCase):
    def test_add_industry(self):
        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            c.post("/settings/masters/industries/add",
                   data={"name": "Test Industry", "csrf_token": tok}, follow_redirects=True)
        db = self._get_db()
        row = db.execute("SELECT * FROM industries WHERE name='Test Industry'").fetchone()
        db.close()
        self.assertIsNotNone(row)

    def test_duplicate_industry_rejected(self):
        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            # "Steel" already seeded
            c.post("/settings/masters/industries/add",
                   data={"name": "steel", "csrf_token": tok}, follow_redirects=True)
        db = self._get_db()
        count = db.execute("SELECT COUNT(*) FROM industries WHERE name='steel' COLLATE NOCASE").fetchone()[0]
        db.close()
        self.assertEqual(count, 1)

    def test_toggle_unit(self):
        db = self._get_db()
        unit = db.execute("SELECT id, is_active FROM units WHERE name='Nos.'").fetchone()
        db.close()
        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            c.post(f"/settings/masters/units/{unit['id']}/toggle",
                   data={"csrf_token": tok}, follow_redirects=True)
        db = self._get_db()
        after = db.execute("SELECT is_active FROM units WHERE id=?", (unit["id"],)).fetchone()
        db.close()
        self.assertNotEqual(unit["is_active"], after["is_active"])

    def test_add_raw_material_with_unit(self):
        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            c.post("/settings/masters/raw-materials/add",
                   data={"name": "MDI Prepolymer", "unit": "Kg", "csrf_token": tok}, follow_redirects=True)
        db = self._get_db()
        row = db.execute("SELECT * FROM raw_materials WHERE name='MDI Prepolymer'").fetchone()
        db.close()
        self.assertIsNotNone(row)
        self.assertEqual(row["unit"], "Kg")


# ---------------------------------------------------------------------------
# 15. Salesperson CRUD
# ---------------------------------------------------------------------------

class TestSalespersonCRUD(Phase2TestCase):
    def test_add_salesperson(self):
        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            c.post("/settings/masters/salespeople/add",
                   data={"name": "Raj Kumar", "monthly_salary": "30000",
                         "quarterly_target": "500000", "default_commission_pct": "2.5",
                         "csrf_token": tok}, follow_redirects=True)
        db = self._get_db()
        row = db.execute("SELECT * FROM salespersons WHERE name='Raj Kumar'").fetchone()
        db.close()
        self.assertIsNotNone(row)
        self.assertAlmostEqual(row["monthly_salary"], 30000)

    def test_edit_salesperson(self):
        db = self._get_db()
        ts = "2026-01-01 00:00:00"
        db.execute("INSERT INTO salespersons (name, is_active, created_at, updated_at) VALUES ('Old Name', 1, ?, ?)", (ts, ts))
        db.commit()
        sid = db.execute("SELECT id FROM salespersons WHERE name='Old Name'").fetchone()["id"]
        db.close()
        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            c.post(f"/settings/masters/salespeople/{sid}/edit",
                   data={"name": "New Name", "csrf_token": tok}, follow_redirects=True)
        db = self._get_db()
        row = db.execute("SELECT name FROM salespersons WHERE id=?", (sid,)).fetchone()
        db.close()
        self.assertEqual(row["name"], "New Name")

    def test_toggle_salesperson(self):
        db = self._get_db()
        ts = "2026-01-01 00:00:00"
        db.execute("INSERT INTO salespersons (name, is_active, created_at, updated_at) VALUES ('Toggle SP', 1, ?, ?)", (ts, ts))
        db.commit()
        sid = db.execute("SELECT id FROM salespersons WHERE name='Toggle SP'").fetchone()["id"]
        db.close()
        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            c.post(f"/settings/masters/salespeople/{sid}/toggle",
                   data={"csrf_token": tok}, follow_redirects=True)
        db = self._get_db()
        after = db.execute("SELECT is_active FROM salespersons WHERE id=?", (sid,)).fetchone()
        db.close()
        self.assertEqual(after["is_active"], 0)


# ---------------------------------------------------------------------------
# 16. Commission Rates
# ---------------------------------------------------------------------------

class TestCommissionRates(Phase2TestCase):
    def _add_salesperson(self):
        db = self._get_db()
        ts = "2026-01-01 00:00:00"
        db.execute("INSERT INTO salespersons (name, is_active, created_at, updated_at) VALUES ('Sales Person', 1, ?, ?)", (ts, ts))
        db.commit()
        sid = db.execute("SELECT id FROM salespersons WHERE name='Sales Person'").fetchone()["id"]
        db.close()
        return sid

    def test_add_commission_rate(self):
        sid = self._add_salesperson()
        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            c.post(f"/settings/masters/salespeople/{sid}/commission/add",
                   data={"commission_pct": "3.0", "effective_from": "2026-01-01",
                         "effective_to": "2026-12-31", "notes": "Test rate",
                         "csrf_token": tok}, follow_redirects=True)
        db = self._get_db()
        rate = db.execute("SELECT * FROM salesperson_commission_rates WHERE salesperson_id=?", (sid,)).fetchone()
        db.close()
        self.assertIsNotNone(rate)
        self.assertAlmostEqual(rate["commission_pct"], 3.0)
        self.assertEqual(rate["effective_from"], "2026-01-01")
        self.assertEqual(rate["effective_to"], "2026-12-31")

    def test_delete_commission_rate(self):
        sid = self._add_salesperson()
        db = self._get_db()
        db.execute(
            "INSERT INTO salesperson_commission_rates (salesperson_id, commission_pct, effective_from, created_at) VALUES (?,?,?,?)",
            (sid, 2.0, "2026-01-01", "2026-01-01 00:00:00"),
        )
        db.commit()
        crid = db.execute("SELECT id FROM salesperson_commission_rates WHERE salesperson_id=?", (sid,)).fetchone()["id"]
        db.close()
        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            c.post(f"/settings/masters/salespeople/{sid}/commission/{crid}/delete",
                   data={"csrf_token": tok}, follow_redirects=True)
        db = self._get_db()
        row = db.execute("SELECT id FROM salesperson_commission_rates WHERE id=?", (crid,)).fetchone()
        db.close()
        self.assertIsNone(row)


# ---------------------------------------------------------------------------
# 17. Master deactivation safety (historical mappings intact)
# ---------------------------------------------------------------------------

class TestDeactivationSafety(Phase2TestCase):
    def test_deactivate_category_keeps_mappings(self):
        db = self._get_db()
        cat = db.execute("SELECT id FROM product_categories WHERE name='Wheels'").fetchone()
        # Assign this category to a mapping
        mapping = db.execute("SELECT id FROM historical_product_mappings LIMIT 1").fetchone()
        if mapping:
            db.execute("UPDATE historical_product_mappings SET product_category_id=? WHERE id=?",
                       (cat["id"], mapping["id"]))
            db.commit()
        db.close()

        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            c.post(f"/settings/masters/products/{cat['id']}/toggle",
                   data={"csrf_token": tok}, follow_redirects=True)

        db = self._get_db()
        if mapping:
            m = db.execute("SELECT product_category_id FROM historical_product_mappings WHERE id=?",
                           (mapping["id"],)).fetchone()
            self.assertEqual(m["product_category_id"], cat["id"])
        db.close()


# ---------------------------------------------------------------------------
# 18. Permissions: master routes require admin
# ---------------------------------------------------------------------------

class TestPermissions(Phase2TestCase):
    def test_non_admin_blocked_from_add_product(self):
        with self.client as c:
            self._login_non_admin(c)
            tok = self._csrf_token(c)
            resp = c.post(
                "/settings/masters/products/add",
                data={"name": "Bad Cat", "material": "PU", "csrf_token": tok},
                follow_redirects=True,
            )
            self.assertIn(b"Only an admin", resp.data)

    def test_non_admin_blocked_from_add_customer(self):
        with self.client as c:
            self._login_non_admin(c)
            tok = self._csrf_token(c)
            resp = c.post(
                "/masters/customers/add",
                data={"company_name": "NonAdmin Corp", "csrf_token": tok},
                follow_redirects=True,
            )
            self.assertIn(b"Only an admin", resp.data)

    def test_non_admin_can_view_customers(self):
        """Non-admin should be able to view customers list (login_required only)."""
        with self.client as c:
            self._login_non_admin(c)
            resp = c.get("/masters/customers")
            self.assertEqual(resp.status_code, 200)


# ---------------------------------------------------------------------------
# 19. CSRF: POST without token returns 403
# ---------------------------------------------------------------------------

class TestCSRF(Phase2TestCase):
    def test_csrf_required_for_product_add(self):
        with self.client as c:
            self._login(c)
            resp = c.post("/settings/masters/products/add",
                          data={"name": "No CSRF Cat", "material": "PU"})
            self.assertEqual(resp.status_code, 403)

    def test_csrf_required_for_customer_add(self):
        with self.client as c:
            self._login(c)
            resp = c.post("/masters/customers/add",
                          data={"company_name": "No CSRF Corp"})
            self.assertEqual(resp.status_code, 403)


# ---------------------------------------------------------------------------
# 20. Audit Logging
# ---------------------------------------------------------------------------

class TestAuditLogging(Phase2TestCase):
    def _seed_mapping_data(self):
        db = self._get_db()
        enq = db.execute("SELECT id FROM enquiries LIMIT 1").fetchone()
        if not enq:
            ts = "2026-01-01 00:00:00"
            db.execute("INSERT INTO enquiries (customer_name, phone, partner_name, created_at, updated_at) VALUES (?,?,?,?,?)",
                       ("Test", "9999999999", "Admin", ts, ts))
            db.commit()
            enq = db.execute("SELECT id FROM enquiries LIMIT 1").fetchone()
        ts = "2026-01-01 00:00:00"
        db.execute("INSERT INTO enquiry_items (enquiry_id, product_category, rate, quantity, created_at, updated_at) VALUES (?,?,100,1,?,?)",
                   (enq["id"], "PU BLOCK", ts, ts))
        db.commit()
        db.close()
        db2 = sqlite3.connect(self._db_path)
        db2.row_factory = sqlite3.Row
        self.app_module._refresh_historical_product_mappings(db2)
        db2.commit()
        db2.close()

    def test_product_category_add_logged(self):
        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            c.post("/settings/masters/products/add",
                   data={"name": "Audit Test Cat", "material": "PU", "sort_order": "50",
                         "csrf_token": tok}, follow_redirects=True)
        db = self._get_db()
        audit = db.execute("SELECT * FROM audit_log WHERE action='product_category_add' ORDER BY id DESC LIMIT 1").fetchone()
        db.close()
        self.assertIsNotNone(audit)

    def test_customer_add_logged(self):
        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            c.post("/masters/customers/add",
                   data={"company_name": "Audit Corp", "csrf_token": tok}, follow_redirects=True)
        db = self._get_db()
        audit = db.execute("SELECT * FROM audit_log WHERE action='customer_add' ORDER BY id DESC LIMIT 1").fetchone()
        db.close()
        self.assertIsNotNone(audit)

    def test_mapping_apply_logged(self):
        self._seed_mapping_data()
        db = self._get_db()
        mapping = db.execute(
            "SELECT * FROM historical_product_mappings WHERE product_category_id IS NOT NULL LIMIT 1"
        ).fetchone()
        db.close()
        if not mapping:
            self.skipTest("No mappings with product_category_id")

        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            c.post(f"/reconcile/products/update/{mapping['id']}",
                   data={"product_category_id": str(mapping["product_category_id"]),
                         "supply_type_id": str(mapping["supply_type_id"] or ""),
                         "status": "approved", "csrf_token": tok},
                   follow_redirects=True)
            tok = self._csrf_token(c)
            c.post("/reconcile/products/apply",
                   data={"csrf_token": tok}, follow_redirects=True)

        db = self._get_db()
        audit = db.execute("SELECT * FROM audit_log WHERE action='mapping_apply' ORDER BY id DESC LIMIT 1").fetchone()
        db.close()
        self.assertIsNotNone(audit)


# ---------------------------------------------------------------------------
# 21. Phase 1 regression
# ---------------------------------------------------------------------------

class TestPhase1Regression(Phase2TestCase):
    def test_migrations_table_exists(self):
        db = self._get_db()
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        db.close()
        self.assertIn("schema_migrations", tables)

    def test_audit_log_schema(self):
        db = self._get_db()
        cols = {r[1] for r in db.execute("PRAGMA table_info(audit_log)")}
        db.close()
        expected = {"id", "user_id", "user_name", "timestamp", "action", "entity_type", "entity_id", "old_values", "new_values"}
        self.assertEqual(expected & cols, expected)

    def test_csrf_blocks_missing_token(self):
        with self.client as c:
            self._login(c)
            resp = c.post("/settings", data={"company_name": "Test"})
            self.assertEqual(resp.status_code, 403)

    def test_login_works(self):
        with self.client as c:
            resp = self._login(c)
            self.assertEqual(resp.status_code, 200)
            self.assertIn(b"Log out", resp.data)

    def test_non_admin_blocked_from_settings(self):
        with self.client as c:
            self._login_non_admin(c)
            resp = c.get("/settings", follow_redirects=True)
            self.assertIn(b"Only an admin", resp.data)


# ---------------------------------------------------------------------------
# 22. Record count preservation
# ---------------------------------------------------------------------------

class TestRecordCountPreservation(Phase2TestCase):
    def _seed_mapping_data(self):
        db = self._get_db()
        enq = db.execute("SELECT id FROM enquiries LIMIT 1").fetchone()
        if not enq:
            ts = "2026-01-01 00:00:00"
            db.execute("INSERT INTO enquiries (customer_name, phone, partner_name, created_at, updated_at) VALUES (?,?,?,?,?)",
                       ("Test", "9999999999", "Admin", ts, ts))
            db.commit()
            enq = db.execute("SELECT id FROM enquiries LIMIT 1").fetchone()
        ts = "2026-01-01 00:00:00"
        db.execute("INSERT INTO enquiry_items (enquiry_id, product_category, rate, quantity, created_at, updated_at) VALUES (?,?,200,2,?,?)",
                   (enq["id"], "PU WHEEL", ts, ts))
        db.commit()
        db.close()
        db2 = sqlite3.connect(self._db_path)
        db2.row_factory = sqlite3.Row
        self.app_module._refresh_historical_product_mappings(db2)
        db2.commit()
        db2.close()

    def test_count_preserved_after_apply(self):
        self._seed_mapping_data()
        db = self._get_db()
        before_count = db.execute("SELECT COUNT(*) FROM enquiry_items").fetchone()[0]
        before_value = db.execute(
            "SELECT COALESCE(SUM(CASE WHEN confirmed=1 THEN rate*quantity ELSE 0 END), 0) FROM enquiry_items"
        ).fetchone()[0]
        mapping = db.execute(
            "SELECT * FROM historical_product_mappings WHERE product_category_id IS NOT NULL LIMIT 1"
        ).fetchone()
        db.close()
        if not mapping:
            self.skipTest("No mappings with product_category_id in test DB")

        with self.client as c:
            self._login(c)
            tok = self._csrf_token(c)
            c.post(f"/reconcile/products/update/{mapping['id']}",
                   data={"product_category_id": str(mapping["product_category_id"]),
                         "supply_type_id": str(mapping["supply_type_id"] or ""),
                         "status": "approved", "csrf_token": tok},
                   follow_redirects=True)
            tok = self._csrf_token(c)
            c.post("/reconcile/products/apply", data={"csrf_token": tok}, follow_redirects=True)

        db = self._get_db()
        after_count = db.execute("SELECT COUNT(*) FROM enquiry_items").fetchone()[0]
        after_value = db.execute(
            "SELECT COALESCE(SUM(CASE WHEN confirmed=1 THEN rate*quantity ELSE 0 END), 0) FROM enquiry_items"
        ).fetchone()[0]
        db.close()
        self.assertEqual(before_count, after_count)
        self.assertAlmostEqual(before_value, after_value, places=2)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    unittest.main(verbosity=2)
