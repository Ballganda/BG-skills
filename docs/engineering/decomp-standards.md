## What it does

`decomp-standards` holds the rules every decomp skill loads before it touches a function: the acceptance criterion, the guardrails, the size tiers, the mismatch categories, and the layout of a decomp project's files, records and tool commands. [decomp-match](./decomp-match.md), [decomp-reference](./decomp-reference.md) and [decomp-run](./decomp-run.md) each call it first, and the auditor in a run is handed its guardrails and nothing else.

A function counts as **matched** only when the project tool has recorded it: a clean build, an exact byte comparison against the original, and a passed audit. Matching behaviour, a matching algorithm, a clean build or a near match counts for nothing, and no project's contract loosens the guardrails. Like [codebase-design](./codebase-design.md), it is a reference, not a process: it runs no loop and writes nothing, and invoked on its own it gives you the rules and stops.

## When to reach for it

Type `/decomp-standards`, or the agent reaches for it automatically when a task fits: reconstructing, verifying, auditing or repairing a decomp function, or when another decomp skill needs the rules.

Reach for it yourself when you want to know what a decomp project will and will not accept, what a status or record means, or which command does what. To actually work tickets, use [decomp-run](./decomp-run.md); to set up or change a project, use [decomp-setup](./decomp-setup.md).

## What it holds

The leading word is **byte-for-byte**: the original binary is the authority, the contract (`DECOMP.md`) is the constraint, and the byte comparison is the test.

| Part | What it settles |
| --- | --- |
| The goal | Source that the contract's compiler and flags turn into the original's bytes, for every in-scope function |
| [Guardrails](../../skills/engineering/decomp-standards/GUARDRAILS.md) | Ten rules no contract loosens (the last two take their name lists from the contract), plus the auditor's checklist |
| Size tiers | TINY (25 B or less), SMALL (to 256 B), MEDIUM (to 511 B), LARGE (512 B or more); the contract maps each to a model and an attempt budget |
| Mismatch categories | One tag per failed attempt, for the category that best explains the first differing instruction |
| Commits | Every commit a decomp skill makes ends with the harness's attribution lines. This covers the coordinator's ledger commits, writers' source commits, and `decomp-reference`'s repair commits. |
| [Layout](../../skills/engineering/decomp-standards/LAYOUT.md) | Every project file and who writes it, ticket statuses, ledger records, tool commands, the template-search grammar and gate, the change flow, and the default relocation policy |

The guardrails, in short:

- A writer changes one file, its ticket's source.
- No assembly in any form, even where the original used it; such a function is `asm-origin` and out of scope.
- Only the contract's compiler and flags, with pragmas and attributes held to the contract's allowlists, and no spelling that hides a directive from a reader.
- Bytes come straight from the compiler, with no post-processing.
- Every declaration comes from the shared headers or from evidence in the binary. The tool refuses a unit that defines its own copy of a type a shared header defines.
- Only the project tool records a match.
- Any construct written only to steer the compiler is declared with a `fakematch:` comment, within the contract's rule.
- Scope, compiler and flags change only through `/decomp-setup`, recorded in an ADR.
- No identifier matching the contract's leftover patterns: a name a decompiler or other tool invented.
- No comment matching the contract's comment-ban patterns: tool, model and decompiler names.

Breaking a rule is a **refusal** and fails the attempt. An accepted shortcut is **debt**: a declared steering line, a field reached by pointer arithmetic, or a name matching the contract's placeholder patterns, such as one made from an address. The tool lists it in `check` and counts it in the attempt record, and it never changes a result.

A rule switched on after a function matched cannot undo the match. `revalidate` reports what that function trips as `legacy` debt while its bytes still match, and `check` and `verify` still refuse it.

## Twins

**Twins** are functions that are the same code apart from the addresses they call and read, such as accessors, thunks and instantiations of one template. The `twins` command lists them in groups, largest first, with how many of each group are matched, or the one group of a ticket you name. The group sizes show how much of a target repeats before any model is spent on it.

A group is exact: same size, same bytes once the address operands are masked, and the same kinds of reference in the same places. The masking comes from the project's optional reference adapter. Without that adapter, only byte-identical functions of equal size are twins. The command changes no project file; its index stays on your machine.

The `port` command settles an open twin from a matched one with no model. It takes the source of a twin that is already audited and integrated, replaces the names that differ (read from the symbol map, as whole identifiers), writes the result under the open ticket's marker on its writer branch, and builds and compares it. A port is an attempt, not a match: a byte match still passes `verify` and the audit like a writer's work, and the guardrails apply to it unchanged.

A port that cannot name an address prints the addresses the symbol map lacks and builds nothing, so the gap goes to repair. A port that does not match costs one compile: it leaves a note on the ticket naming the twin, the result and the bytes differing, and the ticket stays open for a writer. Each pair of ticket and donor source is tried once.

## Dossier

The `dossier` command prints one record for one ticket, so a writer does not rebuild by hand what the tool already knows. It lists every call, jump and data reference in instruction order with its name from the symbol map, the strings the function reads, its twins and closest solved functions, the last check, whether template search is open, and the latest note. `--gaps` prints only the references the symbol map cannot name, which are the addresses to repair.

References and strings come from the optional reference adapter; without it they read `unavailable` and the rest of the record is printed. The record holds no decompiler pseudocode, and types, fields and calling conventions are still the writer's to recover. The command builds nothing and changes no project file.

## Template search

A **template** is a unit's source with choice points, each listing alternative spellings of the text at that place. The layout documents its grammar: the macros (`PERM_GENERAL`, `PERM_VAR`, `PERM_ONCE`, `PERM_INT`, `PERM_LINESWAP`, `PERM_IGNORE`), a paired form of `PERM_VAR` that makes two places vary under one choice, a label and kind per choice point, a likelihood per alternative, and the limits the tool enforces. Searches on one machine share a pool of compile slots, sample a template too large for one block from the alternatives' likelihoods, and learn across rounds (mutation and crossover of the best earlier candidates, project history, advice to stop). A **gate**, computed from the ticket's size tier and its check trail, decides when a writer may start one.

A search result is never a match claim: a winner still passes `check`, `verify`, and the audit. A template round counts as one attempt against the tier's budget, unless every candidate came from the result cache: such a round is marked `repeat` and counts as none. A file with no choice point is refused as a template.

## Common questions

**Why are trigraphs, line continuations and `%:` refused, even where they do no harm?**

Because each of them can spell a directive the allowlist never sees. A check that read only literal `#pragma` lines let `??=pragma`, a directive assembled across a backslash line break, `%:pragma`, and the `__pragma` and `_Pragma` operators all reach the compiler, so a writer could change code generation and still be recorded as a clean match. No legitimate reconstruction needs any of these forms, so they are refused outright rather than interpreted; refusing is the only version that cannot be outsmarted.

**Why is a relocated operand compared at all? Masking every relocation would be simpler.**

Masking every relocated operand records a match for a function that calls the wrong callee. The default relocation policy leaves an operand out of the comparison only when its symbol resolves, through the symbol map or another matched function in the same object, to the address the original refers to. An unresolved symbol or a wrong target makes the result `differ`, and the report names the symbol and both addresses.

**Can I change the compiler flags once matching has started?**

Yes, through `/decomp-setup`, and the change is measured before it lands. The change goes on a candidate branch (`c/<slug>`), `revalidate --candidate` rebuilds every match against it and records nothing, and you see the result before the frozen tag moves. Regressions inform your go-ahead and do not block it, since a corrected flag can break matches on purpose.

## It's working if

- The decomp skills' reports use the same category names, statuses and tier names, and nothing else.
- No reply claims a match the tool did not print, and every claim cites an attempt id.
- An audit verdict comes back as one line, `pass` or `fail: rule <n>: <quoted line>`.
- Invoking it alone answers the question and starts no work.

## Where it fits

`decomp-standards` is the shared rules layer under the decomp flow (`decomp-setup → decomp-start → decomp-run`), not a step in it. Its closest neighbours are [decomp-match](./decomp-match.md), whose every attempt is judged by these rules, and [decomp-run](./decomp-run.md), which hands the auditor its guardrails and relays the states its layout defines. When you are unsure which skill fits, [skill-map](./skill-map.md) routes you.
