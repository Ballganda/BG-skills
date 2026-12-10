---
"bg-skills": patch
---

`implement` implementers now run the full suite once, after merging the integration branch tip, and rerun it only when a later merge touches files they changed. They also write scripts to a file instead of a shell heredoc.
