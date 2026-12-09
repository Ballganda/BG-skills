---
"bg-skills": minor
---

`decomp.py` now refuses a unit that defines its own copy of a struct, class, union, enum, or typedef that a shared header defines (guardrail 5), so a writer hears of it at its next `check`. `revalidate` reports a refusal rule tripped by an already matched function as `legacy` debt, never as a regression, while its bytes still match.
