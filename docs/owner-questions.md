# Owner questions and decisions

## Decisions taken while the owner was away

### 2026-12-07: curl_cffi allowed as a backend

- Who: the orchestrator, under the owner's policy of 2026-12-06 ("do what is needed"; see `docs/politeness.md` section 0).
- Why: the owner wants the lightest method that works. pi1 is a Raspberry Pi 4 with 1.8 GB of memory, and a browser is heavy on it.
- What: `curl_cffi` with a fixed Chrome impersonation profile is allowed as a backend between httpx and Playwright.
- Conditions (`docs/politeness.md` sections 3.4 and 7):
  - The User-Agent and the client hints match the impersonated Chrome version exactly. The TLS fingerprint and the User-Agent must never disagree.
  - One fixed profile per company (site group). No rotation.
  - All other rules apply: budgets, delays, breaker. A challenge means stop for the week.
- The browser backend keeps Playwright's pinned Chromium, not the Debian package (`docs/politeness.md` section 14.1).
