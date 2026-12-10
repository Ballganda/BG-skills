## What it does

`decomp-setup` starts a byte-for-byte decompilation project. It takes a target binary and produces three things: a private git repo, a **contract** (`DECOMP.md`), and the tooling that enforces it. The contract fixes the target, the exact compiler and flags, the scope, the matching policies, and the models for each size tier. It has to be complete enough that every later agent can work from it without asking you a question.

It reconstructs nothing. No function is decompiled during setup. The run ends when a pipeline check proves the tooling can build, compare, and refuse a cheat, and the `decomp-setup` tag freezes the result. Run on a project that already exists, it does a different job: it upgrades that project to the current skills, and runs none of the setup steps again.

## When to reach for it

You invoke this by typing `/decomp-setup`, and the agent won't reach for it on its own. Give it the path to a target binary, or to an existing decomp project.

| You have… | What it does |
| --- | --- |
| A binary and no decomp project yet | Sets up a new project, through to the frozen contract |
| A project set up by an older version of the skills | Upgrades it as a contract change, measured before the tag moves |
| A project that wants a different flag, scope, or accepted edition | Changes the contract, on your request only, through the same measured flow |
| A new machine for an existing project | Nothing to change: it provisions the recorded toolchain and checks it |

To turn a set-up project into tickets, use [decomp-start](./decomp-start.md). To work the tickets, use [decomp-run](./decomp-run.md).

## Prerequisites

- **The target binary**, on this machine. It stays where it is: the contract records its hash and size, and a never-committed `.decomp/local.json` records its path.
- **Python 3**, for the project tool `tools/decomp.py`, which the skill copies into the project.
- **A private remote, if any.** The project starts with no remote. You can name an existing, empty folder for the project, if it holds nothing else; an existing remote must be private. Nothing from the target, its bytes, or the reconstructed source ever goes into a public repo.
- **Host prerequisites the contract names**, such as an archive tool or a compatibility layer. You install these; the tool checks their versions.

## The contract

The contract is the whole point of setup. It is grilled with you heading by heading, but you are usually not the one who knows the compiler. Setup first lists the compilers, linkers, SDKs, and analysis tools installed on this machine, and hands that list to a background subagent that runs [decomp-identify](./decomp-identify.md) on the binary. While it runs, the grilling covers the headings tagged `[independent]`, and each heading is tagged in the contract so you can see which ones wait for identify. Toolchain questions then arrive with a recommendation, its evidence, and a confidence. A low-confidence identification stays open until a probe or you settle it. Every hard-to-reverse decision (scope, a relocation policy departure, the fakematch rule, an accepted edition) gets an ADR.

The contract also holds three optional lists of regexes, each entry with its reason, for what your own decompiler and tools leave behind. **Leftover patterns** refuse the identifiers they invent, **comment-ban patterns** refuse tool, model and decompiler names in comments, and **placeholder patterns** count names such as ones made from an address as debt. Setup asks which tools you used and proposes entries from what you name, and you decide each one. The tool has no entry of its own: a spelling one decompiler invents can be a real type name under another compiler. A list you leave out switches its rule off.

It can also list **alternates**: the other flag sets, or other compilers, that the evidence did not rule out, each with a name and its evidence. You decide each entry, and `None` is a fine answer. The `build` adapter can then build under any of them by name, while every build that counts still uses the contract's own flags. When a unit's parked flag claims convince you, you accept that unit's flags here: the change goes through the same candidate flow as any other, with the claims shown as the evidence and an ADR, and the contract then names the alternate for that unit (`unit_alternates`). Every match of that unit is rebuilt under the new flags first, and one whose bytes now differ is reported as a regression. A unit that has both claims and matches is a suspect boundary, since a unit has one flag set: its revision in [decomp-spec-gen](./decomp-spec-gen.md) comes first. A claim against an alternate you did not accept stays parked.

The contract is done when a writer could start any ticket, and a coordinator could pick, escalate, and verify, without asking you a single question.

## Provisioning and the pipeline check

Every tool the contract names is pinned in a frozen `toolchain.json`: its exact version banner, the files a build needs, and where it came from. For each missing tool you choose who installs it:

- **You install it**, and the manifest records where.
- **The agent downloads and unpacks it** into the project, after you approve the exact files and sources. Size and SHA-256 are checked on every download.

`decomp.py doctor` then has to pass. It checks the target's edition, each host prerequisite, and each tool's files and banner, and the tool runs it before every build or comparison afterwards. Exit 6 always means the machine differs from the contract, never the source. `doctor` also prints the contract's two codegen rules as `decomp.json` holds them, `template search: allowed` or `not allowed` and `fakematch: forbidden` or `allowed`, so the tool can enforce them. The contract itself records nothing about this machine's current state, such as what is installed, logged in, or missing: that comes from `doctor` and the tool at run time, because a frozen contract would go stale on it.

The `diff` adapter writes a report with one line per instruction, on 32-bit and 64-bit targets alike (a disassembler prints 8-digit or 16-digit addresses by target). It may also print two fields that only template search reads: `first_differ`, the byte offset of its first difference, which breaks ties between equally close candidates and centres the diff window, and `function_sha256`, a hash of the function's bytes, which lets search skip candidates that compile to the same code and freeze choices that change nothing. Where your contract allows template search, setup writes an adapter that prints both. Where it does not, both stay optional.

A project may also have a **reference adapter**. For one function it prints a hash of the bytes with every address operand zeroed, and the list of calls, jumps and data references with their offsets and targets. A reference may also carry the text of a target that is a string, which `decomp.py dossier` shows; an adapter without it behaves the same otherwise. Everything about it that depends on your architecture stays inside the adapter. Setup writes one where the format's disassembler can supply it, and the pipeline check then proves it with `decomp.py refs`, on one function with a reference already read from its disassembly. It is optional: without it, nothing behaves differently.

Where the contract lists alternates, the pipeline check builds one known function under each with `decomp.py alternates`. The adapter has to answer with the name and the flags it used, so one that ignores the name fails the box, with the alternate named.

The pipeline check proves the system works before anything depends on it, in a throwaway clone so nothing reaches the real records. A stub function has to build and match its own bytes, and differ from a real function. Where template search is allowed, one more box checks that differing build: the diff result has to carry both fields, and the report has to hold more than its header line. The scan has to refuse inline assembly, an unlisted pragma, and the other hidden-directive forms. The inventory has to account for the target's code. A link made from raw blocks alone has to reproduce the original's hash. Where the format cannot be linked whole, the contract records why instead.

## Common questions

**These skills used to be in `in-progress/`. Where are they now?**

`engineering/`. The decomp skills graduated out of the beta bucket and now ship in the plugin with the rest of the promoted set, so they no longer need an individual install.

**My project was set up with older skills. How do I bring it up to date?**

Run `/decomp-setup` on the project folder. It diffs the project's `tools/decomp.py` against the skill's copy; identical means current, and it stops. A difference means an upgrade: a fresh copy of the tool and whatever contract files the newer skills require (the manifest, rewired adapters, the link adapter, the machine-readable template-search and fakematch keys, read from an old contract's permuter line, and, where template search is allowed, a diff adapter that serves it), on a `c/<slug>` branch with an ADR, with the pipeline check run again. The upgrade keeps every decision the contract already made: same compiler, flags, scope, and policies. It offers you three new things to decide, whether to add the reference adapter, the three pattern lists, and the alternate flag sets, and a project that leaves them out behaves as before. The per-unit choice of an alternate is never offered at upgrade: only a unit's accepted flag claims add it, and a project without it builds every unit as before. A function matched before a list was added stays matched: `revalidate` reports what it trips as `legacy` debt. You are the only trigger. No other skill compares the copies or warns you.

**A template round's summary says `no-object-identity` (object dedupe is off) or `no-instruction-diff` (the diff report holds no instruction diff). What do I do?**

Run `/decomp-setup` on the project. Those two notice lines, `no-object-identity` and `no-instruction-diff`, are the signs that the project's diff adapter predates what template search needs: it prints no `function_sha256`, or its report is a header line only (typically an adapter that reads 8-digit addresses on a 64-bit target, where the disassembler prints 16). The upgrade rewrites the adapter as a contract change with its ADR, and the pipeline check proves the result. Search still runs without the fix, but it retries candidates that compile to the same code and shows you no diff to plan the next template on.

**I want to change a flag (or the scope) after tickets exist. Will that wipe my matches?**

No change lands unmeasured. The change goes on a candidate branch, and `revalidate --candidate` rebuilds every matched ticket with the candidate's own tool and contract, recording nothing. You see the regressions before you decide, and the tag moves only on your go-ahead. A regression doesn't block the change, because a corrected flag can break matches on purpose. The plain `revalidate` after the merge records what broke.

**My target can't be linked back into a whole binary. Is setup blocked?**

No. Where the format or linker cannot place raw blocks at fixed offsets or reproduce the headers, the project gets no `link` adapter, and the contract records the reason and its evidence. Per-function matching works the same. There is no patched-original fallback.

**I have a second copy of the product, a store re-release. Can it be used?**

If its code is the same, the contract can accept it as another edition, recognised by hashes of chosen byte ranges. Any function it holds differently is listed, and those tickets can't be verified on that edition. An edition known to be wrong gets a message instead, telling whoever holds it what to do. Adding either one later is a contract change.

**Which kind of model does its subagent run on?**

The default: the identify subagent runs on the Hard model (the top model by default), because inferring a toolchain from evidence is a judgment the whole project depends on. It follows the Toolchain identification row of the models doc [bg-setup](./bg-setup.md) writes. Change the row, and every dispatch of that kind follows.

## It's working if

- No source is written during setup, and the run ends by telling you to run `/decomp-start`.
- Compiler and flag questions come with evidence and a confidence from the identification, not a request for you to know them.
- You approve exact download sources and hashes before anything is fetched.
- `DECOMP.md` lists every pipeline check box with the command that ran it, its output, and a Unix time.
- Where template search is allowed, a template round's summary shows several diff lines in its window, and no notice about object identity or an empty diff report.
- A second `/decomp-setup` on the same, current project says it is current and changes nothing.

## Where it fits

`decomp-setup` is the run-once setup at the head of the decomp chain:

```txt
decomp-setup → decomp-start → decomp-run
```

Its neighbours are [decomp-identify](./decomp-identify.md), which it starts to find the compiler from the binary, and [decomp-start](./decomp-start.md), which reads the frozen contract to build the inventory and tickets. The rules the contract serves live in [decomp-standards](./decomp-standards.md). [skill-map](./skill-map.md) is the router over the whole set.
