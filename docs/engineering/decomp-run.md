## What it does

`decomp-run` works decomp tickets until each function's source compiles to the original bytes, byte for byte, and is recorded as matched. The agent you talk to is the coordinator. It picks ready tickets, ports solved source to the twins of matched functions, hands each other ticket to a writer subagent, judges the result, and records what each match teaches.

The coordinator never writes reconstruction source, and no agent grades its own work. Three roles stay separate. **Writers** ([decomp-match](./decomp-match.md)) write source in their own worktrees. **The tool** (`tools/decomp.py`) builds, compares, and records, and is the only judge of bytes. **Auditors** read the diff of a writer, or of a port, against the guardrails, with the contract's leftover and comment-ban lists where it has them, and nothing else. A writer's own "it matched" counts for nothing until the tool's clean build and the auditor both agree.

## When to reach for it

You invoke this by typing `/decomp-run`, and the agent won't reach for it on its own. Run it from the decomp project root on the integration branch, in a new chat each time. Give it a ticket count, or nothing to run until no ticket is ready.

| Situation | Reach for |
| --- | --- |
| Tickets exist, and you want matches | `/decomp-run` |
| No tickets yet | [decomp-start](./decomp-start.md); `decomp-run` stops and says so |
| The report warns the compiler or flags are suspect, or the toolchain needs restoring | [decomp-setup](./decomp-setup.md) |
| One function you want to work by hand, outside a run | [decomp-match](./decomp-match.md) on its ticket |

## Prerequisites

- **A started project**: the `decomp-start` tag. Without it, the skill stops and tells you to run `/decomp-start`.
- **A project tool the skills still match.** Before `doctor`, the run compares the project's `tools/decomp.py` with `decomp-setup`'s copy, and stops in one of two cases:
  - The two differ: the run tells you to run `/decomp-setup`, which upgrades the project.
  - `decomp-setup` is not installed beside `decomp-run`: the run says so and stops.

  The run never skips a step because a note about the machine says to: the tool's result decides.
- **A machine that passes `doctor`.** Each pass of the loop checks it first. On exit 6 the run stops: the target, a host prerequisite, or a tool no longer equals the contract.
- **A harness that runs subagents**, each started with a fresh context window. Writers, auditors, and the repair agent are all subagents.

## The loop

Each pass checks the tool is current and the machine healthy, then does repairs first, then ports open twins, then fills free writer slots:

1. **Repair.** A ticket blocked on a missing or wrong shared declaration (a `reference-gap`) goes to one [decomp-reference](./decomp-reference.md) subagent at a time. A repair unblocks many tickets at once, so it goes ahead of new writers. The coordinator revalidates every existing match on the repair's branch itself, and any regression discards the repair.
2. **Port.** A twin is a function that is the same code as another apart from its addresses. For each open ticket with a matched twin, the coordinator runs the tool's `port`, which copies the twin's source, renames what differs, builds it and compares the bytes. No model writes anything, and no subagent is started for a port. One claim per unit holds here too.
   - A byte match goes through `verify` (with the model recorded as `twin-port`), the audit and integration, as a writer's does, so it counts on the same evidence.
   - A port that differs leaves a note, and the ticket goes to a writer.
   - A port that cannot name an address is a gap: the ticket is blocked for a repair, with the note.
3. **Dispatch.** Before a writer starts, the coordinator asks the tool for the picked ticket's gap list: the addresses its function refers to that the symbol map cannot name. Such a function can never be proven to match, so the ticket is blocked for a repair with the list as its note, no writer starts, and the slot goes to another ticket. A target with no reference adapter has no gap list, and dispatch goes on as before. Writers take the smaller size tiers first. Within a tier, the ticket with the most open twins (functions that are the same code apart from their addresses) goes first, so an early match unlocks the most ports, then the smaller function. A ticket with a matched twin that `port` has not tried is held back from writers, since a port may settle it with no model, and it is offered once that port has failed. Each ticket's writer runs on the contract's model for its size tier. A ticket that makes no progress in differing bytes over the contract's attempt budget moves up to the next tier's model. A reference gap never escalates: it is a repair, not a harder problem.
4. **Judge.** The tool's `verify` decides the bytes. When the writer's last attempt was a template round, the coordinator passes `--template-round`, so the attempt's evidence records the round's best candidate. A template round counts as one attempt, so it feeds escalation like any other. A byte match goes to an auditor, which sees only the diff, the guardrails and the contract's leftover and comment-ban lists where it has them, and only an audit pass merges.
   - A writer may report a **flag claim**: its source equals the original in every byte under one of the contract's alternate flag sets, and not under the contract's own. The coordinator has `verify` rebuild the branch in a clean tree under both. When the clean tree agrees, the tool records the claim and parks the ticket as `blocked-contract`, with the writer's branch kept as the proof.
   - A parked ticket is never a match. It is not escalated to a costlier model, and no further writer is started for it, because no source change fixes wrong flags. Its unit's other tickets stay workable.
   - When the clean tree disagrees with the writer, nothing is recorded as a claim and the attempt is an ordinary difference.
5. **Revalidate and link.** Every few integrations, the whole project is rebuilt to catch a match that a later change broke. When enough units have fully matched, the run links the whole binary from source plus raw blocks and reports the result. After each batch of integrations, the run runs `sync` whenever the contract enables GitHub, whatever a note says about `gh`. On a `sync` exit 6 it carries on, and the Finish report repeats the line `sync` printed.

Failed attempts stay in the ticket notes, so the next writer never repeats an approach without new evidence.

## Proven lessons

This is the automatic retro. When an audited match teaches an idiom the project's `PATTERNS.md` doesn't hold yet, the coordinator appends one short line: the instruction pattern, the source idiom that produces it, and the ticket that proved it. Writers read that file before every attempt, so it carries only proven patterns and every word stays short. Failures never go in it. Recurring ones surface in `OPEN.md` through the report, where they also steer escalation.

## Common questions

**These skills used to be in `in-progress/`. Where are they now?**

`engineering/`. The decomp skills graduated out of the beta bucket and now ship in the plugin with the rest of the promoted set.

**How do I know whether the project is done?**

Read the `state:` line the run relays from the tool's report. The coordinator never decides it.

| State | Means | Next |
| --- | --- | --- |
| `more` | Tickets are still workable | Run `/decomp-run` again; the reply says how many bytes and functions remain |
| `stuck` | Every remaining ticket is blocked on a reference gap, parked on a flag claim, or regressed | Resolve what blocks the named tickets, then run again |
| `finished` | Every in-scope ticket is revalidated | Nothing left to run; the reply states the final link result |

A run limited to a few tickets ends with `more`, never with something that looks like `finished`.

**How much has porting saved?**

Run the tool's `report` and read its `twins:` line. It counts the twin groups, the open functions that already have a matched twin, and the matches made by port, which no model wrote. A port counts only once its match has passed the audit.

**How much of what is matched is a shortcut?**

Run the tool's `report` and read its `debt:` line. It counts the matched functions that carry each kind of debt: `steering`, `pointer-arithmetic`, `placeholder-name` and `legacy`. The generated `DEBT.md` lists the tickets under each kind, so you can pay them down when you choose. The count is read from the integration branch's source each time, so a line you remove disappears from it. Debt never lowers the percentage matched.

**How many writers has the gap check saved?**

Run the tool's `report` and read its `gaps:` line. It counts the tickets that are blocked now because of their gap list. A gap a writer or a port found is not counted, and a ticket leaves the count when it is reopened after repair.

**A ticket is `blocked-contract`. What do I do with it?**

It is parked on a flag claim: the tool proved, in a clean tree, that the writer's source matches the original under one of your contract's alternate flag sets and not under the flags the contract gives the unit. That points at the unit's flags, not at the source, so the run stops spending writers on it. It is not counted as matched. Writers and the coordinator never change flags: you do, through [decomp-setup](./decomp-setup.md). The writer's branch `w/<ticket id>` is kept, and so is the claim's record in the ledger.

Once the contract names the unit's flags, the next `/decomp-run` returns each parked ticket of that unit to the coordinator, who runs the ordinary `verify` and audit on the kept branch, so the work the claim already proved is not redone. A ticket that matches there is a match like any other. One that does not goes back to open and is not counted. A ticket whose claim is for another alternate than the one you accepted, or whose unit's flags did not change, stays `blocked-contract`, and `report` still lists it.

The tool's `report` shows these as one `flag-claim:` line per unit: each alternate with the tickets claiming it, and the count of the unit's functions matched under its own flags. When that count is above zero the line ends with `SUSPECT-BOUNDARY`: a unit is one original source file with one flag set, so the unit's boundary may be wrong, not only its flags, and the unit's revision in [decomp-spec-gen](./decomp-spec-gen.md) comes before the flag change. A `FLAG-CLAIM` line then tells you to run `/decomp-setup`. A project with no open claim prints none of these lines. When the report warns that many small attempts found no match, and the contract lists alternates, the warning names them as the first thing to test.

**A writer said it matched, but the ticket wasn't merged.**

The writer's local result doesn't count. The tool's clean build decides the bytes, then the auditor checks the guardrails, and a ticket merges only after both. Where the writer and `verify` disagree, the note says so. When that happens twice in a project, the run tells you, because the writer's environment and the clean build have drifted apart.

**The final link reports a mismatch. Are my matched tickets wrong?**

Not necessarily, and the link never changes a ticket's status. Per-function matching stays the only judge of tickets. A mismatch is reported with its first differing offset and its owner (a function, a raw block, or the header), and it points at link order or relocation handling. Fix it through a contract change. Where the target can't be linked whole at all, the finish message says so instead of reporting a failure.

**Why start a new chat before every run?**

All run state lives in the ledger and the ticket files. A coordinator that carries the last run's window pays for it on every decision, and a fresh one loses nothing.

**Which kind of model does its subagent run on?**

The default: the repair subagent runs on the Standard model (Sonnet by default), one tier higher after a failed `revalidate`, because `revalidate` checks its result. It follows the Reference repair row of the models doc [bg-setup](./bg-setup.md) writes. Writers keep the contract's size tiers. Change the row, and every dispatch of that kind follows.

## It's working if

- The coordinator's trace holds tool commands and subagent dispatches, and no source edits of its own.
- Every merged ticket shows a `verify` result and a one-line audit verdict in its record, a ported one under the model `twin-port`.
- Twins of a matched function are ported before any writer takes them.
- No writer starts for a ticket whose function refers to an address the symbol map cannot name.
- A ticket with a confirmed flag claim reads `blocked-contract`, gets no second writer and no costlier model, and never shows up in the matched counts.
- Blocked tickets are repaired before new writers start, and a repair that breaks a match is thrown away.
- `PATTERNS.md` grows by short lines, each naming the ticket that proved it.
- The reply ends with the tool's `state:` line, the next input for that state, and a new-chat reminder.

## Where it fits

`decomp-run` is the build step of the decomp chain, run as many times as the project needs:

```txt
decomp-setup → decomp-start → decomp-run
```

It works the tickets [decomp-start](./decomp-start.md) wrote, dispatching [decomp-match](./decomp-match.md) writers and [decomp-reference](./decomp-reference.md) repairs under the rules in [decomp-standards](./decomp-standards.md). It is the decomp counterpart of [implement](./implement.md): one orchestrator that never writes the code itself, with fresh-context workers and a tiered choice of models. [skill-map](./skill-map.md) is the router over the whole set.
