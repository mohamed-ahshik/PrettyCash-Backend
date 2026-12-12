---
title: "Public Account Deletion Web Flow Implementation Plan"
type: plan
status: in-progress
date: 2026-12-12
section: web-content
tags:
  - prettycash
  - plan
  - web-content
  - account-deletion
  - supabase
---

# Public Account Deletion Web Flow Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this
> plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Serve a branded, public `GET /delete-account` page that sends a real Supabase magic-link
email, verifies the returning session, and (only when explicitly enabled) deletes the account through
the existing `delete-account` Edge Function.

**Architecture:** FastAPI serves one HTML template and a public static-asset mount. The browser
vendors Supabase JS 2.116.0 and talks directly to Supabase Auth and the existing `delete-account`
Edge Function. No new Python runtime dependency and no second deletion implementation.

**Tech Stack:** FastAPI/Starlette `HTMLResponse` + `StaticFiles`, Python 3.12, Supabase JS 2.116.0,
pytest + `httpx.ASGITransport`, ruff.

**Spec:** `docs/specs/04-web-content/2026-12-12-public-account-deletion-page-design.md`

## Global Constraints

- `ACCOUNT_DELETION_WEB_ENABLED` defaults to `false`. Milestone 1 ships with deletion disabled.
- Never render `SUPABASE_SERVICE_ROLE_KEY` into HTML; only `SUPABASE_URL` and `SUPABASE_ANON_KEY`.
- Use `shouldCreateUser: false`, `flowType: 'pkce'`, and `emailRedirectTo` for the magic link.
- The magic-link GET must never delete; deletion is only on the final button click.
- No external CDN: vendor Supabase JS and Poppins assets under `app/static/delete-account/assets/`.
- No new Python runtime dependency. No `/api/v1` contract change.
- `GET /delete-account` is public, absent from OpenAPI, and has `Cache-Control: no-store`.
- Run `uv run pytest` and `uv run ruff check .` before the PR.
- The production URL to submit to Play is `https://prettycash.app/delete-account`.

## Review Focus

1. Service-role key must never appear in the page or config.
2. Config must be JSON-escaped into the HTML attribute, not interpolated unsafely.
3. Unknown emails must get the same response as known emails.
4. A queued job whose `receipt_jobs` row was deleted must not be processed.
5. Deletion must remain disabled unless `ACCOUNT_DELETION_WEB_ENABLED=true`.
6. Static assets must be public but the HTML template must not be exposed under the asset mount.

## File Structure

- `app/core/config.py` — add `SUPABASE_ANON_KEY`, `ACCOUNT_DELETION_WEB_ENABLED`.
- `app/api/pages.py` — `GET /delete-account`, page rendering, headers/CSP, asset path constants.
- `app/main.py` — public `StaticFiles` mount for `/delete-account/assets`.
- `app/static/delete-account.html` — branded page shell with `data-config` placeholder.
- `app/static/delete-account/assets/` — CSS, JS, fonts, logo, favicon, vendored Supabase JS.
- `app/store/base.py`, `app/store/supabase.py`, `app/workers/worker.py`,
  `app/workers/classifier.py` — worker guard for deleted jobs.
- `supabase/migrations/0007_receipt_jobs_user_id_cascade.sql` — FK cascade + index.
- `app/static/privacy.html` — deletion wording, link, retention disclosure.
- `tests/test_api_delete_account.py`, `tests/test_api_privacy.py`, `tests/test_store.py`,
  `tests/test_workers.py`, `tests/test_workers_classifier.py`, `tests/conftest.py`.
- `docs/prettycash-backend-architecture/ARCHITECTURE.md`, `docs/specs/04-web-content/WEB-CONTENT.md`,
  `docs/plans/04-web-content/WEB-CONTENT-PLANS.md`, `README.md`.

---

### Task 1: Config + public page route

**Files:**
- Modify: `app/core/config.py`
- Modify: `.env.example`
- Modify: `tests/conftest.py`
- Modify: `app/api/pages.py`
- Create: `app/static/delete-account.html` (minimal placeholder)
- Create: `tests/test_api_delete_account.py`

**Interfaces:**
- Consumes: existing `Settings`, `pages_router`, `client` fixture.
- Produces: `Settings.supabase_anon_key: str`,
  `Settings.account_deletion_web_enabled: bool`, `GET /delete-account`.

- [ ] **Step 1: Write the failing route tests**

Create `tests/test_api_delete_account.py`:

```python
async def test_delete_account_page_is_public_html(client):
    response = await client.get("/delete-account")
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    assert "Delete your PrettyCash account" in response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["x-content-type-options"] == "nosniff"


async def test_delete_account_page_injects_public_config_only(client):
    response = await client.get("/delete-account")
    assert "supabaseUrl" in response.text
    assert "test-anon-key" in response.text
    assert "deletionEnabled" in response.text
    assert "test-service-role-key" not in response.text


async def test_delete_account_trailing_slash_redirects(client):
    response = await client.get("/delete-account/")
    assert response.status_code == 307
    assert response.headers["location"].endswith("/delete-account")


async def test_delete_account_page_not_in_openapi(client):
    response = await client.get("/openapi.json")
    assert "/delete-account" not in response.json()["paths"]
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/test_api_delete_account.py -v`
Expected: `404` failures because the route does not exist.

- [ ] **Step 3: Add the config settings**

In `app/core/config.py`, add:

```python
    supabase_anon_key: str
    account_deletion_web_enabled: bool = False
```

In `.env.example`, add:

```dotenv
SUPABASE_ANON_KEY=
ACCOUNT_DELETION_WEB_ENABLED=false
```

In `tests/conftest.py` `Settings(...)`, add:

```python
        supabase_anon_key="test-anon-key",
```

- [ ] **Step 4: Implement the route and minimal template**

In `app/api/pages.py`, import `html`, `json`, `Request`, and `HTMLResponse`. Add:

```python
DELETE_ACCOUNT_PAGE = Path(__file__).resolve().parents[1] / "static" / "delete-account.html"


@router.get("/delete-account", include_in_schema=False)
async def delete_account(request: Request) -> HTMLResponse:
    settings = request.app.state.settings
    config = {
        "supabaseUrl": settings.supabase_url,
        "supabaseAnonKey": settings.supabase_anon_key,
        "deletionEnabled": settings.account_deletion_web_enabled,
    }
    page = DELETE_ACCOUNT_PAGE.read_text(encoding="utf-8").replace(
        "__PRETTYCASH_CONFIG__",
        html.escape(json.dumps(config, separators=(",", ":")), quote=True),
    )
    return HTMLResponse(
        page,
        headers={
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "X-Frame-Options": "DENY",
            "X-Content-Type-Options": "nosniff",
        },
    )
```

Create `app/static/delete-account.html`:

```html
<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Delete your PrettyCash account</title>
</head>
<body data-config="__PRETTYCASH_CONFIG__">
  <h1>Delete your PrettyCash account</h1>
</body>
</html>
```

- [ ] **Step 5: Run the route tests to verify they pass**

Run: `uv run pytest tests/test_api_delete_account.py -v`
Expected: 4 passed.

- [ ] **Step 6: Commit**

```bash
git add app/core/config.py .env.example tests/conftest.py app/api/pages.py \
  app/static/delete-account.html tests/test_api_delete_account.py
git commit -m "feat: add public delete-account route"
```

---

### Task 2: Branded page and public assets

**Files:**
- Modify: `app/main.py`
- Modify: `app/api/pages.py`
- Replace: `app/static/delete-account.html`
- Create: `app/static/delete-account/assets/delete-account.css`
- Create: `app/static/delete-account/assets/delete-account.js` (stub)
- Create: `app/static/delete-account/assets/profile.png`
- Create: `app/static/delete-account/assets/favicon.png`
- Create: `app/static/delete-account/assets/Poppins-{Regular,Medium,SemiBold,Bold}.ttf`
- Create: `app/static/delete-account/assets/supabase-js.min.js`
- Modify: `tests/test_api_delete_account.py`

**Interfaces:**
- Consumes: `GET /delete-account`, `Settings`.
- Produces: `GET /delete-account/assets/*`, branded page shell with `data-config`.

- [ ] **Step 1: Write the failing asset/brand tests**

Append to `tests/test_api_delete_account.py`:

```python
async def test_delete_account_page_uses_local_brand_assets(client):
    response = await client.get("/delete-account")
    assert "assets/profile.png" in response.text
    assert "assets/Poppins-Regular.ttf" in response.text
    assert "assets/supabase-js.min.js" in response.text
    assert "assets/delete-account.css" in response.text


async def test_delete_account_asset_is_public(client):
    response = await client.get("/delete-account/assets/favicon.png")
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/test_api_delete_account.py -v`
Expected: the brand-asset and asset-route tests fail.

- [ ] **Step 3: Copy/convert the brand assets**

Copy from `PrettyCash/design/prototype/assets/` and `PrettyCash/assets/`:

```bash
cp docs/prototypes/2026-12-12-delete-account/assets/profile.png \
  app/static/delete-account/assets/profile.png
cp docs/prototypes/2026-12-12-delete-account/assets/favicon.png \
  app/static/delete-account/assets/favicon.png
cp docs/prototypes/2026-12-12-delete-account/assets/Poppins-Regular.ttf \
  docs/prototypes/2026-12-12-delete-account/assets/Poppins-Medium.ttf \
  docs/prototypes/2026-12-12-delete-account/assets/Poppins-SemiBold.ttf \
  docs/prototypes/2026-12-12-delete-account/assets/Poppins-Bold.ttf \
  app/static/delete-account/assets/
cp /Users/user/Documents/PrettyCash/node_modules/@supabase/supabase-js/dist/umd/supabase.js \
  app/static/delete-account/assets/supabase-js.min.js
```

- [ ] **Step 4: Mount the asset directory**

In `app/api/pages.py`, add:

```python
DELETE_ACCOUNT_ASSETS = Path(__file__).resolve().parents[1] / "static" / "delete-account" / "assets"
```

In `app/main.py`, import `StaticFiles` and `DELETE_ACCOUNT_ASSETS`, then mount after the routers:

```python
    app.mount(
        "/delete-account/assets",
        StaticFiles(directory=DELETE_ACCOUNT_ASSETS),
        name="delete-account-assets",
    )
```

- [ ] **Step 5: Replace the template with the branded shell**

Adapt `docs/prototypes/2026-12-12-delete-account/index.html`:

- Remove the prototype bar and the `Preview` select.
- Keep the brand tokens, Poppins, profile logo, cards, chips, data section, and support links.
- Move inline CSS to `assets/delete-account.css` and inline JS to `assets/delete-account.js`.
- Add `data-config="__PRETTYCASH_CONFIG__"` to `<body>`.
- Link the favicon, CSS, and SDK/JS with relative `assets/...` paths.
- Keep the four flow views (`request-view`, `inbox-view`, `confirm-view`, `success-panel`) but
  rename the success copy to the immediate-delete version. The initial visible view may be the
  request form; Task 3 switches views based on the session.
- The final delete button must be disabled when `deletionEnabled` is false.

- [ ] **Step 6: Add the stub JS**

`app/static/delete-account/assets/delete-account.js` should at minimum parse `document.body.dataset.config`
and expose `window.PrettyCashDeletionConfig` for Task 3. Do not call Supabase yet.

- [ ] **Step 7: Run the tests to verify they pass**

Run: `uv run pytest tests/test_api_delete_account.py -v`
Expected: all tests pass, including the asset route.

- [ ] **Step 8: Commit**

```bash
git add app/main.py app/api/pages.py app/static/delete-account.html \
  app/static/delete-account/assets tests/test_api_delete_account.py
git commit -m "feat: add branded delete-account page assets"
```

---

### Task 3: Real magic-link flow and feature flag

**Files:**
- Replace: `app/static/delete-account/assets/delete-account.js`
- Modify: `app/static/delete-account.html` if a loading view is needed
- Modify: `tests/test_api_delete_account.py`

**Interfaces:**
- Consumes: `window.PrettyCashDeletionConfig`,
  `window.supabase.createClient`, `GET /delete-account`.
- Produces: request → real email → verified session → confirm view; delete button enabled only
  when `deletionEnabled` is true.

- [ ] **Step 1: Write the failing security-contract test**

Append to `tests/test_api_delete_account.py`:

```python
async def test_delete_account_script_pins_security_contract(client):
    response = await client.get("/delete-account/assets/delete-account.js")
    assert response.status_code == 200
    text = response.text
    assert "flowType: 'pkce'" in text
    assert "shouldCreateUser: false" in text
    assert "getAuthenticatorAssuranceLevel" in text
    assert "delete-now" in text
    assert "deletionEnabled" in text
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `uv run pytest tests/test_api_delete_account.py::test_delete_account_script_pins_security_contract -v`
Expected: fail because the stub lacks the strings.

- [ ] **Step 3: Implement the client flow**

In `delete-account.js`:

- Parse `document.body.dataset.config`.
- Create the client:
  ```js
  const supabase = window.supabase.createClient(config.supabaseUrl, config.supabaseAnonKey, {
    auth: { flowType: 'pkce', detectSessionInUrl: true },
  });
  ```
- Show a loading state, then call `supabase.auth.getSession()`.
- Subscribe to `onAuthStateChange`; if a session exists, show the confirm view with
  `session.user.email`.
- Request form submit:
  ```js
  await supabase.auth.signInWithOtp({
    email,
    options: {
      shouldCreateUser: false,
      emailRedirectTo: `${window.location.origin}/delete-account`,
    },
  });
  ```
  Always show the generic inbox message, even on an unknown email or Supabase error.
- MFA guard:
  ```js
  const { data } = await supabase.auth.mfa.getAuthenticatorAssuranceLevel();
  if (data.nextLevel === 'aal2' && data.currentLevel !== 'aal2') {
    showMfaBlocked();
    return;
  }
  ```
- If `config.deletionEnabled` is false, disable the delete button and show:
  "This build verifies your email but does not delete your account."
- If true, the final click calls:
  ```js
  await supabase.functions.invoke('delete-account', { body: { action: 'delete-now' } });
  ```
  Then `supabase.auth.signOut({ scope: 'local' })` and show the deleted state.
- "Use a different email" signs out locally and returns to the request form.

- [ ] **Step 4: Run the security-contract test**

Run: `uv run pytest tests/test_api_delete_account.py -v`
Expected: pass.

- [ ] **Step 5: Manual Milestone 1 verification**

Set `SUPABASE_URL` and `SUPABASE_ANON_KEY` in `.env` (the anon key is public; do not use the service
role key). Run `uv run uvicorn app.main:create_app --factory --port 8000`, open
`http://localhost:8000/delete-account`, request a link with a real test inbox, click it, and confirm
the page shows the verified account email. With `ACCOUNT_DELETION_WEB_ENABLED=false`, the delete
button must be disabled and no Edge Function call should occur.

- [ ] **Step 6: Commit**

```bash
git add app/static/delete-account.html app/static/delete-account/assets/delete-account.js \
  tests/test_api_delete_account.py
git commit -m "feat: add real email verification flow"
```

---

### Task 4: Skip queued jobs after deletion

**Files:**
- Modify: `app/store/base.py`
- Modify: `app/store/supabase.py`
- Modify: `app/workers/worker.py`
- Modify: `app/workers/classifier.py`
- Modify: `tests/conftest.py`
- Modify: `tests/test_workers.py`
- Modify: `tests/test_workers_classifier.py`
- Modify: `tests/test_store.py`

**Interfaces:**
- Consumes: existing `process_job`, `JobStore`, `SupabaseJobStore`.
- Produces: `mark_processing(job_id: str) -> bool`; workers return without processing when `False`.

- [ ] **Step 1: Write the failing worker tests**

In `tests/test_workers.py`, add:

```python
class MissingJobStore:
    def mark_processing(self, job_id: str) -> bool:
        return False


def test_process_job_skips_when_the_job_row_is_gone():
    analyzer = RecordingAnalyzer()
    result = process_job(
        Job(job_id="deleted", image_base64="aGk=", mime_type="image/jpeg"),
        analyzer,
        MissingJobStore(),
    )
    assert result is None
    assert analyzer.kwargs is None
```

In `tests/test_workers_classifier.py`, add:

```python
class MissingJobStore(RecordingStore):
    def mark_processing(self, job_id: str) -> bool:
        return False


def test_process_job_skips_when_the_job_row_is_gone():
    extract = SyncQueue()
    result = process_job(
        _job(), FakeClassifier(noul=0.9), extract, MissingJobStore(), threshold=0.3
    )
    assert result is False
    assert extract.size() == 0
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest tests/test_workers.py tests/test_workers_classifier.py -v`
Expected: the new tests fail because `mark_processing` returns `None` / the workers still process.

- [ ] **Step 3: Implement the boolean contract**

- `JobStore.mark_processing` returns `bool`.
- `SupabaseJobStore.mark_processing` uses `.select("id")` and returns `bool(response.data)`.
- `worker.process_job` returns `ReceiptDraft | None`; if `not job_store.mark_processing(...)`,
  log `"Skipping deleted job %s"` and return `None`.
- `classifier.process_job` returns `False` immediately when `mark_processing` is false.
- Update `FakeJobStore` and `RecordingStore.mark_processing` to return `True`.
- Update `run_worker` logging to only say "Processed job" when a draft was produced.

- [ ] **Step 4: Update the store test**

In `tests/test_store.py`, set `client.next_data = [{"id": "abc"}]` before `store.mark_processing("abc")`
and assert the return is `True`; assert `("select", ("id",))` is in the calls.

- [ ] **Step 5: Run the full suite**

Run: `uv run pytest`
Expected: all tests pass.

- [ ] **Step 6: Commit**

```bash
git add app/store/base.py app/store/supabase.py app/workers/worker.py \
  app/workers/classifier.py tests/conftest.py tests/test_workers.py \
  tests/test_workers_classifier.py tests/test_store.py
git commit -m "fix: skip queued receipt jobs after account deletion"
```

---

### Task 5: Cascade receipt data with the auth user

**Files:**
- Create: `supabase/migrations/0007_receipt_jobs_user_id_cascade.sql`

**Interfaces:**
- Consumes: live `receipt_jobs.user_id` constraint.
- Produces: `ON DELETE CASCADE` FK and `receipt_jobs_user_id_idx`.

- [ ] **Step 1: Add the migration**

```sql
-- Defense in depth: the live purge deletes receipt_jobs first, but a missed step
-- must not leave financial data behind when the auth user is removed.
alter table public.receipt_jobs
  drop constraint if exists receipt_jobs_user_id_fkey;

alter table public.receipt_jobs
  add constraint receipt_jobs_user_id_fkey
  foreign key (user_id) references auth.users(id) on delete cascade;

create index if not exists receipt_jobs_user_id_idx
  on public.receipt_jobs(user_id);
```

- [ ] **Step 2: Verify the SQL is syntactically valid**

Run: `git diff --check`
Expected: no whitespace errors. Do not run `supabase db push`; the live migration history must be
reconciled first (see the spec's rollout notes).

- [ ] **Step 3: Commit**

```bash
git add supabase/migrations/0007_receipt_jobs_user_id_cascade.sql
git commit -m "fix: cascade receipt jobs with the auth user"
```

---

### Task 6: Privacy policy deletion disclosures

**Files:**
- Modify: `app/static/privacy.html`
- Modify: `tests/test_api_privacy.py`

**Interfaces:**
- Consumes: existing `GET /privacy`.
- Produces: firm deletion wording, link to `/delete-account`, retention disclosure.

- [ ] **Step 1: Write the failing privacy tests**

Append to `tests/test_api_privacy.py`:

```python
async def test_privacy_page_links_to_account_deletion(client):
    response = await client.get("/privacy")
    assert "https://prettycash.app/delete-account" in response.text
    assert "deactivate or delete" not in response.text.lower()
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `uv run pytest tests/test_api_privacy.py -v`
Expected: fail on the missing link / old wording.

- [ ] **Step 3: Update the policy**

- Replace the account-termination phrase "deactivate or delete" with "permanently delete" using a
  regex that tolerates inline tags.
- Add a visible **Account deletion** block near the end of the policy with:
  - In-app deletion and `https://prettycash.app/delete-account`.
  - The web flow deletes immediately; the in-app flow offers a 30-day grace period.
  - Deleted data: profile, receipts/results, scan history, usage data.
  - Retained data: RevenueCat/Google Play purchase and tax records, legal/fraud records, and
    backup copies, as described in the policy.
  - Support: `hello.prettycash@gmail.com`.
- Keep the existing visual style (`data-custom-class="body_text"`).

- [ ] **Step 4: Run the privacy tests**

Run: `uv run pytest tests/test_api_privacy.py -v`
Expected: pass.

- [ ] **Step 5: Commit**

```bash
git add app/static/privacy.html tests/test_api_privacy.py
git commit -m "docs: disclose account deletion and retention"
```

---

### Task 7: Architecture and index updates

**Files:**
- Modify: `docs/prettycash-backend-architecture/ARCHITECTURE.md`
- Modify: `docs/specs/04-web-content/WEB-CONTENT.md`
- Modify: `docs/plans/04-web-content/WEB-CONTENT-PLANS.md`
- Modify: `README.md`
- Modify: `docs/specs/04-web-content/2026-12-12-public-account-deletion-page-design.md` status

**Interfaces:**
- Consumes: the implementation and tests.
- Produces: architecture, spec/plan indexes, and README match the shipped behavior.

- [ ] **Step 1: Update `ARCHITECTURE.md`**

- §4: add the spec/plan row.
- §8: add `GET /delete-account` and `/delete-account/assets/*`.
- §9.1: add `receipt_jobs.user_id` and the cascade/index.
- §11: add `SUPABASE_ANON_KEY` and `ACCOUNT_DELETION_WEB_ENABLED`.
- §12: note the page is served from the API image.
- §14: add PKCE magic link, MFA guard, no service role in the page, exact CORS, worker guard.
- §16: add cross-repo deletion-function/migration drift and support-email follow-ups.
- §17: add the spec and plan.
- §18: append the change-log row.

- [ ] **Step 2: Update the MOCs and README**

- `WEB-CONTENT.md`: add the plan link.
- `WEB-CONTENT-PLANS.md`: add the plan.
- `README.md`: add `GET /delete-account`, `SUPABASE_ANON_KEY`, and
  `ACCOUNT_DELETION_WEB_ENABLED`.
- Set the spec frontmatter `status: in-progress` and the plan `status: in-progress`.

- [ ] **Step 3: Verify docs**

Run: `git diff --check`
Expected: no whitespace errors.

- [ ] **Step 4: Commit**

```bash
git add docs/prettycash-backend-architecture/ARCHITECTURE.md \
  docs/specs/04-web-content/WEB-CONTENT.md \
  docs/plans/04-web-content/WEB-CONTENT-PLANS.md README.md \
  docs/specs/04-web-content/2026-12-12-public-account-deletion-page-design.md \
  docs/plans/04-web-content/2026-12-12-public-account-deletion-page.md
git commit -m "docs: record the account deletion web flow"
```

---

### Task 8: Verify and open the PR

**Files:** none.

- [ ] **Step 1: Run the full verification**

Run: `uv run pytest`
Expected: all tests pass.

Run: `uv run ruff check .`
Expected: `All checks passed!`

- [ ] **Step 2: Manual browser check**

Run the API locally and open `http://localhost:8000/delete-account`:
- Page loads without auth.
- Request form validates.
- With a real Supabase anon key, the magic link arrives and returns to the verified state.
- With `ACCOUNT_DELETION_WEB_ENABLED=false`, the delete button is disabled.
- Mobile width 390–430 px.

- [ ] **Step 3: Inspect and commit the remaining diff**

```bash
git status
git diff --stat
```

Commit any remaining files with a focused message.

- [ ] **Step 4: Push and open the PR**

```bash
git push -u origin feat/web-account-deletion
gh pr create --base main --head feat/web-account-deletion \
  --title "feat: add public account deletion web flow" \
  --body "Implements Milestone 1 of the account deletion web flow.

- Public GET /delete-account with the official PrettyCash brand.
- Real Supabase magic-link email (PKCE, shouldCreateUser=false).
- Verified-session confirmation; MFA accounts are blocked.
- ACCOUNT_DELETION_WEB_ENABLED defaults to false; delete-now is wired but disabled.
- Worker guard for queued jobs after deletion; receipt_jobs cascade migration.
- Privacy policy deletion/retention disclosures.

Before enabling deletion:
- Vendor/verify the live delete-account and purge-deletion-requests functions.
- Restrict Edge Function CORS.
- Reconcile the live migration history and apply 0007.
- Verify a disposable-account purge end to end.

Manual real-email test:
1. Set SUPABASE_URL and SUPABASE_ANON_KEY in .env.
2. Run `uv run uvicorn app.main:create_app --factory --port 8000`.
3. Open http://localhost:8000/delete-account and request a link.
4. Confirm the page verifies the session and the delete button is disabled while the flag is false."
```

- [ ] **Step 5: Report the PR URL and the manual-test result**

Include the PR link and any test failures or skipped checks in the final message.
