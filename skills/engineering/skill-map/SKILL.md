---
name: skill-map
description: Ask which skill or flow fits your situation. A router over the skills in this repo.
disable-model-invocation: true
---

# Skill Map

You don't remember every skill, so ask.

Before stating what a skill does or recommending a step be skipped, read that skill's SKILL.md: the summaries here are for orientation only.

A **flow** is a path through the skills. Most paths run along one **main flow**, and two **on-ramps** merge onto it. Everything else is standalone, or a vocabulary layer that runs underneath.

## The main flow: idea → ship

The route most work travels. You have an idea and want it built. The creation flow starts at `/grill` and runs `grill → spec-gen → ticket-gen → implement → code-review`.

1. **`/grill`** is where the creation flow starts. It sharpens the idea by interview. Start here whenever you are **working in a working directory**: it's stateful, retaining what it learns in `GLOSSARY.md` and ADRs, and writing nothing else. It ends by asking whether you're ready for a spec, then waits for you to type `/spec-gen`; it never moves on by itself. (No working directory? Use `/grill-me` instead, covered under Standalone. Both run the same `/grilling` primitive; `grill` is the one that leaves a paper trail, which makes it the better of the two whenever a repo is there to leave it in.)
2. **Branch: can you settle every question in conversation?** If a question needs a runnable answer (state, business logic, a UI you have to see), detour through a prototype, bridged by **`/handoff`** in both directions (a prototype lives in its own directory, which is exactly what `/handoff` is for; see Phase boundaries):
   - **`/handoff`** out, then open a fresh session against that file,
   - **`/prototype`** to answer the question with throwaway code,
   - **`/handoff`** back what you learned, and reference it from the original idea thread.
3. **Branch: is this a multi-session build?**
   - **Yes** → **`/spec-gen`** (turn the thread into a spec), then **`/ticket-gen`** to split it into tracer-bullet tickets, each declaring its **blocking edges** and a **tier** (Mechanical, Standard, Hard) that picks the model. Then run **`/implement`** for one **Ticket batch** per run (see `implement`'s SKILL.md for the arguments and cap). It always orchestrates: it reads the tickets as a **task graph**, hands each ready ticket on the **frontier** to a fresh-context implementer subagent on its tier's model (one retry on the next tier, then the ticket is reported), and lands everything on one **integration branch**, closing each ticket as it merges (a PR for the batch closes only the spec). The mechanical steps (branch, readiness, worktrees, merges, cleanup) are commands of a bundled Python 3 script, whose ledger lets a new chat resume from `status`; chat-described work doesn't use it. On a local tracker the tickets are one file per ticket under `.scratch/<feature>/issues/`; on a real tracker the edges are native blocking links.
   - **No** → **`/implement`** from this window. With no tickets, the described work is a batch of one, handed to a single fresh-context implementer subagent.

   Either way, the code gets built by implementers driving **`/tdd`** (one red-green slice at a time). `/implement` doesn't review its own work: run **`/code-review`**, a two-axis review (Standards + Spec) of the diff, as the next stage. Findings from reviewing an open PR become new tickets under the PR's spec (`/ticket-gen`), built by `/implement` on the same integration branch and pushed to the same PR. Reach for **`/tdd`** on its own when you just want to build a concrete behaviour test-first without a full spec, and **`/code-review`** on its own whenever you want to review a branch or PR against a fixed point.

   When the work goes up as a pull request, **`/pr`** shapes the body: the smallest visual that shows the change, before/after evidence that it works, and a one-way or two-way door call. It's model-invoked, so the agent reaches for it whenever it writes a PR.

4. **`/retro`** closes the loop. It suggests changes to the agent's **environment**, not the code: navigation pointers, automated checks, the coding standards `/code-review` enforces, steering files, tooling. Mechanical mistakes become deterministic checks; judgement calls become coding standards. It runs **automatically** from two callers: `/implement` calls it at the end of a run when implementers reported **lessons**, and works from those lesson lines alone (a clean run skips it); `/diagnosing-bugs` calls it in the same session once its fix lands. Run that way, it only lists suggestions in the final reply and changes nothing until you pick one. Type `/retro` yourself to look back on any session. The next build then starts from a better environment.

### Context hygiene

Each skill in the creation flow ends with one line about the next step:

| After | Next | Advice |
| --- | --- | --- |
| `/grill` | `/spec-gen` | Stay in this session. |
| `/spec-gen` | `/ticket-gen` | If your context is over 150k, it is suggested to clear or start a new chat before /ticket-gen. |
| `/ticket-gen` | `/implement` | Always start a new chat. |
| `/implement` | `/code-review` | Always start a new chat. |

The limit behind the 150k line is the **smart zone**: the window (~150k tokens on state-of-the-art models) within which the model still reasons sharply. The agent cannot read its own token count, so the line is conditional on what you see. If a session grows past it mid-phase, `/compact` at the nearest phase boundary (see Phase boundaries). `/implement` keeps its own window small by giving every ticket to a fresh-context subagent. The automatic `/retro` needs no session history, since it works from lesson lines. When you type `/retro` yourself, run it in the session it's looking back on, before you clear; after clearing, point it at that session's log instead.

## On-ramps

A starting situation that generates work, then merges onto the main flow.

- **Bugs and requests piling up** → **`/triage`**. It moves issues through triage roles and produces agent-ready issues, which **`/implement`** later picks up.

  Triage is only for issues **you didn't create**: bug reports, incoming feature requests, anything that arrives raw. Tickets that `/ticket-gen` produced are already agent-ready, so **don't triage them**.

- **Something's broken** → **`/diagnosing-bugs`**. For the hard ones: the bug that resists a first glance, the intermittent flake, the regression that crept in between two known-good states. It refuses to theorise until it has a **tight feedback loop** (one command that already goes red on *this* bug), then fixes with a regression test. Once the fix is in, it calls **`/retro`** in the same session to suggest what would have prevented the bug; where the real finding is that there's no good seam to lock it down, that's a job for **`/improve-codebase-architecture`**.

- **A huge, foggy effort: a greenfield project or a huge feature build, too big for one session** → **`/wayfinder`**, the most cognitively demanding flow here. When the way from here to the destination isn't visible yet, it charts a **shared map** of **decision tickets** on the issue tracker and resolves them one at a time, producing **decisions, not deliverables**, until the fog is pushed back and the way is clear. Where **`/grill`** sharpens an idea you can hold in one session, wayfinder is for the idea you can't, and it's slower and denser, so save it for exactly that, never a well-scoped feature.

  When the map clears, **it hands off, it doesn't build**: merge onto the main flow at **`/spec-gen`**, which collapses the map's linked decisions into a buildable plan, then `/ticket-gen` and `/implement` as usual. Looping the map straight into `/implement` skips that collapse and throws the linked detail away, so go straight to `/implement` only when the effort turned out genuinely small.

## Codebase health

Not feature work, just upkeep.

- **`/improve-codebase-architecture`** runs whenever you have a spare moment to keep the codebase good for agents to operate in. It surfaces **deepening opportunities**; picking one _generates an idea_ you can take into the main flow at `/grill`. It's the survey that finds the candidates; **`/codebase-design`** (below) is the bench you design the chosen one on.

## Decompilation: binary → matching source

A flow of its own, off the main flow, for recreating a compiled program's source so the original compiler emits the original bytes exactly. The acceptance criterion is a **byte-for-byte match**, judged by the project's tool, never by the agent. It runs `decomp-setup → decomp-start → decomp-run`, and `/decomp-start` ends by telling you to start a new chat for `/decomp-run`.

1. **`/decomp-setup`** agrees the **contract** (target, compiler, flags, scope) and builds the private project that enforces it: toolchain provisioning, guardrail tooling, and a pipeline check. It runs **`/decomp-identify`** when the compiler is unknown or in doubt. It does no decomp. Re-run it on an existing project to upgrade the project to the current skills. Where the contract allows template search, setup and the upgrade write a diff adapter that serves it; a template round's notice of no object identity, or of a diff report with no instruction diff, means that upgrade is due.
2. **`/decomp-start`** lists every function into an inventory, then runs **`/decomp-spec-gen`** (group functions into **units**, best-guess original source files) and **`/decomp-ticket-gen`** (one ticket per in-scope function), mostly by script, and freezes the result.
3. **`/decomp-run`** first stops if the project's tool differs from `decomp-setup`'s copy (run `/decomp-setup` to upgrade), then coordinates and never writes source. It repairs first, then **ports** a matched function's source to its open **twins** (the same code apart from their addresses) with no model, and only then hands each ready ticket, once the tool lists no reference of it that the symbol map cannot name (a ticket with such a gap is blocked for repair and gets no writer), to a fresh **writer** running **`/decomp-match`** (which switches from single changes to one **template** round, many candidates tried by the tool, once the tool says template search is open), has an **auditor** read the diff against the guardrails, and sends gaps in shared declarations or the symbol map to **`/decomp-reference`**. A ported match passes the same clean rebuild and audit. A writer's **flag claim** (its source matches only under one of the contract's alternate flag sets) is confirmed by the tool in a clean tree and **parks** the ticket as `blocked-contract`: never a match, never escalated, no further writer, until `/decomp-setup` records the unit's new flags (shown the claims as evidence, through its change flow, with a suspect boundary sent to `/decomp-spec-gen`'s unit revision first); the next `/decomp-run` then **unparks** each such ticket, and the ordinary `verify` and audit judge its kept branch: a match is a match like any other, and one that fails returns to open. Each proven lesson is recorded for the next writer.

**`/decomp-standards`** holds the shared rules every decomp skill loads: the acceptance criterion, guardrails, size tiers, mismatch categories, and the project layout.

## Vocabulary underneath

Two model-invoked references that run *beneath* the other skills, each the single source of truth for its vocabulary. Reach for them directly when the **words**, not the process, are the problem; or let the skills above pull them in.

- **`/domain-modeling`**: sharpen the project's *domain* language: challenge a fuzzy term, resolve an overloaded word ("account" doing three jobs), record a hard-to-reverse decision as an ADR. It's the active discipline `/grill` drives to keep `GLOSSARY.md` a clean glossary.
- **`/codebase-design`** is the deep-module vocabulary (module, interface, depth, seam, adapter, leverage, locality) for designing a module's *shape*: a lot of behaviour behind a small interface at a clean seam. `/tdd` and `/improve-codebase-architecture` both speak it.

## Phase boundaries

A **phase** is a chunk of work inside a session: the grilling, the implementation, the QA. At the **boundary** between two of them you have five options, and picking between them is the fuzziest decision in this whole map:

- **Continue**: stay put. Costs nothing, loses nothing.
- **`/clear`**: empty the window, when nothing here matters to what's next.
- **`/handoff`** writes a portable markdown file. Narrow: only for a **new harness**, a **new directory**, a **colleague**, or forking a side task **mid-phase**. What it buys is portability.
- **Subagent**: send a tightly-scoped task to its own window and get a report back.
- **`/compact`** compresses this context and seeds a fresh session with it. The **default**, at the bottom of the tree rather than the first reach.

Read [PHASE-BOUNDARIES.md](PHASE-BOUNDARIES.md) for the ordered tree: the five questions, the reasoning behind each branch, and why the primary-source cost makes **Continue** the one to rule out first. Make the decision **at** a boundary; mid-phase, continue or split the rest into subagents.

## Standalone

Off the main flow entirely.

- **`/grill-me`**: the same relentless interview as `/grill`, but **stateless**: it saves nothing locally and builds no `GLOSSARY.md`. Reach for it when you are **not working in a working directory** (sharpening a plan, a design, a piece of writing, anything with no repo under it). If you are in a working directory, use `/grill` instead: it runs the same interview and leaves a paper trail, so it is strictly the better one.
- **`/grilling`** is the interview primitive itself: rounds, the frontier, facts are the agent's job and decisions are yours. `/grill-me` and `/grill` are the two named ways in, and `/triage`, `/wayfinder` and `/improve-codebase-architecture` all run it internally. Reach for it directly only when you want the interview with no wrapper around it.
- **`/prototype`** is a small, throwaway program that answers one design question: does this state model feel right, or what should this UI look like. Throwaway is a constraint on how the code is written, not a promise to destroy it: the answer folds into the real code, and the prototype itself is kept as a **primary source** on a `prototype/<name>` branch out of main, pointed at from the implementation issue. It's the detour in step 2 of the main flow, but reach for it any time a design question is hard to settle on paper.
- **`/research`**: delegate reading legwork to a **background agent**: it investigates a question against **primary sources**, then leaves a cited Markdown file in the repo. Keep working while it reads. The file it produces is something to take *into* the main flow at `/grill`, since research feeds the thinking rather than replacing it.
- **`/to-questionnaire`** comes in when the thing blocking you isn't in your head or the codebase but in **someone else's**, and it writes them a questionnaire to fill in. It's the inverse of `/grill-me`: instead of interviewing you about the subject, it interviews you about the **send** (who it's going to, what you need back) and aims the questions at the gap. What comes back is material for `/grill` or `/spec-gen`.
- **`/wizard`** is for the steps only a **human** can take: provisioning infrastructure, setting up credentials or CI secrets, clicking through an unfamiliar third-party dashboard, running a one-off migration or cutover. It generates an interactive bash script that opens each URL, captures each value, and writes it into `.env` and GitHub secrets, so the procedure stops being something you re-explain to an agent every time. Model-invoked, so the agent reaches for it the moment it hits a wall only you can pass. If the agent could just do it itself, it should; this is for where a human is genuinely in the loop.
- **`/wait-what`** is the corrective for a message that didn't land. Use it mid-conversation, inside any other skill, and the agent re-pitches what it just said with the context you were missing, in plain English, using the `GLOSSARY.md` vocabulary. It works after the fact; `/grill` is the upfront cure, because a shared language agreed early is what stops the jargon arriving at all.
- **`/teach`**: learn a concept over multiple sessions, using the current directory as a stateful workspace.
- **`/writing-for-agents`** is the reference for writing documents agents consume: skills, AGENTS.md, pointed-at docs.

## Precondition

**`/bg-setup`**: run before your first engineering flow to configure the issue tracker, triage labels, doc layout, and the model for each ticket tier and subagent task that the other skills assume. It also writes a `- Replies:` line that shapes every chat reply (re-run to add it to an earlier set-up). Custom issue trackers also work.
