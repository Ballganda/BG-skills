---
"bg-skills": minor
---

The decomp tool has a new `port` command. It writes the source of an audited and integrated twin to an open twin's writer branch, with the names that differ replaced from the symbol map, then builds and compares it with no model. A port is an attempt, not a match: a byte match still passes `verify` and the audit. A port that cannot name an address prints the addresses the symbol map lacks and builds nothing. A failed port leaves a note on the ticket and is tried once per ticket and donor source. `port` with no id lists the ready tickets that have a matched twin not yet tried.
