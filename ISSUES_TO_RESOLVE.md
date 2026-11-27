# JobReach AI — functional and UI/UX issue backlog

Updated: 2026-11-27

This backlog focuses on remaining user-facing issues found in the current source review. It does not repeat defects already fixed in the current working tree. Priority reflects impact on the main job-search-to-outreach journey.

## Priority guide

- **P1 — Core workflow blocked or product data is materially misleading.** Resolve before calling the main journey complete.
- **P2 — Important reliability or usability issue.** Resolve before a broad release.
- **P3 — Polish or validation gap.** Resolve during release hardening.

## Recommended first fixes

1. **F-01/U-03:** Make registration and recovery usable with honest delivery states.
2. **F-03/U-05:** Complete provider event tracking or make all unmeasured metrics explicit.
3. **F-02/U-04:** Complete the semantic-match-to-contact-to-draft path.
4. **F-07:** Clarify model readiness and fallback behavior.
5. **V-01/V-04:** Complete automated and live integration verification.

## Functionality

### F-01 — Local registration and password recovery have no usable delivery path

**Priority:** P1 · **Status:** Confirmed from configuration and routes

The shipped configuration disables development verification/reset tokens, while the example and current local setup leave SMTP unset. Registration succeeds with `email_sent=false`, but the API returns no verification token. The user then cannot verify the account or use password reset. The auth screen says to continue/sign in without making the missing email transport clear.

**Relevant code:** `app/config.py`, `.env.example`, `main.py` auth routes, `frontend/src/pages/Auth.jsx`.

**Resolve when:**

- A fresh local install has a documented, safe verification path that does not expose tokens in a public deployment.
- Registration and reset screens state whether an email was actually sent and give a safe next step when delivery is unavailable.
- Add an integration test for SMTP success/failure and the local development path.

### F-02 — Jobs from global discovery cannot reliably become outreach drafts

**Priority:** P1 · **Status:** Partially resolved in working tree (discovery flow implemented; semantic match still needs contact capture)

Portal discovery stores jobs without a contact association. The discovery page now prompts for a user-supplied email, creates an owner-scoped contact, associates it with the job after company validation, and starts draft generation. The semantic match page still cannot capture a contact for an unassociated role.

**Relevant code:** `app/services/job_discovery_engine.py`, `main.py` job draft routes, `frontend/src/pages/Discovery.jsx`, `frontend/src/pages/SemanticMatch.jsx`.

**Resolve when:**

- A user can create or select a contact from a discovered job and associate it safely with that job.
- The action handles duplicate contacts, recipient email, company name, and job URL without creating duplicate job records.
- The user can proceed to a draft and see the selected company and role in the composer.

### F-03 — Delivery and engagement analytics are not end-to-end signals

**Priority:** P1 · **Status:** Confirmed from send and tracking paths

Normal sends record a `sent` event. Delivery callbacks are not connected, and the tracking pixel/link helpers are not inserted into outgoing messages. As a result, delivered/opened/clicked values generally remain zero even after real sends. The dashboard currently calculates percentages from those zeros as if they were measured outcomes.

**Relevant code:** `app/services/deliverability.py`, `main.py` send/tracking routes, `app/services/auto_sender.py`, `frontend/src/pages/Deliverability.jsx`.

**Resolve when:**

- Either provider events and explicitly enabled message tracking populate these measures end to end, or unsupported measures are presented as unavailable.
- The UI distinguishes “sent/accepted by Gmail” from confirmed delivery.
- A test covers one sent message through its tracking events and resulting statistics.

### F-04 — CSV export drops some fields present in the API response

**Priority:** P2 · **Status:** Resolved in working tree

The deliverability page maps API series into a reduced object containing date, sent, delivered, bounced, opened, and clicked. The CSV export then reads `blocked`, `complained`, and `unsubscribed` from that reduced object, so those columns export as zeros even when the API has values.

**Relevant code:** `frontend/src/pages/Deliverability.jsx`.

**Resolve when:**

- Every exported column is preserved through the client mapping and matches the selected date window.
- CSV values are escaped correctly and export behavior is covered with representative data.

### F-05 — One failed workspace request prevents every refreshed resource from updating

**Priority:** P2 · **Status:** Resolved in working tree

`WorkspaceContext.refresh()` loads dashboard, drafts, follow-ups, settings, billing, contacts-related data, analytics, inbox, campaigns, and alerts through one `Promise.all`. If any endpoint fails, none of the fetched resources are committed to state. This makes an optional integration failure capable of leaving the whole workspace stale.

**Relevant code:** `frontend/src/context/WorkspaceContext.jsx`.

**Resolve when:**

- Independent resources update independently, with required and optional requests clearly identified.
- Failed sections retain their last good data and expose a retry/error state.
- A failed inbox or billing request does not blank or block the dashboard and contacts.

### F-06 — Semantic “Run keyword match” action does not run a match

**Priority:** P2 · **Status:** Resolved in working tree

The semantic detail modal labels an action “Run keyword match,” but `handleMatch` only displays an informational toast and closes the modal. The JobCard Match action also only displays a message. The label promises work that does not happen.

**Relevant code:** `frontend/src/pages/SemanticMatch.jsx`.

**Resolve when:**

- The action invokes the keyword matching endpoint and updates the displayed score/reasons, or the non-action is removed and the UI explains why keyword scoring is unnecessary.
- The modal remains available when the operation fails so the user can retry or inspect the role.

### F-07 — Semantic matching cannot explain model unavailability

**Priority:** P2 · **Status:** Confirmed from service/UI contract; requires runtime check

When the embedding package or model cannot load, embedding generation returns no vector. The rebuild response does not explain whether the model is unavailable, a job failed, or there was no content. The UI can report a rebuild with zero processed jobs and still show an empty result state.

**Relevant code:** `app/services/semantic_matcher.py`, `main.py` rebuild route, `frontend/src/pages/SemanticMatch.jsx`.

**Resolve when:**

- The API reports model readiness and a clear failure reason separately from per-record failures.
- The page tells the user what action will make semantic matching available.
- Test both model-unavailable and model-ready paths.

### F-08 — Password reset does not revoke existing sessions

**Priority:** P2 · **Status:** Confirmed from session implementation

Sessions are stateless signed cookies. Resetting a password changes the password hash but does not invalidate already issued session cookies, which remain valid until expiry.

**Relevant code:** `app/services/security.py`, `app/services/auth.py`, `main.py` session dependency.

**Resolve when:**

- A reset increments a per-user session version or otherwise revokes all existing sessions.
- Tests prove old cookies fail after reset while the new password can sign in.

### F-09 — Multi-worker rate limits depend on deployment configuration

**Priority:** P2 · **Status:** Configuration requirement

Rate-limit storage defaults to process-local memory. The repository now supports a Redis storage URI, but a deployment that omits it will maintain separate limits in each API worker.

**Relevant code:** `app/config.py`, `main.py`, `.env.example`, `README.md`.

**Resolve when:**

- Deployment configuration sets and health-checks shared Redis storage for rate limits.
- The deployment runbook distinguishes local memory mode from shared production mode.

### F-10 — Domain reputation endpoint can return other users' records (resolved)

**Priority:** P1 · **Status:** Resolved in working tree

The endpoint previously returned globally aggregated domain rows. It now derives scores only from the requesting owner's tracking events and returns no records when the owner id is absent.

**Relevant code:** `app/services/deliverability.py`, `main.py` `/api/deliverability/domain-reputations`.

**Resolve when:**

- A user with no events receives an empty result, never all domains.
- Domain statistics are stored or queried with an owner boundary, or the endpoint is explicitly redesigned as a public/global aggregate without exposing user-specific data.
- Tests cover both an empty user and two users sharing a sender domain.

## UI/UX

### U-01 — Backend outages look like an ordinary signed-out state

**Priority:** P1 · **Status:** Confirmed from app boot flow

`App.jsx` treats every `/auth/me` failure as “no user” and displays the sign-in screen. A backend outage, proxy error, or server error is therefore indistinguishable from a normal logged-out session.

**Relevant code:** `frontend/src/App.jsx`.

**Resolve when:**

- A 401/403 leads to sign-in, while network/5xx failures show a service-unavailable state with retry.
- The user’s entered form values are preserved after a transient failure.

### U-02 — Workspace refresh errors are stored but never shown

**Priority:** P2 · **Status:** Confirmed from source search

The context stores a global `error`, but no page or layout consumes it. A failed top-bar refresh can silently leave stale dashboard data with no explanation.

**Relevant code:** `frontend/src/context/WorkspaceContext.jsx`, `frontend/src/components/layout/AppLayout.jsx`, `frontend/src/components/layout/Topbar.jsx`.

**Resolve when:**

- Errors appear in the affected section or as a persistent, accessible workspace notice.
- Retry is available and does not discard last good data.

### U-03 — Auth screens imply email-based verification/reset when email was not sent

**Priority:** P1 · **Status:** Confirmed from auth response handling

The client ignores `email_sent` on registration and displays generic “continue verification” messaging. On a default install with SMTP disabled and dev tokens disabled, the next step is impossible.

**Relevant code:** `frontend/src/pages/Auth.jsx`, `.env.example`, `main.py` auth routes.

**Resolve when:**

- Success, queued, and failed email delivery states are explicit.
- The screen clearly explains the safe setup step instead of appearing to accept an unusable flow.

### U-04 — Discovery gives an error instead of a next step when a job lacks a contact

**Priority:** P1 · **Status:** Confirmed from page behavior

The “Draft” action displays “Create a contact…” but does not offer a create/link contact action. This leaves users stuck after discovering a role.

**Relevant code:** `frontend/src/pages/Discovery.jsx`, `frontend/src/pages/SemanticMatch.jsx`.

**Resolve when:**

- The user can start the missing contact step in context and return to the selected job without losing filters or discovery results.
- The primary action names the actual next step.

### U-05 — Deliverability can show false zero rates and a false “great” empty state

**Priority:** P1 · **Status:** Confirmed from initial state and tracking coverage

The page renders before its first data request with `loading=false`, briefly showing zero metrics. When no bounce events exist, it says “Great! All emails are being delivered,” even though delivery events are not wired. Open and delivery percentages also display `0%` instead of unavailable when no measurements exist.

**Relevant code:** `frontend/src/pages/Deliverability.jsx`, `app/services/deliverability.py`.

**Resolve when:**

- Initial loading is explicit and empty state is shown only after data loads.
- Unknown metrics are labeled unavailable; no success claim is made without delivery evidence.

### U-06 — Semantic matching empty state points to the wrong setup location

**Priority:** P2 · **Status:** Confirmed from page copy/action

The empty state says to build a resume embedding “in settings,” but the available action is “Rebuild embeddings” on the Semantic Match page. The same action does not explain model download/readiness failures.

**Relevant code:** `frontend/src/pages/SemanticMatch.jsx`.

**Resolve when:**

- Empty-state guidance matches the actual setup and action path.
- The screen distinguishes “no matching jobs” from “profile/model not ready.”

### U-07 — Semantic sidebar reasoning can describe a role outside the current result view

**Priority:** P3 · **Status:** Confirmed from component state

The visible result list is filtered by search and minimum score, but the “Top opportunity” and “Why this role matches” panels use the first item from the unfiltered result set. Users can see a sidebar explanation for a role that is absent from the list.

**Relevant code:** `frontend/src/pages/SemanticMatch.jsx`.

**Resolve when:**

- Sidebar content follows the filtered/sorted selection, or clearly stays independent of the active filters.

### U-08 — Semantic skill chips change when the user searches jobs

**Priority:** P3 · **Status:** Confirmed from memoized logic

The job search query is also used to filter the candidate’s skills in the “Why this role matches” card. Searching for a company or title can therefore remove the skill evidence unrelated to that query.

**Relevant code:** `frontend/src/pages/SemanticMatch.jsx`.

**Resolve when:**

- Search only filters jobs; skill evidence is derived from the selected role and profile.

### U-09 — Responsive and assistive-technology behavior still needs a device pass

**Priority:** P3 · **Status:** Not verified

The CSS includes responsive breakpoints and reduced-motion support, but live visual QA was not completed. Keyboard flows, focus order, screen-reader announcements, narrow mobile tables/modals, and dark-theme contrast have not been verified in a browser.

**Resolve when:**

- Check authentication, discovery, contact creation, draft approval, campaign controls, and settings at desktop, tablet, and narrow phone widths.
- Verify keyboard-only navigation, focus return from dialogs, error announcements, and contrast in both themes.

## Release verification tasks

- **V-01 · P1:** Run the backend pytest suite in a working supported Python environment. The current virtual environment interpreter is unavailable, so this backlog is based on source inspection plus frontend build/source compilation.
- **V-02 · P1:** Exercise the complete journey with a test database: register/verify, onboarding, discover job, attach contact, draft, approve, send in dry-run/live sandbox, receive a reply, and follow up.
- **V-03 · P2:** Verify Gmail, SMTP, Stripe webhook/refund, AI provider, Celery/Redis, and database migration behavior with deployment-like services.
- **V-04 · P2:** Run browser visual and responsive QA. Live browser inspection was blocked in the prior audit.

