# Dial attempts that never connected

These attempts produced no conversation, so there is no recording or transcript, only the
dial log (`events.jsonl`, `meta.json`). They are kept for the record and so that call numbers
stay unique; `run.py` numbers new calls after these too.

| attempt | scenario | UTC (2026-10-19) | SIP result | cause |
|---|---|---|---|---|
| 01 | office_hours | 09:34:48 | 404 Domain unavailable | setup: the trunk dialed a SIP Credential, which SignalWire only accepts from a registered device. Fixed by dialing a password-protected SIP Address (ITERATIONS.md) |
| 02 | office_hours | 09:36:55 | 404 Domain unavailable | same, before the fix |
| 24 | stress_spanish | 11:23:08 | 480 Temporarily Unavailable | rejected about 2 s after dialing, before any phone-network leg was created, after 21 answered calls that day |
| 25 | schedule_relative_date (re-run) | 11:24:50 | 480 Temporarily Unavailable | same |
| 26 | stress_change_mind (re-run) | 11:26:32 | 480 Temporarily Unavailable | same |
| 27 | refill_never_prescribed (re-run) | 11:28:15 | 480 Temporarily Unavailable | same |
| 28 | refill_wrong_pharmacy (re-run) | 11:29:56 | 480 Temporarily Unavailable | same |

Every connected call is in `calls/03_*` to `calls/23_*` and `calls/29_*` to `calls/33_*`. The five scenarios refused here were all re-run successfully as calls 29–33 the same afternoon.
