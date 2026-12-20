"""
Phase 1 deterministic tests.
Run with: DB_PATH=vardhaman-test.db python3 test_phase1.py
Uses an isolated test DB; never touches the production database.
"""

import os
import sys
import json
import shutil
import sqlite3
import tempfile

# Point at a fresh throwaway copy of the test DB so this run is repeatable.
_ORIG_TEST_DB = os.path.join(os.path.dirname(__file__), "vardhaman-test.db")
_RUN_DB = os.path.join(os.path.dirname(__file__), "vardhaman-test-run.db")
shutil.copy2(_ORIG_TEST_DB, _RUN_DB)
os.environ["DB_PATH"] = _RUN_DB

import app as _app

client = _app.app.test_client()
_app.app.config["TESTING"] = True
_app.app.config["WTF_CSRF_ENABLED"] = False   # we test CSRF manually below

PASS = []
FAIL = []


def ok(name):
    PASS.append(name)
    print(f"  PASS  {name}")


def fail(name, detail=""):
    FAIL.append(name)
    print(f"  FAIL  {name}" + (f": {detail}" if detail else ""))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _csrf_token(c):
    """Retrieve a CSRF token by loading the login page (GET)."""
    with c.session_transaction() as sess:
        sess["_csrf_token"] = "test-csrf-token-fixed"
    return "test-csrf-token-fixed"


def _login(c, email="admin@test.local", password="testpass123"):
    tok = _csrf_token(c)
    return c.post("/login", data={"email": email, "password": password, "csrf_token": tok},
                  follow_redirects=True)


def _get_db():
    db = sqlite3.connect(_RUN_DB)
    db.row_factory = sqlite3.Row
    return db


# ---------------------------------------------------------------------------
# Seed a fresh admin user in the run DB
# ---------------------------------------------------------------------------

def _seed():
    db = _get_db()
    # Remove any existing users to get a clean slate
    db.execute("DELETE FROM users")
    db.execute("DELETE FROM audit_log")
    from werkzeug.security import generate_password_hash
    db.execute(
        "INSERT INTO users (email, password, name, created_at, is_admin, is_active) VALUES (?,?,?,?,1,1)",
        ("admin@test.local", generate_password_hash("testpass123"), "Admin", "2026-01-01 00:00:00"),
    )
    db.commit()
    db.close()


# ---------------------------------------------------------------------------
# 1. Schema and migrations
# ---------------------------------------------------------------------------

print("\n=== 1. Schema and Migrations ===")


def test_schema_migrations_table():
    db = _get_db()
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    db.close()
    if "schema_migrations" in tables:
        ok("schema_migrations table exists")
    else:
        fail("schema_migrations table exists")


def test_migrations_applied():
    db = _get_db()
    rows = {r[0] for r in db.execute("SELECT version FROM schema_migrations")}
    db.close()
    if 1 in rows and 2 in rows:
        ok("both migrations recorded (v1 audit_log, v2 indexes)")
    else:
        fail("both migrations recorded", f"got versions {rows}")


def test_audit_log_table():
    db = _get_db()
    cols = {r[1] for r in db.execute("PRAGMA table_info(audit_log)")}
    db.close()
    expected = {"id", "user_id", "user_name", "timestamp", "action", "entity_type", "entity_id", "old_values", "new_values"}
    missing = expected - cols
    if not missing:
        ok("audit_log schema correct")
    else:
        fail("audit_log schema correct", f"missing: {missing}")


def test_indexes_created():
    db = _get_db()
    idxs = {r[1] for r in db.execute("SELECT * FROM sqlite_master WHERE type='index' AND name LIKE 'idx_%'")}
    db.close()
    expected = {"idx_enquiry_items_enquiry_id", "idx_enquiries_enquiry_date", "idx_audit_log_entity"}
    missing = expected - idxs
    if not missing:
        ok("performance indexes created")
    else:
        fail("performance indexes created", f"missing: {missing}")


def test_migrations_idempotent():
    """Re-running _run_migrations must not raise or add duplicate rows."""
    db = sqlite3.connect(_RUN_DB)
    db.row_factory = sqlite3.Row
    before = db.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0]
    _app._run_migrations(db)
    after = db.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0]
    db.close()
    if before == after:
        ok("migrations idempotent (no duplicates on re-run)")
    else:
        fail("migrations idempotent", f"before={before} after={after}")


test_schema_migrations_table()
test_migrations_applied()
test_audit_log_table()
test_indexes_created()
test_migrations_idempotent()


# ---------------------------------------------------------------------------
# 2. CSRF protection
# ---------------------------------------------------------------------------

print("\n=== 2. CSRF Protection ===")

_seed()


def test_csrf_post_without_token_blocked():
    with _app.app.test_client() as c:
        # Login first to get a session
        _login(c)
        resp = c.post("/settings", data={"company_name": "Test"})  # no csrf_token
        if resp.status_code == 403:
            ok("POST without CSRF token returns 403")
        else:
            fail("POST without CSRF token returns 403", f"got {resp.status_code}")


def test_csrf_post_with_wrong_token_blocked():
    with _app.app.test_client() as c:
        _login(c)
        resp = c.post("/settings", data={"company_name": "Test", "csrf_token": "wrong-token"})
        if resp.status_code == 403:
            ok("POST with wrong CSRF token returns 403")
        else:
            fail("POST with wrong CSRF token returns 403", f"got {resp.status_code}")


def test_csrf_post_with_correct_token_passes():
    with _app.app.test_client() as c:
        tok = _csrf_token(c)
        resp = c.post("/login", data={"email": "admin@test.local", "password": "testpass123",
                                       "csrf_token": tok}, follow_redirects=True)
        if resp.status_code == 200:
            ok("POST with correct CSRF token succeeds")
        else:
            fail("POST with correct CSRF token succeeds", f"got {resp.status_code}")


def test_csrf_token_injected_in_context():
    with _app.app.test_client() as c:
        _login(c)
        resp = c.get("/settings")
        body = resp.data.decode()
        if 'name="csrf_token"' in body:
            ok("CSRF hidden input present in settings form")
        else:
            fail("CSRF hidden input present in settings form")


test_csrf_post_without_token_blocked()
test_csrf_post_with_wrong_token_blocked()
test_csrf_post_with_correct_token_passes()
test_csrf_token_injected_in_context()


# ---------------------------------------------------------------------------
# 3. Login and rate limiting
# ---------------------------------------------------------------------------

print("\n=== 3. Login and Rate Limiting ===")

_seed()


def test_login_success():
    with _app.app.test_client() as c:
        resp = _login(c)
        if resp.status_code == 200 and b"Log out" in resp.data:
            ok("login with correct credentials succeeds")
        else:
            fail("login with correct credentials succeeds", f"status={resp.status_code}")


def test_login_wrong_password():
    with _app.app.test_client() as c:
        tok = _csrf_token(c)
        resp = c.post("/login", data={"email": "admin@test.local", "password": "wrong",
                                       "csrf_token": tok}, follow_redirects=True)
        if b"Incorrect email or password" in resp.data:
            ok("login with wrong password shows error")
        else:
            fail("login with wrong password shows error")


def test_login_rate_limit():
    # Use a fresh distinct IP simulation via X-Forwarded-For header isn't
    # straightforward in test client; instead clear and directly test limiter.
    _app._login_attempts.clear()
    test_ip = "192.0.2.42"
    for _ in range(_app._LOGIN_MAX_ATTEMPTS):
        _app._record_failed_login(test_ip)
    if _app._is_rate_limited(test_ip):
        ok("rate limiter blocks IP after max attempts")
    else:
        fail("rate limiter blocks IP after max attempts")


def test_login_rate_limit_clears_on_success():
    _app._login_attempts.clear()
    test_ip = "192.0.2.43"
    for _ in range(3):
        _app._record_failed_login(test_ip)
    _app._clear_failed_logins(test_ip)
    if not _app._is_rate_limited(test_ip):
        ok("rate limiter cleared on successful login")
    else:
        fail("rate limiter cleared on successful login")


def test_logout():
    # Phase 3: logout is now POST to prevent CSRF logout attacks.
    # Updated from GET to POST with CSRF token.
    with _app.app.test_client() as c:
        tok = _csrf_token(c)
        _login(c)
        resp = c.post("/logout", data={"csrf_token": tok}, follow_redirects=True)
        if b"Log in" in resp.data:
            ok("logout clears session and redirects to login")
        else:
            fail("logout clears session and redirects to login")


test_login_success()
test_login_wrong_password()
test_login_rate_limit()
test_login_rate_limit_clears_on_success()
test_logout()


# ---------------------------------------------------------------------------
# 4. Auth: login_required and admin_required
# ---------------------------------------------------------------------------

print("\n=== 4. Auth Guards ===")

_seed()


def test_enquiries_requires_login():
    with _app.app.test_client() as c:
        resp = c.get("/enquiries")
        if resp.status_code in (301, 302) and "/login" in resp.headers.get("Location", ""):
            ok("unauthenticated request redirected to login")
        else:
            fail("unauthenticated request redirected to login", f"{resp.status_code}")


def test_settings_requires_admin():
    """Non-admin user should be blocked from settings."""
    from werkzeug.security import generate_password_hash
    db = _get_db()
    db.execute(
        "INSERT OR IGNORE INTO users (email, password, name, created_at, is_admin, is_active) VALUES (?,?,?,?,0,1)",
        ("partner@test.local", generate_password_hash("partnerpass"), "Partner", "2026-01-01 00:00:00"),
    )
    db.commit()
    db.close()
    with _app.app.test_client() as c:
        tok = _csrf_token(c)
        c.post("/login", data={"email": "partner@test.local", "password": "partnerpass",
                                "csrf_token": tok})
        resp = c.get("/settings", follow_redirects=True)
        if b"Only an admin partner" in resp.data:
            ok("non-admin blocked from settings")
        else:
            fail("non-admin blocked from settings")


def test_backup_requires_admin():
    with _app.app.test_client() as c:
        tok = _csrf_token(c)
        c.post("/login", data={"email": "partner@test.local", "password": "partnerpass",
                                "csrf_token": tok})
        resp = c.get("/settings/backup", follow_redirects=True)
        if b"Only an admin partner" in resp.data:
            ok("non-admin blocked from backup")
        else:
            fail("non-admin blocked from backup")


test_enquiries_requires_login()
test_settings_requires_admin()
test_backup_requires_admin()


# ---------------------------------------------------------------------------
# 5. Enquiry creation and editing
# ---------------------------------------------------------------------------

print("\n=== 5. Enquiry Workflows ===")

_seed()


def test_add_enquiry():
    with _app.app.test_client() as c:
        _login(c)
        tok = _csrf_token(c)
        resp = c.post("/enquiry/add", data={
            "customer_name": "Test Customer",
            "phone": "9876543210",
            "enquiry_date": "2026-12-01",
            "partner_name": "Admin",
            "csrf_token": tok,
            "product_category_1": "Rubber Sheet",
            "specs_1": "2mm thick",
            "rate_1": "500",
            "rate_unit_1": "per kg",
            "quantity_1": "10",
        }, follow_redirects=True)
        db = _get_db()
        enq = db.execute("SELECT * FROM enquiries WHERE customer_name='Test Customer'").fetchone()
        db.close()
        if enq:
            ok("enquiry created successfully")
            return enq["id"]
        else:
            fail("enquiry created successfully", f"status={resp.status_code}")
            return None


def test_edit_enquiry_audit(eid):
    if not eid:
        fail("enquiry edit audit (skipped - no eid)")
        return
    with _app.app.test_client() as c:
        _login(c)
        tok = _csrf_token(c)
        c.post(f"/enquiry/{eid}/edit", data={
            "customer_name": "Updated Customer",
            "phone": "9876543210",
            "enquiry_date": "2026-12-01",
            "partner_name": "Admin",
            "csrf_token": tok,
            "product_category_1": "Rubber Sheet",
            "specs_1": "3mm thick",
            "rate_1": "600",
            "rate_unit_1": "per kg",
            "quantity_1": "10",
        }, follow_redirects=True)
        db = _get_db()
        audit = db.execute(
            "SELECT * FROM audit_log WHERE action='enquiry_edit' AND entity_id=?", (eid,)
        ).fetchone()
        db.close()
        if audit:
            old = json.loads(audit["old_values"])
            new = json.loads(audit["new_values"])
            if old.get("customer_name") == "Test Customer" and new.get("customer_name") == "Updated Customer":
                ok("enquiry edit recorded in audit_log with old/new values")
            else:
                fail("enquiry edit audit old/new values", f"old={old} new={new}")
        else:
            fail("enquiry edit recorded in audit_log")


eid = test_add_enquiry()
test_edit_enquiry_audit(eid)


# ---------------------------------------------------------------------------
# 6. Order confirmation and stage update
# ---------------------------------------------------------------------------

print("\n=== 6. Order Stage Updates ===")


def test_order_confirmation_audit(eid):
    if not eid:
        fail("order confirmation audit (skipped)")
        return
    db = _get_db()
    item = db.execute("SELECT * FROM enquiry_items WHERE enquiry_id=?", (eid,)).fetchone()
    db.close()
    if not item:
        fail("order confirmation audit (no item found)")
        return
    with _app.app.test_client() as c:
        _login(c)
        tok = _csrf_token(c)
        c.post(f"/enquiry/{eid}/item/{item['id']}/order", data={
            "confirmed": "on",
            "csrf_token": tok,
        }, follow_redirects=True)
        db = _get_db()
        audit = db.execute(
            "SELECT * FROM audit_log WHERE action='order_status_update' AND entity_id=?", (item["id"],)
        ).fetchone()
        updated_item = db.execute("SELECT * FROM enquiry_items WHERE id=?", (item["id"],)).fetchone()
        db.close()
        if audit and updated_item["confirmed"] == 1:
            ok("order confirmation recorded in audit_log and item updated")
        else:
            fail("order confirmation recorded in audit_log", f"audit={audit}, confirmed={updated_item['confirmed'] if updated_item else 'N/A'}")


test_order_confirmation_audit(eid)


# ---------------------------------------------------------------------------
# 7. Invoice update audit
# ---------------------------------------------------------------------------

print("\n=== 7. Invoice Update Audit ===")


def test_invoice_update_audit(eid):
    if not eid:
        fail("invoice update audit (skipped)")
        return
    with _app.app.test_client() as c:
        _login(c)
        tok = _csrf_token(c)
        c.post(f"/enquiry/{eid}/invoice", data={
            "tax_invoice_no": "INV-2026-001",
            "tax_invoice_date": "2026-12-06",
            "csrf_token": tok,
        }, follow_redirects=True)
        db = _get_db()
        audit = db.execute(
            "SELECT * FROM audit_log WHERE action='invoice_update' AND entity_id=?", (eid,)
        ).fetchone()
        db.close()
        if audit:
            new = json.loads(audit["new_values"])
            if new.get("tax_invoice_no") == "INV-2026-001":
                ok("invoice update recorded in audit_log")
            else:
                fail("invoice update audit new_values", f"new={new}")
        else:
            fail("invoice update recorded in audit_log")


test_invoice_update_audit(eid)


# ---------------------------------------------------------------------------
# 8. Settings update audit
# ---------------------------------------------------------------------------

print("\n=== 8. Settings Update Audit ===")


def test_settings_update_audit():
    with _app.app.test_client() as c:
        _login(c)
        tok = _csrf_token(c)
        c.post("/settings", data={
            "company_name": "Vardhaman Test LLP",
            "company_location": "Mumbai",
            "gst_number": "27AAWFV2676B1ZP",
            "bank_account_name": "Vardhaman Test LLP",
            "bank_account_number": "",
            "bank_ifsc": "",
            "bank_name": "",
            "advance_percent": "30",
            "balance_days": "45",
            "csrf_token": tok,
        }, follow_redirects=True)
        db = _get_db()
        audit = db.execute(
            "SELECT * FROM audit_log WHERE action='settings_update' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        db.close()
        if audit:
            new = json.loads(audit["new_values"])
            if new.get("advance_percent") == "30":
                ok("settings update recorded in audit_log")
            else:
                fail("settings update audit values", f"new={new}")
        else:
            fail("settings update recorded in audit_log")


test_settings_update_audit()


# ---------------------------------------------------------------------------
# 9. Audit log does not record passwords
# ---------------------------------------------------------------------------

print("\n=== 9. Audit Log Security ===")


def test_audit_log_no_passwords():
    db = _get_db()
    rows = db.execute("SELECT old_values, new_values FROM audit_log").fetchall()
    db.close()
    found_password = False
    for row in rows:
        for field in [row["old_values"], row["new_values"]]:
            if field:
                try:
                    d = json.loads(field)
                    for k in d:
                        if "password" in k.lower():
                            found_password = True
                except Exception:
                    pass
    if not found_password:
        ok("no password fields in audit_log")
    else:
        fail("no password fields in audit_log", "password key found in audit data")


test_audit_log_no_passwords()


# ---------------------------------------------------------------------------
# 10. Enquiry delete audit
# ---------------------------------------------------------------------------

print("\n=== 10. Enquiry Delete Audit ===")


def test_enquiry_delete_audit(eid):
    if not eid:
        fail("enquiry delete audit (skipped)")
        return
    with _app.app.test_client() as c:
        _login(c)
        tok = _csrf_token(c)
        resp = c.post(f"/enquiry/{eid}/delete", data={"csrf_token": tok}, follow_redirects=True)
        db = _get_db()
        audit = db.execute(
            "SELECT * FROM audit_log WHERE action='enquiry_delete' AND entity_id=?", (eid,)
        ).fetchone()
        enq_gone = db.execute("SELECT id FROM enquiries WHERE id=?", (eid,)).fetchone() is None
        db.close()
        if audit and enq_gone:
            ok("enquiry delete recorded in audit_log and record removed")
        else:
            fail("enquiry delete audit", f"audit={audit is not None}, gone={enq_gone}")


test_enquiry_delete_audit(eid)


# ---------------------------------------------------------------------------
# 11. Dashboard and existing data integrity
# ---------------------------------------------------------------------------

print("\n=== 11. Data Integrity ===")


def test_original_record_counts_unchanged():
    """Record counts in the backup DB should be preserved by migrations."""
    orig_db = sqlite3.connect(_ORIG_TEST_DB)
    run_db = sqlite3.connect(_RUN_DB)
    for table in ["enquiries", "enquiry_items", "users"]:
        orig_n = orig_db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        # run DB may have extra test rows; we just ensure orig count <= run count
        run_n = run_db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        if run_n >= orig_n:
            ok(f"{table}: original {orig_n} row(s) preserved (run_db has {run_n})")
        else:
            fail(f"{table}: original {orig_n} row(s) preserved", f"run_db has only {run_n}")
    orig_db.close()
    run_db.close()


def test_backup_download():
    with _app.app.test_client() as c:
        _login(c)
        resp = c.get("/settings/backup")
        if resp.status_code == 200 and resp.mimetype == "application/octet-stream":
            ok("backup download returns binary response")
        else:
            fail("backup download returns binary response", f"status={resp.status_code}")


test_original_record_counts_unchanged()
test_backup_download()


# ---------------------------------------------------------------------------
# 12. Secret key safety
# ---------------------------------------------------------------------------

print("\n=== 12. Secret Key Configuration ===")


def test_secret_key_not_default():
    if _app.app.secret_key != "dev-only-change-me":
        ok("secret key fallback is not the old insecure default")
    else:
        fail("secret key fallback is not the old insecure default")


def test_session_cookie_config():
    cfg = _app.app.config
    httponly = cfg.get("SESSION_COOKIE_HTTPONLY", False)
    samesite = cfg.get("SESSION_COOKIE_SAMESITE", "")
    if httponly and samesite == "Lax":
        ok("session cookie is HttpOnly and SameSite=Lax")
    else:
        fail("session cookie config", f"httponly={httponly}, samesite={samesite}")


test_secret_key_not_default()
test_session_cookie_config()


# ---------------------------------------------------------------------------
# Summary
# ---------------------------------------------------------------------------

print(f"\n{'='*50}")
print(f"Results: {len(PASS)} passed, {len(FAIL)} failed")
if FAIL:
    print(f"FAILED: {', '.join(FAIL)}")
print(f"{'='*50}")

# Clean up run DB
try:
    os.remove(_RUN_DB)
except OSError:
    pass

sys.exit(0 if not FAIL else 1)
