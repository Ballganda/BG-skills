---
"bg-skills": patch
---

`decomp-identify` proves a compiler candidate on whole functions of public library code found in the target (ticket #287).

- **Library-source probe.** For each installed candidate it compiles that library version's unmodified source, compares each function with address operands masked, and records functions compared, functions equal, and which were compared. A library result alone never raises a candidate's confidence for first-party code.
- **Download rule.** The skill still downloads nothing: a probe whose source is absent is listed, and `decomp-setup`'s provisioning step fetches the source the user approves.
- **Evidence marks.** Statements in `IDENTIFY.md` are marked observed, probe, or inferred.
