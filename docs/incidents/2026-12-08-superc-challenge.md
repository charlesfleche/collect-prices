# 2026-12-08: Cloudflare challenge on www.superc.ca

Author: good-citizen agent. Sources: the database on srv1, read with `collect-prices-run query`, and the saved raw page. No request went to any store during this investigation.

## Summary

At 2026-12-08T12:14:23Z, the timer collect (run 111) sent `GET /allees/.../beurre-sale/p/059749894784` to www.superc.ca. The answer was 403 with `cf-mitigated: challenge`. It was a Cloudflare managed challenge ("Just a moment...", `cType: 'managed'`, ray `a66bb0826bb7e09b-YUL`). The breaker opened for `superc_atwater` and the whole `metro` group (incident 1). The collect exited with status 3. The breaker worked as section 9 says.

The likely cause is the volume and shape of our own traffic in the 8 hours before. The `metro` group sent 55 requests between 04:08Z and 07:07Z. Most of them came from manual `match search` and `match accept` commands, at about one per minute. The calendar-day budget did not see this burst, because local midnight (05:00Z) split it in two. Each manual command is a new run, so the per-run budget and the failure streak did not see it either.

## Timeline (UTC, group `metro`)

| Time | Command | Requests | Notes |
|---|---|---|---|
| 04:08 to 04:50 | 4 × `match search` (runs 3, 6, 9, 12) | 20 searches on www.metro.ca | The same 5 queries 4 times. Each page is about 720 KB. Local time: Dec 7, 23:08 to 23:50. |
| 04:53 to 04:57 | 5 × `match accept` | 5 product pages, www.metro.ca | One `GET` per accepted match. |
| 05:06 to 05:10 | 5 × `match accept` | 4 www.superc.ca, 1 www.metro.ca | Local Dec 8 starts at 05:00Z. |
| 06:06 to 06:12 | `match search` (run 50) | 7 searches on www.metro.ca | "lait 2 %" twice. |
| 06:32 to 06:48 | 15 × `match accept` | 15 product pages, both hosts in turn | About one per minute. |
| 06:43, 06:44 | `match accept` (runs 95, 97) | 2 timeouts | 10 s connect timeouts, Super C then Metro, one after the other. |
| 07:06, 07:07 | timer `collect` (run 110) | 2 product pages | 200. |
| 12:13 | timer `collect` (run 111) | 1 product page, www.metro.ca | 200. |
| 12:14 | same run | 1 product page, www.superc.ca | 403 managed challenge. Breaker opens. |

Totals for 2026-12-08 from 05:00Z: `metro` 32, `loblaw` 31, `sobeys` 26, `avril` 23. Including the hour before local midnight, `metro` sent 55 requests in 3 hours. Every request was at least 45 s after the one before it in the group. No store `POST` was sent: the session already had the right store. After the trip, runs 112 and 113 sent nothing to the group.

## What likely triggered it

- Volume in a short window. 55 requests in 3 hours, 25 of them in one hour, from one IP address. The rules allow 40 per calendar day. A burst across local midnight passes both days.
- Heavy and repeated search pages. 27 search pages of about 720 KB each, and 21 of them repeated a search already made that day. A person does not search "bananes" four times in 40 minutes.
- Many separate commands. 30 manual commands in 3 hours, each a new run. The per-run limit of 15 and the failure streak of 3 count per run, so they never applied.
- The two timeouts. Two connect timeouts in a row at 06:43Z and 06:44Z, on both hosts, are a likely early sign: Cloudflare can hold the connections of a client whose score drops. We read them as network noise and went on with 5 more requests.
- Super C only. www.metro.ca answered 200 one minute before. A fingerprint problem (the `chrome152` profile, the Linux identity) blocks both hosts. It also did not block the smoke test from pi1. So the profile is not the likely cause. Super C probably has a stricter Cloudflare rule. Each of our Super C requests is a direct link to a product page with no referrer, which is the least human pattern.
- Cookies. The jar is from 2026-12-07. It holds the site's session cookies and an expired `__cf_bm`. Nothing in it looks wrong. A new `__cf_bm` came with the 403.

## Was the breaker right

Yes. It tripped on the first 403 and sent nothing more to either host. It recorded the incident with the headers and the raw page. The collect exited 3, so the alert fired. The manual commands after the trip did not reach the group.

## How to resume

- Do nothing to the `metro` group this ISO week (2026-W50). No `source reset`, no manual command for the group.
- Keep the cookie jar and the `chrome152` profile. A new jar or a new profile after a block is a new identity to evade the block (section 7).
- On Monday 2026-12-14 (W51), the breaker closes by itself for one try (9.3). From then, the `metro` group runs only the timer collect, with the new limits below. No matching for `metro` in W51.
- If it trips again in W51, the group stays disabled until a person reads both incidents. Then the owner decides about Metro and Super C in the project.

## Rule changes (docs/politeness.md)

- Each group has a cap of 10 requests per rolling hour, across all commands. The daily budget also counts the last 24 hours, not only the calendar day.
- Timeouts and the failure streak count per group across commands. Two timeouts in a row in a group stop the group for 6 hours.
- A search is not repeated in the same ISO week. For a candidate from a search less than 7 days old, `match accept` does not fetch the page again.
- The `metro` group has a smaller discovery budget: 5 searches per day and 25 per ISO week. After 20 requests of the group in the last 24 hours, it does not search.
- The incident log of section 12.1 now also lists blocks.
