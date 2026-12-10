---
name: decomp-identify
description: Identify a binary's format, architecture, compiler, version, and build flags from evidence. Use when a decomp target's toolchain is unknown or in doubt.
---

Find out what built a binary, from the binary. The user usually does not know, and a wrong compiler makes every later attempt worthless, so every conclusion rests on evidence you observed and can show.

## Rules

- **Fact or inference.** Every statement of what is so carries one of three marks, so a reader knows what it rests on. `observed` is a fact read from the target or this machine: the command and its output. `probe` is a fact measured by an experiment you ran: the command, its output, and its counts. `inferred` is a conclusion drawn from facts, naming them and carrying a confidence (`high`, `medium`, `low`). Never present an inference as a fact.
- **Read only.** Copy nothing from the target into any public place. Download nothing: when a probe needs a toolchain that is not installed, or library source that is not on this machine, list it as a probe for later.
- **Primary sources.** When a conclusion depends on a vendor fact (which product shipped linker 14.38, which version introduced a runtime function), research the fact yourself from primary sources and cite them inline in `IDENTIFY.md`, next to the claim they support. Do not start another agent for the research.

## Steps

1. **Container.** Format, architecture, bitness, sections with sizes, entry point, timestamp, imports, exports, and every header field that carries a toolchain version. Use [SIGNALS.md](SIGNALS.md) for what each format carries.
2. **Toolchain signatures.** Work through every signal in SIGNALS.md for this format. Note the ones that are absent, and why that matters (a stripped header is evidence too).
3. **Runtime and libraries.** Is the runtime library linked dynamically (named in imports) or statically (recognisable functions inside)? Its version narrows the compiler. Statically linked runtime and third-party library code is the first candidate for exclusion. Run the static-runtime probe: compare the target's runtime functions with the candidate toolset's static runtime libraries and the SDK's static universal runtime, and record the closest version with the functions compared.

   **Library-source probe.** Third-party library code with public source shows itself by a version string, a copyright banner, or known constant tables. Record each such library with its version and that evidence. Once step 5 has ranked the candidates, run this probe under each candidate whose toolchain is installed:
   - Compile that version's unmodified public source with the candidate's compiler and flags, and compare each resulting function with the target's, with address operands masked (they move with the link layout).
   - Pair a compiled function with a target function by something other than equal bytes (the strings and constants it references, its callers and callees, its order in the image), so that unequal pairs are counted too.
   - Record per candidate: functions compared, functions equal, and which were compared.
   - A candidate that reproduces most of a library is strong evidence for the compiler and for that library's flags. It is weaker evidence for the first-party flags, since a library is often built separately: say so beside the result. A library result alone never raises a candidate's confidence for first-party code.
   - When the library source is not on this machine, list the probe with the library, its version, and its official source, as you list a probe whose toolchain is not installed.
4. **Code idioms.** Bound the functions first, starting from those the format records (symbols, unwind tables). Function boundaries in a stripped binary: disassemble the code section, split it on alignment padding after a `ret` or unconditional `jmp`, and add call targets and relocated code pointers as further function starts. Read prologues, epilogues, calls, and stack checks in whole functions across the code section for the flag signals in SIGNALS.md: optimisation level, frame pointer use, security checks, exception model, instruction set, inlining, whole-program optimisation.

   **Whole-image counts.** A flag can hold for most of the image and not for some regions, which a sample reads wrongly. So count each flag signal over every function you can bound, never over a sample: exception or unwind data present, stack check present, frame pointer used, and every other flag signal of the format's table that a single function can show.
   - Record each count as a `probe` result: the functions that show the signal out of the functions counted, for the whole image. State how you bounded the functions and what code you could not bound.
   - Count again over address ranges (runs of neighbouring functions, in address order), and give the counts of each range whose share departs from the whole. State the range size and the difference you treated as a departure.
   - A range that departs feeds the second-compiler listing of step 8.
   - Read each count with the caution its row in SIGNALS.md carries: a compiler emits many of these only in the functions that need them, so a low share alone does not show a flag was off.
5. **Rank candidates.** Each candidate is a compiler version plus a flag set, with the evidence for it and against it.
6. **Probes.** For each candidate, the cheapest experiment that would confirm or kill it: compile a snippet with the candidate and compare an idiom (prologue shape, security check, exception handler) to the target. Run a probe only when the toolchain is already installed; otherwise list it with what to install. When only a neighbour version is installed (an earlier or later release of the same toolset), a probe on it is partial evidence, labelled `neighbour <version>`, and the probe for the exact candidate still goes in the list with what to install.

   **Version-equivalence probe.** It tells whether the exact build matters. When two or more versions of the candidate toolset are installed, run it:
   - Compile the probe sources (the snippets and any library source of step 3 that is on this machine) under each version with the candidate's flags, and compare the code in the objects function by function (headers carry timestamps and version stamps that differ anyway).
   - Versions that emit identical code form an equivalence class. Record it as a `probe` result with its members and the number of functions compared. Record versions that differ with the number of functions that differ.
   - A class is a measurement over the sources compared, so state beside it that it holds for those sources only. A version you did not compile belongs to no class.

   With one version installed, a neighbour's result stays partial as above, and you list this probe with the versions it would need.
7. **Alternates.** List for the contract each flag set that the evidence does not rule out, other than the top candidate's: a flag that no signal or probe separates, or one that holds only in some address ranges. Each entry says where it applies (the whole image or the ranges), with the evidence for it and against it. Write the section even when it is empty, saying what ruled the others out.
8. **Toolchain requirements.** For the top candidate (and the runner-up, when confidence is not `high`), name every tool a matching build needs: compiler, linker, the platform headers its sources include, and what a disassembler and object reader for this format need. For each, give the exact product and version, the version string it prints, and the vendor's official source (research it yourself and cite it inline in `IDENTIFY.md`; a tool the vendor no longer offers is recorded as such). When the compiler's version belongs to an equivalence class (step 6), its row names any member of the class as sufficient and says so, with the count of functions compared; an installed member makes the row `installed`. The class covers compiled code only, so the other rows keep their exact versions. Then look for each on this machine and run its version command: record `installed` with the string it printed, `wrong version` with the string, or `missing`. List the host prerequisites the same way: what unpacks the vendor's image (an archive tool) and what runs a tool built for another system (old Windows compilers run under Wine on Linux and macOS), each with its version command, the string it prints, and its status on this machine. When the signals of steps 2 to 4 differ between regions of the code (another prologue shape, another runtime helper version, another linker record, or a range whose whole-image counts depart in step 4), list a second compiler build with the address ranges it covers and the evidence: some units were built with it. Where the evidence for a range shows only other flags, or the cause is unknown, the row says so.

## Output

Write `IDENTIFY.md` in the project folder:

```markdown
# Identify: <target>
Target: <path>, SHA-256 <hash>, <size> B. Investigated <Unix time> (<ISO 8601 date>).

## Facts
- observed: <fact>: `<command>` gave `<output, trimmed>`
- probe: <result, with its counts>: `<command>` gave `<output, trimmed>`

## Inferences
- inferred: <inference> (<confidence>): from <facts>

## Signals
Every row of the format's table in SIGNALS.md, in order.
- <signal>: present, `<value>` / absent, <why it matters>

## Candidates
1. <compiler version> + <flags>: for <evidence>; against <evidence>

## Alternates
- <flag set>, in <whole image or address ranges>: for <evidence>; against <evidence>
- none: <what ruled the other flag sets out>

## Probes
- probe: <flag signal> in <m> of <n> functions, whole image; bounded by <method>, not bounded <what>
- probe: <flag signal> departs at <start>-<end>: <m> of <n> functions (range size <size>, departure <difference>)
- <probe>: confirms <candidate> if <observation>; needs <tool, installed or not>
- <probe on a neighbour version>: `neighbour <version>`, partial evidence for <candidate>
- probe: <library> <version> under <candidate>: <n> functions compared, <m> equal; compared <names or addresses>. Evidence for the compiler and this library's flags, weaker for first-party flags
- <library> <version> not yet probed: needs <source from its official URL, or tool to install>
- probe: versions <members> emit identical code, <n> functions compared (<sources>); holds for these sources only
- probe: version <a> and <b> differ in <m> of <n> functions compared (<sources>)
- version equivalence not yet probed: needs <versions to install>

## Toolchain requirements
Host: <what this machine's system needs to run the tools>
| Host prerequisite | Version command | Version string | On this machine |
| --- | --- | --- | --- |
| <archive tool, compatibility layer> | `<command>` | `<string>` | installed / wrong version `<string>` / missing |

| Tool | Exact version | Version string | Official source | On this machine |
| --- | --- | --- | --- | --- |
| <tool> | <version> | `<string>` | <URL, size, published hash or "none published"> | installed / wrong version `<string>` / missing |
| <compiler with an equivalence class> | <version>; any of <members> is sufficient (<n> functions compared) | `<string>` | <source> | <status> |
| <second compiler build, when regions differ> | <version> | `<string>` | <source> | <status>; covers <address ranges>, from <evidence> |

## Toolset to install
| Tool | Exact version | Installer component id | Source |
| --- | --- | --- | --- |
| <tool> | <version> | `<exact id the installer lists>` | <URL or installer name> |

## Exclusion signals
- <runtime or library code found, with its version>, at <addresses>, from <evidence>

## Unknowns
- <what is still unknown, and what would settle it>
```

**Done when** every signal in SIGNALS.md for this format is recorded in the Signals section as present or absent, every candidate has a probe (a partial probe from step 6 counts, and a probe not yet run is listed with what to install), every library found has its probe run or listed, the version-equivalence probe is run where two or more versions are installed, or listed, the whole-image counts are recorded, the Alternates section is present, empty or not, every required tool and host prerequisite has a status on this machine, every tool to install has its installer component id in the Toolset to install section, and every unknown names what would settle it. Reply to whoever started you with the top candidate, its confidence, and the path to `IDENTIFY.md`, in under 60 words.

When any required tool is missing or the wrong version, or a library probe lacks its source, add what is needed to the reply (the recommended toolchain and any library source), one line each with its version and source, and the two ways forward: the user installs or fetches it themselves, or they ask the agent to and have it set up for the project. You still download nothing here. The install is `decomp-setup`'s provisioning step, which gets the user's approval of each file and records the result.
