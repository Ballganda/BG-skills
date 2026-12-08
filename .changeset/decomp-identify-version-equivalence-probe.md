---
"bg-skills": patch
---

`decomp-identify` tells you when neighbouring toolset versions emit identical code for your target, so you do not hunt for an exact build that changes nothing (ticket #288).

- **Version-equivalence probe.** With two or more versions of the candidate toolset installed, it compiles the snippets and any library source under each and records each equivalence class with the number of functions compared. A class holds only for the sources compared.
- **Toolchain requirements.** They name any member of a class as a sufficient compiler. With one version installed, the probe is listed with the versions it would need.
