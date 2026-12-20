"""
Onboarding test suite — migration 036, tour persistence, checklist, help.
Run: python3 -m pytest test_onboarding.py -v
"""
import os, sys, tempfile, unittest
import app as _app

TOUR_VERSION = _app.TOUR_VERSION


def _make_client():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    _app.DB_PATH = path
    _app.init_db()
    _app.app.config["TESTING"] = True
    _app.app.config["WTF_CSRF_ENABLED"] = False
    client = _app.app.test_client()
    return client, path


def _cleanup(path):
    try:
        os.unlink(path)
    except Exception:
        pass


def _register_and_login(client, email="test@test.com", name="TestUser", admin=True):
    with _app.app.app_context():
        from werkzeug.security import generate_password_hash
        import sqlite3
        db = sqlite3.connect(_app.DB_PATH)
        db.execute(
            "INSERT INTO users (email, password, name, is_admin, is_active, created_at) "
            "VALUES (?,?,?,?,1,datetime('now'))",
            (email, generate_password_hash("pass123"), name, 1 if admin else 0),
        )
        db.commit()
        db.close()
    # Seed CSRF token via GET, then login
    client.get("/login")
    with client.session_transaction() as sess:
        tok = sess.get("_csrf_token", "x")
    client.post("/login", data={"email": email, "password": "pass123", "csrf_token": tok},
                follow_redirects=False)
    # Refresh token from post-login session
    with client.session_transaction() as sess:
        tok = sess.get("_csrf_token", tok)
    return tok


class TestMigration(unittest.TestCase):
    def setUp(self):
        self.client, self.path = _make_client()

    def tearDown(self):
        _cleanup(self.path)

    def test_table_exists(self):
        import sqlite3
        db = sqlite3.connect(self.path)
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
        self.assertIn("user_onboarding", tables)

    def test_unique_constraint(self):
        import sqlite3
        db = sqlite3.connect(self.path)
        db.execute("INSERT INTO users (email,password,name,is_admin,is_active,created_at) VALUES ('a@a.com','x','A',0,1,datetime('now'))")
        uid = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        db.execute("INSERT INTO user_onboarding (user_id, tour_version, tour_status) VALUES (?,?,?)", (uid, 1, 'pending'))
        db.commit()
        with self.assertRaises(Exception):
            db.execute("INSERT INTO user_onboarding (user_id, tour_version, tour_status) VALUES (?,?,?)", (uid, 1, 'completed'))
            db.commit()

    def test_migration_version(self):
        import sqlite3
        db = sqlite3.connect(self.path)
        v = db.execute("SELECT MAX(version) FROM schema_migrations").fetchone()[0]
        self.assertEqual(v, 36)


class TestGetOnboarding(unittest.TestCase):
    def setUp(self):
        self.client, self.path = _make_client()

    def tearDown(self):
        _cleanup(self.path)

    def test_default_pending(self):
        with _app.app.app_context():
            import sqlite3
            db = sqlite3.connect(self.path)
            db.row_factory = sqlite3.Row
            status, hidden = _app._get_onboarding(db, 999)
            self.assertEqual(status, "pending")
            self.assertFalse(hidden)

    def test_returns_stored(self):
        with _app.app.app_context():
            import sqlite3
            db = sqlite3.connect(self.path)
            db.execute("INSERT INTO users (email,password,name,is_admin,is_active,created_at) VALUES ('b@b.com','x','B',0,1,datetime('now'))")
            uid = db.execute("SELECT last_insert_rowid()").fetchone()[0]
            db.execute("INSERT INTO user_onboarding (user_id,tour_version,tour_status,checklist_hidden) VALUES (?,?,?,?)",
                       (uid, TOUR_VERSION, 'completed', 1))
            db.commit()
            db.row_factory = sqlite3.Row
            status, hidden = _app._get_onboarding(db, uid)
            self.assertEqual(status, 'completed')
            self.assertTrue(hidden)


class TestTourRoute(unittest.TestCase):
    def setUp(self):
        self.client, self.path = _make_client()
        self.tok = _register_and_login(self.client)

    def tearDown(self):
        _cleanup(self.path)

    def _post(self, url, data):
        data["csrf_token"] = self.tok
        return self.client.post(url, data=data)

    def test_dismiss_tour(self):
        r = self._post("/onboarding/tour", {"status": "dismissed"})
        self.assertEqual(r.status_code, 204)

    def test_complete_tour(self):
        r = self._post("/onboarding/tour", {"status": "completed"})
        self.assertEqual(r.status_code, 204)

    def test_bad_status_rejected(self):
        r = self._post("/onboarding/tour", {"status": "invalid"})
        self.assertEqual(r.status_code, 400)

    def test_persist_dismissed(self):
        self._post("/onboarding/tour", {"status": "dismissed"})
        import sqlite3
        db = sqlite3.connect(self.path)
        row = db.execute("SELECT tour_status FROM user_onboarding WHERE tour_version=?", (TOUR_VERSION,)).fetchone()
        self.assertEqual(row[0], "dismissed")

    def test_persist_completed(self):
        self._post("/onboarding/tour", {"status": "completed"})
        import sqlite3
        db = sqlite3.connect(self.path)
        row = db.execute("SELECT tour_status FROM user_onboarding WHERE tour_version=?", (TOUR_VERSION,)).fetchone()
        self.assertEqual(row[0], "completed")

    def test_idempotent_upsert(self):
        self._post("/onboarding/tour", {"status": "dismissed"})
        self._post("/onboarding/tour", {"status": "completed"})
        import sqlite3
        db = sqlite3.connect(self.path)
        rows = db.execute("SELECT COUNT(*) FROM user_onboarding WHERE tour_version=?", (TOUR_VERSION,)).fetchone()[0]
        self.assertEqual(rows, 1)

    def test_requires_auth(self):
        client2 = _app.app.test_client()
        r = client2.post("/onboarding/tour", data={"status": "completed"})
        # Unauthenticated POST hits CSRF check first → 403, or login redirect
        self.assertIn(r.status_code, (302, 403))

    def test_cannot_modify_other_user(self):
        """Each user gets their own row; second login gets its own record."""
        client2 = _app.app.test_client()
        tok2 = _register_and_login(client2, email="other@test.com", name="Other", admin=False)
        client2.post("/onboarding/tour", data={"status": "completed", "csrf_token": tok2})
        import sqlite3
        db = sqlite3.connect(self.path)
        rows = db.execute("SELECT COUNT(*) FROM user_onboarding").fetchone()[0]
        self.assertEqual(rows, 1)  # only other user's row; first user has none yet


class TestChecklistRoute(unittest.TestCase):
    def setUp(self):
        self.client, self.path = _make_client()
        self.tok = _register_and_login(self.client)

    def tearDown(self):
        _cleanup(self.path)

    def _post(self, url, data):
        data["csrf_token"] = self.tok
        return self.client.post(url, data=data)

    def test_hide_checklist(self):
        r = self._post("/onboarding/checklist", {"hidden": "1"})
        self.assertEqual(r.status_code, 204)
        import sqlite3
        db = sqlite3.connect(self.path)
        row = db.execute("SELECT checklist_hidden FROM user_onboarding").fetchone()
        self.assertEqual(row[0], 1)

    def test_show_checklist(self):
        self._post("/onboarding/checklist", {"hidden": "1"})
        self._post("/onboarding/checklist", {"hidden": "0"})
        import sqlite3
        db = sqlite3.connect(self.path)
        row = db.execute("SELECT checklist_hidden FROM user_onboarding").fetchone()
        self.assertEqual(row[0], 0)


class TestDashboardOnboarding(unittest.TestCase):
    def setUp(self):
        self.client, self.path = _make_client()
        self.tok = _register_and_login(self.client)

    def tearDown(self):
        _cleanup(self.path)

    def test_dashboard_loads(self):
        r = self.client.get("/dashboard")
        self.assertEqual(r.status_code, 200)

    def test_tour_invite_shown_on_first_visit(self):
        r = self.client.get("/dashboard")
        self.assertIn(b"tour-invite", r.data)
        self.assertIn(b"Start Tour", r.data)

    def test_tour_invite_absent_after_dismiss(self):
        self.client.post("/onboarding/tour", data={"status": "dismissed", "csrf_token": self.tok})
        r = self.client.get("/dashboard")
        self.assertNotIn(b"Start Tour", r.data)

    def test_tour_invite_absent_after_complete(self):
        self.client.post("/onboarding/tour", data={"status": "completed", "csrf_token": self.tok})
        r = self.client.get("/dashboard")
        self.assertNotIn(b"Start Tour", r.data)

    def test_checklist_shown_by_default(self):
        r = self.client.get("/dashboard")
        self.assertIn(b"gs-card", r.data)
        self.assertIn(b"Getting Started", r.data)

    def test_checklist_hidden_after_dismiss(self):
        self.client.post("/onboarding/checklist", data={"hidden": "1", "csrf_token": self.tok})
        r = self.client.get("/dashboard")
        # The gs-card div must not be rendered (class="gs-card"), only JS references remain
        self.assertNotIn(b'class="gs-card"', r.data)
        self.assertIn(b"Show getting-started checklist", r.data)

    def test_help_link_in_sidebar(self):
        r = self.client.get("/dashboard")
        self.assertIn(b"helpOpen", r.data)
        self.assertIn(b"Help", r.data)

    def test_tour_overlay_html_present(self):
        r = self.client.get("/dashboard")
        self.assertIn(b"tour-overlay", r.data)
        self.assertIn(b"tour-card", r.data)

    def test_different_users_independent(self):
        """User A's tour dismissal does not affect user B."""
        self.client.post("/onboarding/tour", data={"status": "dismissed", "csrf_token": self.tok})
        client2 = _app.app.test_client()
        tok2 = _register_and_login(client2, email="b@test.com", name="B", admin=False)
        r2 = client2.get("/dashboard")
        self.assertIn(b"Start Tour", r2.data)

    def test_csrf_required_on_tour_route(self):
        r = self.client.post("/onboarding/tour", data={"status": "dismissed"})  # no csrf_token
        self.assertEqual(r.status_code, 403)

    def test_csrf_required_on_checklist_route(self):
        r = self.client.post("/onboarding/checklist", data={"hidden": "1"})
        self.assertEqual(r.status_code, 403)

    def test_tip_icons_on_dashboard(self):
        """Contextual help tip icons must appear on the dashboard."""
        r = self.client.get("/dashboard")
        self.assertIn(b'class="tip"', r.data)
        self.assertIn(b"Confirmed Order Value", r.data)
        self.assertIn(b"Monthly Target Progress", r.data)

    def test_admin_sees_all_four_admin_checklist_items(self):
        """is_admin fix: admin user must see all 4 admin-only checklist items."""
        r = self.client.get("/dashboard")
        self.assertIn(b"Set up customer master", r.data)
        self.assertIn(b"Set up salespeople", r.data)
        self.assertIn(b"Import and validate Tally", r.data)
        self.assertIn(b"Enter opening raw material stock", r.data)


class TestPartnerPermissions(unittest.TestCase):
    """Non-admin partner should see tour but not admin-only steps."""
    def setUp(self):
        self.client, self.path = _make_client()
        self.tok = _register_and_login(self.client, email="p@test.com", name="Partner", admin=False)

    def tearDown(self):
        _cleanup(self.path)

    def test_partner_dashboard_loads(self):
        r = self.client.get("/dashboard")
        self.assertEqual(r.status_code, 200)

    def test_partner_sees_tour_invite(self):
        r = self.client.get("/dashboard")
        self.assertIn(b"Start Tour", r.data)

    def test_partner_checklist_no_admin_items(self):
        r = self.client.get("/dashboard")
        # 4 admin-only items must not appear for partners:
        # 1. Customer master ({% if is_admin %} block 1)
        # 2–4. Salespeople, Tally, Stock ({% if is_admin %} block 2)
        self.assertNotIn(b"Set up customer master", r.data)
        self.assertNotIn(b"Set up salespeople", r.data)
        self.assertNotIn(b"Import and validate Tally", r.data)
        self.assertNotIn(b"Enter opening raw material stock", r.data)

    def test_partner_tour_js_isadmin_false(self):
        r = self.client.get("/dashboard")
        self.assertIn(b"_isAdmin = false", r.data)


if __name__ == "__main__":
    import unittest
    result = unittest.main(exit=False, verbosity=2)
    passed = result.result.testsRun - len(result.result.failures) - len(result.result.errors)
    failed = len(result.result.failures) + len(result.result.errors)
    print(f"\nResults: {passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
