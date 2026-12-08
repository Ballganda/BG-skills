---
"bg-skills": minor
---

`decomp.py` now separates debt (accepted shortcuts) from refusals. `check` lists the unit's `steering` and `pointer-arithmetic` debt, `verify` counts it per kind in the attempt record, and neither changes a result. Where the contract's fakematch rule is `forbidden`, the scan now refuses a `fakematch:` comment. `decomp-match` tells writers to remove debt where the evidence allows.
