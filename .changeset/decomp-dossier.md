---
"bg-skills": minor
---

`dossier <id>` prints one JSON record per decomp ticket: its references resolved against the symbol map, the strings they read, its twins and closest solved functions, its last check, whether template search is open, and its notes. `dossier <id> --gaps` lists only the unresolved references. The reference adapter may now add an optional `text` field to a reference whose target is a string; an adapter without it behaves as before.
