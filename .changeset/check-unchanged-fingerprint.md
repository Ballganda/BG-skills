---
"bg-skills": patch
---

`decomp.py check` builds nothing when nothing that decides its result has changed since the ticket's last check on this machine. It prints the earlier result marked `unchanged: true` and adds no record to the check trail. `check --force` builds anyway.
