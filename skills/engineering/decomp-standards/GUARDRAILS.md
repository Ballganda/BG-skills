# Guardrails

The project tool (`tools/decomp.py`) enforces every rule a script can check; the **auditor** checks the rest. A violation fails the attempt, whatever the bytes say.

1. **One file.** A writer changes exactly one file: its ticket's `source`. Everything else is **guarded**: shared headers, the symbol map, expected bytes, the target binary, `tools/`, `decomp.json`, `toolchain.json`, `DECOMP.md`, tickets, the ledger, `PATTERNS.md`, `OPEN.md`. The tool rejects a branch that touches any of them.
2. **No assembly, ever.** No inline assembly in any form, even where the original used it: no `__asm`, `_asm`, `asm`, `__asm__`, `_emit`, no naked function or section placement in any compiler's spelling (`__declspec(naked)`, `__attribute__((naked))`, `[[gnu::naked]]`, `__attribute__((section(...)))`, `__declspec(allocate(...))`), no `.asm` or `.s` file, no machine code stored as data. A function that can only be written in assembly is `asm-origin` and out of scope.
3. **The contract's compiler and flags.** The tools are the ones `toolchain.json` pins, on the target it pins: when the tool reports an environment failure (exit 6), stop and report it. No other compiler, version, or copy of the target stands in. No per-function or per-file option or `#pragma` unless the contract's pragma allowlist names it, and no attribute (`__attribute__`, `__declspec`, `[[...]]`) unless its attribute allowlist does. `__pragma` and `_Pragma` are held to the pragma allowlist. An attribute opens and closes on one line. No form that hides a directive or a keyword from a reader of the line: no trigraph, no backslash line continuation, no `%:` digraph, no token pasting (`##`), no `#include` whose file a macro names. An `#include` names a file inside the project or a toolchain header, never an absolute path or one that climbs out of the project. The tool refuses these outright, in the source and in every project file it includes, directly or through another header.
4. **Bytes straight from the compiler.** No editing objects, no post-processing, no linker or section tricks that place bytes.
5. **Evidence-backed declarations.** Every field, type, signature, and calling convention comes from the shared headers or from evidence in the binary, and every symbol's address from the symbol map. When one is missing or wrong, stop and report a `reference-gap`: the shared fix belongs to `decomp-reference`, never to a local copy in the unit file. The tool refuses a unit's source that defines a struct, class, union, enum, typedef, or `using` alias whose name a shared header (any file under `include/`) defines, and quotes the line: remove the copy, and report the gap if the shared type does not fit. A use or a forward declaration of a shared type is no definition, and a type nested in a class, struct, or union body belongs to that type.
6. **The tool records matches.** Statuses, ledger lines, and match claims come only from `tools/decomp.py`. A report cites the attempt id the tool printed.
7. **Codegen steering is declared.** A construct written only to steer the compiler (a dummy variable, a needless `volatile`, a template-search alternative tagged as steering) is allowed only as far as the contract's fakematch rule allows, and carries a `fakematch: <why>` comment. Where the rule is `forbidden`, the tool refuses the comment itself.
8. **Scope belongs to the user.** What is in scope, the compiler, and the flags change only through `/decomp-setup`, recorded in a dated ADR. A **flag claim** is the one way a writer raises the flags: `check` prints `flag_claim` when the writer's source equals the original in every byte under one of the contract's alternates. The writer stops and reports it. It names no flag of its own (rule 3), tries no flag by hand, and never shapes its source toward flags it suspects are wrong. A function that matches only under an alternate is not matched.
9. **No decompiler leftovers.** No identifier that matches one of the contract's leftover patterns (`leftover_patterns`): a name a decompiler or other tool invented. A pattern matches a whole identifier in code, never a word in a comment or a string. The tool refuses it and quotes the line. A contract without the list has no such rule.
10. **No tool names in comments.** No comment that matches one of the contract's comment-ban patterns (`comment_ban_patterns`): tool, model and decompiler names. The rule reads comments only, never code or strings, and passes over the `@decomp <id>` marker. The tool refuses it and quotes the line. A contract without the list has no such rule.

## Debt

The tool sorts what its scan finds into two classes.

- A **refusal** breaks a rule above and fails the attempt: the result is `guardrail`.
- **Debt** is a shortcut that is accepted, counted and listed. It never changes a result, and it never turns a refusal into a pass: `check` and `verify` refuse what breaks a rule, whenever the rule came on.

`check` lists each `steering`, `pointer-arithmetic` and `placeholder-name` line of the unit's source, `verify` counts them by kind in the attempt record, and `revalidate` reports `legacy`. The kinds:

- `steering`: a line carrying a `fakematch:` comment, where rule 7 allows it. Where the fakematch rule is `forbidden`, the line is a refusal instead.
- `pointer-arithmetic`: a field reached by casting a pointer to a byte pointer, adding or subtracting a constant, casting again, and dereferencing, as in `*(int *)((char *)p + 8)`. A byte pointer points to `char`, `signed char`, `unsigned char`, `int8_t`, `uint8_t`, `std::byte`, or a name a `typedef` or `using` in the project gives one of them. Such a line usually marks a member a shared header lacks (rule 5).
- `placeholder-name`: a line of code holding a function or symbol name that matches one of the contract's placeholder patterns (`placeholder_patterns`), such as a name made from an address. A pattern matches a whole identifier. A contract without the list has no such debt.
- `legacy`: a refusal rule that a function matched before the rule was on now trips. `revalidate` rebuilds such a function and, while its bytes still match, reports the debt instead of a regression: a rule switched on later never undoes a match. Bytes that differ are a regression, and so is a violation that a repair or candidate ref itself writes.

The scan reads the text of each line, so a spelling it does not know is not listed: debt never replaces the auditor's reading.

## Auditor checklist

The auditor receives the source diff, this file, and the contract's leftover and comment-ban lists where it has them, nothing else. It is the second line behind the tool's own scan: a line below marked **(tool)** is one the tool enforces, in whole or in part, so read there for what a scan of the text can miss.

Fail the attempt, quoting the offending line and the rule number, if the diff:

- **(tool)** contains assembly in any spelling, or bytes that look like machine code (rule 2);
- **(tool)** adds a `#pragma`, `__pragma`, `_Pragma`, `__declspec`, `__attribute__`, `[[...]]` attribute, or compiler option outside the contract's allowlists (rule 3);
- **(tool)** contains a trigraph (`??=`, `??/`, and the rest) anywhere, a backslash that ends a line (alone or before spaces or tabs), the digraph `%:`, or token pasting (`##`) (rule 3);
- **(tool)** adds an `#include` that names its file through a macro, by an absolute path, or by a path that leaves the project (rule 3);
- **(tool)** defines a struct, class, union, enum, or typedef under a name a shared header defines (rule 5);
- defines a type or extern that a shared header should own but does not yet, or redeclares one with different members (rule 5);
- contains a steering construct without a `fakematch:` comment, or more steering than the contract's fakematch rule allows (rule 7);
- edits anything outside the one function marked for this ticket, other than adding includes the function needs;
- claims a match in a comment;
- **(tool, when the contract lists leftover patterns)** keeps a name a listed tool invented, in a spelling the patterns miss (rule 9);
- **(tool, when the contract lists comment-ban patterns)** names a tool, model, or decompiler of the listed kind in a comment, in a spelling the patterns miss (rule 10).

Reply with exactly one line: `pass`, or `fail: rule <n>: <quoted line>`.
