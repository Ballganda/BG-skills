---
"bg-skills": minor
---

A decomp contract can list what your own decompiler and tools leave behind, as three optional lists of regexes with a reason each. `leftover_patterns` refuses a matching identifier, `comment_ban_patterns` refuses a matching comment, and `placeholder_patterns` counts a matching name as `placeholder-name` debt. The tool has no default entries: `/decomp-setup` proposes them from the tools you name, and its upgrade offers them to an existing project. A list left out switches its rule off, and a function matched before a list was added is `legacy` debt, never a regression.
