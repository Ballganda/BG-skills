# Project layout

A decomp project is its own private git repo. Nothing from the target binary, its bytes, or its reconstructed source ever goes into a public repo.

| Path | Holds | Written by |
| --- | --- | --- |
| `DECOMP.md` | The contract: target, compiler, flags, scope, policies, model roster | `/decomp-setup` only |
| `decomp.json` | The contract's machine-readable part. See [decomp.json](#decompjson) | `/decomp-setup` only |
| `toolchain.json` | The accepted target editions, host prerequisites and required tools. See [toolchain.json](#toolchainjson) | `/decomp-setup` only |
| `.decomp/` | This machine only, never committed. See [The .decomp folder](#the-decomp-folder) | `/decomp-setup`, `decomp.py` |
| `IDENTIFY.md` | The compiler investigation: facts, inferences, ranked candidates, alternates, toolchain requirements | `decomp-identify` |
| `docs/adr/` | Hard-to-reverse decisions (scope, relocation policy, fakematch rule, an accepted edition) | `domain-modeling` |
| `tools/` | `decomp.py` plus the project's adapters, the tool wrapper, and any unpack scripts | `/decomp-setup` only |
| `inventory.json` | Every function and unit found in the target | `tools/inventory` |
| `expected/` | One file of original bytes per function, named by the function's key | `tools/inventory` |
| `units/<unit>.md` | One spec per unit | `decomp.py gen-specs` |
| `tickets/<unit>/<id>.md` | One ticket per in-scope function | `decomp.py gen-tickets`, then `decomp.py` subcommands |
| `src/` | Reconstructed source, one file per unit | writers |
| `include/` | Shared declarations | `decomp-reference` |
| `symbols.json` | The **symbol map**: one JSON object, symbol name to its address in the original. See [Symbol map](#symbol-map) | `tools/inventory` seeds it, `decomp-reference` extends it |
| `ledger/` | `attempts.jsonl`, `matches.jsonl`, `events.jsonl`, `ports.jsonl`, `evidence/`, `github.json` | `decomp.py` only |
| `PATTERNS.md` | Proven lessons | `/decomp-run` |
| `OPEN.md` | Recurring unsolved failures | `decomp.py report` |
| `DEBT.md` | The matched tickets that carry [debt](GUARDRAILS.md#debt), by kind | `decomp.py report` |

### decomp.json

- It holds the contract's commands.
- It may hold `reference`, the command of the optional [reference adapter](#adapters). Without the key every command behaves as it did before the key existed.
- It holds the guarded paths.
- It holds the pragma and attribute allowlists.
- It holds `template_search` and `fakematch`: the contract's template-search and fakematch rules, which `doctor` prints and stops without.
- It holds the default compiler and each unit that names its own.
- It holds `link_milestone` (see [report](#report)).
- It holds `link_unavailable` when the target cannot be linked whole.
- It may hold the three [pattern lists](#pattern-lists).
- It may hold `alternates`, the contract's [alternate flag sets](#alternate-flag-sets).

#### Pattern lists

- Three optional keys, mirroring the contract's Matching section. The tool has no entry of its own for any of them.
  - `leftover_patterns`: a whole identifier in code that matches is refused ([guardrail 9](GUARDRAILS.md)). Comments, strings and `#include` lines are not read.
  - `comment_ban_patterns`: a regex found in a line's comment text refuses the line ([guardrail 10](GUARDRAILS.md)). Code and strings are not read, nor is the `@decomp <id>` marker.
  - `placeholder_patterns`: a whole identifier in code that matches is `placeholder-name` [debt](GUARDRAILS.md#debt), one entry per line.
- Each is a list of `{"pattern": "<regex>", "reason": "<why>"}`.
- A list that is absent or empty switches its rule off.
- Every command stops, naming the list and the entry, when a value is not a list, or an entry has no valid regex or no reason. Only the start of `revalidate --candidate` goes on, so that a candidate can repair a bad entry: the candidate's own copy still stops on one.

#### Alternate flag sets

- One optional key, `alternates`, mirroring the contract's Toolchain section: the flag sets the evidence left plausible. Every entry comes from the contract. The tool has none of its own.
- It is `"None"` or a list of `{"name": "<name>", "flags": "<flags>", "compiler": "<tool name>", "evidence": "<why>"}`.
  - `name` is unique, made of letters, digits, `.`, `_` and `-`.
  - An entry has `flags` (the whole compiler flag set), `compiler` (another provisioned compiler), or both.
- An absent key, an empty list, and `"None"` are the same: nothing is built under any alternate.
- Every command stops, naming the entry, when one has no usable name, neither flags nor a compiler, or no evidence. Only the start of `revalidate --candidate` goes on, as for a pattern list.
- A compiler that only an alternate names is needed only to build under that alternate.
- No unit is matched under an alternate unless the contract names it for that unit (see [Unit alternates](#unit-alternates)). `search` builds with the unit's own flags.

#### Unit alternates

- One optional key, `unit_alternates`, mirroring the contract's Toolchain section: the alternate each unit is built under, once the user accepted that unit's [flag claims](#flag-claim) through `/decomp-setup`.
- It is `"None"` or a map of unit id to the name of one of the contract's `alternates`. Only the user's accepted change puts an entry there, on a candidate branch ([change flow](#change-flow)): the tool never writes it.
- A unit with an entry is built, in every command that builds it (`check`, `verify`, `revalidate`, `search`, `link`), under that alternate: its name is passed as `{alternate}`, and the alternate's `compiler`, when it has one, builds the unit. A `unit_compilers` entry of the unit still wins.
- `check` does not try the unit's own alternate again as one of its alternates.
- An absent key, an empty map, a unit with no entry and `"None"` are the same: the unit is built as before, with the contract's flags and no name.
- Every command stops, naming the key, when it is not a map, or an entry names an alternate the contract does not list.
- A project past setup reaches the key through the skill-upgrade section of `/decomp-setup`: it is offered with the alternates, and an absent key leaves behaviour as before.
- `verify` judges the contract's build. It builds under an alternate only to confirm a flag claim, with `--alternate`: see [verify](#verify).
- `check` judges the contract's build. On a difference that looks like flags it also builds under each alternate, which can end in a [flag claim](#flag-claim), never in a match.

### toolchain.json

- It holds the accepted target editions: hashes, probes, and the functions each holds differently.
- It holds the known-wrong editions.
- It holds the host prerequisites.
- It holds each required tool (per host, where hosts differ): version banner, required files, source, size, hash, unpack steps.

### The .decomp folder

- It is for this machine only and is never committed.
- `local.json`: the target path and the user-installed tool folders.
- `toolchain/` and `downloads/`.
- Locks.
- `link/`: the linked binary.
- `twins.json`: the twin index of [`twins`](#twins).
- `trail.jsonl`: the [check trail](#check-trail).
- `perf.jsonl`: the [performance log](#performance-log).
- `check/<ticket id>/diff.txt`: the diff report of the ticket's last `check`.
- `check/<ticket id>/port.txt`: the diff report of the ticket's last [`port`](#port) that built.
- `check/<ticket id>/alternates.json`: what the ticket's last trial of the alternates found, and the input fingerprint it ran on. See [flag claim](#flag-claim).
- `claim/<ticket id>/`: the checkpoint of the ticket's last [flag claim](#flag-claim).
  - `<source file name>`: the source that matched under the alternate.
  - `claim.json`: `ticket`, `unit`, `alternate`, `matched` (every alternate it matched under), `source`, `source_sha256`, `unix`.
- `search/<ticket id>/`: the ticket's last template round.
  - It holds the round's template.
  - It holds each candidate's score.
  - It holds what `verify --template-round` records.
  - `background/`: the files of its [background search](#background-search).
  - `background.log`: the log of the last background search that tried nothing.
  - `winner/<source file name>`: the winning source of the ticket's last round that matched.
  - `winner-background/<source file name>`: the winning source of the last collected background search that matched.
- `slots/`: the [slot pool](#slot-pool) every search on this machine shares.

### Temp folders

- No command leaves a folder in the system temp folder.
- Every temp folder the tool makes sits under one parent there: `decomp-<project folder name>-<8 hex digits>`.
  - The hex digits are a hash of the main checkout's path, so every worktree of the checkout shares the parent.
- A command removes the temp folders it made before it exits: on success, a refusal, an error, and an interrupt.
  - It removes the parent too once that is empty.
  - A temp worktree leaves git's worktree list as well as the disk.
- Removal tries again for 2 seconds while a file is held, then leaves the folder and does not fail the command.
- Every command first removes the entries of the parent that are older than one day.
  - Those are what a killed command left.
  - A younger entry may belong to a command that is still running, so it stays.
- A background search removes its own scratch folder as it exits, since it can outlive the call that started it.
- What a reader needs after a command is kept under `.decomp/`: the diff report of `check` and a search's winning source.

## Tags and frozen paths

- Two git tags freeze the ground truth.
- `decomp-setup` freezes `tools/`, `decomp.json`, `toolchain.json`, and `DECOMP.md`.
- `decomp-start` freezes `inventory.json` and `expected/`.
- `decomp.py` refuses to verify or revalidate when the integration branch differs from a tag in any path it froze.
- The one exception is `revalidate --candidate`, which skips that check for a candidate ref.
- Only the skill that set a tag moves it, and only with the user's go-ahead, through the [change flow](#change-flow).
- The symbol map is guarded from writers like the shared headers, but no tag freezes it, because it grows.
- A repair branch changes the symbol map, and `revalidate` judges the change.

## Units and ids

- A **unit** is a best-guess original source file: a run of functions in address order.
- A unit's id is `u` plus four digits (`u0001`).
- A ticket id is `<unit>-<key>` (`u0001-00401000`).
- A function's **key** names it in its ticket id and its expected file.
- By default the key is the address in hex, zero-padded to at least 8 digits (a 64-bit address is longer).
- Where an address alone does not name one function (overlays or modules loaded at the same address, banked memory), `inventory` gives each function a `key` of letters, digits, `_`, and `.`, such as `ovl2_80101000`.
- In that case it writes the address with its prefix (`ovl2:0x80101000`, `03:8000`).
- A writer's branch for a ticket is `w/<ticket id>`.
- A **repair ref** is a branch named `r/<slug>`: it may touch only the shared headers and the symbol map.
- A **candidate ref** is a branch named `c/<slug>` that holds a proposed change to paths a tag freezes: it may change any path frozen by either tag.
- In the unit's source file, every function sits in the contract's function order (address order, unless the contract records that this compiler emits another).
- Each function has a marker comment directly above its definition: `// @decomp <ticket id>`, or `/* @decomp <ticket id> */` where the contract's language has no line comment.

## Ticket

```
---
id: u0001-00401000
unit: u0001
address: 0x00401000
size: 37
tier: SMALL
source: src/u0001.cpp
expected: expected/00401000.bin
status: open
claimed_by:
claimed_at:
---
## Notes
- 1789000000 differ register-allocation 4B: swapped the two temporaries, no change
```

- Notes are one line per attempt, appended by `decomp.py note`.
- A [`port`](#port) that fails or finds a gap appends its own note.
- Notes are read by the next writer on this ticket and by no one else.

## Statuses

| Status | Meaning | Set by |
| --- | --- | --- |
| `open` | Ready to work | `gen-tickets`, `release` |
| `claimed` | A writer has it (one claim per unit at a time) | `claim` |
| `blocked-reference` | Waiting on a shared declaration fix | `release --to blocked-reference` |
| `blocked-contract` | Parked on a confirmed [flag claim](#flag-claim) until the contract names the unit's flags; never a match | `verify --alternate` (leaves it: `unpark`) |
| `bytes-match` | Clean build matched every byte; audit pending | `verify` |
| `matched` | Audit passed; counts toward progress | `audit pass` |
| `integrated` | Merged into the integration branch | `integrate` |
| `revalidated` | Rebuilt with the whole project and still matching | `revalidate` |
| `regressed` | Was matched, no longer matches on the integration branch | `revalidate` |

Out-of-scope functions (`library`, `compiler`, `asm-origin`, `excluded`) get no ticket; their unit spec lists them with evidence.

## Records

All lines are JSON, one per line, with Unix times.

- `attempts.jsonl`: `id`, `ticket`, `unix`, `model`, `tier`, `result` (`build-fail`, `differ`, `bytes-match`, `guardrail`, `audit-fail`), `category`, `differ_bytes`, `evidence`, `source_sha256`, `debt`.
  - `model` is what `verify --model` was given: the writer's model, or `twin-port` for a [`port`](#port)'s source, which no model wrote.
  - `debt` is the count of [debt](GUARDRAILS.md#debt) lines per kind in the source `verify` judged, such as `{"steering": 1, "pointer-arithmetic": 2}`, and `{}` when there is none.
  - It is also `{}` when `verify` refused the branch for a guarded path, since no source was scanned.
  - `flag_claim`, the alternate's name, is added only to the attempt of a flag claim that [`verify --alternate`](#verify) confirmed. Its `result` is `differ`.
- `matches.jsonl`: the **first** verified match per ticket, never rewritten: `ticket`, `unix`, `attempt`, `model`, `size`, `auditor`.
- `events.jsonl`: `unix`, `ticket` or `ref`, `event` (`integrated`, `revalidated`, `regressed`, `rejected-repair`, `link`, `out-of-order` with a `reason`, `blocked-at-dispatch`, `unblocked`, `flag-claim`, `unparked`).
  - `blocked-at-dispatch`: [`release --gap-list`](#claim-and-release) blocked the ticket. A block by any other `release` records nothing.
  - `unblocked`: `release` reopened a `blocked-reference` ticket.
  - `flag-claim`: [`verify --alternate`](#verify) confirmed a flag claim in a clean tree and parked the ticket.
  - `unparked`: [`unpark`](#unpark) returned a parked ticket to the coordinator. It holds `unit` and `alternate`.
  - A `flag-claim` event also holds `unit`, `alternate`, `source_sha256` (the source on the writer's branch), `evidence`, and `attempt`.
  - Its `evidence` is the path of the diff report of the alternate's build, `ledger/evidence/<attempt id>.<alternate>.txt`.
  - It is no match: `matches.jsonl` gains nothing.
  - A `link` event also holds `result`: `pass`, `mismatch`, or `fail` when a source unit did not build or the adapter failed.
  - A `link` event also holds `edition`.
  - A `link` event also holds `units`: the units linked from source.
  - A `link` event also holds `source_bytes` and `in_scope_bytes`.
  - Once a file was linked, a `link` event also holds its `sha256` and `size`.
  - A mismatch adds `first_differ`, the first differing file offset.
- `ports.jsonl`: one record per [`port`](#port) tried: `ticket`, `unix`, `twin`, `donor_sha256`, `result`, `differ_bytes`.
  - `donor_sha256` is the SHA-256 of the donor's function text, from its marker to the next marker.
  - `result` is `bytes-match`, `differ`, `build-fail`, `guardrail`, or `name-conflict`.
  - It is no attempt and no match: only `verify` and `audit` record those.

## Commands

Run from the project root: `python tools/decomp.py <command>`. `python` is the host's Python 3: where only `python3` exists, write that.

Commands with detail link to their section below the table.

| Command | Does |
| --- | --- |
| `doctor` | Check this machine against `toolchain.json`. See [doctor](#doctor) |
| `contract-keys` | For the skill upgrade: print the `decomp.json` keys `DECOMP.md` gives. See [contract-keys](#contract-keys) |
| `provision [--tool <name>] [--force]` | Download each tool that has a source, verify it, unpack it. See [provision](#provision) |
| `inventory [--redo]` | Run the `inventory` adapter, after the full `doctor` checks. See [inventory](#inventory) |
| `disasm <id>` | Print the original function's disassembly. See [disasm](#disasm) |
| `alternates <id>` | Build one function under each alternate flag set, to prove the `build` adapter honours the name. See [alternates](#alternates) |
| `refs <function> [--expect <offset> <kind> <target>]` | Run the reference adapter on one function and check its answer. See [refs](#refs) |
| `twins [<id>]` | List the groups of twin functions, or one ticket's group. See [twins](#twins) |
| `port <id>` | Write a matched twin's source to an open twin's writer branch, then build and compare it. See [port](#port) |
| `port` | List each ready ticket that has a matched twin not yet tried. See [port](#port) |
| `dossier <id> [--gaps]` | Print what the tool knows about one ticket, or only its unresolved references. See [dossier](#dossier) |
| `gen-specs`, `gen-tickets` | Write unit specs and tickets from `inventory.json`; existing status and notes survive |
| `next [--n N] [--first ID --reason TEXT]` | List ready tickets: by tier, most open twins first, then smallest. See [next](#next) |
| `claim <id> --by <name>` / `release <id> [--to <status>]` | Take or give back a ticket. See [claim and release](#claim-and-release) |
| `unpark <id> --by <name>` | Return a parked ticket to the coordinator once the contract names its claimed alternate for the unit. See [unpark](#unpark) |
| `check <id> [--category <c>] [--force]` | Writer's loop: build and diff in the current worktree. See [check](#check) |
| `search <id> <template file>` | One template round: try every candidate of a template, report the closest. See [search](#search) |
| `search <id> --stop` | Stop the ticket's background search. See [search](#search) |
| `search <id> --detail '<choice code>'` | Print one candidate of the ticket's last round. See [search](#search) |
| `verify <id> --model <m> [--category <c>] [--template-round] [--alternate <name>]` | Rebuild the writer's branch in a clean worktree, compare bytes, record the attempt. See [verify](#verify) |
| `audit <id> pass\|fail --auditor <m>` | Record the auditor's verdict; `pass` records the match |
| `integrate <id>` | Mark a merged match integrated |
| `revalidate [--ref <branch>] [--header <path>]` | Rebuild matched tickets on a ref; nonzero exit on any regression. See [revalidate](#revalidate) |
| `revalidate --candidate <c/slug>` | Rebuild every matched ticket on a candidate ref. See [revalidate](#revalidate) |
| `note <id> <text>` | Append an attempt note to a ticket |
| `similar <id>` | The solved twins, then the closest matched functions. See [similar](#similar) |
| `lock <name> --by <n>` / `unlock <name>` | Exclusive lock, used for shared header and symbol map repair. See [lock and unlock](#lock-and-unlock) |
| `link` | Link the whole binary from the reconstructed source plus raw blocks of the target. See [link](#link) |
| `report` | Progress, attribution, learning metrics, early warning. See [report](#report) |
| `sync` | Push unit checklists and the progress issue to GitHub, when enabled |

### Machine checks and exit 6

- `inventory`, `disasm`, `alternates`, `refs`, `check`, `port`, `search`, `verify`, `revalidate`, and `link` run the `doctor` checks first and run no adapter when they fail.
- `check`, `port`, `search`, `disasm`, `alternates`, and `refs` skip the `doctor` checks while `toolchain.json`, the target, and the tools' files are unchanged since the last pass.
- `next`, `twins`, `similar`, `dossier`, and `report` run the `doctor` checks only when they build the twin index with the reference adapter, skip them the same way, and require no compiler.
  - `report` does not exit 6 when they fail: it leaves its [`twins:` line](#report) out and prints the rest.
- Exit 6 always means the machine, not the source: no writer fixes it, and no attempt is recorded.
- `check`, `port`, `search`, and `verify` also exit 6 for a ticket no result could count for on this machine.
  - The recognised edition's `differs` list names it, or
  - its unit's compiler is missing from `toolchain.json`, listed only for another host, or not provisioned.
- A compiler that builds only other units does not stop this one.

### doctor

- It checks this machine against `toolchain.json`.
- It checks which edition the target is.
- It checks each host prerequisite's version.
- It checks each tool's required files and version banner.
- It prints the recognised edition.
- It then prints the contract's rules from `decomp.json`: `template search: allowed` or `not allowed`, and `fakematch: forbidden` or `allowed`.
- It exits 6 on any difference.
- It exits 1, naming the skill upgrade, when `decomp.json` lacks a valid `template_search` or `fakematch`.

### contract-keys

- It is for the skill upgrade.
- It reads `DECOMP.md` and prints the `decomp.json` keys its lines give, as one JSON line (`template_search`, `fakematch`).
- An old "Permuter:" line is read as the "Template search:" line.
- After the JSON it lists each optional key on stderr (`reference`, `leftover_patterns`, `comment_ban_patterns`, `placeholder_patterns`, `alternates`, `unit_alternates`). No contract line is read for one, so it is never part of the JSON.
- Markdown emphasis on a bullet's name or value (bold, italic, backticks) is ignored.
- It stops when a line is missing or unclear.

### provision

- It downloads each tool that has a source, compares size and SHA-256, then unpacks it under `.decomp/toolchain/`.
- It checks the host prerequisites first.
- A file already in `.decomp/downloads/` is compared, and replaced only with `--force`.
- It never installs a host prerequisite.

### inventory

- It runs the `inventory` adapter, after the full `doctor` checks.
- Once the `decomp-start` tag exists it refuses, naming the redo flow, unless `--redo` is passed.
- Pass `--redo` only with the user's go-ahead for an inventory redo, or in a throwaway clone, where it writes nothing to the project.

### disasm

- It prints the original function's disassembly.
- It runs the `disasm` adapter with the ticket's expected file and address.

### alternates

- It builds the unit of ticket `<id>`, in the current worktree, once under each [alternate flag set](#alternate-flag-sets), in the contract's order. The pipeline check runs it on its stub's ticket.
- An alternate's compiler is the one its entry names, else the unit's.
- Nothing is compared or recorded, and the objects are thrown away.
- It exits 1, naming the alternate, when the build fails, when the [build adapter](#adapters) does not answer with that name, or when it answers with other flags than the entry's.
- It exits 6, building nothing, when an alternate's compiler is not usable on this machine.
- With no alternates it says so, builds nothing, and exits 0.

### refs

- It runs the [reference adapter](#adapters) on one function and prints its JSON as one line.
- `<function>` is a ticket id. Where no ticket has that name, it is a function of `inventory.json`, by id, key, or address.
- It exits 1, naming the reference adapter, when the adapter fails or its output is not the expected shape.
- `--expect <offset> <kind> <target>` also exits 1 unless that reference is among those reported. The pipeline check proves the adapter this way.
- Without a `reference` key it says there is no reference adapter and exits 0. With `--expect` it exits 1 instead.

### twins

- **Twins** are in-scope functions that are the same code apart from the addresses they call and read.
- A **group** is every in-scope function of `inventory.json` with the same size, the same masked hash, and the same kinds of reference at the same offsets, as the [reference adapter](#adapters) reports them.
  - It is exact: there is no closeness threshold.
  - A function alone in its group has no twins.
  - An out-of-scope function is in no group.
- Without a `reference` key, twins are functions of equal size and equal bytes, and the command says once on stderr that the reference adapter is absent.
- `twins` lists the groups, most members first, then the larger function size.
  - One line per group: `<size>B <n> members <m> matched: <id> <id> ...`, the ids in address order.
  - A member is counted as matched while its ticket is `matched`, `integrated`, or `revalidated`.
  - With no group it prints `no twins`.
- `twins <id>` lists that ticket's group only, or `<id> has no twins`.
  - It exits 1 for an id that names no in-scope function.
- It changes no project file.
- **The twin index** is `.decomp/twins.json`: on this machine only, never committed, shared by every worktree.
  - It is built on first use, from `expected/` and one adapter call per in-scope function.
  - It is built again when `inventory.json` or the `reference` command changes.
  - An edit inside the adapter's script leaves the command as it was: delete the file to build the index again.

### port

`port <id>` writes a matched twin's source to an open [twin](#twins), with the names that differ replaced, then builds and compares it. It runs no model.

- Run it from the integration checkout, as `verify` is.
- **A port is an attempt, not a match.** A byte match still passes `verify`, the audit and integration, as a writer's does.
  - The one-file rule, the guardrail scan and the fakematch rule apply to a ported source unchanged.
  - `/decomp-run` ports between repair and dispatch: `claim <id> --by twin-port`, `port <id>`, then `verify <id> --model twin-port` on a byte match.
  - It releases a `gap` to `blocked-reference`, and any other result to `open`.
- The ticket is `open`, `regressed` or `claimed`, and `port` never changes its status.
- **Donor.** Only a twin that is `integrated` or `revalidated` is a donor, so a guardrail failure is found once and not copied.
  - Its source is read from the integration branch.
  - Among several donors, the first in address order whose source was not yet tried is used.
- **The text.** It is the donor's function text, from its marker to the next marker (or the end of the file), with the marker naming the ticket.
  - A comment in it travels with it, a steering comment included.
- **Pairing.** The two functions' own addresses are paired, then their references by position, as the twin index holds them.
  - A pair of equal addresses needs no name: both twins refer to the same thing.
  - Each other address is read as a name from the [symbol map](#symbol-map) on the integration branch.
  - An address may have a global name, or one private to the function's own unit (`<unit>:<name>`), which is spelled without the unit.
- **Renaming.** Each donor name is replaced with its recipient name as a whole identifier, and the donor function's name with the recipient's.
  - A longer identifier that holds the name is left alone, as is any comment or literal.
  - **A decorated name.** Where the donor's name does not stand in the text as the symbol map spells it, the object file decorates it.
    - The spelling is then the longest identifier of the text that the donor's name holds, when the recipient's name is the same but for that identifier.
    - So `_get_c` and `_get_a` are read as `get_c` and `get_a`.
  - A name found in neither way is replaced nowhere.
- **Without the reference adapter** the functions have no references in the index, so the body is copied unchanged apart from the function's own name. The command says once on stderr that the adapter is absent.
- **Where it writes.** A temp worktree of the integration branch holds the unit's source file with the text under the ticket's marker.
  - Where the file has the marker, the text replaces what stands from it to the next marker.
  - Where it has none, the text goes in address order: before the first marked function at a higher address, else at the end.
  - On a byte match the tool commits that one file and starts the ticket's writer branch, `w/<id>`, at the commit. The commit is the tool's, with no model, so it carries no attribution lines.
  - On any other result it leaves no branch and no file.
- It builds and compares as [`check`](#check) does, with the same scan, and writes the diff report to `.decomp/check/<ticket id>/port.txt`.
  - It reads and writes neither the check trail nor the report of `check`, so an [unchanged check](#unchanged-check) is judged as before.
- It prints one JSON line: `twin` (the donor's id), `result`, `differ_bytes`.
  - `result` is `bytes-match`, `differ`, `build-fail`, `guardrail`, `gap`, or `name-conflict`.
  - A port that built adds `report`, and a byte match adds `branch`.
  - A `guardrail` or `build-fail` prints its message after the line.
- **A gap** (`gap`): an address that needs a name has none in the symbol map.
  - The line adds `missing`, the addresses, and nothing is built or written.
  - The ticket gains the note `gap: a port from twin <id> needs a name in the symbol map for <addresses>`, once.
  - A gap is not recorded as tried: the port runs again once the map holds the names.
- **A name conflict** (`name-conflict`): one donor name would become two recipient names, so no renaming can be right.
  - The line adds `conflict`, which names them, and nothing is built or written.
  - It is a failed port.
- **A failed port** (`differ`, `build-fail`, `guardrail`, `name-conflict`) appends a note to the ticket: `port of twin <id>: <result> <n>B`, the bytes differing where the diff ran.
  - The ticket stays as it was, for a writer, who starts from the twin's source.
- **Tried once.** Each port that built, and each name conflict, is one record in `ledger/ports.jsonl`.
  - A second port for the same ticket and donor source is refused as already tried, with exit 1, and builds nothing.
  - A donor whose source has changed since is a new pair.
- It also exits 1, building nothing, when:
  - the ticket has no twins, or none that is audited and integrated with its source on the integration branch
  - the ticket's status is another than the three above
  - the branch `w/<id>` exists: a writer's work is never overwritten
- `port` with no id lists each ready ticket (`open` or `regressed`) that has a donor not yet tried, one per line: `<ticket id> <donor id>`.
  - It reads the donors' sources from the current checkout, and changes nothing.

### similar

- `similar <id>` lists matched functions to read as a model for the ticket's, 3 unless `--n` says otherwise.
- One line each: `<closeness> <id> <size>B <source>`, with `twin` at the end of a twin's line.
- The ticket's [twins](#twins) come first, then the others, each part closest first.
- **Closeness** is the share of 3-byte runs two functions have in common, of all the runs either has, from 0 to 1.
  - With the [reference adapter](#adapters) it is computed over the masked bytes, so functions that differ only in the addresses they call and read are as close as equal ones.
  - Those bytes are the twin index's, which `similar` builds when it is missing or out of date.
  - Without a `reference` key it is computed over the raw bytes, a twin is a function of equal size and equal bytes, and `similar` says once on stderr that the reference adapter is absent.
- The candidates are the tickets `ledger/matches.jsonl` names that are still matched. No other ticket file is read.
- A matched function whose ticket or expected bytes cannot be read is left out.
- It prints nothing when no matched function is left, or when the ticket has no expected bytes.

### dossier

- `dossier <id>` prints one JSON object on one line, with these fields in this order:
  - `id`, `unit`, `address`, `size`, `tier`, `status`: the ticket's.
  - `compiler`: the tool name `decomp.json` gives for the unit's compiler, or `null` when it names none.
  - `unresolved`: how many of the references have no name.
  - `references`: in instruction order, each `{"offset", "kind", "target", "name"}`, as the [reference adapter](#adapters) reports them, with `name` from the [symbol map](#symbol-map) or `null`.
  - `strings`: each `data` reference the adapter gave a `text`, as `{"offset", "target", "text"}`, the text without its surrounding white space.
  - `twins`: the ticket's [twin](#twins) group, itself included, each `{"id", "status"}`. Empty when it has no twins.
  - `similar`: the functions [`similar`](#similar) lists, each `{"closeness", "id", "size", "source", "twin"}`.
  - `last_check`: `{"result", "category", "differ_bytes", "report"}` of the ticket's latest `check` in the [check trail](#check-trail), or `null`. `category` is `null` when none was given, `report` when the report is gone.
  - `search_open` and `search_reason`: the [gate](#the-gate), as `check` prints it.
  - `notes`: `{"count", "latest"}` of the ticket's attempt notes.
- A reference has a name when the symbol map holds its target's address under a global name or one private to the ticket's unit. A global name comes first.
- Without a `reference` key, `unresolved`, `references`, and `strings` are `"unavailable"`, and every other field is printed.
- `dossier <id> --gaps` prints only the unresolved references, one line each: `<target> <offset> <kind>`.
  - No output and exit 0 means there are none.
  - Without a `reference` key it prints nothing on stdout, says on stderr that they cannot be listed, and exits 0.
- It takes references and twins from the [twin index](#twins).
- It builds nothing and changes no project file. All it may write is this machine's cache under `.decomp/`.
- It exits 1 for a ticket that names no in-scope function of `inventory.json`.

### next

- It lists ready tickets by tier, then open [twins](#twins) (most first), then size, then address, one ticket per unit.
  - A ticket's open twins are the other members of its group that are not `matched`, `integrated` or `revalidated`.
- **A ticket awaiting a port is not listed.** It has a donor not yet tried, as [`port`](#port) with no id lists it, so a writer is not sent to what a port may settle.
  - It is listed once that port was tried and failed.
  - The donors' sources are read from the current checkout, so run `next` from the integration checkout.
- With no twin groups the order is tier, then size, then address, and no ticket is held.
  - Where an in-scope function has no expected bytes, `next` says so on stderr and uses that order.
- It builds the [twin index](#twins) when it is missing or out of date.
  - Without a `reference` key it says once on stderr that the reference adapter is absent.
- `--first` lists that ready ticket first and records an `out-of-order` event. It is refused for a ticket awaiting a port.
- A `blocked-contract` ticket is never listed, and `--first` refuses it. It holds no claim, so its unit's other tickets are listed, one writer per unit as ever.

### claim and release

- `claim` and `release` take or give back a ticket.
- `release` also ends the ticket's [background search](#background-search) and drops what it found.
- `release` also removes the ticket's `check` and `port` reports, what its last trial of the alternates found, and its winning sources.
- `release` keeps the checkpoint of a [flag claim](#flag-claim).
- `release <id> --to blocked-reference --gap-list` blocks a claimed ticket for its [gap list](#dossier). `/decomp-run` uses it at dispatch, and starts no writer for the ticket.
  - It appends one note, `gap: ` then the lines of `dossier <id> --gaps` joined by `; `.
  - It records a `blocked-at-dispatch` event, which [`report`](#report) counts.
  - It exits 1 and changes nothing when the list is empty, as it is without a `reference` key, or when `--to` is not `blocked-reference`.

### unpark

- `unpark <id> --by <name>` moves a `blocked-contract` ticket to `claimed`, held by the coordinator, and records an `unparked` event.
- It does this only when the contract's `unit_alternates` names, for the ticket's unit, the alternate in the ticket's latest `flag-claim` event.
  - Otherwise it exits 1 and changes nothing: the ticket stays `blocked-contract`, and `report` still lists its claim. That covers a unit whose flags did not change, a unit moved to another alternate than the claimed one, and a ticket that is not parked.
- It takes the unit's lock as `claim` does, and exits 3 when another writer holds the unit.
- It builds nothing, judges nothing and records no match. The coordinator then runs the ordinary [`verify`](#verify) and audit on the kept branch `w/<id>`, which build under the unit's flags.
  - A branch that matches there is an ordinary match, audited and integrated like any other.
  - A branch that does not is released to `open` with `release`, as after any difference, and no match is recorded.
- A claim against an alternate the user did not accept is never unparked.

### check

- It is the writer's loop: build and diff in the current worktree.
- It records nothing in the ledger.
- It appends one record to the [check trail](#check-trail), unless it is [unchanged](#unchanged-check).
- `--force` builds even when the check would be unchanged.
- `--alternates` asks for the alternates to be tried on a difference. See [flag claim](#flag-claim).
- `--category` is the writer's reading of the first difference, one of the mismatch categories.
- Any other category is refused before anything runs.
- It prints one JSON line with these fields:
  - `result`
  - `differ_bytes`
  - `report`: the path of the diff report, `.decomp/check/<ticket id>/diff.txt`
  - `search_open`: whether [the gate](#the-gate) is open for this ticket
  - `search_reason`
  - `debt`: the [debt](GUARDRAILS.md#debt) in the unit's source, a list of `{"kind", "line", "text"}` by line number, empty when there is none
  - `alternates_tried`, `alternates_skipped`, and `flag_claim`, only when the alternates were tried on these inputs. See [flag claim](#flag-claim).
- `debt` covers the whole unit file and no header. It changes neither `result` nor the exit status.
- A unit source that defines a type whose name a file under `include/` defines is refused with `guardrail` ([guardrail 5](GUARDRAILS.md)), whether or not the source includes that file.
- The contract's [pattern lists](#pattern-lists) add two refusals, in the unit's source and in every project header it includes ([guardrails 9 and 10](GUARDRAILS.md)), and the `placeholder-name` debt of the unit's source.
- The report path is one per ticket: each `check` of the ticket that builds replaces the report.
- The file exists after every `check`, and is empty when the diff did not run (a guardrail refusal, a build failure).

#### Unchanged check

A `check` whose inputs are those of the earlier one builds nothing.

- The input fingerprint is one hash over what decides the result:
  - the unit's source text, and every project header it includes, directly or through another header
  - the shared type names the source defines again, so a header it does not include counts too
  - the symbol map, the ticket's expected file and address
  - the unit's compiler, and the commands and rules in `decomp.json`, its `alternates` among them: a change to the alternates builds again
  - every file under `tools/`, so a changed adapter script builds
  - the machine's environment stamp (`toolchain.json`, the target, and the tools' files)
- The category is not part of it.
- The check is unchanged when all of these hold:
  - the fingerprint equals that of the ticket's latest `check` record on this machine
  - the diff report on disk is the one that check left
- It then runs no adapter for the contract's build or its diff, and adds nothing to the check trail.
- It prints the earlier `result`, `differ_bytes`, `report` and `debt`, with the same exit status.
- Every result is replayed this way, `guardrail` and `build-fail` included.
- A replayed `guardrail` or `build-fail` prints that check's stored message again, after the JSON line.
- `search_open` and `search_reason` are computed as usual.
- It adds `unchanged: true`, and a `note` telling the writer to make a change or stop.
- A `--category` that differs from the earlier check's updates nothing, and the `note` says it was not updated.
- A category is the reading of a difference, so it stays with the attempt that produced the difference.
- It replays what the earlier trial of the alternates found, the `flag_claim` and its line included, and builds nothing.
- When the alternates were not yet tried on these inputs and the writer now asks for them, it builds once under each. The `note` says so, and it is still no attempt.

#### Flag claim

A flag claim is evidence that a unit's flags are wrong: the writer's source equals the original in every byte under one of the contract's [alternate flag sets](#alternate-flag-sets). It is never a match.

- `check` tries the alternates only when its result is `differ`, and only when one of these holds:
  - the writer passed `--category optimization`
  - the ticket's last 3 attempts show no fall in `differ_bytes`, by the rule that opens [the gate](#the-gate)
  - the writer passed `--alternates`
- A `bytes-match`, a `build-fail`, and a `guardrail` try none. A contract with no alternates tries none, and `check` is as it was.
- A trial is one build and one comparison per alternate, in the contract's order, of the source as the worktree holds it.
  - An alternate's compiler is the one its entry names, else the unit's.
  - An alternate whose compiler is not usable on this machine is skipped and named in `alternates_skipped`. The check goes on.
  - A build that fails under an alternate is no match under it.
  - The diff reports of these builds are thrown away: the ticket's report stays that of the contract's build.
- The alternates are tried once per [input fingerprint](#unchanged-check). `--force` drops what the last trial found, so they are tried again when one of the three holds.
- `alternates_tried` lists the alternates that were built.
- `flag_claim` is the name of the first alternate, in the contract's order, whose build equals the original in every byte. It is absent when none does.
- With a claim, `result` stays `differ`, and `differ_bytes` and the report stay those of the contract's build. The trail record is that of any differing check.
- After the JSON line, a claim prints one line telling the writer to stop, commit, and report `local: differ`, category `optimization`, with the alternate's name.
- The tool keeps the claim's checkpoint in `.decomp/claim/<ticket id>/`: the source that matched, and `claim.json` with its hash. A later claim of the ticket replaces it. A check without a claim leaves it.
- A claim never opens template search: see [the gate](#the-gate). `search` never builds under an alternate.
- `check` records nothing in the ledger and changes no status. Only [`verify --alternate`](#verify), in a clean tree, records a claim.

### search

- `search <id> <template file>` is one template round: it tries every candidate of a template and reports the closest. See [Template search](#template-search).
- It refuses, with the reason, while [the gate](#the-gate) is closed.
- A round that ran is one attempt in the check trail, unless it is a repeat (every candidate served from the result cache).
- It records nothing in the ledger and writes nothing in the tree.
- It first stops the ticket's [background search](#background-search) and reports what that found.
  - A call that then prints no summary prints `{"background": <its report>}` alone on standard output.
- `search <id> --stop` stops the ticket's background search, with every process under it.
- `--stop` prints one JSON line: `{"background": <its report>}`, or `null` when the ticket has none.
- The results of a stopped search join the kept round.
- `search <id> --detail '<choice code>'` prints one candidate of the ticket's last round.
- `--detail` prints a JSON line (`code`, `result`, `differ_bytes`), then the candidate's source as plain C.
- Its `result` is `not-tried` for a candidate the round did not reach.

### verify

- It rebuilds the writer's branch in a clean worktree, compares bytes, and records the attempt.
- `--template-round` marks the attempt as a template round.
- A template round's evidence file gains one line, `template-round: ` then JSON holding the ticket's last round on this machine.
  - `best`: the best candidate's choice code.
  - `result`.
  - `differ_bytes`.
  - `kinds`: the kinds of the choice points where that candidate leaves the baseline.
  - A match by the baseline records no kind, so `kinds` is empty.
  - `category`: the trail's category the round worked on.
  - `unix`.
- The fields of `attempts.jsonl` are unchanged.
- It refuses, recording nothing, when this machine keeps no round for the ticket.
- `--alternate <name>` confirms a writer's [flag claim](#flag-claim). The coordinator passes the alternate the writer reported.
  - It exits 1, building and recording nothing, for a name the contract's [alternates](#alternate-flag-sets) do not list.
  - It exits 6, building and recording nothing, when the alternate's compiler is not usable on this machine.
  - The guarded-path check, the guardrail scan and the contract's build run first, as without the option.
  - A `bytes-match` under the contract's flags is an ordinary match. Nothing is built under the alternate and no claim is recorded.
  - A `guardrail` or a `build-fail` is an ordinary one too, with no build under the alternate.
  - On a `differ` it builds the same clean tree once under the alternate and compares.
  - When that build differs or fails, no claim is recorded and nothing of it is kept: the attempt is an ordinary difference.
  - When it equals the original in every byte, the claim is confirmed. The attempt is still recorded as `differ`, with `flag_claim`.
  - A confirmed claim records a `flag-claim` event (see [Records](#records)) and moves the ticket from `claimed` to `blocked-contract`.
  - That move ends the ticket's claim and frees its unit. The writer's branch is left as it is: it holds the source the claim proves.
  - The JSON line gains `flag_claim` (the name, or `null` when no claim was confirmed) and, on a confirmed claim, `status`.
  - The exit is 4 with or without a claim, as for any difference: a flag claim is never a match.
  - A `blocked-contract` ticket is refused by `claim`, `release`, `audit` and `integrate`, and no count takes it for a match.
- Without `--alternate`, `verify` is as it was: nothing is built under an alternate, and its output and records gain no field.

### revalidate

- `revalidate [--ref <branch>] [--header <path>]` rebuilds matched tickets on a ref.
- With `--header`, it rebuilds only those that include that header, directly or through another.
- It exits nonzero on any regression.
- A [refusal](GUARDRAILS.md#debt) rule that a matched ticket trips is [`legacy` debt](GUARDRAILS.md#debt), never a regression by itself.
  - The ticket is still rebuilt, and while its bytes match it prints `LEGACY <id> on <ref>: <refusal>`, one line per refusal.
  - It moves and exits as for any match, and records nothing about the debt.
  - Bytes that differ, or a build that fails, are a regression.
  - On a repair or candidate ref, a violation the integration branch's files do not already hold, judged by the ref's rules and shared types, is a `guardrail` regression.
  - A ticket with no single marker is a regression too.
- A repair ref may touch only `include/` and `symbols.json`.
- It prints `SKIPPED` for each ticket no result could count for on this machine (see [Machine checks and exit 6](#machine-checks-and-exit-6)).
- On the integration branch it leaves a skipped ticket's status alone and still exits 0.
- On a repair ref or a candidate ref it exits 6: a repair is accepted, and a candidate measured, only on a machine that rebuilt every match it could break.
- A candidate run with a skipped ticket exits 6 even when it also lists regressions.
- `revalidate --candidate <c/slug>` rebuilds every matched ticket on a candidate ref, in a clean worktree of it.
- It uses that tree's own copy of `decomp.py`.
- It accepts only a `c/<slug>` branch, and takes no `--ref` or `--header`.
- It records nothing: no ledger line, no status change.
- It exits 0 when every match holds.
- It exits nonzero, listing each `REGRESSED` ticket, when one does not.
- A ticket the integration branch holds matched and the candidate lacks is listed `REGRESSED` too.
- A ticket already `regressed` is not rebuilt and does not count.

### lock and unlock

- An exclusive lock, used for shared header and symbol map repair.
- Locks and claims are shared by every worktree of the repository.

### link

- It links the whole binary from the reconstructed source plus raw blocks of the target, after the full `doctor` checks.
- A unit links from source only when every in-scope function in it is `integrated` or `revalidated`.
- A unit also links from source only when none of its functions is on the recognised edition's `differs` list.
- Every other unit, every out-of-scope function, all data, and every other byte of the file is a raw block.
- It builds each source unit in a clean worktree of the integration branch.
- It runs the `link` adapter.
- It compares the output with the target on this machine, the edition `doctor` recognised.
- It prints one result line: `link: pass` or `link: mismatch`.
- The line gives the in-scope code bytes from source over all in-scope code bytes.
- The line gives the output path, `.decomp/link/<target file name>`.
- On a mismatch it prints the first differing file offset and its owner, and exits 4.
  - The owner is `unit <unit> function <id>`.
  - Or `header`, before the first function's offset in `inventory.json`.
  - Or `raw block <start> to <end>`.
- It appends one `link` event and changes no ticket status.
- Without a `link` command in `decomp.json` it says the project has no link adapter.
- With `link_unavailable` set it prints that reason and exits 7.

### report

- It prints progress, attribution, learning metrics, and early warning.
- It regenerates `OPEN.md` and `DEBT.md` and checks `PATTERNS.md`.
- It prints one `claims:` line after the `status:` line.
  - The line lists each `claimed`, `bytes-match` or `matched` ticket with its claimant (`<id> <claimant>`, comma-separated), or `none`.
- It prints one `state:` line computed from ticket statuses.
  - `finished`: every in-scope ticket is `revalidated`.
  - `stuck`: not finished, and every remaining ticket is `blocked-reference`, `blocked-contract` or `regressed`.
  - `more`: anything else.
- It prints one `milestone:` line.
  - It says `due` when the in-scope bytes of units fully matched reach the link milestone.
  - A unit is fully matched when every in-scope ticket is `integrated` or `revalidated`.
  - Units already in the last `link` event's `units` do not count.
  - Otherwise it says `not due`.
  - The line gives those bytes and the milestone size.
  - It never says `due` when `link_unavailable` is set.
- It prints one `twins:` line after the `milestone:` line: `<n> groups, <n> open with a matched twin, <n> matched by port`.
  - The groups are those of [`twins`](#twins). A project with none reads zero.
  - An open function with a matched twin is a ticket that is not `matched`, `integrated`, or `revalidated`, in a group where another is.
  - A match by port is a ticket in one of those three statuses whose latest `bytes-match` record in `ledger/attempts.jsonl` has the model `twin-port`.
  - A port that the audit refused, with a writer's match after it, is not one.
  - Without a `reference` key it counts the byte-identical groups, and `report` says once on stderr that the reference adapter is absent.
  - The line is left out, with the reason on stderr and the rest of `report` as it is, when an in-scope function has no expected bytes or the [twin index](#twins) cannot be built.
- It prints one `gaps:` line: `<n> blocked at dispatch by the gap list`.
  - It counts the `blocked-reference` tickets whose latest `blocked-at-dispatch` or `unblocked` event is `blocked-at-dispatch`.
  - A gap a writer or `port` reported is not counted, and a reopened ticket leaves the count.
- It prints flag-claim lines after the `gaps:` line, and none for a project with no open claim.
  - A claim is open while its ticket is `blocked-contract`, under the ticket's latest `flag-claim` event.
  - One `flag-claim:` line per unit with open claims: `flag-claim: <unit> | <alternate>: <tickets> | matched under own flags: <n>`, with one `<alternate>: <tickets>` part per alternate, in name order.
  - `<n>` counts the unit's `matched`, `integrated` and `revalidated` tickets, which were built under the unit's own flags.
  - A unit with claims and `<n>` above zero ends its line with `| SUSPECT-BOUNDARY`: a unit is one original source file and has one flag set, so the boundary is in doubt, not only the flags.
  - One `FLAG-CLAIM:` line follows, naming the parked tickets and units and telling the user to run `/decomp-setup`.
  - A parked ticket is never counted as matched.
- The early warning is one `EARLY-WARNING:` line, printed when at least 10 TINY or SMALL attempts exist and none matched.
  - When the contract lists alternates, the line says to test them first and names them, in the contract's order.
  - With none listed, it reads as it always has.
- It prints one `debt:` line: `steering <n>, pointer-arithmetic <n>, placeholder-name <n>, legacy <n> (<n> matched functions affected)`.
  - Each count is the number of matched tickets that carry that kind. The last number is the matched tickets that carry any.
  - It is computed at report time from the source of the integration branch, not from the ledger: a line removed there leaves the count and `DEBT.md` at the next `report`.
  - Each unit's source is read and scanned once. A debt line belongs to the function whose `@decomp` marker precedes it, and a ticket whose marker the source does not hold carries none.
  - A matched ticket that trips a refusal rule now carries `legacy`. Open and claimed tickets are not counted.
  - A project with no debt reads zero for every kind. The percentages of `bytes:` and `functions:` are not changed by debt.
- `DEBT.md` is written by `report` and holds one section per kind (`steering`, `pointer-arithmetic`, `placeholder-name`, `legacy`) with the count and the ticket ids, or `None.`. A ticket stands under each kind it carries.
- The milestone is `link_milestone` in `decomp.json`, mirrored in the contract's Tracking section.
- It is a percentage of the in-scope bytes (`"10%"`) or a byte count (`65536`), used as given.
- Without it, the milestone is 5% of the in-scope bytes with a floor of 16 KB (16384 B).

## Template search

A **template** is the unit's whole source file, `@decomp` marker included, with **choice points**, each listing alternative spellings of the text at that place.

- Keep the template file outside the project tree.
- The tool only combines alternatives the writer wrote.

| Macro | The choice point is |
| --- | --- |
| `PERM_GENERAL(a, b, ...)` | One of the alternatives |
| `PERM_VAR(@name, a, b, ...)` | As `PERM_GENERAL`; a later `PERM_VAR(name)` repeats the same pick |
| `PERM_VAR(name, a, b, ...)` | No choice point: a **paired use** of the earlier `PERM_VAR(@name, ...)`, its own alternative at the index that one picked |
| `PERM_ONCE(a, b, ...)` | Nothing, or one of the alternatives |
| `PERM_INT(lo, hi)` | One integer from `lo` to `hi` (at most 64 values) |
| `PERM_LINESWAP(lines)` | Its lines in every order (at most 5 lines) |
| `PERM_IGNORE(text)` | The text itself: no choice, a stretch the tool leaves alone |

### Alternatives

- Alternatives are split at the commas that sit inside no bracket, so an alternative holding a bare comma (`int a, b;`) is written another way.
- Surrounding white space is dropped.
- An empty alternative is allowed.
- A choice point inside a comment or a literal is not read.
- A choice point inside another, and any other `PERM_` macro, is refused.
- A template may hold at most 12 choice points.
- A file with no choice point is refused before any build.
- The message says a template needs a choice point and that a plain compile is `check`'s job.

### Paired use

- `PERM_VAR(name, a, b, ...)`, a name with no `@` followed by alternatives, makes a second place vary under the choice `PERM_VAR(@name, ...)` defined earlier: a loop header and the expression that depends on it, say.
- It holds as many alternatives as its definition, and is refused with both counts otherwise.
- One before its definition is refused, as `PERM_VAR(name)` is.
- It adds nothing to the space, the limit of 12, or the choice code.
- It takes no label, kind, or likelihood.
- Its alternatives may lead with a steering tag.
- A pick is steering when the definition's alternative or any paired alternative at that index is.
- Each steering place carries its own `fakematch:` comment in the winner.
- `PERM_VAR(@name)` with no alternatives is refused.
- The refusal names `PERM_VAR(name)` to repeat the pick and `PERM_VAR(name, a, b, ...)` to pair with it.

### Label and kind

- The first argument may be `@label kind` (for `PERM_LINESWAP`, a first line).
- The label names the choice point and must be unique.
- A label holds letters and underscores only, with no digits; a label with a digit is refused.
- The label defaults to `A`, `B`, and on, in file order.
- The kind is one of `decl-order`, `stmt-order`, `loop-form`, `temp-type`, `signedness`, `width`, `operator`, `expression-shape`, `branch-order`, `inlining`, `other`.
- The kind defaults to `other`, and to `stmt-order` for `PERM_LINESWAP`.

### Likelihood

- An alternative may start with `%0.7`: the writer's likelihood that it is right.
- Without likelihoods, all alternatives are alike.

### Natural and steering

- An alternative is natural unless it leads with `/* steer: <why> */`.
- A steering alternative carries its reason.
- The reason may hold commas, not `*/`.
- An empty reason is refused.
- The tag and a likelihood come in either order.
- `PERM_INT` and `PERM_LINESWAP` take no tag.
- `search` refuses a template holding a steering alternative, building nothing, when `fakematch` is `forbidden` in `decomp.json`.
- At equal likelihood a natural alternative is tried before a steering one.

### Choice code

- Alternatives are numbered from 0.
- A candidate is one alternative per choice point, named by its choice code: `A1 B0`.
- All zeros is the baseline.

### A round

- `search` needs `template_search` to be true in `decomp.json` and [the gate](#the-gate) open, and refuses, with the reason, otherwise.
- It builds each candidate in a scratch copy of the unit's folder layout.
  - The candidate sits at the unit's own path.
  - The headers the template includes sit beside it.
- It runs the adapters from the current worktree as `check` does.
- It scores each candidate with the `diff` adapter's `differ_bytes`, breaking ties by its optional `first_differ` (later is better).
- A candidate the guardrail scan refuses, or with no single marker, is not built.
- A round tries the baseline first, then every one-choice-changed candidate, then the rest of the space.
- Each group goes most likely first (with several workers, candidates are handed out in that order and finish in any).
- When the rest does not fit the block's budget, it is sampled instead (see [Sampling](#sampling)).
- A choice point whose alternatives all give the baseline's object is **inert**: it is frozen at its first alternative.
  - The freeze is a guess made at the baseline, so it is tried again wherever the code changes.
  - The first time a candidate gives an object the block has not seen, the block owes one retry per other alternative of every choice point then frozen.
  - A retry is that candidate with the one choice point set to the one alternative, and nothing else changed.
  - Owed retries are handed out before the next candidate of the rest of the space, in the order the objects appeared.
  - A retry that gives that candidate's object again leaves the choice point frozen.
  - A retry that gives anything else (another object, a build failure, a guardrail refusal) unfreezes the choice point for the rest of the block.
  - The candidates that vary an unfrozen choice point join the rest of the space, and the retries still owed for it are dropped.
  - A retry is a candidate like any other: it counts in `compiled` and toward the budget, the deadline and the plateau.
  - A choice point is not tried again against a candidate whose object the block has already seen.
- The round stops at the first exact match that uses only natural alternatives.
- A match that needs steering is kept while the rest of the block looks for a natural one.
- When the block ends without a natural match, the match with the fewest steering choices is reduced further.
  - Each steering choice is flipped to a natural alternative where the candidate still matches.
- The `winner` is written as plain C with a `/* fakematch: <why> */` comment appended to each line of each surviving steering alternative.

#### Likelihood from closeness and history

- Closeness to solved functions raises a likelihood.
- An alternative written as one of the first 3 matched functions [`similar`](#similar) lists is written has its likelihood multiplied by 1 plus that function's closeness.
- "Is written" means the same keywords and punctuation, any names and numbers, two tokens or more.
- That does not apply when every alternative of its choice point is so written.
- The candidates for those 3 are the tickets `ledger/matches.jsonl` names that are still matched.
- `search` reads those ticket files and no other, so its cost does not grow with the open tickets.
- Project history raises a likelihood too.
- At each round start the attempts ledger is read for the template rounds `verify` recorded on this compiler.
- Each time a kind fixed the ticket's latest category raises that kind's alternatives other than the first.
- No file holds the history.

### A block

- A round runs its candidates as one block, on worker threads.
- The candidates after the one-change sweep wait for its last result, which settles the inert choice points.
  - They do not wait once the round has no object identity: from the first diffed result without `function_sha256` (with hashing on the function's bytes), no choice point can be frozen, so every free worker takes the next candidate.
- Each worker drives one adapter process at a time in its own scratch folder.
- The scratch folder's file names are fixed and overwritten per candidate (an overwrite retries briefly on a file another process still holds).
- A worker takes its next candidate only when it is free.
- `search` starts the `build` and `diff` adapters without the host's shell.
- It falls back to the shell for a command that needs it.
  - A character the shell reads (`%VAR%`, `&&`, a redirection).
  - A program that is no executable file (a `.cmd` or `.bat` tool, a shell builtin).
- `check`, `verify`, and `link` keep the shell.
- An adapter run that takes longer than 10 times the median compile time is killed with every process it started, and counts as a build-fail.

### Sampling

- The block's budget is the compiles it is expected to fit: its compile rate over the one-change sweep, times the seconds its deadline leaves.
- A block served wholly from the cache has no rate, and tries the whole space.
- Sampling applies when the candidates left after the sweep, inert choice points frozen, outnumber the budget left.
  - It is judged again when a choice point is unfrozen, which then is free for the sampler, mutation and crossover.
  - Owed retries are handed out before the sampler's next pick.
- Then the tool picks them one at a time, each from every result in so far.
- Each alternative holds a belief that it helps.
  - It starts at the alternative's share of its choice point's likelihoods (history and closeness included).
  - A steering alternative counts 0.9 of a natural one, so at equal likelihood the natural one ranks above it.
  - The starting belief weighs 4 results.
  - A scored candidate moves the belief of each alternative it holds by how far its `differ_bytes` fall below the baseline's or rise above.
  - A candidate that does not build counts as the worst.
- The first pick is the likeliest untried candidate.
- After it a pick is Thompson sampling: one random draw from each belief, the highest draw of each choice point taken.
- At least 20 percent of the picks are exploratory instead.
  - They are uniform at random, never the candidate of every top-ranked alternative.
  - Of 8 such draws, the one holding the most pairs of alternatives no tried candidate held is taken.
  - A pair that only helps together is so reached when the likelihoods point away from it.
- With a budget under 100 compiles, the sampling opens with a pairwise covering sample.
  - It is candidates that, with the sweep's, hold every pair of alternatives of two choice points, likeliest first.
  - It is skipped when the alternatives make more than 4000 pairs.
- No candidate is picked twice, and each is built only from the template's alternatives.
- The random generator is seeded from the block constants, so with one worker the order is the same on every run.

### Learning across rounds

- At the end of a round the tool keeps each choice point's beliefs as likelihoods, in the ticket's search folder (`learned.json`).
- They are the starting beliefs above moved by that round's results.
- They are scaled so that the largest of a choice point is 1, and rounded to 6 places.
- **Floor:** no likelihood a round learned is kept below 0.01, so an alternative that hurt every round goes last and is still tried.
- **Frozen:** a choice point that is inert when the round ends learns nothing from that round.
  - Its entry holds the likelihoods it began the round with: what the last round learned, or the writer's.
  - Every candidate after the sweep holds its first alternative, so the results say nothing about that alternative.
- A choice point that was free learns from every candidate of the round.
- A choice point the next template **keeps** starts from those likelihoods in place of the writer's.
- **Reading:** a kept likelihood that is zero, negative, not a number, or not finite is read as the floor, 0.01.
  - So a `learned.json` an older tool wrote a zero into stops no search.
- A choice point is kept when it has the same label, and the same kind, alternatives, likelihoods, and steering tags as the writer wrote them.
- A choice point that is new or edited starts from its priors.
- A round that scored no baseline keeps the earlier ones.

### Mutation and crossover

- A later block of a template (a round on a ticket that already has a kept round) also builds candidates from the best distinct objects of the earlier block, up to 4.
- Those parents are carried by choice label and alternative text.
- A choice point or alternative that was rewritten takes its first alternative.
- **Mutation** changes 1 or 2 free choice points of one of them to another alternative the writer wrote.
- **Crossover** takes each free choice point's alternative from one of two of them.
- Both are built only from the template's alternatives, and never repeat a candidate.
- Both fall back to the sampling above when 24 draws find none new.
- A bandit shares the picks between the sampling, mutation, and crossover.
  - Each starts with a share of 2, 1, and 1 parts.
  - A sampler's share then follows its gain per pick.
  - The gain is how far its candidates brought the best `differ_bytes` down, as a share of the best at the time.
  - Recent picks count most.
  - Every sampler keeps at least 10 percent of the picks.
- A template's first block has no parents and only samples.
- A block that used parents adds `arm_picks` to `counts`.

### Slot pool

- Every search on this machine shares one pool of compile slots, `.decomp/slots/`, so concurrent writers never run more builds at once than the pool has slots.
- The pool has one slot per physical core.
  - The platform's count is used, or the logical count when the platform's call fails.
  - Or `workers` slots when that is set higher.
- A worker holds a slot only while its build runs.
- `<n>.slot` names the search holding slot n.
- Each running search keeps a heartbeat, `<name>.writer`, renewed every 2 seconds.
- A slot whose holder's heartbeat is gone or older than 30 seconds is reclaimed.
- The searches with a fresh heartbeat are the active writers.
- A search starts with the cores divided by the active writers as its worker count.
- A search holds no more than the slots divided by the active writers (rounded up) at once.

### Tuning

- A block changes its worker count as it runs, unless `workers` is set.
- The count stays between the floor and the search's share of the pool.
- The floor is half the starting count, at least 1.
- Every 2 seconds (the tuning tick) the block compares its unique compiles per second with the tick before.
  - The first judged tick adds a worker to try.
  - A gain above 5 percent adds another.
  - A loss above 10 percent, or a p95 compile time above 2 times the tick's median, takes one back.
  - In between it holds.
- A tick with fewer than 2 compiles per worker is judged together with the next.
- The tick after a cut only sets the new base.
- A count the block gave up is not tried again for 10 ticks.
- Workers above the count wait.
- `abort-buildfail` and the hang limit keep using the starting count.

### Reference compile

- Every 30 seconds the block recompiles its reference candidate, the baseline, in a folder of its own, holding a compile slot like any build.
- Its base is the median of the block's first 2 × workers compile times.
- When the block built nothing before it, the base is the first reference compile.
- Under batching a compile time is a call's time shared among its candidates, so the base is the first reference compile instead.
  - It is made as the block begins, and a failed one gives no base: the next that passes becomes it.
- A reference compile more than 30 percent over the base halves the worker count, down to the floor.
- It also raises `contention-or-throttle` in the [performance log](#performance-log).

### How a block ends

A block ends on the first of these that holds:

- `match`: a candidate matches exactly with natural alternatives only.
  - A block that ends another way while it holds a match that needs steering also reports `match`, with that match reduced.
- `abort-buildfail`: more than half of the first 2 × workers builds failed. Fix the template: the summary's `failure` and `build_failed` say what failed.
- `exhausted`: every candidate was tried, or more than 90 percent of the last 100 candidates repeated a source already tried.
  - A block that finished its last pass (see `deadline`) ends here.
  - It is reported only when no retry of a frozen choice point is owed (see [A round](#a-round)).
  - So every candidate was tried, or was left out by a freeze that held against every object the block found.
  - A block whose deadline or plateau comes with retries owed ends on that reason.
- `plateau`: the last 200 scored candidates, and no fewer than a quarter of all scored in the block, brought no new best score and no new object.
  - It is no new best score alone when the round has no object identity: see [Result cache](#result-cache).
- `deadline`: the block ran for 10 seconds and built 200 candidates, or reached its ceiling first.
  - The ceiling is the time since the ticket's last round ended on this machine (the model's latency), and never more than 60 seconds.
  - A block with the `budget` constant set also ends here once it built that many candidates.
  - The last pass: when the deadline comes with no more candidates left in the space than the block runs workers, the block does not end here.
  - It hands them out, waits for them, and ends `exhausted`, so it leaves no background search.
  - Owed retries count among the candidates left.
  - A last pass that brings a new retry or unfreezes a choice point does not build what that adds, and ends `deadline`.
  - Plateau and repeats do not end a last pass.
  - A match and a hung compile's kill still apply, so the overrun is the compile in hand plus the last pass, or the hang limit at most.
  - Under batching a worker starts no batch once the deadline has come, unless it is in the last pass.
  - So the overrun is one batch: its compiler call and the diffs of its candidates.

### Background search

- When a block ends on `plateau` or `deadline` with time left under the ceiling and candidates untried, `search` prints its summary, with `continues_s`.
- It leaves a detached process searching the same template on for that many seconds.
- That process builds only what the round has not tried.
- Its block freezes, retries and unfreezes by the same rule (see [A round](#a-round)), judged from the results the round already holds.
- It ends on a match, its time, or the end of the space.
- It is no attempt.
- It yields to foreground blocks.
  - No foreground search counts it as a writer.
  - It starts no build while any foreground search on this machine has a fresh heartbeat in the pool.
  - A block has its slots back within one compile, or within one batch under batching.
  - It starts no build once its time has come or it was stopped, whether it waits on the foreground or holds a slot: a build in hand runs to its end.
  - A search whose time ended while foreground searches were beating starts no build and ends with the line `ended: deadline, waited its whole budget on the foreground: <their names>, no build started`.
  - Its report then holds `waited_on_foreground: true`, and no other report holds that field.
  - Its `tried` is 0, so its log is kept (see below).
- Under batching it starts no batch once its time has come or it was stopped.
- The call that started it is the one exception: that call left the pool before it started the search.
- So a heartbeat still under its name is one it failed to remove, and the search does not wait on it.
- A call that cannot remove its own heartbeat as it leaves the pool does not fail.
  - It keeps a line with the heartbeat's name and the error.
  - The background search it then starts copies that line into its log, at its start.
- The next `search` call for the ticket stops it and reports it under `background`.
- A call that collected it and then prints no summary still prints the report.
  - It is one JSON line on standard output, `{"background": <its report>}`, the shape `search <id> --stop` prints.
  - This covers a refusal (a closed gate, an unreadable template, no choice point, a misspelt block constant, a forbidden steering alternative).
  - It also covers an error nothing caught.
  - The error message and the exit code are as they would be without the line.
  - The search's files are gone by then, so no later call could print the report.
  - `end`: how it ended: a block's end reason when it ended by itself, or one of the three below.
  - `stopped`: the call cut it short while it was working.
  - `killed`: it would not go within the stop's bound, or it was still alive after its budget plus that bound.
  - `error`: it died.
  - `error` (the field): only with `end: error`, the error's text, or that the process was gone and left no report.
  - `overrun`: `true`, only when it was still alive after its budget plus the stop's bound.
  - `ran_s`: the seconds from its start to its collection.
  - `budget_s`: the seconds it was given.
  - `tried`.
  - `waited_on_foreground`: `true`, only when the search started no build because foreground searches were beating until its time ended.
  - `best`: the fewest differing bytes, then the lowest seed, among the candidates it tried, named in the old template's choice codes.
- When `tried` is 0, the report also holds `log`.
  - The search's log is kept as `.decomp/search/<ticket id>/background.log`, in place of the last kept one.
  - A search that tried candidates keeps none.
- The kept log holds the search's own lines: when it started, when it was ready, which foreground searches it waited on, how it ended.
- The kept log holds any error the search died of: a `died of an error:` line, then the traceback of an error nothing caught.
- The kept log ends with a `collected:` line of what the collecting call saw.
  - It holds `ran_s` and `budget_s` as the report does.
  - It holds `died`: whether the search's process was gone, with no report written, before any kill.
- Its results join the kept round, so `--detail` serves them until a new round replaces it.
- When it found a match, the report holds `winner` and `natural`, and `verify --template-round` records that match.
  - That `winner` is `.decomp/search/<ticket id>/winner-background/<source file name>`.
- When the match is natural, the call searches nothing.
  - It prints the old template's summary with `end: match`, the `winner`, and `discarded` in the report.
  - It drops the new template and adds no attempt.
- `search <id> --stop` and `release` end it too.
- Stopping kills it with every process it started: its Job Object on Windows, its process tree's groups elsewhere.
- Stopping works only while its heartbeat file is fresh, since liveness is read from that file and never from a process signal.
- The kill is asked for at once.
- The stop then waits for the search's process to be gone, for no longer than 10 seconds from its start.
- A process still there then is killed once more, by its process tree.
- A search whose process is already gone is not killed: the stop reports it as `error`.
- The stop returns what the search had written.
- It inherits no standard handle, so the call that started it returns at once.
- Its output goes to `background/log`, which is removed with the folder when the search is collected, unless it is kept as above.

### Block constants

Each number above is a default.

- `"search"` in `.decomp/local.json` overrides any of them for this machine.
- `search` refuses any other key.
- `workers`: 0, the default, is the physical cores divided by the active writers.
- `cores`: 0 asks the platform.
- `slots`: 0 is the cores.
- `slot_heartbeat_s`: 2.
- `slot_stale_s`: 30.
- `background`: 1; 0 never leaves a background search.
- `deadline_s`: a fixed deadline in place of the floor and ceiling; 0 is off.
- `floor_s`, `floor_compiles`, `ceiling_s`, `plateau_compiles`, `plateau_frac`, `buildfail_frac`, `repeat_window`, `repeat_frac`, `hang_factor`.
- `hang_floor_s`: 5; no run is killed sooner.
- `hang_start_s`: 120; the limit until 2 × workers compiles are timed.
- `lock_retry_s`: 2.
- `budget`: the block's budget in compiles, in place of the measured one; 0, the default, is off.
- `seed`: 0; seeds the sampling's random generator.
- `probe_gain`: 0.05; the share by which a calibration probe's mode must be faster to be kept.
- `probe_runs`: 2; the builds a probe times of each mode, of which the fastest counts.
- `probe_min_chars`: 2000; the least body text, in characters, the single-function probe must be able to cut to run; an estimate, not measured.
- `probe_cost_frac`: 0.5; the share of the block's ceiling that the batching and resolved-compiler probes may cost together; 0 switches both off.
- `tune_s`: 2; the tuning tick; 0 keeps the starting worker count.
- `tune_gain`: 0.05.
- `tune_loss`: 0.1.
- `tune_spread`: 2.
- `reference_s`: 30; the reference compile's interval; 0 is never.

### Calibration probes

- With no kept answer for the ticket, `search` probes three faster ways to build before the first block.
- Each probe runs on the baseline.
- A probe is kept only if it is faster and byte-identical.
- Byte-identical means the same object file.
- Where `hashing` is `function`, and for the single-function build, it means the same function bytes.
- The function bytes are the `diff` adapter's `function_sha256`, or without it the diff's result, counts, and report together.
- Each probe writes one calibration record to the [performance log](#performance-log).
- The answers are kept in the result cache until something the cache key covers changes.
- Those are the source outside the target function, the `build_batch` or `build_resolve` command, or anything else the cache key covers.
- An answer reached under the cost bound is kept like any other, under the same key.
- The probes run again when the key changes, not when a later block has a longer ceiling.

#### The cost bound

- The batching and resolved-compiler probes of one calibration share one bound, in seconds.
- The bound is `probe_cost_frac` times the ceiling of the block the call is about to run.
- That ceiling is the time since the ticket's last round, never more than `ceiling_s`.
- Before each batching size and before the resolved-compiler probe, `search` predicts that step's cost.
- A step whose predicted cost, added to what the two probes have used, is over the bound is not run.
- The single-function probe and the double compile that settles the hashing are outside the bound.
- The reference time is one single build of the baseline.
- A batching size of n candidates is predicted at n times the best time per candidate so far, which starts at the reference time.
- The resolved-compiler probe is predicted at the reference time times one more than `probe_runs`.
- Diff runs are not predicted.
- The baseline's single build and its byte identity are taken once per calibration, and both probes use them.

#### Single-function build

- The candidate is built with the body of every other marked function cut away.
- A body is found with the lexer and the `@decomp` markers, with no C parser: the first brace pair after a marker.
- A cut body becomes `;` (an endless loop for a member function), and its line breaks stay.
- A function is left whole where that reading is not certain.
  - Something other than a function's head stands between marker and brace.
  - The braces do not close.
  - The body holds a preprocessor conditional.
- Unmarked functions stay whole.
- It is skipped when there is nothing to cut.
- It is skipped when the bodies it would cut hold fewer characters together than `probe_min_chars`.
- The time a cut saves follows the amount of code cut, whatever the unit's headers cost, so the build pair is not spent where it cannot win.
- The record's `reason` names the count.
- The default of 2,000 characters is an estimate and has not been measured.
- Changing which side of it a unit falls on probes again.
- The probe compares the baseline only, so a match found under this build is built once more as the full unit.
- When that does not hold, the build is dropped for the ticket and the block runs again on the full unit.
- Its results are cached apart from the full unit's.

#### Batching

- It needs a `build_batch` adapter (see [Adapters](#adapters)).
- One compiler call builds 4, then 8, then 16 copies of the baseline.
- A size is kept while every object equals the single build's and the time per candidate keeps falling.
- A size that changes the bytes drops batching.
- The first size that is not faster by `probe_gain` ends the probe.
- Under `function` hashing one diff run per size compares the last object of the batch with the single build's function bytes.
- A batch that changed the bytes of another position passes the probe; `check` and `verify` build singly, so no wrong match follows.
- Under `object` hashing every object's file hash is compared, with no diff run.
- A size that does not fit the [cost bound](#the-cost-bound) is not tried, and neither are the larger ones.
- The best size proven so far is kept, and the record's `reason` names the size not tried, its predicted cost and the bound.
- When the first size does not fit, the outcome is `skipped` and nothing is built for it.
- A worker then takes up to that many candidates at a time, builds the unseen ones in one call, and diffs each as before.
- A candidate whose object is missing after the call is a build-fail.
- It is skipped without the adapter.

#### Resolved compiler

- It needs a `build_resolve` adapter.
- It is skipped when its predicted cost does not fit what is left of the [cost bound](#the-cost-bound).
- The record's `reason` then holds the predicted cost and the bound.
- The probe runs the compiler from the argument list and environment the adapter hands over, with no adapter and no wrapper in between.
- It records `eligible` when that is faster and byte-identical.
- It is measured only: no block builds this way, because it departs from the wrapper rule, and adopting it needs an ADR.
- It is skipped without the adapter.

### Summary

The summary is one JSON line, capped at about 600 tokens, that never holds candidate source.

- `end`: why the block ended (see [How a block ends](#how-a-block-ends)).
- `best`: the closest candidate's `code` and `differ_bytes`, or `null` when none was scored.
- `window`: 7 lines of the best candidate's diff report (no match only).
  - When the `diff` adapter reports `first_differ`, the window is centred on the report line whose own offset is the greatest one not above it, with 3 lines of context each side.
  - Of several lines with that offset, the first in the report is the centre.
  - Without `first_differ`, with no line offset, or with every line offset above it, the window is the report's first lines.
  - Otherwise, or when no line holds it, it is the report's first lines.
  - A report line longer than 120 characters is cut inside that width and ends in ` ...`, so a line without the mark is whole.
  - When the report holds fewer than 2 lines, `notice` gains one line.
  - In full, that line starts with `no-instruction-diff:`, says the diff report holds no instruction diff, and says the fix is the `diff` adapter (see its contract under [Adapters](#adapters)).
  - Once the ticket has read it in full, the line is the name `no-instruction-diff` alone (see [Adapter notices](#adapter-notices)).
- `failure`: the end of the first failure log.
  - It is given when no candidate was scored, and on every `abort-buildfail` end, scored baseline or not.
- `build_failed`: only on an `abort-buildfail` end, one row per choice point with a one-change candidate that failed to build.
  - A row is `"<label>: <n> of <m> alternatives failed to build"`: `n` of the choice point's one-change candidates failed, `m` were tried.
  - Rows go most failures first, then by label, at most 8.
  - The key is absent when no one-change candidate failed.
  - The cap drops its rows after those of `window`, `next` and `effects`, and shortens `failure` last.
- `effects`: the choice points that change the score, at most 8, largest first, each with its alternatives' change in differing bytes against the baseline (`{"B": {"B1": -2}}`).
- `inert`: the choice points still frozen when the round ended, each as `"<label>: <n> of <m> objects"`.
  - `m` is the round's distinct objects, and `n` is how many of them the freeze was tried against and held, the baseline's included.
  - `n` is below `m` only when the block ended with retries owed.
  - A choice point is safe to leave out of the next round when `n` equals `m`, and is worth another round when it does not.
  - A choice point unfrozen during the block is not listed: it is a free choice point when the round ends.
- `next`: the next two closest candidates, each as the choices where it differs from the best, then its `differ_bytes`.
- `pairs`: at most 3 pairs of alternatives whose joint effect differs from the sum of their single effects, largest first, such as `B2+D2: -6 bytes`.
  - Negative means they help more together than apart.
  - It is an estimate over every scored candidate.
  - It is the mean `differ_bytes` of those holding both, less those holding only one, less those holding only the other, plus those holding neither.
  - It appears only when a pair shows one.
- `stop`: advice to stop.
  - It is given when every choice point is inert (no alternative changes the object) and every `inert` entry holds all of the round's objects.
  - It is given after 2 template rounds that brought no new best score, counted over the ticket's check trail from the round just ended back.
  - A round brings a new best score when it is lower in `differ_bytes` than every earlier attempt on the ticket, checks included.
  - Only the records after the ticket's last `bytes-match` record are read.
  - A round with no new best score adds one, and a round with one ends the count.
  - A `check` with no new best score is passed over, and a `check` with one ends the count.
  - A round that ends `match` carries no `stop`.
  - A repeat is no round here.
- `history`: one line of project history for the ticket's latest category, such as `decl-order fixed register-allocation 7 of 9 times on this compiler` (only when the ledger holds a template round for it).
  - A match by the baseline records no kind, so the history counts nothing for it.
- `counts`: the numbers of the round, listed below.
- `winner`: on a match, the path of the matching candidate as plain C with no macros: `.decomp/search/<ticket id>/winner/<source file name>`.
  - The next round of the ticket that matches replaces it.
- `continues_s`: only when the round left a background search running: the seconds it may run.
- `repeat`: `true`, only when the round is a repeat.
  - A repeat is a round where every candidate it tried was served from the result cache.
  - Nothing was built and nothing newly scored (`compiled` is 0), as when an unchanged template is run again.
  - A repeat is no attempt: it adds no record to the check trail, does not count towards the `stop` advice, and starts no background search.
  - A round that builds even one candidate is not a repeat.
- `background`: only when the call collected a background search: its report (see [Background search](#background-search)), with `log` when it tried nothing.
  - The cap never drops `background`.
  - The cap applies to the whole printed line, `background`, `repeat` and `continues_s` included: the other parts give way, in the order above.
  - The same holds for the summary a collected natural match prints.

#### Counts

- `space`: candidates in the template.
- `compiled`: built this round.
- `build_fail`.
- `guardrail`.
- `src_dedupe_hits`: candidates whose source was already seen this round, never built twice.
- `cache_hits`: candidates served from the result cache without building.
- `object_hits`: built, but the object or function bytes were already scored.
  - Under `object` hashing a hit skips the diff.
  - Under `function` hashing the diff adapter still runs on a hit, since the function's bytes are known only from its output; a hit then means only that those bytes were already scored.
- `unique_objects`: distinct objects scored.
- `hashing`: `object`, or `function` when the compiler's objects differ between two compiles of one source.
- `workers`: the count the block started with.
  - It is the cores divided by the active writers, unless `workers` is set.
  - At its first heartbeat the search counts the writers again.
  - A higher count becomes its starting count: `workers` is cut to the cores divided by it when above that, and the tuner's floor follows.
  - A lower count changes nothing, and neither does a block that ends before its first heartbeat.
  - A set `workers` is never cut.
- `wall_s`: the block's seconds: the time candidates were tried, without the calibration before it.
- `call_s`: the seconds of the whole `search` call, from its start to the summary.
  - It covers calibration, probes, and the block.
  - It is never smaller than `wall_s`.
  - It is the number to compare with what the writer waited.
- `collect_s`: the seconds of the call spent collecting the ticket's background search: stopping it and taking in its results.
  - It is part of `call_s`, so a call far longer than its block names this part when it was the long one.
  - It is near 0 when the ticket had none.
- `killed`: adapter runs killed as hung.
- `shell`: adapter runs that needed the shell.
- `single_function`: whether candidates were built as the single-function source.
- `batch`: candidates per compiler call; 1 is no batching.
- `writers_active`: searches running on this machine when the round started, this one included.
  - A higher count at the search's first heartbeat replaces it, so two searches started together report the same count.
  - A set `workers` still corrects `writers_active`.
- `slots`: the pool's size.
- `slots_reclaimed`: slots taken back from a search that stopped beating.
- A block that sampled adds these:
  - `budget`: the compiles the block was expected to fit.
    - It is an estimate made once, when sampling began, from the compile rate until then and the time the block had left.
    - The block does not end on the estimate, and `compiled` can pass it.
    - Only a `budget` set in the block constants ends the block.
  - `pairwise`: candidates of the covering sample.
  - `sampled`: picks after it.
  - `explored`: the exploratory ones among those.
- A later block adds `arm_picks`: the picks of each of `sample`, `mutate`, and `cross`.

### Result cache

- Scores are kept in `.decomp/search-cache.json`, on this machine only and never committed, across rounds and sessions.
- A key covers these:
  - The compiler.
  - The build and diff commands.
  - The tree's `tools/`.
  - The expected bytes.
  - The symbol map.
  - The headers beside the unit.
  - The candidate's source or object hash.
- At the start of a round with no kept answer, the tool compiles the baseline twice in two folders, a second apart.
- When the objects differ (a timestamp or a path) it hashes the function's bytes instead.
- The `diff` adapter may print `function_sha256` (a hash of the function's bytes under the relocation policy) beside `match` and `differ_bytes`.
- Without `function_sha256` only the source layers dedupe.
- The round then has no object identity.
  - `unique_objects` and `object_hits` are `null` (unknown, not zero) in the summary's `counts`.
  - `unique_objects` is `null` in the block's performance record.
  - No choice point is frozen as inert.
  - The `plateau` rule rests on the best score alone.
- The summary's `notice` list says so in one line.
- In full, that line starts with `no-object-identity:` and names `function_sha256`, the diff adapter, and `/decomp-setup`'s upgrade as the fix (a contract change).
- Once the ticket has read it in full, the line is the name `no-object-identity` alone (see [Adapter notices](#adapter-notices)).
- No identity is derived from the score or the report in its place.

### Not a match claim

- A `match` is a search result.
- The writer copies the winner into the unit and still passes `check`, `verify`, and the audit.

### Check trail

`.decomp/trail.jsonl` holds one JSON line per `check` run that is not [unchanged](#unchanged-check), and per template round.

- It is for this machine only: it is never committed, and every worktree of the checkout shares it.
- The committed ledger still gets one record per writer return, through `verify`.
- Fields: `unix`, `ticket`, `by` (`check` or `search`), `result`, `differ_bytes`, `category`.
- A `check` record also holds `fingerprint`, its [input fingerprint](#unchanged-check), and `report_sha256`, the hash of the diff report it left.
- A `check` record also holds `message`, the text printed after its JSON line (empty on `bytes-match` and `differ`), which an unchanged check prints again.
- A record without a `fingerprint` (an older tool's) never makes a check unchanged.
- A `check` records the `--category` it was given, `build-fail` when the build failed and none was given, and no category on a match.
- A template round records its best candidate's `result` and `differ_bytes`, and the category of the attempt before it.
- A run that exits 6, a refused `check` or `search`, an unchanged `check`, and a `search` round marked `repeat`, add nothing.

### Adapter notices

Two notices in the summary's `notice` list come from the `diff` adapter: `no-object-identity` and `no-instruction-diff`.

- Each has a full form and a name form.
- The full form is the sentence, starting with the name, and carrying the fix.
- The name form is the name alone: it means the notice stated earlier in the ticket still holds.
- The first round of a ticket in which a condition holds states its notice in full.
- A later round of the same ticket in which it holds names it.
- A round in which a condition does not hold clears that notice's record, so the next round that meets it states it in full.
- `release` clears both records with the ticket's other round state.
- Another ticket starts with no record, so it reads each sentence in full.
- A record is kept on this machine only, with the ticket's round state.
- A repeat round states by the same rule and changes no record.
- The summary of a collected background match follows the same rule.
- The summary cap never drops a notice, in either form.
- The speed notices are no part of this: each shows once per streak (see [Flags](#flags)).

### Performance log

`.decomp/perf.jsonl` holds one JSON line per search block and one per calibration.

- A calibration is the start-of-search double compile that tells whether objects repeat, or each [calibration probe](#calibration-probes).
- It is for this machine only: it is never committed, and every worktree of the checkout shares it.
- Timings are facts about this machine, so they go in neither `attempts.jsonl` nor `events.jsonl`.

#### Every record

- `kind`: `block` or `calibration`.
- `unix`.
- `ticket`.
- `compiler`.
- `wall_s`: the seconds of the block alone, or of the calibration alone.
- `t_ref_ms`: the median of the block's reference compiles.
  - Without one, it is the first passing compile of the block, or of the calibration.
  - Under batching it is always a single build's time, so `null` without a reference compile.

#### A probe's calibration record

- `probe`: `single-function`, `batching`, or `resolved-compiler`.
- `outcome`: `kept`, `dropped`, or `skipped`.
  - `eligible` stands in place of `kept` for the resolved compiler, which is never used.
- `reason`.
- A `skipped` record is written once per ticket, probe and reason: the log already holding one says the same.
  - A skip for another reason is written, and so is every record with another outcome.
- `t_ref_ms`: a build the usual way.
- `t_probe_ms`: the probed mode, per candidate.
- `identical`: where bytes were compared.
- For batching: `batch`, the size kept (1 for none), and `sizes_ms`, per candidate, by size tried.
- `predicted_s` and `bound_s`, for a probe cut short or skipped for cost.
  - `predicted_s` is what the two probes had used plus the predicted cost of the step that did not fit.
  - `bound_s` is the cost bound; the step did not run because `predicted_s` is above it.
- The double compile's record holds no `probe`.

#### A block record

- Every number is rounded where it is written: milliseconds to 2 places, seconds and shares to 3.
  - That covers the median and p95 compile times.
- `unit`, `round`, `block`.
- `repeat`: `true` on the record of a repeat, a round served wholly from the result cache; a counted round's record has no such field.
  - A repeat's `round` is the number of the last counted round, the one it repeated.
  - A repeat takes a `block` number like any block, and its `model_latency_s` is as measured.
  - A repeat does not write the ticket's round-end time, so the next round's `model_latency_s` runs from the last counted round.
- `call_s`: the seconds of the whole `search` call up to this record, calibration included.
  - It is never smaller than `wall_s`.
  - It is a little under the summary's `call_s`, which is taken at the call's end.
- `collect_s`: the seconds of the call spent collecting the ticket's background search, as in the summary.
- `workers_min`, `workers_max`, `workers_end`, `workers_floor`.
- `starved_frac`: the share of the block's time the pool could give it fewer slots than its floor.
- `t_ref_base_ms` and `t_ref_max_ms`: the reference compile's base and its slowest run, when one ran.
- `expanded`, `compiled`, `unique_objects`, `build_fail`, `killed`, `src_dedupe_hits`.
- `t_compile_p50_ms`, `t_compile_p95_ms`.
- `stage_ms`: totals for `expand`, `write`, `compile`, `compare`, `score`.
  - `compare` is the diff adapter run.
  - `score` is the scoring in the tool's own process.
- `idle_frac`: the share of the workers' time spent waiting for a candidate, counted up to the moment the block's last candidate was handed to a worker.
  - The wait for the sweep's results is part of it.
  - That wait is absent when the round has no object identity.
- `best_score_start`: the `differ_bytes` of the ticket's latest attempt before the block, from the check trail; `null` without one.
- `best_score_end`: the `differ_bytes` of this block's own best candidate; `null` when none was scored.
  - It is the block's best, not the ticket's, so it can be worse than `best_score_start`.
- `t_to_best_s`, `end_reason`, `model_latency_s`, `writers_active`.
  - `writers_active` is the corrected count (see the summary's `writers_active`).
- The `flags` it raised and those it `shown`.
- `unique_objects` is `null` when the round had no object identity (see [Result cache](#result-cache)).

#### Flags

- Flags compare a block with the earlier blocks of its own unit, taken from the last 20 block records of the same compiler: another unit's headers say nothing about this one's speed.
- `slow-compile`: raised when compiles per worker-second are down 30 percent or more against the median of those blocks, once 3 exist, so a unit's first blocks raise nothing.
  - A block that killed one or more compiles raises no `slow-compile`: a hang is not a slow machine.
  - In the streak such a block is passed over, like a block that could not measure.
  - Its rate is left out of the medians later blocks are compared with.
  - The other flags are unchanged.
- The next three read the block alone.
- `io-jitter`: its p95 compile time is above 3 times its own median compile time.
- `expander-starved`: `idle_frac` is above 20 percent.
  - Idle time after the last candidate was handed out does not count, so a small space that ends `exhausted` raises nothing.
- `scorer-bound`: the diff adapter run and scoring together, `compare` plus `score`, are above 20 percent of stage time.
- A block that built fewer than 2 candidates per worker raises none of these four.
- `contention-or-throttle`: raised when a reference compile ran more than 30 percent over the block's base.
  - It is also raised when the block's `t_ref_ms` is 30 percent or more over the median of the earlier blocks of the same unit among those 20, once 3 exist.
- `starved-by-writers`: raised when `starved_frac` is above one half.
- Every raised flag is logged.
- A flag raised in 3 blocks in a row is shown to the user once per streak, in the search summary's `notice` list.
  - A streak counts the earlier blocks of the same compiler and the same unit; a block of another unit is passed over.
  - For the four measured flags, a block that built fewer than 2 candidates per worker is passed over too: it neither adds to the streak nor ends it.
  - The tuner's flags count every block of the unit.
  - A block that could have raised the flag and did not ends the streak.
- A shown flag comes with its measured cost and the fix only the user can make, where there is one.
- The `no-object-identity` line (see [Result cache](#result-cache)) is no flag: it is shown in every round it holds, in full or by name (see [Adapter notices](#adapter-notices)).

### The gate

`decomp.py` decides from the ticket's tier and its check trail whether template search is open.

- `check` reports it as `search_open`, with `search_reason`.
- `search` refuses with that reason while it is closed.

The first rule below that applies decides:

1. Closed when `template_search` is false in `decomp.json`.
2. Closed for a TINY ticket.
3. Closed before the ticket's first `check` on this machine, and when the latest `check` matched.
4. Closed when the ticket's latest `check` made a [flag claim](#flag-claim): its source matches under an alternate, which no template fixes.
5. Closed when the latest trail record's category is `reference-gap`, `data-layout`, `calling-convention`, `optimization`, `unit-order`, or `build-fail`: these need a stop or a report, which no template fixes.
6. Open when that category is `register-allocation`, `statement-order`, or `expression-shape`.
7. Open after 3 attempts with no fall in `differ_bytes`: none of the ticket's last 3 trail records is lower than the first of them, and the latest holds a count.
8. Closed otherwise.

## Change flow

Every change to a path a tag freezes (a contract change, a skill upgrade, an inventory redo, a new edition) takes these steps, in this order. The tag moves only after the change has been measured:

1. Make the change on a `c/<slug>` branch from the integration branch tip.
2. Run `python tools/decomp.py revalidate --candidate c/<slug>` and show the user the result.
   - The candidate's own tool, adapters, manifest, and contract judge it, and nothing is recorded.
   - Regressions inform the user's go-ahead and do not block it: a corrected flag breaks matches on purpose.
   - On exit 6, run it again on a machine that can build every matched ticket.
3. On the user's go-ahead, merge the candidate into the integration branch and move the tag that freezes the changed paths. Without it, delete the branch: nothing else changed.
4. Run a plain `python tools/decomp.py revalidate` on the integration branch. It records `revalidated` and `regressed`.

## Target editions

`toolchain.json`'s `target` lists the accepted editions, the probes that recognise one without a whole-file hash, and the editions known to be wrong. `doctor` tries, in order:

1. A whole-file SHA-256 (and size) equal to an accepted edition's: pass.
2. A whole-file SHA-256 equal to a known-wrong edition's: fail, printing its name and its message.
3. The probes. Each is a file offset, a length, and the SHA-256 of that range: never target bytes, never a virtual address.
   - Offsets are into the target file as it sits on disk.
   - So when the product ships its code compressed or encrypted, the contract's target is the unpacked image.
   - An edition that declares `probes_needed` is accepted when at least that many probes match.
4. Otherwise fail, printing how many probes matched out of how many.

- An edition's `differs` lists the functions it holds differently from `expected/`, each by address, or by key where an address names more than one.
- A `target` holding only `sha256` and `size` is one accepted edition.

## Adapters

`/decomp-setup` writes these for the project's format and toolchain.

- Each is a command in `decomp.json`, run from a worktree root, with `{placeholders}` filled from the ticket.
- Adapters are run only through `decomp.py` (`inventory`, `disasm`, `alternates`, `refs`, `twins`, `similar`, `dossier`, `link`, and the commands that build and diff), never directly: that is what gives each one its environment.
- Every command also gets `{tools}` (the `tools/` folder of the tree being built) and `{python}` (the interpreter running `decomp.py`).
- A brace that is not a placeholder stays as written.
- `decomp.py` gives each one the target's path as `DECOMP_TARGET`.
- `decomp.py` gives each one each tool's folder as `DECOMP_TOOL_<NAME>` (the tool's `name` in `toolchain.json`, upper-cased).
- An adapter holds no absolute path and no lookup of `.decomp/local.json`.

- **inventory**: reads the target, writes `inventory.json` and `expected/`, and seeds `symbols.json` with what the target itself proves (exports, imports, any symbols present).
  - Shape: `{"units": [{"id", "source", "start", "end", "evidence"}], "functions": [{"address", "size", "unit", "scope", "offset", "evidence"}]}`.
  - `offset` is the file offset of the function's first byte in the target as it sits on disk, which `link` places it by.
  - A unit is linked from source only when each of its in-scope functions has an `offset`.
  - A function may add `key` (see Units and ids).
  - A function may add `expected` (its expected file, when not `expected/<key>.bin`).
  - `scope` is `in`, `library`, `compiler`, `asm-origin`, or `excluded`.
  - `size` follows the tier rule.
- **build** (`{source}`, `{unit}`, `{obj}`, `{compiler}`, `{alternate}`): compiles one unit with the contract's compiler and flags.
  - `{compiler}` is the tool name from `toolchain.json` that builds this unit: `decomp.json`'s `compiler`, or the unit's entry in `unit_compilers`.
  - `{alternate}` is empty, or the name of an [alternate flag set](#alternate-flag-sets).
  - Empty: build with the contract's flags, as without the placeholder.
  - A name: build with that set's flags in place of the unit's. A set with no `flags` keeps the unit's.
  - Only `alternates`, the trial of a [flag claim](#flag-claim), [`verify --alternate`](#verify), and a unit the contract's [`unit_alternates`](#unit-alternates) names pass a name. The last passes it in every build of that unit.
  - Under a name, `{compiler}` is the set's compiler where it names one.
  - Given a name, it also prints one JSON line on stdout once the build succeeds: `{"alternate": "<name>", "flags": "<the set's flags it built with>"}`, `flags` only where the set has them. It fails on a name it does not know.
  - Exit nonzero on failure, errors on stderr.
- **build_batch** (optional; `{sources}`, `{objdir}`, `{unit}`, `{compiler}`): compiles several candidates of one unit in one compiler call, with the same compiler and flags as `build`.
  - `{sources}` is the candidates' paths, each in double quotes, separated by spaces.
  - The sources sit in one folder and are named `<unit source stem>.<n><suffix>`, so take the unit from `{unit}`, never from a file name.
  - Each object goes to `{objdir}/<source file name with its suffix replaced by .obj>`.
  - A source that fails leaves no object; exit nonzero when any fails.
  - Only `search` uses it, and only after its probe showed it faster and byte-identical.
- **build_resolve** (optional; `{unit}`, `{compiler}`): prints one JSON line, `{"argv": [...], "env": {...}}`.
  - The line holds the argument list that compiles one unit as `build` does, with `{source}` and `{obj}` left in it for the candidate's paths.
  - The line holds the variables to lay over the tools' environment.
  - Only `search`'s resolved-compiler probe uses it.
- **diff** (`{obj}`, `{expected}`, `{id}`, `{source}`, `{report}`, `{symbols}`): finds the function after the `@decomp {id}` marker in the object.
  - It compares the function to the expected bytes under the contract's relocation policy.
  - It writes a readable instruction diff to `{report}`.
  - It prints `{"match": true|false, "differ_bytes": N}` on stdout (and may add `function_sha256`, see [Result cache](#result-cache)).
  - `{symbols}` is the path of the symbol map in the tree being built.
  - The JSON may also carry `first_differ`, the byte offset of the first difference (optional, a non-negative integer).
  - `search` uses `first_differ` to break ties and to place the diff window, and everything else ignores it.
  - The report holds one line per instruction, each leading with its offset in the function as a whole number (hex, `0x` optional, or decimal), on 32-bit and 64-bit targets alike.
  - Only the number a line leads with is its offset: after nothing but white space and punctuation (a diff mark, `+`, `0x`, a bracket). No other number on the line is read, and a line led by a word has none.
  - `0x` makes the reading certain. Without it the report is read as hex when any line's offset holds a hex letter, and as decimal otherwise.
  - `first_differ` may fall inside an instruction, such as in an operand or a displacement.
  - A report that prints both sides of a differing instruction may give both lines the same offset.
  - A disassembler prints 8-digit or 16-digit addresses by target, so an adapter that parses its output reads both widths.
  - A report of a header line alone is a fault in the adapter.
  - `first_differ` and `function_sha256` stay optional where the contract does not allow template search.
  - Where it does, `/decomp-setup` writes an adapter that prints both, and its pipeline check proves it.
- **disasm** (`{expected}`, `{address}`): prints the original function's disassembly.
  - `decomp.py disasm <id>` fills the placeholders from the ticket.
- **reference** (optional; `{expected}`, `{address}`): says what one original function refers to. Everything that depends on the architecture or the format in this lives here.
  - It prints one JSON object on one line: `{"masked_sha256": "<64 hex digits>", "masked_bytes": "<hex>", "references": [{"offset": 1, "kind": "call", "target": "0x00412340"}]}`.
  - `masked_sha256` is the lower-case SHA-256 of the function's bytes with every operand that encodes another symbol's address zeroed. An operand is what the [default relocation policy](#default-relocation-policy) calls one: only its bits are zeroed.
  - `masked_bytes` is those same bytes in hex, all of the function's, which [`similar`](#similar) compares.
  - `references` lists those operands in order of `offset`, and is empty when the function has none.
  - `offset` is the operand's byte offset in the function, a whole number.
  - `kind` is `call`, `jump`, or `data`.
  - `target` is the address the operand refers to, resolved (never a displacement), written the way `inventory.json` writes an address.
  - A reference may add `text`, a JSON string, where its target holds a string. [`dossier`](#dossier) shows it for `data` references. An adapter that never prints it passes the pipeline check.
  - The [twin index](#twins) keeps the text with the reference, so an adapter that starts to print it needs the index built again.
  - Exit nonzero on failure.
- **link** (`{plan}`, `{out}`): links one whole file with the contract's linker and linker flags and writes it to `{out}`.
  - `{plan}` is a JSON file: `{"objects": [{"unit", "source", "obj", "functions": [{"id", "address", "offset", "size"}]}], "blocks": [{"offset", "size"}], "output"}`.
  - Each object is a unit built by the `build` adapter, whose functions go at their file offsets.
  - Each block is a range of the target file, at `DECOMP_TARGET`, copied to the same offset.
  - Together they cover every byte of the target once.
  - Exit nonzero on failure.
  - Where the format or linker cannot place raw blocks at fixed offsets or reproduce the file's headers, there is no `link` adapter.
  - In that case `decomp.json`'s `link_unavailable` holds the reason, with its evidence in the contract.

- Every adapter and banner command invokes a tool through the one wrapper in `tools/`, which owns the environment, path conversion, and any compatibility layer.
- The one run outside the wrapper is `search`'s resolved-compiler probe, a measurement nothing is scored from.
- `decomp.py` reads a tool's output in whatever encoding the tool writes, so an adapter never depends on the host's.

## Symbol map

`symbols.json` is one JSON object. The tool passes its path to the `diff` adapter, and reads it only to name the references of a [`dossier`](#dossier). These are the conventions the adapter and `decomp-reference` share:

- **Global symbol**: its name as the object file spells it, to its address in the original: `{"_memcpy": "0x00412340"}`. An address is written the way `inventory.json` writes it, prefix included.
- **Symbol private to a unit** (a `static`, a compiler-generated label): `<unit>:<name>`, so two units' statics of the same name do not collide: `{"u0007:helper": "0x00418A10"}`.
- **Section of a unit**: `<unit>:<section>`, the address where this unit's part of that section sits in the original: `{"u0007:.rodata": "0x0051A2C0"}`. A relocation against a section symbol plus an addend resolves through it.
- **Base symbol**: an address the format's relocations are relative to (`_gp`, `_SDA_BASE_`) is an entry like any other.

## Default relocation policy

The `diff` adapter applies this unless the contract names a departure with its ADR.

- An **operand** here is the bits one relocation fills.
- On some architectures it is a whole address field.
- On others it is a bit-field inside one or two instructions (a high and low half, a branch displacement, an offset from a base register).
- The adapter computes what those bits would hold from the relocation's type and the symbol's address in the map, and compares that.

A relocated operand is never a free pass:

- **Excluded only when proven.** A relocated operand is left out of the byte comparison only when the relocation's symbol resolves, through the symbol map or through another function matched in the same object, to the address the original's operand refers to.
- **Unresolved symbol.** A symbol that resolves through neither makes the result `differ`. The report names the symbol.
- **Wrong target.** A symbol that resolves to another address than the original holds makes the result `differ`. The report gives the offset, the symbol, the address it resolves to, and the address the original holds.
- **One tolerance.** A string or floating-point literal whose bytes are identical at both addresses compares equal: which pooled copy the linker keeps is not decided by the source.
- **Exact extent.** The compiled function's extent equals the ticket's size, and every byte after it is padding. A candidate longer than the original never matches on a prefix.
