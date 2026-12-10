## What it does

`decomp-match` takes one decomp ticket and writes the source for its function, so that the contract's compiler, with the contract's flags, emits the original function's bytes exactly. It is the **writer**: it reads the original's disassembly, writes the function into its unit's source file, and loops on the project tool's build-and-diff until the bytes match or the attempt budget for the ticket's size tier runs out. When only small differences are left, it stops sending single changes and writes one **template**: the function with choice points, each listing alternative spellings, which the tool tries all at once.

The disassembly decides the source, not what the function appears to do. A readable function with the same behaviour is a failed attempt, and every type, field, callee and calling convention it uses has to come from the shared headers, the symbol map, or an instruction in the original. When one is missing or contradicts the evidence, it stops and reports a `gap` instead of declaring a local stand-in, because a local copy would hide the gap from every other function that needs the same declaration.

## When to reach for it

Type `/decomp-match`, or the agent reaches for it automatically when a task fits: solving a decomp ticket, or matching, decompiling or reconstructing one function.

Reach for it when you have one ticket and want one function matched. In practice you rarely type it: [decomp-run](./decomp-run.md) starts a fresh writer subagent per ticket, each running this skill in its own worktree.

| Your situation | Where to go |
| --- | --- |
| One ticket, one function to match | `decomp-match` |
| Work the whole queue of ready tickets, with verification and audits | [decomp-run](./decomp-run.md) |
| Tickets blocked on a wrong or missing shared declaration | [decomp-reference](./decomp-reference.md) |
| The compiler or flags themselves are in doubt | [decomp-identify](./decomp-identify.md), through [decomp-setup](./decomp-setup.md) |

## Prerequisites

A decomp project built by [decomp-setup](./decomp-setup.md) and filled by [decomp-start](./decomp-start.md): the contract (`DECOMP.md`), the project tool (`tools/decomp.py`), tickets, and a provisioned toolchain on this machine. The skill writes into exactly one file, the ticket's unit source under `src/`, and commits it to the ticket's `w/<ticket id>` branch.

## The dossier: what the tool knows before the writer writes

Before it writes anything, the writer reads the ticket's **dossier**, one record from `dossier <id>`. It lists every call, jump and data reference of the function with its name from the symbol map, or `null` where the map has none, and the text of the strings it reads. It also holds the closest solved functions, the last check, whether template search is open, and the latest note. The writer starts there and still reads the disassembly, so the record replaces the hand listing of references, not the reading.

A reference the symbol map cannot name is a gap, because the diff cannot prove the call reaches its target. `dossier <id> --gaps` prints only those, which is the list a repair starts from. Types, fields, and calling conventions stay with the writer and [decomp-reference](./decomp-reference.md): the tool cannot derive them. Without a reference adapter the references and strings read `"unavailable"`, and the writer lists them from the disassembly as it did before.

Where the project has a reference adapter, the tool compares functions with their address operands masked, so a function that differs only in what it calls and reads counts as the same code. Without the adapter it compares the raw bytes.

A **twin** is listed first and marked `twin`: the same size and code apart from those addresses (without the adapter, the same bytes). The writer starts from a twin's source and checks each name against its own disassembly. The other functions are guidance only, and the same ranking decides which spellings a template round tries first.

## The loop: first difference, one change

Each pass runs `python tools/decomp.py check <id> --category <c>`, naming its reading of the first difference, and reads one result:

| Result | What it means | What the writer does |
| --- | --- | --- |
| Exit 6, `ENVIRONMENT:` | The machine differs from the contract, this edition holds the function differently, or the unit's compiler is not provisioned | Stops: no source change fixes the machine |
| `build-fail` | The source does not compile | Fixes its own source, or stops with a `gap` if a shared declaration is at fault |
| `guardrail` | The scan quoted a line that breaks a rule | Rewrites it in plain form; an attribute the original needed is a `gap` for the contract |
| `differ` | Bytes differ | Finds the **first differing instruction**, ranks two or three hypotheses, makes one change, or a template round when the result says search is open |
| `differ` with `flag_claim` | The source matches every byte under one of the contract's alternate flag sets, and not under the contract's flags | Stops, commits, and reports `local: differ`, category `optimization`, with the alternate's name |
| `bytes-match` | Every byte matches locally | Commits and reports |

A `check` run again with nothing changed that decides the result (source, included headers, symbol map, compiler, contract, adapters, machine) builds nothing. It prints the earlier result marked `unchanged: true`, a `guardrail` or `build-fail` with its stored message, and tells the writer to make a change or stop. A different `--category` on the repeat is not recorded, and the output says so: a category stays with the attempt that produced the difference. The repeat is no attempt: it adds nothing to the check trail, so it cannot open template search, spend the ticket's attempt budget, or count toward escalation. `--force` builds anyway.

Each result also lists the unit's **debt**: shortcuts the project accepts but counts, such as a `fakematch:` steering line, a field reached by pointer arithmetic, or a name matching the contract's placeholder patterns. Debt never blocks a match. The writer removes it where the evidence allows, while it still holds the function, and reports a field the shared headers lack as a reference gap.

The leading idea is **one change per iteration against the first difference**. Later differences are often echoes of the first, so chasing them wastes attempts. A change that does not lower `differ_bytes` is reverted unless it moves the first difference later. [MISMATCH.md](../../skills/engineering/decomp-match/MISMATCH.md) maps what the first difference looks like to its category and the source levers that move it.

## The flag claim: when the flags are wrong, not the source

A project's flags are often inferred, and parts of a binary are commonly built with other flags than the rest. A writer whose source is right in a unit whose flags are wrong can never match, and without a test it would spend its whole budget steering code toward the wrong flags.

Where the contract lists **alternates** (the other flag sets the evidence left plausible), `check` runs that test. On a `differ` it builds the same source once under each alternate when one of these holds:

| Trigger | Why |
| --- | --- |
| The writer passed `--category optimization` | It read a difference no source change reaches, such as an exception or unwind frame on one side only |
| The last three attempts show no fall in `differ_bytes` | The writer is stuck |
| The writer passed `--alternates` | It asked outright |

When an alternate's build equals the original in every byte, the result carries `flag_claim` with that alternate's name. That is a **flag claim**: evidence that the unit's flags are wrong. It is never a match. The result stays `differ`, with the byte count of the contract's build, and the tool keeps the source that proves the claim, with its hash, in `.decomp/claim/<ticket id>/` on this machine. The writer stops, commits its source, and reports the alternate. It never picks a flag itself: flags still change only through [decomp-setup](./decomp-setup.md).

A first differing check with no category tries no alternate, and neither does a check that matches, fails to build, or is refused. Each alternate costs one build and one comparison, once per source: an unchanged check replays the claim and builds nothing, and a change to the contract's alternates builds again. A claim keeps template search closed, and a template round never builds under an alternate. With no alternates in the contract, `check` behaves as it did before.

## The template step

The tool decides when it opens, from the category the writer reported and the ticket's attempts so far. It stays closed for TINY tickets and for categories that need a stop or a report, and opens for register allocation, statement order, expression shape, or three attempts without progress.

| Single change | Template round |
| --- | --- |
| One hypothesis per attempt | The ranked hypotheses as choice points, each with a label, a kind, and a likelihood |
| The writer reads one diff | The tool compiles the candidates and returns the closest, one diff window, and counts |
| One attempt | Still one attempt |

A search result is never a match claim. The winner is copied into the unit and still goes through `check`, the coordinator's `verify`, and the audit. A round that makes no progress ends the ticket's search: the writer reports it as stuck. Running an unchanged template again is not a round: the tool marks its summary `repeat`, counts no attempt, and gives no advice to stop on it. A file with no choice point is refused as a template, since a plain compile is `check`'s job.

When two places must change together (a loop header and the expression that depends on it), the writer writes them as one choice: a paired `PERM_VAR`, whose second place follows the pick of the first and adds no candidates. The writer marks a construct written only to steer the compiler with a `steer` tag, so the tool prefers a natural match, and keeps a `fakematch:` comment on any steering line the winner needs. After a round it reads the summary's effects, inert points, pairs, project history line, and any advice to stop, and edits the template by label.

An inert point is a choice point no alternative of which changed the compiled object. The tool freezes it after trying it at the baseline, then tries it again against each new object a candidate gives, so a choice point that sits in code the baseline does not reach is not hidden. Each entry reads `<label>: <n> of <m> objects`. When `n` equals `m`, the freeze held against every object the round found, and the choice point is safe to leave out of the next round. When `n` is below `m`, the round ended before every retry was built, and the choice point is worth another round.

Between rounds the tool keeps searching the last template in the background, while the writer reads the summary and writes the next one. The next round reports what that found, and when it found a match, returns it in place of searching the new template. The report says how that search ended: `stopped` when the next round cut it short while it was working, `error` when it died, `killed` when it outlived its time. A round's counts also say how many seconds of the call went to collecting it.

## Common questions

**It reported `bytes-match`, but the ticket is not matched.**

That is by design. `check` records nothing; the writer's local result does not count. The coordinator rebuilds the branch in a clean worktree with `verify`, then an auditor reads the diff against the guardrails, and only a passed audit records the match. If `verify` disagrees with a writer's local match twice in a project, the writer's environment and the clean build differ, and [decomp-run](./decomp-run.md) tells you so.

**Why did it stop with a gap instead of declaring the struct itself?**

A local declaration would compile, and might even match, but it would leave every other function that touches the same struct compiling against the wrong one. The auditor fails a unit file that defines a type a shared header should own. The ticket moves to `blocked-reference`, and [decomp-reference](./decomp-reference.md) fixes the shared declaration once for every ticket that needs it.

**It reported a flag claim. Is the function matched?**

No. A function that matches only under an alternate is never counted as matched: every match is built with the flags the contract records. The claim tells you the unit's flags are suspect. Changing them is your decision, through [decomp-setup](./decomp-setup.md), which measures the change against every existing match before it lands.

**It stopped on exit 6. What should it have done?**

Nothing in the source. Exit 6 always means the machine, not the code: the target edition, a host prerequisite, or a tool differs from the contract, or this edition holds the function differently from the expected bytes. `doctor` names the difference, and the provisioning step of [decomp-setup](./decomp-setup.md) restores the toolchain. A ticket the local edition holds differently waits for a machine whose edition holds it unchanged.

## It's working if

- A template, when used, comes from the ranked hypotheses, and the next round edits it by label rather than starting over.
- Each attempt's note names one change and what it did to the byte count, and no note repeats an approach an earlier note already tried.
- `differ_bytes` falls across attempts, or the first difference moves later.
- The branch touches one file, the unit source, plus at most an added include.
- A `flag_claim` ends the writer's work on the ticket at once, with the alternate named in its note and no template round after it.
- A missing field or callee address comes back as a `gap` naming an address and instruction, never as a new struct in the unit file.
- The reply is six short lines, not a narrative.

## Where it fits

`decomp-match` is the writer step inside the decomp flow, dispatched per ticket rather than run as a step of its own:

```txt
decomp-setup → decomp-start → decomp-run
```

[decomp-run](./decomp-run.md) claims the ticket, starts the writer, verifies and audits its result, and turns a proven idiom from its report into a line of `PATTERNS.md` for the next writer. [decomp-standards](./decomp-standards.md) holds the guardrails and mismatch categories every attempt is judged against, and [decomp-reference](./decomp-reference.md) takes the gaps it reports. When you are unsure which skill fits, [skill-map](./skill-map.md) routes you.
