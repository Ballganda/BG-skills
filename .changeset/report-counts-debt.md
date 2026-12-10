---
"bg-skills": minor
---

`decomp.py report` now counts debt. It prints a `debt:` line with the matched functions that carry each kind (`steering`, `pointer-arithmetic`, `placeholder-name`, `legacy`) and writes a generated `DEBT.md` listing the tickets per kind. Debt is read from the integration branch's source at report time, so paid debt leaves the count on its own, and the percentage matched is unchanged.
