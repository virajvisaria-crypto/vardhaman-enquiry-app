"""test_phase6b.py — Phase 6B: Weekly Email Framework

Covers:
  - Migration 035: weekly_email_log table and default settings
  - _compose_weekly_email_body() content and structure
  - /sales/weekly-review/preview-email (GET, auth/admin guards)
  - /sales/weekly-review/send-test-email (POST, guards, SMTP-not-configured path)
  - weekly_email_log insertion on successful send
  - send_weekly_report.py: disabled guard, no-recipients guard, double-send guard,
    failed-send log, successful send log
"""

import io
import os
import sys
import tempfile
import unittest
from datetime import date, timedelta
from unittest.mock import patch, MagicMock

# Fresh DB for this phase
_test_db = tempfile.mktemp(suffix=".db")
os.environ["DB_PATH"] = _test_db
os.environ.setdefault("SECRET_KEY", "test-phase6b-secret-key")

import app as _app

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_client(admin=True):
    _app.app.config["TESTING"] = True
    _app.app.config["WTF_CSRF_ENABLED"] = False
    client = _app.app.test_client()
    with _app.app.app_context():
        db = _app.get_db()
        from werkzeug.security import generate_password_hash
        email = "admin@test6b.com" if admin else "user@test6b.com"
        db.execute(
            "INSERT OR IGNORE INTO users (name, email, password, is_admin, is_active, created_at)"
            " VALUES (?, ?, ?, ?, 1, ?)",
            ("Test Admin6B" if admin else "Test User6B", email,
             generate_password_hash("testpass123"), 1 if admin else 0,
             _app.now_str()),
        )
        db.commit()
    with client.session_transaction() as sess:
        with _app.app.app_context():
            db = _app.get_db()
            user = db.execute("SELECT id FROM users WHERE email=?", (email,)).fetchone()
            sess["user_id"] = user["id"]
            sess["is_admin"] = admin
            sess["_csrf_token"] = "test-csrf-token"
    return client


def _csrf():
    return "test-csrf-token"


def _set_setting(key, value):
    with _app.app.app_context():
        db = _app.get_db()
        db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, value))
        db.commit()


# ---------------------------------------------------------------------------
# Migration
# ---------------------------------------------------------------------------

class TestMigration035(unittest.TestCase):
    def test_weekly_email_log_table_exists(self):
        with _app.app.app_context():
            db = _app.get_db()
            row = db.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='weekly_email_log'"
            ).fetchone()
        self.assertIsNotNone(row, "weekly_email_log table missing")

    def test_weekly_email_log_columns(self):
        with _app.app.app_context():
            db = _app.get_db()
            cols = {r["name"] for r in db.execute("PRAGMA table_info(weekly_email_log)").fetchall()}
        expected = {"id", "week_start", "sent_at", "recipients", "status",
                    "error_message", "triggered_by"}
        self.assertTrue(expected.issubset(cols), f"Missing columns: {expected - cols}")

    def test_weekly_email_enabled_default(self):
        with _app.app.app_context():
            settings = _app.get_settings()
        self.assertEqual(settings.get("weekly_email_enabled"), "0")

    def test_weekly_email_day_default(self):
        with _app.app.app_context():
            settings = _app.get_settings()
        self.assertEqual(settings.get("weekly_email_day"), "Monday")

    def test_weekly_email_recipients_default(self):
        with _app.app.app_context():
            settings = _app.get_settings()
        self.assertEqual(settings.get("weekly_email_recipients", ""), "")


# ---------------------------------------------------------------------------
# _compose_weekly_email_body
# ---------------------------------------------------------------------------

class TestComposeEmailBody(unittest.TestCase):
    def setUp(self):
        self.client = _make_client()
        self.monday = date(2026, 12, 7)   # Monday
        self.sunday = self.monday + timedelta(days=6)

    def _compose(self):
        with _app.app.app_context():
            db = _app.get_db()
            settings = _app.get_settings()
            return _app._compose_weekly_email_body(db, settings, self.monday, self.sunday)

    def test_contains_company_name(self):
        body = self._compose()
        self.assertIn("Weekly Business Summary", body)

    def test_contains_week_dates(self):
        body = self._compose()
        self.assertIn("07 Dec 2026", body)
        self.assertIn("13 Dec 2026", body)

    def test_contains_new_enquiries(self):
        body = self._compose()
        self.assertIn("New Enquiries This Week", body)

    def test_contains_pipeline_count(self):
        body = self._compose()
        self.assertIn("Active Pipeline", body)

    def test_contains_commission_pending(self):
        body = self._compose()
        self.assertIn("Commissions Pending Approval", body)

    def test_contains_stock_count_line(self):
        body = self._compose()
        self.assertIn("Last Stock Count", body)

    def test_no_snapshot_message(self):
        body = self._compose()
        # Without any snapshot imported, should say so
        self.assertIn("No snapshot imported yet", body)

    def test_stock_count_line_present(self):
        # "Last Stock Count:" line is always present (shows date or "No counts yet")
        body = self._compose()
        self.assertIn("Last Stock Count", body)

    def test_automated_footer(self):
        body = self._compose()
        self.assertIn("automated summary", body)

    def test_returns_string(self):
        body = self._compose()
        self.assertIsInstance(body, str)
        self.assertGreater(len(body), 50)


# ---------------------------------------------------------------------------
# /sales/weekly-review/preview-email
# ---------------------------------------------------------------------------

class TestEmailPreviewRoute(unittest.TestCase):
    def test_get_admin_200(self):
        client = _make_client(admin=True)
        resp = client.get("/sales/weekly-review/preview-email")
        self.assertEqual(resp.status_code, 200)

    def test_get_contains_body_text(self):
        client = _make_client(admin=True)
        resp = client.get("/sales/weekly-review/preview-email")
        self.assertIn(b"Weekly Business Summary", resp.data)

    def test_get_contains_send_form(self):
        client = _make_client(admin=True)
        resp = client.get("/sales/weekly-review/preview-email")
        self.assertIn(b"send_test", resp.data.lower().replace(b"-", b"_")
                      .replace(b"send-test", b"send_test"))

    def test_get_non_admin_redirected(self):
        client = _make_client(admin=False)
        resp = client.get("/sales/weekly-review/preview-email")
        self.assertIn(resp.status_code, (302, 403))

    def test_get_unauthenticated_redirect(self):
        _app.app.config["TESTING"] = True
        client = _app.app.test_client()
        resp = client.get("/sales/weekly-review/preview-email")
        self.assertIn(resp.status_code, (302, 401, 403))


# ---------------------------------------------------------------------------
# /sales/weekly-review/send-test-email
# ---------------------------------------------------------------------------

class TestSendTestEmailRoute(unittest.TestCase):
    def test_post_email_disabled_flashes_error(self):
        _set_setting("weekly_email_enabled", "0")
        client = _make_client(admin=True)
        resp = client.post("/sales/weekly-review/send-test-email",
                           data={"csrf_token": _csrf()}, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"disabled", resp.data.lower())

    def test_post_no_recipients_flashes_error(self):
        _set_setting("weekly_email_enabled", "1")
        _set_setting("weekly_email_recipients", "")
        client = _make_client(admin=True)
        resp = client.post("/sales/weekly-review/send-test-email",
                           data={"csrf_token": _csrf()}, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"recipient", resp.data.lower())

    def test_post_no_smtp_flashes_warn(self):
        _set_setting("weekly_email_enabled", "1")
        _set_setting("weekly_email_recipients", "test@example.com")
        client = _make_client(admin=True)
        with patch.dict(os.environ, {"SMTP_HOST": ""}, clear=False):
            # Ensure SMTP_HOST is absent
            os.environ.pop("SMTP_HOST", None)
            resp = client.post("/sales/weekly-review/send-test-email",
                               data={"csrf_token": _csrf()}, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        # Should show SMTP not configured warning
        self.assertIn(b"smtp", resp.data.lower())

    def test_post_non_admin_blocked(self):
        client = _make_client(admin=False)
        resp = client.post("/sales/weekly-review/send-test-email",
                           data={"csrf_token": _csrf()})
        self.assertIn(resp.status_code, (302, 403))

    def test_post_unauthenticated_blocked(self):
        _app.app.config["TESTING"] = True
        client = _app.app.test_client()
        resp = client.post("/sales/weekly-review/send-test-email",
                           data={"csrf_token": _csrf()})
        self.assertIn(resp.status_code, (302, 401, 403))

    def test_post_smtp_success_logs_to_weekly_email_log(self):
        """When SMTP succeeds, a row is written to weekly_email_log."""
        _set_setting("weekly_email_enabled", "1")
        _set_setting("weekly_email_recipients", "boss@example.com")

        # Mock smtplib.SMTP so no real connection is made
        mock_smtp = MagicMock()
        mock_smtp_instance = MagicMock()
        mock_smtp.return_value.__enter__ = MagicMock(return_value=mock_smtp_instance)
        mock_smtp.return_value.__exit__ = MagicMock(return_value=False)

        client = _make_client(admin=True)
        with patch("smtplib.SMTP", mock_smtp):
            with patch.dict(os.environ, {"SMTP_HOST": "smtp.test.local",
                                         "SMTP_USER": "", "SMTP_PASS": ""}):
                resp = client.post("/sales/weekly-review/send-test-email",
                                   data={"csrf_token": _csrf()}, follow_redirects=True)

        self.assertEqual(resp.status_code, 200)
        with _app.app.app_context():
            db = _app.get_db()
            today_monday = date.today() - timedelta(days=date.today().weekday())
            row = db.execute(
                "SELECT * FROM weekly_email_log WHERE week_start=?",
                (today_monday.isoformat(),),
            ).fetchone()
        self.assertIsNotNone(row, "No row written to weekly_email_log")
        self.assertEqual(row["status"], "sent")
        self.assertEqual(row["triggered_by"], "manual_test")
        self.assertIn("boss@example.com", row["recipients"])

    def test_post_smtp_failure_flashes_error(self):
        """When SMTP raises, an error flash is shown."""
        _set_setting("weekly_email_enabled", "1")
        _set_setting("weekly_email_recipients", "boss@example.com")
        client = _make_client(admin=True)
        with patch("smtplib.SMTP", side_effect=ConnectionRefusedError("refused")):
            with patch.dict(os.environ, {"SMTP_HOST": "smtp.test.local"}):
                resp = client.post("/sales/weekly-review/send-test-email",
                                   data={"csrf_token": _csrf()}, follow_redirects=True)
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"failed", resp.data.lower())


# ---------------------------------------------------------------------------
# send_weekly_report.py script
# ---------------------------------------------------------------------------

class TestSendWeeklyReportScript(unittest.TestCase):
    """Unit tests for the standalone send_weekly_report.py script."""

    def setUp(self):
        # Import the script as a module
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "send_weekly_report",
            os.path.join(os.path.dirname(__file__), "send_weekly_report.py"),
        )
        self.script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.script)

    def _run_main(self, env_overrides=None, patch_smtp=False, smtp_side_effect=None):
        """Run script.main() with optional env overrides and SMTP mocking.

        Always points DB_PATH at the same DB the Flask app is using (app.DB_PATH),
        because app.py locks DB_PATH at import time regardless of which test module
        set the env var last.
        """
        env = {"DB_PATH": _app.DB_PATH}
        if env_overrides:
            env.update(env_overrides)
        if patch_smtp:
            mock_smtp = MagicMock()
            if smtp_side_effect:
                mock_smtp.side_effect = smtp_side_effect
            with patch.dict(os.environ, env):
                with patch("smtplib.SMTP", mock_smtp):
                    rc = self.script.main()
            return rc, mock_smtp
        else:
            with patch.dict(os.environ, env):
                rc = self.script.main()
            return rc, None

    def test_disabled_returns_zero(self):
        _set_setting("weekly_email_enabled", "0")
        rc, _ = self._run_main()
        self.assertEqual(rc, 0)

    def test_no_recipients_returns_zero(self):
        _set_setting("weekly_email_enabled", "1")
        _set_setting("weekly_email_recipients", "")
        rc, _ = self._run_main()
        self.assertEqual(rc, 0)

    def test_no_smtp_host_returns_nonzero(self):
        _set_setting("weekly_email_enabled", "1")
        _set_setting("weekly_email_recipients", "test@example.com")
        # Ensure no 'sent' guard row for this week
        with _app.app.app_context():
            db = _app.get_db()
            today_monday = date.today() - timedelta(days=date.today().weekday())
            db.execute("DELETE FROM weekly_email_log WHERE week_start=?",
                       (today_monday.isoformat(),))
            db.commit()
        env = {"DB_PATH": _test_db}
        os.environ.pop("SMTP_HOST", None)
        with patch.dict(os.environ, env):
            rc = self.script.main()
        self.assertEqual(rc, 1)

    def test_smtp_success_returns_zero(self):
        _set_setting("weekly_email_enabled", "1")
        _set_setting("weekly_email_recipients", "cron@example.com")
        # Clear any existing log entry for this week
        with _app.app.app_context():
            db = _app.get_db()
            today_monday = date.today() - timedelta(days=date.today().weekday())
            db.execute("DELETE FROM weekly_email_log WHERE week_start=?",
                       (today_monday.isoformat(),))
            db.commit()
        rc, mock_smtp = self._run_main(
            env_overrides={"SMTP_HOST": "smtp.test.local",
                           "SMTP_USER": "", "SMTP_PASS": ""},
            patch_smtp=True,
        )
        self.assertEqual(rc, 0)

    def test_smtp_success_logs_sent(self):
        _set_setting("weekly_email_enabled", "1")
        _set_setting("weekly_email_recipients", "cron@example.com")
        with _app.app.app_context():
            db = _app.get_db()
            today_monday = date.today() - timedelta(days=date.today().weekday())
            db.execute("DELETE FROM weekly_email_log WHERE week_start=?",
                       (today_monday.isoformat(),))
            db.commit()
        self._run_main(
            env_overrides={"SMTP_HOST": "smtp.test.local",
                           "SMTP_USER": "", "SMTP_PASS": ""},
            patch_smtp=True,
        )
        with _app.app.app_context():
            db = _app.get_db()
            today_monday = date.today() - timedelta(days=date.today().weekday())
            row = db.execute(
                "SELECT * FROM weekly_email_log WHERE week_start=?",
                (today_monday.isoformat(),),
            ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row["status"], "sent")
        self.assertEqual(row["triggered_by"], "cron")

    def test_double_send_guard(self):
        """Running main() twice for the same week should not send a second email."""
        _set_setting("weekly_email_enabled", "1")
        _set_setting("weekly_email_recipients", "guard@example.com")
        with _app.app.app_context():
            db = _app.get_db()
            today_monday = date.today() - timedelta(days=date.today().weekday())
            # Insert a 'sent' row for this week
            db.execute(
                """INSERT OR REPLACE INTO weekly_email_log
                   (week_start, sent_at, recipients, status, triggered_by)
                   VALUES (?, datetime('now'), ?, 'sent', 'cron')""",
                (today_monday.isoformat(), "guard@example.com"),
            )
            db.commit()
        mock_smtp = MagicMock()
        with patch.dict(os.environ, {"DB_PATH": _app.DB_PATH, "SMTP_HOST": "smtp.test.local"}):
            with patch("smtplib.SMTP", mock_smtp):
                rc = self.script.main()
        self.assertEqual(rc, 0)
        mock_smtp.assert_not_called()

    def test_smtp_failure_logs_failed(self):
        _set_setting("weekly_email_enabled", "1")
        _set_setting("weekly_email_recipients", "fail@example.com")
        with _app.app.app_context():
            db = _app.get_db()
            today_monday = date.today() - timedelta(days=date.today().weekday())
            db.execute("DELETE FROM weekly_email_log WHERE week_start=?",
                       (today_monday.isoformat(),))
            db.commit()
        rc, _ = self._run_main(
            env_overrides={"SMTP_HOST": "smtp.test.local"},
            patch_smtp=True,
            smtp_side_effect=ConnectionRefusedError("refused"),
        )
        self.assertEqual(rc, 1)
        with _app.app.app_context():
            db = _app.get_db()
            today_monday = date.today() - timedelta(days=date.today().weekday())
            row = db.execute(
                "SELECT * FROM weekly_email_log WHERE week_start=?",
                (today_monday.isoformat(),),
            ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row["status"], "failed")

    def test_missing_db_returns_nonzero(self):
        rc, _ = self._run_main(env_overrides={"DB_PATH": "/tmp/nonexistent_6b_test.db"})
        self.assertEqual(rc, 1)

    def test_compose_body_function_exists(self):
        self.assertTrue(callable(getattr(self.script, "_compose_body", None)))

    def test_compose_body_returns_string(self):
        import sqlite3
        # Use the same DB the Flask app initialized (locked at import time)
        db = sqlite3.connect(_app.DB_PATH)
        db.row_factory = sqlite3.Row
        monday = date(2026, 12, 7)
        sunday = monday + timedelta(days=6)
        settings = self.script._get_settings(db)
        body = self.script._compose_body(db, settings, monday, sunday)
        db.close()
        self.assertIsInstance(body, str)
        self.assertIn("Weekly Business Summary", body)


# ---------------------------------------------------------------------------
# weekly_email_log direct write
# ---------------------------------------------------------------------------

class TestWeeklyEmailLogTable(unittest.TestCase):
    def test_insert_sent_row(self):
        with _app.app.app_context():
            db = _app.get_db()
            db.execute(
                """INSERT OR REPLACE INTO weekly_email_log
                   (week_start, sent_at, recipients, status, triggered_by)
                   VALUES ('2026-11-30', datetime('now'), 'a@b.com', 'sent', 'test')"""
            )
            db.commit()
            row = db.execute(
                "SELECT * FROM weekly_email_log WHERE week_start='2026-11-30'"
            ).fetchone()
        self.assertIsNotNone(row)
        self.assertEqual(row["status"], "sent")
        self.assertEqual(row["triggered_by"], "test")

    def test_insert_failed_row(self):
        with _app.app.app_context():
            db = _app.get_db()
            db.execute(
                """INSERT OR REPLACE INTO weekly_email_log
                   (week_start, sent_at, recipients, status, error_message, triggered_by)
                   VALUES ('2026-11-23', datetime('now'), 'a@b.com', 'failed',
                           'Connection refused', 'cron')"""
            )
            db.commit()
            row = db.execute(
                "SELECT * FROM weekly_email_log WHERE week_start='2026-11-23'"
            ).fetchone()
        self.assertEqual(row["status"], "failed")
        self.assertIn("refused", row["error_message"])

    def test_unique_week_start(self):
        with _app.app.app_context():
            db = _app.get_db()
            db.execute(
                """INSERT OR REPLACE INTO weekly_email_log
                   (week_start, sent_at, recipients, status, triggered_by)
                   VALUES ('2026-11-16', datetime('now'), 'x@y.com', 'sent', 'test')"""
            )
            db.execute(
                """INSERT OR REPLACE INTO weekly_email_log
                   (week_start, sent_at, recipients, status, triggered_by)
                   VALUES ('2026-11-16', datetime('now'), 'z@w.com', 'sent', 'test2')"""
            )
            db.commit()
            count = db.execute(
                "SELECT COUNT(*) c FROM weekly_email_log WHERE week_start='2026-11-16'"
            ).fetchone()["c"]
        self.assertEqual(count, 1, "UNIQUE(week_start) should allow only one row per week")

    def test_status_check_constraint(self):
        import sqlite3
        with _app.app.app_context():
            db = _app.get_db()
            with self.assertRaises(sqlite3.IntegrityError):
                db.execute(
                    """INSERT INTO weekly_email_log
                       (week_start, sent_at, recipients, status, triggered_by)
                       VALUES ('2026-10-01', datetime('now'), 'a@b.com', 'invalid_status', 'test')"""
                )


if __name__ == "__main__":
    unittest.main(verbosity=2)
