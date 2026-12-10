---
"bg-skills": minor
---

`decomp-run` now runs `dossier <id> --gaps` for each picked ticket before it starts a writer. A ticket whose function refers to an address the symbol map cannot name is released to `blocked-reference` with the gap lines as its note, through the new `release --to blocked-reference --gap-list`, and no writer starts for it. `report` counts those tickets on a new `gaps:` line, and `decomp-reference` accepts the gap lines as evidence of which addresses to name. A project with no reference adapter dispatches as before.
