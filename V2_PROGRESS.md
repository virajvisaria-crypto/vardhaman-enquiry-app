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

## Phase 2 — Master data and historical reconciliation  (COMPLETED 2026-12-06)

### Completed tasks
- [x] Migration 003 — product_categories, supply_types, product_aliases (seeded 15 PU + 4 other categories, 5 supply types)
- [x] Migration 004 — industries, customers, customer_aliases (seeded 8 industries)
- [x] Migration 005 — units, lost_reasons, enquiry_sources, raw_materials (seeded all reference data)
- [x] Migration 006 — salespersons, salesperson_commission_rates
- [x] Migration 007 — historical_product_mappings (auto-populated from enquiry_items)
- [x] Migration 008 — customer_merge_suggestions
- [x] Migration 009 — enquiry_items.product_category_id, enquiry_items.supply_type_id FKs
- [x] Migration 010 — enquiries.customer_id FK
- [x] `_normalize_name()` helper and `_suggest_product_mapping()` suggestion algorithm
  (keyword/material/supply-type extraction; high/medium/low/manual confidence)
- [x] `_refresh_historical_product_mappings()` — idempotent; never overwrites approved rows
- [x] `_generate_customer_merge_suggestions()` — difflib similarity on normalised company names
- [x] Product category master: list, add, edit, toggle-active, alias add/delete
- [x] Supply type master: list, add, toggle
- [x] Customer master: list, profile, add, edit, toggle, alias add/delete
- [x] Supporting masters (generic route): industries, units, lost-reasons, enquiry-sources, raw-materials
- [x] Salesperson master: list, add, edit, toggle; commission rates add/edit/delete
- [x] Product reconciliation screen: view all historical names, inline edit, individual/bulk approve, apply
- [x] Apply is transactional: pre/post verifies row count and confirmed value; rolls back on discrepancy
- [x] Original product_category text never overwritten — only FK columns set
- [x] Customer reconciliation: merge suggestions, approve/distinct, apply (deactivates source, adds alias)
- [x] form.html: product_category upgraded to searchable grouped select with legacy fallback
- [x] base.html: Masters and Reconcile nav links (admin-only)
- [x] Audit logging for all master mutations, mapping approvals, mapping apply, merge apply
- [x] Test suite: 58 Phase 2 tests, all passing
- [x] Phase 1 regression: 30 tests, all passing

### Files changed
| File | Change |
|------|--------|
| `app.py` | Migrations 003–010, suggestion algorithm, all Phase 2 routes (~1565 lines added) |
| `templates/base.html` | Masters and Reconcile nav links (admin-gated) |
| `templates/form.html` | Product category: grouped select dropdown, legacy optgroup, custom-entry option |
| `templates/masters_products.html` | Product category CRUD with aliases |
| `templates/masters_supply_types.html` | Supply type CRUD |
| `templates/masters_customers.html` | Customer list with industry and order counts |
| `templates/masters_customer_profile.html` | Customer detail with enquiry history |
| `templates/masters_salespeople.html` | Salesperson CRUD with commission rate management |
| `templates/masters_simple.html` | Generic master for industries, units, lost-reasons, sources, raw-materials |
| `templates/reconcile_products.html` | Historical product reconciliation screen |
| `templates/reconcile_customers.html` | Customer merge reconciliation screen |
| `test_phase2.py` | Phase 2 test suite (new) |
| `V2_PROGRESS.md` | This file |

### Migrations
| Version | Name | Description |
|---------|------|-------------|
| 3 | product master tables | product_categories (seeded 19), supply_types (seeded 5), product_aliases |
| 4 | industries and customer master | industries (seeded 8), customers, customer_aliases |
| 5 | supporting masters | units (6), lost_reasons (8), enquiry_sources (7), raw_materials |
| 6 | salesperson master | salespersons, salesperson_commission_rates |
| 7 | historical product mappings | historical_product_mappings table + auto-populate from enquiry_items |
| 8 | customer merge suggestions | customer_merge_suggestions |
| 9 | link items to product master | enquiry_items.product_category_id, enquiry_items.supply_type_id |
| 10 | link enquiries to customer master | enquiries.customer_id |

### Test results
```
Phase 1: 30 passed, 0 failed
Phase 2: 58 passed, 0 failed
Total:   88 passed, 0 failed
```
Phase 1 tests run against isolated `vardhaman-test-run.db`; Phase 2 tests use separate temp DBs.

### Technical decisions
- **Suggestion algorithm**: Keyword/regex matching on normalised names. Material prefix (PU/UHMWPE/NYLON)
  detected first; then supply-type keywords (REGRIND/RECOAT/REPAIR); then product-type keywords.
  Confidence: high = clear keyword + material; medium = keyword but material ambiguous; low = no match;
  manual = blank/very short name.
- **Reconciliation idempotency**: `_refresh_historical_product_mappings()` only inserts missing rows and
  updates stats for pending ones; never overwrites approved/rejected entries.
- **Apply safety**: transactional; only sets `product_category_id`/`supply_type_id` FKs on rows where
  they are currently NULL; never touches `product_category` text, `rate`, `quantity`, or `confirmed`.
  Pre/post row-count and confirmed-value check with rollback on discrepancy.
- **Customer merges**: apply deactivates source customer (is_active=0), adds its name as alias on
  target, re-links enquiries. Original company_name text on enquiries unchanged.
- **Form integration**: product_category uses a grouped `<select>` backed by a hidden `<input>`.
  "Other / type manually" option reveals a free-text field. Legacy values in existing enquiry_items
  that do not match a master category appear in a "Legacy" optgroup at top.
- **Simple masters**: single generic route handler keyed on URL slug; avoids ~40 near-duplicate routes.
- **Salesperson commission**: stores rates per customer (NULL = default) with effective date range.
  Commission calculations deferred to Phase 5.

### Unresolved issues / notes for Phase 3
- Enquiry add/edit form does not yet write `customer_id` FK — customer linking UI deferred to Phase 3
  (full quotation and workflow redesign).
- Simple masters (industries, units, etc.) are not yet wired into the enquiry add/edit form — Phase 3.
- Enquiry source and lost-reason fields do not yet exist on enquiry form — Phase 3.
- The nav bar now has 10 items; on small screens it may overflow — Phase 4 UI polish.
- `advance-stage` route still present but unused in templates (noted in Phase 1); defer cleanup to Phase 3.

---

## Phase 3 — Next
Enquiries, quotations and orders (requirements to be provided).
