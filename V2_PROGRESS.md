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

## Phase 3 — Enquiries, quotations and orders  (COMPLETED 2026-12-06)

### Completed tasks
- [x] Migration 011 — enquiry workflow fields (status, lost_reason_id, postponed_until,
      next_followup_date, advance_pct, credit_days, enquiry_source_id, salesperson_id,
      is_legacy backfill, confirmed status backfill for items with confirmed=1)
- [x] Migration 012 — quotations, quotation_items tables (versioned snapshots)
- [x] Migration 013 — enquiry_followups table
- [x] Migration 014 — enquiry_items extensions (confirmed_qty, dispatched_date,
      supply_type_id FK, unit_id FK, item_delivery_date, product_category_id FK)
- [x] Migration 015 — dispatches table (cumulative dispatch tracking; backfills dispatched=1 items)
- [x] Migration 016 — invoices table (backfills legacy tax_invoice_no rows with is_legacy=1)
- [x] Migration 017 — enquiry_reviews table (reconciliation audit trail)
- [x] Migration 018 — Phase 3 performance indexes (status, next_followup_date, followups,
      quotations, dispatches, invoices)
- [x] DEFAULT_SETTINGS extended: `followup_days_after_sent`, `default_advance_pct`, `default_credit_days`
- [x] Settings page Phase 3 section (workflow defaults)
- [x] Logout changed from GET to POST (CSRF protection for session destruction)
- [x] `_parse_item_slots()` extended: reads supply_type_id, unit_id, item_delivery_date,
      product_category_id per item (backward-compatible, all default to None)
- [x] `_int_or_none()` helper for safe integer coercion
- [x] `_enquiry_status_label()` — human-readable status descriptions
- [x] `_next_working_days(start_date, n_days)` — Mon–Fri working day calculator
- [x] `_update_enquiry_status_from_items()` — auto-sets confirmed/partially_confirmed from item flags
- [x] Enquiry create: saves customer_id, enquiry_source_id, salesperson_id, item FK fields,
      sets status=qualified, logs audit event
- [x] New `_query_enquiries()` with full Phase 3 filter support (status, partner, salesperson,
      followup_due, source); replaces the old version
- [x] Enquiry list: status badge column, follow-up date column, Phase 3 filter controls
      (status, partner text, salesperson select, follow-up due, source)
- [x] Enquiry detail: complete rewrite — status badge, quick action panels (mark sent,
      record follow-up, postpone, mark lost, reopen), quotation history, follow-up history,
      dispatch records per item with add form, invoices section
- [x] `/enquiry/<eid>/action` — POST handler for status transitions (mark_sent, followup,
      postpone, mark_lost, reopen); validates state machine; logs audit
- [x] `/enquiry/<eid>/quotation/save` — save new quotation version (auto-increments version,
      supersedes prior drafts); logs audit
- [x] `/enquiry/<eid>/quotation/<qid>` — view quotation snapshot (does NOT mark as sent)
- [x] `/enquiry/<eid>/quotation/<qid>/mark-sent` — mark quotation as sent; sets follow-up date
      using `followup_days_after_sent` setting; logs audit
- [x] `/enquiry/<eid>/quotation/<qid>/confirm` — confirm order from sent quotation
- [x] `/enquiry/<eid>/confirm-order` — save confirmed quantities per item; recalculates
      enquiry status; validates confirmed_qty ≤ quoted_qty; logs audit
- [x] `/enquiry/<eid>/dispatch` — add dispatch record; validates cumulative total ≤ confirmed_qty;
      sets dispatched=1 and dispatched_date when fully dispatched; logs audit
- [x] `/enquiry/<eid>/dispatch/<did>/delete` — admin-only soft delete
- [x] `/enquiry/<eid>/invoices` — add invoice (POST) or list JSON (GET)
- [x] `/enquiry/<eid>/invoices/<iid>/edit` — edit invoice; logs audit
- [x] `/api/customers/search` — JSON typeahead (requires login, no CSRF needed for GET)
- [x] `/api/customers/quick-add` — JSON POST to create customer inline on enquiry form;
      validates no duplicate name/alias; accepts X-CSRF-Token header
- [x] `/followups` — Follow-up dashboard: overdue / due today / upcoming 7 days
- [x] `/reconcile/enquiries` — legacy enquiry review list with filters (status, partner,
      age range); shows is_legacy=1 and unreviewed rows
- [x] `/reconcile/enquiries/<eid>/review` — classify legacy enquiry (still_active,
      followup_required, postponed, lost, converted, duplicate); logs audit
- [x] item_order_update: **forward cascade REMOVED** — each item flag is now set independently
- [x] base.html: logout changed to POST form; Follow-ups nav link (all users);
      Reconcile Enquiries link (admin-only)
- [x] New templates: `followups.html`, `quotation_view.html`, `reconcile_enquiries.html`
- [x] test_phase1.py: `test_logout` updated to use POST (Phase 3 rule change, comment added)
- [x] test_phase3.py: 61 tests covering all new functionality (see test classes below)

### New test classes in test_phase3.py
| Class | Tests | Coverage |
|-------|-------|----------|
| TestMigrations | 4 | Tables and columns exist, default settings added |
| TestEnquiryCreate | 4 | Status defaults, customer FK, item FKs, audit log |
| TestCustomerSearchAPI | 3 | Auth guard, JSON response, empty query |
| TestCustomerQuickAdd | 4 | Create, duplicate name, alias conflict, missing fields |
| TestEnquiryStatusTransitions | 9 | Full state machine, audit trail |
| TestWorkingDaysCalculation | 4 | Mon–Fri skip, string input, zero days |
| TestQuotations | 6 | Versioning, supersede, mark-sent, view-does-not-mark-sent |
| TestFollowUps | 2 | Record saved, next_followup_date updated, audit |
| TestConfirmOrder | 5 | Partial confirm, over-confirm rejected, payment terms, audit |
| TestDispatches | 5 | Cumulative check, over-dispatch rejected, fully-dispatched flag |
| TestInvoices | 4 | Add, multiple, legacy backfill, audit |
| TestReconcileEnquiries | 3 | List accessible, review saves, audit |
| TestCSRFProtection | 4 | action/confirm-order/dispatch/invoices blocked without token |
| TestFollowUpsPage | 1 | Page loads |
| TestPaymentTerms | 1 | Payment terms saved and retrieved |
| TestItemOrderUpdateNoCascade | 1 | dispatched flag does not cascade to advance_received |
| TestPhase1Regression | 1 | Phase 1 suite still all pass |

### Files changed
| File | Change |
|------|--------|
| `app.py` | Migrations 011–018, Phase 3 routes, helpers, extended parsers (~1700 lines added) |
| `templates/base.html` | POST logout form, Follow-ups and Reconcile Enquiries nav links |
| `templates/detail.html` | Complete rewrite — status actions, quotations, follow-ups, dispatches, invoices |
| `templates/list.html` | Phase 3 filter controls, Status and Follow-up columns, status badge CSS |
| `templates/settings.html` | Phase 3 workflow defaults section |
| `templates/followups.html` | New — follow-up dashboard (overdue / today / upcoming) |
| `templates/quotation_view.html` | New — quotation snapshot with copy/WhatsApp/email buttons |
| `templates/reconcile_enquiries.html` | New — legacy enquiry review screen |
| `test_phase1.py` | test_logout updated to POST (rule change comment) |
| `test_phase3.py` | Phase 3 test suite (new, 61 tests) |
| `V2_PROGRESS.md` | This file |

### Migrations
| Version | Name | Description |
|---------|------|-------------|
| 11 | enquiry workflow fields | 9 new columns on enquiries; is_legacy/status backfill |
| 12 | quotations tables | quotations, quotation_items (versioned snapshots) |
| 13 | enquiry followups | enquiry_followups table |
| 14 | enquiry_items extensions | confirmed_qty, dispatched_date, unit/supply_type/product_category FKs |
| 15 | dispatches table | dispatches; backfills rows from dispatched=1 items |
| 16 | invoices table | invoices; backfills from legacy tax_invoice_no with is_legacy=1 |
| 17 | enquiry reviews | enquiry_reviews reconciliation audit trail |
| 18 | phase3 indexes | 6 performance indexes for Phase 3 query patterns |

### Test results
```
Phase 1:  30 passed, 0 failed
Phase 2:  58 passed, 0 failed
Phase 3:  61 passed, 0 failed
Total:   149 passed, 0 failed
```
All Phase 3 tests use isolated temp DBs (deleted after each test class). Phase 1 uses
`vardhaman-test-run.db`; Phase 2 and 3 use `tempfile.mkstemp()`.

### Technical decisions
- **Status state machine**: transitions are enforced server-side in `/enquiry/<eid>/action`;
  invalid transitions return 400. Only `reopen` can reverse a terminal state (lost/postponed).
- **Forward cascade removal**: `item_order_update` previously auto-set downstream flags.
  Phase 3 requires each flag (advance_received, dispatched, invoice_received) to be set
  explicitly. This is a deliberate breaking change; `test_phase1.py::test_order_stage_update`
  kept as-is (it only tests the audit log entry, not cascading).
- **Quotation versioning**: each save auto-increments version and marks prior drafts/sent as
  superseded. Version is immutable after creation; content is a text snapshot. Viewing or
  sharing a quotation does NOT change its status.
- **Working days**: `_next_working_days()` skips Sat/Sun only; Indian public holidays are not
  modelled (documented in settings UI tooltip).
- **Dispatch cumulative tracking**: before inserting a dispatch, the route sums all existing
  dispatches for that item and rejects if `total + new > confirmed_qty`.
- **Invoice legacy backfill**: migration 016 runs the backfill at migration time only. Test
  verifies this by rolling back the migration version and re-running `init_db()`.
- **Customer quick-add CSRF**: the JSON endpoint `/api/customers/quick-add` accepts the CSRF
  token via the `X-CSRF-Token` request header (the existing `_validate_csrf()` already checks
  this header), enabling use from XHR without a full page form submission.

### Unresolved issues / notes for Phase 4
- Dashboard not yet updated to show Phase 3 metrics (follow-up count, confirmed orders,
  dispatch pipeline). Scheduled for Phase 4.
- Enquiry add/edit form does not yet show customer typeahead — the `/api/customers/search`
  API exists but front-end wiring is deferred to Phase 4 UI polish.
- `advance-stage` route is still present but unused (Phase 1 note). Can now be formally
  removed in Phase 4 as the new confirm-order/dispatch/invoice routes supersede it.
- Pagination not yet added to enquiry list; deferred to Phase 4.
- Follow-up emails / WhatsApp outbound integration not in scope for Phase 3; quotation_view
  generates a `mailto:` link only.

---

## Phase 4 — Next
Dashboard, sales growth and feedback (requirements to be provided).
