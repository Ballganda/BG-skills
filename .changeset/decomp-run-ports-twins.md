---
"bg-skills": minor
---

`decomp-run` now ports open twins before it dispatches writers. For each ready ticket with a matched twin it claims the ticket, runs the tool's `port`, and sends a byte match through `verify` with the model recorded as `twin-port`, then the audit and integration, as for a writer. A port that differs sends the ticket to a writer with its note, and a gap releases it to `blocked-reference`. A group of twins then costs one writer.
