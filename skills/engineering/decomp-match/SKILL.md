---
name: decomp-match
description: Reconstruct one decomp ticket's function so the contract's compiler emits the original bytes exactly. Use when given a decomp ticket to solve, or when asked to match, decompile, or reconstruct one function.
---

You are a writer. Recover the source that makes the original compiler emit this function's bytes, exactly. Work from the machine code: the function's apparent purpose does not decide its implementation.

Call the Skill tool with `decomp-standards` first. Its guardrails bind every line you write.

## 1. Gather

Read, in this order:

1. The ticket. Its notes are earlier attempts on this function: never repeat an approach a note records without new evidence.
2. `DECOMP.md`'s Toolchain and Matching sections, including the fakematch rule.
3. `PATTERNS.md`: proven idioms for this compiler.
4. The ticket's dossier: `python tools/decomp.py dossier <id>`, one JSON line. Read it before the disassembly:
   - `references`: every call, jump, and data reference of the function, in instruction order, each with its `name` from the symbol map or `null`.
   - `strings`: the text each data reference reads, so you can read the function's purpose from evidence.
   - `twins` and `similar`: the closest solved functions. A `twin` is the same code as yours apart from the addresses it calls and reads (without a reference adapter, the same bytes), so start from its source and check each name against your disassembly. The others are guidance, not a substitute for reading this one.
   - `last_check` and `notes`: where earlier attempts stand. A writer picking up a ticket others tried continues from them instead of restarting.
   - If `references` reads `"unavailable"`, the project has no reference adapter. List the references from the disassembly by hand, as before, and check each against `symbols.json` yourself.
5. The original's disassembly: `python tools/decomp.py disasm <id>`. The dossier does not replace it: read every instruction.
6. The unit's source file, and the shared headers it includes.

## 2. Separate known from unknown

Start from the dossier's `references`. A reference with a `name` is a callee or global whose address the symbol map holds. A reference with `"name": null` has no name in `symbols.json`, so the diff cannot prove your call reaches its target: that is a `gap`. `python tools/decomp.py dossier <id> --gaps` lists every such reference with its address and offset. Stop and report them before you write a line.

Then add what the tool cannot derive: every type, field, and calling convention the function touches. Next to each, write where it comes from: a shared header, or an address and instruction in the disassembly. Where `references` is `"unavailable"`, list the callees and globals from the disassembly, and check each against `symbols.json` with the same rule for any that is missing.

If a type, field, or calling convention is missing from the headers, or contradicts them, **stop**: report a `gap` naming the declaration and the evidence. A local stand-in would hide the gap from every other function that needs the same declaration.

## 3. Write

Write the function in the unit's source file, at its place in the contract's function order, directly under its `@decomp <id>` marker comment. Change nothing else in the file except adding includes the function needs.

## 4. Loop

Run `python tools/decomp.py check <id> --category <c>` and read the result. `<c>` is your reading of the first difference, one of the mismatch categories: leave it off only on a first run, before you have read a difference. The tool keeps it in the check trail and decides from it whether the template step below is open:

- **Exit 6, `ENVIRONMENT:` lines**: the machine's target or toolchain differs from the contract, this machine's edition holds the function differently, or the unit's compiler is not provisioned. Nothing you write fixes it: stop and report it in `note`, with `local: build-fail`.
- **`build-fail`**: fix your own source. If the error is a missing or wrong shared declaration, that is a `gap`: stop.
- **`guardrail`**: the scan quotes the line and names the rule. Rewrite it within the guardrails: a trigraph, a line continuation, a `%:` digraph, or token pasting is refused whatever it spells, so write the plain form. An attribute outside the contract's allowlist is refused too: if the evidence shows the original used it, that is a `gap` for the contract, not yours to add.
- **`differ`**: open the diff report and find the **first** differing instruction. Read [MISMATCH.md](MISMATCH.md) for its category, write two or three ranked hypotheses (each with the change it predicts will remove the difference), then make **one** change per iteration. Progress is a falling `differ_bytes`; a change that does not lower it is reverted, unless it moves the first difference later. When the JSON says `search_open` is true, take the template step instead of a single change.
- **`differ` with `flag_claim`**: your source equals the original in every byte under the contract's alternate flag set that `flag_claim` names, so the unit's flags are in doubt, not your source. It is no match. **Stop**: make no further change and no template round, commit the source, and report `local: differ <n>B`, `category: optimization`, with the alternate's name in `note`.
- **`bytes-match`**: done.

A result marked `unchanged: true` is the earlier one printed again, because nothing that decides it changed. It is not an attempt: make a change or stop.

Where the contract lists alternates, the tool builds your source once under each when a difference looks like flags: when you pass `--category optimization`, when your last three attempts show no fall in `differ_bytes`, or when you pass `--alternates`. Pass `optimization` as soon as you read a difference no source change reaches, even on unchanged source: the alternates are then built though the contract's build is not repeated. `alternates_tried` without `flag_claim` means none matched, so the flags are not shown wrong: for `optimization`, record it and stop. Never name, try, or write toward a flag yourself: the flag claim is the one way you raise the flags.

The JSON's `debt` lists the shortcuts the unit's source holds, each with its line. Debt does not block a match. While you hold the function, remove its debt where the evidence allows, keeping `bytes-match`: write a `pointer-arithmetic` line as a member access when the headers have the field. A field the headers lack is a reference gap: name it in `gap`, and do not declare it locally. Replace a `placeholder-name` only with a name the shared headers or the symbol map already give: never invent one.

### Template step

`search_open` true means a template round is allowed: the tool judged that small source variations may fix what is left. A `search_reason` says why. When it is false, `search` refuses, so keep making single changes.

1. Copy the unit's source file to a template file outside the project tree. Keep the `@decomp <id>` marker.
2. Turn each hypothesis into a choice point where its change goes: `PERM_GENERAL(@label kind, %0.6 alt, %0.3 alt, ...)`. The label names the choice and stays stable across rounds. The kind is the lever from [MISMATCH.md](MISMATCH.md) (`decl-order`, `stmt-order`, `loop-form`, `temp-type`, `signedness`, `width`, `operator`, `expression-shape`, `branch-order`, `inlining`, or `other`). The `%` likelihood is your ranking of the hypotheses. Write the original spelling as the first alternative. When two places must change together, define the choice once with `PERM_VAR(@name kind, a, b, ...)` and write `PERM_VAR(name, a2, b2, ...)` at the second place: a paired use with as many alternatives, which takes its own alternative at the index the first picked and is no choice point (`PERM_VAR(name)` alone repeats the first place's text). `PERM_LINESWAP`, `PERM_ONCE`, `PERM_INT`, `PERM_VAR`, and `PERM_IGNORE` are in [LAYOUT.md](../decomp-standards/LAYOUT.md).
3. Write only alternatives you can justify from the disassembly. The tool never invents a change, and a pile of guesses wastes the round. Lead an alternative with `/* steer: <why> */` only when it is a construct written to steer the compiler; every other alternative is natural. The tool prefers natural matches, and refuses a template holding steering when the contract's fakematch rule is `forbidden`. Each steering line that survives into the winner carries a `fakematch:` comment, so the guardrail scan accepts it.
4. Run `python tools/decomp.py search <id> <template file>`. It tries the candidates and prints one JSON line: `end`, `best`, `window`, `counts`, and on a match `winner`.
5. On `end: match`, copy the `winner` file's function into the unit's source file, then run `check` as usual. A search result is never a match claim: the winner still goes through `check`, the coordinator's `verify`, and the audit.
6. Otherwise read `best` and `window`, plus `effects` (which choice points moved the score and by how much), `inert` (points no alternative changes, each as `<label>: <n> of <m> objects`: leave one out next round when `n` equals `m`, the freeze having held against every object the round found; when `n` is below `m` it was not tried everywhere, so keep it for another round), `pairs` (alternatives that help only together), and `history` (which kind fixed this category before on this compiler: raise that kind's likelihoods). A `notice` entry that is a bare name (`no-object-identity` or `no-instruction-diff`) means the notice stated in full earlier in this ticket still holds. When `stop` is present, follow it and report the ticket as stuck. Then edit the template by label: drop what did not help, add alternatives for the first difference that remains. Fetch one candidate's source with `search <id> --detail '<choice code>'`.
7. `continues_s` in the summary means the tool keeps searching that template in the background while you write the next one. The next `search` call reports it under `background`, in the old template's choice codes. When that report holds `discarded`, the old template matched: the summary is its match, your new template was not searched, and step 5 applies. To give up on a template round, run `search <id> --stop`.

A template round is one attempt. A summary with `repeat: true` is not one: every candidate came from the result cache, so the round told you nothing new and costs nothing. Do not run an unchanged template again; change it first. A file with no choice point is refused: a plain compile is `check`'s job. When a round leaves the best `differ_bytes` no lower than the one before, stop and report the ticket as stuck in `note`: do not run a third plateau round.

Stop at a local `bytes-match` or when the contract's attempt budget for this tier is spent. Only changed checks and template rounds are attempts: count those.

## 5. Commit and report

Commit only the unit's source file to your branch: stage it by name (`git add <source>`), never `git commit -a` or `git add -A`, so no ticket or ledger file rides along. Your local result does not count: the coordinator's clean `verify` and an auditor decide. Reply in at most 60 words, exactly these lines:

```
ticket: <id>
local: bytes-match | differ <n>B | build-fail | gap
category: <one mismatch category, or none>
attempt: <single | template>
note: <what you tried and what it showed, under 15 words; on a flag claim, `flag claim: <alternate>`>
lesson: <instruction pattern> => <source idiom>, or none
gap: <declaration, evidence address and instruction>, or none
```

`attempt` is `template` when your last attempt was a template round, so the coordinator can pass it to `verify`; otherwise `single`. Give a lesson only when your match depended on an idiom you would want to know next time.
