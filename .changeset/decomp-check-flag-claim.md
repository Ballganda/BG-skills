---
"bg-skills": minor
---

`decomp.py check` tells a writer whether its source or the contract's flags are wrong. On a `differ` that looks like flags (the `optimization` category, three attempts with no fall in the bytes differing, or the new `--alternates` option) it builds the same source once under each of the contract's alternates. When one equals the original in every byte it prints `flag_claim` with that alternate's name and keeps the source and its hash in `.decomp/claim/<ticket id>/`. A flag claim is never a match: the result stays `differ`, template search stays closed, and `/decomp-match` tells the writer to stop, commit, and report the alternate. An unchanged check replays the claim, and a change to the alternates builds again. The mismatch guide's `optimization` row gains the frame rule, and the guardrails name the flag claim as the one way a writer raises flags. A contract with no alternates behaves as before.
