# JobReach AI implementation audit

Updated: 2026-11-27

## Implemented in this pass

- Scoped domain reputation calculations to the authenticated user's tracking events, removed shared cross-user aggregates from the response, and corrected the sent-event count.
- Completed the discovery-to-draft path for unassociated jobs: the user enters a real hiring email, the server validates owner and company boundaries when associating the contact, and the app creates the draft.
- Made semantic match actions invoke keyword matching and refresh the displayed score.
- Changed deliverability and engagement metrics with no recorded signal to display as unavailable; empty bounce states no longer claim all messages were delivered. CSV mapping now preserves available fields.
- Changed workspace refresh to commit each successful resource independently and expose failed sections with a retry banner.

- Refined the visual system around an ink-green navigation rail, warm neutral workspace, clearer type scale, more deliberate card spacing, responsive page gutters, and restrained interaction states. Existing light and dark themes remain available.
- Added route-level frontend code splitting and separate React, motion, and chart chunks. The dashboard does not download the charting library until a chart page is opened.
- Fixed job alert execution and careers-page fallback so asynchronous discovery work is awaited/run correctly.
- Fixed semantic matching ownership filters, missing resume embeddings, missing job fields, detail-card data shape, and semantic score presentation. Heavy embedding dependencies are loaded only when semantic matching is used; unused pgvector and direct NumPy requirements were removed.
- Preserved omitted profile values on partial updates and prevented bounced contacts from re-entering campaign or manual send flows.
- Hardened tracking ownership checks, recipient/draft matching, campaign ownership, sender-domain attribution, and click redirect URL validation. Manual send tracking no longer stores a job ID as a campaign ID.
- Added a database-aware health response and capped deliverability report windows. Deliverability statistics now expose the shape expected by the dashboard and include daily series.
- Disabled development verification/reset token responses and free database unlock by default in app and example configuration. Startup rejects weak placeholder auth secrets and insecure cookies when the configured frontend URL is HTTPS.
- Removed the AI connectivity probe from each draft-generation request. Generation now makes one provider request and falls back to a structured draft if it fails.
- Made rate-limit storage configurable, added Redis-backed example configuration, and bounded manual job discovery, alert runs, and embedding rebuild requests.

## Verification

- Frontend production build passed with Vite 6.4.6: 3,013 modules transformed. The entry chunk is 118.03 kB (37.00 kB gzip); the chart chunk is 484.29 kB (136.62 kB gzip). No chunk-size warning remained.
- Python source compilation passed with Python 3.13 (`compileall`).
- The frontend production build passed again after the follow-up fixes (3,013 modules transformed; 118.67 kB entry chunk, 37.18 kB gzip).
- Pytest was attempted again but could not start: the project virtual environment references an unavailable Python 3.12 executable, and the installed Python 3.13 runtime does not have pytest installed.
- Pytest could not run. The project virtual environment points to an unavailable Microsoft Store Python 3.12 executable. The installed Python 3.13 runtime cannot load the environment's CPython 3.12 `pydantic-core` extension.
- Vite required `--configLoader runner` because the default esbuild config loader was denied access to a parent directory by the workspace sandbox. The runner-mode production build completed successfully.
- Live browser visual QA could not run because the computer-use review denied access to the existing Chrome window.

## Remaining production checks

- Run the backend test suite in a working Python 3.12 environment and exercise the API against an isolated test database.
- Verify Gmail OAuth/send, SMTP verification and reset delivery, Stripe checkout/webhooks/refunds, Redis workers, and the configured AI provider with deployment credentials and services.
- Set `RATE_LIMIT_STORAGE_URI` to shared Redis-backed storage before using multiple API workers. The default remains process-local memory for local development.
- Delivery, open, and click metrics need a provider callback or explicit message instrumentation. A successful Gmail send is tracked, but it does not prove delivery; the tracking pixel helper is not automatically inserted into outgoing messages.
- Sessions are stateless and are not revoked on password reset until they expire. Add per-user session versioning or revocation if immediate logout of existing devices is required.
- This remains a local-first starter. A production deployment still needs hosted database/Redis operations, HTTPS, secret management, backups, monitoring, and a deployment-specific security review.
