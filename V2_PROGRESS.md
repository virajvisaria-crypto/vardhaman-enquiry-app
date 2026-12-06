# Vardhaman Enquiry App — V2 Development Progress

## Project goal
Upgrade the live Vardhaman Elastomer LLP Flask/SQLite app across seven controlled phases, adding
security, audit history, dashboard improvements, finance modules, and inventory reporting, while
preserving all existing data, functionality, and the existing visual design language.

## Seven implementation phases
1. **Foundation and security** ← completed this session
2. Master data and historical reconciliation
3. Enquiries, quotations and orders
4. Dashboard, sales growth and feedback
5. Finance, Tally and commissions
6. Inventory and weekly reporting
7. Final testing and deployment

## Non-negotiable constraints
- Flask, SQLite, Jinja, Railway architecture only
- All existing data, IDs, and relationships preserved
- DM Sans / teal visual design language preserved
- Never commit databases, credentials, or `.env` files
- Never push to `main` or deploy without explicit instruction
- Never modify the production database during development
- Always develop on `vardhaman-v2` branch; use `vardhaman-test.db` as the local test DB
- Production database backup was taken before V2 development began; do not repeat it

---

## Phase 1 — Foundation and security  (COMPLETED 2026-12-06)

### Completed tasks
- [x] Created `vardhaman-v2` development branch
- [x] Created `vardhaman-test.db` isolated test database (copy of backup)
- [x] Versioned migration framework (`schema_migrations` table + `_run_migrations()` runner)
- [x] Migration 001 — `audit_log` table
- [x] Migration 002 — performance indexes (enquiry_items.enquiry_id, enquiries.enquiry_date,
      enquiries.partner_name, audit_log entity, audit_log timestamp)
- [x] `log_audit()` helper function (scrubs sensitive keys before writing)
- [x] CSRF protection — `before_request` hook validates token on all POST/PUT/DELETE/PATCH
- [x] CSRF token injected via context processor; hidden input added to all 11 POST forms
- [x] Login rate limiting — 10 failed attempts per 5 minutes per IP (in-memory)
- [x] Secret key safety — raises `RuntimeError` in production if `SECRET_KEY` env var not set
- [x] Audit logging wired into: login (success + failure), enquiry edit, enquiry delete,
      invoice update, order status update, settings update, partner add/toggle-active/toggle-admin,
      password change
- [x] Test suite: 30 tests, all passing

### Files changed
| File | Change |
|------|--------|
| `app.py` | CSRF, rate limiting, secret key safety, migration framework, audit log, route instrumentation |
| `templates/login.html` | CSRF hidden input |
| `templates/register.html` | CSRF hidden input |
| `templates/account_password.html` | CSRF hidden input |
| `templates/settings.html` | CSRF hidden input |
| `templates/form.html` | CSRF hidden input |
| `templates/detail.html` | CSRF hidden inputs (delete, invoice, item-order forms) |
| `templates/orders.html` | CSRF hidden input (advance-all form) |
| `templates/partners.html` | CSRF hidden inputs (toggle-active, toggle-admin, add) |
| `templates/quote.html` | CSRF hidden input (email quote form) |
| `V2_PROGRESS.md` | This file (new) |
| `test_phase1.py` | Phase 1 test suite (new) |

### Migrations
| Version | Name | Description |
|---------|------|-------------|
| 1 | audit_log table | Records user, timestamp, action, entity type/id, old/new values |
| 2 | performance indexes | 5 indexes on high-traffic query columns |

### Test results
```
30 passed, 0 failed
```
All tests run against an isolated `vardhaman-test-run.db`; deleted after run.

### Technical decisions
- **CSRF**: Manual implementation using `secrets.token_hex(32)` stored in session. Avoids
  Flask-WTF dependency. Validated in `before_request` via `secrets.compare_digest` (timing-safe).
- **Rate limiting**: In-memory per-IP. Suitable for single-worker Railway deployment.
  10 attempts / 5 minutes is generous enough not to frustrate legitimate users.
- **Migration framework**: Lightweight versioned runner; existing ad-hoc column-check migrations
  in `init_db()` are left in place as a safety net. New features use the formal runner.
- **Audit scrubbing**: `_SENSITIVE_KEYS` frozenset strips password/token fields before JSON
  serialisation. `log_audit()` swallows its own exceptions so audit failure never breaks a route.
- **Secret key**: `RuntimeError` on startup if `RAILWAY_ENVIRONMENT` is set without `SECRET_KEY`.
  Dev fallback changed from `"dev-only-change-me"` to `"dev-only-not-for-production"` to prevent
  accidental production use of the old key.

### Unresolved issues / notes for Phase 2
- Logout is a GET request (no CSRF needed for session destruction, but CSRF on logout is a
  defence-in-depth concern). Changing to POST would require updating `base.html` link to a form;
  deferred to avoid UI churn before it is confirmed in scope.
- In-memory rate limiter resets on process restart. Acceptable for current single-worker Railway
  deployment; consider persistent store if scaling.
- No server-side input length limits on text fields yet (SQL injection is prevented by
  parameterised queries; XSS is handled by Jinja auto-escaping). Can be added in Phase 3.
- `advance-stage` route (`/enquiry/<eid>/item/<item_id>/order/advance-stage`) is wired but not
  used by any template; not audited. Confirm removal or usage in Phase 3.

---

## Phase 2 — Next
Master data and historical reconciliation (requirements to be provided).
