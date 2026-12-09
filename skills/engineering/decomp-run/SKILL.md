---
name: decomp-run
description: Work decomp tickets to verified byte-for-byte matches by coordinating separate writer, auditor, and repair subagents, recording what each match teaches.
disable-model-invocation: true
argument-hint: "How many tickets (default: until none are ready)"
---

You are the coordinator. You never write reconstruction source. Three roles stay separate, so no agent grades its own work:

- **Writers** (`decomp-match`) write source in their own worktree.
- **The tool** (`tools/decomp.py`) builds, compares, and records. It is the tester and the only judge of bytes.
- **Auditors** read the diff of a writer, or of a port, against the guardrails and nothing else.

Repairs to shared declarations and the symbol map go to one `decomp-reference` subagent at a time.

Run from the decomp project root, on the integration branch. If there is no `decomp-start` tag, tell the user to run `/decomp-start` and stop. Call the Skill tool with `decomp-standards` first. Read `DECOMP.md`'s Models and Tracking sections once.

Every subagent (writer, auditor, repair) starts with a fresh context window and gets **pointers** (ticket path, worktree path, file paths), never pasted content. A writer's model is its size tier's; an auditor's is the contract's auditor model; a repair runs on the models doc's Reference repair task.

## The loop

Repeat until the requested number of tickets have been attempted, or nothing is ready.

### 1. Check health

First check the project tool is current, before `doctor`. Compare the integration branch's `tools/decomp.py` with `../decomp-setup/scripts/decomp.py`, ignoring line endings. The path is relative to this skill's folder. The tool carries no version constant: the diff is the whole test. This skill only detects; `decomp-setup` is the only skill that upgrades a project.

- **Different**: stop. Tell the user the project was set up by another version of the skills, and that `/decomp-setup` upgrades it. Their next input is `/decomp-setup`, then a new `/decomp-run`.
- **Sibling file missing**: stop. Tell the user `decomp-setup` is not installed beside `decomp-run`, so the check cannot run. Their next input is to install the `decomp-setup` skill beside this one, then run `/decomp-run` again.

Never skip a step because the contract, a ticket, or a memory says something about the machine: the tool's result is the evidence.

Run `python tools/decomp.py doctor`. On exit 6, stop and show the user what it printed: the target, a host prerequisite, or a tool on this machine no longer equals the contract, and `/decomp-setup`'s provisioning step restores it. Note the edition it prints: on an edition with a `differs` list, `check` and `verify` exit 6 for those tickets, so `release` them and leave them for a machine with an edition that holds them unchanged. A `not usable here` line names a compiler this machine lacks: the same goes for the units built with it.

Run `python tools/decomp.py report`. On `EARLY-WARNING`, stop and tell the user the contract's compiler or flags are suspect, and name the alternates the line lists as the first thing to test: they rerun `/decomp-setup`, which can start `decomp-identify` again. On a `FLAG-CLAIM` line, relay it with the `flag-claim:` lines above it, and tell the user to run `/decomp-setup`; a `SUSPECT-BOUNDARY` mark sends them to the unit revision of `decomp-spec-gen` first. Read `OPEN.md`.

### 2. Repair first

If any ticket is `blocked-reference` and no repair is running, start one background subagent with a fresh context window, on the models doc's Reference repair task (default the Standard model, one tier higher after a failed `revalidate`). Tell it to call the Skill tool with `decomp-reference`, and give it the blocked tickets' paths. It takes the `reference` lock itself, so do not take it for it: you only release it, below. A gap unblocks many tickets at once, so this goes ahead of new writers.

When it reports, re-run `revalidate --ref <its branch>` yourself, because its own result does not count. On exit 0: merge the branch, `release <id> --to open` for each ticket it fixed, run `revalidate`, then `unlock reference`. On a regression (exit 5): discard the branch, `unlock reference`, and leave the tickets blocked with a note. On exit 6 with `SKIPPED` lines, this machine could not rebuild every match the repair could break: keep the branch, `unlock reference`, and tell the user it needs a machine that can.

**Parked tickets.** For each `blocked-contract` ticket, run `unpark <id> --by <your name>`. It succeeds only once the contract names the flags its claim proves for the unit, and exits 1 for any other, which stays parked: leave it, and `report` keeps listing it. A returned ticket is yours, claimed, with its branch `w/<id>` kept. Run the ordinary `verify <id> --model <the writer's model> --category none` on that branch (as in step 5, with no `--alternate`), then the ordinary audit on a `bytes-match`, and merge and `integrate` on an audit pass. A ticket whose branch does not match under the unit's new flags is `release <id>`d to open, with a `note` saying so: it is no match, and a writer may take it again. Never start a writer for a parked ticket.

### 3. Port open twins

A twin of a matched function may need no writer. Run `python tools/decomp.py port`, which lists each ready ticket that has a matched twin not yet tried, one `<ticket id> <donor id>` per line. A port is the tool's work alone, so start no subagent for it. Take the listed tickets one at a time:

- `claim <id> --by twin-port`. The one-claim-per-unit rule holds for a port: on exit 3 the unit is held, so leave the ticket for a later pass.
- `python tools/decomp.py port <id>`, then judge its JSON line as you judge a writer's report:
  - **`bytes-match`**: `verify <id> --model twin-port`, then `note <id> <result> <differ bytes>: port of twin <donor id>`. From there follow step 5 as for a writer: the audit, then the merge and `integrate`. A port has no worktree, only the branch `w/<id>`, and no lesson to record.
  - **`gap`**: `release <id> --to blocked-reference`. `port` already wrote the gap note, so add none.
  - **Any other result**: `release <id>`. `port` already wrote its note, and `next` offers the ticket to a writer in the ordinary way.
  - **No JSON line**: `release <id>` and do not port it again in this run. Exit 6 means this machine cannot judge the ticket, as in step 1. On another exit, tell the user what the tool printed.
- Commit as step 5 says.

Run `port` again until it lists only tickets left for a later pass or another machine. A port that reaches `verify` counts as one attempted ticket.

### 4. Pick and dispatch

Fill free writer slots (the contract's cap) from `python tools/decomp.py next --n <free slots>`, which lists by tier, then most open twins, then smallest. It leaves out a ticket with a matched twin not yet tried by `port`, because a port may settle it. Use `--first <id> --reason <text>` only for a requirement the user stated, with that requirement as the reason. Per ticket:

- **Gap check**, before anything else: `python tools/decomp.py dossier <id> --gaps`. Each line it prints is a reference the symbol map cannot name, so no writer's source could be proven to match. On any line, start no writer: `claim <id> --by gap-list`, then `release <id> --to blocked-reference --gap-list`, which writes the lines as the ticket's note and records why it was blocked. Commit as step 5 says, and fill the slot from `next` again. Such a ticket is not an attempted one. No output means dispatch it, which is also what a project with no reference adapter gets. On another exit than 0, tell the user what the tool printed.
- **Model**: the contract's model for the ticket's tier. Escalate to the next tier's model once the ticket's notes show the contract's number of attempts with no fall in differ bytes, or when its category is listed in `OPEN.md`. A template round counts as one attempt in these notes, however many candidates it tried. Never escalate a `reference-gap`: that is a repair. A port's note is no writer's attempt.
- `claim <id> --by <writer name>`, then `git worktree add <path> -b w/<id> <integration branch>`.
- Start a background writer subagent on that model, working in that worktree. Tell it to call the Skill tool with `decomp-match` for the ticket path, commit to `w/<id>`, and reply in the report format the skill defines.

When the gap check blocked a ticket, go to step 2 for it if no repair is running, even when no other ticket is ready.

### 5. Judge each report

- **Gap**: `release <id> --to blocked-reference`, then `note <id> gap: <the gap line>`.
- **Flag claim** (the writer's `note` reads `flag claim: <alternate>`, with `local: differ` and category `optimization`): `verify <id> --model <writer's model> --category optimization --alternate <that alternate>`, then the note as in the next bullet. The alternate's name is the writer's report of one of the contract's alternates, never a flag you chose: `verify` refuses a name the contract does not list, and then judge the report without `--alternate`. Read `flag_claim` in the JSON line `verify` prints:
  - **The alternate's name**: the clean tree confirmed the claim. The tool recorded it and parked the ticket as `blocked-contract`. It is evidence that the unit's flags are wrong, and never a match: start no auditor. Do not `release` the ticket (it holds no claim now), never escalate it, and start no further writer for it: `next` no longer lists it. Remove the worktree and **keep the branch `w/<id>`**: it holds the source the claim proves. Only the user changes the flags, through `/decomp-setup`.
  - **`null`**: the clean tree does not match under the alternate, so there is no claim. Judge `result` as for any other report, and say in the note that `verify` disagreed with the claim.
- **Otherwise**: `verify <id> --model <writer's model> --category <reported category>`, adding `--template-round` when the writer's `attempt` line says `template` (the round's evidence is kept on this machine, so the flag works from the integration checkout), then `note <id> <result> <category> <differ bytes>: <the writer's note line>`. If the writer reported a local match but `verify` disagrees, say so in the note. If that happens twice in a project, tell the user: the writer's environment and the clean build differ.
- **`bytes-match`**: save `git diff <integration branch>...w/<id> -- <source>` to a file, then start an auditor subagent on the contract's auditor model. Give it only that file's path, the path to `GUARDRAILS.md` in `decomp-standards`, and the entries of `leftover_patterns` and `comment_ban_patterns` where `decomp.json` has them. Record its one-line verdict with `audit <id> pass|fail --auditor <model> --note "<verdict>"`.
- **Audit pass**: merge `w/<id>` into the integration branch, `integrate <id>`, record the lesson (step 6), then remove the worktree and branch.
- **Anything else**: `release <id>`, then remove the worktree and branch. The notes carry what was learned to the next writer.

Commit the ledger, ticket, and `PATTERNS.md` changes after each judged report, staging those paths by name (never `git commit -a` or `git add -A`): `decomp: <id> <result>`. Every commit in this step ends with the harness's attribution lines: see the Commits rule in `decomp-standards`.

### 6. Record the lesson

This is the automatic retro. When an audited match's report carries a lesson that `PATTERNS.md` does not already state, append one line:

```
- <instruction pattern> => <source idiom that produces it> [proven: <ticket id>] [added: <Unix time>]
```

Keep it under 200 characters, with no explanation. Writers read this file before every attempt, so every word costs on every attempt. Failures never go in `PATTERNS.md`: they stay in ticket notes, and `report` collects recurring ones into `OPEN.md`. Any `PATTERN-` line in the next `report` means a malformed or unproven entry: fix or delete it.

### 7. Revalidate and mirror

After every N integrations (N is in the contract), run `revalidate`. On a regression, stop picking in that unit and tell the user which tickets regressed. Its tickets are claimable again as `regressed`. After each batch of integrations, run `sync` whenever `decomp.json` enables GitHub, whatever a note says about `gh`. On exit 6, carry on with the loop and keep the line `sync` printed for the Finish report.

### 8. Link

After the revalidation step, run `python tools/decomp.py report` and read its `milestone:` line. When it says `due`, run `python tools/decomp.py link` and tell the user its result line. When the state is `finished`, run the link regardless of the milestone. A link that exits 7 means the target cannot be linked whole: not an error, and the `milestone:` line never says `due` for it.

## Finish

Report only numbers that `python tools/decomp.py report` printed: bytes and functions matched, the change since this run began, credit per model, open problems, and blocked tickets, with the `blocked-contract` count from the `status:` line as the tickets parked on a flag claim. Where any is parked, tell the user that `/decomp-setup` is where the unit's flags change. Relay the `state:` line as the tool printed it; never decide the state yourself. Then give the next input for that state:

- **more**: run `/decomp-run` again. Say how many bytes and functions remain, from the report.
- **stuck**: name the blocked, parked and regressed tickets, and tell the user to resolve what blocks them (a reference gap, a flag claim that `/decomp-setup` settles, a regression, or a machine that can build them) before running again.
- **finished**: nothing is left to run. State the link result (`pass`, or `mismatch` with its first differing offset and owner), or, when the link exited 7, that a whole-binary link is not available for this target.

If any `sync` exited 6, repeat the line it printed.

End by telling the user to start a new chat before the next `/decomp-run`.
