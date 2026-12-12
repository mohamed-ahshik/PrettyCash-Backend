---
title: "Public Account Deletion Web Flow"
type: spec
status: in-progress
date: 2026-12-12
section: web-content
tags:
  - prettycash
  - spec
  - web-content
  - account-deletion
  - supabase
  - play-policy
  - security
---

# PrettyCash — Public Account Deletion Web Flow (Design)

**Date:** 2026-12-12
**Status:** In progress — owner approved 2026-12-12; Milestone 1 implemented, Milestone 2 gated by
`ACCOUNT_DELETION_WEB_ENABLED`.

---

## Related

- Architecture: [[ARCHITECTURE#8. API Contract|API Contract]], [[ARCHITECTURE#11. Configuration|Configuration]],
  [[ARCHITECTURE#12. Deployment|Deployment]], [[ARCHITECTURE#14. Security|Security]]
- Section: [[WEB-CONTENT]]
- Visual reference: `docs/prototypes/2026-12-12-delete-account/index.html`
- Brand source: `PrettyCash/design/brand.md` (sibling repo)
- Existing in-app deletion: `PrettyCash/docs/architecture/02-authentication.md` (sibling repo)
- Play policy: [Account deletion requirements](https://support.google.com/googleplay/android-developer/answer/13327111),
  [User Data policy](https://support.google.com/googleplay/android-developer/answer/13316080)
- Security reviewers: two independent reviews completed 2026-12-12; findings folded into this spec.

## Architecture Alignment

- **Layers touched:** HTTP (`app/api/pages.py`), app factory (`app/main.py`), configuration
  (`app/core/config.py`), static assets (`app/static/delete-account/`), tests.
- **New dependencies or boundaries:** one public HTML route, one public static-asset mount, and one
  public browser configuration value (`SUPABASE_ANON_KEY`). The browser talks directly to Supabase
  Auth and the existing `delete-account` Edge Function. No new Python runtime dependency, container,
  queue, or table is introduced in this repo.
- **API contract:** adds `GET /delete-account` (HTML, outside `/api/v1`, not in OpenAPI) and
  `GET /delete-account/assets/*` (fonts, logo, vendored Supabase JS, page JS/CSS). The existing
  `/api/v1/*` contract is unchanged.
- **Data/schema changes:** none in this repo for Milestone 1. Milestone 2 depends on cross-repo
  Supabase changes: vendor the live deletion Edge Functions, change `receipt_jobs.user_id` to
  `ON DELETE CASCADE`, add a `receipt_jobs(user_id)` index, and add a worker guard for queued jobs.
- **Configuration:** add `SUPABASE_ANON_KEY` (public, browser-safe) to `Settings`, `.env.example`,
  tests, and deployment secrets. `SUPABASE_SERVICE_ROLE_KEY` must never reach the page.
- **Deployment:** unchanged routing. Cloudflare already sends `prettycash.app` to FastAPI on port
  8000. The Docker image already copies `app/`, so new static assets ship without a Dockerfile
  change. Supabase Auth redirect allowlist must add the web URLs.
- **Current vs target:** `GET /delete-account` currently returns 404 and no real email is sent. The
  target is a public, branded page that sends a real Supabase magic link, verifies the session, and
  (after Milestone 2) deletes the account immediately through the existing `delete-now` action.
- **Docs to update before implementation:** `ARCHITECTURE.md` §8, §9.1, §11, §12, §14, §17, §18;
  `WEB-CONTENT.md`; `SPECS.md`; `README.md` if user-facing behavior changes.

## Intent

Google Play requires an external web resource where users can request account deletion without
reinstalling the app. The in-app deletion flow already exists. This spec adds the missing web route
and uses the account email as the identity proof, while reusing the existing Supabase deletion
backend instead of creating a second purge path.

The flow is split into two milestones so real email can be tested safely before any account is
deleted:

1. **Milestone 1 — real email verification harness.** A public page sends a real Supabase magic
   link, verifies the returning session, shows the account email, and stops before deletion. No
   account can be deleted from this milestone.
2. **Milestone 2 — production deletion.** The verified page calls the existing
   `delete-account { action: 'delete-now' }` Edge Function and shows a final success state.

## Goals

- Serve a public, branded `GET /delete-account` page from the existing FastAPI image.
- Send a **real email** through the Supabase Auth magic-link flow already used by the app.
- Prove control of the account email before showing the final delete action.
- Reuse the existing Supabase `delete-account` / `purge-deletion-requests` implementation; do not
  add a second `admin.deleteUser()` path.
- Delete immediately on the web. The in-app flow remains the 30-day grace-period option; the page
  states that difference clearly.
- Include the Play-required disclosures: permanent deletion, subscription cancellation, retention,
  support fallback, and no app reinstall.
- Use the official PrettyCash brand tokens and assets from `PrettyCash/design/brand.md`.
- Keep the page usable on mobile, without the app installed, and without third-party analytics.

## Non-goals

- No 30-day web grace period in this version. The existing 30-day flow remains in-app only because
  its current enforcement is client-side; shipping it on the web would imply server-side protection
  that does not exist.
- No new transactional email provider. The verification email is Supabase Auth's existing email.
  A separate post-deletion confirmation email is a follow-up.
- No custom token table. Supabase Auth owns the magic-link token.
- No full MFA challenge UI. Accounts with verified MFA factors are blocked from web deletion and
  directed to the app/support.
- No support portal, data-export flow, survey, or retention offer.
- No changes to the `/api/v1` receipt, billing, or queue contracts.

## Current State

- `https://prettycash.app/delete-account` returns 404. `app/api/pages.py` serves only `/` and
  `/privacy`.
- The mobile app already has account deletion: `delete-account` Edge Function actions
  `request`, `cancel`, `delete-now`; hourly `purge-deletion-requests`; 30-day `deletion_requests`
  grace period.
- The live purge deletes PostHog persons, `receipt_jobs`, `receipts/<user_id>/*` storage objects,
  then the auth user. It deliberately retains RevenueCat purchase records and Supabase backups.
- The backend repo does not contain the live Edge Functions or the full live schema; local
  migrations are incomplete. This is a version-control and reproducibility gap that must be fixed
  before production deletion is enabled.
- `receipt_jobs.user_id` is `ON DELETE SET NULL`; the purge explicitly deletes those rows first.
  Storage objects do not cascade and must be deleted through the Storage API.
- Redis queue payloads contain base64 receipt images. A queued job can outlive deletion unless the
  worker checks that the `receipt_jobs` row still exists.
- The privacy policy says “deactivate or delete”; Play says deactivation/freezing is not deletion.

## Approaches Considered

1. **Support-email-only page (rejected).** A dedicated page with a monitored support email is
   policy-compliant and fastest, but it is manual, easy to miss, and does not prove identity. Keep
   support as a fallback, not the primary path.
2. **FastAPI endpoints + new deletion-token table + email provider (rejected for this version).**
   Maximum control, but duplicates the existing live deletion implementation, adds a new email
   provider, and creates a second purge path that can drift. The security review called this out as
   a P0 risk.
3. **FastAPI page + Supabase Auth magic link + existing Edge Function (chosen).** Reuses the real
   email delivery and the already-live purge. The web page is a thin client: authenticate, confirm,
   invoke `delete-now`. No new deletion logic in this repo.
4. **Reuse the 30-day `request` flow on the web (deferred).** Consistent with the app, but the
   current grace period is only a client-side gate: sessions are not revoked and the backend does
   not enforce pending deletion. Do this only after server-side enforcement and session revocation
   are designed. For now, the web deletes immediately and the app remains the grace-period option.

## Design

### Milestone 1 — real email verification harness

- `GET /delete-account` serves a branded HTML page from FastAPI with `Cache-Control: no-store`.
- The page loads a pinned, locally vendored Supabase JS SDK and initializes it with:
  - `SUPABASE_URL` and `SUPABASE_ANON_KEY` injected by FastAPI.
  - `flowType: 'pkce'` and `detectSessionInUrl: true`.
- If there is no session, the page shows the request form. On submit:
  - Validate the email locally.
  - Call `supabase.auth.signInWithOtp({ email, options: { shouldCreateUser: false,
    emailRedirectTo: '<origin>/delete-account' } })`.
  - Always show the same message: “If an account exists for that email, we sent a verification
    link.” Do not reveal whether the email is registered.
- Supabase sends a real email from the project's configured SMTP. No new email provider.
- The link returns to `/delete-account`; the SDK exchanges the PKCE code for a session.
- The page reads `supabase.auth.getUser()` and displays the authenticated account email. The typed
  email is never used as the deletion target.
- MFA guard: call `supabase.auth.mfa.getAuthenticatorAssuranceLevel()`. If
  `nextLevel === 'aal2'` and `currentLevel !== 'aal2'`, show “This account has two-factor
  authentication. Delete it in the app or contact support.” Do not enable deletion.
- Milestone 1 ends at a verified state. The final button is visible but disabled or clearly marked
  “Deletion is not enabled in this build.” No Edge Function call is made.
- This milestone is safe to test with a disposable account and can be deployed to staging/local
  before the production purge prerequisites are complete.

### Milestone 2 — production deletion

- After the verified state and MFA guard, show the final confirmation:
  - Account email.
  - What will be deleted (profile, receipts, scan results, history, preferences).
  - What may be retained (legal/tax/fraud, RevenueCat/Google Play purchase records, Supabase
    backups).
  - Play subscription warning and link.
  - A required confirmation checkbox.
  - A destructive button: “Delete my account permanently.”
- The page must **not** delete on load or on the magic-link GET. Deletion happens only on the
  button click.
- On click, call:
  - `supabase.functions.invoke('delete-account', { body: { action: 'delete-now' } })`.
- The existing Edge Function verifies the JWT and runs `purgeUser`: PostHog persons, `receipt_jobs`,
  receipt storage objects, then the auth user. This is the only production purge path.
- On success: `supabase.auth.signOut({ scope: 'local' })`, show “Your account has been deleted,”
  and link back to `https://prettycash.app`.
- On failure: show a generic error, a support link, and a retry option. Do not expose raw provider
  errors or tokens.
- The page states: “The web flow deletes immediately. If you want a 30-day grace period, use the
  in-app deletion option.”

### Page states and copy

1. **Request form** — email, confirmation checkbox, “Request account deletion,” security note
   (“We verify by email”), support fallback, privacy link.
2. **Check your inbox** — generic copy, masked/full account email, mock/real email explanation,
   resend cooldown, “Use a different email.”
3. **Confirm deletion** — account email, deletion summary, retention summary, subscription warning,
   required checkbox, destructive button, cancel/support.
4. **Deletion complete** — confirmation, subscription reminder, support, back to PrettyCash.
5. **Blocked/error states** — invalid/expired link, MFA-blocked, network error, deletion failed.

### Brand and assets

- Use `PrettyCash/design/brand.md` as the source of truth: `#00674F` primary, `#FAFAFA` canvas,
  `#EEF2F0` page wash, `#1E2422` text, `#5C6670` muted, `#E6EDEB` borders, `#E7FAF3` mint,
  `#FFF7D6` yellow, `#C0392B` danger, Poppins 400/500/600/700.
- Use the official Profile page logo (`assets/page-logos/profile.png`) directly on the background;
  do not put a tile behind a page logo. Use the favicon and brand mark from the sibling repo.
- Cards: 20 px radius, 1 px `#E6EDEB` border, subtle green-black shadow. Inputs: 12 px radius.
  Inner panels: 16 px. Pills: 999 px.
- No external font CDN, analytics, or third-party scripts. Vendor Poppins WOFF2 subsets and the
  pinned Supabase JS SDK under `app/static/delete-account/assets/`.
- The prototype at `docs/prototypes/2026-12-12-delete-account/index.html` is the visual reference;
  production copy and the immediate-delete success state replace the prototype's 30-day preview.

### Security controls

- **No account enumeration:** identical response for known, unknown, and suppressed emails; send
  email asynchronously; generic invalid/expired-token page. Supabase Auth's own OTP rate limits
  apply; add a client cooldown for repeat submissions.
- **No GET mutation:** the magic-link GET only renders the page. Deletion is a POST/function call
  after an explicit click.
- **PKCE:** use the authorization-code flow so tokens are not left in the URL fragment. Do not log
  tokens, email addresses, or query strings containing auth codes.
- **JWT only:** the page calls the Edge Function with the Supabase access token, not a cookie.
  This avoids CSRF. No service-role key in the page.
- **Exact CORS:** restrict the Edge Function's `Access-Control-Allow-Origin` to
  `https://prettycash.app` and the local development origin. Do not leave `*` for the deletion
  action.
- **MFA guard:** verified MFA accounts are blocked from the web magic-link path. A future spec can
  add AAL2 step-up.
- **Residual risk:** email possession is the only factor for non-MFA accounts. The page mitigates
  with a magic link, a final confirmation, the in-app 30-day grace alternative, and the ability to
  ignore an unrequested email. This residual risk is explicitly accepted for v1.
- **Headers:** `Cache-Control: no-store`, `Referrer-Policy: no-referrer`, `X-Frame-Options: DENY`,
  `X-Content-Type-Options: nosniff`, and a CSP that allows only `self`, the Supabase project origin,
  and required inline styles/scripts.
- **Support fallback:** `hello.prettycash@gmail.com` remains the visible support route for v1.
  Support must not delete from an email request alone; verify with an authenticated in-app session
  or strong manual proof, then use the same purge path. A branded support address/portal is a
  follow-up.

### Deletion and data dependencies

The web page does not delete data itself. It invokes the existing `delete-now` action. Before
Milestone 2 ships, the following must be verified in the sibling repo / live Supabase project:

1. `purgeUser` deletes, in order: PostHog persons, `receipt_jobs` rows, `receipts/<user_id>/*`
   storage objects, then the auth user.
2. `receipt_jobs.user_id` becomes `ON DELETE CASCADE` and gets an index (migration, defense in
   depth). The live purge already deletes these rows explicitly.
3. Workers skip a queued Redis job whose `receipt_jobs` row no longer exists. `mark_processing`
   should report whether a row was updated; the classifier must not forward a deleted job to
   extraction. This prevents a queued image from being processed after deletion.
4. The mobile app clears local batch drafts / cached receipt data when it detects the account no
   longer exists.
5. The live Edge Functions and deletion migration are vendored into version control; local
   migration history is reconciled with `supabase db pull`.
6. RevenueCat/Google Play purchase records and Supabase backups are retained and disclosed.

## API / Route Contract

| Route | Auth | Behavior |
|---|---|---|
| `GET /delete-account` | No | Public HTML page; `Cache-Control: no-store`; not in OpenAPI |
| `GET /delete-account/` | No | 307 redirect to `/delete-account` |
| `GET /delete-account/assets/*` | No | Static fonts, logo, CSS, JS, vendored Supabase SDK |
| `POST /api/v1/account-deletion/*` | — | Not added in this design. The page uses Supabase Auth and the existing Edge Function. |

The existing `/api/v1/*` contract does not change.

## Configuration

| Var | Required | Public? | Purpose |
|---|---|---|---|
| `SUPABASE_URL` | Yes | Yes (already used by clients) | Supabase Auth and Edge Function origin |
| `SUPABASE_ANON_KEY` | Yes | Yes | Browser Auth/Edge Function client |
| `SUPABASE_SERVICE_ROLE_KEY` | Yes | **Never** | Server-side only; never injected into HTML |

Add `SUPABASE_ANON_KEY` to `app/core/config.py`, `.env.example`, the test settings fixture, and the
deployment secret set. The page must fail closed with a visible configuration error if either
public value is missing.

## Privacy Policy and Play Console

- Update `app/static/privacy.html`:
  - Replace “deactivate or delete” with a firm “permanently delete” commitment.
  - State that the web flow deletes immediately; the in-app flow offers a 30-day grace period.
  - Disclose retained records: RevenueCat/Google Play purchase and tax records, Supabase backups,
    and fraud/legal records.
  - Disclose that PostHog AI events and receipt data are deleted, and that service providers are
    asked to delete on PrettyCash's behalf.
  - Link to `https://prettycash.app/delete-account` and the support route.
- Play Console: enter `https://prettycash.app/delete-account` in
  **App content → Data safety → Data deletion**. The privacy policy URL is a separate field.
- Answer the Data safety “deletion request” question accurately and keep the form consistent with
  the actual behavior.
- Verify the URL loads logged out, on mobile, without the app installed, before entering it.

## Testing

### Automated (this repo)

- `GET /delete-account` with no credentials → `200`, `text/html; charset=utf-8`,
  `Cache-Control: no-store`, expected title/copy.
- The rendered HTML contains `SUPABASE_URL` and the public anon key but **never**
  `SUPABASE_SERVICE_ROLE_KEY`.
- `/delete-account` is absent from `/openapi.json`.
- `/delete-account/` → `307` to `/delete-account`.
- Static asset route returns the logo/font/SDK with the expected content types.
- `uv run pytest` and `uv run ruff check .` pass.

### Manual / integration

- Request a magic link with a real test inbox; confirm the email arrives and the link returns to
  the page with a session.
- Unknown email returns the same generic message and does not reveal registration.
- Expired/reused link shows a generic error and a “request a new link” path.
- MFA-enabled test account is blocked from web deletion.
- Milestone 1: verified state does not call the Edge Function and does not delete.
- Milestone 2 (disposable account): final confirmation → `delete-now` → success; verify zero
  `receipt_jobs`, zero `receipts/<uid>` objects, no auth user, invalid sessions, no PostHog person,
  and no queued Redis image processed afterward.
- Mobile browser at 390–430 px; no app installed; page works without reinstall.
- Play Console URL check and Data deletion field.

## Rollout

1. Implement Milestone 1 (page, config, assets, tests) and test with a real inbox.
2. Vendor/reconcile the live Supabase deletion functions and schema; add the FK/index migration and
   worker guard; verify the purge on a disposable account.
3. Implement Milestone 2 (final confirm + `delete-now` + success state) behind a feature flag or
   environment check until the prerequisites pass.
4. Update the privacy policy and complete the Play Console Data deletion field.
5. Deploy to production, verify `https://prettycash.app/delete-account` logged out and on mobile,
   then submit the Play update.

## Risks and Open Items

- **Immediate deletion is irreversible.** Email is the only factor for non-MFA accounts. Accepted
  for v1; the in-app 30-day grace remains available. MFA accounts are blocked.
- **Cross-repo drift.** The live Edge Functions and schema are not in this repo. Milestone 2 cannot
  ship until they are vendored and verified.
- **Queued Redis images.** Without the worker guard, a receipt queued before deletion can still be
  processed afterward. Required before Milestone 2.
- **Local device data.** The web flow cannot clear the phone's local drafts; the app must clear
  them on next launch or the user must delete the app.
- **No completion email.** The magic link is real; a separate post-deletion email needs a
  transactional provider (follow-up).
- **Support email is a personal Gmail.** A branded support address/portal and stronger support
  verification are follow-ups.
- **Migration drift.** Local migrations do not currently reproduce production; reconcile with
  `supabase db pull` before adding the FK/index migration.
- **MFA.** If PrettyCash adds MFA, the web flow must require AAL2 or stay blocked for MFA users.

## Out of Scope / Follow-ups

- 30-day web grace period with immediate session revocation and server-side pending enforcement.
- Full AAL2 MFA challenge UI.
- Dedicated deletion-token table and FastAPI deletion endpoints (only if the Supabase approach is
  rejected).
- Transactional completion/cancellation emails.
- Pseudonymous deletion audit table.
- Branded support portal and data-export flow.

## Approval Checklist

- [ ] Approve immediate web deletion (vs. 30-day web grace).
- [ ] Approve reusing Supabase Auth magic links and the existing `delete-now` Edge Function.
- [ ] Approve adding `SUPABASE_ANON_KEY` to backend config and injecting it into the page.
- [ ] Approve vendoring the Supabase JS SDK and Poppins assets (no external CDN).
- [ ] Approve the cross-repo prerequisites (vendor functions, FK/index, worker guard, CORS).
- [ ] Approve the privacy-policy changes and Play Console Data deletion step.
- [ ] Approve Milestone 1 as the first implementation step (real email, no deletion).
