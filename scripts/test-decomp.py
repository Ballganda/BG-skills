#!/usr/bin/env python3
"""Tests of the decomp project tool at its one seam: the command line.

Each case builds a scratch git project (a copy of decomp.py, a toolchain.json,
a decomp.json whose adapters are small `python -c` commands, a fake target, and
fake tools that only print a banner), runs decomp.py commands in it, and asserts
on exit codes and output. No real compiler, no network. Standard library only.

Run: python scripts/test-decomp.py [--list] [filter ...]

A full run takes minutes, longer than the default 120-second tool timeout, so run
it in the background. While iterating, pass filters to run only the cases they
select: a filter that is a full case name selects that case alone, and any other
filter selects the cases whose names hold it as a run of whole words (split at
underscores), for example: python scripts/test-decomp.py verify search_picks.
A trailing underscore is not a whole word, so `pattern_` selects nothing.
A filter that selects nothing exits 2, a module-level name bound twice exits 3,
and --list prints the selected names without running them.

Each case receives its scratch folder in resolved (long) form. A Windows temp folder
can be given in short form (8.3 names), and the tool prints the long form, so a path
a case builds from a short-form folder would not equal the path the tool prints for
the same file.

Template search is bounded by wall-clock time, so a case must hold on a machine many
times slower or many times faster than yours: it never asserts an outcome that a
deadline, a ceiling or a timeout can change (a match found, an exhausted space
reached) unless its subject is that deadline, and then its name says so. When an
outcome depends on whether something fits a time bound, the fake adapters' fixed
waits decide it by a wide margin, never the time a tool takes to start. Assert an
exhaustive result only on a space small enough to finish many times over: wide(n)
has 2**n candidates. Set the time a round is given, never inherit it from the seconds
since the last round: call forget_latency(p) before the next round.

Each case creates one scratch project (the Project class), built once when the case
creates it. The helper wide(n) allows at most 12 choice points. Many cases assert on
the exact shape of a log or summary line, so a change to a field of one needs a search
of the suite for the old shape first.
"""
import ast
import hashlib
import itertools
import json
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
TOOL = REPO / "skills" / "engineering" / "decomp-setup" / "scripts" / "decomp.py"
PY = f'"{sys.executable}"'
UNIT, TID, ADDRESS = "u0001", "u0001-00401000", "0x00401000"
SOURCE = "src/u0001.c"
ENV_EXIT = 6

# The fake "compiler" copies the source into the object and appends the compiler
# tool it was told to use. The fake "diff" reports a match when the object holds
# the word MATCH, and writes the symbol map path it received into the report.
BUILD = PY + (' -c "import sys;open(sys.argv[2],\'w\').write(open(sys.argv[1]).read()+chr(10)'
              '+\'compiler=\'+sys.argv[3]+chr(10))" "{source}" "{obj}" "{compiler}"')
DIFF = PY + (' -c "import sys,json;o=open(sys.argv[1]).read();'
             'open(sys.argv[2],\'a\').write(\'symbols=\'+sys.argv[3]+chr(10)+o);m=\'MATCH\' in o;'
             'print(json.dumps(dict(match=m,differ_bytes=0 if m else 3)))" "{obj}" "{report}" "{symbols}"')
BANNER_CMD = PY + ' "{root}/cc.py"'
FAKE_TOOL = 'import os\nprint(os.environ.get("FAKE_BANNER", "FakeCC 1.0"))\n'
UNPACK = ("import os, shutil, sys\n"
          "os.makedirs(sys.argv[2], exist_ok=True)\n"
          "shutil.copy(sys.argv[1], os.path.join(sys.argv[2], 'cc.py'))\n")

MARK = f"// @decomp {TID}\n"
CLEAN = MARK + "int f(void) { return 1; } /* MATCH */\n"

RETAIL = bytes(range(256)) * 16
PROBE_AT = [(0, 64), (1024, 64), (2048, 64)]


def patched(data, *offsets):
    b = bytearray(data)
    for o in offsets:
        b[o] ^= 0xFF
    return bytes(b)


STORE = patched(RETAIL, 2050, 3000)        # 2 of 3 probes hold
OTHER = patched(RETAIL, 10, 2050, 3000)    # 1 of 3 probes holds
WRONG = RETAIL + b"2021 update"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def tool_entry(name="compiler"):
    return {"name": name, "product": "FakeCC 1.0", "installed_by": "user",
            "files": ["cc.py"], "banner_cmd": BANNER_CMD, "banner": "FakeCC 1.0"}


def legacy_manifest():
    return {"target": {"sha256": sha(RETAIL), "size": len(RETAIL)}, "tools": [tool_entry()]}


def editions_manifest():
    return {"target": {
        "editions": [
            {"name": "retail 1.0", "sha256": sha(RETAIL), "size": len(RETAIL)},
            {"name": "store re-release", "probes_needed": 2, "differs": [ADDRESS]},
        ],
        "probes": [{"offset": o, "size": n, "sha256": sha(RETAIL[o:o + n])} for o, n in PROBE_AT],
        "known_wrong": [{"name": "2021 update", "sha256": sha(WRONG),
                         "message": "roll back to the 1.0 depot"}],
    }, "tools": [tool_entry()]}


def ticket_text(tid, address, source, status):
    unit, key = tid.split("-")
    return "\n".join([
        "---", f"id: {tid}", f"unit: {unit}", f"address: {address}", "size: 37", "tier: SMALL",
        f"source: {source}", f"expected: expected/{key}.bin", f"status: {status}",
        "claimed_by:" + (" w1" if status == "claimed" else ""),
        "claimed_at:" + (" 1789000000" if status == "claimed" else ""), "---", "## Notes", ""])


class Project:
    """A scratch decomp project: committed, tagged decomp-setup, with one ticket."""

    made = []  # the projects of the running case: the runner empties it before each case

    def __init__(self, base, manifest=None, config=None, source=CLEAN, headers=None,
                 status="open", target=RETAIL, installed=("compiler",), files=None):
        self.base = Path(base)
        self.root = self.base / "proj"
        self.tmp = self.base / "tmp"
        self.tmp.mkdir()
        self.planted = []  # paths under tmp that the case made itself (see temp_left)
        Project.made.append(self)
        self.target = self.base / "target.bin"
        self.target.write_bytes(target)
        cfg = {"integration_branch": "main", "build": BUILD, "diff": DIFF, "pragma_allow": [], "banned": [],
               "template_search": True, "fakematch": "forbidden"}
        cfg.update(config or {})
        self.write("tools/decomp.py", TOOL.read_text(encoding="utf-8"))
        self.write("toolchain.json", json.dumps(manifest or legacy_manifest(), indent=1))
        self.write("decomp.json", json.dumps(cfg, indent=1))
        self.write("DECOMP.md", "# contract\n")
        self.write("symbols.json", "{}\n")
        self.write(".gitignore", ".decomp/\n")
        self.write("include/keep.h", "/* shared */\n")
        self.write(SOURCE, source)
        for name, text in (headers or {}).items():
            self.write("include/" + name, text)
        for name, text in (files or {}).items():
            self.write(name, text)
        self.write(f"tickets/{UNIT}/{TID}.md", ticket_text(TID, ADDRESS, SOURCE, status))
        self.write(".decomp/local.json", json.dumps({"target": str(self.target), "search": {"background": 0}}))
        for name in installed:
            self.write(f".decomp/toolchain/{name}/cc.py", FAKE_TOOL)
        self.git("init", "-q", "-b", "main")
        for k, v in (("user.name", "Test"), ("user.email", "test@example.invalid"),
                     ("commit.gpgsign", "false"), ("core.autocrlf", "false")):
            self.git("config", k, v)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "setup")
        self.git("tag", "decomp-setup")

    def write(self, rel, text, root=None):
        p = (root or self.root) / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    def git(self, *args, cwd=None):
        r = subprocess.run(["git", *args], cwd=cwd or self.root, capture_output=True, text=True)
        assert r.returncode == 0, f"git {args}: {r.stderr}"
        return r.stdout

    def branch(self, name, changes):
        """Commit `changes` (path -> text) on a new branch from main, then return to main."""
        self.git("checkout", "-q", "-b", name, "main")
        for rel, text in changes.items():
            self.write(rel, text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", name)
        self.git("checkout", "-q", "main")

    def run(self, *args, cwd=None, env=None, tool=None):
        """Run the tree's own copy of the tool, or the copy at `tool`."""
        cwd = Path(cwd or self.root)
        e = {k: v for k, v in os.environ.items() if k not in ("DECOMP_LOCAL", "DECOMP_TARGET", "FAKE_BANNER")}
        e.update(PYTHONDONTWRITEBYTECODE="1", TMP=str(self.tmp), TEMP=str(self.tmp), TMPDIR=str(self.tmp))
        e.update(env or {})
        r = subprocess.run([sys.executable, str(tool or cwd / "tools" / "decomp.py"), *args], cwd=cwd, env=e,
                           capture_output=True, text=True, errors="replace")
        r.all = r.stdout + r.stderr
        return r

    def statuses(self):
        """Ticket statuses as the tool reports them: {status: count} from the status line of `report`."""
        made = not (self.root / "inventory.json").exists()
        had_open = (self.root / "OPEN.md").exists()
        if made:
            self.write("inventory.json", '{"units": [], "functions": []}\n')
        try:
            r = self.run("report", tool=TOOL)  # the skill's copy: a test may break the project's own
        finally:
            if made:
                (self.root / "inventory.json").unlink()
            if not had_open:
                (self.root / "OPEN.md").unlink(missing_ok=True)
        return {k: int(v) for k, v in (c.split() for c in report_line(r, "status:").split(","))}

    def claims(self):
        """Claimants as the tool reports them: {ticket id: claimant} from the `claims:` line of `report`."""
        made = not (self.root / "inventory.json").exists()
        had_open = (self.root / "OPEN.md").exists()
        if made:
            self.write("inventory.json", '{"units": [], "functions": []}\n')
        try:
            r = self.run("report", tool=TOOL)
        finally:
            if made:
                (self.root / "inventory.json").unlink()
            if not had_open:
                (self.root / "OPEN.md").unlink(missing_ok=True)
        body = report_line(r, "claims:").strip()
        return {} if body == "none" else dict(c.split() for c in body.split(", "))

    def status(self):
        """The status of a project that holds one ticket."""
        got = self.statuses()
        expect(sum(got.values()) == 1, f"expected one ticket, report says {got}")
        return next(iter(got))

    def advance(self, to):
        """Drive the ticket through the CLI to `to`: claimed, bytes-match, matched or integrated."""
        want = ("claimed", "bytes-match", "matched", "integrated").index(to)
        branch = f"w/{TID}"
        if want >= 1:  # branch first: the claim edits a tracked ticket, which a branch commit would sweep up
            self.branch(branch, {SOURCE: CLEAN + "/* w */\n"})
        r = self.run("claim", TID, "--by", "w1")
        expect(r.returncode == 0, "claim should pass", r)
        if want >= 1:
            r = self.run("verify", TID, "--model", "m")
            expect(r.returncode == 0, "verify should reach bytes-match", r)
        if want >= 2:
            r = self.run("audit", TID, "pass", "--auditor", "a1")
            expect(r.returncode == 0, "audit pass should reach matched", r)
        if want >= 3:
            self.git("merge", "-q", "--no-edit", branch)
            r = self.run("integrate", TID)
            expect(r.returncode == 0, "integrate should pass", r)
        expect(self.status() == to, f"the scenario should end {to}")

    def lines(self, name):
        f = self.root / "ledger" / name
        return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []

    def lock_file(self, name):
        return self.root / ".decomp" / "locks" / f"{name}.lock"

    def temp_left(self):
        """What is left in the temp folder the tool was given: every path under it but those the case planted."""
        own = [Path(x) for x in self.planted]
        return sorted(e.relative_to(self.tmp).as_posix() for e in self.tmp.rglob("*")
                      if not any(e == o or e in o.parents or o in e.parents for o in own))

    def check(self, **kw):
        """Run `check` and return (process, parsed result line or None)."""
        r = self.run("check", TID, **kw)
        try:
            return r, json.loads(r.stdout.splitlines()[0])
        except (ValueError, IndexError):
            return r, None


def expect(cond, what, r=None):
    if not cond:
        detail = f"\n  exit {r.returncode}\n  stdout: {r.stdout.strip()}\n  stderr: {r.stderr.strip()}" if r else ""
        raise AssertionError(what + detail)


def report_line(r, prefix):
    """What follows `prefix` on the one line of `report` output that starts with it. Fails unless there is exactly one."""
    line = [l for l in r.stdout.splitlines() if l.startswith(prefix)]
    expect(r.returncode == 0 and len(line) == 1, f"report should print exactly one {prefix} line", r)
    return line[0][len(prefix):]


def expect_guardrail(p, *quoted):
    r, out = p.check()
    expect(out is not None and out["result"] == "guardrail", "check should report guardrail", r)
    for q in quoted:
        expect(q in r.stdout, f"the refusal should quote {q!r}", r)


def expect_match(p, **kw):
    r, out = p.check(**kw)
    expect(r.returncode == 0 and out is not None and out["result"] == "bytes-match", "check should report bytes-match", r)
    return r, out


# ---------- guardrail scan ----------

def test_clean_source_matches(base):
    expect_match(Project(base))


def test_scan_refuses_assembly(base):
    expect_guardrail(Project(base, source=CLEAN + "void g(void) { __asm nop }\n"), "assembly", "__asm nop")


def each(base, cases):
    """One scratch folder per case, so a test can build several projects."""
    for n, case in enumerate(cases):
        d = Path(base) / str(n)
        d.mkdir()
        yield d, case


def test_scan_sees_code_behind_literals_and_comments(base):
    hidden = ['const char *u = "http://x"; __asm nop',
              "int n = 1'0; __asm nop; int m = 2'0;",
              'const char *r = R"(")"; __asm nop',
              "/* note */ __asm nop",
              "char q = '\"'; __asm nop; char p = '\"';"]
    for d, line in each(base, hidden):
        expect_guardrail(Project(d, source=CLEAN + line + "\n"), "assembly", line)


def test_scan_passes_banned_words_in_literals_and_comments(base):
    src = (CLEAN + 'const char *p = "src\\\\asm\\\\x.c";\n/* was inline asm in the original */\n'
           "// __declspec(naked) once\nint tag = 'asm';\nconst char *s = \"#pragma optimize\";\n")
    expect_match(Project(base, source=src))


def test_scan_refuses_directive_hidden_from_a_line_reader(base):
    hidden = [('#\fpragma optimize("", off)', "pragma"), ('#\vpragma optimize("", off)', "pragma"),
              ('/**/#pragma optimize("", off)', "pragma"), ('/**/%:pragma optimize("", off)', "digraph"),
              ("#define J(a, b) a##b", "token pasting"), ("#define J(a, b) a%:%:b", "digraph")]
    for d, (line, why) in each(base, hidden):
        expect_guardrail(Project(d, source=CLEAN + line + "\n"), why, line.strip())


def test_scan_refuses_naked_and_placement_in_every_spelling(base):
    spelled = [("__declspec(naked) void g(void) {}", "naked"),
               ("void g(void) __attribute__((noinline, naked));", "naked"),
               ("void g(void) __attribute__((__naked__));", "naked"),
               ("[[gnu::naked]] void g(void);", "naked"),
               ('int v __attribute__((__section__(".sdata"))) = 1;', "section placement"),
               ('__declspec(section ".init") void g(void);', "section placement"),
               ('__declspec(allocate(".seg")) int v = 1;', "section placement")]
    allow_all = {"attribute_allow": ["."]}  # no allowlist reaches these
    for d, (line, why) in each(base, spelled):
        expect_guardrail(Project(d, source=CLEAN + line + "\n", config=allow_all), why, line)


def test_scan_holds_attributes_to_the_allowlist(base):
    unlisted = ['void g(void) __attribute__((optimize("O0")));', "__declspec(noinline) void g(void);",
                "[[gnu::noinline]] void g(void);", "void g(void) __attribute__((noinline", ]
    for d, line in each(Path(base), unlisted):
        expect_guardrail(Project(d, source=CLEAN + line + "\n"), "attribute", line)
    d = Path(base) / "listed"
    d.mkdir()
    src = CLEAN + "__declspec(dllimport) int g(void);\nstruct S { char c; } __attribute__((packed));\n"
    expect_match(Project(d, source=src, config={"attribute_allow": [r"^__declspec\(dllimport\)$", r"\(\(packed\)\)"]}))


def test_marker_may_be_a_block_comment(base):
    expect_match(Project(base, source=f"/* @decomp {TID} */\nint f(void) {{ return 1; }} /* MATCH */\n"))


def test_marker_of_a_longer_id_does_not_count(base):
    r, out = Project(base, source=f"// @decomp {TID}0\nint f(void) {{ return 1; }} /* MATCH */\n").check()
    expect(out is not None and out["result"] == "guardrail" and "marker" in r.stdout, "the marker is missing", r)


def test_scan_refuses_unlisted_pragma(base):
    expect_guardrail(Project(base, source=CLEAN + '#pragma optimize("", off)\n'), "pragma", '#pragma optimize("", off)')


def test_scan_refuses_trigraph(base):
    expect_guardrail(Project(base, source=CLEAN + '??=pragma optimize("", off)\n'),
                     "trigraph", '??=pragma optimize("", off)')


def test_scan_refuses_line_continuation(base):
    expect_guardrail(Project(base, source=CLEAN + '#pra\\ \t\ngma optimize("", off)\n'), "line continuation", "#pra\\")


def test_scan_refuses_digraph_directive(base):
    expect_guardrail(Project(base, source=CLEAN + '  %:pragma optimize("", off)\n'),
                     "digraph", '%:pragma optimize("", off)')


def test_scan_refuses_unlisted_pragma_operators(base):
    expect_guardrail(Project(base, source=CLEAN + '__pragma(optimize("", off))\n'),
                     "__pragma", '__pragma(optimize("", off))')


def test_scan_refuses_unlisted_Pragma_operator(base):
    expect_guardrail(Project(base, source=CLEAN + '_Pragma("optimize(\\"\\", off)")\n'), "_Pragma", '_Pragma("optimize')


def test_scan_passes_allowlisted_pragma_operators(base):
    src = CLEAN + '#pragma pack(push, 1)\n__pragma(pack(push, 1))\n_Pragma("pack(pop)")\n'
    expect_match(Project(base, source=src, config={"pragma_allow": [r"#\s*pragma\s+pack\b"]}))


def test_scan_covers_included_project_headers(base):
    for n, bad in enumerate(['??=pragma optimize("", off)', "#define A 1 \\", '%:pragma once', "__pragma(optimize(off))"]):
        d = Path(base) / str(n)
        d.mkdir()
        p = Project(d, source='#include "shared.h"\n' + CLEAN, headers={"shared.h": "int x;\n" + bad + "\nint y;\n"})
        expect_guardrail(p, "shared.h", bad)


def test_scan_follows_a_chain_of_headers(base):
    p = Project(base, source='#include "outer.h"\n' + CLEAN,
                headers={"outer.h": '#include "deep/inner.h"\n', "deep/inner.h": '#include "leaf.h"\n',
                         "deep/leaf.h": "__asm nop\n"})
    expect_guardrail(p, "include/deep/leaf.h", "assembly")


def test_scan_covers_a_header_beside_the_source(base):
    p = Project(base, source='#include "local.h"\n' + CLEAN, files={"src/local.h": "__asm nop\n"})
    expect_guardrail(p, "src/local.h", "assembly")


def test_scan_follows_an_include_spelled_in_another_case(base):
    p = Project(base, source='#include <SHARED.H>\n' + CLEAN, headers={"shared.h": "__asm nop\n"})
    expect_guardrail(p, "include/shared.h", "assembly")


def test_scan_refuses_computed_include(base):
    for d, line in each(base, ['#define H "keep.h"\n#include H', "# include_next KEEP_H", "#import KEEP_H"]):
        expect_guardrail(Project(d, source=CLEAN + line + "\n"), "computed include")


def test_scan_refuses_include_outside_the_project(base):
    outside = ['#include "C:/Temp/x.h"', "#include </tmp/x.h>", '#include "../../x.h"', '#include "..\\\\..\\\\x.h"']
    for d, line in each(base, outside):
        expect_guardrail(Project(d, source=CLEAN + line + "\n"), "include outside the project")


def test_scan_passes_toolchain_and_commented_includes(base):
    src = '#include <windows.h>\n#include "../include/keep.h"\n// #include "C:/Temp/x.h"\n' + CLEAN
    expect_match(Project(base, source=src))


# ---------- debt: accepted, counted and listed ----------

FAKEMATCH_LINE = "int dummy; /* fakematch: keep a register */"


def owed(kind, line, text):
    return {"kind": kind, "line": line, "text": text}


def test_debt_lists_a_steering_line_where_the_rule_allows_it(base):
    for d, line in each(base, [FAKEMATCH_LINE, "int dummy; // fakematch: keep a register"]):
        _, out = expect_match(Project(d, source=CLEAN + line + "\n", config={"fakematch": "allowed"}))
        expect(out["debt"] == [owed("steering", 3, line)], f"the steering line is debt: {out}")


def test_debt_steering_is_refused_when_fakematch_is_forbidden(base):
    p = Project(base, source=CLEAN + FAKEMATCH_LINE + "\n")
    expect_guardrail(p, "fakematch", FAKEMATCH_LINE)
    expect(checked(p)["debt"] == [], "a refusal is not debt")


def test_debt_is_empty_for_a_source_without_any(base):
    lines = ['const char *s = "fakematch: no";',
             "char *at = (char *)p + 4;",                      # no second cast, no dereference
             "int b = *((char *)p + 4);",                      # one cast
             "int n = (int)((char *)p + 4);",                  # an address, not a field
             "int *q = (int *)((char *)p + 4);",               # never dereferenced
             "int e = *(int *)((char *)p + i * 4);",           # an index, not a constant
             "int w = *(int *)((short *)p + 4);",              # not a byte pointer
             "int m = x * (int)((char *)p + 4);",              # a product, not a dereference
             "int c = *(int *)(find((char *)p) + 4);"]         # the byte pointer is an argument
    _, out = expect_match(Project(base, source=CLEAN + "\n".join(lines) + "\n"))
    expect(out["debt"] == [], f"none of these is debt: {out}")


def test_debt_lists_a_field_reached_by_pointer_arithmetic(base):
    lines = ["int a = *(int *)((char *)p + 0x10);",
             "int b = *((int *)((unsigned char *)&obj - 4u));",
             "int c = ((struct S *)((signed char *)p->next[i] + 8))->x;",
             "int d = ((int *)(((const char *)(p)) + 2 * sizeof(int)))[0];",
             "*(volatile short *)(4 + (uint8_t *)p) = 0;",
             "int f = *reinterpret_cast<int *>(reinterpret_cast<char *>(p) + 12);",
             "int g = *(int *)((u8 *)p + i * 4 + 8);",
             "int h = *(int *)((Byte *)p + 8);"]
    headers = {"types.h": "typedef unsigned char u8;\ntypedef u8 Byte;\n"}
    source = CLEAN + '#include "types.h"\n' + "\n".join(lines) + "\n"
    _, out = expect_match(Project(base, source=source, headers=headers))
    expect(out["debt"] == [owed("pointer-arithmetic", n, line) for n, line in enumerate(lines, 4)],
           f"each line is debt: {out}")


def test_debt_ignores_pointer_arithmetic_in_a_comment_or_a_string(base):
    text = "*(int *)((char *)p + 4)"
    source = CLEAN + f'/* {text} */\n// {text}\nconst char *s = "{text}";\n'
    _, out = expect_match(Project(base, source=source))
    expect(out["debt"] == [], f"text that is not code is not debt: {out}")


def test_debt_is_replayed_by_an_unchanged_check(base):
    p, builds = logged_project(base, source=STUCK + FAKEMATCH_LINE + "\n", config={"fakematch": "allowed"})
    first = checked(p)
    again = checked(p)
    expect(again["unchanged"] is True and builds() == 1, f"nothing was built: {again}")
    expect(again["debt"] == first["debt"] == [owed("steering", 3, FAKEMATCH_LINE)], f"the same debt: {again}")


def test_debt_is_counted_in_the_attempt_record_and_changes_no_result(base):
    field = "int a = *(int *)((char *)p + 4);\n"
    source = CLEAN + field + field + FAKEMATCH_LINE + "\n"
    for name, text, want in (("owing", source, {"pointer-arithmetic": 2, "steering": 1}), ("clean", CLEAN + "\n", {})):
        p = Project(sub(base, name), status="claimed", config={"fakematch": "allowed"})
        p.branch(f"w/{TID}", {SOURCE: text})
        r = p.run("verify", TID, "--model", "m")
        expect(r.returncode == 0 and '"result": "bytes-match"' in r.stdout, f"{name}: debt blocks no match", r)
        expect(p.lines("attempts.jsonl")[-1]["debt"] == want, f"{name}: the count per kind: {p.lines('attempts.jsonl')}")


def test_revalidate_header_reaches_tickets_through_a_chain(base):
    p = Project(base, status="matched", source=MARK + '#include "outer.h"\nint f(void) { return K; }\n',
                config={"build": BUILD.replace("open(sys.argv[1]).read()", "open('include/keep.h').read()")},
                headers={"outer.h": '#include "KEEP.H"\n', "keep.h": "/* MATCH */\n"})
    p.branch("r/sym", {"include/keep.h": "/* broken */\n"})
    r = p.run("revalidate", "--ref", "r/sym", "--header", "include/keep.h")
    expect(r.returncode == 5 and f"REGRESSED {TID}" in r.stdout, "the ticket includes the header through another", r)


# ---------- guardrail 5: a unit's own copy of a shared type ----------

SHARED_TYPES = """#pragma once
struct Point { int x; int y; };
class Widget : public Base { int id; };
union Value { int i; float f; };
enum Color { RED, GREEN };
enum class Mode : unsigned char { A, B };
typedef unsigned long Handle;
typedef struct { int w; int h; } Size;
typedef void (__stdcall *Callback)(int, int);
typedef int Row[4], *RowPtr;
using Index = unsigned int;
struct Outer { enum Inner { C }; typedef int size_type; };
typedef struct Opaque Opaque;
struct Later;
"""


def copying(base, line, **kw):
    return Project(base, source=CLEAN + line + "\n", headers={"shared.h": SHARED_TYPES}, **kw)


def test_shared_type_struct_copy_is_refused_with_its_line(base):
    line = "struct Point { int x; };"
    expect_guardrail(copying(base, line), "line 3", "Point", "shared header", line)


def test_shared_type_copy_of_every_kind_is_refused(base):
    lines = ["class Widget { int id; };",
             "union Value { int i; };",
             "enum Color { RED };",
             "enum class Mode : int { A };",
             "typedef unsigned int Handle;",
             "typedef struct tagSize { int w; } Size;",
             "typedef struct Point { int x; } PointAlias;",
             "typedef void (*Callback)(int);",
             "typedef int Row[8];",
             "typedef char *Name, **RowPtr;",
             "using Index = int;",
             "struct Opaque { int x; };",
             "void g(void) { struct Point { int x; } p; }"]
    for d, line in each(base, lines):
        expect_guardrail(copying(d, line), "shared header", line)


def test_shared_type_use_and_forward_declaration_are_accepted(base):
    lines = ["struct Local { struct Point at; Color tint; };",
             "typedef Handle LocalHandle;",
             "typedef struct Point Point;",
             "using Widget = ::Widget;",
             "struct Point; class Widget; union Value; enum class Mode : int;",
             "struct Point origin = {0, 0};",
             "struct Point *find(Handle h) { return 0; }",
             "struct Point corner{1, 2};",
             "int n = sizeof(struct Point);",
             "template <class Widget> void h(Widget w) { }",
             "struct Mine { enum Color { BLUE }; typedef int Handle; };",
             "struct Inner { int x; }; typedef int size_type;",   # nested in the header: Outer's own names
             "struct Later { int x; };"]                          # the header only declares it
    expect_match(copying(base, "\n".join(lines)))


def test_shared_type_name_in_a_comment_or_a_string_is_ignored(base):
    text = "struct Point { int x; }; typedef int Handle;"
    expect_match(copying(base, f'/* {text} */\n// {text}\nconst char *s = "{text}";'))


def test_shared_type_check_builds_again_once_a_header_defines_the_name(base):
    p = Project(base, source=CLEAN + "struct Late { int x; };\n")  # no include reaches the header below
    expect_match(p)
    p.write("include/late.h", "struct Late { int x; };\n")
    expect_guardrail(p, "Late")


def test_shared_type_copy_in_a_search_candidate_is_not_built(base):
    p = search_project(base, headers={"shared.h": SHARED_TYPES})
    r, out = search(p, in_function("PERM_GENERAL(struct Point { int x; };, int right_a;)"))
    expect(out is not None and out["counts"]["guardrail"] == 1, "the copy is refused as in check", r)


def test_revalidate_reports_a_newly_tripped_rule_as_legacy_debt(base):
    p = copying(base, "struct Point { int x; };", status="integrated")
    r = p.run("revalidate")
    expect(r.returncode == 0 and "REGRESSED" not in r.stdout, "a rule switched on later is no regression", r)
    expect(f"LEGACY {TID} on main: " in r.stdout and "struct Point { int x; };" in r.stdout,
           "the legacy debt names the ticket and quotes the line", r)
    expect(p.status() == "revalidated", "the match stands", r)


def test_revalidate_with_a_tripped_rule_and_other_bytes_is_a_regression(base):
    p = Project(base, status="integrated", source=STUCK + "struct Point { int x; };\n",
                headers={"shared.h": SHARED_TYPES})
    r = p.run("revalidate")
    expect(r.returncode == 5 and f"REGRESSED {TID} on main: differ 3" in r.stdout, "bytes that differ regress", r)
    expect("LEGACY" not in r.stdout and p.status() == "regressed", "a regression is not debt", r)


def test_revalidate_candidate_that_switches_a_rule_on_reports_legacy_debt(base):
    p = started_project(base, source=CLEAN + "int goto_not; void g(void) { goto end; end:; }\n")
    p.branch("c/flags", {"decomp.json": config_with(p, banned=[r"\bgoto\b"])})
    r = p.run("revalidate", "--candidate", "c/flags")
    expect(r.returncode == 0 and f"LEGACY {TID} on c/flags: " in r.stdout and "contract ban" in r.stdout,
           "turning a rule on cannot undo a match", r)
    expect_nothing_recorded(p, r)


def test_revalidate_repair_that_adds_a_copied_type_to_a_header_is_legacy_debt(base):
    p = Project(base, status="matched", source=CLEAN + "struct Late { int x; };\n")
    p.branch("r/types", {"include/late.h": "struct Late { int x; };\n"})
    r = p.run("revalidate", "--ref", "r/types")
    expect(r.returncode == 0 and f"LEGACY {TID} on r/types: " in r.stdout, "the shared type is added anyway", r)


def test_revalidate_still_refuses_a_violation_the_ref_itself_writes(base):
    p = Project(base, status="matched", source=MARK + '#include "keep.h"\nint f(void) { return 1; } /* MATCH */\n')
    p.branch("r/asm", {"include/keep.h": "void g(void) { __asm nop }\n"})
    r = p.run("revalidate", "--ref", "r/asm")
    expect(r.returncode == 5 and f"REGRESSED {TID} on r/asm: guardrail" in r.stdout and "LEGACY" not in r.stdout,
           "legacy debt covers what was there before, never what a repair adds", r)


# ---------- the contract's pattern lists ----------

def entry(pattern, reason="the user's own tool writes it"):
    return {"pattern": pattern, "reason": reason}


# Spellings a tool could leave behind. They are this suite's own: the tool holds no list of its own.
LEFTOVERS = {"leftover_patterns": [entry(r"tmpvar_\d+", "invented local"), entry("word4", "invented type")]}
COMMENT_BANS = {"comment_ban_patterns": [entry(r"(?i)\bacmetool\b", "names a tool")]}
PLACEHOLDERS = {"placeholder_patterns": [entry(r"fn_[0-9A-F]{8}", "named after its address")]}


def test_pattern_leftover_identifier_is_refused_with_its_line(base):
    for d, line in each(base, ["int tmpvar_12 = 0;", "word4 total;", "void g(void) { p->tmpvar_3 = 1; }"]):
        expect_guardrail(Project(d, source=CLEAN + line + "\n", config=LEFTOVERS), "line 3", "leftover", line)


def test_pattern_leftover_in_a_comment_a_string_or_part_of_a_name_is_accepted(base):
    source = CLEAN + ('/* tmpvar_1 word4 */\n// word4\nconst char *s = "tmpvar_1 word4";\n'
                      "int my_tmpvar_1, word40;\n#include <word4.h>\n")
    expect_match(Project(base, source=source, config=LEFTOVERS))


def test_pattern_comment_ban_is_refused_with_its_line(base):
    lines = ["// recovered with AcmeTool", "int a; /* acmetool said so */", "/*\n * from acmetool\n */"]
    for d, line in each(base, lines):
        quoted = "from acmetool" if "\n" in line else line
        expect_guardrail(Project(d, source=CLEAN + line + "\n", config=COMMENT_BANS), "comment", "names a tool", quoted)


def test_pattern_comment_ban_ignores_code_strings_and_the_marker(base):
    bans = {"comment_ban_patterns": COMMENT_BANS["comment_ban_patterns"] + [entry("decomp|u0001", "a project word")]}
    source = CLEAN + 'int acmetool = 1;\nconst char *s = "acmetool";\n'
    expect_match(Project(base, source=source, config=bans))


def test_pattern_rules_reach_an_included_project_header(base):
    p = Project(base, source=MARK + '#include "old.h"\nint f(void) { return 1; } /* MATCH */\n',
                headers={"old.h": "// acmetool\nextern int tmpvar_9;\n"}, config=dict(LEFTOVERS, **COMMENT_BANS))
    expect_guardrail(p, "include/old.h: line 1", "include/old.h: line 2")


def test_pattern_placeholder_name_is_debt_and_changes_no_result(base):
    lines = ["int fn_00401000(void) { return fn_00402000(); }", "int renamed(void) { return 0; }",
             '// fn_00403000\nconst char *s = "fn_00403000";']
    _, out = expect_match(Project(base, source=CLEAN + "\n".join(lines) + "\n", config=PLACEHOLDERS))
    expect(out["debt"] == [owed("placeholder-name", 3, lines[0])], f"one debt entry per line of code: {out}")


def test_pattern_placeholder_name_is_counted_in_the_attempt_record(base):
    p = Project(base, status="claimed", config=PLACEHOLDERS)
    p.branch(f"w/{TID}", {SOURCE: CLEAN + "int fn_00401000(void);\n"})
    r = p.run("verify", TID, "--model", "m")
    expect(r.returncode == 0 and '"result": "bytes-match"' in r.stdout, "debt blocks no match", r)
    expect(p.lines("attempts.jsonl")[-1]["debt"] == {"placeholder-name": 1}, f"{p.lines('attempts.jsonl')}")


def test_pattern_lists_absent_or_empty_switch_their_rules_off(base):
    source = CLEAN + "int tmpvar_12; word4 w; // recovered with acmetool\nint fn_00401000(void);\n"
    empty = {"leftover_patterns": [], "comment_ban_patterns": [], "placeholder_patterns": []}
    for d, config in each(base, [{}, empty]):
        _, out = expect_match(Project(d, source=source, config=config))
        expect(out["debt"] == [], f"the tool has no entry of its own: {out}")


def test_pattern_bad_entry_is_rejected_naming_the_list_and_the_entry(base):
    cases = [("leftover_patterns", entry("tmp(")), ("comment_ban_patterns", {"pattern": "acme"}),
             ("placeholder_patterns", {"pattern": "fn_.*", "reason": "  "}),
             ("leftover_patterns", {"reason": "no pattern"}), ("comment_ban_patterns", "acme")]
    for d, (key, bad) in each(base, cases):
        r = Project(d, config={key: [entry("fine"), bad]}).run("check", TID)
        expect(r.returncode == 1 and key in r.stderr and "entry 2" in r.stderr and json.dumps(bad) in r.stderr,
               f"{key} {bad!r} should be rejected by name", r)
    r = Project(sub(base, "shape"), config={"leftover_patterns": "tmp"}).run("check", TID)
    expect(r.returncode == 1 and "leftover_patterns" in r.stderr and "list" in r.stderr, "not a list", r)


def test_pattern_leftover_in_a_search_candidate_is_not_built(base):
    p = search_project(base, config=LEFTOVERS)
    r, out = search(p, in_function("PERM_GENERAL(int tmpvar_1;, int right_a;)"))
    expect(out is not None and out["counts"]["guardrail"] == 1, "the leftover is refused as in check", r)


def test_pattern_added_after_a_match_is_legacy_debt_at_revalidate(base):
    line = "int tmpvar_12; // acmetool"
    p = Project(base, status="integrated", source=CLEAN + line + "\n", config=dict(LEFTOVERS, **COMMENT_BANS))
    r = p.run("revalidate")
    expect(r.returncode == 0 and "REGRESSED" not in r.stdout, "a list added later is no regression", r)
    expect(r.stdout.count(f"LEGACY {TID} on main: ") == 2 and line in r.stdout, "both rules, with the line", r)
    expect(p.status() == "revalidated", "the match stands", r)


def test_pattern_added_by_a_candidate_is_legacy_debt(base):
    p = started_project(base, source=CLEAN + "int tmpvar_12;\n")
    p.branch("c/lists", {"decomp.json": config_with(p, **LEFTOVERS)})
    r = p.run("revalidate", "--candidate", "c/lists")
    expect(r.returncode == 0 and f"LEGACY {TID} on c/lists: " in r.stdout, "turning a list on undoes nothing", r)
    expect_nothing_recorded(p, r)


def test_pattern_keys_are_listed_by_contract_keys_as_optional(base):
    p = Project(base)
    p.write("DECOMP.md", "# contract\n- Fakematch rule: forbidden\n- Template search: allowed\n")
    r = p.run("contract-keys")
    expect(r.returncode == 0 and json.loads(r.stdout) == {"template_search": True, "fakematch": "forbidden"},
           "no value is printed for a list", r)
    for key in ("leftover_patterns", "comment_ban_patterns", "placeholder_patterns"):
        expect(f"optional key `{key}`" in r.stderr, f"{key} should be listed as optional", r)


# ---------- target editions ----------

def sub(base, name):
    """A fresh folder under base, for a test that builds more than one project."""
    d = Path(base) / name
    d.mkdir()
    return d


# ---- report: debt per kind, and DEBT.md ----

DEBT_BODIES = {
    "steering": "int a(void) { return 1; } /* MATCH */ " + FAKEMATCH_LINE,
    "pointer-arithmetic": "int b(char *p) { return *(int *)((char *)p + 4); } /* MATCH */",
    "placeholder-name": "int fn_00401000(void) { return 2; } /* MATCH */",
    "legacy": "int c(void) { goto end; end: return 3; } /* MATCH */",
    "clean": "int d(void) { return 4; } /* MATCH */",
}
DEBT_KINDS = ("steering", "pointer-arithmetic", "placeholder-name", "legacy")
DEBT_CONFIG = dict(PLACEHOLDERS, fakematch="allowed", banned=[r"\bgoto\b"])


def debt_project(base, bodies, statuses=(), **kw):
    """A project whose one unit holds a function per body, each under its marker, at 0x401000, 0x401100 and on.
    Every ticket is integrated unless `statuses` says otherwise, in order."""
    ids = [tid_at(0x401000 + 0x100 * i) for i in range(len(bodies))]
    source = "".join(f"// @decomp {i}\n{b}\n" for i, b in zip(ids, bodies))
    kw["config"] = dict(DEBT_CONFIG, **kw.get("config", {}))
    p = Project(base, source=source, status="integrated", **kw)
    p.write("inventory.json", '{"units": [], "functions": []}\n')
    for i, tid in enumerate(ids):
        st = statuses[i] if i < len(statuses) else "integrated"
        p.write(f"tickets/{UNIT}/{tid}.md", ticket_text(tid, f"0x{0x401000 + 0x100 * i:08X}", SOURCE, st))
    p.git("add", "-A")
    p.git("commit", "-q", "-m", "tickets")
    return p, ids


def debt_line(p):
    return report_line(p.run("report"), "debt:").strip()


def debt_list(p):
    """DEBT.md as {kind: [ticket ids]}."""
    out, kind = {}, None
    p.run("report")
    for line in (p.root / "DEBT.md").read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            kind = line[3:].split()[0]
            out[kind] = []
        elif line.startswith("- "):
            out[kind].append(line[2:])
    return out


def test_report_counts_the_matched_functions_carrying_each_kind_of_debt(base):
    p, ids = debt_project(base, list(DEBT_BODIES.values()))
    want = "steering 1, pointer-arithmetic 1, placeholder-name 1, legacy 1 (4 matched functions affected)"
    expect(debt_line(p) == want, f"one function per kind: {debt_line(p)}")
    expect(debt_list(p) == {"steering": [ids[0]], "pointer-arithmetic": [ids[1]], "placeholder-name": [ids[2]],
                            "legacy": [ids[3]]}, f"DEBT.md names each ticket under its kind: {debt_list(p)}")


def test_report_gives_a_debt_line_to_the_function_whose_marker_precedes_it(base):
    two = DEBT_BODIES["steering"] + "\n" + DEBT_BODIES["pointer-arithmetic"].replace("int b", "int e")
    p, ids = debt_project(base, [DEBT_BODIES["clean"], two, DEBT_BODIES["clean"]])
    expect(debt_list(p)["steering"] == [ids[1]] and debt_list(p)["pointer-arithmetic"] == [ids[1]],
           f"both belong to the second function: {debt_list(p)}")
    expect(debt_line(p).endswith("(1 matched functions affected)"), f"counted once: {debt_line(p)}")


def test_report_lists_a_function_under_every_kind_it_carries(base):
    both = DEBT_BODIES["steering"] + "\n" + DEBT_BODIES["placeholder-name"]
    p, ids = debt_project(base, [both])
    got = debt_list(p)
    expect(got["steering"] == got["placeholder-name"] == [ids[0]], f"under each kind: {got}")
    expect(debt_line(p).endswith("(1 matched functions affected)"), f"one function: {debt_line(p)}")


def test_report_has_a_zero_line_and_an_empty_list_for_a_project_without_debt(base):
    p, _ = debt_project(base, [DEBT_BODIES["clean"]])
    expect(debt_line(p) == "steering 0, pointer-arithmetic 0, placeholder-name 0, legacy 0 (0 matched functions affected)",
           debt_line(p))
    expect(debt_list(p) == {k: [] for k in DEBT_KINDS}, f"{debt_list(p)}")


def test_report_drops_debt_once_the_integration_branch_no_longer_holds_it(base):
    p, ids = debt_project(base, list(DEBT_BODIES.values()))
    expect("steering 1" in debt_line(p), "owed first")
    paid = (p.root / SOURCE).read_text(encoding="utf-8").replace(FAKEMATCH_LINE, "")
    p.write(SOURCE, paid)
    p.git("commit", "-q", "-am", "pay")
    expect(debt_line(p).startswith("steering 0,") and ids[0] not in debt_list(p)["steering"],
           f"paid debt is gone: {debt_line(p)}")


def test_report_does_not_count_debt_in_an_unmatched_function(base):
    p, ids = debt_project(base, [DEBT_BODIES["steering"], DEBT_BODIES["legacy"]], statuses=("open", "claimed"))
    expect(debt_line(p).endswith("(0 matched functions affected)") and not any(debt_list(p).values()),
           f"only matched functions count: {debt_line(p)}")


def test_report_reads_the_integration_branch_and_not_the_checkout(base):
    p, ids = debt_project(base, [DEBT_BODIES["steering"]])
    p.branch("w/x", {SOURCE: CLEAN})
    p.git("checkout", "-q", "w/x")
    expect(debt_line(p).startswith("steering 1,"), "the integration branch's source is the one read")


def test_report_percentage_matched_ignores_debt(base):
    p, _ = debt_project(base, list(DEBT_BODIES.values()))
    clean, _ = debt_project(sub(base, "c"), [DEBT_BODIES["clean"]] * 5)
    got = [report_line(q.run("report"), "functions:") for q in (p, clean)]
    expect(got[0] == got[1], f"debt changes no percentage: {got}")


def test_doctor_reports_the_template_search_and_fakematch_rules(base):
    r = Project(base, config={"template_search": False, "fakematch": "allowed"}).run("doctor")
    expect(r.returncode == 0 and "template search: not allowed" in r.stdout and "fakematch: allowed" in r.stdout,
           "doctor should print both rules from decomp.json", r)
    r = Project(sub(base, "b"), config={"template_search": True, "fakematch": "forbidden"}).run("doctor")
    expect(r.returncode == 0 and "template search: allowed" in r.stdout and "fakematch: forbidden" in r.stdout,
           "doctor should print the other values too", r)


def test_doctor_names_the_upgrade_when_the_rule_keys_are_missing(base):
    p = Project(base)
    cfg = json.loads((p.root / "decomp.json").read_text())
    del cfg["template_search"], cfg["fakematch"]
    (p.root / "decomp.json").write_text(json.dumps(cfg))
    r = p.run("doctor")
    expect(r.returncode == 1 and "template_search" in r.stderr and "fakematch" in r.stderr
           and "skill-upgrade" in r.stderr and "doctor: ok" not in r.stdout, "doctor should name the upgrade step", r)


def test_upgrade_maps_an_old_permuter_line_to_template_search(base):
    for line, want in (("Permuter: allowed", True), ("Permuter: not allowed", False),
                       ("Permuter: allowed, and its output is fakematch-governed.", True)):
        p = Project(sub(base, str(len(line))))
        p.write("DECOMP.md", f"# contract\n- Fakematch rule: `forbidden`\n- {line}\n")
        r = p.run("contract-keys")
        expect(r.returncode == 0 and json.loads(r.stdout) == {"template_search": want, "fakematch": "forbidden"},
               f"{line!r} should read as template_search {want}", r)
    p = Project(sub(base, "n"))
    p.write("DECOMP.md", "# contract\n- Fakematch rule: allowed with a fakematch: comment (ADR)\n"
                         "- Template search: not allowed\n- Permuter: allowed\n")
    r = p.run("contract-keys")
    expect(json.loads(r.stdout) == {"template_search": False, "fakematch": "allowed"},
           "a template-search line wins over a permuter line", r)


def test_upgrade_reads_contract_bullets_through_markdown_emphasis(base):
    want = {"template_search": False, "fakematch": "allowed"}
    contracts = (
        ("bold, colon inside", "- **Fakematch rule:** allowed, with a note\n- **Permuter:** not allowed (ADR 0003).\n"),
        ("bold, colon outside", "- **Fakematch rule**: allowed\n- **Template search**: not allowed\n"),
        ("italic asterisk", "- *Fakematch rule:* allowed\n- *Template search*: not allowed\n"),
        ("italic underscore", "- _Fakematch rule:_ allowed\n- _Permuter_: not allowed\n"),
        ("backtick name", "- `Fakematch rule`: allowed\n- `Template search:` not allowed\n"),
        ("backtick value", "- **Fakematch rule:** `allowed`\n- **Template search:** `not allowed`\n"),
        ("emphasised value", "* **Fakematch rule:** **allowed**\n* __Template search:__ _not allowed_\n"),
        ("plain", "- Fakematch rule: allowed\n- Template search: not allowed\n"),
    )
    for i, (name, bullets) in enumerate(contracts):
        p = Project(sub(base, f"c{i}"))
        p.write("DECOMP.md", "# contract\n" + bullets)
        r = p.run("contract-keys")
        expect(r.returncode == 0 and json.loads(r.stdout) == want, f"a contract with {name} bullets should read", r)
    p = Project(sub(base, "on"))
    p.write("DECOMP.md", "# contract\n- **Fakematch rule:** forbidden\n- **Template search:** allowed\n")
    r = p.run("contract-keys")
    expect(r.returncode == 0 and json.loads(r.stdout) == {"template_search": True, "fakematch": "forbidden"},
           "bold bullets should give the other values too", r)
    p = Project(sub(base, "unclear"))
    p.write("DECOMP.md", "# contract\n- **Fakematch rule:** allowed\n- **Template search:** see the ADR\n")
    r = p.run("contract-keys")
    expect(r.returncode == 1 and "missing or unclear" in r.stderr and not r.stdout.strip(),
           "a line that says neither should still stop", r)


def test_doctor_reports_the_rules_of_a_project_upgraded_from_a_bold_contract(base):
    p = Project(base)
    cfg = json.loads((p.root / "decomp.json").read_text())
    del cfg["template_search"], cfg["fakematch"]
    (p.root / "decomp.json").write_text(json.dumps(cfg))
    p.write("DECOMP.md", "# contract\n- **Fakematch rule:** allowed, with a note\n- **Permuter:** not allowed (ADR 0003).\n")
    r = p.run("contract-keys")
    expect(r.returncode == 0, "the upgrade should read a bold-bullet contract", r)
    cfg.update(json.loads(r.stdout))
    (p.root / "decomp.json").write_text(json.dumps(cfg))
    r = p.run("doctor")
    expect(r.returncode == 0 and "template search: not allowed" in r.stdout and "fakematch: allowed" in r.stdout,
           "doctor should print the rules the upgrade wrote", r)


def test_doctor_passes_legacy_single_hash_manifest(base):
    r = Project(base).run("doctor")
    expect(r.returncode == 0 and "doctor: ok" in r.stdout and "target ok" in r.stdout, "legacy manifest should pass", r)


def test_doctor_refuses_other_file_under_legacy_manifest(base):
    r = Project(base, target=STORE).run("doctor")
    expect(r.returncode == ENV_EXIT and "ENVIRONMENT: target" in r.stderr, "another file should exit 6", r)


def test_doctor_prints_whole_file_edition(base):
    r = Project(base, manifest=editions_manifest()).run("doctor")
    expect(r.returncode == 0 and "retail 1.0" in r.stdout, "doctor should name the recognised edition", r)


def test_doctor_names_known_wrong_edition_with_its_message(base):
    r = Project(base, manifest=editions_manifest(), target=WRONG).run("doctor")
    expect(r.returncode == ENV_EXIT, "known-wrong edition should exit 6", r)
    expect("2021 update" in r.stderr and "roll back to the 1.0 depot" in r.stderr, "name and message should print", r)


def test_doctor_accepts_edition_matching_enough_probes(base):
    r = Project(base, manifest=editions_manifest(), target=STORE).run("doctor")
    expect(r.returncode == 0 and "store re-release" in r.stdout, "probe edition should pass by name", r)
    expect("2 of 3" in r.stdout, "doctor should say how many probes matched", r)


def test_doctor_refuses_too_few_probes_with_the_count(base):
    r = Project(base, manifest=editions_manifest(), target=OTHER).run("doctor")
    expect(r.returncode == ENV_EXIT and "1 of 3" in r.stderr, "unrecognised file should print the probe count", r)


def hermetic_path(base, own=None):
    """A PATH holding only git and the test's own folder, where looking up gh finds nothing but the test's fake.

    `own` is the folder holding the fake gh; when omitted, an empty one is created. On Windows a link to git's
    launcher does not work, so git's own folder stands in for the link folder."""
    own = Path(own) if own else Path(base) / "empty-path"
    own.mkdir(exist_ok=True)
    git = Path(shutil.which("git"))
    if os.name == "nt":
        git_dir = git.parent
    else:
        git_dir = Path(base) / "git-only"
        git_dir.mkdir(exist_ok=True)
        if not (git_dir / "git").exists():
            (git_dir / "git").symlink_to(git)
    path = os.pathsep.join([str(own), str(git_dir)])
    found = shutil.which("gh", path=path)
    if found and Path(found).parent.resolve() != own.resolve():
        raise AssertionError(f"the test PATH finds a gh other than the fake: {found}")
    return path


def gh_project(base):
    return Project(base, config={"github": {"enabled": True, "repo": "o/r"}})


def one_line(r):
    return len(r.all.strip().splitlines()) == 1 and "Traceback" not in r.all


def test_sync_without_gh_on_path_exits_6_with_one_line(base):
    r = gh_project(base).run("sync", env={"PATH": hermetic_path(base)})
    expect(r.returncode == ENV_EXIT, "sync without gh should exit 6", r)
    expect("gh" in r.all and "not found on PATH" in r.all and one_line(r), "one line saying gh was not found", r)


def test_sync_with_gh_not_logged_in_exits_6_with_one_line(base):
    bin_dir = Path(base) / "fake-bin"
    bin_dir.mkdir()
    if os.name == "nt":
        (bin_dir / "gh.cmd").write_text("@echo off\r\nexit /b 1\r\n")
    else:
        (bin_dir / "gh").write_text("#!/bin/sh\nexit 1\n")
        (bin_dir / "gh").chmod(0o755)
    r = gh_project(base).run("sync", env={"PATH": hermetic_path(base, bin_dir)})
    expect(r.returncode == ENV_EXIT, "sync with gh logged out should exit 6", r)
    expect("gh" in r.all and "not logged in" in r.all and one_line(r), "one line saying gh is not logged in", r)


def test_sync_disabled_does_not_check_gh(base):
    r = Project(base).run("sync", env={"PATH": hermetic_path(base)})
    expect(r.returncode == 0 and "disabled" in r.stdout, "disabled sync should print so and exit 0", r)


def test_doctor_is_unchanged_without_gh(base):
    r = gh_project(base).run("doctor", env={"PATH": hermetic_path(base)})
    expect(r.returncode == 0 and "doctor: ok" in r.stdout and "gh" not in r.all, "doctor ignores gh", r)


def test_check_stops_on_function_the_edition_holds_differently(base):
    p = Project(base, manifest=editions_manifest(), target=STORE)
    r = p.run("check", TID)
    expect(r.returncode == ENV_EXIT, "check should exit 6 on a differs address", r)
    expect("store re-release" in r.stderr and ADDRESS.lower() in r.stderr.lower(), "it should say why", r)
    expect('"result"' not in r.stdout, "nothing should be built", r)
    r = p.run("check", TID)  # the cached environment check must not lose the edition
    expect(r.returncode == ENV_EXIT, "the second check should exit 6 too", r)


def test_verify_records_nothing_on_function_the_edition_holds_differently(base):
    p = Project(base, manifest=editions_manifest(), target=STORE, status="claimed")
    p.branch(f"w/{TID}", {SOURCE: CLEAN + "/* w */\n"})
    r = p.run("verify", TID, "--model", "m")
    expect(r.returncode == ENV_EXIT, "verify should exit 6 on a differs address", r)
    expect(not (p.root / "ledger").exists(), "no ledger record should be written", r)
    expect(p.status() == "claimed", "the ticket should not change", r)


def test_check_runs_on_the_whole_file_edition_of_the_same_contract(base):
    expect_match(Project(base, manifest=editions_manifest()))


def test_differs_may_name_a_function_by_its_key(base):
    m = editions_manifest()
    m["target"]["editions"][1]["differs"] = ["00401000"]
    r = Project(base, manifest=m, target=STORE).run("check", TID)
    expect(r.returncode == ENV_EXIT and "store re-release" in r.stderr, "check should exit 6 on a differs key", r)


def test_revalidate_skips_on_the_integration_branch_and_says_so(base):
    p = Project(base, manifest=editions_manifest(), target=STORE, status="integrated")
    r = p.run("revalidate")
    expect(r.returncode == 0 and f"SKIPPED {TID}" in r.stdout and "1 skipped" in r.stdout, "it should skip, exit 0", r)
    expect(p.status() == "integrated", "the ticket should not change", r)


def test_revalidate_does_not_accept_a_repair_it_could_not_measure(base):
    p = Project(base, manifest=editions_manifest(), target=STORE, status="matched")
    p.branch("r/sym", {"include/keep.h": "/* shared, repaired */\n"})
    r = p.run("revalidate", "--ref", "r/sym")
    expect(r.returncode == ENV_EXIT and f"SKIPPED {TID}" in r.stdout, "an unmeasured repair should exit 6", r)
    expect("not proven here" in r.stderr, "it should say the repair is unproven", r)


# ---- functions named by more than an address ----

def inventory(*functions):
    return {"inventory.json": json.dumps({
        "units": [{"id": UNIT, "source": SOURCE, "start": "0", "end": "0"}],
        "functions": [dict({"size": 8, "unit": UNIT, "scope": "in"}, **f) for f in functions]})}


def tickets_of(p):
    return sorted(f.stem for f in (p.root / "tickets" / UNIT).glob("*.md"))


def test_tickets_and_patterns_for_a_64_bit_target(base):
    p = Project(base, files=inventory({"address": "0x0000000140001000"}))
    r = p.run("gen-tickets")
    expect(r.returncode == 0 and "u0001-140001000" in tickets_of(p), f"got {tickets_of(p)}", r)
    text = (p.root / f"tickets/{UNIT}/u0001-140001000.md").read_text()
    expect("expected: expected/140001000.bin" in text and "address: 0x140001000" in text, text, r)
    p.write("PATTERNS.md", "# Patterns\n- a => b [proven: u0001-140001000] [added: 1789000000]\n")
    r = p.run("report")
    expect(r.returncode == 0 and "PATTERN-MALFORMED" not in r.stdout, "a 64-bit ticket id is well formed", r)
    expect("PATTERN-UNPROVEN: line 2" in r.stdout, "the line should be read as a pattern", r)


def test_functions_sharing_an_address_need_keys(base):
    shared = [{"address": "0x80101000"}, {"address": "0x80101000"}]
    r = Project(base, files=inventory(*shared)).run("gen-tickets")
    expect(r.returncode != 0 and "share the key" in r.stderr, "two functions at one address should stop", r)


def test_keyed_and_bank_addressed_functions_get_their_own_tickets(base):
    d = Path(base) / "keys"
    d.mkdir()
    p = Project(d, files=inventory({"address": "0x80101000", "key": "ovl1_80101000"},
                                   {"address": "0x80101000", "key": "ovl2_80101000"}))
    r = p.run("gen-tickets")
    expect(r.returncode == 0 and {"u0001-ovl1_80101000", "u0001-ovl2_80101000"} <= set(tickets_of(p)),
           f"got {tickets_of(p)}", r)
    expect("expected: expected/ovl2_80101000.bin" in (p.root / f"tickets/{UNIT}/u0001-ovl2_80101000.md").read_text(),
           "each key should name its own expected file", r)
    expect(p.run("gen-specs").returncode == 0 and "u0001-ovl1_80101000" in (p.root / "units/u0001.md").read_text(),
           "the unit spec should list tickets by key")
    d = Path(base) / "banks"
    d.mkdir()
    p = Project(d, files=inventory({"address": "03:8000"}, {"address": "02:C000"}))
    r = p.run("gen-tickets")
    expect(r.returncode == 0 and {"u0001-02_C000", "u0001-03_8000"} <= set(tickets_of(p)), f"got {tickets_of(p)}", r)
    r = p.run("next", "--n", "5")
    expect(r.returncode == 0, "a bank:offset address should sort", r)


# ---------- next: smallest first ----------

def add_ticket(p, unit, key, tier, size, address, status="open"):
    text = ticket_text(f"{unit}-{key}", address, SOURCE, status)
    text = text.replace("tier: SMALL", f"tier: {tier}").replace("size: 37", f"size: {size}")
    p.write(f"tickets/{unit}/{unit}-{key}.md", text)


def listed(r):
    return [line.split()[0] for line in r.stdout.splitlines()]


def events(p):
    f = p.root / "ledger" / "events.jsonl"
    return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []


def test_next_lists_tiny_in_unstarted_unit_before_small_in_started_unit(base):
    p = Project(base, status="integrated")
    p.write(f"tickets/{UNIT}/{UNIT}-00402000.md", ticket_text(f"{UNIT}-00402000", "0x00402000", SOURCE, "open"))
    add_ticket(p, "u0002", "00500000", "TINY", 4, "0x00500000")
    expect(listed(p.run("next", "--n", "5")) == ["u0002-00500000", f"{UNIT}-00402000"], "TINY should come first")


def test_next_lists_smaller_before_lower_address_within_a_tier(base):
    p = Project(base)
    add_ticket(p, "u0002", "00300000", "SMALL", 50, "0x00300000")
    add_ticket(p, "u0003", "00600000", "SMALL", 10, "0x00600000")
    expect(listed(p.run("next", "--n", "5")) == ["u0003-00600000", TID, "u0002-00300000"], "size, then address")


def test_next_injects_no_large_ticket_into_a_small_batch(base):
    p = Project(base)
    add_ticket(p, "u0002", "00500000", "TINY", 4, "0x00500000")
    add_ticket(p, "u0003", "00600000", "LARGE", 900, "0x00600000")
    expect(listed(p.run("next", "--n", "2")) == ["u0002-00500000", TID], "no LARGE in a batch of two")


def test_next_first_lists_the_ticket_first_and_records_one_event(base):
    p = Project(base)
    add_ticket(p, "u0002", "00500000", "TINY", 4, "0x00500000")
    r = p.run("next", "--n", "5", "--first", TID, "--reason", "user asked")
    expect(r.returncode == 0 and listed(r) == [TID, "u0002-00500000"], "ticket first", r)
    ev = [e for e in events(p) if e["event"] == "out-of-order"]
    expect(len(ev) == 1 and ev[0]["ticket"] == TID and ev[0]["reason"] == "user asked", f"got {ev}", r)


def test_next_first_refused_without_reason_or_on_a_ticket_not_ready(base):
    p = Project(base)
    r = p.run("next", "--first", TID)
    expect(r.returncode != 0, "--first without --reason should fail", r)
    q = Project(Path(base) / "claimed", status="claimed") if (Path(base) / "claimed").mkdir() is None else None
    r2 = q.run("next", "--first", TID, "--reason", "x")
    expect(r2.returncode != 0, "a claimed ticket is not ready", r2)
    expect(not events(p) and not events(q), "no event should be appended")


# ---------- symbol map ----------

def test_diff_adapter_receives_symbol_map_path(base):
    p = Project(base)
    r, out = expect_match(p)
    line = Path(out["report"]).read_text().splitlines()[0]
    expect(line.startswith("symbols="), "the report should hold the path the adapter received", r)
    expect(Path(line[len("symbols="):]).samefile(p.root / "symbols.json"), f"wrong symbol map path: {line}", r)


def test_verify_accepts_clean_writer_branch(base):
    p = Project(base, status="claimed")
    p.branch(f"w/{TID}", {SOURCE: CLEAN + "/* w */\n"})
    r = p.run("verify", TID, "--model", "m")
    expect(r.returncode == 0 and '"result": "bytes-match"' in r.stdout, "verify should record bytes-match", r)
    ev = (p.root / "ledger" / "evidence" / f"{TID}-a001.txt").read_text()
    expect(ev.splitlines()[0].replace("\\", "/").endswith("/symbols.json"), f"evidence lacks the symbol map path: {ev}", r)


def test_verify_refuses_an_unknown_category_and_takes_none(base):
    p = Project(base, status="claimed")
    p.branch(f"w/{TID}", {SOURCE: CLEAN + "/* w */\n"})
    r = p.run("verify", TID, "--model", "m", "--category", "bogus")
    expect(r.returncode != 0 and "unknown category" in r.stderr, "an unknown category should still stop", r)
    r = p.run("verify", TID, "--model", "m", "--category", "none")
    expect(r.returncode == 0 and '"result": "bytes-match"' in r.stdout, "verify should take category none", r)


def test_verify_rejects_writer_branch_touching_symbol_map(base):
    p = Project(base, status="claimed")
    p.branch(f"w/{TID}", {SOURCE: CLEAN + "/* w */\n", "symbols.json": '{"f": "0x00401000"}\n'})
    r = p.run("verify", TID, "--model", "m")
    expect(r.returncode == 4 and '"result": "guardrail"' in r.stdout, "verify should record guardrail", r)
    ev = (p.root / "ledger" / "evidence" / f"{TID}-a001.txt").read_text()
    expect("guarded" in ev and "symbols.json" in ev, f"evidence should name the guarded path: {ev}", r)


def test_verify_names_status_files_swept_onto_a_writer_branch(base):
    p = Project(base, status="claimed")
    p.branch(f"w/{TID}", {SOURCE: CLEAN + "/* w */\n", f"tickets/{TID}.md": "status: open\n"})
    r = p.run("verify", TID, "--model", "m")
    expect(r.returncode == 4 and '"result": "guardrail"' in r.stdout, "verify should record guardrail", r)
    ev = (p.root / "ledger" / "evidence" / f"{TID}-a001.txt").read_text()
    expect("status files" in ev and "too broadly" in ev, f"evidence should name status files and a broad commit: {ev}", r)


def test_revalidate_accepts_repair_branch_touching_symbol_map(base):
    p = Project(base, status="matched")
    p.branch("r/sym", {"symbols.json": '{"f": "0x00401000"}\n', "include/keep.h": "/* shared, repaired */\n"})
    r = p.run("revalidate", "--ref", "r/sym")
    expect(r.returncode == 0 and "revalidated 1 on r/sym: 0 regressed" in r.stdout, "the repair should be accepted", r)


def test_revalidate_rejects_repair_branch_touching_source(base):
    p = Project(base, status="matched")
    p.branch("r/bad", {"symbols.json": '{"f": "0x00401000"}\n', SOURCE: CLEAN + "/* r */\n"})
    r = p.run("revalidate", "--ref", "r/bad")
    expect(r.returncode == 5 and SOURCE in r.stderr, "a repair may not touch a unit's source", r)


def test_revalidate_rejects_repair_that_breaks_a_match(base):
    p = Project(base, status="matched", source=MARK + '#include "keep.h"\nint f(void) { return K; }\n',
                config={"build": BUILD.replace("open(sys.argv[1]).read()", "open('include/keep.h').read()")},
                headers={"keep.h": "/* MATCH */\n"})
    p.branch("r/sym", {"symbols.json": '{"f": "0x00401004"}\n', "include/keep.h": "/* broken */\n"})
    r = p.run("revalidate", "--ref", "r/sym")
    expect(r.returncode == 5 and f"REGRESSED {TID}" in r.stdout, "a regression should reject the repair", r)


# ---------- candidate ref ----------

NEVER_MATCHES = PY + ' -c "import json;print(json.dumps(dict(match=False,differ_bytes=3)))"'
TOOL_MARKER = "the candidate's own copy ran"


def started_project(base, **kw):
    """A project past decomp-start: both tags set, its one ticket integrated unless told otherwise."""
    kw.setdefault("status", "integrated")
    files = {"inventory.json": '{"units": [], "functions": []}\n', "expected/00401000.bin": "old\n"}
    p = Project(base, files=dict(files, **kw.pop("files", {})), **kw)
    p.git("tag", "decomp-start")
    return p


def config_with(p, **changes):
    return json.dumps(dict(json.loads((p.root / "decomp.json").read_text()), **changes), indent=1)


def expect_nothing_recorded(p, r, status="integrated"):
    expect(not (p.root / "ledger").exists(), "a candidate run should write no ledger record", r)
    expect(p.git("status", "--porcelain").strip() == "", "the checkout should be left as it was", r)
    held = len(list((p.root / "tickets").glob("*/*.md")))
    expect(p.statuses() == {status: held}, "the tickets should not change", r)


def test_candidate_may_change_paths_frozen_by_either_tag(base):
    p = started_project(base)
    p.branch("c/flags", {"DECOMP.md": "# contract, changed\n", "decomp.json": config_with(p, banned=["goto"]),
                         "inventory.json": '{"units": [], "functions": [], "redo": 1}\n',
                         "expected/00401000.bin": "new\n"})
    r = p.run("revalidate", "--candidate", "c/flags")
    expect(r.returncode == 0 and "revalidated 1 on c/flags: 0 regressed, 0 skipped" in r.stdout,
           "a candidate that keeps every match should exit 0", r)
    expect_nothing_recorded(p, r)


def test_candidate_must_be_a_c_branch(base):
    p = started_project(base)
    p.branch("r/sym", {"include/keep.h": "/* shared, repaired */\n"})
    p.branch("flags", {"DECOMP.md": "# contract, changed\n"})
    for ref in ("r/sym", "flags", "c/", "c/no-such-branch", "decomp-setup"):
        r = p.run("revalidate", "--candidate", ref)
        expect(r.returncode not in (0, 5, ENV_EXIT) and "c/<slug>" in r.stderr, f"{ref} should be refused", r)
        expect("revalidated" not in r.stdout, f"nothing should be rebuilt for {ref}", r)


def test_candidate_is_judged_by_its_own_copy_of_the_tool(base):
    p = started_project(base)
    head = "def main():\n    global ROOT, CFG\n"
    tool = TOOL.read_text(encoding="utf-8")
    assert head in tool
    p.branch("c/tool", {"tools/decomp.py": tool.replace(head, head + f'    print("{TOOL_MARKER}")\n')})
    r = p.run("revalidate", "--candidate", "c/tool")
    expect(r.returncode == 0 and TOOL_MARKER in r.stdout, "the candidate's copy of the tool should do the rebuild", r)
    expect(TOOL_MARKER not in p.run("report").stdout, "the checkout's own copy should be untouched")


def test_candidate_that_breaks_a_match_lists_it_and_records_nothing(base):
    p = started_project(base)
    p.branch("c/diff", {"decomp.json": config_with(p, diff=NEVER_MATCHES)})
    r = p.run("revalidate", "--candidate", "c/diff")
    expect(r.returncode == 5 and f"REGRESSED {TID}" in r.stdout and "1 regressed" in r.stdout,
           "a broken match should be listed, with a nonzero exit", r)
    expect_nothing_recorded(p, r)


def test_candidate_it_could_not_measure_exits_6(base):
    p = started_project(base, manifest=editions_manifest(), target=STORE)
    p.branch("c/flags", {"DECOMP.md": "# contract, changed\n"})
    r = p.run("revalidate", "--candidate", "c/flags")
    expect(r.returncode == ENV_EXIT and f"SKIPPED {TID}" in r.stdout, "an unmeasured candidate should exit 6", r)
    expect("not proven here" in r.stderr, "it should say the candidate is unproven", r)
    expect_nothing_recorded(p, r)


def test_candidate_rebuilds_the_tickets_the_project_holds_matched(base):
    p = started_project(base)
    p.branch("c/diff", {"decomp.json": config_with(p, diff=NEVER_MATCHES)})
    ticket = p.root / f"tickets/{UNIT}/{TID}.md"  # matched after the candidate branched, and not committed
    ticket.write_text(ticket.read_text().replace("status: integrated", "status: open"))
    p.git("commit", "-q", "-am", "an open ticket")
    r = p.run("revalidate", "--candidate", "c/diff")
    expect(r.returncode == 0 and "revalidated 0 on c/diff" in r.stdout, "an open ticket is not rebuilt", r)
    ticket.write_text(ticket.read_text().replace("status: open", "status: matched"))
    r = p.run("revalidate", "--candidate", "c/diff")
    expect(r.returncode == 5 and f"REGRESSED {TID}" in r.stdout, "the project's matched ticket is rebuilt", r)


TID2 = "u0002-00402000"  # a second unit's ticket, which no edition holds differently
MATCHING2 = f"// @decomp {TID2}\nint g(void) {{ return 2; }} /* MATCH */\n"


def second_ticket(status="integrated", source=MATCHING2):
    """Files that give a project a second unit with one ticket."""
    return {"src/u0002.c": source, f"tickets/u0002/{TID2}.md": ticket_text(TID2, "0x00402000", "src/u0002.c", status)}


def test_candidate_with_a_regression_and_a_skipped_ticket_exits_6_and_lists_both(base):
    p = started_project(base, manifest=editions_manifest(), target=STORE, files=second_ticket())
    p.branch("c/diff", {"decomp.json": config_with(p, diff=NEVER_MATCHES)})
    r = p.run("revalidate", "--candidate", "c/diff")
    expect(r.returncode == ENV_EXIT, "a skipped ticket should win over a regression: exit 6", r)
    expect(f"SKIPPED {TID}" in r.stdout and f"REGRESSED {TID2}" in r.stdout, "both should still be listed", r)
    expect_nothing_recorded(p, r)


def test_candidate_refuses_to_be_narrowed_to_a_header(base):
    p = started_project(base)
    p.branch("c/flags", {"DECOMP.md": "# contract, changed\n"})
    r = p.run("revalidate", "--candidate", "c/flags", "--header", "include/keep.h")
    expect(r.returncode == 2 and "--header" in r.stderr, "a candidate run rebuilds every matched ticket", r)
    expect("revalidated" not in r.stdout, "nothing should be rebuilt", r)


def test_judged_for_is_refused_outside_a_candidates_own_worktree(base):
    p = started_project(base)
    p.branch("flags", {"DECOMP.md": "# contract, changed\n"})
    p.branch("c/flags", {"DECOMP.md": "# contract, changed\n"})
    p.write("DECOMP.md", "# edited on the integration branch\n")
    p.git("commit", "-q", "-am", "edit a frozen path")
    for args in ([], ["--candidate", "flags"], ["--candidate", "c/flags"], ["--ref", "c/flags"]):
        r = p.run("revalidate", "--judged-for", str(p.root), *args)
        expect(r.returncode == 2 and "revalidated" not in r.stdout, f"--judged-for with {args} should be refused", r)


def test_candidate_is_not_blamed_for_a_ticket_already_regressed(base):
    broken = f"// @decomp {TID2}\nint g(void) {{ return 3; }}\n"
    p = started_project(base, files=second_ticket(status="regressed", source=broken))
    p.branch("c/flags", {"DECOMP.md": "# contract, changed\n"})
    r = p.run("revalidate", "--candidate", "c/flags")
    expect(r.returncode == 0 and "REGRESSED" not in r.stdout, "only matched tickets count against a candidate", r)
    expect("revalidated 1 on c/flags: 0 regressed" in r.stdout, "the regressed ticket is not rebuilt", r)


def test_candidate_that_drops_a_matched_ticket_lists_it_as_regressed(base):
    p = started_project(base, files=second_ticket())
    p.git("checkout", "-q", "-b", "c/redo", "main")
    p.git("rm", "-q", f"tickets/u0002/{TID2}.md")
    p.git("commit", "-q", "-m", "an inventory without the second function")
    p.git("checkout", "-q", "main")
    r = p.run("revalidate", "--candidate", "c/redo")
    expect(r.returncode == 5 and f"REGRESSED {TID2} on c/redo: the candidate holds no such ticket" in r.stdout,
           "a matched ticket the candidate lacks is a regression", r)
    expect("revalidated 1 on c/redo: 1 regressed" in r.stdout, "the ticket it still holds is rebuilt", r)
    expect_nothing_recorded(p, r)


def test_skills_copy_judges_a_candidate_for_a_project_whose_tool_has_no_candidate_mode(base):
    p = started_project(base)
    p.write("tools/decomp.py", "raise SystemExit('an older tool: no --candidate')\n")
    p.git("commit", "-q", "-am", "the tool an older skill version set up")
    p.git("tag", "-f", "decomp-setup")
    p.branch("c/upgrade", {"tools/decomp.py": TOOL.read_text(encoding="utf-8")})
    expect(p.run("revalidate", "--candidate", "c/upgrade").returncode == 1, "the project's own copy cannot run it")
    r = p.run("revalidate", "--candidate", "c/upgrade", tool=TOOL)
    expect(r.returncode == 0 and "revalidated 1 on c/upgrade: 0 regressed, 0 skipped" in r.stdout,
           "the skill's copy, run from the project root, should hand the candidate to its own copy", r)
    expect_nothing_recorded(p, r)


def test_plain_revalidate_still_refuses_when_a_frozen_path_differs(base):
    for d, (rel, tag) in each(base, [("DECOMP.md", "decomp-setup"), ("inventory.json", "decomp-start")]):
        p = started_project(d)
        p.write(rel, "changed\n")
        p.git("commit", "-q", "-am", "edit a frozen path")
        r = p.run("revalidate")
        expect(r.returncode == 2 and "frozen" in r.stderr and tag in r.stderr, "a moved frozen path should refuse", r)
        expect(not (p.root / "ledger").exists(), "nothing should be recorded", r)


def test_repair_ref_may_not_touch_a_frozen_path_and_only_a_candidate_may(base):
    p = started_project(base)
    p.branch("r/contract", {"DECOMP.md": "# contract, changed\n"})
    r = p.run("revalidate", "--ref", "r/contract")
    expect(r.returncode == 5 and "DECOMP.md" in r.stderr, "a repair ref may not touch a frozen path", r)
    p.branch("c/flags", {"DECOMP.md": "# contract, changed\n"})
    r = p.run("revalidate", "--ref", "c/flags")
    expect(r.returncode == 5 and "DECOMP.md" in r.stderr, "only --candidate lifts the limit", r)


# ---------- provisioning ----------

def with_prerequisites(*pre):
    m = legacy_manifest()
    m["prerequisites"] = [{"name": n, "version_cmd": c, "version": v} for n, c, v in pre]
    return m


def test_doctor_passes_present_host_prerequisite(base):
    r = Project(base, manifest=with_prerequisites(("python", PY + " --version", "Python 3"))).run("doctor")
    expect(r.returncode == 0 and "python ok" in r.stdout, "a present prerequisite should pass by name", r)


def test_doctor_fails_missing_host_prerequisite_by_name(base):
    m = with_prerequisites(("python", PY + " --version", "Python 3"),
                           ("archiver", "no-such-archiver-zz9 --version", "Archiver 9"),
                           ("layer", "no-such-layer-zz9 --version", "Layer 8"))
    r = Project(base, manifest=m, installed=()).run("doctor")
    expect(r.returncode == ENV_EXIT and "archiver" in r.stderr, "the missing prerequisite should be named", r)
    expect("layer" not in r.stderr, "only the first missing prerequisite should be named", r)
    expect("compiler" not in r.stderr, "tools should not be checked behind a missing prerequisite", r)


def test_doctor_fails_wrong_version_host_prerequisite(base):
    r = Project(base, manifest=with_prerequisites(("python", PY + " --version", "Python 1.5.2"))).run("doctor")
    expect(r.returncode == ENV_EXIT and "python" in r.stderr and "Python 1.5.2" in r.stderr, "wrong version exits 6", r)


def sourced_manifest(archive, digest=None):
    m = legacy_manifest()
    m["tools"][0].update(installed_by="agent", unpack=[PY + ' "{tools}/unpack.py" "{archive}" "{root}"'], source={
        "url": "https://127.0.0.1:9/cc-1.0.bin", "size": len(archive),
        "sha256": sha(archive) if digest is None else digest})
    return m


def provision_project(base, digest=None, manifest=None):
    archive = FAKE_TOOL.encode()
    p = Project(base, manifest=manifest or sourced_manifest(archive, digest), installed=(),
                files={"tools/unpack.py": UNPACK})
    (p.root / ".decomp" / "downloads").mkdir(parents=True)
    (p.root / ".decomp" / "downloads" / "cc-1.0.bin").write_bytes(archive)
    return p


def test_provision_unpacks_with_a_project_script(base):
    p = provision_project(base)
    r = p.run("provision")
    expect(r.returncode == 0 and (p.root / ".decomp/toolchain/compiler/cc.py").is_file(), "the script should unpack", r)
    r = p.run("doctor")
    expect(r.returncode == 0 and "compiler ok" in r.stdout, "doctor should pass after provision", r)
    r = p.run("provision")
    expect(r.returncode == 0 and "already unpacked" in r.stdout, "a second provision should do nothing", r)


def test_provision_unpacks_nothing_on_hash_mismatch(base):
    p = provision_project(base, digest="0" * 64)
    r = p.run("provision")
    expect(r.returncode == ENV_EXIT, "a wrong hash should exit 6", r)
    expect("0" * 64 in r.stderr and sha(FAKE_TOOL.encode()) in r.stderr, "both hashes should print", r)
    expect("downloading" not in r.stdout, "a file already there is compared, never silently replaced", r)
    expect(not (p.root / ".decomp/toolchain/compiler/cc.py").exists(), "nothing should be unpacked", r)


def test_provision_unpacks_nothing_on_size_mismatch(base):
    m = sourced_manifest(FAKE_TOOL.encode())
    m["tools"][0]["source"]["size"] += 1
    p = provision_project(base, manifest=m)
    r = p.run("provision")
    expect(r.returncode == ENV_EXIT and "Nothing was unpacked" in r.stderr, "a wrong size should exit 6", r)
    expect(not (p.root / ".decomp/toolchain/compiler/cc.py").exists(), "nothing should be unpacked", r)


def test_provision_names_a_missing_host_prerequisite(base):
    m = sourced_manifest(FAKE_TOOL.encode())
    m["prerequisites"] = [{"name": "archiver", "version_cmd": "no-such-archiver-zz9 --version", "version": "Archiver 9"}]
    p = provision_project(base, manifest=m)
    r = p.run("provision")
    expect(r.returncode == ENV_EXIT and "prerequisite archiver" in r.stderr, "the prerequisite should be named", r)
    expect(not (p.root / ".decomp/toolchain/compiler/cc.py").exists(), "nothing should be unpacked", r)


# ---- hosts ----

HERE, ELSEWHERE = [sys.platform], ["no-such-host"]


def test_prerequisite_for_another_host_is_not_checked(base):
    m = with_prerequisites(("layer", "no-such-layer-zz9 --version", "Layer 8"))
    m["prerequisites"][0]["hosts"] = ELSEWHERE
    r = Project(base, manifest=m).run("doctor")
    expect(r.returncode == 0 and "layer" not in r.all, "another host's prerequisite should be ignored", r)


def test_prerequisite_for_this_host_is_checked(base):
    m = with_prerequisites(("layer", "no-such-layer-zz9 --version", "Layer 8"))
    m["prerequisites"][0]["hosts"] = HERE
    r = Project(base, manifest=m).run("doctor")
    expect(r.returncode == ENV_EXIT and "prerequisite layer" in r.stderr, "this host's prerequisite should fail", r)


def test_tool_entry_is_chosen_by_host(base):
    m = legacy_manifest()
    here, there = dict(tool_entry(), hosts=HERE), dict(tool_entry(), hosts=ELSEWHERE, banner="OtherCC 9", files=["no.exe"])
    m["tools"] = [there, here]
    r = Project(base, manifest=m).run("doctor")
    expect(r.returncode == 0 and "compiler ok: FakeCC 1.0" in r.stdout, "this host's entry should be the one checked", r)


def test_compiler_listed_only_for_another_host_is_an_environment_result(base):
    m = legacy_manifest()
    m["tools"] = [dict(tool_entry(), hosts=ELSEWHERE)]
    r = Project(base, manifest=m, config={"compiler": "compiler"}).run("check", TID)
    expect(r.returncode == ENV_EXIT and "another host" in r.stderr and '"result"' not in r.stdout, "check should exit 6", r)


def test_provision_unpacks_nothing_without_a_recorded_hash(base):
    p = provision_project(base, digest="")
    r = p.run("provision")
    expect(r.returncode == ENV_EXIT and sha(FAKE_TOOL.encode()) in r.stdout, "it should print the hash and stop", r)
    expect(not (p.root / ".decomp/toolchain/compiler/cc.py").exists(), "nothing should be unpacked", r)


def test_provision_refuses_non_https_source(base):
    m = sourced_manifest(FAKE_TOOL.encode())
    m["tools"][0]["source"]["url"] = "http://127.0.0.1:9/cc-1.0.bin"
    r = Project(base, manifest=m, installed=()).run("provision")
    expect(r.returncode != 0 and "https" in r.stderr, "an http source should be refused", r)


def two_compilers():
    m = legacy_manifest()
    m["tools"].append(tool_entry("compiler2"))
    return m


def built_with(out):
    return [l for l in Path(out["report"]).read_text().splitlines() if l.startswith("compiler=")]


def test_build_adapter_receives_default_compiler(base):
    p = Project(base, manifest=two_compilers(), installed=("compiler", "compiler2"), config={"compiler": "compiler"})
    r, out = expect_match(p)
    expect(built_with(out) == ["compiler=compiler"], f"wrong compiler: {built_with(out)}", r)


def test_build_adapter_receives_units_own_compiler(base):
    p = Project(base, manifest=two_compilers(), installed=("compiler", "compiler2"),
                config={"compiler": "compiler", "unit_compilers": {UNIT: "compiler2"}})
    r, out = expect_match(p)
    expect(built_with(out) == ["compiler=compiler2"], f"wrong compiler: {built_with(out)}", r)


def test_unit_mapped_to_unprovisioned_compiler_is_an_environment_result(base):
    p = Project(base, manifest=two_compilers(), installed=("compiler",),
                config={"compiler": "compiler", "unit_compilers": {UNIT: "compiler2"}})
    r = p.run("check", TID)
    expect(r.returncode == ENV_EXIT and "compiler2" in r.stderr and '"result"' not in r.stdout, "check should exit 6", r)


def test_another_units_unprovisioned_compiler_stops_only_that_unit(base):
    p = Project(base, manifest=two_compilers(), installed=("compiler",),
                config={"compiler": "compiler", "unit_compilers": {"u0002": "compiler2"}})
    r, out = expect_match(p)
    expect(built_with(out) == ["compiler=compiler"], f"wrong compiler: {built_with(out)}", r)
    r = p.run("doctor")
    expect(r.returncode == ENV_EXIT and "compiler2" in r.stderr, "a full doctor still reports the missing compiler", r)


def test_revalidate_skips_a_unit_whose_compiler_is_not_usable(base):
    p = Project(base, manifest=two_compilers(), installed=("compiler",), status="integrated",
                config={"compiler": "compiler", "unit_compilers": {UNIT: "compiler2"}})
    r = p.run("revalidate")
    expect(r.returncode == 0 and f"SKIPPED {TID}" in r.stdout and "compiler2" in r.stdout, "it should skip that unit", r)
    expect(p.status() == "integrated", "the ticket should not change", r)


def test_revalidate_stops_before_any_write_on_a_compiler_outside_the_manifest(base):
    p = Project(base, status="integrated", config={"compiler": "compiler", "unit_compilers": {UNIT: "ghost"}})
    r = p.run("revalidate")
    expect(r.returncode == ENV_EXIT and "ghost" in r.stderr and not (p.root / "ledger").exists(), "exit 6, no record", r)


def test_revalidate_stops_before_measuring_any_unit_when_a_later_units_compiler_is_missing(base):
    p = Project(base, status="integrated", files=second_ticket(),
                config={"compiler": "compiler", "unit_compilers": {"u0002": "ghost"}})
    r = p.run("revalidate")
    expect(r.returncode == ENV_EXIT and "ghost" in r.stderr, "exit 6 on the missing compiler", r)
    expect("revalidated" not in r.stdout and not (p.root / "ledger").exists(), "no unit is measured or recorded", r)
    expect(p.statuses() == {"integrated": 2}, "no status should change", r)


# ---------- alternate flag sets ----------

# The fake build adapter that honours an alternate's name. It logs each call as `compiler name`, and for
# a name it knows it builds with that set and says so. A name listed in .decomp/ignores it ignores.
ALT_BUILD_ADAPTER = '''import json, os, sys
source, obj, compiler, name = sys.argv[1:]
open(".decomp/builds.log", "a").write(f"{compiler} {name or '-'}\\n")
if os.path.exists(".decomp/ignores") and name in open(".decomp/ignores").read().split():
    name = ""
sets = {e.get("name"): e for e in json.load(open("decomp.json")).get("alternates", []) if isinstance(e, dict)}
open(obj, "w").write(open(source).read() + f"\\ncompiler={compiler}\\nalternate={name}\\n")
if name:
    print(json.dumps({"alternate": name, "flags": sets[name].get("flags")}))
'''
ALT_BUILD = '"{python}" "{tools}/fake_build.py" "{source}" "{obj}" "{compiler}" "{alternate}"'


def flag_set(name, flags="-two", **more):
    return dict({"name": name, "flags": flags, "evidence": "runner-up in the identification"}, **more)


def alternates_project(base, alternates=None, config=None, **kw):
    cfg = {"compiler": "compiler", "build": ALT_BUILD}
    if alternates is not None:
        cfg["alternates"] = alternates
    return Project(base, config=dict(cfg, **(config or {})), files={"tools/fake_build.py": ALT_BUILD_ADAPTER}, **kw)


def alt_builds(p):
    log = p.root / ".decomp" / "builds.log"
    return log.read_text().splitlines() if log.exists() else []


def test_alternates_check_builds_the_known_function_once_under_each_name(base):
    p = alternates_project(base, [flag_set("speed"), flag_set("size", "-small")])
    r = p.run("alternates", TID)
    expect(r.returncode == 0, "an adapter that honours both names should pass", r)
    expect(alt_builds(p) == ["compiler speed", "compiler size"], f"one build under each name: {alt_builds(p)}", r)
    expect(not (p.root / "ledger").exists(), "the pipeline check records nothing", r)


def test_alternates_check_fails_naming_the_alternate_the_adapter_ignores(base):
    p = alternates_project(base, [flag_set("speed"), flag_set("size", "-small")])
    p.write(".decomp/ignores", "size\n")
    r = p.run("alternates", TID)
    expect(r.returncode == 1 and "`size`" in r.stderr and "`speed`" not in r.stderr, "only `size` is ignored", r)
    p = alternates_project(sub(base, "b"), [flag_set("speed")], config={"build": BUILD})
    r = p.run("alternates", TID)
    expect(r.returncode == 1 and "`speed`" in r.stderr, "an adapter with no name argument ignores every name", r)


def test_alternates_check_fails_when_the_adapter_builds_other_flags_than_the_contracts(base):
    p = alternates_project(base, [flag_set("speed")])
    p.write("tools/fake_build.py", ALT_BUILD_ADAPTER.replace('sets[name].get("flags")', '"-own"'))
    r = p.run("alternates", TID)
    expect(r.returncode == 1 and "`speed`" in r.stderr and "-own" in r.stderr, "the flags differ", r)


def test_alternates_naming_another_compiler_build_with_it(base):
    other = {"name": "next", "compiler": "compiler2", "evidence": "the version-equivalence probe"}
    p = alternates_project(base, [other, flag_set("speed")], manifest=two_compilers(),
                           installed=("compiler", "compiler2"))
    r = p.run("alternates", TID)
    expect(r.returncode == 0, "both alternates should build", r)
    expect(alt_builds(p) == ["compiler2 next", "compiler speed"], f"wrong compilers: {alt_builds(p)}", r)


def test_alternates_unprovisioned_compiler_stops_only_the_alternates_check(base):
    other = {"name": "next", "compiler": "compiler2", "evidence": "the version-equivalence probe"}
    p = alternates_project(base, [flag_set("speed"), other], manifest=two_compilers(), installed=("compiler",))
    r = p.run("alternates", TID)
    expect(r.returncode == ENV_EXIT and "compiler2" in r.stderr and not alt_builds(p), "exit 6, no build", r)
    expect_match(p)
    p = alternates_project(sub(base, "ghost"), [dict(other, compiler="ghost")])
    r = p.run("alternates", TID)
    expect(r.returncode == ENV_EXIT and "ghost" in r.stderr and "`next`" in r.stderr, "not in the manifest", r)


def test_alternates_bad_entry_is_rejected_naming_the_entry(base):
    bad = [{"flags": "-two", "evidence": "e"}, flag_set("speed", evidence=" "), {"name": "bare", "evidence": "e"},
           flag_set("two words"), flag_set("fine"), "speed"]
    for d, e in each(base, bad):
        p = alternates_project(d, [flag_set("fine"), e])
        r = p.run("check", TID)
        expect(r.returncode == 1 and "`alternates` entry 2" in r.stderr and json.dumps(e) in r.stderr
               and not alt_builds(p), f"{e!r} should be rejected by name", r)
    r = alternates_project(sub(base, "shape"), "speed").run("check", TID)
    expect(r.returncode == 1 and "`alternates`" in r.stderr and "list" in r.stderr, "not a list", r)


def test_alternates_none_empty_or_absent_build_under_no_name(base):
    for d, value in each(base, [None, "None", []]):
        p = alternates_project(d, value)
        r = p.run("alternates", TID)
        expect(r.returncode == 0 and "no alternates" in r.stdout and not alt_builds(p), f"{value!r}: no build", r)
        expect_match(p)
        expect(alt_builds(p) == ["compiler -"], f"{value!r}: only the contract's build: {alt_builds(p)}")


def test_alternates_are_listed_by_contract_keys_as_optional(base):
    p = Project(base)
    p.write("DECOMP.md", "# contract\n- Fakematch rule: forbidden\n- Template search: allowed\n")
    r = p.run("contract-keys")
    expect(r.returncode == 0 and json.loads(r.stdout) == {"template_search": True, "fakematch": "forbidden"},
           "no value is printed for the list", r)
    expect("optional key `alternates`" in r.stderr, "alternates should be listed as optional", r)


def test_check_and_verify_stop_on_the_edition_after_a_cached_doctor(base):
    p = Project(base, manifest=editions_manifest(), target=STORE, status="claimed")
    p.branch(f"w/{TID}", {SOURCE: CLEAN + "/* w */\n"})
    r = p.run("doctor")
    expect(r.returncode == 0, "doctor should pass and cache its check", r)
    for args in (("check", TID), ("verify", TID, "--model", "m")):
        r = p.run(*args)
        expect(r.returncode == ENV_EXIT and "store re-release" in r.stderr, f"{args[0]} should exit 6 on the edition", r)
    expect(not (p.root / "ledger").exists() and p.status() == "claimed", "nothing should be recorded", r)


def test_verify_refuses_before_the_edition_check(base):
    for d, (status, extra, word) in each(base, [("open", [], "bytes-match needs claimed"),
                                                ("claimed", ["--category", "bogus"], "unknown category")]):
        p = Project(d, manifest=editions_manifest(), target=STORE, status=status)
        p.branch(f"w/{TID}", {SOURCE: CLEAN + "/* w */\n"})
        r = p.run("verify", TID, "--model", "m", *extra)
        expect(r.returncode == 1 and word in r.stderr, f"verify refuses with exit 1 ({word})", r)
        expect(not (p.root / "ledger").exists() and p.status() == status, "nothing is recorded", r)


# ---- adapter commands ----

def test_adapter_commands_fill_tools_and_python(base):
    script = "import sys\nopen(sys.argv[2], 'w').write(open(sys.argv[1]).read() + chr(10) + 'compiler=wrapped' + chr(10))\n"
    p = Project(base, files={"tools/cc_wrap.py": script},
                config={"build": '"{python}" "{tools}/cc_wrap.py" "{source}" "{obj}"'})
    r, out = expect_match(p)
    expect(built_with(out) == ["compiler=wrapped"], "the build should run the project's script", r)


def test_adapter_command_keeps_braces_it_does_not_know(base):
    build = PY + (' -c "import sys;d={1:chr(10)};open(sys.argv[2],\'w\').write(open(sys.argv[1]).read()+d[1]'
                  '+\'compiler={other}\'+d[1])" "{source}" "{obj}"')
    r, out = expect_match(Project(base, config={"build": build}))
    expect(built_with(out) == ["compiler={other}"], f"an unknown brace should stay as written: {built_with(out)}", r)


def test_tool_output_in_another_encoding_does_not_lose_the_result(base):
    diff = PY + (' -c "import sys;sys.stdout.buffer.write(bytes([0x83,0x65,0x81,10]));'
                 'sys.stderr.buffer.write(bytes([0x93,0xfa]));'
                 'print(chr(123)+chr(34)+\'match\'+chr(34)+\': true, \'+chr(34)+\'differ_bytes\'+chr(34)+\': 0\'+chr(125))"')
    expect_match(Project(base, config={"diff": diff}))


def test_a_project_module_named_dis_does_not_stop_the_tool_from_starting(base):
    p = Project(base, files={"tools/dis.py": "raise ImportError('the project dis module was imported')\n"})
    p.write("DECOMP.md", "# contract\n- Fakematch rule: `forbidden`\n- Template search: allowed\n")
    r = p.run("contract-keys")
    expect(r.returncode == 0, "the tool should start beside a project module named dis", r)


# ---- inventory and disasm through the project tool ----

# The fake adapters record what they received: the inventory in the file it writes,
# the disassembler on stdout.
RECEIVED = ("import json, os, sys\n"
            "got = {'argv': sys.argv[1:], 'env': {k: v for k, v in os.environ.items() if k.startswith('DECOMP_T')}}\n")
ADAPTERS = {"tools/inv.py": RECEIVED + "json.dump(got, open('inventory.json', 'w'))\n",
            "tools/disasm.py": RECEIVED + "print(json.dumps(got))\n"}
ADAPTER_CMDS = {"inventory": '"{python}" "{tools}/inv.py"',
                "disasm": '"{python}" "{tools}/disasm.py" "{expected}" "{address}"'}


def adapter_project(base, config=None, **kw):
    return Project(base, files=ADAPTERS, config=dict(ADAPTER_CMDS, **(config or {})), **kw)


def expect_tool_env(p, env, r):
    expect(Path(env.get("DECOMP_TARGET", "")) == p.target, f"wrong DECOMP_TARGET: {env}", r)
    expect(Path(env.get("DECOMP_TOOL_COMPILER", "")) == p.root / ".decomp" / "toolchain" / "compiler",
           f"wrong DECOMP_TOOL_COMPILER: {env}", r)


def test_inventory_adapter_receives_the_tool_environment(base):
    p = adapter_project(base)
    r = p.run("inventory")
    expect(r.returncode == 0 and (p.root / "inventory.json").is_file(), "the inventory adapter should run", r)
    expect_tool_env(p, json.loads((p.root / "inventory.json").read_text())["env"], r)


def test_inventory_writes_nothing_on_a_target_that_is_not_accepted(base):
    p = adapter_project(base, target=STORE)
    r = p.run("inventory")
    expect(r.returncode == ENV_EXIT and "ENVIRONMENT: target" in r.stderr, "a wrong target should exit 6", r)
    expect(not (p.root / "inventory.json").exists(), "the adapter should not run", r)


def test_inventory_never_trusts_the_cached_environment_check(base):
    p = adapter_project(base)
    expect_match(p)  # leaves a cached pass behind
    r = p.run("inventory", env={"FAKE_BANNER": "FakeCC 2.0"})
    expect(r.returncode == ENV_EXIT and not (p.root / "inventory.json").exists(), "inventory runs the full check", r)


def test_inventory_refuses_once_the_decomp_start_tag_exists(base):
    p = adapter_project(base)
    p.git("tag", "decomp-start")
    r = p.run("inventory")
    expect(r.returncode not in (0, ENV_EXIT), "a frozen inventory should be refused", r)
    expect("decomp-start" in r.stderr and "redo" in r.stderr, "the refusal should name the redo flow", r)
    expect(not (p.root / "inventory.json").exists(), "the adapter should not run", r)


def test_inventory_redo_runs_with_the_decomp_start_tag(base):
    p = adapter_project(base)
    p.git("tag", "decomp-start")
    r = p.run("inventory", "--redo")
    expect(r.returncode == 0 and (p.root / "inventory.json").is_file(), "--redo should run the adapter", r)


def test_inventory_exits_with_the_adapters_failure(base):
    p = adapter_project(base, config={"inventory": '"{python}" -c "raise SystemExit(3)"'})
    r = p.run("inventory")
    expect(r.returncode not in (0, ENV_EXIT), "a failed adapter is a failed inventory, never an environment result", r)


def test_disasm_adapter_receives_the_tickets_file_and_address(base):
    p = adapter_project(base)
    r = p.run("disasm", TID)
    expect(r.returncode == 0 and r.stdout.strip(), "the disasm adapter's output should be printed", r)
    got = json.loads(r.stdout.splitlines()[-1])
    expect(got["argv"] == ["expected/00401000.bin", ADDRESS], f"wrong expected file or address: {got['argv']}", r)
    expect_tool_env(p, got["env"], r)


def test_disasm_stops_on_a_target_that_is_not_accepted(base):
    r = adapter_project(base, target=STORE).run("disasm", TID)
    expect(r.returncode == ENV_EXIT and "ENVIRONMENT: target" in r.stderr, "a wrong target should exit 6", r)
    expect("argv" not in r.stdout, "the adapter should not run", r)


# ---- the reference adapter ----

# The fake reference adapter reads a scratch function as made by fn_bytes: each marker byte below is followed
# by a 4-byte little-endian address, which it zeroes before it hashes and lists as a reference of that kind.
# Every other byte is plain code. It logs each call, so a case can count them. Where .decomp/texts.json names a
# reference's target, the reference carries that text.
REF_MARKS = {"call": 0xC1, "jump": 0xC2, "data": 0xC3}
REFS_ADAPTER = (
    "import hashlib, json, os, sys\n"
    f"kinds = {{{', '.join(f'{v}: {k!r}' for k, v in REF_MARKS.items())}}}\n"
    "code, found, i = bytearray(open(sys.argv[1], 'rb').read()), [], 0\n"
    "while i < len(code):\n"
    "    if code[i] in kinds:\n"
    "        target = int.from_bytes(code[i + 1:i + 5], 'little')\n"
    "        found.append({'offset': i + 1, 'kind': kinds[code[i]], 'target': f'0x{target:08X}'})\n"
    "        code[i + 1:i + 5] = bytes(4)\n"
    "        i += 4\n"
    "    i += 1\n"
    "texts = json.load(open('.decomp/texts.json')) if os.path.exists('.decomp/texts.json') else {}\n"
    "found = [dict(f, text=texts[f['target']]) if f['target'] in texts else f for f in found]\n"
    "open('.decomp/ref-calls.log', 'a').write(sys.argv[1] + ' ' + sys.argv[2] + chr(10))\n"
    "print(json.dumps({'masked_sha256': hashlib.sha256(code).hexdigest(), 'masked_bytes': code.hex(),\n"
    "                  'references': found}))\n")
REFS_CMD = '"{python}" "{tools}/refs.py" "{expected}" "{address}"'


def fn_bytes(*parts, size=37):
    """A scratch function's bytes: plain bytes and (kind, address) references, padded to size."""
    out = b"".join(p if isinstance(p, bytes) else bytes([REF_MARKS[p[0]]]) + p[1].to_bytes(4, "little") for p in parts)
    assert len(out) <= size, "the scratch function is larger than its size"
    return out + b"\x90" * (size - len(out))


def refs_project(base, expected=None, config=None, **kw):
    p = Project(base, files=dict({"tools/refs.py": REFS_ADAPTER}, **kw.pop("files", {})),
                config=dict({"reference": REFS_CMD}, **(config or {})), **kw)
    (p.root / "expected").mkdir(exist_ok=True)
    (p.root / "expected" / "00401000.bin").write_bytes(
        expected or fn_bytes(b"\x55", ("call", 0x00402000), ("data", 0x00403000)))
    return p


def ref_calls(p):
    log = p.root / ".decomp" / "ref-calls.log"
    return log.read_text().splitlines() if log.exists() else []


def test_refs_passes_when_the_adapter_reports_the_known_reference(base):
    p = refs_project(base)
    r = p.run("refs", TID, "--expect", "2", "call", "0x402000")
    expect(r.returncode == 0, "the known reference is reported, so the check should pass", r)
    got = json.loads(r.stdout.splitlines()[-1])
    expect(got["references"] == [{"offset": 2, "kind": "call", "target": "0x00402000"},
                                 {"offset": 7, "kind": "data", "target": "0x00403000"}], f"wrong references: {got}", r)
    expect(got["masked_sha256"] == sha(fn_bytes(b"\x55", ("call", 0), ("data", 0))), f"wrong masked hash: {got}", r)
    expect(ref_calls(p) == [f"expected/00401000.bin {ADDRESS}"], f"one call with the file and address: {ref_calls(p)}", r)


def test_refs_fails_when_the_known_reference_is_not_reported(base):
    p = refs_project(base)
    for wrong in (("3", "call", "0x00402000"), ("2", "jump", "0x00402000"), ("2", "call", "0x00402004")):
        r = p.run("refs", TID, "--expect", *wrong)
        expect(r.returncode == 1 and "reference adapter" in r.stderr, f"{wrong} is not a reported reference", r)


def test_refs_finds_a_function_in_the_inventory_before_any_ticket_exists(base):
    p = refs_project(base)
    shutil.rmtree(p.root / "tickets")
    p.write("inventory.json", json.dumps({"units": [], "functions": [
        {"address": "0x401000", "size": 37, "unit": UNIT, "scope": "in"}]}))
    for name in (TID, "00401000", ADDRESS):
        r = p.run("refs", name, "--expect", "2", "call", "0x00402000")
        expect(r.returncode == 0, f"the function should be found by {name}", r)
    r = p.run("refs", "0x00409999")
    expect(r.returncode == 1 and "0x00409999" in r.stderr, "an unknown function should be refused", r)


def test_refs_names_the_adapter_when_its_output_has_the_wrong_shape(base):
    good = {"offset": 2, "kind": "call", "target": "0x00402000"}
    digest = sha(bytes(37))
    short = lambda key: {k: v for k, v in good.items() if k != key}
    faults = (
        ("masked_sha256", {"references": [good]}),
        ("masked_sha256", {"masked_sha256": "abc", "references": [good]}),
        ("references", {"masked_sha256": digest}),
        ("offset", {"masked_sha256": digest, "references": [short("offset")]}),
        ("offset", {"masked_sha256": digest, "references": [dict(good, offset=37)]}),
        ("offset", {"masked_sha256": digest, "references": [good, dict(good, offset=1)]}),
        ("kind", {"masked_sha256": digest, "references": [short("kind")]}),
        ("kind", {"masked_sha256": digest, "references": [dict(good, kind="branch")]}),
        ("target", {"masked_sha256": digest, "references": [short("target")]}),
        ("target", {"masked_sha256": digest, "references": [dict(good, target=4202496)]}),
        ("masked_bytes", {"masked_sha256": digest, "references": [good]}),
        ("masked_bytes", {"masked_sha256": digest, "references": [good], "masked_bytes": "zz" * 37}),
        ("masked_bytes", {"masked_sha256": digest, "references": [good], "masked_bytes": "00" * 36}),
        ("masked_bytes", {"masked_sha256": digest, "references": [good], "masked_bytes": "11" * 37}),
        ("JSON object", [good]),
    )
    echo = '"{python}" -c "print(open(\'.decomp/refs.json\').read())"'
    p = refs_project(base, config={"reference": echo})
    for word, out in faults:
        p.write(".decomp/refs.json", json.dumps(out))
        r = p.run("refs", TID)
        expect(r.returncode == 1 and "reference adapter" in r.stderr and word in r.stderr and not r.stdout.strip(),
               f"{out} should be refused, naming the adapter and {word}", r)
    p.write(".decomp/refs.json", "not json")
    r = p.run("refs", TID)
    expect(r.returncode == 1 and "reference adapter" in r.stderr, "text that is not JSON should be refused", r)
    p.write(".decomp/refs.json", json.dumps({"masked_sha256": digest, "masked_bytes": "00" * 37, "references": []}))
    r = p.run("refs", TID)
    expect(r.returncode == 0, "a function with no reference is a good answer", r)


def test_refs_names_the_adapter_when_it_fails(base):
    p = refs_project(base, config={"reference": '"{python}" -c "raise SystemExit(3)"'})
    r = p.run("refs", TID)
    expect(r.returncode == 1 and "reference adapter" in r.stderr and "exit 3" in r.stderr, "a failed adapter", r)


def test_refs_stops_on_a_target_that_is_not_accepted(base):
    p = refs_project(base, target=STORE)
    r = p.run("refs", TID)
    expect(r.returncode == ENV_EXIT and not ref_calls(p), "a wrong target should exit 6 and run no adapter", r)


def test_refs_passes_a_project_with_no_reference_adapter(base):
    p = Project(base)
    r = p.run("refs", TID)
    expect(r.returncode == 0 and "no reference adapter" in r.stdout, "an absent key is not a failure", r)
    r = p.run("refs", TID, "--expect", "2", "call", "0x00402000")
    expect(r.returncode == 1 and "`reference`" in r.stderr, "a known reference cannot be proven without it", r)


def test_contract_keys_lists_the_reference_adapter_as_optional(base):
    p = Project(base)
    p.write("DECOMP.md", "# contract\n- Fakematch rule: forbidden\n- Template search: allowed\n")
    r = p.run("contract-keys")
    expect(r.returncode == 0 and json.loads(r.stdout) == {"template_search": True, "fakematch": "forbidden"},
           "the printed keys are the ones the contract's lines give", r)
    expect("optional key `reference`" in r.stderr, "the reference adapter should be listed as optional", r)


# ---- twins ----

def twins_project(base, functions, reference=True, config=None, **kw):
    """A project whose inventory and expected/ hold `functions`: address to its bytes, or to a dict with
    `bytes` and any inventory or ticket field to change (`scope`, `size`, `status`, `unit`, `tier`)."""
    p = refs_project(base, config=dict(config or {}, **({} if reference else {"reference": ""})), **kw)
    set_functions(p, functions)
    p.git("add", "-A")
    p.git("commit", "-q", "-m", "inventory")
    return p


def set_functions(p, functions):
    listed_functions = []
    for address, f in functions.items():
        f = f if isinstance(f, dict) else {"bytes": f}
        size, scope, unit = f.get("size", 37), f.get("scope", "in"), f.get("unit", UNIT)
        listed_functions.append({"address": f"0x{address:08X}", "size": size, "unit": unit, "scope": scope})
        (p.root / "expected" / f"{address:08X}.bin").write_bytes(f["bytes"])
        if scope == "in":
            add_ticket(p, unit, f"{address:08X}", f.get("tier", "SMALL"), size, f"0x{address:08X}",
                       f.get("status", "open"))
    p.write("inventory.json", json.dumps({"units": [], "functions": listed_functions}))


def tid_at(address):
    return f"{UNIT}-{address:08X}"


def group_line(size, matched, *addresses):
    return f"{size}B {len(addresses)} members {matched} matched: {' '.join(map(tid_at, addresses))}"


def caller(target, data=0x00500000):
    return fn_bytes(b"\x55", ("call", target), ("data", data))


def getter(data):
    return fn_bytes(b"\x56", ("data", data))


# Two callers apart from their addresses, three getters (one matched), and one function like no other.
TWIN_SET = {0x401000: caller(0x402000), 0x401100: caller(0x402100, 0x500004),
         0x401200: getter(0x500008), 0x401300: {"bytes": getter(0x50000C), "status": "integrated"},
         0x401400: getter(0x500010), 0x401500: fn_bytes(b"\x57")}


def test_twins_lists_the_groups_largest_first_with_size_members_and_matched(base):
    p = twins_project(base, TWIN_SET)
    r = p.run("twins")
    expect(r.returncode == 0 and r.stdout.splitlines() == [
        group_line(37, 1, 0x401200, 0x401300, 0x401400), group_line(37, 0, 0x401000, 0x401100)],
        "two groups, the larger first, and no line for the function alone", r)
    expect("reference adapter" not in r.all, "the adapter is present, so nothing is said of its absence", r)


def test_twins_of_a_ticket_lists_its_group_only(base):
    p = twins_project(base, TWIN_SET)
    r = p.run("twins", tid_at(0x401100))
    expect(r.returncode == 0 and r.stdout.splitlines() == [group_line(37, 0, 0x401000, 0x401100)], "its group only", r)
    r = p.run("twins", tid_at(0x401500))
    expect(r.returncode == 0 and r.stdout.strip() == f"{tid_at(0x401500)} has no twins", "alone in its group", r)
    r = p.run("twins", tid_at(0x409999))
    expect(r.returncode == 1 and tid_at(0x409999) in r.stderr, "an unknown id is refused", r)


def test_twins_keeps_apart_functions_whose_references_or_size_differ(base):
    def answer(kind, offset=2, size=37):
        return json.dumps({"masked_sha256": sha(bytes(size)), "masked_bytes": "00" * size, "references": [
            {"offset": offset, "kind": kind, "target": "0x00402000"}]}).encode()

    echo = "import sys\nprint(open(sys.argv[1]).read())\n"
    p = twins_project(base, {0x401000: answer("call"), 0x401100: answer("jump"), 0x401200: answer("call", 3),
                             0x401300: {"bytes": answer("call", size=41), "size": 41}, 0x401400: answer("call")})
    p.write("tools/refs.py", echo)
    r = p.run("twins")
    expect(r.returncode == 0 and r.stdout.splitlines() == [group_line(37, 0, 0x401000, 0x401400)],
           "one masked hash, but another kind, offset or size is another group", r)


def test_twins_puts_no_out_of_scope_function_in_a_group(base):
    p = twins_project(base, {0x401000: getter(0x500000), 0x401100: {"bytes": getter(0x500004), "scope": "library"},
                             0x401200: getter(0x500008)})
    r = p.run("twins")
    expect(r.returncode == 0 and r.stdout.splitlines() == [group_line(37, 0, 0x401000, 0x401200)], "in scope only", r)
    expect(len(ref_calls(p)) == 2, f"the adapter runs on the in-scope functions: {ref_calls(p)}", r)
    r = p.run("twins", tid_at(0x401100))
    expect(r.returncode == 1 and tid_at(0x401100) in r.stderr, "an out-of-scope function has no group", r)


def test_twins_without_the_adapter_are_the_byte_identical_functions(base):
    p = twins_project(base, {0x401000: caller(0x402000), 0x401100: caller(0x402000), 0x401200: caller(0x402100),
                             0x401300: getter(0x500000), 0x401400: getter(0x500000),
                             0x401500: {"bytes": getter(0x500000), "size": 41}}, reference=False)
    r = p.run("twins")
    expect(r.returncode == 0 and r.stdout.splitlines() == [
        group_line(37, 0, 0x401000, 0x401100), group_line(37, 0, 0x401300, 0x401400)], "equal size and bytes only", r)
    expect(r.all.count("no reference adapter") == 1, "the absence is stated once", r)
    r = p.run("twins")
    expect(r.all.count("no reference adapter") == 1 and not ref_calls(p), "stated once again, from the index", r)


def test_twins_runs_the_adapter_again_only_when_the_inventory_or_command_changes(base):
    p = twins_project(base, TWIN_SET)
    first = p.run("twins")
    expect(first.returncode == 0 and len(ref_calls(p)) == 6, f"one call per function: {ref_calls(p)}", first)
    r = p.run("twins")
    expect(r.stdout == first.stdout and len(ref_calls(p)) == 6, f"the index answers: {ref_calls(p)}", r)
    expect(p.git("status", "--porcelain") == "", "no project file is changed", r)
    set_functions(p, TWIN_SET | {0x401600: getter(0x500014)})
    r = p.run("twins", tid_at(0x401600))
    expect(r.stdout.splitlines() == [group_line(37, 1, 0x401200, 0x401300, 0x401400, 0x401600)], "rebuilt", r)
    expect(len(ref_calls(p)) == 13, f"a changed inventory runs the adapter again: {len(ref_calls(p))}", r)
    config = json.loads((p.root / "decomp.json").read_text())
    p.write("decomp.json", json.dumps(dict(config, reference=REFS_CMD + " v2")))
    r = p.run("twins")
    expect(r.returncode == 0 and len(ref_calls(p)) == 20, f"a changed command runs it again: {len(ref_calls(p))}", r)
    p.write("decomp.json", json.dumps(dict(config, reference="")))
    r = p.run("twins")
    expect(r.returncode == 0 and r.stdout == "no twins\n" and len(ref_calls(p)) == 20,
           "with the adapter gone, its index is not read", r)


def test_twins_stops_on_a_target_that_is_not_accepted(base):
    p = twins_project(base, TWIN_SET, target=STORE)
    r = p.run("twins")
    expect(r.returncode == ENV_EXIT and not ref_calls(p), "a wrong target should exit 6 and run no adapter", r)


# ---- port ----

# The fake build logs each call outside the tree and copies the source into the object. The fake diff reads the
# ticket's function in it, from its marker to the next one, and resolves each name the symbol map holds, in order.
# It matches when those addresses are the function's own and then each reference of the expected bytes, as fn_bytes
# wrote them. Each address that is not costs 4 bytes.
PORT_BUILD_PY = """import sys
open(sys.argv[3], "a").write("built" + chr(10))
open(sys.argv[2], "w").write(open(sys.argv[1]).read())
"""
PORT_DIFF_PY = """import json, re, sys
obj, expected, tid, address, symbols, report = sys.argv[1:7]
text = open(obj).read()
body = text[re.search(r"@decomp " + re.escape(tid) + r"(?![\\w.-])", text).end():]
body = re.sub(r'/[*].*?[*]/|"[^"]*"', "", body.split("@decomp ")[0], flags=re.S)
names = json.load(open(symbols))
got = [int(names[w], 16) for w in re.findall(r"[A-Za-z_]\\w*", body) if w in names]
code, want, i = open(expected, "rb").read(), [int(address, 16)], 0
while i < len(code):
    if code[i] in (0xC1, 0xC2, 0xC3):
        want.append(int.from_bytes(code[i + 1:i + 5], "little"))
        i += 4
    i += 1
wrong = sum(a != b for a, b in zip(got, want)) + abs(len(got) - len(want))
open(report, "w").write(f"{got} {want}" + chr(10))
print(json.dumps({"match": wrong == 0, "differ_bytes": 4 * wrong}))
"""
# One function like no other, and three getters: the one at 0x401300 is integrated, with its source in the unit.
PORT_SET = {0x401000: fn_bytes(b"\x57"), 0x401200: getter(0x500008),
            0x401300: {"bytes": getter(0x50000C), "status": "integrated"}, 0x401400: getter(0x500010)}
PORT_NAMES = {"get_a": "0x00401200", "g_a": "0x00500008", "get_c": "0x00401300", "g_c": "0x0050000C",
              "get_d": "0x00401400", "g_d": "0x00500010"}
DONOR, OPEN_TWIN, LATER_TWIN = tid_at(0x401300), tid_at(0x401200), tid_at(0x401400)
DONOR_SOURCE = f"// @decomp {DONOR}\nint get_c(void) {{ return g_c; }}\n"
# A donor whose port differs: it reads `extra`, a name the map holds and no twin's bytes refer to.
EXTRA_SOURCE = f"// @decomp {DONOR}\nint get_c(void) {{ return g_c + extra; }}\n"
EXTRA_NAMES = dict(PORT_NAMES, extra="0x00402000")


def port_project(base, functions=None, source=DONOR_SOURCE, names=None, reference=True, config=None):
    """A project of twins whose build adapter logs each call. Returns (project, a function giving the number of builds)."""
    log = Path(base) / "builds.log"
    cfg = {"build": PY + f' "{{tools}}/port_build.py" "{{source}}" "{{obj}}" "{log.as_posix()}"',
           "diff": PY + ' "{tools}/port_diff.py" "{obj}" "{expected}" "{id}" "{address}" "{symbols}" "{report}"'}
    if not reference:
        cfg["reference"] = ""
    p = refs_project(base, config=dict(cfg, **(config or {})), source=source,
                     files={"tools/port_build.py": PORT_BUILD_PY, "tools/port_diff.py": PORT_DIFF_PY,
                            "symbols.json": json.dumps(PORT_NAMES if names is None else names)})
    set_functions(p, PORT_SET if functions is None else functions)
    p.git("add", "-A")
    p.git("commit", "-q", "-m", "inventory")
    return p, lambda: len(log.read_text().splitlines()) if log.exists() else 0


def port(p, tid=OPEN_TWIN):
    """Run `port` and return (process, its parsed JSON line or None)."""
    r = p.run("port", tid)
    try:
        return r, json.loads(r.stdout.splitlines()[0])
    except (ValueError, IndexError):
        return r, None


def ticket_notes(p, tid=OPEN_TWIN):
    text = (p.root / "tickets" / UNIT / f"{tid}.md").read_text()
    return [line for line in text.split("## Notes", 1)[1].splitlines() if line.strip()]


def ticket_status(p, tid=OPEN_TWIN):
    text = (p.root / "tickets" / UNIT / f"{tid}.md").read_text()
    return next(line.split(":", 1)[1].strip() for line in text.splitlines() if line.startswith("status:"))


def branches(p):
    return p.git("branch", "--format=%(refname:short)").split()


def test_port_whose_renaming_matches_writes_the_source_on_the_writer_branch(base):
    p, builds = port_project(base)
    r, out = port(p)
    expect(r.returncode == 0 and out is not None and (out["twin"], out["result"], out["differ_bytes"]) ==
           (DONOR, "bytes-match", 0), "the port should print the twin used and a byte match", r)
    expect(builds() == 1, f"a port costs one build: {builds()}", r)
    written = p.git("show", f"w/{OPEN_TWIN}:{SOURCE}")
    expect(written == f"// @decomp {OPEN_TWIN}\nint get_a(void) {{ return g_a; }}\n" + DONOR_SOURCE,
           f"the renamed source stands under its marker, in address order: {written!r}", r)
    expect(p.git("diff", "--name-only", f"main...w/{OPEN_TWIN}").split() == [SOURCE], "the branch changes one file", r)
    expect(ticket_status(p) == "open" and not ticket_notes(p), "a port is an attempt: the ticket is as it was", r)
    expect(p.git("status", "--porcelain", "--", "src").strip() == "", "the checkout's source is left alone", r)
    p.run("claim", OPEN_TWIN, "--by", "port")
    r = p.run("verify", OPEN_TWIN, "--model", "twin-port")
    expect(r.returncode == 0 and '"result": "bytes-match"' in r.stdout, "the port passes the clean rebuild", r)
    r, out = port(p, LATER_TWIN)
    written = p.git("show", f"w/{LATER_TWIN}:{SOURCE}")
    expect(out["result"] == "bytes-match" and written == DONOR_SOURCE +
           f"// @decomp {LATER_TWIN}\nint get_d(void) {{ return g_d; }}\n", f"a later address goes after: {written!r}", r)


def claim_and_port(p):
    """What the coordinator runs for a ticket that awaits a port: claim it, then port it."""
    r = p.run("claim", OPEN_TWIN, "--by", "twin-port")
    expect(r.returncode == 0, "the ticket is claimed", r)
    return port(p)


def test_port_match_verified_as_twin_port_is_recorded_with_that_model(base):
    p, builds = port_project(base)
    claim_and_port(p)
    r = p.run("verify", OPEN_TWIN, "--model", "twin-port")
    expect(r.returncode == 0 and ticket_status(p) == "bytes-match" and builds() == 2,
           f"verify rebuilds the ported source itself: {builds()} builds", r)
    got = [(a["ticket"], a["model"], a["result"]) for a in p.lines("attempts.jsonl")]
    expect(got == [(OPEN_TWIN, "twin-port", "bytes-match")], f"the attempt names the model: {got}", r)
    expect(not p.lines("matches.jsonl"), "it is no match before the audit", r)
    r = p.run("audit", OPEN_TWIN, "pass", "--auditor", "other")
    got = [(m["ticket"], m["model"]) for m in p.lines("matches.jsonl")]
    expect(r.returncode == 0 and got == [(OPEN_TWIN, "twin-port")], f"the audited match is credited: {got}", r)
    p.git("merge", "-q", "--no-edit", f"w/{OPEN_TWIN}")
    r = p.run("integrate", OPEN_TWIN)
    expect(r.returncode == 0 and ticket_status(p) == "integrated", "it integrates as a writer's does", r)


def test_port_source_that_fails_verify_is_not_recorded_as_a_match(base):
    asm = f"// @decomp {OPEN_TWIN}\nint get_a(void) {{ __asm nop; return g_a; }}\n"
    for d, (want, path, text) in each(base, [
            ("differ", "symbols.json", json.dumps(dict(PORT_NAMES, g_a="0x00500400"))),  # the clean rebuild
            ("guardrail", SOURCE, asm)]):  # the scan
        p, _ = port_project(d)
        r, out = claim_and_port(p)
        expect(out is not None and out["result"] == "bytes-match", "the port matches before the change", r)
        if path == SOURCE:  # the ported branch holds a refused source
            p.git("checkout", "-q", f"w/{OPEN_TWIN}")
        (p.root / path).write_text(text, newline="\n")
        p.git("commit", "-q", "-m", "change", "--", path)
        p.git("checkout", "-q", "main")
        r = p.run("verify", OPEN_TWIN, "--model", "twin-port")
        got = [(a["model"], a["result"]) for a in p.lines("attempts.jsonl")]
        expect(r.returncode == 4 and got == [("twin-port", want)], f"verify should end in {want}: {got}", r)
        expect(ticket_status(p) == "claimed" and not p.lines("matches.jsonl"), f"{want} is no match", r)
        r = p.run("audit", OPEN_TWIN, "pass", "--auditor", "other")
        expect(r.returncode == 1 and not p.lines("matches.jsonl"), f"and no audit can make {want} one", r)


def test_port_gap_released_is_blocked_reference_with_the_gap_note(base):
    p, builds = port_project(base, names={k: v for k, v in PORT_NAMES.items() if k != "g_a"})
    r, out = claim_and_port(p)
    expect(out is not None and out["result"] == "gap" and builds() == 0, "the port should find a gap", r)
    r = p.run("release", OPEN_TWIN, "--to", "blocked-reference")
    note = ticket_notes(p)
    expect(r.returncode == 0 and ticket_status(p) == "blocked-reference", "the release blocks the ticket", r)
    expect(len(note) == 1 and "gap:" in note[0] and "0x00500008" in note[0], f"the port's note stays: {note}", r)
    expect(p.run("port").stdout.split() == [LATER_TWIN, DONOR], "a blocked ticket awaits no port", r)


def test_port_that_differs_released_goes_to_a_writer(base):
    p, _ = port_project(base, source=EXTRA_SOURCE, names=EXTRA_NAMES)
    r, out = claim_and_port(p)
    expect(out is not None and out["result"] == "differ", "the port should differ", r)
    r = p.run("release", OPEN_TWIN)
    expect(r.returncode == 0 and ticket_status(p) == "open" and len(ticket_notes(p)) == 1, "open, with its note", r)
    r = p.run("next", "--n", "5")
    expect(r.returncode == 0 and listed(r) == [OPEN_TWIN], "next gives it to a writer", r)


def test_port_replaces_a_name_as_a_whole_identifier_only(base):
    source = (f"/* @decomp {DONOR} */\n/* steer: g_c is read once */\n"
              'int get_c(void) { int g_c_long = 0x0g_c; char *s = "g_c"; return g_c + g_c_long * my_g_c; }\n')
    p, _ = port_project(base, source=source)
    r, out = port(p)
    expect(out is not None and out["result"] == "bytes-match", "the port should match", r)
    written = p.git("show", f"w/{OPEN_TWIN}:{SOURCE}").split(f"/* @decomp {DONOR}")[0]
    expect(written == (f"/* @decomp {OPEN_TWIN} */\n/* steer: g_c is read once */\n"
                       'int get_a(void) { int g_c_long = 0x0g_c; char *s = "g_c"; return g_a + g_c_long * my_g_c; }\n'),
           f"longer identifiers, literals and the donor's comments are left alone: {written!r}", r)


def test_port_replaces_what_stands_under_the_tickets_marker(base):
    p, _ = port_project(base, source=f"// @decomp {OPEN_TWIN}\nint get_a(void) {{ return 0; }}\n" + DONOR_SOURCE)
    r, out = port(p)
    written = p.git("show", f"w/{OPEN_TWIN}:{SOURCE}")
    expect(written == f"// @decomp {OPEN_TWIN}\nint get_a(void) {{ return g_a; }}\n" + DONOR_SOURCE,
           f"the text under the marker is the port, and the marker stands once: {written!r}", r)


def test_port_reads_a_name_the_object_file_decorates(base):
    names = {"_get_a": "0x00401200", "?g_a@@3HA": "0x00500008", "_get_c": "0x00401300", "?g_c@@3HA": "0x0050000C",
             "u0002:g_c": "0x00500008", "get_a": "0x00401200", "g_a": "0x00500008"}  # the last two for the fake diff
    p, _ = port_project(base, names=names)
    r, out = port(p)
    written = p.git("show", f"w/{OPEN_TWIN}:{SOURCE}")
    expect(written.startswith(f"// @decomp {OPEN_TWIN}\nint get_a(void) {{ return g_a; }}\n"),
           f"the source spelling is what the two names differ in: {written!r}", r)


def test_port_missing_a_name_in_the_symbol_map_prints_the_addresses_and_builds_nothing(base):
    names = {k: v for k, v in PORT_NAMES.items() if k not in ("get_a", "g_a")}
    p, builds = port_project(base, names=names)
    r, out = port(p)
    expect(r.returncode == 0 and out is not None and out["twin"] == DONOR and out["result"] == "gap"
           and out["differ_bytes"] is None and out["missing"] == ["0x00401200", "0x00500008"],
           "the port should print the addresses the symbol map lacks", r)
    expect(builds() == 0 and f"w/{OPEN_TWIN}" not in branches(p), "a gap builds nothing and writes nothing", r)
    expect(len(ticket_notes(p)) == 1 and "0x00500008" in ticket_notes(p)[0], f"the gap is noted: {ticket_notes(p)}", r)
    expect(not p.lines("ports.jsonl"), "a gap is no try: the port runs again once the map holds the names", r)
    port(p)
    expect(len(ticket_notes(p)) == 1, f"the same gap is noted once: {ticket_notes(p)}", r)
    p.write("symbols.json", json.dumps(PORT_NAMES))
    p.git("commit", "-q", "-am", "repair")
    r, out = port(p)
    expect(out["result"] == "bytes-match" and builds() == 1, "with the names in the map, the port runs", r)


def test_port_needs_no_name_for_a_target_both_twins_share(base):
    functions = {0x401200: caller(0x402000, 0x500008), 0x401300: {"bytes": caller(0x402000, 0x50000C), "status": "integrated"}}
    source = f"// @decomp {DONOR}\nint get_c(void) {{ return unnamed() + g_c; }}\n"
    p, builds = port_project(base, functions=functions, source=source)
    r, out = port(p)
    expect(out is not None and out["result"] != "gap" and builds() == 1,
           "0x00402000 has no name, and needs none: both twins call it", r)


def test_port_where_one_donor_name_would_become_two_is_refused_and_builds_nothing(base):
    functions = {0x401200: fn_bytes(b"\x56", ("data", 0x500008), ("data", 0x500010)),
                 0x401300: {"bytes": fn_bytes(b"\x56", ("data", 0x50000C), ("data", 0x50000C)), "status": "integrated"}}
    source = f"// @decomp {DONOR}\nint get_c(void) {{ return g_c + g_c; }}\n"
    p, builds = port_project(base, functions=functions, source=source)
    r, out = port(p)
    expect(r.returncode == 0 and out is not None and out["twin"] == DONOR and out["result"] == "name-conflict",
           "one donor name for two recipient names is refused", r)
    expect(builds() == 0 and f"w/{OPEN_TWIN}" not in branches(p), "the refusal builds nothing and writes nothing", r)
    note = ticket_notes(p)
    expect(len(note) == 1 and all(w in note[0] for w in (DONOR, "g_c", "g_a", "g_d")), f"the conflict is noted: {note}", r)
    r = p.run("port", OPEN_TWIN)
    expect(r.returncode == 1 and "already tried" in r.stderr and builds() == 0, "the same donor is not tried again", r)


def test_port_that_differs_leaves_a_note_and_the_ticket_open(base):
    p, builds = port_project(base, source=EXTRA_SOURCE, names=EXTRA_NAMES)
    r, out = port(p)
    expect(r.returncode == 0 and out is not None and (out["twin"], out["result"], out["differ_bytes"]) ==
           (DONOR, "differ", 4), "the port should print the twin used and the bytes differing", r)
    expect(Path(out["report"]).is_file(), f"the diff report is kept for the writer: {out}", r)
    note = ticket_notes(p)
    expect(len(note) == 1 and all(w in note[0] for w in (DONOR, "differ", "4B")),
           f"the note holds the twin's id, the result and the bytes differing: {note}", r)
    expect(ticket_status(p) == "open" and f"w/{OPEN_TWIN}" not in branches(p), "the ticket stays open, with no branch", r)
    tried = p.lines("ports.jsonl")
    expect(len(tried) == 1 and (tried[0]["ticket"], tried[0]["twin"], tried[0]["result"], tried[0]["differ_bytes"]) ==
           (OPEN_TWIN, DONOR, "differ", 4), f"the try is recorded: {tried}", r)
    expect(p.temp_left() == [], f"no temp worktree is left: {p.temp_left()}", r)


def test_port_is_tried_once_per_ticket_and_donor_source(base):
    p, builds = port_project(base, source=EXTRA_SOURCE, names=EXTRA_NAMES)
    expect(p.run("port").stdout.split() == [OPEN_TWIN, DONOR, LATER_TWIN, DONOR], "both open twins await a port")
    port(p)
    r = p.run("port", OPEN_TWIN)
    expect(r.returncode == 1 and "already tried" in r.stderr and DONOR in r.stderr, "the second port is refused", r)
    expect(builds() == 1 and len(ticket_notes(p)) == 1 and len(p.lines("ports.jsonl")) == 1,
           "the refusal builds, notes and records nothing", r)
    expect(p.run("port").stdout.split() == [LATER_TWIN, DONOR], "the tried ticket no longer awaits a port")
    p.write(SOURCE, EXTRA_SOURCE.replace("return g_c", "return (g_c)"))
    p.git("commit", "-q", "-am", "the donor is matched another way")
    expect(p.run("port").stdout.split() == [OPEN_TWIN, DONOR, LATER_TWIN, DONOR], "a new donor source is a new pair")
    r, out = port(p)
    expect(out is not None and out["result"] == "differ" and builds() == 2, "so it is tried once more", r)


def test_port_is_refused_without_an_audited_and_integrated_twin(base):
    for status in ("open", "claimed", "bytes-match", "matched", "regressed"):
        functions = PORT_SET | {0x401300: {"bytes": getter(0x50000C), "status": status}}
        p, builds = port_project(sub(base, status), functions=functions)
        r = p.run("port", OPEN_TWIN)
        expect(r.returncode == 1 and "integrated" in r.stderr and not r.stdout.strip() and builds() == 0,
               f"a twin that is {status} is no donor", r)
        expect(p.run("port").stdout.strip() == "", f"no ticket awaits a port from a twin that is {status}")
    p, builds = port_project(sub(base, "itself"))
    r = p.run("port", TID)
    expect(r.returncode == 1 and "no twins" in r.stderr, "a function like no other has no donor", r)
    r = p.run("port", DONOR)
    expect(r.returncode == 1 and "port needs" in r.stderr and builds() == 0, "a matched ticket is not ported", r)


def test_port_without_the_reference_adapter_changes_only_the_functions_own_name(base):
    functions = {0x401300: {"bytes": getter(0x500000), "status": "integrated"}, 0x401400: getter(0x500000),
                 0x401200: getter(0x500008)}
    names = {"get_c": "0x00401300", "get_d": "0x00401400", "g_c": "0x00500000"}
    p, builds = port_project(base, functions=functions, names=names, reference=False)
    r, out = port(p, LATER_TWIN)
    expect(out is not None and (out["twin"], out["result"]) == (DONOR, "bytes-match"), "a byte-identical twin is ported", r)
    written = p.git("show", f"w/{LATER_TWIN}:{SOURCE}")
    expect(written == DONOR_SOURCE + f"// @decomp {LATER_TWIN}\nint get_d(void) {{ return g_c; }}\n",
           f"only the function's own name changes: {written!r}", r)
    expect(r.stderr.count("no reference adapter") == 1 and not ref_calls(p), "the absence is stated once", r)
    r = p.run("port", OPEN_TWIN)
    expect(r.returncode == 1 and "no twins" in r.stderr, "other bytes are no twin without the adapter", r)


def test_port_that_trips_the_guardrail_scan_ends_in_guardrail(base):
    source = f"// @decomp {DONOR}\nint get_c(void) {{ __asm nop; return g_c; }}\n"
    p, builds = port_project(base, source=source)
    r, out = port(p)
    expect(out is not None and out["result"] == "guardrail" and "assembly" in r.stdout and builds() == 0,
           "the scan refuses a ported source as it refuses a writer's", r)
    expect(f"w/{OPEN_TWIN}" not in branches(p) and len(ticket_notes(p)) == 1 and "guardrail" in ticket_notes(p)[0],
           f"it is a failed port: {ticket_notes(p)}", r)


def test_port_refuses_a_writer_branch_that_exists_and_a_wrong_machine(base):
    p, builds = port_project(sub(base, "branch"))
    p.git("branch", f"w/{OPEN_TWIN}")
    r = p.run("port", OPEN_TWIN)
    expect(r.returncode == 1 and f"w/{OPEN_TWIN}" in r.stderr and builds() == 0, "a writer's branch is never overwritten", r)
    p, builds = port_project(sub(base, "machine"))
    expect(p.run("twins").returncode == 0, "the index is built on the accepted target")
    p.target.write_bytes(STORE)
    r = p.run("port", OPEN_TWIN)
    expect(r.returncode == ENV_EXIT and builds() == 0 and not p.lines("ports.jsonl"), "a wrong target builds nothing", r)


# ---- next with twins ----

def spread(*members):
    """Functions for set_functions, each in a unit of its own, so that next may list every one of them.
    A member is (address, size, the parts fn_bytes takes), then any fields to change.
    The one at 0x401000 keeps the project's first unit."""
    return {address: dict({"bytes": fn_bytes(*parts, size=size), "size": size,
                           "unit": UNIT if address == 0x401000 else f"u{address >> 8:04x}"}, **dict(*fields))
            for address, size, parts, *fields in members}


def getting(data):
    return b"V", ("data", data)


def calling(target):
    return b"U", ("call", target)


def next_keys(p):
    r = p.run("next", "--n", "20")
    expect(r.returncode == 0, "next should list", r)
    return r, [tid.split("-")[1] for tid in listed(r)]


def test_next_lists_more_open_twins_before_a_smaller_ticket_with_fewer(base):
    alike, done = (b"X",), {"status": "integrated"}
    p = twins_project(base, spread(
        (0x401000, 10, (b"W",)),
        (0x401100, 20, getting(0x500000)), (0x401200, 20, getting(0x500004)),
        (0x401300, 30, calling(0x402000)), (0x401400, 30, calling(0x402100)), (0x401500, 30, calling(0x402200)),
        # a large group whose other members are matched, with no source in the unit to port from
        (0x401600, 41, alike), (0x401700, 41, alike, done), (0x401800, 41, alike, done), (0x401900, 41, alike, done)))
    r, got = next_keys(p)
    expect(got == ["00401300", "00401400", "00401500", "00401100", "00401200", "00401000", "00401600"],
           f"two open twins, then one, then none by size: {got}", r)


def test_next_keeps_size_then_address_among_equal_open_twins(base):
    p = twins_project(base, spread(
        (0x401000, 30, getting(0x500000)), (0x401100, 30, getting(0x500004)),
        (0x401200, 20, calling(0x402000)), (0x401300, 20, calling(0x402100))))
    r, got = next_keys(p)
    expect(got == ["00401200", "00401300", "00401000", "00401100"], f"size, then address: {got}", r)


def test_next_lists_a_smaller_tier_first_whatever_the_twin_counts(base):
    p = twins_project(base, spread(
        (0x401000, 20, getting(0x500000)), (0x401100, 20, getting(0x500004)), (0x401200, 20, getting(0x500008)),
        (0x401300, 4, (b"W",), {"tier": "TINY"})))
    r, got = next_keys(p)
    expect(got == ["00401300", "00401000", "00401100", "00401200"], f"TINY first: {got}", r)


def test_next_holds_a_ticket_with_an_untried_matched_twin_until_its_port_fails(base):
    p, builds = port_project(base, source=EXTRA_SOURCE, names=EXTRA_NAMES)
    r = p.run("next", "--n", "5")
    expect(r.returncode == 0 and listed(r) == [tid_at(0x401000)], "both open twins await a port", r)
    r = p.run("next", "--first", OPEN_TWIN, "--reason", "user asked")
    expect(r.returncode == 1 and DONOR in r.stderr and "port" in r.stderr and not events(p),
           "--first offers no writer a ticket a port may settle", r)
    expect(builds() == 0, f"next builds nothing: {builds()}", r)
    r, out = port(p)
    expect(out is not None and out["result"] == "differ", "the port should differ", r)
    r = p.run("next", "--n", "5")
    expect(r.returncode == 0 and listed(r) == [OPEN_TWIN], "once its port failed, a writer gets it", r)


# ---- similar over masked bytes ----

def similar_project(base, mine, solved, reference=True):
    """A twins project where `mine` is the project's own ticket and each of `solved` (address to bytes,
    or to a dict as in set_functions) is a matched function. Returns (project, `similar`'s process)."""
    functions = {0x401000: mine}
    for address, f in solved.items():
        functions[address] = dict(f if isinstance(f, dict) else {"bytes": f}, status="integrated")
    p = twins_project(base, functions, reference=reference)
    p.write("ledger/matches.jsonl", matches_ledger(*map(tid_at, solved)))
    return p, p.run("similar", TID)


def similar_rows(r):
    """`similar`'s lines as (closeness, id, marked as a twin)."""
    return [(float(w[0]), w[1], w[-1] == "twin") for w in map(str.split, r.stdout.splitlines())]


def four_references(codes, targets):
    """Five stretches of plain code with a reference after each of the first four."""
    parts = [codes[0]]
    for kind, target, code in zip(("call", "data", "call", "data"), targets, codes[1:]):
        parts += [(kind, target), code]
    return fn_bytes(*parts)


CODES = [b"\x01\x02", b"\x03\x04", b"\x05\x06", b"\x07\x08", b"\x09\x0a"]
RECODED = [b"\x0b\x0c", b"\x03\x04", b"\x05\x06", b"\x0d\x0e", b"\x09\x0a"]
TARGETS = [0x11121314, 0x21222324, 0x31323334, 0x41424344]
OTHER_TARGETS = [0x51525354, 0x61626364, 0x71727374, 0x7A7B7C7D]


def test_similar_compares_the_bytes_with_the_address_operands_masked(base):
    mine = four_references(CODES, TARGETS)
    solved = {0x401100: four_references(RECODED, TARGETS), 0x401200: four_references(CODES, OTHER_TARGETS)}
    _, r = similar_project(base, mine, solved)
    got = {tid: score for score, tid, _ in similar_rows(r)}
    expect(r.returncode == 0 and got[tid_at(0x401200)] == 1.0 > got[tid_at(0x401100)],
           f"the same code at other addresses is closer than other code at the same addresses: {got}", r)
    expect("reference adapter" not in r.all, "the adapter is present", r)
    _, r = similar_project(sub(base, "raw"), mine, solved, reference=False)
    got = {tid: score for score, tid, _ in similar_rows(r)}
    expect(got[tid_at(0x401100)] > got[tid_at(0x401200)], f"without the adapter the raw bytes decide: {got}", r)
    expect(r.stderr.count("no reference adapter") == 1, "the absence is stated once", r)


def test_similar_lists_a_solved_twin_first_and_marks_it(base):
    # The function at 0x401100 has the same masked bytes and another size, so it is as close and no twin.
    p, r = similar_project(base, getter(0x500000), {0x401100: {"bytes": fn_bytes(b"V", ("data", 0x500004), size=41), "size": 41},
                                                    0x401200: getter(0x500008)})
    want = [(1.0, tid_at(0x401200), True), (1.0, tid_at(0x401100), False)]
    expect(r.returncode == 0 and similar_rows(r) == want, f"the twin leads: {r.stdout}", r)
    r = p.run("similar", TID)
    expect(r.returncode == 0 and len(ref_calls(p)) == 3, f"the index answers a second call: {ref_calls(p)}", r)
    _, r = similar_project(sub(base, "raw"), getter(0x500000),
                           {0x401100: {"bytes": getter(0x500000), "size": 41}, 0x401200: getter(0x500000)},
                           reference=False)
    expect(similar_rows(r) == want, f"without the adapter the byte-identical function of equal size is the twin: {r.stdout}", r)


# ---- dossier ----

# The project's own function: a call, a data read of a string and a jump, with the symbol map naming all three.
MINE = fn_bytes(b"\x55", ("call", 0x00402000), ("data", 0x00403000), ("jump", 0x00404000))
NAMED = {"_helper": "0x402000", "u0001:greeting": "0x00403000", "_exit": "0x00404000"}


def dossier_project(base, mine=MINE, named=NAMED, others=None, **kw):
    p = twins_project(base, {0x401000: mine} | (others or {}), **kw)
    p.write("symbols.json", json.dumps(named))
    p.git("add", "-A")
    p.git("commit", "-q", "--allow-empty", "-m", "symbols")
    return p


def dossier(p, tid=TID):
    r = p.run("dossier", tid)
    expect(r.returncode == 0 and len(r.stdout.splitlines()) == 1, "the dossier is one line of JSON", r)
    return json.loads(r.stdout)


def gaps(p, tid=TID):
    r = p.run("dossier", tid, "--gaps")
    expect(r.returncode == 0, "--gaps should exit 0", r)
    return r.stdout.splitlines()


def test_dossier_prints_every_field_for_a_ticket_whose_references_resolve(base):
    p = dossier_project(base)
    got = dossier(p)
    expect(list(got) == ["id", "unit", "address", "size", "tier", "status", "compiler", "unresolved", "references",
                         "strings", "twins", "similar", "last_check", "search_open", "search_reason", "notes"],
           f"every field, in this order: {list(got)}")
    expect([got[k] for k in ("id", "unit", "address", "size", "tier", "status", "compiler")]
           == [TID, UNIT, ADDRESS, 37, "SMALL", "open", None], f"the ticket's own fields: {got}")
    expect(got["unresolved"] == 0 and got["references"] == [
        {"offset": 2, "kind": "call", "target": "0x00402000", "name": "_helper"},
        {"offset": 7, "kind": "data", "target": "0x00403000", "name": "u0001:greeting"},
        {"offset": 12, "kind": "jump", "target": "0x00404000", "name": "_exit"}], f"in instruction order: {got}")
    expect(got["strings"] == [] and got["twins"] == [] and got["similar"] == [] and got["last_check"] is None
           and got["notes"] == {"count": 0, "latest": None}, f"a fresh ticket: {got}")


def test_dossier_names_the_units_compiler(base):
    p = dossier_project(base, config={"compiler": "compiler", "unit_compilers": {UNIT: "other"}})
    got = dossier(p)
    expect(got["compiler"] == "other", f"the unit's own compiler: {got}")


def test_dossier_counts_a_reference_the_symbol_map_does_not_name_and_gaps_lists_it(base):
    # A name private to another unit does not name an address for this one.
    p = dossier_project(base, named={"_helper": "0x00402000", "u0002:greeting": "0x00403000"})
    got = dossier(p)
    expect(got["unresolved"] == 2 and [r["name"] for r in got["references"]] == ["_helper", None, None],
           f"two references have no name: {got}")
    expect(gaps(p) == ["0x00403000 7 data", "0x00404000 12 jump"], f"target, offset and kind: {gaps(p)}")


# A symbol map that leaves MINE's data read and jump unnamed.
GAPPED = {"_helper": "0x00402000"}


def block_at_dispatch(p):
    """What `decomp-run` runs for a picked ticket whose gap list is not empty."""
    r = p.run("claim", TID, "--by", "gap-list")
    expect(r.returncode == 0, "the claim is taken", r)
    return p.run("release", TID, "--to", "blocked-reference", "--gap-list")


def blocked_at_dispatch(p):
    """The count on the `gaps:` line of `report`."""
    r = p.run("report")
    got = re.fullmatch(r"\s*(\d+) blocked at dispatch by the gap list", report_line(r, "gaps:"))
    expect(got is not None, "report should count the tickets blocked at dispatch", r)
    return int(got[1])


def test_gap_list_release_blocks_the_ticket_notes_the_gap_lines_and_records_why(base):
    p = dossier_project(base, named=GAPPED)
    r = block_at_dispatch(p)
    expect(r.returncode == 0 and ticket_status(p, TID) == "blocked-reference", "the ticket is blocked", r)
    note = ticket_notes(p, TID)
    expect(len(note) == 1 and note[0].endswith(" gap: 0x00403000 7 data; 0x00404000 12 jump"),
           f"the note is the gap lines: {note}", r)
    got = [(e["event"], e["ticket"]) for e in p.lines("events.jsonl")]
    expect(got == [("blocked-at-dispatch", TID)], f"the cause is recorded: {got}", r)
    expect(not p.lock_file(f"unit-{UNIT}").exists(), "the unit is free again", r)


def test_gap_list_release_is_refused_when_there_is_no_gap_list(base):
    for d, kw in each(base, [{}, {"reference": False, "named": GAPPED}]):
        p = dossier_project(d, **kw)
        r = block_at_dispatch(p)
        expect(r.returncode == 1 and "no unresolved reference" in r.stderr, "there is nothing to block on", r)
        expect(ticket_status(p, TID) == "claimed" and not p.lines("events.jsonl"), "nothing changes", r)


def test_gap_list_release_needs_the_blocked_reference_target(base):
    p = dossier_project(base, named=GAPPED)
    p.run("claim", TID, "--by", "gap-list")
    r = p.run("release", TID, "--gap-list")
    expect(r.returncode == 1 and "--to blocked-reference" in r.stderr, "the flag names its target", r)
    expect(ticket_status(p, TID) == "claimed", "nothing changes", r)


def test_report_counts_a_block_at_dispatch_and_not_a_writer_s_gap(base):
    other = tid_at(0x401100)
    p = dossier_project(base, named=GAPPED, others={0x401100: MINE})
    expect(blocked_at_dispatch(p) == 0, "none yet")
    p.run("claim", other, "--by", "w1")
    r = p.run("release", other, "--to", "blocked-reference")
    expect(r.returncode == 0 and blocked_at_dispatch(p) == 0, "a writer's gap is not counted", r)
    r = block_at_dispatch(p)
    expect(r.returncode == 0 and blocked_at_dispatch(p) == 1, "the block at dispatch is counted", r)


def test_report_count_of_blocks_at_dispatch_falls_when_the_ticket_is_reopened(base):
    p = dossier_project(base, named=GAPPED)
    block_at_dispatch(p)
    r = p.run("release", TID, "--to", "open")
    expect(r.returncode == 0 and blocked_at_dispatch(p) == 0, "a reopened ticket is not counted", r)
    p.run("claim", TID, "--by", "w1")
    r = p.run("release", TID, "--to", "blocked-reference")
    expect(r.returncode == 0 and blocked_at_dispatch(p) == 0, "a writer's gap on it later is not counted", r)


def test_dossier_gaps_prints_nothing_when_every_reference_resolves(base):
    r = dossier_project(base).run("dossier", TID, "--gaps")
    expect(r.returncode == 0 and r.all == "", "no unresolved reference, so no output", r)


def test_dossier_shows_the_text_of_a_data_reference_trimmed(base):
    p = dossier_project(base)
    p.write(".decomp/texts.json", json.dumps({"0x00403000": "  hello, %s\n", "0x00402000": "no data reference"}))
    got = dossier(p)
    expect(got["strings"] == [{"offset": 7, "target": "0x00403000", "text": "hello, %s"}], f"wrong strings: {got}")
    expect(all(set(r) == {"offset", "kind", "target", "name"} for r in got["references"]),
           f"the text is in strings only: {got}")


def test_refs_refuses_a_text_that_is_not_a_string(base):
    p = refs_project(base)
    p.write(".decomp/texts.json", json.dumps({"0x00403000": 5}))
    r = p.run("refs", TID)
    expect(r.returncode == 1 and "reference adapter" in r.stderr and "`text`" in r.stderr, "a number is no text", r)


def test_dossier_lists_the_twin_group_and_the_functions_similar_gives(base):
    p = dossier_project(base, others={0x401100: caller(0x402000),
                                      0x401200: {"bytes": MINE, "status": "integrated"},
                                      0x401300: {"bytes": MINE, "status": "claimed"}})
    p.write("ledger/matches.jsonl", matches_ledger(tid_at(0x401200)))
    got = dossier(p)
    expect(got["twins"] == [{"id": TID, "status": "open"}, {"id": tid_at(0x401200), "status": "integrated"},
                            {"id": tid_at(0x401300), "status": "claimed"}], f"the group with statuses: {got}")
    r = p.run("similar", TID)
    expect(got["similar"] == [{"closeness": 1.0, "id": tid_at(0x401200), "size": 37, "source": SOURCE, "twin": True}]
           and r.stdout == f"1.00 {tid_at(0x401200)} 37B {SOURCE} twin\n", f"what similar gives: {got}", r)


def test_dossier_holds_the_last_check_the_search_gate_and_the_notes(base):
    p = dossier_project(base)
    got = dossier(p)
    expect(got["last_check"] is None and got["search_open"] is False and "no check" in got["search_reason"],
           f"before any check: {got}")
    p.write(SOURCE, MARK + "int f(void) { return 2; }\n")
    r, out = p.check()
    expect(out is not None and out["result"] == "differ", "the check should differ", r)
    r = p.run("check", TID, "--force", "--category", "register-allocation")
    out = json.loads(r.stdout.splitlines()[0])
    for text in ("first try", "second  try"):
        expect(p.run("note", TID, text).returncode == 0, "note should pass")
    got = dossier(p)
    expect(got["last_check"] == {"result": "differ", "category": "register-allocation", "differ_bytes": 3,
                                 "report": out["report"]}, f"the latest check: {got}", r)
    expect(out["search_open"] is True and got["search_open"] == out["search_open"]
           and got["search_reason"] == out["search_reason"], f"the gate as check prints it: {got}", r)
    expect(got["notes"]["count"] == 2 and got["notes"]["latest"].endswith(" second try"), f"the notes: {got}")


def test_dossier_without_the_adapter_prints_the_rest(base):
    p = dossier_project(base, reference=False, others={0x401100: MINE})
    got = dossier(p)
    expect(got["references"] == got["strings"] == got["unresolved"] == "unavailable", f"no adapter: {got}")
    expect(len(got) == 16 and [m["id"] for m in got["twins"]] == [TID, tid_at(0x401100)] and got["id"] == TID
           and got["notes"] == {"count": 0, "latest": None}, f"every other field is printed: {got}")
    r = p.run("dossier", TID, "--gaps")
    expect(r.returncode == 0 and not r.stdout and "no reference adapter" in r.stderr,
           "the gaps are unknown, which stderr says", r)


def test_dossier_builds_nothing_and_changes_no_project_file(base):
    build = PY + ' -c "open(\'.decomp/built\', \'w\')"'
    p = dossier_project(base, config={"build": build},
                        others={0x401100: {"bytes": MINE, "status": "integrated"}})
    p.write("ledger/matches.jsonl", matches_ledger(tid_at(0x401100)))
    before = p.git("status", "--porcelain", "-uall")
    for args in ((), ("--gaps",)):
        r = p.run("dossier", TID, *args)
        expect(r.returncode == 0, "dossier should run", r)
    expect(not (p.root / ".decomp" / "built").exists(), "no build adapter call", r)
    expect(p.git("status", "--porcelain", "-uall") == before, "no project file is changed", r)
    expect(len(ref_calls(p)) == 2, f"one reference call per function, then the index: {ref_calls(p)}", r)


# ---- locks ----

def test_a_claim_in_one_worktree_holds_in_every_other(base):
    p = Project(base)
    wt = p.base / "wt"
    p.git("worktree", "add", "-q", str(wt), "-b", "side")
    r = p.run("claim", TID, "--by", "w1", cwd=wt)
    expect(r.returncode == 0, "the claim should succeed", r)
    r = p.run("claim", TID, "--by", "w2")
    expect(r.returncode == 3 and "locked" in r.stderr and "w1" in r.stderr, "the main checkout should see the lock", r)
    r = p.run("lock", "reference", "--by", "c")
    expect(r.returncode == 0, "another lock is free", r)
    r = p.run("lock", "reference", "--by", "d", cwd=wt)
    expect(r.returncode == 3, "the worktree should see the reference lock", r)


def test_unit_mapped_to_tool_outside_manifest_is_an_environment_result(base):
    p = Project(base, config={"compiler": "compiler", "unit_compilers": {UNIT: "ghost"}}, status="claimed")
    r = p.run("check", TID)
    expect(r.returncode == ENV_EXIT and "ghost" in r.stderr and '"result"' not in r.stdout, "check should exit 6", r)
    p.branch(f"w/{TID}", {SOURCE: CLEAN + "/* w */\n"})
    r = p.run("verify", TID, "--model", "m")
    expect(r.returncode == ENV_EXIT and not (p.root / "ledger").exists(), "verify should exit 6, recording nothing", r)


# ---------- behaviour of doctor that predates this script ----------

def test_doctor_fails_on_missing_tool_file(base):
    r = Project(base, installed=()).run("doctor")
    expect(r.returncode == ENV_EXIT and "compiler: missing" in r.stderr, "a missing tool file should exit 6", r)


def test_doctor_fails_on_wrong_banner(base):
    r = Project(base).run("doctor", env={"FAKE_BANNER": "FakeCC 2.0"})
    expect(r.returncode == ENV_EXIT and "banner lacks" in r.stderr, "a wrong banner should exit 6", r)


# ---------- banner file: a tool with no executable is pinned by a file ----------

SDK_VERSION_FILE = "include/sdkver.h"


def sdk_version_file(p):
    return p.root / ".decomp" / "toolchain" / "sdk" / SDK_VERSION_FILE


def sdk_project(base, contents="#define SDK_VERSION \"FakeSDK 7.1\"\n", encoding="utf-8", **fields):
    """A project with a header-only tool. `contents` None leaves its banner file missing."""
    sdk = {"name": "sdk", "product": "FakeSDK 7.1", "installed_by": "user",
           "banner_file": SDK_VERSION_FILE, "banner": "FakeSDK 7.1"}
    sdk.update(fields)
    sdk = {k: v for k, v in sdk.items() if v is not None}
    p = Project(base, manifest=dict(legacy_manifest(), tools=[tool_entry(), sdk]))
    if contents is not None:
        sdk_version_file(p).parent.mkdir(parents=True)
        sdk_version_file(p).write_bytes(contents.encode(encoding))
    return p


def test_doctor_passes_when_the_banner_file_holds_the_banner(base):
    r = sdk_project(base).run("doctor")
    expect(r.returncode == 0 and "sdk ok: FakeSDK 7.1" in r.stdout, "doctor should pass on the banner file", r)


def test_doctor_fails_when_the_banner_file_holds_another_version(base):
    r = sdk_project(base, contents="#define SDK_VERSION \"FakeSDK 7.0\"\n").run("doctor")
    expect(r.returncode == ENV_EXIT and "ENVIRONMENT: sdk: banner lacks 'FakeSDK 7.1'" in r.stderr,
           "another version in the banner file should exit 6, naming the tool", r)


def test_doctor_fails_on_a_missing_banner_file(base):
    r = sdk_project(base, contents=None).run("doctor")
    expect(r.returncode == ENV_EXIT and "ENVIRONMENT: sdk:" in r.stderr and "sdkver.h" in r.stderr,
           "a missing banner file should exit 6, naming the file", r)


def test_doctor_fails_on_a_tool_with_both_banner_file_and_banner_cmd(base):
    r = sdk_project(base, banner_cmd=PY + ' -c "print(\'FakeSDK 7.1\')"').run("doctor")
    expect(r.returncode == ENV_EXIT and "ENVIRONMENT: sdk:" in r.stderr and "both" in r.stderr,
           "a tool with both pins should exit 6, naming the tool", r)


def test_doctor_fails_on_a_tool_with_neither_banner_file_nor_banner_cmd(base):
    r = sdk_project(base, banner_file=None).run("doctor")
    expect(r.returncode == ENV_EXIT and "ENVIRONMENT: sdk:" in r.stderr and "neither" in r.stderr,
           "a tool with no pin should exit 6, naming the tool", r)


def test_doctor_reads_a_banner_file_in_another_encoding(base):
    for d, encoding in each(base, ("utf-16", "utf-16-le", "cp1252")):
        r = sdk_project(d, contents="// café ©\r\n#define SDK_VERSION \"FakeSDK 7.1\"\r\n",
                        encoding=encoding).run("doctor")
        expect(r.returncode == 0 and "sdk ok: FakeSDK 7.1" in r.stdout, f"doctor should read a {encoding} file", r)


def test_check_stops_trusting_the_last_pass_when_the_banner_file_changes(base):
    p = sdk_project(base)
    expect_match(p)
    sdk_version_file(p).write_text("#define SDK_VERSION \"FakeSDK 8.0 beta\"\n")
    r = p.run("check", TID)
    expect(r.returncode == ENV_EXIT and "sdk: banner lacks" in r.stderr, "a changed banner file ends the trust", r)


def test_worktrees_share_the_main_checkouts_machine_folder(base):
    p = Project(base)
    wt = p.base / "wt"
    p.git("worktree", "add", "-q", str(wt), "-b", "side")
    expect(not (wt / ".decomp").exists(), "the worktree should have no machine folder of its own")
    r = p.run("doctor", cwd=wt)
    expect(r.returncode == 0 and "doctor: ok" in r.stdout, "doctor should pass in a worktree", r)
    r = p.run("check", TID, cwd=wt)
    expect(r.returncode == 0 and "bytes-match" in r.stdout, "check should run in a worktree", r)


def test_decomp_local_names_another_machine_folder(base):
    p = Project(base)
    clone = p.base / "clone"
    subprocess.run(["git", "clone", "-q", str(p.root), str(clone)], check=True, capture_output=True)
    r = p.run("doctor", cwd=clone)
    expect(r.returncode == ENV_EXIT, "a clone has no machine folder", r)
    r = p.run("doctor", cwd=clone, env={"DECOMP_LOCAL": str(p.root / ".decomp")})
    expect(r.returncode == 0, "DECOMP_LOCAL should supply one", r)


def test_check_trusts_the_last_pass_until_a_watched_file_changes(base):
    p = Project(base)
    broken = {"FAKE_BANNER": "FakeCC 2.0"}
    expect_match(p)
    expect_match(p, env=broken)  # trusted: nothing watched has changed
    r = p.run("doctor", env=broken)
    expect(r.returncode == ENV_EXIT, "a full doctor never trusts the cache", r)
    r = p.run("check", TID, env=broken)
    expect(r.returncode == ENV_EXIT, "a failed doctor should clear the cached pass", r)
    expect_match(p)
    p.target.write_bytes(STORE)
    r = p.run("check", TID)
    expect(r.returncode == ENV_EXIT and "ENVIRONMENT: target" in r.stderr, "a changed target ends the trust", r)


def state_of(p):
    """The state word `report` prints on its state line."""
    r = p.run("report")
    return report_line(r, "state:").split()[0]


def test_report_states_more_when_a_ticket_is_ready(base):
    p = started_project(base, status="integrated", files=second_ticket(status="open"))
    expect(state_of(p) == "more", "a ready ticket means more", p.run("report"))


def test_report_states_stuck_when_the_rest_are_blocked_or_regressed(base):
    p = started_project(base, status="regressed", files=second_ticket(status="blocked-reference"))
    expect(state_of(p) == "stuck", "nothing ready means stuck", p.run("report"))


def test_report_states_finished_when_every_ticket_is_revalidated(base):
    p = started_project(base, status="revalidated", files=second_ticket(status="revalidated"))
    expect(state_of(p) == "finished", "all revalidated means finished", p.run("report"))


def test_report_does_not_state_finished_for_integrated_tickets(base):
    p = started_project(base, status="revalidated", files=second_ticket(status="integrated"))
    expect(state_of(p) == "more", "integrated, not revalidated, is not finished", p.run("report"))


def twins_counted(p):
    """The counts on the `twins:` line of `report`: (groups, open with a matched twin, matched by port)."""
    r = p.run("report")
    got = re.fullmatch(r"\s*(\d+) groups, (\d+) open with a matched twin, (\d+) matched by port",
                       report_line(r, "twins:"))
    expect(r.returncode == 0 and got is not None, "report should count the twins", r)
    return tuple(map(int, got.groups()))


def test_report_counts_twin_groups_and_the_open_functions_with_a_matched_twin(base):
    p = twins_project(base, TWIN_SET)
    expect(twins_counted(p) == (2, 2, 0), f"two groups, two getters beside the matched one: {twins_counted(p)}")
    expect(len(ref_calls(p)) == 6, f"the index is built once: {ref_calls(p)}")
    set_functions(p, TWIN_SET | {0x401200: {"bytes": getter(0x500008), "status": "matched"}})
    expect(twins_counted(p) == (2, 1, 0), f"one fewer once it is matched: {twins_counted(p)}")


def test_report_counts_zero_twins_where_no_function_has_one(base):
    p = twins_project(base, {0x401000: fn_bytes(b"\x57"), 0x401100: fn_bytes(b"\x58")})
    expect(twins_counted(p) == (0, 0, 0), f"no groups: {twins_counted(p)}")


def match(p, tid, model):
    """Claim a ticket, port its twin's source as its writer branch, then verify it under `model` and audit it."""
    p.run("claim", tid, "--by", model)
    port(p, tid)
    r = p.run("verify", tid, "--model", model)
    expect(r.returncode == 0, "the clean rebuild matches", r)


def audit_and_integrate(p, tid):
    r = p.run("audit", tid, "pass", "--auditor", "other")
    expect(r.returncode == 0, "the audit passes", r)
    p.git("merge", "-q", "--no-edit", f"w/{tid}")
    r = p.run("integrate", tid)
    expect(r.returncode == 0, "it integrates", r)


def test_report_counts_a_match_by_port_and_not_a_writer_s(base):
    p, _ = port_project(base)
    expect(twins_counted(p) == (1, 2, 0), f"the donor's match is not a port: {twins_counted(p)}")
    match(p, OPEN_TWIN, "twin-port")
    expect(twins_counted(p) == (1, 2, 0), f"no match before the audit: {twins_counted(p)}")
    audit_and_integrate(p, OPEN_TWIN)
    expect(twins_counted(p) == (1, 1, 1), f"the port's match is counted: {twins_counted(p)}")
    match(p, LATER_TWIN, "sonnet")
    audit_and_integrate(p, LATER_TWIN)
    expect(twins_counted(p) == (1, 0, 1), f"a writer's match is not: {twins_counted(p)}")


def test_report_does_not_count_a_port_the_audit_refused_and_a_writer_then_matched(base):
    p, _ = port_project(base)
    match(p, OPEN_TWIN, "twin-port")
    r = p.run("audit", OPEN_TWIN, "fail", "--auditor", "other")
    expect(r.returncode == 0, "the audit refuses it", r)
    r = p.run("release", OPEN_TWIN)
    p.run("claim", OPEN_TWIN, "--by", "sonnet")
    r = p.run("verify", OPEN_TWIN, "--model", "sonnet")
    expect(r.returncode == 0, "the writer's branch matches", r)
    audit_and_integrate(p, OPEN_TWIN)
    expect(twins_counted(p) == (1, 1, 0), f"the match is the writer's: {twins_counted(p)}")


def test_report_without_the_adapter_counts_the_byte_identical_twins(base):
    p = twins_project(base, {0x401000: getter(0x500000), 0x401100: {"bytes": getter(0x500000), "status": "integrated"},
                             0x401200: caller(0x402000), 0x401300: caller(0x402100)}, reference=False)
    expect(twins_counted(p) == (1, 1, 0), f"equal bytes only: {twins_counted(p)}")
    r = p.run("report")
    expect(r.all.count("no reference adapter") == 1 and not ref_calls(p), "the absence is stated once", r)


def test_report_prints_the_rest_when_the_twins_cannot_be_counted(base):
    for d, (why, kw, drop) in each(base, [
            ("exit 3", {"config": {"reference": '"{python}" -c "raise SystemExit(3)"'}}, False),
            ("ENVIRONMENT: target", {"target": STORE}, False),
            ("expected bytes", {}, True)]):
        p = twins_project(d, TWIN_SET, **kw)
        if drop:
            (p.root / "expected" / "00401000.bin").unlink()
        r = p.run("report")
        expect(r.returncode == 0 and why in r.stderr, f"report should say why: {why}", r)
        expect("twins:" not in r.stdout, "no count is better than a wrong one", r)
        expect(report_line(r, "state:").split() == ["more"] and "tried:" in r.stdout, "the rest is printed", r)


# ---- whole-binary link ----

# The fake linker concatenates the plan's raw blocks and each source function's bytes
# in file offset order. A function's bytes are what its object holds: the fake compiler
# copies the source, so a source line `/* bytes <id> <hex> */` is the compiled function.
FAKE_LINK = ("import json, os, re, sys\n"
             "plan = json.load(open(sys.argv[1]))\n"
             "target = open(os.environ['DECOMP_TARGET'], 'rb').read()\n"
             "pieces = [(b['offset'], target[b['offset']:b['offset'] + b['size']]) for b in plan['blocks']]\n"
             "for o in plan['objects']:\n"
             "    held = dict(re.findall(r'bytes (\\S+) ([0-9a-f]+)', open(o['obj']).read()))\n"
             "    pieces += [(f['offset'], bytes.fromhex(held.get(f['id'], ''))) for f in o['functions']]\n"
             "open(sys.argv[2], 'wb').write(b''.join(d for _, d in sorted(pieces)))\n"
             "open(sys.argv[2] + '.plan.json', 'w').write(json.dumps(plan))\n")
LINK_CMD = '"{python}" "{tools}/link.py" "{plan}" "{out}"'
TID3 = "u0002-00402030"  # the second unit's second function, never matched
LAYOUT = [(TID, ADDRESS, 0x400), (TID2, "0x00402000", 0x800), (TID3, "0x00402030", 0x830)]
LIBRARY_AT = 0x430  # an out-of-scope function in the first unit


def code_line(tid, offset, flip=False):
    data = RETAIL[offset:offset + 37]
    if flip:
        data = patched(data, 5)
    return f"/* bytes {tid} {data.hex()} */\n"


def link_project(base, statuses=("integrated", "integrated", "open"), config=None, flip=None, **kw):
    """Two units: u0001 holds one in-scope and one library function, u0002 two in-scope ones."""
    functions = [{"address": a, "size": 37, "unit": t.split("-")[0], "scope": "in", "offset": o} for t, a, o in LAYOUT]
    functions.insert(1, {"address": "0x00401030", "size": 16, "unit": UNIT, "scope": "library", "offset": LIBRARY_AT})
    inv = {"units": [{"id": UNIT, "source": SOURCE, "start": "0", "end": "0"},
                     {"id": "u0002", "source": "src/u0002.c", "start": "0", "end": "0"}], "functions": functions}
    src2 = MATCHING2 + code_line(TID2, 0x800, flip == TID2) + f"// @decomp {TID3}\n" + code_line(TID3, 0x830)
    files = dict(second_ticket(statuses[1], source=src2), **{
        "inventory.json": json.dumps(inv), "tools/link.py": FAKE_LINK,
        f"tickets/u0002/{TID3}.md": ticket_text(TID3, "0x00402030", "src/u0002.c", statuses[2])})
    files.update(kw.pop("files", {}))
    p = Project(base, source=CLEAN + code_line(TID, 0x400, flip == TID), status=statuses[0],
                config=dict({"link": LINK_CMD}, **(config or {})), files=files, **kw)
    p.git("tag", "decomp-start")
    return p


def link_output(r):
    """The path the result line names."""
    line = next(l for l in r.stdout.splitlines() if l.startswith("link:"))
    return Path(line.split("output ", 1)[1].strip())


def received_plan(r):
    return json.loads(Path(str(link_output(r)) + ".plan.json").read_text())


def test_link_takes_a_fully_matched_unit_from_source_and_a_partly_matched_one_from_blocks(base):
    p = link_project(base)
    r = p.run("link")
    expect(r.returncode == 0 and "link: pass" in r.stdout, "the link should reproduce the target", r)
    plan = received_plan(r)
    expect([o["unit"] for o in plan["objects"]] == [UNIT], f"only u0001 is from source: {plan['objects']}", r)
    expect([f["id"] for f in plan["objects"][0]["functions"]] == [TID], "the library function is not from source", r)
    covered = sorted([(b["offset"], b["size"]) for b in plan["blocks"]] + [(0x400, 37)])
    expect(covered == [(0, 0x400), (0x400, 37), (0x425, len(RETAIL) - 0x425)], f"blocks cover the rest: {covered}", r)
    expect(link_output(r).read_bytes() == RETAIL, "the output is the target's bytes", r)


def link_events(p):
    path = p.root / "ledger" / "events.jsonl"
    return [e for e in map(json.loads, path.read_text().splitlines()) if e["event"] == "link"] if path.exists() else []


def ticket_texts(p):
    return {f: f.read_text() for f in sorted((p.root / "tickets").glob("*/*.md"))}


def test_link_takes_a_unit_holding_a_function_the_edition_differs_on_from_blocks(base):
    manifest = {"target": {"editions": [{"name": "retail 1.0", "sha256": sha(RETAIL), "size": len(RETAIL),
                                         "differs": ["0x00402000"]}]}, "tools": [tool_entry()]}
    p = link_project(base, statuses=("integrated",) * 3, manifest=manifest, flip=TID2)
    r = p.run("link")
    expect(r.returncode == 0 and "link: pass" in r.stdout, "u0002 comes from blocks, so its source is not linked", r)
    expect([o["unit"] for o in received_plan(r)["objects"]] == [UNIT], "only u0001 is from source", r)


def test_link_from_raw_blocks_alone_reproduces_the_target_hash(base):
    p = link_project(base, statuses=("open",) * 3)
    r = p.run("link")
    expect(r.returncode == 0 and "link: pass" in r.stdout, "a blocks-only link should pass", r)
    expect(received_plan(r)["objects"] == [], "no unit comes from source", r)
    expect(sha(link_output(r).read_bytes()) == sha(RETAIL), "the output hashes as the target", r)


def test_link_reports_the_share_of_in_scope_code_bytes_from_source(base):
    for d, (statuses, share) in each(base, [(("integrated", "integrated", "open"), "37 / 111 in-scope code B from source (33.33%)"),
                                            (("revalidated",) * 3, "111 / 111 in-scope code B from source (100.00%)"),
                                            (("open", "revalidated", "integrated"), "74 / 111 in-scope code B from source (66.67%)")]):
        r = link_project(d, statuses=statuses).run("link")
        expect(r.returncode == 0 and share in r.stdout, f"the result line should say {share}", r)


def test_link_mismatch_names_the_first_differing_offset_and_its_owner(base):
    p = link_project(base, flip=TID)
    before = ticket_texts(p)
    r = p.run("link")
    expect(r.returncode not in (0, ENV_EXIT) and "link: mismatch" in r.stdout, "a mismatch should exit nonzero", r)
    expect(f"first difference at file offset 0x405: unit {UNIT} function {TID}" in r.stdout, "it names the owner", r)
    expect(ticket_texts(p) == before, "no ticket status changes", r)
    expect([e["result"] for e in link_events(p)] == ["mismatch"], "the event records the mismatch", r)


def test_link_appends_exactly_one_event_per_run(base):
    p = link_project(base)
    for n in (1, 2):
        r = p.run("link")
        expect(r.returncode == 0 and len(link_events(p)) == n, f"run {n} should leave {n} link events", r)
    e = link_events(p)[-1]
    expect(e["result"] == "pass" and e["units"] == [UNIT] and e["source_bytes"] == 37 and e["in_scope_bytes"] == 111,
           f"the event holds the result: {e}", r)


def test_link_output_lands_in_the_uncommitted_machine_folder(base):
    p = link_project(base)
    r = p.run("link")
    out = link_output(r)
    expect(r.returncode == 0 and out.is_file() and (p.root / ".decomp") in out.parents, f"output at {out}", r)
    expect(str(out.relative_to(p.root).as_posix()) not in p.git("status", "--porcelain", "--untracked-files=all"),
           "git never sees the output", r)


def test_link_stops_on_the_environment_before_the_adapter_runs(base):
    p = link_project(base)
    r = p.run("link", env={"DECOMP_TARGET": str(p.root / "DECOMP.md")})
    expect(r.returncode == ENV_EXIT and "ENVIRONMENT" in r.stderr, "a wrong target exits 6", r)
    expect(not (p.root / ".decomp" / "link").exists() and not link_events(p), "nothing ran or was recorded", r)


def test_link_without_a_link_adapter_says_so(base):
    r = link_project(base, config={"link": ""}).run("link")
    expect(r.returncode not in (0, ENV_EXIT) and "no link adapter" in r.stderr, "the message names the gap", r)


def test_link_marked_unavailable_exits_with_its_own_code_and_reason(base):
    why = "the header checksum covers the whole file and the linker cannot reproduce it"
    p = link_project(base, config={"link_unavailable": why})
    r = p.run("link")
    expect(r.returncode == 7 and why in r.stderr, "the contract's reason, with exit 7", r)
    expect(not (p.root / ".decomp" / "link").exists() and not link_events(p), "nothing ran or was recorded", r)


# ---- link milestones ----

def milestone_project(base, sizes, statuses=("integrated", "integrated", "open"), config=None):
    """A link project whose three tickets have the given sizes (bytes, in ticket order)."""
    p = link_project(base, statuses=statuses, config=config)
    for tid, size in zip((TID, TID2, TID3), sizes):
        t = next((p.root / "tickets").glob(f"*/{tid}.md"))
        t.write_text(t.read_text().replace("size: 37", f"size: {size}"))
    p.git("commit", "-aq", "--allow-empty", "-m", "sizes")
    return p


def milestone_of(p):
    r = p.run("report")
    return report_line(r, "milestone:").strip()


def test_milestone_is_due_at_five_percent_of_in_scope_bytes(base):
    for d, (sizes, due) in each(base, [((29999, 285001, 285000), False), ((30000, 285000, 285000), True)]):
        got = milestone_of(milestone_project(d, sizes, statuses=("integrated", "open", "open")))
        expect(got.startswith("due") == due and "of 30000 B" in got, f"{sizes}: want due={due} of 30000 B, got {got}")


def test_milestone_floor_is_16_kb_on_a_small_project(base):
    for d, (size, due) in each(base, [(16383, False), (16384, True)]):
        got = milestone_of(milestone_project(d, (size, 37, 37), statuses=("integrated", "open", "open")))
        expect(got.startswith("due") == due and "of 16384 B" in got, f"{size}: want due={due} of 16384 B, got {got}")


def test_milestone_honours_a_percentage_override(base):
    for d, (statuses, due) in each(base, [(("integrated", "open", "open"), False), (("open", "integrated", "integrated"), True)]):
        got = milestone_of(milestone_project(d, (37, 37, 37), statuses, {"link_milestone": "50%"}))
        expect(got.startswith("due") == due and "of 56 B" in got, f"{statuses}: want due={due} of 56 B, got {got}")


def test_milestone_honours_a_byte_count_override(base):
    for d, (size, due) in each(base, [(37, True), (36, False)]):
        got = milestone_of(milestone_project(d, (size, 37, 37), statuses=("integrated", "open", "open"),
                                             config={"link_milestone": 37}))
        expect(got.startswith("due") == due and "of 37 B" in got, f"{size}: want due={due} of 37 B, got {got}")


def test_milestone_is_not_due_after_a_link_until_new_units_complete(base):
    p = milestone_project(base, (37, 37, 37), config={"link_milestone": 10})
    expect(milestone_of(p).startswith("due"), "the finished unit is due before any link")
    r = p.run("link")
    expect(r.returncode == 0, "the link should pass", r)
    expect(milestone_of(p).startswith("not due"), "a recorded link clears the milestone")
    t = p.root / "tickets" / "u0002" / f"{TID3}.md"
    t.write_text(t.read_text().replace("status: open", "status: integrated"))
    p.git("commit", "-aq", "-m", "complete u0002")
    expect(milestone_of(p).startswith("due"), "a newly completed unit makes it due again")


def test_milestone_is_never_due_when_the_link_is_unavailable(base):
    p = milestone_project(base, (37, 37, 37), config={"link_milestone": 10, "link_unavailable": "no linker can do it"})
    got = milestone_of(p)
    expect(got.startswith("not due") and "unavailable" in got, f"unavailable means never due, got {got}")


def test_verify_checks_the_environment_before_recording(base):
    p = Project(base, status="claimed")
    p.branch(f"w/{TID}", {SOURCE: CLEAN + "/* w */\n"})
    r = p.run("verify", TID, "--model", "m", env={"DECOMP_TARGET": str(p.root / "DECOMP.md")})
    expect(r.returncode == ENV_EXIT and not (p.root / "ledger").exists(), "verify should exit 6, recording nothing", r)


# ---------- lifecycle commands: audit, integrate, release, note, similar, lock ----------

def test_scenario_reaches_each_late_status_through_the_cli(base):
    for d, to in each(base, ["claimed", "bytes-match", "matched", "integrated"]):
        Project(d).advance(to)


def test_second_audit_pass_on_a_matched_ticket_is_refused_and_keeps_one_record(base):
    p = Project(base)
    p.advance("matched")
    r = p.run("audit", TID, "pass", "--auditor", "a1")
    expect(r.returncode != 0 and "audit-pass needs bytes-match" in r.stderr, "a second pass on a matched ticket is refused", r)
    expect(len(p.lines("matches.jsonl")) == 1, "one match record", r)
    expect(p.status() == "matched", "still matched", r)


def test_audit_pass_after_regress_and_reclaim_still_has_one_match_record(base):
    p = Project(base)
    p.advance("matched")
    p.write(SOURCE, MARK + "int f(void) { return 2; }\n")
    p.git("commit", "-aq", "-m", "break the match")
    r = p.run("revalidate")
    expect(r.returncode == 5 and "REGRESSED" in r.stdout, "the match regresses", r)
    expect(p.status() == "regressed", "regressed", r)
    r = p.run("claim", TID, "--by", "w1")
    expect(r.returncode == 0, "the regressed ticket is claimed again", r)
    r = p.run("verify", TID, "--model", "m")
    expect(r.returncode == 0, "verify reaches bytes-match again", r)
    r = p.run("audit", TID, "pass", "--auditor", "a1")
    expect(r.returncode == 0 and "matched" in r.stdout, "the second audit pass succeeds", r)
    expect(p.status() == "matched", "matched again", r)
    expect(len(p.lines("matches.jsonl")) == 1, "still one match record", r)


def test_audit_pass_leaves_bytes_match_when_the_match_record_cannot_be_written(base):
    p = Project(base)
    p.advance("bytes-match")
    (p.root / "ledger").mkdir(exist_ok=True)
    (p.root / "ledger" / "matches.jsonl").mkdir()  # a directory: neither read nor append can work
    r = p.run("audit", TID, "pass", "--auditor", "a1")
    expect(r.returncode != 0, "audit pass fails when the record cannot be written", r)
    (p.root / "ledger" / "matches.jsonl").rmdir()  # so `report` can read the ledger again
    expect(p.status() == "bytes-match", "the ticket stays bytes-match", r)


def test_audit_pass_is_refused_with_exit_2_when_the_branch_changed_since_verify(base):
    p = Project(base)
    p.advance("bytes-match")
    p.git("checkout", "-q", f"w/{TID}")
    p.write(SOURCE, CLEAN + "/* changed after verify */\n")
    p.git("add", SOURCE)
    p.git("commit", "-q", "-m", "late edit")
    p.git("checkout", "-q", "main")
    r = p.run("audit", TID, "pass", "--auditor", "a1")
    expect(r.returncode == 2 and "branch changed since verify" in r.stderr, "audit pass should exit 2", r)
    expect(p.status() == "bytes-match" and not p.lines("matches.jsonl"), "nothing should be recorded", r)


def test_audit_fail_appends_an_attempt_returns_to_claimed_and_notes(base):
    p = Project(base)
    p.advance("bytes-match")
    r = p.run("audit", TID, "fail", "--auditor", "a1", "--note", "uses a banned trick")
    expect(r.returncode == 0 and "back to claimed" in r.stdout, "audit fail should pass", r)
    ids = [a["id"] for a in p.lines("attempts.jsonl")]
    expect(ids == [f"{TID}-a001", f"{TID}-a002"], f"the next attempt id follows verify's, got {ids}", r)
    expect(p.status() == "claimed", "the ticket returns to claimed", r)
    notes = (p.root / f"tickets/{UNIT}/{TID}.md").read_text()
    expect("audit-fail: uses a banned trick" in notes, "a note is appended", r)
    r = p.run("verify", TID, "--model", "m")
    expect(f"{TID}-a003" in r.stdout, "the next verify numbers after the failed audit", r)


def test_audit_fail_whose_attempt_cannot_be_recorded_leaves_the_ticket_at_bytes_match(base):
    p = Project(base)
    p.advance("bytes-match")
    ticket = p.root / f"tickets/{UNIT}/{TID}.md"
    before = ticket.read_bytes()
    ledger = p.root / "ledger" / "attempts.jsonl"
    os.chmod(ledger, stat.S_IREAD)
    try:
        r = p.run("audit", TID, "fail", "--auditor", "a1")
    finally:
        os.chmod(ledger, stat.S_IREAD | stat.S_IWRITE)
    expect(r.returncode != 0, "an unwritable attempt record should fail the audit", r)
    expect(ticket.read_bytes() == before, "the ticket should be byte for byte as it was", r)
    expect(p.status() == "bytes-match", "the ticket stays at bytes-match", r)


def test_regressing_an_integrated_or_revalidated_ticket_leaves_its_claimant_fields_alone(base):
    for d, status in each(base, ["integrated", "revalidated"]):
        p = Project(d)
        p.advance("integrated")
        if status == "revalidated":
            r = p.run("revalidate")
            expect(r.returncode == 0 and p.status() == "revalidated", "the match revalidates", r)
        ticket = p.root / f"tickets/{UNIT}/{TID}.md"
        claimant = lambda: [l for l in ticket.read_text().splitlines() if l.startswith(("claimed_by", "claimed_at"))]
        before = claimant()
        expect(len(before) == 2 and p.claims() == {}, f"a {status} ticket names no claimant", p.claims())
        p.write(SOURCE, MARK + "int f(void) { return 2; }\n")
        p.git("commit", "-aq", "-m", "break the match")
        r = p.run("revalidate")
        expect(r.returncode == 5 and p.status() == "regressed", f"the {status} ticket regresses", r)
        expect(claimant() == before, f"regressing a {status} ticket leaves its claimant fields unchanged", r)
        expect(p.claims() == {}, f"the {status} ticket adds no claims line", p.claims())


def test_audit_is_refused_unless_the_ticket_is_bytes_match(base):
    p = Project(base)
    p.advance("claimed")
    r = p.run("audit", TID, "pass", "--auditor", "a1")
    expect(r.returncode == 1 and f"{TID} is claimed; audit-pass needs bytes-match" in r.stderr, "audit refuses", r)


def test_integrate_is_refused_when_the_branch_is_not_merged(base):
    p = Project(base)
    p.advance("matched")
    r = p.run("integrate", TID)
    expect(r.returncode == 1 and "is not merged into main" in r.stderr, "integrate refuses an unmerged branch", r)
    expect(p.status() == "matched" and p.lock_file(f"unit-{UNIT}").exists(), "ticket and lock are unchanged", r)
    expect(not events(p), "no event is recorded", r)


def test_integrate_releases_the_unit_lock_and_records_the_event(base):
    p = Project(base)
    p.advance("matched")
    expect(p.lock_file(f"unit-{UNIT}").exists(), "the claim holds the unit lock")
    p.git("merge", "-q", "--no-edit", f"w/{TID}")
    r = p.run("integrate", TID)
    expect(r.returncode == 0 and f"integrated {TID}" in r.stdout, "integrate passes once merged", r)
    expect(p.status() == "integrated", "the ticket is integrated", r)
    expect(not p.lock_file(f"unit-{UNIT}").exists(), "the unit lock is released", r)
    got = [(e["ticket"], e["event"]) for e in events(p)]
    expect(got == [(TID, "integrated")], f"one integrated event, got {got}", r)


def test_integrate_is_refused_unless_the_ticket_is_matched(base):
    p = Project(base)
    p.advance("bytes-match")
    r = p.run("integrate", TID)
    expect(r.returncode == 1 and f"{TID} is bytes-match; integrate needs matched" in r.stderr, "integrate refuses", r)


def test_release_moves_claimed_to_open_and_frees_the_lock(base):
    p = Project(base)
    p.advance("claimed")
    r = p.run("release", TID)
    expect(r.returncode == 0 and f"{TID} -> open" in r.stdout, "release to open", r)
    expect(p.status() == "open" and not p.lock_file(f"unit-{UNIT}").exists(), "open and unlocked", r)


def test_release_moves_claimed_to_blocked_reference_and_blocked_back_to_open(base):
    p = Project(base)
    p.advance("claimed")
    r = p.run("release", TID, "--to", "blocked-reference")
    expect(r.returncode == 0 and f"{TID} -> blocked-reference" in r.stdout, "release to blocked-reference", r)
    expect(p.status() == "blocked-reference" and not p.lock_file(f"unit-{UNIT}").exists(), "blocked and unlocked", r)
    r = p.run("release", TID)
    expect(r.returncode == 0 and f"{TID} -> open" in r.stdout and p.status() == "open", "blocked back to open", r)


def test_release_is_refused_from_any_other_status(base):
    for d, status in each(base, ["open", "bytes-match", "matched", "integrated", "regressed", "revalidated"]):
        p = Project(d, status=status)
        r = p.run("release", TID)
        expect(r.returncode == 1 and f"{TID} is {status}; release needs claimed" in r.stderr, f"{status}: release refuses", r)
        expect(p.status() == status, f"{status}: the ticket does not change", r)


def test_release_refuses_an_unknown_target(base):
    p = Project(base, status="claimed")
    r = p.run("release", TID, "--to", "matched")
    expect(r.returncode == 1 and "release --to open|blocked-reference" in r.stderr, "release names its targets", r)


def test_each_command_refuses_an_illegal_move_with_the_shared_message(base):
    cases = [("matched", ["claim", TID, "--by", "w2"], "claim needs open or regressed"),
             ("open", ["verify", TID, "--model", "m"], "bytes-match needs claimed"),
             ("claimed", ["audit", TID, "pass", "--auditor", "a1"], "audit-pass needs bytes-match"),
             ("claimed", ["audit", TID, "fail", "--auditor", "a1"], "audit-fail needs bytes-match"),
             ("bytes-match", ["integrate", TID], "integrate needs matched"),
             ("open", ["release", TID], "release needs claimed or blocked-reference"),
             ("open", ["release", TID, "--to", "blocked-reference"], "release needs claimed")]
    for d, (status, args, needs) in each(base, cases):
        p = Project(d, status=status)
        r = p.run(*args)
        expect(r.returncode == 1 and f"{TID} is {status}; {needs}" in r.stderr, f"{args[0]} refuses {status}", r)
        expect(p.status() == status, f"{args[0]}: the ticket does not change", r)


def test_every_move_that_leaves_the_claim_frees_the_unit_for_another_ticket(base):
    other = f"{UNIT}-00402000"
    broken = {SOURCE: MARK + "int f(void) { return 2; }\n"}
    for d, leave in each(base, ["release", "block", "integrate", "regress"]):
        p = Project(d)
        p.advance("matched" if leave in ("integrate", "regress") else "claimed")
        p.write(f"tickets/{UNIT}/{other}.md", ticket_text(other, "0x00402000", SOURCE, "open"))
        if leave == "release":
            r = p.run("release", TID)
        elif leave == "block":
            r = p.run("release", TID, "--to", "blocked-reference")
        elif leave == "integrate":
            p.git("merge", "-q", "--no-edit", f"w/{TID}")
            r = p.run("integrate", TID)
        else:
            for rel, text in broken.items():
                p.write(rel, text)
            p.git("commit", "-aq", "-m", "break the match")
            r = p.run("revalidate")
            expect(r.returncode == 5 and "REGRESSED" in r.stdout, "the match regresses", r)
        expect(leave == "regress" or r.returncode == 0, f"{leave} passes", r)
        r = p.run("claim", other, "--by", "w2")
        expect(r.returncode == 0 and f"claimed {other}" in r.stdout, f"after {leave} the unit is free", r)


def test_a_regressed_ticket_shows_no_claimant(base):
    p = Project(base)
    p.advance("matched")
    expect(p.claims() == {TID: "w1"}, "the matched ticket still names its claimant", p.claims())
    p.write(SOURCE, MARK + "int f(void) { return 2; }\n")
    p.git("commit", "-aq", "-m", "break the match")
    r = p.run("revalidate")
    expect(r.returncode == 5 and p.status() == "regressed", "the match regresses", r)
    expect(p.claims() == {}, "a regressed ticket names no claimant", p.claims())


def test_report_lists_each_claim_and_its_claimant(base):
    for to in ("open", "claimed", "bytes-match", "matched", "integrated"):
        (Path(base) / to).mkdir()
        p = Project(Path(base) / to)
        if to != "open":
            p.advance(to)
        want = {TID: "w1"} if to in ("claimed", "bytes-match", "matched") else {}
        expect(p.claims() == want, f"a {to} ticket's claimants", p.claims())


def test_note_appends_a_line_under_notes(base):
    p = Project(base)
    r = p.run("note", TID, "tried", "a", "loop")
    expect(r.returncode == 0, "note passes", r)
    text = (p.root / f"tickets/{UNIT}/{TID}.md").read_text()
    expect(text.rstrip().endswith("tried a loop") and "## Notes" in text, "the note lands under Notes", r)
    expect(p.status() == "open", "the status is unchanged", r)


def test_similar_ranks_matched_tickets_by_their_expected_bytes(base):
    other, third = "u0002-00402000", "u0003-00403000"
    files = {"expected/00401000.bin": "abcdefgh\n", "expected/00402000.bin": "abcdefgx\n",
             "expected/00403000.bin": "zzzzzzzz\n", "src/u0002.c": "x\n", "src/u0003.c": "x\n",
             f"tickets/u0002/{other}.md": ticket_text(other, "0x00402000", "src/u0002.c", "integrated"),
             f"tickets/u0003/{third}.md": ticket_text(third, "0x00403000", "src/u0003.c", "integrated"),
             "ledger/matches.jsonl": matches_ledger(other, third)}
    p = Project(base, files=files)
    r = p.run("similar", TID, "--n", "2")
    rows = r.stdout.splitlines()
    got = [l.split()[1] for l in rows]
    expect(r.returncode == 0 and got == [other, third], f"closest first, got {got}", r)
    expect(float(rows[0].split()[0]) > float(rows[1].split()[0]), "scores fall", r)


def test_similar_ignores_tickets_that_are_not_matched(base):
    other = "u0002-00402000"
    files = {"expected/00401000.bin": "abcdefgh\n", "expected/00402000.bin": "abcdefgh\n", "src/u0002.c": "x\n",
             f"tickets/u0002/{other}.md": ticket_text(other, "0x00402000", "src/u0002.c", "open"),
             "ledger/matches.jsonl": matches_ledger(other)}
    r = Project(base, files=files).run("similar", TID)
    expect(r.returncode == 0 and r.stdout.strip() == "", "an open ticket is never a model", r)


def test_lock_refuses_a_held_lock_with_exit_3_and_unlock_frees_it(base):
    p = Project(base)
    r = p.run("lock", "gen", "--by", "w1")
    expect(r.returncode == 0 and "locked gen" in r.stdout and p.lock_file("gen").exists(), "lock takes", r)
    r = p.run("lock", "gen", "--by", "w2")
    expect(r.returncode == 3 and "locked: gen: w1" in r.stderr, "a held lock exits 3 and names its holder", r)
    r = p.run("unlock", "gen")
    expect(r.returncode == 0 and "unlocked gen" in r.stdout and not p.lock_file("gen").exists(), "unlock frees it", r)
    r = p.run("lock", "gen", "--by", "w2")
    expect(r.returncode == 0, "the lock can be taken again", r)
    r = p.run("unlock", "never-held")
    expect(r.returncode == 0, "unlocking a free lock is not an error", r)


# ---------- template search ----------

# The fake compiler for `search` copies the candidate into the object with every header it includes
# beside itself, and fails when one is missing or the candidate holds SYNTAX_ERROR. The fake diff
# scores 2 bytes per WRONG in the object and writes a long report that holds no source.
SEARCH_BUILD_PY = """import os, re, sys
src, obj = sys.argv[1], sys.argv[2]
text = open(src).read()
out = [text]
for name in re.findall(r'#include "([^"]+)"', text):
    beside = os.path.join(os.path.dirname(src), name)
    if not os.path.exists(beside):
        sys.exit("cannot open include file: " + name)
    out.append(open(beside).read())
if "SYNTAX_ERROR" in text:
    sys.exit("error C2143: syntax error")
open(obj, "w").write(chr(10).join(out))
"""
SEARCH_DIFF_PY = """import json, sys
n = open(sys.argv[1]).read().count("WRONG")
open(sys.argv[2], "w").write("".join("%04d mov eax, %s%s" % (i, "x" * 300, chr(10)) for i in range(400)))
print(json.dumps({"match": n == 0, "differ_bytes": 2 * n}))
"""
SEARCH_CONFIG = {"build": PY + ' "{tools}/search_build.py" "{source}" "{obj}"',
                 "diff": PY + ' "{tools}/search_diff.py" "{obj}" "{report}"'}
SEARCH_FILES = {"tools/search_build.py": SEARCH_BUILD_PY, "tools/search_diff.py": SEARCH_DIFF_PY}
STUCK = MARK + "int f(void) { int WRONG_now; return 1; }\n"  # the unit as the writer left it
MATCHING = MARK + ("int f(void) { PERM_GENERAL(int WRONG_a;, int right_a;) "
                   "PERM_GENERAL(int WRONG_b;, int WRONG_c; int WRONG_d;, int right_b;) return 1; }\n")
NEVER = MARK + ("int f(void) { PERM_GENERAL(int WRONG_a; int WRONG_b;, int WRONG_c;) "
                "PERM_GENERAL(int WRONG_d;, int WRONG_e; int WRONG_f; int WRONG_g;) return 1; }\n")


def search_project(base, gate="register-allocation", **kw):
    """A project with the search fakes. A `check` with the category `gate` opens template search; None runs none."""
    kw["config"] = dict(SEARCH_CONFIG, **kw.get("config", {}))
    kw["files"] = dict(SEARCH_FILES, **kw.get("files", {}))
    kw.setdefault("source", STUCK)
    p = Project(base, **kw)
    if gate:
        p.run("check", TID, "--category", gate)
    return p


def search(p, template, *more):
    """Run `search` on a template kept outside the tree. Returns (process, parsed summary or None)."""
    path = p.base / "template.c"
    path.write_text(template, encoding="utf-8")
    r = p.run("search", TID, str(path), *more)
    try:
        return r, json.loads(r.stdout.splitlines()[0])
    except (ValueError, IndexError):
        return r, None


def test_search_returns_the_matching_combination_and_a_plain_winner(base):
    p = search_project(base)
    r, out = search(p, MATCHING)
    expect(r.returncode == 0 and out is not None, "search should print a summary", r)
    expect(out["end"] == "match" and out["best"] == {"code": "A1 B2", "differ_bytes": 0},
           "the summary should name the matching choices", r)
    winner = Path(out["winner"])
    expect(in_state_folder(p, winner), f"the winner is kept in the project's state folder: {winner}", r)
    expect(winner.read_text() == MARK + "int f(void) { int right_a; int right_b; return 1; }\n",
           f"the winner should be plain C: {winner.read_text()!r}", r)


def test_search_without_a_match_returns_the_closest_candidate_as_exhausted(base):
    r, out = search(search_project(base), NEVER)
    expect(r.returncode == 0 and out is not None, "search should print a summary", r)
    expect(out["end"] == "exhausted" and out["best"] == {"code": "A1 B0", "differ_bytes": 4},
           "the summary should name the candidate with the fewest differing bytes", r)
    expect({k: out["counts"][k] for k in ("space", "compiled", "build_fail", "guardrail")}
           == {"space": 4, "compiled": 4, "build_fail": 0, "guardrail": 0}, "every candidate is built", r)
    expect("winner" not in out, "a round without a match writes no winner", r)


def test_search_is_refused_when_the_contract_disallows_template_search(base):
    r, out = search(search_project(base, config={"template_search": False}), MATCHING)
    expect(r.returncode == 1 and out is None, "search should be refused", r)
    expect("does not allow template search" in r.stderr, "the refusal should give the reason", r)


def test_search_exits_6_when_the_doctor_checks_fail(base):
    r, out = search(search_project(base, installed=()), MATCHING)
    expect(r.returncode == ENV_EXIT and out is None and "ENVIRONMENT" in r.stderr, "search should exit 6", r)


def test_search_candidate_builds_with_a_header_beside_the_unit(base):
    p = search_project(base, files={"src/local.h": "/* beside the unit */\n"})
    r, out = search(p, '#include "local.h"\n' + MATCHING)
    expect(out is not None and out["end"] == "match" and out["counts"]["build_fail"] == 0,
           "the include beside the unit should resolve for each candidate", r)


def test_search_summary_stays_under_the_cap_and_holds_no_source(base):
    r, out = search(search_project(base), NEVER)
    expect(out is not None and len(r.stdout) <= 600 * 4, f"the summary is {len(r.stdout)} characters", r)
    expect(out["window"] and out["window"][0].startswith("0000 mov eax"), "the summary shows the report's first lines", r)
    expect("WRONG" not in r.stdout and "int f" not in r.stdout, "the summary holds no candidate source", r)


def long_effects(points=8, alternatives=12):
    """A template whose effects table has long rows: long labels, and each alternative changes the score."""
    rows = []
    for i in range(points):
        label = "@effect_of_choice_point_" + chr(97 + i) * 12
        alts = [f"int WRONG_{chr(97 + i)}{chr(97 + k)}; " * (k + 1) for k in range(alternatives)]  # k + 1 wrong lines each
        rows.append("PERM_GENERAL(" + ", ".join([label] + alts) + ")")
    return MARK + "int f(void) { int WRONG_now; " + " ".join(rows) + " return 1; }\n"


def test_search_summary_holds_the_whole_background_report_and_stays_under_the_cap(base):
    p = search_project(base)
    tune(p, workers=1, deadline_s=1, ceiling_s=30, background=1)
    try:
        r, out = search(p, long_effects(alternatives=11))  # long labels make the background report's best code long
        expect(out is not None and out.get("continues_s"), f"the search goes on in the background: {out}", r)
        expect(wait_for(lambda: background_tried(p) >= 2), "the background search builds candidates")
        tune(p, workers=4, deadline_s=8, ceiling_s=30)
        forget_latency(p)
        r, out = search(p, long_effects(alternatives=7))
        line = r.stdout.splitlines()[0]
        found = out.get("background") if out else None
        expect(found is not None and found["end"] == "stopped" and "best" in found, f"the call collected the background search: {out}", r)
        expect(len(line) <= 600 * 4, f"the printed line, background report included, is {len(line)} characters", r)
        expect(out.get("effects"), f"the rows the cap keeps are still there: {out}", r)
    finally:
        stop_background(p)


def test_search_reports_the_build_failure_when_no_candidate_builds(base):
    r, out = search(search_project(base), MATCHING.replace("return 1;", "SYNTAX_ERROR"))
    expect(out is not None and out["end"] == "abort-buildfail" and out["best"] is None, "no candidate is the best", r)
    expect(2 <= out["counts"]["build_fail"] <= 6 and "C2143" in out["failure"], "the summary carries the compiler's error", r)


BROKEN_A = MARK + ("int f(void) { PERM_GENERAL(int WRONG_a;, SYNTAX_ERROR a1;, SYNTAX_ERROR a2;, SYNTAX_ERROR a3;) "
                   "PERM_GENERAL(int WRONG_b0;, int WRONG_b1; int WRONG_b2;) return 1; }\n")


def test_search_summary_of_an_abort_buildfail_names_the_failure_and_the_choice_point(base):
    p = search_project(base)
    tune(p, workers=2, buildfail_frac=0.2)
    r, out = search(p, BROKEN_A)
    expect(out is not None and out["end"] == "abort-buildfail" and out["best"] is not None, f"a scored baseline: {out}", r)
    expect("C2143" in out.get("failure", ""), f"the summary carries the compiler's error: {out}", r)
    expect(out.get("window"), f"and still the window: {out}", r)
    rows = out.get("build_failed", [])
    expect(len(rows) == 1 and rows[0].startswith("A: ") and rows[0].endswith(" alternatives failed to build"),
           f"one row, for the choice point whose alternatives failed: {rows}", r)
    expect(len(rows[0].split()) == 8 and int(rows[0].split()[1]) <= int(rows[0].split()[3]) <= 3,
           f"it holds the failed and tried counts: {rows}", r)


def test_search_summary_holds_no_failure_or_build_failed_when_the_block_ends_another_way(base):
    p = search_project(base)
    tune(p, buildfail_frac=0.99)
    r, out = search(p, BROKEN_A)
    expect(out is not None and out["end"] != "abort-buildfail" and out["counts"]["build_fail"] > 0,
           f"some builds failed but the block did not abort: {out}", r)
    expect("failure" not in out and "build_failed" not in out, f"neither key is given: {out}", r)


def test_an_abort_buildfail_summary_with_long_rows_stays_under_the_cap_and_keeps_failure(base):
    tool = load_tool()
    template = tool.parse_template(wide(12))
    n = len(template.choices)
    results = [{"seed": 0, "code": "x", "result": "differ", "differ_bytes": 8, "object": "o"}]
    for i in range(n):
        vector = [1 if j == i else 0 for j in range(n)]
        results.append({"seed": template.seed(vector), "code": "x", "result": "build-fail", "differ_bytes": None, "object": None})
    best = {"seed": 0, "score": tool.Score("differ", 8, ""), "window": ["x" * 118] * 7, "failure": "C2143 " * 200}
    tool.SUMMARY_TOKENS = 200
    out = tool.summary(template, "abort-buildfail", best, {"space": 4096}, None, results)
    expect(len(json.dumps(out)) <= 200 * tool.TOKEN_CHARS, f"the summary is {len(json.dumps(out))} characters")
    expect(out.get("failure", "").endswith("C2143 "), f"failure is kept: {out}")


def test_search_detail_returns_one_candidates_source_and_score(base):
    p = search_project(base)
    search(p, NEVER)
    r = p.run("search", TID, "--detail", "A0 B1")
    head, _, source = r.stdout.partition("\n")
    expect(r.returncode == 0 and json.loads(head) == {"code": "A0 B1", "result": "differ", "differ_bytes": 10},
           "the detail should give the candidate's score", r)
    expect(source == MARK + "int f(void) { int WRONG_a; int WRONG_b; int WRONG_e; int WRONG_f; int WRONG_g; return 1; }\n",
           "the detail should give the candidate's source", r)
    r = p.run("search", TID, "--detail", "A0 B7")
    expect(r.returncode == 1 and "B7" in r.stderr, "a code outside the template is refused", r)


def test_search_refuses_a_macro_it_does_not_read(base):
    r, out = search(search_project(base), MATCHING + "PERM_RAND(a; b;)\n")
    expect(r.returncode == 1 and out is None and "PERM_RAND" in r.stderr and "line 3" in r.stderr,
           "the refusal should name the macro and its line", r)


ORDER_BUILD_PY = """import re, sys
text = open(sys.argv[1]).read()
open(LOG, "a").write(" ".join(re.findall(r"tag_\\w+", text)) + chr(10))
if "SYNTAX_ERROR" in text:
    sys.exit("error C2143: syntax error")
open(sys.argv[2], "w").write(text)
"""


def in_function(body):
    return MARK + "int f(void) {\n" + body + "\n}\n"


def refused(base, body, *words):
    r, out = search(search_project(sub(base, f"r{len(os.listdir(base))}")), in_function(body))
    expect(r.returncode == 1 and out is None, "the template should be refused", r)
    for w in words:
        expect(w in r.stderr, f"the refusal should name {w!r}", r)


def detail(p, body, code):
    """The source of one candidate of a template, as `search --detail` prints it."""
    search(p, in_function(body))
    r = p.run("search", TID, "--detail", code)
    expect(r.returncode == 0, "the detail should be given", r)
    return r.stdout.partition("\n")[2]


def test_search_perm_var_repeats_one_pick_at_every_reference(base):
    src = detail(search_project(base), "PERM_VAR(@t temp-type, int, short) x = 1; PERM_VAR(t) y;", "t1")
    expect("short x = 1; short y;" in src, f"the reference should repeat the pick: {src!r}")
    refused(base, "PERM_VAR(t) y;", "PERM_VAR(t)", "defines it")


PAIRED = ("PERM_VAR(@t loop-form, int WRONG_a;, int WRONG_b;, int right_c;)\n"
          "PERM_VAR(t, int WRONG_x;, int WRONG_y;, int right_z;)")


def test_search_paired_use_takes_the_alternative_at_its_definitions_index(base):
    p = search_project(base)
    r, out = search(p, in_function(PAIRED))
    expect(out is not None and out["counts"]["space"] == 3 and out["counts"]["compiled"] == 3,
           "a definition of 3 and one paired use of 3 give 3 candidates", r)
    expect(out["end"] == "match" and out["best"]["code"] == "t2", "the choice code names the definition only", r)
    for code, pair in (("t0", "int WRONG_a;\nint WRONG_x;"), ("t1", "int WRONG_b;\nint WRONG_y;"), ("t2", "int right_c;\nint right_z;")):
        r = p.run("search", TID, "--detail", code)
        expect(r.stdout.partition("\n")[2] == in_function(pair), f"{code} should hold the two alternatives of one index", r)
    src = detail(search_project(sub(base, "ref")), PAIRED + "\nPERM_VAR(t)", "t1")
    expect(src == in_function("int WRONG_b;\nint WRONG_y;\nint WRONG_b;"), f"PERM_VAR(t) still repeats the definition: {src!r}")


def test_search_paired_uses_add_nothing_to_the_12_choice_limit(base):
    twelve = "\n".join("PERM_VAR(@v%s, int WRONG_%d;, int right_%d;) PERM_VAR(v%s, int WRONG_p%d;, int right_p%d;)"
                       % (chr(97 + i), i, i, chr(97 + i), i, i) for i in range(12))
    r, out = search(search_project(base), in_function(twelve))
    expect(out is not None and out["counts"]["space"] == 2 ** 12,
           "twelve choice points, each with a paired use, are twelve choices", r)
    expect([word[:2] for word in out["best"]["code"].split()] == ["v%s" % chr(97 + i) for i in range(12)],
           "the code holds the definitions only", r)


def test_search_refuses_a_malformed_paired_use(base):
    define = "PERM_VAR(@t temp-type, int, short, long) x; "
    refused(base, define + "PERM_VAR(t, a, b)", "PERM_VAR(t, ...)", "2 alternatives", "holds 3")
    refused(base, "PERM_VAR(t, a, b) " + define, "PERM_VAR(t, ...)", "defines it")
    refused(base, define + "PERM_VAR(t, @u, a, b, c)", "paired use", "no label")
    refused(base, define + "PERM_VAR(t temp-type, a, b, c)", "paired use", "no kind")
    refused(base, define + "PERM_VAR(t, a, %0.6 b, c)", "paired use", "no likelihood")
    refused(base, define + "PERM_VAR(@t)", "PERM_VAR(t)", "PERM_VAR(t, a, b, ...)")


def test_search_paired_steering_alternative_makes_its_pick_steering(base):
    steered = in_function("PERM_VAR(@t, int WRONG_a;, int right_a;)\nPERM_VAR(t, int b;, /* steer: pin it */ int c;)")
    r, out = search(search_project(base), steered)
    expect(r.returncode == 1 and out is None and "fakematch" in r.stderr and "Nothing was built" in r.stderr,
           "a steering paired alternative is refused when fakematch is forbidden", r)
    r, out = search(search_project(sub(base, "a"), **ALLOWED), steered)
    expect(out is not None and out["end"] == "match" and out["best"]["code"] == "t1", "the steered pick matches", r)
    text = Path(out["winner"]).read_text()
    expect(text == in_function("int right_a;\nint c; /* fakematch: pin it */"),
           f"only the paired line should carry the comment: {text!r}", r)
    r, out = search(search_project(sub(base, "n"), **ALLOWED), in_function(
        "PERM_VAR(@t, int WRONG_a;, /* steer: first */ int right_a;)\nPERM_VAR(t, int b;, /* steer: second */ int c;)"))
    expect(out is not None and out["end"] == "match" and out["best"]["code"] == "t1", "the steered pick matches", r)
    text = Path(out["winner"]).read_text()
    expect(text == in_function("int right_a; /* fakematch: first */\nint c; /* fakematch: second */"),
           f"each steering line should carry its own comment: {text!r}", r)
    r, out = search(search_project(sub(base, "r"), **ALLOWED), in_function(
        "PERM_VAR(@t, int WRONG_a;, int right_a;, int fine_a;)\nPERM_VAR(t, int b;, /* steer: pin it */ int c;, int d;)"))
    expect(out is not None and out["end"] == "match" and out["best"]["code"] == "t2",
           "the natural index should win over the one a paired alternative steers", r)
    expect("fakematch" not in Path(out["winner"]).read_text(), "the natural winner holds no steering comment", r)


def test_search_perm_lineswap_tries_every_order_of_its_lines(base):
    p = search_project(base)
    r, out = search(p, in_function("  PERM_LINESWAP(\n  a;\n  b;\n  c;\n  )"))
    expect(out is not None and out["counts"]["space"] == 6, "three lines give six orders", r)
    r = p.run("search", TID, "--detail", "A0")
    expect(r.stdout.partition("\n")[2] == in_function("  \n  a;\n  b;\n  c;\n  "), "the first order is as written", r)
    r = p.run("search", TID, "--detail", "A5")
    expect("  c;\n  b;\n  a;\n" in r.stdout, "the last order reverses the lines", r)


def test_search_perm_once_offers_nothing_or_one_alternative(base):
    p = search_project(base)
    expect(detail(p, "PERM_ONCE(a_stmt;, b_stmt;)", "A0") == in_function(""), "the baseline holds nothing")
    expect("b_stmt;" in detail(p, "PERM_ONCE(a_stmt;, b_stmt;)", "A2"), "the last alternative can be picked")


def test_search_perm_int_counts_through_its_range_and_ignore_passes_through(base):
    p = search_project(base)
    src = detail(p, "PERM_IGNORE(keep_me;) n = PERM_INT(3, 5);", "A2")
    expect("keep_me; n = 5;" in src, f"PERM_INT(3, 5) offers 3 to 5: {src!r}")
    r, out = search(p, in_function("PERM_IGNORE(keep_me;) n = PERM_INT(3, 5);"))
    expect(out is not None and out["counts"]["space"] == 3, "PERM_IGNORE adds no choice point", r)


def test_search_leaves_calling_convention_keywords_alone(base):
    src = detail(search_project(base), "PERM_GENERAL(int __stdcall g(void);, int __fastcall g(void);) __cdecl __thiscall", "A1")
    expect(src == in_function("int __fastcall g(void); __cdecl __thiscall"), f"the keywords should come through: {src!r}")


def test_search_refuses_a_template_with_more_than_12_choice_points(base):
    refused(base, "\n".join("PERM_GENERAL(a, b)" for _ in range(13)), "13 choice points", "limit is 12")
    twelve = "\n".join("PERM_GENERAL(int right_%d;, int WRONG_%d;)" % (i, i) for i in range(12))
    r, out = search(search_project(sub(base, "b")), in_function(twelve))
    expect(out is not None and out["end"] == "match", "twelve choice points are allowed", r)


def test_search_refuses_a_line_swap_over_5_lines(base):
    refused(base, "PERM_LINESWAP(\na;\nb;\nc;\nd;\ne;\nf;\n)", "PERM_LINESWAP", "6 lines", "limit is 5")
    r, out = search(search_project(base), in_function("PERM_LINESWAP(\nint right_a;\nb;\nc;\nd;\ne;\n)"))
    expect(out is not None and out["end"] == "match" and out["counts"]["space"] == 120, "five lines are allowed", r)


def test_search_refuses_a_malformed_choice_point(base):
    refused(base, "PERM_GENERAL(@r mood, a, b)", "mood", "decl-order")
    refused(base, "PERM_GENERAL(@r decl-order, a, b) PERM_GENERAL(@r decl-order, a, b)", "'r' is used twice")
    refused(base, "PERM_GENERAL(a, %0 b)", "likelihood")


def test_search_names_choice_codes_by_label(base):
    r, out = search(search_project(base), in_function(
        "PERM_GENERAL(@regs decl-order, int WRONG_a;, int right_a;) "
        "PERM_GENERAL(@shape expression-shape, int WRONG_b;, int right_b;)"))
    expect(out is not None and out["best"] == {"code": "regs1 shape1", "differ_bytes": 0},
           "the summary should name each choice by its label", r)


def test_search_compiles_higher_likelihood_combinations_first(base):
    log = Path(base) / "order.log"
    p = search_project(base, files={"tools/search_build.py": ORDER_BUILD_PY.replace("LOG", repr(str(log)))})
    tune(p, workers=1)  # one worker builds in the order the candidates come
    r, out = search(p, in_function(
        "PERM_GENERAL(%0.2 tag_a0 WRONG_1, %0.5 tag_a1 WRONG_2, %0.3 tag_a2 WRONG_3) "
        "PERM_GENERAL(%0.9 tag_b0 WRONG_4, %0.1 tag_b1 WRONG_5)"))
    expect(out is not None and out["counts"]["compiled"] == 6, "the whole space is built", r)
    built = log.read_text().splitlines()[-6:]  # after the start-up builds that check the compiler repeats itself
    expect(built[0] == "tag_a0 tag_b0", f"the baseline builds first: {built}", r)
    expect(built[1:4] == ["tag_a1 tag_b0", "tag_a2 tag_b0", "tag_a0 tag_b1"],
           f"the one-change candidates should build next, most likely first: {built}", r)
    expect(built[4:] == ["tag_a1 tag_b1", "tag_a2 tag_b1"], f"the rest should build most likely first: {built}", r)


def test_search_leaves_the_unit_the_ledger_and_frozen_files_unchanged(base):
    p = search_project(base)
    for template in (MATCHING, NEVER):
        r, out = search(p, template)
        expect(out is not None, "search should run", r)
    expect((p.root / SOURCE).read_text() == STUCK, "the unit's source is as the writer left it")
    expect(not (p.root / "ledger").exists(), "search records nothing in the ledger")
    expect(p.git("status", "--porcelain") == "" and p.git("diff", "--name-only", "decomp-setup") == "",
           "nothing tracked or frozen changed, and nothing new sits in the tree")


# A fake diff that also reports `first_differ`: the offset of the first WRONG in the object.
SEARCH_FIRST_DIFF_PY = """import json, sys
text = open(sys.argv[1]).read()
n = text.count("WRONG")
open(sys.argv[2], "w").write("".join("%04d mov eax, %s" % (i, chr(10)) for i in range(400)))
out = dict(match=n == 0, differ_bytes=2 * n)
if n:
    out["first_differ"] = text.index("WRONG")
print(json.dumps(out))
"""
FIRST_CONFIG = {"diff": PY + ' "{tools}/search_diff.py" "{obj}" "{report}"'}
FIRST_FILES = {"tools/search_diff.py": SEARCH_FIRST_DIFF_PY}
SAME_BYTES = MARK + "int f(void) { PERM_GENERAL(int WRONG_a; int ok_b;, int ok_b; int WRONG_a;) return 1; }\n"


def test_search_breaks_a_tie_by_the_later_first_difference(base):
    r, out = search(search_project(base, files=FIRST_FILES), SAME_BYTES)
    expect(out is not None and out["best"] == {"code": "A1", "differ_bytes": 2},
           "of equal differ_bytes the later first difference should rank higher", r)


def test_search_window_is_centred_on_the_first_difference_with_three_lines_of_context(base):
    r, out = search(search_project(base, files=FIRST_FILES), SAME_BYTES)
    first = int(out["window"][3].split()[0])
    expect(len(out["window"]) == 7 and first > 3, "the window should hold 3 lines each side", r)
    expect([int(w.split()[0]) for w in out["window"]] == list(range(first - 3, first + 4)),
           f"the window should be consecutive report lines: {out['window']}", r)
    expect(first > 20, "the centre is the offset of the first difference, not the report's start", r)


# A fake diff whose report is the "lines" of its third argument, a JSON object, and whose first_differ is its "first" (if any).
SEARCH_AT_DIFF_PY = """import json, sys
n = open(sys.argv[1]).read().count("WRONG")
spec = json.load(open(sys.argv[3]))
open(sys.argv[2], "w").write("".join(line + chr(10) for line in spec["lines"]))
out = dict(match=n == 0, differ_bytes=2 * n)
if "first" in spec:
    out["first_differ"] = spec["first"]
print(json.dumps(out))
"""


def window_of(base, lines, first=None):
    """The summary's window for a report of these lines and a first_differ (none when first is None)."""
    spec = {"lines": lines} if first is None else {"lines": lines, "first": first}
    p = search_project(base, files={"tools/search_diff.py": SEARCH_AT_DIFF_PY, "tools/report.json": json.dumps(spec)},
                       config={"diff": PY + ' "{tools}/search_diff.py" "{obj}" "{report}" "{tools}/report.json"'})
    r, out = search(p, NEVER)
    expect(out is not None, "search should run", r)
    return r, out["window"]


STEPS = [0, 3, 4, 7, 12, 14, 19, 21, 26, 30, 33, 38, 44, 47, 52, 55, 60, 64]  # uneven instruction offsets
UNEVEN = [f"  +0x{o:x}: mov rdx,qword ptr [rcx+58h]" for o in STEPS]


def test_search_window_is_centred_on_the_instruction_holding_the_first_differing_byte(base):
    r, window = window_of(base, ["header: f", *UNEVEN], 0x2e)  # the instruction at +0x2c, 2 bytes in
    expect(len(window) == 7 and window[3] == "  +0x2c: mov rdx,qword ptr [rcx+58h]", f"the 4th line is the instruction's: {window}", r)


def test_search_window_ignores_a_jump_target_that_equals_first_differ(base):
    lines = [UNEVEN[0], "  +0x3: je 000000000000002e", *UNEVEN[2:]]
    r, window = window_of(base, lines, 0x2e)
    expect(window[3] == "  +0x2c: mov rdx,qword ptr [rcx+58h]", f"the 4th line is the instruction's: {window}", r)


def test_search_window_is_not_centred_on_a_header_count(base):
    lines = ["differ_bytes 29", *[f"{o:04d} mov eax, 1" for o in range(0, 40, 4)]]
    r, window = window_of(base, lines, 29)
    expect(window[3] == "0028 mov eax, 1", f"the 4th line is the instruction at 28: {window}", r)


def test_search_window_is_centred_on_the_first_of_two_lines_of_one_offset(base):
    lines = [f"  +0x{o:x}: nop" for o in range(0, 10)] + ["- +0x14: mov eax, 1", "+ +0x14: mov ecx, 1"] + \
           [f"  +0x{o:x}: nop" for o in range(0x16, 0x20)]
    r, window = window_of(base, lines, 0x15)
    expect(window[3] == "- +0x14: mov eax, 1" and window[4] == "+ +0x14: mov ecx, 1", f"the 4th line is the first of the two: {window}", r)


def test_search_window_is_centred_on_the_last_line_when_first_differ_is_past_it(base):
    r, window = window_of(base, UNEVEN, 500)
    expect(window == UNEVEN[-4:], f"the window is centred on the last instruction line: {window}", r)


def test_search_window_is_the_first_lines_when_every_offset_is_above_first_differ(base):
    lines = [f"  +0x{o:x}: nop" for o in range(0x10, 0x30)]
    r, window = window_of(base, lines, 4)
    expect(window == lines[:7], f"the report's first lines: {window}", r)


def test_search_window_is_the_first_lines_when_the_report_has_no_offsets(base):
    lines = [f"mov eax, {n}" for n in range(20)]
    r, window = window_of(base, lines, 4)
    expect(window == lines[:7], f"the report's first lines: {window}", r)


def test_search_without_first_differ_keeps_the_first_lines_and_the_old_order(base):
    r, out = search(search_project(base), SAME_BYTES)
    expect(out is not None and out["best"] == {"code": "A0", "differ_bytes": 2},
           "with no first_differ the first of equal candidates stays the best", r)
    expect(out["window"][0].startswith("0000 mov eax"), "the window is the report's first lines", r)


# A fake diff whose report is the lines given as its third argument, a JSON list.
SEARCH_REPORT_DIFF_PY = """import json, sys
n = open(sys.argv[1]).read().count("WRONG")
open(sys.argv[2], "w").write("".join(line + chr(10) for line in json.load(open(sys.argv[3]))))
print(json.dumps({"match": n == 0, "differ_bytes": 2 * n}))
"""
EMPTY_REPORT = "holds no instruction diff"  # what the summary says of a report with nothing but its header


def report_project(base, lines):
    """A search project whose diff report holds exactly these lines."""
    return search_project(base, files={"tools/search_diff.py": SEARCH_REPORT_DIFF_PY, "tools/report.json": json.dumps(lines)},
                          config={"diff": PY + ' "{tools}/search_diff.py" "{obj}" "{report}" "{tools}/report.json"'})


def test_search_window_marks_a_cut_line_and_leaves_a_shorter_one_alone(base):
    exact, long = "0000 " + "a" * 115, "0004 " + "b" * 116
    r, out = search(report_project(base, ["0008 short", exact, long]), NEVER)
    expect(out is not None and out["window"][:2] == ["0008 short", exact],
           "a line no longer than the width is unchanged", r)
    expect(out["window"][2] == long[:116] + " ...", f"a longer line is cut inside the width and ends in the mark: {out['window']}", r)
    expect(all(len(w) <= 120 for w in out["window"]), "no window line is longer than the width", r)
    expect(EMPTY_REPORT not in r.stdout, "a report of 2 or more lines is not called empty", r)
    expect(len(r.stdout) <= 600 * 4, f"the summary is {len(r.stdout)} characters", r)


def test_search_summary_names_a_report_with_no_instruction_diff(base):
    r, out = search(report_project(base, ["f: expected 0x180001000 size 64, built size 71, " + "9" * 5000]), NEVER)
    said = [n for n in (out or {}).get("notice", []) if EMPTY_REPORT in n]
    expect(len(said) == 1 and "diff adapter" in said[0] and "\n" not in said[0],
           "the summary should say in one line that the report holds no instruction diff, and name the diff adapter", r)
    expect(len(out["window"]) == 1 and out["window"][0].endswith(" ...") and len(out["window"][0]) == 120,
           f"the one line is cut with its mark: {out['window']}", r)
    expect(len(r.stdout) <= 600 * 4, f"the summary is {len(r.stdout)} characters", r)


def test_search_summary_of_a_two_line_report_names_no_empty_report(base):
    r, out = search(report_project(base, ["f: expected size 64, built size 71", "0000 mov eax, 1"]), NEVER)
    expect(out is not None and len(out["window"]) == 2 and EMPTY_REPORT not in r.stdout,
           "a report of 2 lines is shown without the empty-report line", r)


# A steering alternative leads with /* steer: <why> */. The fake diff only counts WRONG, so these templates
# match whenever no WRONG is left: A1 steers, A2 is natural, and B1 steers where B0 is natural.
STEERED = MARK + ("int f(void) { PERM_GENERAL(int WRONG_a;, /* steer: keep a, in a register */ int right_a;) "
                  "PERM_GENERAL(int right_b;, /* steer: not needed */ int right_c;) return 1; }\n")
STEER_AND_NATURAL = MARK + ("int f(void) { PERM_GENERAL(int WRONG_a;, /* steer: pin it */ int right_a;, int fine_a;) "
                            "return 1; }\n")
ALLOWED = {"config": {"fakematch": "allowed"}}


def test_search_refuses_a_steering_alternative_when_fakematch_is_forbidden(base):
    r, out = search(search_project(base), STEERED)
    expect(r.returncode == 1 and out is None and "fakematch" in r.stderr and "steer" in r.stderr,
           "the refusal should name the rule", r)
    expect("Nothing was built" in r.stderr, "nothing should be built", r)
    r, out = search(search_project(sub(base, "n")), MATCHING)
    expect(out is not None and out["end"] == "match", "natural alternatives are still searched", r)


def test_search_prefers_a_natural_match_over_a_steering_one(base):
    r, out = search(search_project(base, **ALLOWED), STEER_AND_NATURAL)
    expect(out is not None and out["end"] == "match" and out["best"]["code"] == "A2", "the natural match should win", r)
    text = Path(out["winner"]).read_text()
    expect(text == MARK + "int f(void) { int fine_a; return 1; }\n" and "fakematch" not in text,
           f"the winner should hold no steering: {text!r}", r)


def test_search_drops_a_steer_choice_the_match_does_not_need(base):
    r, out = search(search_project(base, **ALLOWED), STEERED)
    expect(out is not None and out["end"] == "match" and out["best"]["code"] == "A1 B0",
           "the match without the unneeded steer choice should win", r)
    text = Path(out["winner"]).read_text()
    expect(text == MARK + "int f(void) { int right_a; /* fakematch: keep a, in a register */ int right_b; return 1; }\n",
           f"the winner should carry the tag's reason on its steering line only: {text!r}", r)


def test_search_reads_a_steering_tag_beside_a_label_and_a_likelihood(base):
    r, out = search(search_project(base, **ALLOWED), in_function(
        "PERM_GENERAL(@r decl-order, int WRONG_a;, %0.6 /* steer: pin it */ int right_a;, /* steer: other */ %0.2 int right_b;)"))
    expect(out is not None and out["end"] == "match" and out["best"]["code"] == "r1",
           "the likelier steering match should win, the tag and the likelihood in either order", r)
    text = Path(out["winner"]).read_text()
    expect(text == in_function("int right_a; /* fakematch: pin it */"), f"the winner should carry the reason: {text!r}", r)


# A fake compiler that takes longer over a source holding a SLOW_ tag, so that candidate's result comes in last.
STEER_SLOW_BUILD_PY = SEARCH_BUILD_PY.replace('open(obj, "w")', '''if "SLOW_" in text:
    import time
    time.sleep(1)
open(obj, "w")''')


def test_search_picks_the_likelier_steering_match_whichever_build_ends_first(base):
    p = search_project(base, files={"tools/search_build.py": STEER_SLOW_BUILD_PY}, **ALLOWED)
    tune(p, workers=3)  # the three candidates build at once, the likelier match the slowest
    r, out = search(p, in_function(
        "PERM_GENERAL(@r decl-order, int WRONG_a;, %0.6 /* steer: likely */ int SLOW_a;, %0.2 /* steer: other */ int right_b;)"))
    expect(out is not None and out["end"] == "match" and out["best"]["code"] == "r1",
           "the likelier steering match should win, though its build ended last", r)


# A fake compiler that logs each compile's WRONG_ tags in order, and ignores every IGNORED_ tag.
SWEEP_BUILD_PY = SEARCH_BUILD_PY.replace('open(obj, "w")', '''log = os.path.join(os.path.dirname(os.path.abspath(__file__)), "order.log")
open(log, "a").write(" ".join(re.findall(r"WRONG_([a-z0-9]+)", text)) + chr(10))
text = re.sub(r"IGNORED_[a-z0-9]+", "", text)
out[0] = text
open(obj, "w")''')


def sweep_project(base):
    return search_project(base, files={"tools/search_build.py": SWEEP_BUILD_PY})


def test_search_compiles_the_baseline_and_each_one_change_candidate_first(base):
    p = sweep_project(base)
    tune(p, workers=1)  # one worker builds in the order the candidates come
    template = MARK + ("int f(void) { PERM_GENERAL(int WRONG_a0;, int WRONG_a1;) "
                       "PERM_GENERAL(int WRONG_b0;, int WRONG_b1;) "
                       "PERM_GENERAL(int WRONG_c0;, int WRONG_c1;, int WRONG_c2;) return 1; }\n")
    log = p.root / "tools" / "order.log"
    before = len(log.read_text().splitlines())  # the check that opened the gate built the unit
    r, out = search(p, template)
    order = log.read_text().splitlines()[before:]
    expect(order[:2] == ["a0 b0 c0"] * 2, f"the baseline is first built twice, to see whether objects repeat: {order}", r)
    order = order[2:]  # those two builds are not candidate builds
    expect(out is not None and out["counts"]["compiled"] == 12 and len(order) == 12 and len(set(order)) == 12,
           f"every candidate is built once: {order}", r)
    expect(order[:5] == ["a0 b0 c0", "a1 b0 c0", "a0 b1 c0", "a0 b0 c1", "a0 b0 c2"],
           f"the baseline and the one-change candidates come first: {order}", r)


def test_search_freezes_a_choice_the_compiler_ignores(base):
    p = sweep_project(base)
    template = MARK + ("int f(void) { PERM_GENERAL(int WRONG_a;, int WRONG_b; int WRONG_b2;) "
                       "PERM_GENERAL(int IGNORED_x;, int IGNORED_y;, int IGNORED_z;) return 1; }\n")
    r, out = search(p, template)
    expect(out is not None and out["inert"] == ["B: 2 of 2 objects"], f"the ignored choice should be inert: {out}", r)
    expect(out["end"] == "exhausted" and out["counts"]["compiled"] == 6,
           f"after the sweep of 4 the inert choice is only tried again, twice, against the one new object: {out}", r)
    expect(out["effects"] == [{"A": {"A1": 2}}], f"the effect table lists only choices that change the score: {out['effects']}", r)
    expect("stop" not in out, "a search with a live choice carries no stop advice", r)


def test_search_advises_stopping_when_every_choice_is_inert(base):
    template = MARK + "int f(void) { int WRONG_k; PERM_GENERAL(int IGNORED_x;, int IGNORED_y;) return 1; }\n"
    r, out = search(sweep_project(base), template)
    expect(out is not None and out["inert"] == ["A: 1 of 1 objects"] and out["effects"] == [], f"every choice is inert: {out}", r)
    expect(out["end"] == "exhausted" and out["counts"]["compiled"] == 2 and "stop searching" in out["stop"],
           "the summary should carry stop advice", r)


# A fake compiler that logs each compile's tag_ words in order. Its object holds a word with _h in it (the
# helper's) only when the source holds tag_b1 (the body that calls the helper), and never a word with _u in it.
REACH_BUILD_PY = """import re, sys
text = open(sys.argv[1]).read()
open(LOG, "a").write(" ".join(re.findall(r"tag_\\w+", text)) + chr(10))
text = re.sub(r"\\w+_u\\w*", "", text)
if "tag_b1" not in text:
    text = re.sub(r"\\w+_h\\w*", "", text)
open(sys.argv[2], "w").write(text)
"""
REACHED = ("PERM_GENERAL(@body, int tag_b0; int WRONG_b;, int tag_b1;{left}) "
           "PERM_GENERAL(@hloop loop-form, int tag_h0; int WRONG_h;, int tag_h1;{left})")
UNREAD = in_function("PERM_GENERAL(" + ", ".join(f"int tag_a{i}; int WRONG_a{i};" for i in range(3)) + ") "
                     + " ".join("PERM_GENERAL(" + ", ".join(f"int tag_u{c}{i};" for i in range(3)) + ")" for c in "pq"))


def reach_search(base, template, **constants):
    """sampled_search with the compiler above. Returns (process, summary, the candidates built, in order)."""
    build = REACH_BUILD_PY.replace("LOG", repr(str(Path(base) / "order.log")))
    return sampled_search(base, template, files={"tools/search_build.py": build}, **constants)


def test_search_tries_a_frozen_choice_again_once_a_candidate_reaches_its_code_and_finds_the_match(base):
    r, out, order = reach_search(base, in_function(REACHED.format(left="")))
    expect(out["end"] == "match" and out["best"] == {"code": "body1 hloop1", "differ_bytes": 0},
           f"the candidate the freeze at the baseline would hide is the match: {out}", r)
    expect(out["counts"]["compiled"] == 4 and order[3] == "tag_b1 tag_h1", f"it is the fourth candidate built: {order}", r)
    expect(out["inert"] == [], f"the retry changed the object, so the choice point is unfrozen: {out['inert']}", r)


def test_search_with_a_frozen_choice_unfrozen_by_its_retry_and_no_match_ends_exhausted_with_the_space_built(base):
    r, out, order = reach_search(base, in_function(REACHED.format(left=" int WRONG_left;")))
    expect(out["end"] == "exhausted" and out["counts"]["compiled"] == 4 and sorted(order) == sorted(set(order)),
           f"all 4 candidates are built: {out}", r)
    expect(out["inert"] == [] and "stop" not in out, f"no choice point stays frozen: {out}", r)


def test_search_tries_each_frozen_choice_once_per_alternative_against_each_new_object_and_no_further(base):
    r, out, order = reach_search(base, UNREAD)
    c = out["counts"]
    expect(out["end"] == "exhausted" and c["space"] == 27 and c["compiled"] == 15,
           f"7 in the sweep, then 4 retries for each of the 2 new objects: {out}", r)
    both = [line for line in order if "tag_up0" not in line and "tag_uq0" not in line]
    expect(not both, f"no candidate varies both frozen choice points: {both}", r)
    expect(out["inert"] == ["B: 3 of 3 objects", "C: 3 of 3 objects"] and c["unique_objects"] == 3,
           f"each freeze held against every object: {out['inert']}", r)
    retries = [line.split()[0] for line in order[7:]]
    expect(retries == ["tag_a1"] * 4 + ["tag_a2"] * 4, f"the retries come in the order the objects appeared: {order[7:]}", r)


def test_search_with_retries_owed_at_its_budget_ends_deadline_and_inert_says_what_was_not_tried(base):
    r, out, order = reach_search(base, UNREAD, budget=9)
    c = out["counts"]
    expect(out["end"] == "deadline" and c["compiled"] == 9, f"the budget ends the block with 6 retries owed: {out}", r)
    held = [int(entry.split(": ")[1].split()[0]) for entry in out["inert"]]
    expect(len(held) == 2 and min(held) < c["unique_objects"] == 3 and all(e.endswith(" of 3 objects") for e in out["inert"]),
           f"an entry holds fewer objects than the block found: {out['inert']}", r)
    expect("stop" not in out, f"no stop advice: {out}", r)


def test_search_samples_an_unfrozen_choice_with_a_budget_too_small_for_the_space(base):
    template = in_function(
        "PERM_GENERAL(@body, int tag_b0; int WRONG_b;, int tag_b1; int WRONG_c;) "
        "PERM_GENERAL(@hloop loop-form, " + ", ".join(f"int tag_h{i}; int WRONG_h{i};" for i in range(3)) + ") "
        + " ".join("PERM_GENERAL(" + ", ".join(f"int tag_{c}{i}; int WRONG_{c}{i};" for i in range(3)) + ")" for c in "wxyz"))
    r, out, order = reach_search(base, template, budget=40)
    c = out["counts"]
    expect(out["end"] == "deadline" and c["space"] == 486 and c["compiled"] == 40 and c["sampled"] > 0,
           f"the space is sampled up to the budget: {out}", r)
    expect(sorted(line.count("0") for line in order[:12]) == [5] * 11 + [6]
           and order[12] == "tag_b1 tag_h1 tag_w0 tag_x0 tag_y0 tag_z0",
           f"after the sweep of 12 comes the retry against the first new object: {order[:13]}", r)
    later = [line for line in order[13:] if "tag_h0" not in line]
    expect(later and out["inert"] == [], f"the unfrozen choice point is varied by later candidates: {order[13:]}", r)
    expect(len(set(order)) == 40, f"no candidate is built twice: {order}", r)


def test_search_effect_table_lists_at_most_eight_choices_and_names_the_next_two(base):
    others = " ".join(f"PERM_GENERAL(int ok_{i};, int WRONG_{i};)" for i in range(8))
    template = MARK + ("int f(void) { PERM_GENERAL(int WRONG_a;, int right_a;) "
                       "PERM_GENERAL(int WRONG_b;, int right_b;) " + others + " return 1; }\n")
    r, out = search(search_project(base), template)
    expect(out is not None and out["end"] == "match", "the pair of changes matches", r)
    expect(len(out["effects"]) == 8 and out["inert"] == [], f"the table is cut to 8 choices: {out['effects']}", r)
    expect(len(out["next"]) == 2 and all(": " in line and line.endswith(" bytes") for line in out["next"]),
           f"two runners-up are named: {out['next']}", r)
    expect(len(r.stdout) <= 600 * 4, f"the summary is {len(r.stdout)} characters", r)


# A counting fake compiler: it logs every build to a file, and with STAMP it writes a changing timestamp
# into each object. The matching fake diff reports the function's bytes (the object without comments,
# white space, or the stamp) as `function_sha256`.
COUNT_BUILD_PY = """import sys, time
src, obj, log = sys.argv[1], sys.argv[2], sys.argv[3]
text = open(src).read()
open(log, "a").write("build" + chr(10))
open(obj, "w").write(text + (chr(10) + "STAMP " + str(time.time_ns()) if "STAMP" in sys.argv[4:] else ""))
"""
COUNT_DIFF_PY = """import hashlib, json, re, sys
body = re.sub(r"/[*].*?[*]/|STAMP .*", "", open(sys.argv[1]).read(), flags=re.S)
body = "".join(body.split())
n = body.count("WRONG")
open(sys.argv[2], "w").write("report" + chr(10))
out = {"match": n == 0, "differ_bytes": 2 * n, "function_sha256": hashlib.sha256(body.encode()).hexdigest()}
if "NOSHA" in sys.argv[3:]:
    del out["function_sha256"]
print(json.dumps(out))
"""
TWINS = MARK + "int f(void) { PERM_GENERAL(int WRONG_a;, int WRONG_a;) PERM_GENERAL(int WRONG_b;, int WRONG_c;) return 1; }\n"
COMMENTED = MARK + "int f(void) { PERM_GENERAL(int WRONG_a;, int WRONG_a; /* the same bytes */) return 1; }\n"


def counting_project(base, stamp=False, sha=True):
    log = Path(base) / "builds.log"
    build = PY + f' "{{tools}}/count_build.py" "{{source}}" "{{obj}}" "{log.as_posix()}"' + (" STAMP" if stamp else "")
    p = search_project(base, config={"build": build, "diff": PY + ' "{tools}/count_diff.py" "{obj}" "{report}"' + ("" if sha else " NOSHA")},
                       files={"tools/count_build.py": COUNT_BUILD_PY, "tools/count_diff.py": COUNT_DIFF_PY})
    return p, lambda: len(log.read_text().splitlines()) if log.exists() else 0


def test_search_compiles_alternatives_with_identical_source_once(base):
    p, builds = counting_project(base)
    r, out = search(p, TWINS)
    expect(out is not None and out["counts"]["space"] == 4, "the template has four candidates", r)
    expect(out["counts"]["compiled"] == 2 and out["counts"]["src_dedupe_hits"] == 2,
           f"the twin is seen at the baseline and again in the retry of its inert choice, and never built: {out['counts']}", r)
    expect(out["counts"]["unique_objects"] == 2 and out["counts"]["hashing"] == "object", "two distinct objects", r)


def test_search_serves_a_second_round_with_the_same_template_from_the_cache(base):
    p, builds = counting_project(base)
    r, first = search(p, TWINS)
    built = builds()
    r, again = search(p, TWINS)
    expect(again is not None and again["counts"]["compiled"] == 0 and again["counts"]["cache_hits"] == 2,
           f"the second round should build nothing: {again and again['counts']}", r)
    expect(builds() == built, "no compiler ran in the second round, not even for the stability check", r)
    expect(again["best"] == first["best"] and again["window"] == first["window"], "the cache keeps the result and window", r)
    cache = p.root / ".decomp" / "search-cache.json"
    expect(cache.exists() and p.git("status", "--porcelain") == "", "the cache sits under .decomp/ and is not committed", r)


def test_search_hashes_function_bytes_when_the_compiler_stamps_its_objects(base):
    p, builds = counting_project(base, stamp=True)
    r, out = search(p, COMMENTED)
    expect(out is not None and out["counts"]["hashing"] == "function", f"the stamp should be detected: {out}", r)
    expect(out["counts"]["compiled"] == 2 and out["counts"]["unique_objects"] == 1,
           "two sources with the same function bytes are one object", r)
    r, again = search(p, COMMENTED)
    expect(again["counts"]["compiled"] == 0 and again["counts"]["hashing"] == "function", "and the cache still serves them", r)
    for o in (out, again):
        expect(o["counts"]["unique_objects"] == 1 and isinstance(o["counts"]["object_hits"], int),
               f"the counts are numbers: {o['counts']}", r)
        expect(not any("function_sha256" in n for n in o.get("notice", [])), f"no notice is due: {o.get('notice')}", r)


def test_search_reads_object_identity_as_unknown_without_function_sha256(base):
    p, builds = counting_project(base, stamp=True, sha=False)
    r, out = search(p, COMMENTED)
    expect(out is not None and out["counts"]["hashing"] == "function", f"the stamp should be detected: {out}", r)
    c = out["counts"]
    expect("unique_objects" in c and c["unique_objects"] is None and "object_hits" in c and c["object_hits"] is None,
           f"nothing was hashed, so both counts are unknown: {c}", r)
    block = [x for x in perf_log(p) if x.get("kind") == "block"][-1]
    expect("unique_objects" in block and block["unique_objects"] is None, f"the performance record says unknown too: {block}", r)
    notices = [n for n in out.get("notice", []) if "function_sha256" in n]
    expect(len(notices) == 1 and "diff adapter" in notices[0] and "/decomp-setup" in notices[0] and "upgrade" in notices[0],
           f"one notice names the missing hash, the adapter and the upgrade: {out.get('notice')}", r)
    expect(len(r.stdout.splitlines()[0]) <= 600 * 4, f"the summary is {len(r.stdout)} characters", r)
    expect(c["compiled"] == 2 and out["inert"] == [] and "stop" not in out,
           f"equal scores and reports freeze no choice as inert: {out}", r)
    r, again = search(p, COMMENTED)
    expect(again["counts"]["unique_objects"] is None and any(n.startswith("no-object-identity") for n in again.get("notice", [])),
           f"a round served from the cache knows no more: {again}", r)


def test_search_counts_objects_and_gives_no_identity_notice_when_objects_are_stable(base):
    p, builds = counting_project(base, sha=False)
    r, out = search(p, COMMENTED)
    c = out["counts"] if out else {}
    expect(c.get("hashing") == "object" and isinstance(c["unique_objects"], int) and isinstance(c["object_hits"], int),
           f"stable objects are hashed whole: {out}", r)
    expect(not any("function_sha256" in n for n in out.get("notice", [])), f"no notice is due: {out.get('notice')}", r)


# The adapter notices: a fake compiler that stamps its objects, and a diff that prints no function_sha256 while
# the file `nosha` exists beside the tools, with a one-line report. Both notices hold in every such round.
NOTICE_DIFF_PY = COUNT_DIFF_PY.replace("import hashlib", "import os, hashlib").replace(
    'if "NOSHA" in sys.argv[3:]:', "if os.path.exists(sys.argv[3]):")
IDENTITY_FULL, INSTRUCTION_FULL = "no-object-identity: ", "no-instruction-diff: "
NOTICE_NAMES = ["no-object-identity", "no-instruction-diff"]


def notice_project(base):
    log, flag = Path(base) / "builds.log", Path(base) / "nosha"
    flag.write_text("", encoding="utf-8")
    build = PY + f' "{{tools}}/count_build.py" "{{source}}" "{{obj}}" "{log.as_posix()}" STAMP'
    diff = PY + f' "{{tools}}/count_diff.py" "{{obj}}" "{{report}}" "{flag.as_posix()}"'
    p = search_project(base, config={"build": build, "diff": diff}, files={
        "tools/count_build.py": COUNT_BUILD_PY, "tools/count_diff.py": NOTICE_DIFF_PY, **second_ticket("open", STUCK2)})
    return p, flag


STUCK2 = f"// @decomp {TID2}\nint g(void) {{ int WRONG_now; return 2; }}\n"


def notice_template(tid, n):
    """A template that never matches; n makes its sources new, so that no round is served from the cache."""
    return f"// @decomp {tid}\nint f(void) {{ PERM_GENERAL(int WRONG_a;, int WRONG_a; /* {n} */) return 1; }}\n"


def notice_round(p, n, tid=TID):
    path = p.base / f"template-{tid}.c"
    path.write_text(notice_template(tid, n), encoding="utf-8")
    r = p.run("search", tid, str(path))
    try:
        return r, json.loads(r.stdout.splitlines()[0])
    except (ValueError, IndexError):
        return r, None


def adapter_notices(out):
    return [n for n in out.get("notice", []) if n.startswith(tuple(NOTICE_NAMES))]


def test_search_states_the_adapter_notices_in_full_once_per_ticket_then_by_name(base):
    p, flag = notice_project(base)
    r, first = notice_round(p, 1)
    expect(first is not None and [n.split(":")[0] for n in adapter_notices(first)] == NOTICE_NAMES
           and all(len(n) > 100 for n in adapter_notices(first)),
           f"round 1 states both notices in full, each starting with its name: {first and first.get('notice')}", r)
    forget_latency(p)
    r, second = notice_round(p, 2)
    expect(second is not None and second["counts"]["compiled"] > 0 and not second.get("repeat"),
           f"round 2 is no repeat: {second and second['counts']}", r)
    expect(second.get("notice") == NOTICE_NAMES, f"round 2 names the two conditions: {second.get('notice')}", r)
    fuller = len(json.dumps(dict(second, notice=first["notice"])))  # round 2 with round 1's sentences
    expect(len(json.dumps(second)) + 350 <= fuller, f"round 2 is far shorter: {len(json.dumps(second))} against {fuller}", r)


def test_search_states_the_adapter_notices_in_full_for_each_ticket(base):
    p, flag = notice_project(base)
    r, out = notice_round(p, 1)
    expect(out is not None and len(adapter_notices(out)[0]) > 100, "the first ticket reads them in full", r)
    r = p.run("claim", TID2, "--by", "w2")
    expect(r.returncode == 0, "the second ticket can be claimed", r)
    r = p.run("check", TID2, "--category", "register-allocation")
    r, other = notice_round(p, 1, TID2)
    expect(other is not None and [n.split(":")[0] for n in adapter_notices(other)] == NOTICE_NAMES
           and all(len(n) > 100 for n in adapter_notices(other)),
           f"the second ticket reads them in full too: {other and other.get('notice')}", r)


def test_search_states_a_notice_in_full_again_when_it_returns_after_a_round_without_it(base):
    p, flag = notice_project(base)
    notice_round(p, 1)
    flag.unlink()  # the diff adapter now prints function_sha256: the identity notice does not hold
    forget_latency(p)
    r, mid = notice_round(p, 2)
    expect(mid is not None and NOTICE_NAMES[0] not in str(mid.get("notice")),
           f"no identity notice while the hash is printed: {mid and mid.get('notice')}", r)
    flag.write_text("", encoding="utf-8")
    forget_latency(p)
    r, back = notice_round(p, 3)
    notices = adapter_notices(back) if back else []
    expect(len(notices) == 2 and notices[0].startswith(IDENTITY_FULL) and len(notices[0]) > 100 and notices[1] == NOTICE_NAMES[1],
           f"the identity notice is in full again, the unbroken one by name: {back and back.get('notice')}", r)


def test_release_clears_what_the_ticket_has_stated_of_the_adapter_notices(base):
    p, flag = notice_project(base)
    p.run("claim", TID, "--by", "w1")
    notice_round(p, 1)
    r = p.run("release", TID)
    expect(r.returncode == 0, "release passes", r)
    r = p.run("claim", TID, "--by", "w1")
    expect(r.returncode == 0, "the ticket can be claimed again", r)
    forget_latency(p)
    r, out = notice_round(p, 2)
    expect(out is not None and [n.split(":")[0] for n in adapter_notices(out)] == NOTICE_NAMES
           and all(len(n) > 100 for n in adapter_notices(out)),
           f"the next round states both in full: {out and out.get('notice')}", r)


def test_a_repeat_round_changes_no_record_of_the_adapter_notices(base):
    p, flag = notice_project(base)
    notice_round(p, 1)
    r, again = notice_round(p, 1)
    expect(again is not None and again.get("repeat") is True and again.get("notice") == NOTICE_NAMES,
           f"a repeat of a round that stated them names them: {again and again.get('notice')}", r)
    forget_latency(p)
    r, next_round = notice_round(p, 2)
    expect(next_round is not None and next_round.get("notice") == NOTICE_NAMES,
           f"the round after names them too: {next_round and next_round.get('notice')}", r)


# ---------- check trail and the template-search gate ----------

GATE_OPENS = ("register-allocation", "statement-order", "expression-shape")
GATE_CLOSES = ("reference-gap", "data-layout", "calling-convention", "optimization", "unit-order", "build-fail")
ATTEMPT_FIELDS = {"id", "ticket", "unix", "model", "tier", "result", "category", "differ_bytes", "evidence", "source_sha256", "debt"}


def trail(p):
    f = p.root / ".decomp" / "trail.jsonl"
    return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []


ATTEMPT = itertools.count(1)  # numbers each source check_with writes, so no check repeats an earlier one's inputs


def check_with(p, wrong, *args):
    """Run `check` on a unit the search fake scores at 2 * wrong differing bytes. Returns its parsed JSON line."""
    p.write(SOURCE, MARK + "int f(void) { " + "int WRONG; " * wrong + f"return 1; }} /* {next(ATTEMPT)} */\n")
    r = p.run("check", TID, *args)
    expect(r.returncode == 0, "check should run", r)
    return json.loads(r.stdout.splitlines()[0])


def set_tier(p, tier):
    ticket = p.root / "tickets" / UNIT / f"{TID}.md"
    ticket.write_text(ticket.read_text().replace("tier: SMALL", f"tier: {tier}"))


def test_check_appends_one_trail_record_per_run_outside_the_commit(base):
    p = search_project(base, gate=None)
    before = time.time()
    check_with(p, 2, "--category", "signedness")
    check_with(p, 0)
    got = trail(p)
    expect([(e["ticket"], e["result"], e["differ_bytes"], e["category"]) for e in got] ==
           [(TID, "differ", 4, "signedness"), (TID, "bytes-match", 0, "")], f"the trail should hold both runs: {got}")
    expect(all(before - 1 <= e["unix"] <= time.time() + 1 for e in got), f"each record holds its time: {got}")
    p.write(SOURCE, STUCK)
    expect(p.git("status", "--porcelain") == "", "the trail is never something git would commit")
    expect(not (p.root / "ledger").exists(), "check records nothing in the ledger")


def test_check_refuses_a_category_outside_the_mismatch_list(base):
    p = search_project(base, gate=None)
    r = p.run("check", TID, "--category", "bogus")
    expect(r.returncode == 1 and "unknown category bogus" in r.stderr and "register-allocation" in r.stderr,
           "check should refuse the category and list the real ones", r)
    expect(trail(p) == [], "a refused check leaves no trail record")


# ---------- check on unchanged inputs ----------

# Logs each build outside the tree, then fails on SYNTAX_ERROR or copies the source into the object.
LOGGED_BUILD_PY = """import sys
open(sys.argv[3], "a").write("built" + chr(10))
text = open(sys.argv[1]).read()
if "SYNTAX_ERROR" in text:
    sys.exit("error C2143: syntax error")
open(sys.argv[2], "w").write(text)
"""


def logged_project(base, **kw):
    """A project whose build adapter logs each call. Returns (project, a function giving the number of builds)."""
    log = Path(base) / "builds.log"
    kw["config"] = dict({"build": PY + f' "{{tools}}/logged_build.py" "{{source}}" "{{obj}}" "{log.as_posix()}"',
                         "diff": SEARCH_CONFIG["diff"]}, **kw.get("config", {}))
    kw["files"] = dict(SEARCH_FILES, **{"tools/logged_build.py": LOGGED_BUILD_PY})
    kw.setdefault("source", STUCK)
    return Project(base, **kw), lambda: len(log.read_text().splitlines()) if log.exists() else 0


def checked(p, *args):
    """Run `check`, expect it to pass, and return its parsed JSON line."""
    r = p.run("check", TID, *args)
    expect(r.returncode == 0, "check should run", r)
    return json.loads(r.stdout.splitlines()[0])


def test_check_unchanged_builds_nothing_and_replays_the_result(base):
    for name, source, result, differ in (("differs", STUCK, "differ", 2), ("matches", CLEAN, "bytes-match", 0)):
        p, builds = logged_project(sub(base, name), source=source)
        first = checked(p)
        expect("unchanged" not in first, f"a check that built is not marked unchanged: {first}")
        records, built = trail(p), builds()
        again = checked(p)
        expect(builds() == built == 1, f"{name}: the repeat makes no build adapter call: {builds()}")
        expect(trail(p) == records, f"{name}: the repeat adds no trail record: {trail(p)}")
        expect(again["unchanged"] is True and (again["result"], again["differ_bytes"]) == (result, differ),
               f"{name}: the repeat prints the earlier result: {again}")
        expect(again["report"] == first["report"] and Path(again["report"]).is_file(),
               f"{name}: the repeat names the same report: {again}")
        expect("make a change or stop" in again["note"], f"{name}: the writer is told what to do: {again}")


def test_check_unchanged_carries_the_template_search_fields(base):
    p, builds = logged_project(base)
    first = checked(p, "--category", "register-allocation")
    again = checked(p)
    expect(again["unchanged"] is True and again["search_open"] is True
           and again["search_reason"] == first["search_reason"], f"the gate is reported as usual: {again}")
    ticket = p.root / "tickets" / UNIT / f"{TID}.md"
    ticket.write_text(ticket.read_text().replace("tier: SMALL", "tier: TINY"))
    again = checked(p)
    expect(again["unchanged"] is True and again["search_open"] is False and "TINY" in again["search_reason"],
           f"the gate is computed now, not copied: {again}")


def test_check_builds_after_the_source_a_nested_header_or_the_symbol_map_changes(base):
    source = MARK + '#include "outer.h"\nint f(void) { int WRONG_now; return 1; }\n'
    p, builds = logged_project(base, source=source, headers={"outer.h": '#include "inner.h"\n', "inner.h": "/* 1 */\n"})
    checked(p)
    for what, rel, text in (("the source", SOURCE, source + "/* 2 */\n"),
                            ("a header included through another", "include/inner.h", "/* 2 */\n"),
                            ("the symbol map", "symbols.json", '{"g": "0x00402000"}\n')):
        built, records = builds(), trail(p)
        p.write(rel, text)
        out = checked(p)
        expect(builds() == built + 1 and "unchanged" not in out, f"a change to {what} builds: {out}")
        expect(len(trail(p)) == len(records) + 1 and trail(p)[-1]["fingerprint"] != records[-1]["fingerprint"],
               f"a change to {what} is a new record with a new fingerprint: {trail(p)}")


def test_check_builds_after_the_contract_an_adapter_or_a_tool_changes(base):
    p, builds = logged_project(base)
    checked(p)
    contract = json.loads((p.root / "decomp.json").read_text())
    for what, rel, text in (("a rule of the contract", "decomp.json", json.dumps(dict(contract, pragma_allow=["once"]))),
                            ("an adapter script", "tools/logged_build.py", LOGGED_BUILD_PY + "# 2\n"),
                            ("a tool's file", ".decomp/toolchain/compiler/cc.py", FAKE_TOOL + "# 2\n")):
        built = builds()
        p.write(rel, text)
        out = checked(p)
        expect(builds() == built + 1 and "unchanged" not in out, f"a change to {what} builds: {out}")


def test_check_force_builds_when_nothing_changed(base):
    p, builds = logged_project(base)
    checked(p)
    out = checked(p, "--force")
    expect(builds() == 2 and "unchanged" not in out and len(trail(p)) == 2, f"--force builds and records: {out}")


def test_check_builds_when_the_diff_report_is_not_that_check_s(base):
    p, builds = logged_project(base)
    report = Path(checked(p)["report"])
    report.unlink()
    out = checked(p)
    expect(builds() == 2 and "unchanged" not in out and report.is_file(), f"a missing report builds: {out}")
    report.write_bytes(b"")  # what a check that was killed during its build leaves behind
    out = checked(p)
    expect(builds() == 3 and "unchanged" not in out, f"a report that is not that check's builds: {out}")


def test_check_builds_when_the_latest_record_has_no_fingerprint(base):
    p, builds = logged_project(base)
    checked(p)
    old = {k: v for k, v in trail(p)[0].items() if k not in ("fingerprint", "report_sha256")}
    p.write(".decomp/trail.jsonl", json.dumps(old) + "\n")
    out = checked(p)
    expect(builds() == 2 and "unchanged" not in out and len(trail(p)) == 2, f"an older tool's record builds: {out}")


# A source the guardrail scan refuses and one the build adapter fails on, with the builds each check of it makes.
FAILURES = (("guardrail", MARK + "__asm { nop }\n", 0), ("build-fail", MARK + "SYNTAX_ERROR\n", 1))


def test_check_unchanged_replays_a_guardrail_or_build_failure(base):
    for result, source, per_check in FAILURES:
        p, builds = logged_project(sub(base, result), source=source)
        first = p.run("check", TID)
        records = trail(p)
        again = p.run("check", TID)
        expect(builds() == per_check, f"{result}: the repeat makes no build adapter call: {builds()}")
        expect(trail(p) == records and len(records) == 1, f"{result}: the repeat adds no trail record: {trail(p)}")
        expect(again.returncode == first.returncode, f"{result}: the exit status is the earlier one", again)
        out = json.loads(again.stdout.splitlines()[0])
        expect(out["unchanged"] is True and out["result"] == result, f"{result}: the earlier result: {out}")
        message = first.stdout.splitlines()[1:]
        expect(message and again.stdout.splitlines()[1:] == message, f"{result}: the stored message is printed again", again)


def test_check_force_builds_after_a_guardrail_or_build_failure(base):
    for result, source, per_check in FAILURES:
        p, builds = logged_project(sub(base, result), source=source)
        checked(p)
        out = checked(p, "--force")
        expect(out["result"] == result and "unchanged" not in out and len(trail(p)) == 2,
               f"{result}: --force judges again and records: {out}")
        expect(builds() == 2 * per_check, f"{result}: --force reaches the build adapter again: {builds()}")


def test_check_unchanged_says_a_different_category_was_not_updated(base):
    p, builds = logged_project(base)
    checked(p, "--category", "signedness")
    for args in ((), ("--category", "signedness")):
        again = checked(p, *args)
        expect("category" not in again["note"], f"no other category was passed: {again}")
    again = checked(p, "--category", "register-allocation")
    expect(again["unchanged"] is True and builds() == 1, f"the category is not an input: {again}")
    expect("category was not updated" in again["note"] and "signedness" in again["note"],
           f"the writer is told the category stays: {again}")
    expect([e["category"] for e in trail(p)] == ["signedness"], f"the trail keeps the earlier category: {trail(p)}")


def test_check_unchanged_repeats_leave_the_gate_closed_where_real_attempts_open_it(base):
    p, builds = logged_project(sub(base, "repeats"))
    checked(p)
    for _ in range(3):
        out = checked(p)
        expect(out["unchanged"] is True and out["search_open"] is False, f"a repeat is no attempt: {out}")
    p, builds = logged_project(sub(base, "attempts"))
    for n in range(3):
        p.write(SOURCE, STUCK + f"/* {n} */\n")
        out = checked(p)
    expect(out["search_open"] is True and builds() == 3, f"three real attempts with no fall open it: {out}")


def test_verify_rebuilds_whatever_the_check_trail_holds(base):
    p, builds = logged_project(base, source=CLEAN)
    p.branch(f"w/{TID}", {SOURCE: CLEAN + "/* w */\n"})
    r = p.run("claim", TID, "--by", "w1")
    expect(r.returncode == 0, "claim should pass", r)
    checked(p)
    r = p.run("verify", TID, "--model", "m")
    expect(r.returncode == 0 and builds() == 2, f"verify builds in its clean tree: {builds()}", r)


def test_gate_opens_on_a_latest_category_that_small_variations_fix(base):
    p = search_project(base, gate=None)
    for category in GATE_OPENS:
        out = check_with(p, 1, "--category", category)
        expect(out["search_open"] is True and category in out["search_reason"], f"{category} should open the gate: {out}")
    out = check_with(p, 0, "--category", "signedness")
    expect(out["search_open"] is False, f"another category as the latest closes it again: {out}")
    out = check_with(p, 1, "--category", "statement-order")
    expect(out["search_open"] is True, f"the gate follows the latest category: {out}")
    out = check_with(p, 0, "--category", "statement-order")
    expect(out["search_open"] is False, f"a match leaves nothing to search for: {out}")


def test_gate_opens_after_three_attempts_with_no_fall_in_differ_bytes(base):
    p = search_project(base, gate=None)
    opened = [check_with(p, wrong, "--category", "signedness")["search_open"] for wrong in (3, 2, 2, 3, 1, 1, 2)]
    #         6      4      4      6 (none below 4)  2 (a fall)  2      4 (none below 2)
    expect(opened == [False, False, False, True, False, False, True], f"the gate should open only on a stall: {opened}")


def test_gate_stays_closed_for_tiny_tickets_and_stop_or_report_categories(base):
    p = search_project(base, gate=None)
    for category in GATE_CLOSES:
        for _ in range(3):
            out = check_with(p, 1, "--category", category)
        expect(out["search_open"] is False and category in out["search_reason"],
               f"{category} should keep the gate closed through a stall: {out}")
    set_tier(p, "TINY")
    out = check_with(p, 1, "--category", "register-allocation")
    expect(out["search_open"] is False and "TINY" in out["search_reason"], f"a TINY ticket stays closed: {out}")
    r, _ = search(p, MATCHING)
    expect(r.returncode == 1 and "TINY" in r.stderr, "search should refuse a TINY ticket with the reason", r)


def test_a_build_failure_keeps_the_gate_closed_without_a_category(base):
    p = search_project(base, gate=None)
    for _ in range(3):
        p.write(SOURCE, MARK + "SYNTAX_ERROR\n")
        r = p.run("check", TID)
        out = json.loads(r.stdout.splitlines()[0])
    expect(out["result"] == "build-fail" and out["search_open"] is False and "build-fail" in out["search_reason"],
           f"three build failures should not open the gate: {out}")
    expect(trail(p)[-1]["category"] == "build-fail", "the trail records the failure's category")


def test_search_is_refused_with_the_reason_while_the_gate_is_closed(base):
    p = search_project(base, gate=None)
    r, out = search(p, MATCHING)
    expect(r.returncode == 1 and out is None and "closed" in r.stderr and "no check has run" in r.stderr,
           "search should refuse before any check", r)
    check_with(p, 1, "--category", "data-layout")
    r, out = search(p, MATCHING)
    expect(r.returncode == 1 and out is None and "data-layout" in r.stderr, "the refusal should give the reason", r)
    expect(len(trail(p)) == 1 and not (p.root / ".decomp" / "search").exists(), "a refused search is not an attempt")


def test_gate_is_reported_closed_when_the_contract_disallows_template_search(base):
    p = search_project(base, gate=None, config={"template_search": False})
    out = check_with(p, 1, "--category", "register-allocation")
    expect(out["search_open"] is False and "contract" in out["search_reason"], f"check should say why: {out}")


# ---------- flag claims ----------

# The fakes of a check that tries the alternates. The build logs each call outside the tree, as the alternate's
# name or `-` for the contract's own build, and writes the name into the object. The diff scores 2 bytes per
# WRONG, and none when the source says it matches under the set the object was built with: `FLAGS <name>`.
CLAIM_BUILD_PY = """import sys
source, obj, log = sys.argv[1:4]
name = sys.argv[4] if len(sys.argv) > 4 else ""
open(log, "a").write((name or "-") + chr(10))
text = open(source).read()
if "SYNTAX_ERROR" in text:
    sys.exit("error C2143: syntax error")
open(obj, "w").write(text + chr(10) + "alternate=" + name + chr(10))
"""
CLAIM_DIFF_PY = """import json, sys
text = open(sys.argv[1]).read()
name = text.rsplit("alternate=", 1)[1].strip()
n = 0 if name and "FLAGS " + name in text else text.count("WRONG")
open(sys.argv[2], "w").write("built under " + (name or "the contract's flags") + chr(10))
print(json.dumps({"match": n == 0, "differ_bytes": 2 * n}))
"""
FLAGGED = MARK + "int f(void) { int WRONG_now; return 1; } /* FLAGS speed */\n"  # 2 bytes off, equal under `speed`
CLAIM_FIELDS = ("alternates_tried", "alternates_skipped", "flag_claim")


def claim_project(base, alternates=("speed", "size"), source=FLAGGED, config=None, diff_py=None, **kw):
    """A project whose fakes honour an alternate's name. `alternates` are names, or the value of the contract's
    key (None leaves the key out). Returns (project, a function giving the builds so far, by alternate)."""
    log = Path(base) / "alternate-builds.log"
    cfg = {"build": PY + f' "{{tools}}/claim_build.py" "{{source}}" "{{obj}}" "{log.as_posix()}" "{{alternate}}"',
           "diff": PY + ' "{tools}/claim_diff.py" "{obj}" "{report}"'}
    if isinstance(alternates, tuple):
        alternates = [flag_set(name, "-" + name) for name in alternates]
    if alternates is not None:
        cfg["alternates"] = alternates
    p = Project(base, config=dict(cfg, **(config or {})), source=source,
                files={"tools/claim_build.py": CLAIM_BUILD_PY, "tools/claim_diff.py": diff_py or CLAIM_DIFF_PY}, **kw)
    return p, lambda: log.read_text().splitlines() if log.exists() else []


def test_flag_first_differing_check_without_a_category_builds_under_no_alternate(base):
    p, builds = claim_project(base)
    out = checked(p)
    expect(builds() == ["-"], f"only the contract's build: {builds()}")
    expect(out["result"] == "differ" and not any(k in out for k in CLAIM_FIELDS), f"nothing about alternates: {out}")
    expect(not (p.root / ".decomp" / "claim").exists(), "no checkpoint is kept")


def test_flag_check_with_the_optimization_category_builds_once_under_each_alternate(base):
    p, builds = claim_project(base)
    out = checked(p, "--category", "optimization")
    expect(builds() == ["-", "speed", "size"], f"one build under each alternate, in the contract's order: {builds()}")
    expect(out["alternates_tried"] == ["speed", "size"], f"the output names those tried: {out}")
    for category in sorted(set(GATE_CLOSES) - {"optimization", "build-fail"}):
        p, builds = claim_project(sub(base, category))
        checked(p, "--category", category)
        expect(builds() == ["-"], f"{category} tries no alternate: {builds()}")


def test_flag_check_after_three_attempts_with_no_fall_builds_once_under_each_alternate(base):
    p, builds = claim_project(base, source=STUCK)
    for n, want in enumerate((["-"], ["-"] * 2, ["-"] * 3 + ["speed", "size"])):
        p.write(SOURCE, STUCK + f"/* {n} */\n")
        out = checked(p)
        expect(builds() == want, f"attempt {n + 1}: {builds()}")
    expect(out["alternates_tried"] == ["speed", "size"] and "flag_claim" not in out,
           f"no alternate matched, so there is no claim: {out}")
    expect(not (p.root / ".decomp" / "claim").exists(), "no checkpoint is kept without a claim")
    p, builds = claim_project(sub(base, "falling"), source=STUCK)
    for wrong in (3, 2, 1):
        check_with(p, wrong)
    expect(builds() == ["-"] * 3, f"a falling count is no stall: {builds()}")


def test_flag_check_with_the_explicit_option_builds_once_under_each_alternate(base):
    p, builds = claim_project(base)
    out = checked(p, "--alternates")
    expect(builds() == ["-", "speed", "size"] and out["flag_claim"] == "speed", f"{builds()}: {out}")
    expect(trail(p)[-1]["category"] == "", f"the option gives the attempt no category: {trail(p)}")


def test_flag_check_that_matches_fails_to_build_or_is_refused_tries_no_alternate(base):
    for (result, source, per_check), args in itertools.product(
            FAILURES + (("bytes-match", CLEAN, 1),), (("--alternates",), ("--category", "optimization"))):
        p, builds = claim_project(sub(base, f"{result}{args[0]}"), source=source)
        out = checked(p, *args)
        expect(out["result"] == result and builds() == ["-"] * per_check, f"{result} {args}: {builds()}")
        expect(not any(k in out for k in CLAIM_FIELDS), f"{result} {args}: nothing about alternates: {out}")


def test_flag_claim_names_the_alternate_and_the_result_stays_differ(base):
    p, builds = claim_project(base)
    r = p.run("check", TID, "--category", "optimization")
    out = json.loads(r.stdout.splitlines()[0])
    expect(r.returncode == 0 and out["flag_claim"] == "speed", "the claim names the alternate that matched", r)
    expect((out["result"], out["differ_bytes"]) == ("differ", 2), "the result is the contract's build's", r)
    expect(Path(out["report"]).read_text() == "built under the contract's flags\n",
           f"the report is the contract's build's: {Path(out['report']).read_text()!r}")
    expect("`speed`" in r.stdout.splitlines()[1] and "local: differ" in r.stdout.splitlines()[1],
           "a line after the JSON tells the writer to stop and what to report", r)
    got = trail(p)
    expect(len(got) == 1 and (got[0]["result"], got[0]["differ_bytes"], got[0]["category"]) == ("differ", 2, "optimization"),
           f"one attempt, a difference: {got}")
    expect(not (p.root / "ledger").exists() and p.status() == "open", "a claim records no match")
    expect(p.temp_left() == [], f"no temp folder is left: {p.temp_left()}")


def test_flag_claim_keeps_the_source_that_matched_and_its_hash(base):
    p, builds = claim_project(base)
    held = (p.root / SOURCE).read_bytes()
    checked(p, "--category", "optimization")
    kept = p.root / ".decomp" / "claim" / TID
    claim = json.loads((kept / "claim.json").read_text())
    expect((kept / "u0001.c").read_bytes() == held, "the checkpoint holds the source that matched")
    expect((claim["ticket"], claim["alternate"], claim["source"], claim["source_sha256"])
           == (TID, "speed", SOURCE, sha(held)), f"the checkpoint names its claim: {claim}")
    expect(p.git("status", "--porcelain") == "", "the checkpoint is never something git would commit")
    p.write(SOURCE, STUCK)
    out = checked(p, "--category", "optimization")
    expect("flag_claim" not in out and (kept / "u0001.c").read_bytes() == held,
           f"a later check without a claim leaves the checkpoint: {out}")


def test_flag_claim_matching_under_two_alternates_names_the_first_and_keeps_both(base):
    p, builds = claim_project(base, source=FLAGGED + "/* FLAGS size */\n")
    out = checked(p, "--alternates")
    claim = json.loads((p.root / ".decomp" / "claim" / TID / "claim.json").read_text())
    expect(out["flag_claim"] == "speed" and claim["matched"] == ["speed", "size"], f"{out}: {claim}")


def test_flag_claim_does_not_open_template_search(base):
    p, builds = claim_project(base)
    for n in range(3):
        p.write(SOURCE, FLAGGED + f"/* {n} */\n")
        out = checked(p)
    expect(out["flag_claim"] == "speed", f"the stall tried the alternates: {out}")
    expect(out["search_open"] is False and "flag claim" in out["search_reason"], f"the claim keeps the gate closed: {out}")
    r, summary = search(p, MATCHING)
    expect(r.returncode == 1 and summary is None and "flag claim" in r.stderr, "search refuses with the reason", r)
    p, builds = claim_project(sub(base, "none"), source=STUCK)
    for n in range(3):
        p.write(SOURCE, STUCK + f"/* {n} */\n")
        out = checked(p)
    expect("flag_claim" not in out and out["search_open"] is True, f"a stall without a claim opens it as before: {out}")


def test_flag_template_round_builds_under_no_alternate(base):
    p, builds = claim_project(base, source=STUCK)
    checked(p, "--category", "register-allocation")
    r, out = search(p, NEVER)
    expect(out is not None and out["counts"]["compiled"] >= 1, "the round should build candidates", r)
    expect(len(builds()) > 1 and set(builds()) == {"-"}, f"every build is the contract's: {builds()}")


def test_flag_unchanged_check_replays_the_claim_and_builds_nothing(base):
    p, builds = claim_project(base)
    first = p.run("check", TID, "--category", "optimization")
    records = trail(p)
    again = p.run("check", TID)
    out = json.loads(again.stdout.splitlines()[0])
    expect(builds() == ["-", "speed", "size"] and trail(p) == records, f"the repeat builds and records nothing: {builds()}")
    expect(out["unchanged"] is True and out["flag_claim"] == "speed" and out["alternates_tried"] == ["speed", "size"]
           and (out["result"], out["differ_bytes"]) == ("differ", 2), f"the repeat replays the claim: {out}")
    expect(again.stdout.splitlines()[1:] == first.stdout.splitlines()[1:], "the claim's line is printed again", again)
    out = checked(p, "--force", "--category", "optimization")
    expect(builds() == ["-", "speed", "size"] * 2 and out["flag_claim"] == "speed" and "unchanged" not in out,
           f"--force builds under the contract's flags and each alternate again: {builds()}")


def test_flag_check_builds_again_after_the_contracts_alternates_change(base):
    p, builds = claim_project(base)
    checked(p, "--category", "optimization")
    contract = json.loads((p.root / "decomp.json").read_text())
    p.write("decomp.json", json.dumps(dict(contract, alternates=[flag_set("small", "-small"), flag_set("speed", "-speed")])))
    out = checked(p, "--category", "optimization")
    expect("unchanged" not in out and builds() == ["-", "speed", "size", "-", "small", "speed"],
           f"the same source builds again, under the new alternates: {builds()}")
    expect(out["flag_claim"] == "speed" and len(trail(p)) == 2, f"it is a new attempt: {out}")


def test_flag_unchanged_check_tries_the_alternates_once_when_asked(base):
    for d, args in each(base, (("--category", "optimization"), ("--alternates",))):
        p, builds = claim_project(d)
        checked(p)
        records = trail(p)
        out = checked(p, *args)
        expect(builds() == ["-", "speed", "size"], f"{args}: each alternate is built, the contract's build is not: {builds()}")
        expect(out["unchanged"] is True and out["flag_claim"] == "speed" and trail(p) == records,
               f"{args}: it is no attempt, and it carries the claim: {out}")
        expect("alternate" in out["note"] and "nothing was built" not in out["note"], f"{args}: the note says so: {out}")
        again = checked(p, *args)
        expect(builds() == ["-", "speed", "size"] and again["flag_claim"] == "speed"
               and "nothing was built" in again["note"], f"{args}: asked again, it builds nothing: {again}")


def test_flag_check_skips_an_alternate_whose_compiler_is_not_usable_here(base):
    other = {"name": "next", "compiler": "compiler2", "evidence": "the version-equivalence probe"}
    p, builds = claim_project(base, [other, flag_set("speed")], config={"compiler": "compiler"},
                              manifest=two_compilers(), installed=("compiler",))
    out = checked(p, "--alternates")
    expect(builds() == ["-", "speed"] and out["alternates_skipped"] == ["next"] and out["alternates_tried"] == ["speed"],
           f"the check goes on without the alternate it cannot build: {out}")
    expect(out["flag_claim"] == "speed", f"the others are still tried: {out}")


def test_flag_contract_without_alternates_checks_as_before(base):
    for d, value in each(base, [None, "None", []]):
        p, builds = claim_project(d, value)
        for n, args in enumerate((("--category", "optimization"), ("--alternates",), (), ())):
            p.write(SOURCE, FLAGGED + f"/* {n} */\n")
            out = checked(p, *args)
            expect(set(out) == {"result", "differ_bytes", "report", "search_open", "search_reason", "debt"},
                   f"{value!r} {args}: the output is as before: {out}")
        expect(builds() == ["-"] * 4, f"{value!r}: only the contract's builds: {builds()}")
        expect(not (p.root / ".decomp" / "claim").exists(), f"{value!r}: no checkpoint")


def claimed_branch(base, source=FLAGGED, **kw):
    """A claim project whose one ticket is claimed, with the writer's branch holding `source`.
    Returns (project, the builds so far, the sha256 of the source the branch holds)."""
    p, builds = claim_project(base, **kw)
    p.branch(f"w/{TID}", {SOURCE: source + "/* w */\n"})
    r = p.run("claim", TID, "--by", "w1")
    expect(r.returncode == 0, "claim should pass", r)
    held = subprocess.run(["git", "show", f"w/{TID}:{SOURCE}"], cwd=p.root, capture_output=True).stdout
    return p, builds, sha(held)


def verify_claim(p, alternate="speed"):
    """Run `verify` as the coordinator does on a reported flag claim. Returns (the run, its JSON line or None)."""
    r = p.run("verify", TID, "--model", "m", "--category", "optimization", "--alternate", alternate)
    line = r.stdout.splitlines()[:1]
    return r, json.loads(line[0]) if line and line[0].startswith("{") else None


def flag_claims(p):
    return [e for e in events(p) if e["event"] == "flag-claim"]


def test_flag_verify_confirms_the_claim_in_a_clean_tree_and_records_the_event(base):
    p, builds, held = claimed_branch(base)
    r, out = verify_claim(p)
    expect(r.returncode == 4 and (out["result"], out["differ_bytes"], out["flag_claim"]) == ("differ", 2, "speed"),
           "the result is the contract's build's, and the claim names the alternate", r)
    expect(builds() == ["-", "speed"], f"one build under the contract's flags and one under the alternate: {builds()}")
    got = flag_claims(p)
    expect(len(got) == 1, f"one flag-claim event: {events(p)}", r)
    expect((got[0]["ticket"], got[0]["unit"], got[0]["alternate"], got[0]["source_sha256"]) == (TID, UNIT, "speed", held),
           f"the event names the ticket, unit, alternate and source: {got[0]}")
    evidence = p.root / got[0]["evidence"]
    expect(evidence.read_text() == "built under speed\n", f"the evidence is the alternate's diff report: {got[0]}")
    attempts = p.lines("attempts.jsonl")
    expect(len(attempts) == 1 and (attempts[0]["result"], attempts[0]["differ_bytes"], attempts[0]["flag_claim"])
           == ("differ", 2, "speed"), f"the attempt is a difference that carries the claim: {attempts}")
    expect((p.root / attempts[0]["evidence"]).read_text() == "built under the contract's flags\n",
           "the attempt's evidence stays the contract's build's")
    expect(p.temp_left() == [], f"no temp folder is left: {p.temp_left()}")


def test_flag_verify_parks_the_ticket_keeps_the_branch_and_records_no_match(base):
    p, builds, held = claimed_branch(base)
    r, out = verify_claim(p)
    expect(out["status"] == "blocked-contract" and p.status() == "blocked-contract", "the ticket is parked", r)
    expect(p.git("rev-parse", "--verify", f"w/{TID}").strip(), "the writer's branch is kept")
    expect(p.lines("matches.jsonl") == [], f"no match is recorded: {p.lines('matches.jsonl')}")
    expect(p.claims() == {} and not p.lock_file(f"unit-{UNIT}").exists(), "the parked ticket holds no claim")
    p.write("inventory.json", '{"units": [], "functions": []}\n')
    report = p.run("report")
    expect(report_line(report, "bytes:").split()[0] == "0" and report_line(report, "functions:").split()[0] == "0",
           "a parked ticket is counted as matched nowhere", report)
    expect(report_line(report, "credit:").strip() == "none" and report_line(report, "state:").strip() == "stuck",
           "it earns no credit and is no ready work", report)
    for args in (["audit", TID, "pass", "--auditor", "a1"], ["integrate", TID], ["claim", TID, "--by", "w2"]):
        r = p.run(*args)
        expect(r.returncode == 1 and f"{TID} is blocked-contract" in r.stderr, f"{args[0]} refuses a parked ticket", r)


def report_of(p):
    p.write("inventory.json", '{"units": [], "functions": []}\n')
    return p.run("report")


def claim_lines_of(r):
    return [l for l in r.stdout.splitlines() if l.startswith("flag-claim:")]


def test_flag_report_prints_the_alternate_and_ticket_of_a_unit_with_claims_and_no_matches(base):
    p, builds, held = claimed_branch(base)
    verify_claim(p)
    r = report_of(p)
    expect(claim_lines_of(r) == [f"flag-claim: {UNIT} | speed: {TID} | matched under own flags: 0"],
           f"one line, no suspect mark: {claim_lines_of(r)}", r)
    expect(sum(l.startswith("FLAG-CLAIM:") and "/decomp-setup" in l for l in r.stdout.splitlines()) == 1,
           "one FLAG-CLAIM line names /decomp-setup", r)


def test_flag_report_marks_a_suspect_boundary_and_counts_the_matches_under_own_flags(base):
    p, builds, held = claimed_branch(base)
    add_ticket(p, UNIT, "00401100", "SMALL", 37, "0x00401100", status="integrated")
    add_ticket(p, UNIT, "00401200", "SMALL", 37, "0x00401200", status="matched")
    verify_claim(p)
    r = report_of(p)
    expect(claim_lines_of(r) == [f"flag-claim: {UNIT} | speed: {TID} | matched under own flags: 2 | SUSPECT-BOUNDARY"],
           f"{claim_lines_of(r)}", r)
    expect(report_line(r, "functions:").split()[0] == "2", "the parked ticket is not counted as matched", r)


def test_flag_report_lists_claims_per_alternate_in_one_unit(base):
    p, builds, held = claimed_branch(base)
    verify_claim(p)
    add_ticket(p, UNIT, "00401100", "SMALL", 37, "0x00401100", status="blocked-contract")
    add_ticket(p, UNIT, "00401200", "SMALL", 37, "0x00401200", status="blocked-contract")
    with (p.root / "ledger" / "events.jsonl").open("a") as f:
        for key, alt in (("00401100", "size"), ("00401200", "speed")):
            f.write(json.dumps({"unix": 1, "ticket": f"{UNIT}-{key}", "event": "flag-claim", "unit": UNIT,
                                "alternate": alt, "source_sha256": "x", "evidence": "e", "attempt": 1}) + "\n")
    r = report_of(p)
    expect(claim_lines_of(r) == [f"flag-claim: {UNIT} | size: {UNIT}-00401100 | speed: {TID}, {UNIT}-00401200"
                                 " | matched under own flags: 0"], f"{claim_lines_of(r)}", r)


def test_flag_report_prints_no_claim_line_without_an_open_claim(base):
    for d, closed in each(base, [False, True]):
        p, builds, held = claimed_branch(d)
        if closed:
            verify_claim(p)
            p.write(f"tickets/{UNIT}/{TID}.md", ticket_text(TID, ADDRESS, SOURCE, "open"))  # the unit's flags changed
        r = report_of(p)
        expect("flag-claim" not in r.stdout.lower(), f"closed={closed}: no claim line", r)


def seed_small_attempts(p, n):
    (p.root / "ledger").mkdir(exist_ok=True)
    with (p.root / "ledger" / "attempts.jsonl").open("a") as f:
        for i in range(n):
            f.write(json.dumps({"unix": 1 + i, "ticket": TID, "tier": "SMALL", "result": "differ", "category": "regalloc",
                                "differ_bytes": 4}) + "\n")


def test_flag_early_warning_names_the_alternates_when_the_contract_lists_any(base):
    p, builds = claim_project(base)
    seed_small_attempts(p, 10)
    r = report_of(p)
    line = [l for l in r.stdout.splitlines() if l.startswith("EARLY-WARNING:")]
    expect(len(line) == 1 and "speed, size" in line[0] and "first" in line[0], f"{line}", r)


def test_flag_early_warning_reads_as_before_when_the_contract_lists_none(base):
    for d, value in each(base, [None, "None", []]):
        p, builds = claim_project(d, value)
        seed_small_attempts(p, 10)
        r = report_of(p)
        line = [l for l in r.stdout.splitlines() if l.startswith("EARLY-WARNING:")]
        expect(line == ["EARLY-WARNING: 10 TINY/SMALL attempts, no match. Suspect the contract's compiler or flags; "
                        "stop and tell the user to revisit /decomp-setup."], f"{value!r}: {line}", r)


def test_flag_verify_records_no_claim_when_the_clean_tree_differs_under_the_alternate(base):
    for d, (alternate, source, want) in each(base, [("size", FLAGGED, ["-", "size"]),
                                                    ("speed", MARK + "SYNTAX_ERROR /* FLAGS speed */\n", ["-"])]):
        p, builds, held = claimed_branch(d, source=source)
        r, out = verify_claim(p, alternate)
        expect(r.returncode == 4 and out["flag_claim"] is None and "status" not in out, f"{alternate}: no claim", r)
        expect(builds() == want, f"{alternate}: {builds()}")
        expect(flag_claims(p) == [] and p.status() == "claimed", f"{alternate}: nothing is recorded as a claim", r)
        attempts = p.lines("attempts.jsonl")
        expect(len(attempts) == 1 and set(attempts[0]) == ATTEMPT_FIELDS and attempts[0]["result"] != "bytes-match",
               f"{alternate}: the attempt is judged as an ordinary one: {attempts}")
        expect(sorted(x.name for x in (p.root / "ledger" / "evidence").iterdir()) == [f"{TID}-a001.txt"],
               f"{alternate}: no evidence of a claim is kept")


def test_flag_verify_that_matches_under_the_contracts_flags_is_an_ordinary_match(base):
    p, builds, held = claimed_branch(base, source=CLEAN + "/* FLAGS speed */\n")
    r, out = verify_claim(p)
    expect(r.returncode == 0 and out["result"] == "bytes-match" and out["flag_claim"] is None, "an ordinary match", r)
    expect(builds() == ["-"] and flag_claims(p) == [] and p.status() == "bytes-match",
           f"no build under the alternate and no claim: {builds()}")
    expect(set(p.lines("attempts.jsonl")[0]) == ATTEMPT_FIELDS, "the attempt's fields are as before")


def test_flag_verify_refuses_an_alternate_the_contract_does_not_list(base):
    for d, (value, name) in each(base, [(("speed", "size"), "fast"), (None, "speed"), ("None", "speed")]):
        p, builds, held = claimed_branch(d, alternates=value)
        r, out = verify_claim(p, name)
        expect(r.returncode == 1 and out is None and f"`{name}`" in r.stderr, f"{value}: verify refuses {name}", r)
        expect(builds() == [] and not (p.root / "ledger").exists() and p.status() == "claimed",
               f"{value}: nothing is built or recorded: {builds()}")


def test_flag_verify_stops_on_an_alternate_whose_compiler_is_not_usable_here(base):
    other = {"name": "next", "compiler": "compiler2", "evidence": "the version-equivalence probe"}
    p, builds, held = claimed_branch(base, alternates=[other], config={"compiler": "compiler"},
                                     manifest=two_compilers(), installed=("compiler",))
    r, out = verify_claim(p, "next")
    expect(r.returncode == ENV_EXIT and out is None and "compiler2" in r.stderr, "exit 6 names the compiler", r)
    expect(builds() == [] and not (p.root / "ledger").exists() and p.status() == "claimed", "nothing is recorded")


def test_flag_verify_keeps_the_guardrails_ahead_of_any_build_under_the_alternate(base):
    p, builds = claim_project(base, status="claimed")
    p.branch(f"w/{TID}", {SOURCE: FLAGGED + "/* w */\n", "symbols.json": '{"f": "0x00401000"}\n'})
    r, out = verify_claim(p)
    expect(r.returncode == 4 and out["result"] == "guardrail" and out["flag_claim"] is None, "the guardrail stands", r)
    expect(builds() == [] and flag_claims(p) == [] and p.status() == "claimed", f"no build, no claim: {builds()}")
    p, builds, held = claimed_branch(sub(base, "asm"), source=MARK + "__asm { nop } /* FLAGS speed */\n")
    r, out = verify_claim(p)
    expect(out["result"] == "guardrail" and builds() == [] and flag_claims(p) == [],
           f"a source the scan refuses is never built under an alternate: {builds()}", r)


def test_flag_next_omits_a_parked_ticket_and_offers_its_unit_to_one_writer(base):
    second, third = f"{UNIT}-00402000", f"{UNIT}-00403000"
    p, builds = claim_project(base)
    for tid, address in ((second, "0x00402000"), (third, "0x00403000")):
        p.write(f"tickets/{UNIT}/{tid}.md", ticket_text(tid, address, SOURCE, "open"))
    p.git("add", "-A")
    p.git("commit", "-q", "-m", "more tickets")
    p.branch(f"w/{TID}", {SOURCE: FLAGGED + "/* w */\n"})
    r = p.run("claim", TID, "--by", "w1")
    expect(r.returncode == 0 and listed(p.run("next", "--n", "5")) == [], "the unit is held while the writer works", r)
    r, out = verify_claim(p)
    expect(out["status"] == "blocked-contract", "the ticket is parked", r)
    r = p.run("next", "--n", "5")
    expect(listed(r) == [second], "next omits the parked ticket and offers one other ticket of its unit", r)
    r = p.run("next", "--n", "5", "--first", TID, "--reason", "the user asked")
    expect(r.returncode == 1 and "not a ready ticket" in r.stderr, "a parked ticket is never put first", r)
    r = p.run("claim", second, "--by", "w2")
    expect(r.returncode == 0 and listed(p.run("next", "--n", "5")) == [], "one writer per unit still holds", r)


# ---- a parked ticket after the unit's flags change: `unpark`, then the ordinary verify and audit ----

# Differs under any alternate when the source says ONLYPLAIN, so a match under the contract's flags can regress.
LOSS_DIFF_PY = CLAIM_DIFF_PY.replace(
    'n = 0 if name and "FLAGS " + name in text else text.count("WRONG")',
    'n = 0 if name and "FLAGS " + name in text else text.count("WRONG") + (3 if name and "ONLYPLAIN" in text else 0)')


def accept_flags(p, unit_alternates):
    """The contract naming each unit's flags: what a candidate merged by /decomp-setup leaves in decomp.json."""
    p.write("decomp.json", config_with(p, unit_alternates=unit_alternates))


def parked(base, **kw):
    p, builds, held = claimed_branch(base, **kw)
    r, out = verify_claim(p)
    expect(out["status"] == "blocked-contract", "the ticket is parked", r)
    return p, builds, held


def test_flag_unpark_after_the_contract_names_the_alternate_verifies_the_kept_branch(base):
    p, builds, held = parked(base)
    accept_flags(p, {UNIT: "speed"})
    r = p.run("unpark", TID, "--by", "c1")
    expect(r.returncode == 0 and p.status() == "claimed" and p.claims() == {TID: "c1"},
           "the ticket returns to the coordinator, who holds the unit", r)
    before = builds()
    r = p.run("verify", TID, "--model", "m")
    expect(r.returncode == 0 and '"result": "bytes-match"' in r.stdout, "the ordinary verify records a match", r)
    expect(builds()[len(before):] == ["speed"], f"it builds under the unit's flags and no other: {builds()}")
    expect(p.status() == "bytes-match" and flag_claims(p) == flag_claims(p)[:1], "the claim event stays as it was", r)
    r = p.run("audit", TID, "pass", "--auditor", "a1")
    expect(r.returncode == 0 and p.status() == "matched" and len(p.lines("matches.jsonl")) == 1,
           "the ordinary audit makes it a match like any other", r)


def test_flag_unpark_leaves_a_ticket_parked_when_its_units_flags_did_not_change(base):
    for d, (contract, why) in each(base, [({}, "no flags named"), ({UNIT: "size"}, "another alternate"),
                                          ({"u0009": "speed"}, "another unit")]):
        p, builds, held = parked(d)
        accept_flags(p, contract)
        r = p.run("unpark", TID, "--by", "c1")
        expect(r.returncode == 1 and "blocked-contract" in r.stderr and "speed" in r.stderr,
               f"{why}: unpark refuses and names the claimed alternate", r)
        expect(p.status() == "blocked-contract" and p.claims() == {} and not p.lock_file(f"unit-{UNIT}").exists(),
               f"{why}: the ticket stays parked and holds nothing")
        r = report_of(p)
        expect(len(claim_lines_of(r)) == 1, f"{why}: report still lists the claim", r)


def test_flag_unpark_refuses_a_ticket_that_is_not_parked(base):
    p, builds, held = claimed_branch(base)
    accept_flags(p, {UNIT: "speed"})
    r = p.run("unpark", TID, "--by", "c1")
    expect(r.returncode == 1 and f"{TID} is claimed" in r.stderr, "only a parked ticket is unparked", r)


def test_flag_parked_ticket_that_does_not_match_under_the_changed_flags_returns_to_open(base):
    p, builds, held = parked(base)
    p.write("decomp.json", config_with(p, unit_alternates={UNIT: "speed"}, banned=["WRONG_now"]))  # a rule the source trips
    r = p.run("unpark", TID, "--by", "c1")
    expect(r.returncode == 0, "the contract names the claimed flags, so the ticket returns", r)
    r = p.run("verify", TID, "--model", "m")
    expect(r.returncode == 4 and p.status() == "claimed", "the kept branch differs under the accepted flags", r)
    r = p.run("release", TID)
    expect(r.returncode == 0 and p.status() == "open", "the coordinator returns the ticket to open", r)
    expect(p.lines("matches.jsonl") == [] and p.claims() == {}, "no match is recorded and nothing is held")


def test_flag_changed_flags_rebuild_the_units_matches_and_a_changed_byte_is_a_regression(base):
    p, builds = claim_project(base, source=MARK + "int f(void) { return 1; } /* ONLYPLAIN */\n", status="integrated",
                              diff_py=LOSS_DIFF_PY)
    p.write("expected/00401000.bin", "old\n")
    p.write("inventory.json", '{"units": [], "functions": []}\n')
    p.git("add", "-A")
    p.git("commit", "-q", "-m", "started")
    p.git("tag", "decomp-start")
    p.branch("c/flags", {"decomp.json": config_with(p, unit_alternates={UNIT: "speed"})})
    r = p.run("revalidate", "--candidate", "c/flags")
    expect(r.returncode == 5 and f"REGRESSED {TID}" in r.stdout, "a match whose bytes differ under the flags regresses", r)
    expect(builds()[-1] == "speed", f"the rebuild used the unit's flags: {builds()}")
    p.branch("c/other", {"decomp.json": config_with(p, unit_alternates={"u0009": "speed"})})
    r = p.run("revalidate", "--candidate", "c/other")
    expect(r.returncode == 0 and builds()[-1] == "-", f"another unit's flags leave this unit's build as it was: {builds()}", r)


def test_flag_contract_without_unit_alternates_builds_every_unit_as_before(base):
    p, builds, held = claimed_branch(base)
    r = p.run("verify", TID, "--model", "m")
    expect(builds() == ["-"], f"no name is passed to the build adapter: {builds()}", r)


def test_a_search_round_adds_one_attempt_to_the_trail(base):
    p = search_project(base)
    r, out = search(p, NEVER)
    expect(out is not None and out["end"] == "exhausted", "the round should run", r)
    got = trail(p)
    expect(len(got) == 2 and (got[1]["by"], got[1]["result"], got[1]["differ_bytes"]) == ("search", "differ", 4),
           f"the round is one trail record holding its best score: {got}")
    expect(got[1]["category"] == "register-allocation", "the round keeps the category it worked on")
    r, out = search(p, MATCHING)
    expect(out is not None and out["end"] == "match" and len(trail(p)) == 3, "each round is one more attempt", r)


def test_verify_records_a_template_round_in_the_evidence_and_leaves_the_ledger_fields(base):
    p = search_project(base, status="claimed")
    r, out = search(p, MATCHING)
    expect(out is not None and out["end"] == "match", "the round should match", r)
    p.branch(f"w/{TID}", {SOURCE: Path(out["winner"]).read_text()})
    r = p.run("verify", TID, "--model", "m", "--template-round")
    expect(r.returncode == 0 and '"result": "bytes-match"' in r.stdout, "verify should record bytes-match", r)
    lines = (p.root / "ledger" / "evidence" / f"{TID}-a001.txt").read_text().splitlines()
    marked = [l for l in lines if l.startswith("template-round: ")]
    expect(len(marked) == 1, f"the evidence should mark the attempt as a template round: {lines[-3:]}", r)
    got = json.loads(marked[0][len("template-round: "):])
    expect((got["best"], got["differ_bytes"], got["kinds"], got["category"]) == ("A1 B2", 0, ["other", "other"], "register-allocation"),
           f"the evidence should hold the round's best candidate, its kinds, and its category: {got}")
    attempts = p.lines("attempts.jsonl")
    expect(len(attempts) == 1 and set(attempts[0]) == ATTEMPT_FIELDS, f"the ledger's fields are unchanged: {attempts}")


def test_verify_without_the_flag_marks_no_template_round(base):
    p = search_project(base, status="claimed")
    r, out = search(p, MATCHING)
    p.branch(f"w/{TID}", {SOURCE: Path(out["winner"]).read_text()})
    r = p.run("verify", TID, "--model", "m")
    expect(r.returncode == 0, "verify should pass", r)
    expect("template-round" not in (p.root / "ledger" / "evidence" / f"{TID}-a001.txt").read_text(),
           "an attempt is a template round only when the flag says so")


def test_verify_refuses_the_template_round_flag_when_no_round_is_kept(base):
    p = search_project(base, status="claimed")
    p.branch(f"w/{TID}", {SOURCE: CLEAN})
    r = p.run("verify", TID, "--model", "m", "--template-round")
    expect(r.returncode == 1 and "no template round is kept" in r.stderr, "verify should refuse", r)
    expect(p.lines("attempts.jsonl") == [] and p.status() == "claimed", "the refusal records nothing")


def second_writer(p, n, kinds, result="bytes-match", category="register-allocation"):
    """Record, as another writer's `verify --template-round` would, attempt n of the ticket: a round holding these kinds."""
    ledger = p.root / "ledger"
    (ledger / "evidence").mkdir(parents=True, exist_ok=True)
    aid = f"{TID}-a{n:03d}"
    rec = {"id": aid, "ticket": TID, "unix": 1, "model": "m", "tier": "SMALL", "category": "", "differ_bytes": 0,
           "evidence": f"ledger/evidence/{aid}.txt", "result": result, "source_sha256": "0"}
    kept = {"category": category, "best": "x", "differ_bytes": 0, "kinds": kinds, "result": result, "unix": 1}
    (ledger / "evidence" / f"{aid}.txt").write_text(f"template-round: {json.dumps(kept)}\n", encoding="utf-8")
    with (ledger / "attempts.jsonl").open("a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(rec) + "\n")


HISTORY_TEMPLATE = in_function("PERM_GENERAL(@regs decl-order, int WRONG_a;, int right_a;) "
                               "PERM_GENERAL(@shape expression-shape, int WRONG_b;, int right_b;)")


def test_history_line_counts_template_round_wins_by_kind_for_the_category(base):
    p = search_project(base, status="claimed")
    r, out = search(p, HISTORY_TEMPLATE)
    expect(out is not None and out["end"] == "match" and "history" not in out, "no history before a recorded win", r)
    p.branch(f"w/{TID}", {SOURCE: Path(out["winner"]).read_text()})
    r = p.run("verify", TID, "--model", "m", "--template-round")
    expect(r.returncode == 0, "verify should record the win", r)
    r, out = search(p, HISTORY_TEMPLATE)
    expect(out is not None and out["history"] == "expression-shape fixed register-allocation 1 of 1 times on this compiler",
           f"the history line should count the win by kind: {out}", r)


def test_a_win_recorded_by_a_second_writer_changes_the_next_rounds_history_line(base):
    p = search_project(base)
    second_writer(p, 1, ["decl-order"])
    r, out = search(p, HISTORY_TEMPLATE)
    expect(out is not None and out["history"] == "decl-order fixed register-allocation 1 of 1 times on this compiler",
           f"the first round should see the first writer's win: {out}", r)
    second_writer(p, 2, ["decl-order"])
    second_writer(p, 3, ["decl-order"], result="differ")
    r, out = search(p, HISTORY_TEMPLATE)
    expect(out is not None and out["history"] == "decl-order fixed register-allocation 2 of 3 times on this compiler",
           f"the next round should see what was recorded in between: {out}", r)


def test_history_of_another_category_adds_no_line(base):
    p = search_project(base)
    second_writer(p, 1, ["decl-order"], category="data-layout")
    r, out = search(p, HISTORY_TEMPLATE)
    expect(out is not None and "history" not in out, f"only the ticket's category counts: {out}", r)


def test_a_kind_with_more_history_compiles_its_alternatives_earlier(base):
    log = Path(base) / "order.log"
    p = search_project(base, files={"tools/search_build.py": ORDER_BUILD_PY.replace("LOG", repr(str(log)))})
    template = in_function("PERM_GENERAL(@regs decl-order, tag_a0 WRONG_1, tag_a1 WRONG_2) "
                           "PERM_GENERAL(@shape expression-shape, tag_b0 WRONG_3, tag_b1 WRONG_4)")
    second_writer(p, 1, ["expression-shape"])
    second_writer(p, 2, ["expression-shape"])
    tune(p, workers=1)  # one worker builds in the order the candidates come
    r, out = search(p, template)
    after = log.read_text().splitlines()[-4:]
    expect(after == ["tag_a0 tag_b0", "tag_a0 tag_b1", "tag_a1 tag_b0", "tag_a1 tag_b1"],
           f"after the baseline, the kind with a win history should compile its alternative first: {after}", r)


def test_a_search_writes_no_priors_file(base):
    p = search_project(base)
    second_writer(p, 1, ["decl-order"])
    search(p, HISTORY_TEMPLATE)
    names = [f.name for d in (p.root / ".decomp", p.root / "ledger") if d.is_dir() for f in d.rglob("*") if f.is_file()]
    expect(not [n for n in names if "prior" in n.lower() or "histor" in n.lower()], f"no priors file: {names}")


# ---------- template search: parallel blocks ----------

# A fake compiler that counts how many of itself run at once: each run marks itself in a folder,
# stays a while, and logs how many marks it sees when it starts and when it ends.
PEAK_BUILD_PY = """import os, sys, time
src, obj, folder = sys.argv[1:4]
os.makedirs(os.path.join(folder, "running"), exist_ok=True)
me = os.path.join(folder, "running", str(os.getpid()))
def note():
    open(os.path.join(folder, "peak.log"), "a").write(str(len(os.listdir(os.path.join(folder, "running")))) + chr(10))
open(me, "w").close()
note()
time.sleep(0.5)
note()
os.remove(me)
open(obj, "w").write(open(src).read())
"""
# A fake compiler that hangs on a candidate holding HANG, after starting a grandchild that keeps
# adding to a heartbeat file for up to 30 seconds.
HANG_BUILD_PY = """import subprocess, sys, time
src, obj, beat = sys.argv[1:4]
text = open(src).read()
if "HANG" in text:
    code = "import sys, time" + chr(10) + "for i in range(300):" + chr(10) + "    open(sys.argv[1], 'a').write('x')" + chr(10) + "    time.sleep(0.1)"
    subprocess.Popen([sys.executable, "-c", code, beat])
    time.sleep(30)
open(obj, "w").write(text)
"""
# A fake compiler whose object leaves the comments out.
BARE_BUILD_PY = """import re, sys
open(sys.argv[2], "w").write(re.sub(r"/[*].*?[*]/", "", open(sys.argv[1]).read()))
"""


def tune(p, **search):
    """Override block constants in the project's local.json, as a user would for this machine."""
    path = p.root / ".decomp" / "local.json"
    search.setdefault("background", 0)  # a test that wants a search to go on in the background asks for it
    path.write_text(json.dumps(dict(json.loads(path.read_text()), search=search)))


def wide(n, alternatives=("int WRONG_{c}0;", "int WRONG_{c}1; int WRONG_{c}2;")):
    """A template of n choice points that never matches: with two alternatives each, 2**n candidates."""
    return MARK + "int f(void) { int WRONG_now; " + " ".join(
        "PERM_GENERAL(" + ", ".join(a.format(c=chr(97 + i)) for a in alternatives) + ")" for i in range(n)) + " return 1; }\n"


def test_search_runs_as_many_compiles_at_once_as_it_has_workers(base):
    folder = Path(base) / "peak"
    build = PY + f' "{{tools}}/peak_build.py" "{{source}}" "{{obj}}" "{folder.as_posix()}"'
    p = search_project(base, config={"build": build}, files={"tools/peak_build.py": PEAK_BUILD_PY})
    tune(p, workers=3)
    r, out = search(p, wide(3))
    expect(out is not None and out["end"] == "exhausted" and out["counts"]["compiled"] == 8, "all 8 candidates are built", r)
    peak = max(int(x) for x in (folder / "peak.log").read_text().split())
    expect(peak == 3 and out["counts"]["workers"] == 3, f"3 workers should build 3 at once, the peak was {peak}", r)
    expect(out["counts"]["shell"] == 0, "an adapter with no shell feature starts without the shell", r)
    expect(out["best"] == {"code": "A0 B0 C0", "differ_bytes": 8}, "the best is the same whatever the workers' order", r)


def test_search_block_ends_at_an_overridden_deadline(base):
    p = search_project(base)
    tune(p, workers=2, deadline_s=1)
    r, out = search(p, wide(10))
    expect(out is not None and out["end"] == "deadline", f"the block should end on its deadline: {out}", r)
    c = out["counts"]
    expect(1.0 <= c["wall_s"] < 6.0, f"the block ran {c['wall_s']} s on a 1 s deadline", r)
    expect(0 < c["compiled"] < c["space"] == 1024, "it stopped with candidates left", r)


def test_search_block_aborts_when_most_early_candidates_fail_to_build(base):
    p = search_project(base)
    tune(p, workers=2)
    r, out = search(p, wide(3, ("int WRONG_{c};", "SYNTAX_ERROR {c}1;", "SYNTAX_ERROR {c}2;", "SYNTAX_ERROR {c}3;")))
    expect(out is not None and out["end"] == "abort-buildfail", f"3 of the first 4 builds fail: {out}", r)
    c = out["counts"]
    expect(c["build_fail"] >= 3 and c["compiled"] < c["space"] == 64, "the block ends long before the space does", r)
    expect(out["best"] == {"code": "A0 B0 C0", "differ_bytes": 8}, "the candidate that built is still the best", r)


def test_search_block_is_exhausted_when_its_candidates_are_mostly_repeats(base):
    p = search_project(base)
    tune(p, workers=1, repeat_window=10)
    r, out = search(p, wide(3, ("int WRONG_same;",) * 5))
    expect(out is not None and out["end"] == "exhausted", f"every candidate has one source: {out}", r)
    c = out["counts"]
    expect(c["compiled"] == 1 and c["src_dedupe_hits"] == 10 and c["space"] == 125,
           f"one build, then a window of 10 repeats ends the block: {c}", r)


def test_search_block_ends_on_a_plateau(base):
    p = search_project(base, config={"build": PY + ' "{tools}/bare_build.py" "{source}" "{obj}"'},
                       files={"tools/bare_build.py": BARE_BUILD_PY})
    tune(p, workers=1, plateau_compiles=6)
    r, out = search(p, wide(8, ("/* {c}0 */", "/* {c}1 */")))
    expect(out is not None and out["end"] == "plateau", f"no candidate brings a new object or score: {out}", r)
    c = out["counts"]
    expect(c["compiled"] == 7 and c["unique_objects"] == 1 and c["space"] == 256,
           f"the first build, then 6 with nothing new: {c}", r)


def test_search_kills_a_hung_compile_with_its_grandchild_as_a_build_fail(base):
    beat = Path(base) / "beat"
    build = PY + f' "{{tools}}/hang_build.py" "{{source}}" "{{obj}}" "{beat.as_posix()}"'
    p = search_project(base, config={"build": build}, files={"tools/hang_build.py": HANG_BUILD_PY})
    tune(p, workers=1, hang_floor_s=2, hang_start_s=10)
    r, out = search(p, MARK + "int f(void) { PERM_GENERAL(int WRONG_a;, int WRONG_b; int WRONG_c;, int HANG;) return 1; }\n")
    expect(out is not None and out["end"] == "exhausted", f"the block should outlive the hang: {out}", r)
    c = out["counts"]
    expect(c["killed"] == 1 and c["build_fail"] == 1 and c["compiled"] == 3, f"the hang is one killed build-fail: {c}", r)
    expect(out["best"] == {"code": "A0", "differ_bytes": 2}, "the other candidates are scored", r)
    expect(beat.exists() and beat.stat().st_size > 0, "the grandchild should have started")
    size = beat.stat().st_size
    time.sleep(0.6)
    expect(beat.stat().st_size == size, "the grandchild should be dead: its heartbeat still grows")


# A fake compiler that takes a second, so a block's first builds end after a half-second deadline.
# It hangs on a candidate holding HANG.
SLOW_BUILD_PY = """import sys, time
text = open(sys.argv[1]).read()
time.sleep(30 if "HANG" in text else 1)
open(sys.argv[2], "w").write(text)
"""


def slow_project(base, **constants):
    """A search project whose 2 workers are both still on their first build when the block's deadline comes."""
    build = PY + ' "{tools}/slow_build.py" "{source}" "{obj}"'
    p = search_project(base, config={"build": build}, files={"tools/slow_build.py": SLOW_BUILD_PY})
    tune(p, **dict({"workers": 2, "deadline_s": 0.5}, **constants))
    return p


def test_search_block_at_its_deadline_finishes_a_last_pass_of_its_workers(base):
    p = slow_project(base, ceiling_s=30, background=1)
    try:
        r, out = search(p, wide(2))  # 4 candidates: 2 are out at the deadline, 2 are left for 2 workers
        expect(out is not None and out["end"] == "exhausted", f"the last 2 candidates are built: {out}", r)
        expect(out["counts"]["compiled"] == out["counts"]["space"] == 4, f"every candidate is built: {out['counts']}", r)
        expect("continues_s" not in out and not background_folder(p).exists(),
               f"an exhausted space leaves no background search: {out}", r)
    finally:
        stop_background(p)


def test_search_block_at_its_deadline_ends_there_with_more_candidates_left_than_workers(base):
    p = slow_project(base)
    r, out = search(p, wide(3))  # 8 candidates: 6 are left for 2 workers
    expect(out is not None and out["end"] == "deadline", f"the block should end on its deadline: {out}", r)
    expect(out["counts"]["compiled"] == 2 and out["counts"]["space"] == 8, f"only the first 2 are built: {out['counts']}", r)


def test_search_kills_a_hung_compile_in_a_deadline_blocks_last_pass(base):
    p = slow_project(base, hang_floor_s=2, hang_start_s=4)
    began = time.time()
    r, out = search(p, MARK + "int f(void) { PERM_GENERAL(int WRONG_a;, int WRONG_b; int WRONG_c;, int HANG;) return 1; }\n")
    took = time.time() - began
    expect(out is not None and out["end"] == "exhausted", f"the block should outlive the hang: {out}", r)
    c = out["counts"]
    expect(c["killed"] == 1 and c["build_fail"] == 1 and c["compiled"] == 3, f"the hang is one killed build-fail: {c}", r)
    expect(took < 25, f"the hung compile is killed, not waited for: the call took {took:.1f} s", r)


def test_search_falls_back_to_the_shell_for_an_adapter_that_needs_it(base):
    p = search_project(base, config={"build": "cd . && " + SEARCH_CONFIG["build"]})
    r, out = search(p, MATCHING)
    expect(out is not None and out["end"] == "match" and out["counts"]["build_fail"] == 0,
           f"a build adapter using && should still build: {out}", r)
    expect(out["counts"]["shell"] > 0, "it ran through the shell", r)


def test_search_refuses_an_unknown_override_in_local_json(base):
    p = search_project(base)
    tune(p, deadline=1)
    r, out = search(p, MATCHING)
    expect(r.returncode == 1 and out is None and "deadline" in r.stderr and "deadline_s" in r.stderr,
           "a misspelt override is named with the ones that exist", r)


# A fake diff where two alternatives only help together: tag_b2 with tag_d2 takes 6 bytes off, either alone none.
PAIR_DIFF_PY = """import json, sys
text = open(sys.argv[1]).read()
n = 2 * text.count("WRONG") - (6 if "tag_b2" in text and "tag_d2" in text else 0)
open(sys.argv[2], "w").write("report" + chr(10))
print(json.dumps({"match": n == 0, "differ_bytes": n}))
"""


def grid(n, weight=lambda i, a: "", alternatives=3):
    """A template of n choice points whose alternative a of choice point c holds tag_<c><a>, a weight before it, and one WRONG."""
    return in_function(" ".join(
        "PERM_GENERAL(" + ", ".join(f"{weight(i, a)} tag_{chr(97 + i)}{a} WRONG_x".strip() for a in range(alternatives)) + ")"
        for i in range(n)))


def sampled_search(base, template, files=None, config=None, **constants):
    """Search with one worker and a compiler that logs its order. Returns (process, summary, the candidates built, in order)."""
    log = Path(base) / "order.log"
    p = search_project(base, config=config or {},
                       files=dict({"tools/search_build.py": ORDER_BUILD_PY.replace("LOG", repr(str(log)))}, **(files or {})))
    # One worker builds in the order the candidates come. No reference compile and a ceiling far above any run:
    # the budget alone ends the block, and the order log holds candidates only, however slow the machine is.
    tune(p, **dict({"workers": 1, "reference_s": 0, "ceiling_s": 3600}, **constants))
    r, out = search(p, template)
    expect(out is not None, "search should print a summary", r)
    return r, out, log.read_text().splitlines()[-out["counts"]["compiled"]:]


def test_search_samples_in_the_same_order_on_every_run_with_one_seed(base):
    runs = [sampled_search(sub(base, name), grid(6), budget=120, **kw)
            for name, kw in (("a", {}), ("b", {}), ("c", {"seed": 7}))]
    (r, out, first), (_, _, again), (_, _, other) = runs
    c = out["counts"]
    expect(c["space"] == 729 and c["compiled"] == 120 and out["end"] == "deadline", f"the budget ends the block: {out}", r)
    expect(c["sampled"] == 120 - 13 and len(set(first)) == 120, f"13 open the round, the rest are sampled, none twice: {c}", r)
    expect(first == again, "one seed should give one order")
    expect(first[:13] == other[:13] and first != other, "another seed should give another order after the sweep")


def test_search_samples_a_high_likelihood_combination_before_a_low_one(base):
    r, out, order = sampled_search(base, grid(6, lambda i, a: ("%0.3", "%0.6", "%0.1")[a]), budget=120)
    expect(order[13] == " ".join(f"tag_{c}1" for c in "abcdef"),
           f"the likeliest combination should be the first one sampled: {order[13:16]}", r)
    picks = " ".join(order[13:]).split()
    high, low = sum(x.endswith("1") for x in picks), sum(x.endswith("2") for x in picks)
    expect(high > low, f"the likelier alternative should be sampled more: {high} against {low}", r)


def test_search_samples_a_natural_alternative_before_a_steering_one_at_equal_likelihood(base):
    template = grid(6, lambda i, a: ("%0.2", "%0.4", "/* steer: pin it */ %0.4")[a])
    r, out, order = sampled_search(base, template, config={"fakematch": "allowed"}, budget=60)
    natural, steering = (" ".join(f"tag_{c}{a}" for c in "abcdef") for a in (1, 2))
    expect(order[13] == natural, f"the first combination sampled should be the natural one: {order[13]}", r)
    expect(steering not in order or order.index(steering) > 13, "the steering combination comes after it", r)
    singles = [x for line in order[1:13] for x in line.split() if not x.endswith("0")]
    expect([x[-1] for x in singles] == ["1"] * 6 + ["2"] * 6, f"the sweep tries the natural alternatives first: {singles}", r)


def test_search_finds_a_pair_that_only_helps_together_against_the_priors(base):
    away = grid(6, lambda i, a: "%0.02" if a == 2 and i in (1, 3) else "%0.49")
    r, out, order = sampled_search(base, away, files={"tools/search_diff.py": PAIR_DIFF_PY}, budget=120)
    code = out["best"]["code"].split()
    expect(out["best"]["differ_bytes"] == 6 and "B2" in code and "D2" in code, f"the best should hold the pair: {out['best']}", r)
    expect(out["effects"] == [], f"neither alternative helps alone: {out['effects']}", r)
    expect(out.get("pairs") and out["pairs"][0].startswith("B2+D2: -"), f"the summary should name the pair first: {out.get('pairs')}", r)
    expect(len(out["pairs"]) <= 3, "at most three pairs are named", r)


def test_search_with_a_budget_of_tens_of_compiles_covers_every_pair_of_alternatives(base):
    weights = (0.5, 0.3, 0.2)
    r, out, order = sampled_search(base, grid(5, lambda i, a: f"%{weights[a]}"), budget=40)
    c = out["counts"]
    opening = 11 + c["pairwise"]
    expect(c["space"] == 243 and c["compiled"] == 40 and 0 < c["pairwise"] <= 29, f"the covering sample fits the budget: {c}", r)
    held = {(x, y) for line in order[:opening] for x, y in itertools.combinations(line.split(), 2)}
    expect(len(held) == 10 * 9, f"the sweep and the sample should hold all 90 pairs, they hold {len(held)}", r)
    prior = [math.prod(weights[int(x[-1])] for x in line.split()) for line in order[11:opening]]
    expect(prior == sorted(prior, reverse=True), f"the sample is tried likeliest first: {prior}", r)


def test_search_makes_a_fifth_of_its_sampled_picks_exploratory(base):
    r, out, order = sampled_search(base, grid(6, lambda i, a: ("%0.3", "%0.6", "%0.1")[a]), budget=150)
    c = out["counts"]
    expect(c["sampled"] == 150 - 13 and c["pairwise"] == 0, f"a budget of 150 samples without the covering opening: {c}", r)
    expect(c["explored"] >= 0.2 * c["sampled"], f"{c['explored']} of {c['sampled']} picks were exploratory", r)
    top = " ".join(f"tag_{x}1" for x in "abcdef")
    expect(top not in order[14:], "no later pick repeats the best-ranked candidate", r)


def test_search_tries_first_the_alternative_written_as_the_closest_solved_function_is(base):
    other = "u0002-00402000"
    files = {"expected/00401000.bin": "abcdefgh\n", "expected/00402000.bin": "abcdefgx\n",
             "src/u0002.c": f"// @decomp {other}\nint g(int n) {{ int k = 0; while (k < n) k++; return k; }}\n",
             f"tickets/u0002/{other}.md": ticket_text(other, "0x00402000", "src/u0002.c", "integrated"),
             "ledger/matches.jsonl": matches_ledger(other)}
    r, out, order = sampled_search(base, LOOP_SPELLINGS, files=files)
    expect([line.split()[1] for line in order] == ["tag_base", "tag_while", "tag_for"],
           f"the spelling the solved function uses should be tried before the other: {order}", r)


# Read by every Python the tool starts: it writes down each ticket file that is opened.
TICKET_READS_PY = """import os, sys
def _hook(event, args):
    if event == "open" and args:
        path = str(args[0]).replace(os.sep, "/")
        if "/tickets/" in path and path.endswith(".md"):
            with open(os.environ["TICKET_READS"], "a") as f:
                f.write(path.rsplit("/", 1)[1][:-3] + chr(10))
sys.addaudithook(_hook)
"""
LOOP_SPELLINGS = in_function("int tag_a; PERM_GENERAL(tag_base = WRONG_x;, for (; tag_for < WRONG_n;) WRONG_k++;, "
                             "while (tag_while < WRONG_n) WRONG_k++;)")
WHILE_LOOP = "int g(int n) { int k = 0; while (k < n) k++; return k; }\n"


def matches_ledger(*tids):
    """The matches ledger as `audit pass` leaves it for these tickets."""
    return "".join(json.dumps({"ticket": tid, "unix": 1789000000, "attempt": f"{tid}-a001", "model": "m", "size": 37,
                               "auditor": "a1"}, sort_keys=True) + "\n" for tid in tids)


def solved_ticket(n, status="integrated", source=WHILE_LOOP, expected="abcdefgx\n"):
    """The files of one more ticket, u<n>, close to the project's own: its ticket, its unit and its expected bytes."""
    tid = f"u{n:04d}-{0x00400000 + n * 0x1000:08x}"
    files = {f"tickets/u{n:04d}/{tid}.md": ticket_text(tid, f"0x{tid.split('-')[1]}", f"src/u{n:04d}.c", status),
             f"src/u{n:04d}.c": f"// @decomp {tid}\n{source}"}
    if expected is not None:
        files[f"expected/{tid.split('-')[1]}.bin"] = expected
    return tid, files


def ticket_reads(base, files):
    """Search LOOP_SPELLINGS in a project of `files`. Returns (process, the candidates built in order, the ticket files read)."""
    base = Path(base)
    hook, reads, log = base / "hook", base / "reads.log", base / "order.log"
    hook.mkdir()
    (hook / "sitecustomize.py").write_text(TICKET_READS_PY, encoding="utf-8")
    files = dict({"expected/00401000.bin": "abcdefgh\n",
                  "tools/search_build.py": ORDER_BUILD_PY.replace("LOG", repr(str(log)))}, **files)
    p = search_project(base, files=files)
    tune(p, workers=1)
    template = base / "template.c"
    template.write_text(LOOP_SPELLINGS, encoding="utf-8")
    r = p.run("search", TID, str(template), env={"PYTHONPATH": str(hook), "TICKET_READS": str(reads)})
    expect(r.returncode == 0, "search should pass", r)
    order = [line.split()[1] for line in log.read_text().splitlines()[-3:]]
    return r, order, (reads.read_text().split() if reads.exists() else [])


def test_search_reads_no_more_ticket_files_however_many_tickets_are_open(base):
    counts = {}
    for extra in (0, 40):
        files, solved = {}, []
        for n in (2, 3):
            tid, more = solved_ticket(n)
            solved.append(tid)
            files.update(more)
        for n in range(4, 4 + extra):
            files.update(solved_ticket(n, status="open")[1])
        files["ledger/matches.jsonl"] = matches_ledger(*solved)
        r, order, reads = ticket_reads(sub(base, f"open{extra}"), files)
        expect(order == ["tag_base", "tag_while", "tag_for"], f"the bonus should hold with {extra} open tickets: {order}", r)
        expect(set(reads) == {TID, *solved}, f"only the ticket and the matched ones are read: {sorted(set(reads))}", r)
        counts[extra] = len(reads)
    expect(counts[0] == counts[40], f"the ticket files read should not grow with the open tickets: {counts}")


def test_search_leaves_out_a_matched_ticket_it_cannot_read(base):
    gone, files = solved_ticket(2)
    del files[f"tickets/u0002/{gone}.md"]
    bare, more = solved_ticket(3, expected=None)
    files.update(more)
    regressed, more = solved_ticket(4, status="regressed")
    files.update(more)
    files["ledger/matches.jsonl"] = matches_ledger(gone, bare, regressed)
    r, order, reads = ticket_reads(base, files)
    expect(order == ["tag_base", "tag_for", "tag_while"], f"no function is left to give a bonus: {order}", r)


def test_search_reads_no_other_ticket_in_a_project_without_a_match(base):
    files = {}
    for n, status in ((2, "open"), (3, "claimed"), (4, "integrated")):  # the last was never recorded as a match
        files.update(solved_ticket(n, status=status)[1])
    r, order, reads = ticket_reads(base, files)
    expect(order == ["tag_base", "tag_for", "tag_while"], f"no match gives no bonus: {order}", r)
    expect(set(reads) == {TID}, f"only the ticket searched is read: {sorted(set(reads))}", r)


def similar_reads(base, files, *args):
    """Run `similar` on the project's own ticket in a project of `files`. Returns (process, the ticket files read)."""
    base = Path(base)
    hook, reads = base / "hook", base / "reads.log"
    hook.mkdir()
    (hook / "sitecustomize.py").write_text(TICKET_READS_PY, encoding="utf-8")
    p = Project(base, files=dict({"expected/00401000.bin": "abcdefgh\n"}, **files))
    r = p.run("similar", TID, *args, env={"PYTHONPATH": str(hook), "TICKET_READS": str(reads)})
    return r, (reads.read_text().split() if reads.exists() else [])


def test_similar_reads_no_more_ticket_files_however_many_tickets_are_open(base):
    counts = {}
    for extra in (0, 40):
        files, solved = {}, []
        for n in (2, 3):
            tid, more = solved_ticket(n)
            solved.append(tid)
            files.update(more)
        for n in range(4, 4 + extra):
            files.update(solved_ticket(n, status="open")[1])
        files["ledger/matches.jsonl"] = matches_ledger(*solved)
        r, reads = similar_reads(sub(base, f"open{extra}"), files)
        got = [l.split()[1] for l in r.stdout.splitlines()]
        expect(r.returncode == 0 and sorted(got) == sorted(solved), f"the matched tickets are listed: {got}", r)
        expect(set(reads) == {TID, *solved}, f"only the ticket and the matched ones are read: {sorted(set(reads))}", r)
        counts[extra] = len(reads)
    expect(counts[0] == counts[40], f"the ticket files read should not grow with the open tickets: {counts}")


def test_similar_leaves_out_a_matched_ticket_it_cannot_read(base):
    gone, files = solved_ticket(2)
    del files[f"tickets/u0002/{gone}.md"]
    bare, more = solved_ticket(3, expected=None)
    files.update(more)
    regressed, more = solved_ticket(4, status="regressed")
    files.update(more)
    good, more = solved_ticket(5)
    files.update(more)
    files["ledger/matches.jsonl"] = matches_ledger(gone, bare, regressed, good)
    r, reads = similar_reads(base, files)
    got = [l.split()[1] for l in r.stdout.splitlines()]
    expect(r.returncode == 0 and got == [good], f"only the readable matched ticket is listed: {got}", r)


def test_similar_reads_no_other_ticket_in_a_project_without_a_match(base):
    files = {}
    for n, status in ((2, "open"), (3, "claimed"), (4, "integrated")):  # the last was never recorded as a match
        files.update(solved_ticket(n, status=status)[1])
    r, reads = similar_reads(base, files)
    expect(r.returncode == 0 and r.stdout.strip() == "", "no match prints nothing and passes", r)
    expect(set(reads) == {TID}, f"only the ticket asked about is read: {sorted(set(reads))}", r)


def test_similar_prints_nothing_for_a_ticket_without_expected_bytes(base):
    tid, files = solved_ticket(2)
    files["ledger/matches.jsonl"] = matches_ledger(tid)
    p = Project(base, files=files)
    r = p.run("similar", TID)
    expect(r.returncode == 0 and r.stdout.strip() == "", "no expected bytes prints nothing and passes", r)


def test_similar_and_search_favour_the_same_function(base):
    near, files = solved_ticket(2)
    far, more = solved_ticket(3, source="int h(int n) { return n; }\n", expected="zzzzzzzz\n")
    files.update(more)
    files["ledger/matches.jsonl"] = matches_ledger(near, far)
    r, order, _ = ticket_reads(sub(base, "search"), files)
    expect(order == ["tag_base", "tag_while", "tag_for"], f"search favours the near function's spelling: {order}", r)
    r, _ = similar_reads(sub(base, "similar"), files, "--n", "1")
    got = [l.split()[1] for l in r.stdout.splitlines()]
    expect(got == [near], f"similar names the same function: {got}", r)


def test_search_favours_the_function_closest_with_the_address_operands_masked(base):
    near, files = solved_ticket(2, expected=None)
    far, more = solved_ticket(3, source="int h(int n) { int k = 0; for (; k < n;) k++; return k; }\n", expected=None)
    files.update(more)
    # By raw bytes the function with the other spelling is the closer one.
    expected = {TID: four_references(CODES, TARGETS), near: four_references(CODES, OTHER_TARGETS),
                far: four_references(RECODED, TARGETS)}
    listing = [{"address": f"0x{tid.split('-')[1]}", "size": 37, "unit": tid.split("-")[0], "scope": "in"}
               for tid in expected]
    log = Path(base) / "order.log"
    files.update({"inventory.json": json.dumps({"units": [], "functions": listing}), "tools/refs.py": REFS_ADAPTER,
                  "ledger/matches.jsonl": matches_ledger(near, far),
                  "tools/search_build.py": ORDER_BUILD_PY.replace("LOG", repr(str(log)))})
    p = search_project(base, config={"reference": REFS_CMD}, files=files)
    (p.root / "expected").mkdir(exist_ok=True)
    for tid, data in expected.items():
        (p.root / "expected" / f"{tid.split('-')[1]}.bin").write_bytes(data)
    tune(p, workers=1)
    r, out = search(p, LOOP_SPELLINGS)
    expect(out is not None, "search should print a summary", r)
    order = [line.split()[1] for line in log.read_text().splitlines()[-3:]]
    expect(order == ["tag_base", "tag_while", "tag_for"],
           f"the spelling of the same code at other addresses is tried first: {order}", r)


# ---------- template search: the machine-wide slot pool ----------

def peak_project(base, folder, **search):
    """A search project whose fake compiler logs how many of itself run at once into `folder`."""
    build = PY + f' "{{tools}}/peak_build.py" "{{source}}" "{{obj}}" "{Path(folder).as_posix()}"'
    p = search_project(base, config={"build": build}, files={"tools/peak_build.py": PEAK_BUILD_PY})
    tune(p, **search)
    return p


def peak_of(folder):
    return max(int(x) for x in (Path(folder) / "peak.log").read_text().split())


def slot_folder(p):
    d = p.root / ".decomp" / "slots"
    d.mkdir(exist_ok=True)
    return d


def writer(p, name, age):
    """Leave another writer's heartbeat in the pool, last beaten `age` seconds ago (below zero: it stays fresh)."""
    beat = slot_folder(p) / f"{name}.writer"
    beat.write_text(name)
    os.utime(beat, (time.time() - age,) * 2)
    return beat


def hold_slot(p, index, name):
    slot = slot_folder(p) / f"{index}.slot"
    slot.write_text(name)
    return slot


def test_two_concurrent_searches_never_compile_more_at_once_than_the_pool_has_slots(base):
    import threading
    folder = Path(base) / "peak"
    one = peak_project(sub(base, "one"), folder, workers=3, slots=2, slot_heartbeat_s=0.2)
    two = peak_project(sub(base, "two"), folder)
    shared = {"DECOMP_LOCAL": str(one.root / ".decomp")}  # one machine folder: its settings and its pool
    got = {}

    def run(name, p):
        path = p.base / "template.c"
        path.write_text(wide(2), encoding="utf-8")
        got[name] = p.run("search", TID, str(path), env=shared)

    threads = [threading.Thread(target=run, args=a) for a in (("one", one), ("two", two))]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    outs = []
    for name in ("one", "two"):
        expect(got[name].returncode == 0 and got[name].stdout, f"search {name} should finish", got[name])
        outs.append(json.loads(got[name].stdout.splitlines()[0]))
    for out in outs:
        c = out["counts"]
        expect(out["end"] == "exhausted" and c["compiled"] == 4, f"every candidate is built: {out}")
        expect(c["workers"] == 3 and c["slots"] == 2, f"3 workers each, on a pool of 2 slots: {c}")
    expect(max(o["counts"]["writers_active"] for o in outs) == 2, f"the later search should count both writers: {outs}")
    expect(peak_of(folder) == 2, f"6 workers on 2 slots should build 2 at once, the peak was {peak_of(folder)}")
    left = sorted(f.name for f in slot_folder(one).iterdir())
    expect(left == [], f"both searches should leave the pool empty: {left}")


def test_search_reclaims_the_slots_of_a_holder_whose_heartbeat_is_stale(base):
    folder = Path(base) / "peak"
    p = peak_project(base, folder, workers=3, slots=2)
    beat = writer(p, "111-dead", 3600)
    hold_slot(p, 0, "111-dead")
    hold_slot(p, 1, "222-beef")  # a holder with no heartbeat at all
    r, out = search(p, wide(2))
    expect(out is not None and out["end"] == "exhausted" and out["counts"]["compiled"] == 4,
           f"the search should build on the reclaimed slots: {out}", r)
    c = out["counts"]
    expect(c["slots_reclaimed"] == 2 and c["writers_active"] == 1, f"both stale slots are reclaimed: {c}", r)
    expect(peak_of(folder) == 2, f"both slots should be in use again, the peak was {peak_of(folder)}", r)
    expect(not beat.exists(), "the stale heartbeat should be cleared away")


def test_search_leaves_the_slot_of_a_holder_whose_heartbeat_is_fresh(base):
    folder = Path(base) / "peak"
    p = peak_project(base, folder, workers=3, slots=2)
    writer(p, "333-cafe", -3600)
    slot = hold_slot(p, 1, "333-cafe")
    r, out = search(p, wide(2))
    expect(out is not None and out["end"] == "exhausted" and out["counts"]["compiled"] == 4,
           f"the search should build on the slot that is free: {out}", r)
    c = out["counts"]
    expect(c["slots_reclaimed"] == 0 and c["writers_active"] == 2, f"a live holder keeps its slot: {c}", r)
    expect(peak_of(folder) == 1, f"one free slot builds one at a time, the peak was {peak_of(folder)}", r)
    expect(slot.read_text() == "333-cafe", "the live holder's slot is untouched")


def test_search_starts_with_the_cores_divided_by_the_active_writers(base):
    p = search_project(base)
    tune(p, cores=8)
    r, out = search(p, wide(4))
    c = out["counts"] if out else {}
    expect(c.get("workers") == 8 and c.get("slots") == 8 and c.get("writers_active") == 1,
           f"one writer on 8 cores starts 8 workers: {c}", r)
    writer(p, "111-dead", 3600)  # stale: not an active writer
    writer(p, "333-cafe", -3600)
    r, out = search(p, wide(4))
    c = out["counts"] if out else {}
    expect(c.get("workers") == 4 and c.get("writers_active") == 2, f"two writers on 8 cores start 4 workers each: {c}", r)
    writer(p, "444-f00d", -3600)
    r, out = search(p, wide(4))
    c = out["counts"] if out else {}
    expect(c.get("workers") == 2 and c.get("writers_active") == 3, f"three writers on 8 cores start 2 workers each: {c}", r)
    tune(p, cores=8, workers=5)
    r, out = search(p, wide(4))
    expect(out is not None and out["counts"]["workers"] == 5, f"a set worker count is kept: {out}", r)


def search_beside_a_newcomer(p, template):
    """Search while a second foreground search joins the pool after this one did. Returns (process, summary)."""
    import threading
    got = {}
    runner = threading.Thread(target=lambda: got.update(done=search(p, template)))
    runner.start()
    wait_for(lambda: any(f.name != "555-new.writer" for f in slot_folder(p).glob("*.writer")), 30)
    writer(p, "555-new", -3600)  # fresh for the rest of the case
    runner.join()
    return got["done"]


def newcomer_project(base, **search_settings):
    """4 cores, a compiler that takes 0.3 s, and a heartbeat every second: the block outlasts the first one."""
    build = PY + ' "{tools}/wait_build.py" "{source}" "{obj}" "{tools}/built.log"'
    p = search_project(base, config={"build": build}, files={"tools/wait_build.py": WAIT_BUILD_PY})
    tune(p, **dict({"cores": 4, "slot_heartbeat_s": 1.0}, **search_settings))
    return p


def test_search_counts_the_writers_again_at_its_first_heartbeat_and_cuts_its_workers(base):
    p = newcomer_project(base)
    r, out = search_beside_a_newcomer(p, wide(5))
    c = out["counts"] if out else {}
    expect(c.get("writers_active") == 2 and c.get("workers") == 2,
           f"a writer that joined after this search counts, and 4 cores start 2 workers each: {c}", r)
    rec = perf_log(p)[-1]
    expect(rec["kind"] == "block" and rec["writers_active"] == 2, f"the block record holds the corrected count: {rec}", r)


def test_search_with_a_fixed_worker_count_corrects_only_its_writer_count(base):
    p = newcomer_project(base, workers=3)
    r, out = search_beside_a_newcomer(p, wide(5))
    c = out["counts"] if out else {}
    expect(c.get("writers_active") == 2 and c.get("workers") == 3, f"a set worker count is kept: {c}", r)


def test_core_count_falls_back_to_the_logical_count_when_the_platform_call_fails(base):
    # The one case that reaches into the tool: no command line can make the platform's call fail.
    import importlib.util
    kept, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec = importlib.util.spec_from_file_location("decomp_tool", TOOL)
        tool = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tool)
    finally:
        sys.dont_write_bytecode = kept
    logical = os.cpu_count()
    expect(1 <= tool.cores() <= logical, f"the physical count is {tool.cores()} of {logical} logical cores")

    def fails():
        raise OSError("no such call")
    tool.physical_core_call = fails
    expect(tool.cores() == logical, f"a failing call should give the logical count: {tool.cores()}")
    tool.physical_core_call = lambda: 0
    expect(tool.cores() == logical, f"a call that counts nothing should give the logical count: {tool.cores()}")


PERF_FIELDS = {"unix", "ticket", "round", "block", "wall_s", "call_s", "collect_s", "workers_min", "workers_max", "workers_end", "expanded",
               "compiled", "unique_objects", "build_fail", "killed", "src_dedupe_hits", "t_compile_p50_ms",
               "t_compile_p95_ms", "t_ref_ms", "stage_ms", "idle_frac", "best_score_start", "best_score_end",
               "t_to_best_s", "end_reason", "model_latency_s", "writers_active"}


def perf_log(p):
    f = p.root / ".decomp" / "perf.jsonl"
    return [json.loads(x) for x in f.read_text().splitlines()] if f.exists() else []


def fresh(p, template):
    """Search with the result cache emptied, so the block compiles. Returns (process, summary)."""
    (p.root / ".decomp" / "search-cache.json").unlink(missing_ok=True)
    return search(p, template)


def seed_perf(p, n, **fields):
    """Append n block records of the last record's compiler and unit, as an earlier machine history, each with the
    given fields. A `unit` among them makes it another unit's history."""
    last = perf_log(p)[-1]
    base = {"kind": "block", "compiler": last["compiler"], "unit": last["unit"], "ticket": "other",
            "compiled": 1000000, "wall_s": 1.0, "workers_end": 1,
            "t_compile_p50_ms": 10, "t_compile_p95_ms": 12, "idle_frac": 0.0, "stage_ms": {"compile": 1000, "score": 1},
            "flags": [], "shown": []}
    with (p.root / ".decomp" / "perf.jsonl").open("a") as f:
        for _ in range(n):
            f.write(json.dumps(dict(base, **fields)) + "\n")


def test_search_writes_one_record_per_block_and_one_per_calibration(base):
    p = search_project(base)
    tune(p, workers=2)
    r, out = search(p, NEVER)
    expect(out is not None, "the round should run", r)
    got = perf_log(p)
    expect([x["kind"] for x in got] == ["calibration"] * 4 + ["block"] and [x.get("probe") for x in got[:4]]
           == [None, "single-function", "batching", "resolved-compiler"],
           f"a cold cache calibrates once (the double compile, then one record per probe), then one block: {got}", r)
    rec = got[4]
    expect(PERF_FIELDS <= set(rec), f"the block record lacks {PERF_FIELDS - set(rec)}", r)
    expect(rec["ticket"] == TID and rec["round"] == 1 and rec["block"] == 1 and rec["workers_end"] == 2, f"identity: {rec}", r)
    expect(rec["compiled"] == out["counts"]["compiled"] and rec["end_reason"] == "exhausted", f"counts and end: {rec}", r)
    expect(rec["best_score_end"] == 4 and set(rec["stage_ms"]) == {"write", "compile", "compare", "expand", "score"},
           f"the end score and the five stages: {rec}", r)
    expect(0.0 <= rec["idle_frac"] <= 1.0 and rec["t_compile_p95_ms"] >= rec["t_compile_p50_ms"] > 0, f"timings: {rec}", r)
    probes = sum(x["wall_s"] for x in got[:4])
    expect(probes > 0 and rec["call_s"] >= rec["wall_s"] + probes - 0.02,
           f"call_s covers the calibration ({probes} s) and the block: {rec}", r)
    c = out["counts"]
    expect(c["call_s"] >= rec["call_s"] and c["call_s"] >= c["wall_s"] + probes - 0.02,
           f"the summary's call_s covers the whole call: {c}", r)
    r, out = search(p, NEVER)
    expect(out["counts"]["call_s"] >= out["counts"]["wall_s"], f"call_s is no smaller than wall_s: {out['counts']}", r)
    got = perf_log(p)
    expect([x["kind"] for x in got[4:]] == ["block", "block"] and got[5]["round"] == 1 and got[5]["repeat"] is True
           and got[5]["block"] == 2, f"a warm cache adds one block record (a repeat) and no calibration: {got}", r)


def test_search_perf_log_is_never_committed(base):
    p = search_project(base)
    r, out = search(p, NEVER)
    expect(perf_log(p), "the round should log", r)
    tracked = subprocess.run(["git", "ls-files"], cwd=p.root, capture_output=True, text=True).stdout
    status = subprocess.run(["git", "status", "--porcelain"], cwd=p.root, capture_output=True, text=True).stdout
    expect("perf.jsonl" not in tracked and "perf.jsonl" not in status, f"the log stays out of git: {status}", r)


def test_search_raises_slow_compile_for_a_block_30_percent_slower_per_worker(base):
    p = search_project(base)
    tune(p, workers=1)
    search(p, NEVER)
    seed_perf(p, 3)  # 1,000,000 compiles per worker-second
    r, out = fresh(p, NEVER)
    rec = perf_log(p)[-1]
    expect("slow-compile" in rec["flags"], f"a block far below the median should raise slow-compile: {rec}", r)
    seed_perf(p, 3, compiled=1, wall_s=1000.0)  # a median so slow the next block is faster than it
    fresh(p, NEVER)
    expect("slow-compile" not in perf_log(p)[-1]["flags"], "a block faster than the median raises nothing", r)


def unrounded(value):
    """The numbers of a record (nested ones too) that differ from themselves rounded to 3 places."""
    if isinstance(value, dict):
        return [x for v in value.values() for x in unrounded(v)]
    return [value] if isinstance(value, float) and round(value, 3) != value else []


def test_search_writes_every_number_of_a_block_record_rounded(base):
    p = search_project(base)
    tune(p, workers=2)
    for _ in range(3):  # an even count of compile times: the median is the mean of two rounded values
        r, out = fresh(p, wide(3))
        rec = perf_log(p)[-1]
        expect(rec["kind"] == "block" and rec["compiled"] % 2 == 0, f"a block with an even count of compiles: {rec}", r)
        expect(unrounded(rec) == [], f"every number is rounded to 3 places: {unrounded(rec)} in {rec}", r)


HANG_TEMPLATE = MARK + "int f(void) { PERM_GENERAL(int WRONG_a;, int WRONG_b; int WRONG_c;, int HANG;) return 1; }\n"


def hang_project(base):
    beat = Path(base) / "beat"
    build = PY + f' "{{tools}}/hang_build.py" "{{source}}" "{{obj}}" "{beat.as_posix()}"'
    p = search_project(base, config={"build": build}, files={"tools/hang_build.py": HANG_BUILD_PY})
    tune(p, workers=1, hang_floor_s=2, hang_start_s=10)
    return p


def test_search_raises_no_slow_compile_for_a_block_that_killed_a_hung_compile(base):
    p = hang_project(base)
    r, out = search(p, wide(2))
    seed_perf(p, 3)  # 1,000,000 compiles per worker-second
    r, out = fresh(p, wide(2))
    expect("slow-compile" in perf_log(p)[-1]["flags"], f"a block without a kill raises it: {perf_log(p)[-1]}", r)
    r, out = fresh(p, HANG_TEMPLATE)
    rec = perf_log(p)[-1]
    expect(rec["killed"] == 1 and rec["compiled"] >= 2, f"the block killed the hang and measured: {rec}", r)
    expect("slow-compile" not in rec["flags"], f"a block that killed a compile raises no slow-compile: {rec}", r)
    seed_perf(p, 4, killed=1, compiled=1, wall_s=1000000.0)  # more such blocks than fast ones would pull the median down
    r, out = fresh(p, wide(2))
    expect("slow-compile" in perf_log(p)[-1]["flags"], f"the rate of a block with a kill is left out of the median: {perf_log(p)[-1]}", r)


def test_search_passes_over_a_block_with_a_kill_in_a_slow_compile_streak(base):
    p = search_project(base)
    tune(p, workers=1)
    search(p, NEVER)
    seed_perf(p, 12)
    seed_perf(p, 2, flags=["slow-compile"])
    seed_perf(p, 1, killed=2, flags=[])  # a hang says nothing about speed: it neither adds nor ends the streak
    r, out = fresh(p, NEVER)
    got = [n for n in out.get("notice", []) if n.startswith("slow-compile")]
    expect(len(got) == 1 and got[0].startswith("slow-compile in 3 blocks in a row of this unit"),
           f"two flagged blocks, a block with a kill, then a slow block show the notice: {out.get('notice')}", r)


def test_search_shows_a_flag_raised_three_blocks_in_a_row_once(base):
    p = search_project(base)
    tune(p, workers=1)
    search(p, NEVER)
    seed_perf(p, 12)  # enough fast blocks that the slow ones the loop adds leave the median where it is
    notices = []
    for _ in range(5):
        r, out = fresh(p, NEVER)
        notices.append([n for n in out.get("notice", []) if n.startswith("slow-compile")] or None)
    log = perf_log(p)
    log = [x for x in log if x["kind"] == "block"]
    expect(all("slow-compile" in x["flags"] for x in log[-5:]), f"every block is slow: {[x.get('flags') for x in log]}", r)
    expect(notices[0] is None and notices[1] is None, f"a flag raised once or twice is logged, not shown: {notices}", r)
    expect(notices[2] is not None and len(notices[2]) == 1 and notices[2][0].startswith("slow-compile in 3 blocks in a row of this unit")
           and "percent fewer than the median" in notices[2][0] and "blocks of this unit" in notices[2][0]
           and "antivirus" in notices[2][0],
           f"the third in a row is shown with its cost against the unit's history and the user's fix: {notices}", r)
    expect(notices[3] is None and notices[4] is None, f"it is shown once: {notices}", r)
    expect("slow-compile" in log[-3]["shown"] and "slow-compile" not in log[-4]["shown"] + log[-2]["shown"], f"the record says what was shown: {log[-4:]}", r)


OTHER_UNIT = "src/fast.c"  # a unit with no heavy headers, in the seeded history


def test_search_compares_a_block_with_its_own_unit_only(base):
    # Every compile of this unit takes 0.5 s; the history holds another unit's blocks, far faster.
    build = PY + ' "{tools}/wait_build.py" "{source}" "{obj}" "{tools}/built.log"'
    p = search_project(base, config={"build": build}, files={"tools/wait_build.py": WAIT_BUILD_PY.replace("0.3", "0.5")})
    tune(p, workers=1)
    search(p, NEVER)
    seed_perf(p, 8, unit=OTHER_UNIT, t_compile_p50_ms=0.001)
    r, out = fresh(p, NEVER)
    rec = perf_log(p)[-1]
    expect(rec["compiled"] >= 2 and "slow-compile" not in rec["flags"] and "io-jitter" not in rec["flags"],
           f"a slow unit after a fast unit's blocks raises neither flag: {rec}", r)


def test_search_raises_no_slow_compile_before_the_unit_has_enough_blocks(base):
    p = search_project(base)
    tune(p, workers=1)
    search(p, NEVER)  # the unit's first block
    seed_perf(p, 1)  # its second, far faster than the next
    seed_perf(p, 8, unit=OTHER_UNIT)
    r, out = fresh(p, NEVER)
    rec = perf_log(p)[-1]
    expect(rec["compiled"] >= 2 and "slow-compile" not in rec["flags"],
           f"two earlier blocks of the unit are too few, however many another unit has: {rec}", r)


# A fake compiler that takes 2 s over a source that holds a SLOW_ tag and no FAST_ tag, or 5 LATE_ tags.
STARVE_BUILD_PY = SEARCH_BUILD_PY.replace('open(obj, "w")', '''if ("SLOW_" in text and "FAST_" not in text) or text.count("LATE_") >= 5:
    import time
    time.sleep(2)
open(obj, "w")''')
STARVE_FILES = {"tools/search_build.py": STARVE_BUILD_PY}
ONE_SLOW = MARK + ("int f(void) { PERM_GENERAL(int WRONG_a0;, int SLOW_a1; int WRONG_a2;) "
                   "PERM_GENERAL(int WRONG_b0;, int FAST_b1; int WRONG_b2;) return 1; }\n")


def test_search_raises_io_jitter_when_p95_is_far_above_the_blocks_own_median_compile(base):
    p = search_project(base, files=STARVE_FILES)
    tune(p, workers=1)
    search(p, NEVER)
    seed_perf(p, 8, t_compile_p50_ms=1000000)  # a history of compiles far slower than any of this block's
    r, out = fresh(p, ONE_SLOW)  # 4 candidates, one of them 2 s slower than the rest
    rec = perf_log(p)[-1]
    expect("io-jitter" in rec["flags"], f"p95 over 3 times the block's own median raises io-jitter, whatever the history: {rec}", r)


def test_search_raises_scorer_bound_for_a_slow_diff_adapter(base):
    slow_diff = "import time\ntime.sleep(0.3)\n" + SEARCH_DIFF_PY
    p = search_project(base, files={"tools/search_diff.py": slow_diff})
    tune(p, workers=1)
    r, out = search(p, NEVER)
    rec = perf_log(p)[-1]
    stage = rec["stage_ms"]
    expect("scorer-bound" in rec["flags"], f"a diff adapter that takes most of the stage time is flagged: {rec}", r)
    expect(stage["score"] < 0.05 * sum(stage.values()) and stage["compare"] > 0.2 * sum(stage.values()),
           f"the time is the adapter's, not the in-process scoring's: {stage}", r)


def scorer_streak_project(base):
    """A project whose diff adapter is slow, after one block of the unit that raised scorer-bound."""
    p = search_project(base, files={"tools/search_diff.py": "import time\ntime.sleep(0.3)\n" + SEARCH_DIFF_PY})
    tune(p, workers=1)
    search(p, NEVER)
    expect("scorer-bound" in perf_log(p)[-1]["flags"], "the first block should raise scorer-bound", perf_log(p))
    return p


def scorer_notices(p):
    r, out = fresh(p, NEVER)
    return [n for n in out.get("notice", []) if n.startswith("scorer-bound")], perf_log(p)[-1], r


SCORER = {"flags": ["scorer-bound"]}


def test_search_passes_over_a_block_that_measured_nothing_in_a_streak(base):
    p = scorer_streak_project(base)
    seed_perf(p, 1, **SCORER)
    seed_perf(p, 1, compiled=0)  # a repeat served from the cache
    got, rec, r = scorer_notices(p)
    expect(len(got) == 1 and "scorer-bound in 3 blocks in a row of this unit" in got[0] and "scorer-bound" in rec["shown"],
           f"a block that measured nothing neither adds nor ends: {got} {rec}", r)
    seed_perf(p, 1, **SCORER)
    got, rec, r = scorer_notices(p)
    expect(got == [] and "scorer-bound" in rec["flags"] and "scorer-bound" not in rec["shown"],
           f"a fourth flagged block after the notice is not told again: {got} {rec}", r)


def test_search_passes_over_another_units_block_in_a_streak(base):
    p = scorer_streak_project(base)
    seed_perf(p, 1, **SCORER)
    seed_perf(p, 1, unit=OTHER_UNIT)
    got, rec, r = scorer_notices(p)
    expect(len(got) == 1 and "scorer-bound" in rec["shown"], f"another unit's block is passed over: {got} {rec}", r)


def test_search_ends_a_streak_at_a_measuring_block_that_raised_nothing(base):
    p = scorer_streak_project(base)
    seed_perf(p, 1, **SCORER)
    seed_perf(p, 1)  # built enough compiles and raised no flag
    got, rec, r = scorer_notices(p)
    expect(got == [] and "scorer-bound" in rec["flags"], f"a block that could measure and did not flag ends it: {got}", r)


def paired(n, tag):
    """A template of n choice points of 2 alternatives: the first's second alternative holds SLOW_, the others' hold tag."""
    return MARK + "int f(void) { PERM_GENERAL(int WRONG_a0;, int SLOW_a1; int WRONG_a2;) " + " ".join(
        f"PERM_GENERAL(int WRONG_{chr(98 + i)}0;, int {tag}_{chr(98 + i)}1; int WRONG_{chr(98 + i)}2;)" for i in range(n - 1)
    ) + " return 1; }\n"


def test_search_raises_expander_starved_when_workers_wait_while_candidates_remain(base):
    p = search_project(base, files=STARVE_FILES)
    tune(p, workers=8, reference_s=0)
    # 32 candidates. The opening sweep's one slow build holds the other 26 back for 2 s, with 7 workers waiting.
    r, out = search(p, paired(5, "FAST"))
    rec = perf_log(p)[-1]
    expect(out is not None and out["end"] == "exhausted" and rec["compiled"] >= 16, f"the block should try the space: {out}", r)
    expect("expander-starved" in rec["flags"] and rec["idle_frac"] > 0.2, f"waiting for candidates that remain is flagged: {rec}", r)


def test_search_raises_no_expander_starved_for_a_small_space_that_ends_exhausted(base):
    p = search_project(base, files=STARVE_FILES)
    tune(p, workers=8, reference_s=0)
    # 32 candidates. The one slow build is not in the sweep: the other workers sit idle for 2 s with nothing left to hand out.
    r, out = search(p, MARK + "int f(void) { " + " ".join(
        f"PERM_GENERAL(int WRONG_{c}0;, int LATE_{c}1; int WRONG_{c}2;)" for c in "abcde") + " return 1; }\n")
    rec = perf_log(p)[-1]
    expect(out is not None and out["end"] == "exhausted" and rec["compiled"] >= 16, f"the block should try the space: {out}", r)
    expect(rec["wall_s"] >= 2 and "expander-starved" not in rec["flags"],
           f"idle time after the last candidate was handed out is not starvation: {rec}", r)


# A sleeping fake compiler that stamps its objects and logs "start" and "end" lines, each with the time in ns. A
# source with FAST_ twice or three times (the baseline of the templates below) takes 0.3 s, any other 1.5 s.
SLEEP_BUILD_PY = """import sys, time
src, obj, log = sys.argv[1], sys.argv[2], sys.argv[3]
text = open(src).read()
open(log, "a").write("start " + str(time.time_ns()) + chr(10))
time.sleep(0.3 if text.count("FAST_") >= 2 else 1.5)
open(obj, "w").write(text + chr(10) + "STAMP " + str(time.time_ns()))
open(log, "a").write("end " + str(time.time_ns()) + chr(10))
"""


def blind_project(base):
    """A project whose objects differ between compiles and whose diff adapter prints no function_sha256."""
    log = Path(base) / "sleeps.log"
    p = search_project(base, config={"build": PY + f' "{{tools}}/sleep_build.py" "{{source}}" "{{obj}}" "{log.as_posix()}"',
                                     "diff": PY + ' "{tools}/count_diff.py" "{obj}" "{report}" NOSHA'},
                       files={"tools/sleep_build.py": SLEEP_BUILD_PY, "tools/count_diff.py": COUNT_DIFF_PY})
    tune(p, workers=12, reference_s=0)
    search(p, MARK + "int f(void) { int WRONG_now; return 1; }\n")  # the stability check is cached from here on
    log.unlink(missing_ok=True)
    return p, log


def faster(*sizes):
    """A template that never matches: one choice point per size, of that many alternatives, each choice's first one fast."""
    return MARK + "int f(void) { int WRONG_now; " + " ".join(
        "PERM_GENERAL(" + ", ".join(f"int {'FAST' if j == 0 else 'WRONG'}_{chr(97 + i)}{j};" for j in range(n)) + ")"
        for i, n in enumerate(sizes)) + " return 1; }\n"


def test_search_hands_out_the_rest_without_waiting_for_the_sweep_when_nothing_can_be_frozen(base):
    p, log = blind_project(base)
    r, out = fresh(p, faster(3, 4))  # 12 candidates, a sweep of 6, 12 workers
    rec = perf_log(p)[-1]
    lines = [x.split() for x in log.read_text().splitlines()][4:]  # less the two compiles of the stability check
    ended = [i for i, x in enumerate(lines) if x[0] == "end"]
    started = sum(x[0] == "start" for x in lines[:ended[1]])
    expect(out is not None and out["end"] == "exhausted" and out["counts"]["compiled"] == 12, f"the whole space is built: {out}", r)
    expect(started > 6, f"{started} builds started before the second finished: the rest did not wait for the sweep", r)
    expect(rec["wall_s"] < 2.9, f"the block takes under two slow compiles: {rec}", r)
    expect(rec["idle_frac"] < 0.2 and "expander-starved" not in rec["flags"], f"the wait for the sweep is gone: {rec}", r)


def test_search_still_waits_for_the_sweep_when_object_identity_exists_and_freezes_the_inert_choice(base):
    p, builds = counting_project(base, stamp=True)
    template = MARK + ("int f(void) { PERM_GENERAL(int WRONG_a;, int WRONG_b; int WRONG_c;) "
                       "PERM_GENERAL(int WRONG_d;, int WRONG_d; /* the same bytes */) return 1; }\n")
    r, out = search(p, template)
    expect(out is not None and out["inert"] == ["B: 2 of 2 objects"] and out["counts"]["compiled"] == 4,
           f"the choice whose alternatives give the baseline's hash is frozen, and its retry holds against the other object: {out}", r)


def test_search_with_no_object_identity_builds_the_whole_space_and_lists_no_inert_choice(base):
    p, builds = counting_project(base, stamp=True, sha=False)
    template = MARK + ("int f(void) { PERM_GENERAL(int WRONG_a;, int WRONG_b; int WRONG_c;) "
                       "PERM_GENERAL(int WRONG_d;, int WRONG_d; /* the same bytes */, int WRONG_d; /* again */) return 1; }\n")
    r, out = search(p, template)
    expect(out is not None and out["end"] == "exhausted" and out["counts"]["compiled"] == 6 == out["counts"]["space"],
           f"nothing is frozen, so all 6 candidates are built: {out}", r)
    expect(out["inert"] == [] and "stop" not in out, f"no choice point is listed as inert: {out}", r)


def test_search_raises_no_expander_starved_for_a_block_of_24_candidates_with_no_object_identity(base):
    p, log = blind_project(base)
    r, out = fresh(p, faster(2, 3, 4))
    rec = perf_log(p)[-1]
    expect(out is not None and out["end"] == "exhausted" and out["counts"]["compiled"] == 24, f"the whole space is built: {out}", r)
    expect("expander-starved" not in rec["flags"], f"the block did not wait for the sweep: {rec}", r)


# ---------- calibration probes ----------

# A unit of two marked functions. The fake compiler takes longer while the other function's body is in
# the source, and logs which form it was given. The fake diff reads the target function alone, so
# cutting the other body leaves the bytes as they were; with USES_G in the target, the bytes depend
# on that body being there, which only a candidate shows.
HELPER = "// @decomp u0001-00402000\nint g(void) { SLOW_BODY; return 2; }\n"
TWO_FUNCTIONS = HELPER + MATCHING
CALLS_HELPER = HELPER + MARK + "int f(void) { PERM_GENERAL(int WRONG_a;, int right_a; USES_G;) return 1; }\n"
FORM_BUILD_PY = """import sys, time
src, obj, log = sys.argv[1:4]
text = open(src).read()
whole = "SLOW_BODY" in text
open(log, "a").write(("full" if whole else "cut") + chr(10))
time.sleep(0.3 if whole else 0)
open(obj, "w").write(text)
"""
TARGET_DIFF_PY = """import hashlib, json, sys
text = open(sys.argv[1]).read()
body = text[text.index("int f("):]
n = body.count("WRONG") + ("USES_G" in body and "SLOW_BODY" in text)
open(sys.argv[2], "w").write("report" + chr(10))
print(json.dumps({"match": n == 0, "differ_bytes": 2 * n, "function_sha256": hashlib.sha256(body.encode()).hexdigest()}))
"""
# A fake batch compiler: one call builds every source it is given into the object folder, after a
# wait per call and a wait per source, and logs how many sources the call held.
BATCH_BUILD_PY = """import os, sys, time
objdir, log, per_call, per_source = sys.argv[1:5]
sources, bad = sys.argv[5:], 0
open(log, "a").write("batch %d" % len(sources) + chr(10))
time.sleep(float(per_call) + float(per_source) * len(sources))
for s in sources:
    text = open(s).read()
    if "SYNTAX_ERROR" in text:
        bad = 1
        continue
    open(os.path.join(objdir, os.path.splitext(os.path.basename(s))[0] + ".obj"), "w").write(text)
sys.exit(bad)
"""
WAIT_BUILD_PY = """import sys, time
src, obj, log = sys.argv[1:4]
text = open(src).read()
open(log, "a").write("single" + chr(10))
time.sleep(0.3)
if "SYNTAX_ERROR" in text:
    sys.exit("error C2143: syntax error")
open(obj, "w").write(text)
"""
# A fake resolved compiler: `build_resolve` prints its argument list and one variable, and the compiler
# it names logs each run with that variable. With ALTER it writes other bytes than the build adapter.
RESOLVE_PY = """import json, os, sys
here = os.path.dirname(os.path.abspath(__file__))
print(json.dumps({"argv": [sys.executable, os.path.join(here, "direct_build.py"), "{source}", "{obj}"] + sys.argv[1:],
                  "env": {"RESOLVED": "yes"}}))
"""
DIRECT_BUILD_PY = """import os, sys
src, obj, log = sys.argv[1:4]
open(log, "a").write("resolved " + os.environ.get("RESOLVED", "") + chr(10))
open(obj, "w").write(open(src).read() + ("altered" if "ALTER" in sys.argv[4:] else ""))
"""
BATCHED = MARK + ("int f(void) { PERM_GENERAL(int WRONG_a;, int right_a;) PERM_GENERAL(int WRONG_b;, int right_b;) "
                  "PERM_GENERAL(int WRONG_c;, SYNTAX_ERROR, int right_c;) return 1; }\n")


def probes(p):
    """The performance log's probe records, by probe: the last of each."""
    return {x["probe"]: x for x in perf_log(p) if x["kind"] == "calibration" and "probe" in x}


def form_project(base, diff, helper=HELPER, probe_min_chars=0):
    """A two-function unit whose compiler is faster on the single-function source. Returns (project, the logged forms).

    probe_min_chars is 0 unless a test asks, so the helper's short body is still worth a probe; None leaves the default.
    """
    log = Path(base) / "forms.log"
    p = search_project(base, config={"build": PY + f' "{{tools}}/form_build.py" "{{source}}" "{{obj}}" "{log.as_posix()}"',
                                     "diff": PY + ' "{tools}/probe_diff.py" "{obj}" "{report}"'},
                       files={"tools/form_build.py": FORM_BUILD_PY, "tools/probe_diff.py": diff},
                       source=helper + STUCK)
    tune(p, workers=1, **({} if probe_min_chars is None else {"probe_min_chars": probe_min_chars}))
    return p, lambda: log.read_text().split() if log.exists() else []


def test_search_rejects_a_single_function_build_that_changes_the_bytes(base):
    p, forms = form_project(base, COUNT_DIFF_PY)  # this diff hashes the whole object, so the cut shows in the bytes
    r, out = search(p, TWO_FUNCTIONS)
    got = probes(p).get("single-function", {})
    expect(got.get("outcome") == "dropped" and got.get("identical") is False and "bytes changed" in got.get("reason", ""),
           f"the probe should drop the single-function build: {got}", r)
    expect(got["t_probe_ms"] < got["t_ref_ms"], f"though it was faster: {got}", r)
    expect(out is not None and out["end"] == "match" and out["counts"]["single_function"] is False, f"the round runs: {out}", r)
    expect(forms().count("cut") == 2 and forms()[-out["counts"]["compiled"]:] == ["full"] * out["counts"]["compiled"],
           f"only the probe's two builds were cut, and every candidate was built whole: {forms()}", r)


def test_search_keeps_a_single_function_build_that_is_faster_and_byte_identical(base):
    p, forms = form_project(base, TARGET_DIFF_PY)
    r, out = search(p, TWO_FUNCTIONS)
    got = probes(p).get("single-function", {})
    expect(got.get("outcome") == "kept" and got.get("identical") is True, f"the probe should keep it: {got}", r)
    expect(out is not None and out["end"] == "match" and out["best"] == {"code": "A1 B2", "differ_bytes": 0}
           and out["counts"]["single_function"] is True, f"the round matches under the single-function build: {out}", r)
    built = out["counts"]["compiled"]
    expect(forms()[-built - 1:] == ["cut"] * built + ["full"],
           f"candidates are built cut, and the match is confirmed on the full unit: {forms()}", r)
    winner = Path(out["winner"]).read_text()
    expect("SLOW_BODY" in winner, "the winner is the whole unit, not the cut source", r)
    before = len(forms())
    r, out = search(p, TWO_FUNCTIONS.replace("int right_b;", "int right_b2;"))
    expect("full" not in forms()[before:-1] and len([x for x in perf_log(p) if x.get("probe")]) == 3,
           f"a later round keeps the answer without probing again: {forms()[before:]}", r)


def test_search_drops_the_single_function_build_when_its_match_fails_on_the_full_unit(base):
    p, forms = form_project(base, TARGET_DIFF_PY)
    r, out = search(p, CALLS_HELPER)
    log = [x for x in perf_log(p) if x.get("probe") == "single-function"]
    expect([x["outcome"] for x in log] == ["kept", "dropped"] and "did not hold" in log[1]["reason"],
           f"the baseline kept it, the match dropped it: {log}", r)
    expect(out is not None and out["end"] == "exhausted" and "winner" not in out and out["best"]["differ_bytes"] == 2
           and out["counts"]["single_function"] is False, f"the round reports the full unit's result: {out}", r)
    before = len(forms())
    r, out = search(p, CALLS_HELPER.replace("USES_G;", "USES_G; int other;"))
    expect("cut" not in forms()[before:], f"the next round builds the full unit: {forms()[before:]}", r)


# A helper whose body holds more text than the default threshold of the single-function probe.
LONG_HELPER = HELPER.replace("SLOW_BODY;", "SLOW_BODY; " + "int pad; " * 250)
HELPER_BODY = len(HELPER[HELPER.index("{"):HELPER.index("}") + 1])


def test_search_skips_the_single_function_probe_when_there_is_too_little_to_cut(base):
    p, forms = form_project(base, TARGET_DIFF_PY, probe_min_chars=None)
    r, out = search(p, TWO_FUNCTIONS)
    got = probes(p).get("single-function", {})
    expect(got.get("outcome") == "skipped" and f"{HELPER_BODY} characters" in got.get("reason", "")
           and "2000" in got.get("reason", ""), f"the probe should be skipped, naming the text it would cut: {got}", r)
    expect("cut" not in forms(), f"no single-function build was run: {forms()}", r)
    expect(out is not None and out["end"] == "match" and out["counts"]["single_function"] is False, f"the round runs: {out}", r)


def test_search_probes_the_single_function_build_when_there_is_enough_to_cut(base):
    p, forms = form_project(base, TARGET_DIFF_PY, helper=LONG_HELPER, probe_min_chars=None)
    r, out = search(p, LONG_HELPER + MATCHING)
    got = probes(p).get("single-function", {})
    expect(got.get("outcome") == "kept" and got.get("identical") is True, f"the probe should run and keep it: {got}", r)
    expect(out is not None and out["end"] == "match" and out["counts"]["single_function"] is True, f"the round runs: {out}", r)
    (Path(base) / "changed").mkdir()
    p, forms = form_project(Path(base) / "changed", COUNT_DIFF_PY, helper=LONG_HELPER, probe_min_chars=None)
    r, out = search(p, LONG_HELPER + MATCHING)
    got = probes(p).get("single-function", {})
    expect(got.get("outcome") == "dropped" and "bytes changed" in got.get("reason", ""),
           f"the probe should run and drop it: {got}", r)


def test_search_takes_the_single_function_probes_threshold_from_local_json(base):
    p, forms = form_project(base, TARGET_DIFF_PY, helper=LONG_HELPER, probe_min_chars=5000)
    r, out = search(p, LONG_HELPER + MATCHING)
    got = probes(p).get("single-function", {})
    expect(got.get("outcome") == "skipped" and "5000" in got.get("reason", "") and "cut" not in forms(),
           f"a higher threshold skips the long unit: {got} {forms()}", r)
    tune(p, workers=1, probe_min_chars=HELPER_BODY)
    r, out = search(p, LONG_HELPER + MATCHING.replace("int right_b;", "int right_b2;"))
    got = probes(p).get("single-function", {})
    expect(got.get("outcome") == "kept", f"lowering the threshold probes the same unit again: {got}", r)
    (Path(base) / "short").mkdir()
    p, forms = form_project(Path(base) / "short", TARGET_DIFF_PY, probe_min_chars=HELPER_BODY)
    r, out = search(p, TWO_FUNCTIONS)
    got = probes(p).get("single-function", {})
    expect(got.get("outcome") == "kept" and "cut" in forms(),
           f"a threshold no higher than the text to cut runs the probe on the short unit: {got}", r)


def batch_project(base, per_call, per_source):
    log = Path(base) / "calls.log"
    batch = PY + f' "{{tools}}/batch_build.py" "{{objdir}}" "{log.as_posix()}" {per_call} {per_source} {{sources}}'
    p = search_project(base, config={"build": PY + f' "{{tools}}/slow_build.py" "{{source}}" "{{obj}}" "{log.as_posix()}"',
                                     "build_batch": batch},
                       files={"tools/batch_build.py": BATCH_BUILD_PY, "tools/slow_build.py": WAIT_BUILD_PY})
    # The reference interval and the ceiling are far above any run: no periodic reference compile adds a single
    # build, and the probes' share of the ceiling never runs out, however slow the machine is.
    tune(p, workers=1, reference_s=3600, ceiling_s=3600)
    return p, lambda: log.read_text().splitlines()


def test_search_keeps_batching_that_is_faster_and_byte_identical(base):
    p, calls = batch_project(base, 0.3, 0)  # one wait per call, however many sources: a batch is cheaper per candidate
    r, out = search(p, BATCHED)
    got = probes(p).get("batching", {})
    expect(got.get("outcome") == "kept" and got.get("batch") == 16 and set(got["sizes_ms"]) == {"4", "8", "16"}
           and got["t_probe_ms"] < got["t_ref_ms"], f"the probe should keep batches of 16: {got}", r)
    expect(out is not None and out["end"] == "match" and out["best"] == {"code": "A1 B1 C2", "differ_bytes": 0}
           and out["counts"]["batch"] == 16, f"the batched round finds the match: {out}", r)
    expect([x for x in calls() if x.startswith("batch")] == ["batch 4", "batch 8", "batch 16", "batch 5", "batch 7"],
           f"after the probe, the sweep is one compiler call and the rest another: {calls()}", r)
    expect(calls().count("single") == 7,  # the gate's check, the double compile, the probes' three reference builds, and the block's base
           f"no candidate of the block was built singly: {calls()}", r)
    expect(out["counts"]["compiled"] == 12 and out["counts"]["build_fail"] == 4,
           f"a candidate that fails in a batch fails alone: {out['counts']}", r)


def test_search_drops_batching_that_is_slower(base):
    p, calls = batch_project(base, 0, 0.5)  # a longer wait per source than a single build takes
    r, out = search(p, BATCHED)
    got = probes(p).get("batching", {})
    expect(got.get("outcome") == "dropped" and got.get("batch") == 1 and "not faster" in got.get("reason", ""),
           f"the probe should drop batching: {got}", r)
    expect(out is not None and out["end"] == "match" and out["counts"]["batch"] == 1, f"the round runs unbatched: {out}", r)
    expect([x for x in calls() if x.startswith("batch")] == ["batch 4"], f"no block build is batched: {calls()}", r)


# Fake compilers that log when each batch call starts and ends, and each single build. A single build
# sleeps `normal` seconds, or `slow` once `after` batch calls have started (the probe's included).
TIMED_BATCH_PY = """import os, sys, time
objdir, log, per_call, per_source = sys.argv[1:5]
sources = sys.argv[5:]
open(log, "a").write("batch start %.3f %d" % (time.time(), len(sources)) + chr(10))
time.sleep(float(per_call) + float(per_source) * len(sources))
for s in sources:
    open(os.path.join(objdir, os.path.splitext(os.path.basename(s))[0] + ".obj"), "w").write(open(s).read())
open(log, "a").write("batch end %.3f" % time.time() + chr(10))
"""
TIMED_SINGLE_PY = """import os, sys, time
src, obj, log, normal, after, slow = sys.argv[1:7]
started = sum(x.startswith("batch start") for x in open(log).read().splitlines()) if os.path.exists(log) else 0
open(log, "a").write("single" + chr(10))
time.sleep(float(slow) if started >= int(after) else float(normal))
open(obj, "w").write(open(src).read())
"""


def timed_batch_project(base, per_call, per_source, single, after=10 ** 6, slow=0, **search):
    """A batching project whose calls log their times. Returns (project, batch starts, batch ends), the lists read on call."""
    log = Path(base) / "calls.log"
    batch = PY + f' "{{tools}}/timed_batch.py" "{{objdir}}" "{log.as_posix()}" {per_call} {per_source} {{sources}}'
    build = PY + f' "{{tools}}/timed_single.py" "{{source}}" "{{obj}}" "{log.as_posix()}" {single} {after} {slow}'
    p = search_project(base, config={"build": build, "build_batch": batch},
                       files={"tools/timed_batch.py": TIMED_BATCH_PY, "tools/timed_single.py": TIMED_SINGLE_PY})
    tune(p, **search)

    def times(what):
        lines = [x.split() for x in log.read_text().splitlines()] if log.exists() else []
        return [float(x[2]) for x in lines if x[:2] == ["batch", what]]
    return p, lambda: times("start"), lambda: times("end")


# A batch call and a single build take 0.8 s, and 4 workers share a pool of slots: the reference compile
# (every half second) is compared with a single build, which takes as long as one batch call.
def batched_block(base, after=10 ** 6, slow=0, **search):
    p, starts, ends = timed_batch_project(base, 0.8, 0, 0.8, after, slow,
                                          **dict({"cores": 4, "slots": 8, "tune_s": 60, "reference_s": 0.5, "deadline_s": 5}, **search))
    r, out = search_template(p)
    return p, r, out


def search_template(p):
    return search(p, wide(12))


def test_search_keeps_the_workers_of_a_batched_block_on_a_quiet_machine(base):
    p, r, out = batched_block(base)
    expect(out is not None and out["end"] == "deadline" and out["counts"]["batch"] == 16, f"the block batches: {out}", r)
    rec = perf_log(p)[-1]
    expect(rec["t_ref_max_ms"] is not None, f"the block lasts past a reference compile: {rec}", r)
    expect(rec["t_ref_base_ms"] >= 800, f"the base is a single build's time, not a candidate's share of a call: {rec}", r)
    expect("contention-or-throttle" not in rec["flags"], f"a reference compile as long as the base is no contention: {rec}", r)
    expect(rec["workers_end"] == rec["workers_max"], f"the workers are kept: {rec}", r)


def test_search_flags_contention_in_a_batched_block_when_single_builds_slow(base):
    p, r, out = batched_block(base, after=6, slow=3)  # a single build takes 3 s once the block has made a few batch calls
    rec = perf_log(p)[-1]
    expect(out is not None and rec["t_ref_base_ms"] >= 800, f"the base is a single build's time: {rec}", r)
    expect("contention-or-throttle" in rec["flags"], f"a single build several times longer than the base is flagged: {rec}", r)
    expect(rec["workers_end"] < rec["workers_max"], f"the workers are shed: {rec}", r)


def test_search_records_a_single_builds_time_as_a_batched_blocks_reference(base):
    p, r, out = batched_block(base, reference_s=30, deadline_s=2)  # the reference interval is never reached
    rec = perf_log(p)[-1]
    expect(out is not None and out["counts"]["batch"] == 16 and rec["t_ref_ms"] >= 800,
           f"a short block records one single build's time, not a candidate's share: {rec}", r)
    p, r, out = batched_block(sub(base, "off"), reference_s=0, deadline_s=2)
    rec = perf_log(p)[-1]
    expect(out is not None and out["counts"]["batch"] == 16 and rec["t_ref_ms"] is None,
           f"with the reference off there is no reference time: {rec}", r)


def test_search_starts_no_batch_after_its_deadline(base):
    # Two workers and one slot: the second worker holds a batch of its own while the first one's call outlasts the deadline.
    p, starts, ends = timed_batch_project(base, 0, 0.5, 1.0, workers=2, slots=1, reference_s=0, deadline_s=1)
    r, out = search(p, wide(12))
    expect(out is not None, "a summary", r)
    probed = len(probes(p)["batching"]["sizes_ms"])
    expect(out is not None and out["end"] == "deadline", f"the block ends on its deadline: {out}", r)
    expect(len(starts()) - probed == 1, f"one batch call is made in the block: {starts()} after {probed} in the probe", r)
    expect(out["counts"]["compiled"] <= 4, f"no more than one batch is built: {out['counts']}", r)


def test_a_background_search_starts_no_batch_after_its_time(base):
    # A call takes 3 s. The foreground block ends after one; the background search has 1.5 s or so, which end
    # during its first call while its second worker waits for the slot.
    p, starts, ends = timed_batch_project(base, 0, 0.75, 1.5, workers=2, slots=1, reference_s=0, deadline_s=0.5,
                                          ceiling_s=4.8, background=1, probe_cost_frac=100)  # the probes are not under test
    try:
        r, out = search(p, wide(12))
        returned = time.time()
        expect(out is not None and out.get("continues_s"), f"a search goes on in the background: {out}", r)
        expect(wait_for(lambda: (background_folder(p) / "done.json").exists()), "the background search ends by itself")
        later = [t for t in starts() if t > returned]
        first_end = min(t for t in ends() if t > returned)
        expect(later and all(t < first_end for t in later),
               f"no batch call starts after the one in hand ended: {later} {first_end}", r)
    finally:
        stop_background(p)


def test_search_records_each_probe_and_skips_those_the_adapters_do_not_support(base):
    p = search_project(base)
    r, out = search(p, MATCHING)
    got = probes(p)
    expect(set(got) == {"single-function", "batching", "resolved-compiler"}, f"one record per probe: {perf_log(p)}", r)
    expect(all(x["outcome"] == "skipped" and x["kind"] == "calibration" and x["ticket"] == TID for x in got.values()),
           f"a one-function unit and adapters without the two modes skip all three: {got}", r)
    expect("build_resolve" in got["resolved-compiler"]["reason"] and "build_batch" in got["batching"]["reason"],
           f"each skip gives its reason: {got}", r)
    expect(out is not None and out["counts"]["single_function"] is False and out["counts"]["batch"] == 1, "the round runs", r)


def test_search_records_a_skipped_probe_once_per_ticket_and_reason(base):
    p = search_project(base)
    for n in range(3):  # a changed text outside the target function probes again, and every probe skips for the same reason
        r, out = search(p, f"int outside{n};\n" + NEVER)
        expect(out is not None, "the round runs", r)
    skipped = [(x["probe"], x["reason"]) for x in perf_log(p) if x["kind"] == "calibration" and x.get("outcome") == "skipped"]
    expect(len(skipped) == 3 and {s[0] for s in skipped} == {"single-function", "batching", "resolved-compiler"},
           f"one skipped record per probe and reason, not one per round: {skipped}", r)


def test_search_records_a_skipped_probe_again_when_its_reason_changes(base):
    p, forms = form_project(base, TARGET_DIFF_PY, probe_min_chars=None)
    search(p, TWO_FUNCTIONS)
    search(p, "int outside;\n" + TWO_FUNCTIONS)
    r, out = search(p, TWO_FUNCTIONS.replace("SLOW_BODY;", "SLOW_BODY; int pad;"))  # the text it would cut is longer
    reasons = [x["reason"] for x in perf_log(p) if x.get("probe") == "single-function"]
    expect(len(reasons) == 2 and reasons[0] != reasons[1], f"a skip for another reason is a new record: {reasons}", r)


def test_search_records_a_probe_that_is_not_skipped_every_time_it_runs(base):
    p, forms = form_project(base, TARGET_DIFF_PY)
    search(p, TWO_FUNCTIONS)
    r, out = search(p, "int outside;\n" + TWO_FUNCTIONS)
    outcomes = [x["outcome"] for x in perf_log(p) if x.get("probe") == "single-function"]
    expect(outcomes == ["kept", "kept"], f"an outcome that is not a skip is recorded every time: {outcomes}", r)


def resolve_project(base, *more):
    log = Path(base) / "resolved.log"
    args = "".join(f' "{x}"' for x in (log.as_posix(),) + more)
    p = search_project(base, config={"build": PY + f' "{{tools}}/slow_build.py" "{{source}}" "{{obj}}" "{log.as_posix()}"',
                                     "build_resolve": PY + ' "{tools}/resolve.py"' + args},
                       files={"tools/resolve.py": RESOLVE_PY, "tools/direct_build.py": DIRECT_BUILD_PY,
                              "tools/slow_build.py": WAIT_BUILD_PY})
    tune(p, workers=1)
    return p, lambda: [x for x in log.read_text().splitlines() if x.startswith("resolved")]


def test_search_probes_the_resolved_compiler_and_records_it_without_using_it(base):
    p, resolved = resolve_project(base)
    r, out = search(p, MATCHING)
    got = probes(p).get("resolved-compiler", {})
    expect(got.get("outcome") == "eligible" and got.get("identical") is True and got["t_probe_ms"] < got["t_ref_ms"],
           f"a faster byte-identical resolved compiler is recorded as eligible: {got}", r)
    expect(resolved() == ["resolved yes"] * 2, f"it ran with the adapter's environment, in the probe only: {resolved()}", r)
    expect(out is not None and out["end"] == "match", f"the block builds through the build adapter: {out}", r)


def test_search_drops_a_resolved_compiler_that_changes_the_bytes(base):
    p, resolved = resolve_project(base, "ALTER")
    r, out = search(p, MATCHING)
    got = probes(p).get("resolved-compiler", {})
    expect(got.get("outcome") == "dropped" and got.get("identical") is False, f"other bytes drop the mode: {got}", r)
    expect(out is not None and out["end"] == "match", f"the round runs: {out}", r)


# The cost bound of the batching and resolved-compiler probes. One project holds both adapters and one log of
# every adapter call, in order: the compiler stamps its objects, so objects differ and the function is hashed.
STAMPED_BUILD_PY = """import sys, time
src, obj, log = sys.argv[1:4]
text = open(src).read()
open(log, "a").write("single" + chr(10))
time.sleep(float(sys.argv[4]) if len(sys.argv) > 4 else 0.3)
open(obj, "w").write(text + chr(10) + "STAMP " + str(time.time_ns()))
"""
LOGGED_DIFF_PY = """import hashlib, json, re, sys
body = "".join(re.sub(r"/[*].*?[*]/|STAMP .*", "", open(sys.argv[1]).read(), flags=re.S).split())
open(sys.argv[3], "a").write("diff" + chr(10))
open(sys.argv[2], "w").write("report" + chr(10))
n = body.count("WRONG")
print(json.dumps({"match": n == 0, "differ_bytes": 2 * n, "function_sha256": hashlib.sha256(body.encode()).hexdigest()}))
"""


def bounded_project(base, per_call=0.3, single=0.3, **limits):
    """A project with both optional adapters and the probes' block constants `limits`. Returns (project, the adapter log).

    `single` is the wait of one single build and `per_call` the wait of one batch call, both in seconds.
    """
    log = Path(base) / "adapters.log"
    batch = PY + f' "{{tools}}/batch_build.py" "{{objdir}}" "{log.as_posix()}" {per_call} 0 {{sources}}'
    p = search_project(base, config={"build": PY + f' "{{tools}}/stamped_build.py" "{{source}}" "{{obj}}" "{log.as_posix()}" {single}',
                                     "diff": PY + f' "{{tools}}/logged_diff.py" "{{obj}}" "{{report}}" "{log.as_posix()}"',
                                     "build_batch": batch,
                                     "build_resolve": PY + ' "{tools}/resolve.py" "' + log.as_posix() + '"'},
                       files={"tools/batch_build.py": BATCH_BUILD_PY, "tools/stamped_build.py": STAMPED_BUILD_PY,
                              "tools/logged_diff.py": LOGGED_DIFF_PY, "tools/resolve.py": RESOLVE_PY,
                              "tools/direct_build.py": DIRECT_BUILD_PY})
    tune(p, workers=1, **limits)
    log.unlink(missing_ok=True)  # less the gate's check
    return p, lambda: log.read_text().splitlines() if log.exists() else []


def test_search_skips_both_probes_for_cost_when_the_bound_is_under_four_builds(base):
    p, calls = bounded_project(base, ceiling_s=0.4)  # a bound of 0.2 s, a single build takes 0.3 s
    r, out = search(p, MATCHING)
    got = probes(p)
    for name in ("batching", "resolved-compiler"):
        rec = got.get(name, {})
        expect(rec.get("outcome") == "skipped" and "cost" in rec.get("reason", "") and rec.get("predicted_s", 0) > rec.get("bound_s", 1),
               f"the {name} probe is skipped for cost, with the two numbers: {rec}", r)
    expect(not any(x.startswith(("batch", "resolved")) for x in calls()), f"neither adapter was called: {calls()}", r)
    expect(out is not None and out["end"] == "match" and out["counts"]["batch"] == 1, f"the block runs unbatched: {out}", r)


def test_search_switches_both_probes_off_with_a_cost_share_of_zero(base):
    p, calls = bounded_project(base, probe_cost_frac=0)
    r, out = search(p, MATCHING)
    got = probes(p)
    expect(got["batching"]["outcome"] == "skipped" and got["resolved-compiler"]["outcome"] == "skipped",
           f"both probes are skipped: {got}", r)
    expect(not any(x.startswith(("batch", "resolved")) for x in calls()), f"neither adapter was called: {calls()}", r)
    expect(out is not None and out["end"] == "match", f"the block runs: {out}", r)


def test_search_diffs_one_object_per_batching_size_under_function_hashing(base):
    p, calls = bounded_project(base)
    r, out = search(p, MATCHING)
    got = probes(p)
    expect(got["batching"]["outcome"] == "kept" and got["batching"]["batch"] == 16 and got["resolved-compiler"]["outcome"] == "eligible",
           f"a generous bound runs every size and the resolved compiler: {got}", r)
    lines = calls()
    last = max(i for i, x in enumerate(lines) if x.startswith("resolved"))
    probing = lines[:last + 2]  # the resolved compiler's object is diffed right after its last run
    expect(probing[-1] == "diff" and probing.count("diff") <= 3 + 1 + 1,
           f"one diff per size (3), one for the single build, one for the resolved compiler's object: {probing}", r)
    expect(sum(x.startswith("batch") for x in probing) == 3, f"three batch calls: {probing}", r)


def test_search_keeps_the_batch_size_it_proved_when_the_next_one_does_not_fit(base):
    # The waits of the fake adapters decide each outcome, not start-up time (a tool start adds s to every call, 0 to 2 s):
    # u = 1.6 + s is the reference build, v = 5.6 + s the batch call of 4, the bound 15.5 s, and the probe runs 7.
    # A batch of 4 predicts 4u = 6.4 + 4s <= 15.5 for any s up to 2. A batch of 8 predicts u + v + 2v = 18.4 + 4s > 15.5
    # (a time per candidate of v/4 < u keeps 4 as faster). The resolved compiler predicts u + v + 8u = 20 + 10s > 15.5.
    p, calls = bounded_project(base, per_call=5.6, single=1.6, ceiling_s=31, probe_runs=7)
    r, out = search(p, MATCHING)
    got = probes(p)["batching"]
    expect(got["outcome"] == "kept" and got["batch"] == 4 and set(got["sizes_ms"]) == {"4"} and "batch of 8" in got["reason"]
           and got["predicted_s"] > got["bound_s"], f"the probe keeps 4 and says why it stopped: {got}", r)
    expect(not any(x in ("batch 8", "batch 16") for x in calls()), f"no larger batch was built: {calls()}", r)
    expect(probes(p)["resolved-compiler"]["outcome"] == "skipped", f"the resolved compiler no longer fits: {probes(p)}", r)


def test_search_refuses_a_misspelt_probe_cost_share(base):
    p = search_project(base)
    tune(p, probe_cost_fraction=0.5)
    r, out = search(p, MATCHING)
    expect(r.returncode == 1 and out is None and "probe_cost_fraction" in r.stderr and "probe_cost_frac" in r.stderr,
           "a misspelt override is named with the ones that exist", r)


def test_search_does_not_probe_again_for_the_same_text_outside_the_function(base):
    p, calls = bounded_project(base)
    search(p, MATCHING)
    before, records = len(calls()), len(perf_log(p))
    r, out = search(p, MATCHING)
    later = calls()[before:]
    expect(out is not None and not any(x.startswith(("batch", "resolved")) for x in later),
           f"no probe adapter ran for the second call: {later}", r)
    expect(not [x for x in perf_log(p)[records:] if x.get("probe") in ("batching", "resolved-compiler")],
           f"and no probe record was written: {perf_log(p)[records:]}", r)


# ---------- template search: self-tuning workers and the reference compile ----------

# A fake compiler that is fast until more than `limit` workers run: each build marks its worker's folder
# as it starts and as it ends, and a build that starts with more than `limit` folders marked in the last
# 1.5 seconds takes ten times as long.
LIMIT_BUILD_PY = """import hashlib, os, sys, time
src, obj, folder, limit = sys.argv[1:5]
os.makedirs(folder, exist_ok=True)
me = os.path.join(folder, hashlib.sha256(os.path.dirname(os.path.abspath(obj)).encode()).hexdigest())
open(me, "w").close()
ages = []
for name in os.listdir(folder):
    try:
        ages.append(time.time() - os.path.getmtime(os.path.join(folder, name)))
    except OSError:
        pass
time.sleep(1.0 if sum(age < 1.5 for age in ages) > int(limit) else 0.1)
open(me, "w").close()
open(obj, "w").write(open(src).read())
"""
# A fake compiler that throttles the baseline of `wide(10)`: its first two builds (the start-of-search
# double compile) are fast like every other candidate, and each later one takes 1.5 seconds longer.
THROTTLE_BUILD_PY = """import re, sys, time
src, obj, log = sys.argv[1:4]
text = open(src).read()
if "WRONG_j0" in text and not re.search(r"WRONG_[a-j]1", text):
    open(log, "a").write("baseline" + chr(10))
    if len(open(log).read().splitlines()) > 2:
        time.sleep(1.5)
open(obj, "w").write(text)
"""


def test_search_worker_count_settles_near_the_count_the_compiler_is_fast_at(base):
    folder = Path(base) / "limit"
    build = PY + f' "{{tools}}/limit_build.py" "{{source}}" "{{obj}}" "{folder.as_posix()}" 4'
    p = search_project(base, config={"build": build}, files={"tools/limit_build.py": LIMIT_BUILD_PY})
    # 3 cores start 3 workers on a pool of 8 slots. The wide noise band and the long spread keep the
    # count from moving on anything but the tenfold slowdown, whatever else this machine is doing.
    tune(p, cores=3, slots=8, tune_s=1, tune_gain=0.15, tune_loss=0.3, tune_spread=50, reference_s=0, deadline_s=9)
    r, out = search(p, wide(10))
    expect(out is not None and out["end"] == "deadline" and out["counts"]["workers"] == 3, f"the block starts 3 workers: {out}", r)
    rec = perf_log(p)[-1]
    expect(rec["workers_min"] >= 1 and rec["workers_max"] >= 4, f"the count should climb from 3 to the 4 the compiler is fast at: {rec}", r)
    expect(3 <= rec["workers_end"] <= 5, f"the count should end near 4, it ended at {rec['workers_end']}: {rec}", r)
    expect("starved-by-writers" not in rec["flags"] and "contention-or-throttle" not in rec["flags"],
           f"a block with the pool to itself and no reference compile raises neither tuning flag: {rec}", r)


def test_search_sheds_workers_and_flags_contention_when_the_reference_compile_slows(base):
    log = Path(base) / "baseline.log"
    build = PY + f' "{{tools}}/throttle_build.py" "{{source}}" "{{obj}}" "{log.as_posix()}"'
    p = search_project(base, config={"build": build}, files={"tools/throttle_build.py": THROTTLE_BUILD_PY})
    tune(p, cores=4, tune_s=60, reference_s=0.5, deadline_s=4)  # the tick never comes: only the reference moves the count
    r, out = search(p, wide(10))
    expect(out is not None and out["end"] == "deadline", f"the block should run to its deadline: {out}", r)
    rec = perf_log(p)[-1]
    expect(len(log.read_text().splitlines()) >= 4, "the baseline is built again as the reference, after the block built it", r)
    expect("contention-or-throttle" in rec["flags"], f"a reference compile far slower than the block's first compiles is flagged: {rec}", r)
    expect(rec["t_ref_max_ms"] > 1.3 * rec["t_ref_base_ms"] > 0 and rec["t_ref_ms"] >= 1500, f"the record holds both times: {rec}", r)
    expect(rec["workers_max"] == 4 and rec["workers_end"] == 2 and rec["workers_min"] == 2,
           f"the 4 workers should be halved: {rec}", r)


def test_search_flags_a_block_the_pool_holds_below_its_worker_floor(base):
    p = search_project(base)
    tune(p, cores=8)
    writer(p, "333-cafe", -3600)
    held = [hold_slot(p, i, "333-cafe") for i in range(1, 8)]  # another live writer holds 7 of the 8 slots
    r, out = search(p, wide(4))
    expect(out is not None and out["end"] == "exhausted" and out["counts"]["workers"] == 4, f"two writers on 8 cores: {out}", r)
    rec = perf_log(p)[-1]
    expect(rec["workers_floor"] == 2 and rec["starved_frac"] > 0.5, f"one free slot is below the floor of 2 workers: {rec}", r)
    expect("starved-by-writers" in rec["flags"], f"the block should be flagged as starved: {rec}", r)
    for slot in held:
        slot.unlink()
    r, out = fresh(p, wide(4))
    rec = perf_log(p)[-1]
    expect(rec["starved_frac"] == 0 and "starved-by-writers" not in rec["flags"], f"with its share free it is not starved: {rec}", r)


def test_search_shows_a_tuning_flag_with_the_fix_only_the_user_can_make(base):
    p = search_project(base)
    tune(p, cores=8)
    writer(p, "333-cafe", -3600)
    for i in range(1, 8):
        hold_slot(p, i, "333-cafe")
    notices = []
    for _ in range(3):
        r, out = fresh(p, wide(3))
        notices.append([n for n in out.get("notice", []) if n.startswith("starved-by-writers")])
    expect(notices[0] == [] and notices[1] == [] and len(notices[2]) == 1, f"the third starved block in a row is shown: {notices}", r)
    expect("floor of 2 workers" in notices[2][0] and "concurrent writer count" in notices[2][0],
           f"with its cost and the user's fix: {notices[2]}", r)


# A fake `wineserver` that logs each start and then idles until it is killed. Linux and macOS only: Windows
# has no Wine and no `sh` to run it.
FAKE_WINESERVER = "#!/bin/sh" + chr(10) + 'echo "$@" >> "$WINESERVER_LOG"' + chr(10) + "exec sleep 60" + chr(10)


def wine_project(base, wine=True):
    """A search project on a host that runs its toolchain under Wine, with a fake wineserver first on PATH."""
    m = legacy_manifest()
    if wine:
        m["prerequisites"] = [{"name": "wine", "version_cmd": "echo wine-8", "version": "wine-8", "hosts": HERE}]
    p = search_project(base, manifest=m)
    fake = Path(base) / "fake-wine"
    fake.mkdir()
    (fake / "wineserver").write_text(FAKE_WINESERVER, encoding="utf-8")
    (fake / "wineserver").chmod(0o755)
    log = Path(base) / "wineserver.log"
    p.env = {"PATH": str(fake) + os.pathsep + os.environ["PATH"], "WINESERVER_LOG": str(log)}
    return p, log


def search_with_env(p, template):
    path = p.base / "template.c"
    path.write_text(template, encoding="utf-8")
    r = p.run("search", TID, str(path), env=p.env)
    return r, json.loads(r.stdout.splitlines()[0])


def test_search_starts_one_wineserver_per_block_not_per_candidate(base):
    if sys.platform == "win32":
        print("SKIP: Windows runs the tools natively and has no wineserver, so the Wine path cannot run here")
        return
    p, log = wine_project(base)
    r, out = search_with_env(p, MATCHING)
    expect(out["counts"]["compiled"] > 1, f"the block should compile several candidates: {out}", r)
    started = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    expect(started == ["-f -p"], f"one persistent wineserver per block, not per candidate: {started}", r)
    r, out = search_with_env(p, MATCHING)
    expect(len(log.read_text(encoding="utf-8").splitlines()) == 2, "a second block starts its own wineserver", r)


def test_search_starts_no_wineserver_when_the_toolchain_does_not_use_wine(base):
    if sys.platform == "win32":
        print("SKIP: Windows runs the tools natively and has no wineserver, so the Wine path cannot run here")
        return
    p, log = wine_project(base, wine=False)
    r, out = search_with_env(p, MATCHING)
    expect(out["end"] == "match" and not log.exists(), "no wine prerequisite, no wineserver", r)


# ---------- template search: learning across rounds, mutation, crossover, and stop advice ----------

def learn_template(b="tag_b", note=""):
    """Two choice points. Alternative 2 of each has one WRONG, alternative 0 two, alternative 1 three: 2 is the one that helps."""
    return in_function(
        "PERM_GENERAL(tag_a0 WRONG_1 WRONG_2, tag_a1 WRONG_1 WRONG_2 WRONG_3, tag_a2 WRONG_1) "
        f"PERM_GENERAL({b}0 WRONG_4 WRONG_5, {b}1 WRONG_4 WRONG_5 WRONG_6, {b}2 WRONG_4) {note}")


def two_rounds(base, second, first=None, **constants):
    """Run two rounds on one worker. Returns (the second summary, the candidates the second round built, in order)."""
    log = Path(base) / "order.log"
    p = search_project(base, files={"tools/search_build.py": ORDER_BUILD_PY.replace("LOG", repr(str(log)))})
    tune(p, workers=1, **constants)
    r, out = search(p, first or learn_template())
    expect(out is not None, "the first round should print a summary", r)
    built = len(log.read_text().splitlines())
    cache = p.root / ".decomp" / "search-cache.json"
    if cache.exists():
        cache.unlink()  # the second round builds what it tries instead of reading the first's results
    r, out = search(p, second)
    expect(out is not None, "the second round should print a summary", r)
    return r, out, log.read_text().splitlines()[built:]


def singles(order):
    """The alternative each one-change candidate of a round changes, in build order."""
    return [next(x for x in line.split() if not x.endswith("0")) for line in order[1:] if len([x for x in line.split() if not x.endswith("0")]) == 1]


def test_search_second_round_starts_a_kept_label_from_what_the_first_learned(base):
    r, out, order = two_rounds(base, learn_template(note="/* round two */"))
    got = singles(order)[:4]
    expect(got.index("tag_a2") < got.index("tag_a1") and got.index("tag_b2") < got.index("tag_b1"),
           f"both kept choice points should try the alternative that helped before the one that hurt: {got}", r)
    expect(got[:2] and {got[0], got[1]} == {"tag_a2", "tag_b2"}, f"the helpful alternatives lead the sweep: {got}", r)


def test_search_second_round_resets_an_edited_label_to_its_priors(base):
    r, out, order = two_rounds(base, learn_template(b="tag_e", note="/* round two */"))
    got = singles(order)[:4]
    expect(got == ["tag_a2", "tag_e1", "tag_e2", "tag_a1"],
           f"A keeps what it learned and the edited B is back at uniform priors, in template order: {got}", r)


def series_template(n):
    """Round n of one template: A is ignored by the compiler, and every alternative of B and of C scores worse than the baseline.

    B1 is far worse and is held by five candidates, so its belief falls by about half a round.
    """
    return in_function(
        f"/* round {n} */ " + "int WRONG_k; " * 10
        + "PERM_GENERAL(int IGNORED_x;, int IGNORED_y;, int IGNORED_z;) "
        + "PERM_GENERAL(int ok_b;, " + "int WRONG_b; " * 100 + ") "
        + "PERM_GENERAL(int ok_c;, int WRONG_c1;, int WRONG_c2;, int WRONG_c3;, int WRONG_c4;)")


def series_round(p, n):
    """Run round n of the series, given the time of a first round. Returns (process, summary, the kept likelihoods by label)."""
    state = p.root / ".decomp" / "search" / TID
    if (state / "ended").exists():
        forget_latency(p)
    r, out = search(p, series_template(n))
    expect(r.returncode == 0 and out is not None and "end" in out, f"round {n} should exit 0 and print a summary: {out}", r)
    kept = json.loads((state / "learned.json").read_text(encoding="utf-8"))
    return r, out, {label: entry["weights"] for label, entry in kept.items()}


def test_search_rounds_keep_every_learned_likelihood_above_zero_and_a_frozen_choice_learns_nothing(base):
    p = sweep_project(base)
    tune(p)
    began = [1.0, 1.0, 1.0]  # the frozen choice point's: the writer gave none
    for n in range(1, 11):
        r, out, kept = series_round(p, n)
        seen = out["counts"]["unique_objects"]
        expect(out["end"] == "exhausted" and out["inert"] == [f"A: {seen} of {seen} objects"],
               f"round {n}: the ignored choice point ends frozen, its freeze held against every object: {out}", r)
        expect(sorted(kept) == ["A", "B", "C"], f"round {n}: every choice point has kept likelihoods: {kept}", r)
        for label, weights in kept.items():
            expect(min(weights) >= 0.01 and max(weights) == 1, f"round {n}: {label} is within the floor and 1: {weights}", r)
        expect(kept["A"] == began, f"round {n}: the frozen choice point keeps what it began the round with: {kept['A']}", r)
        expect(kept["B"][1] < 1 and all(w < 1 for w in kept["C"][1:]), f"round {n}: the free choice points learn: {kept}", r)
    expect(kept["B"] == [1.0, 0.01], f"the alternative that always hurt ends on the floor: {kept}", r)


def test_search_reads_a_kept_likelihood_of_zero_as_the_floor(base):
    p = sweep_project(base)
    tune(p)
    series_round(p, 1)
    path = p.root / ".decomp" / "search" / TID / "learned.json"
    kept = json.loads(path.read_text(encoding="utf-8"))
    kept["B"]["weights"] = [0.0, 0.0]
    kept["C"]["weights"] = [0.0, -1.0, "x", None, 1.0]
    path.write_text(json.dumps(kept), encoding="utf-8")
    r, out, kept = series_round(p, 2)
    expect(all(min(w) >= 0.01 for w in kept.values()), f"the round keeps likelihoods within the floor: {kept}", r)


def test_search_mutation_and_crossover_only_combine_the_written_alternatives(base):
    r, out, order = two_rounds(base, grid(6), first=grid(6), budget=60)
    arms = out["counts"].get("arm_picks")
    expect(arms and arms["mutate"] > 0 and arms["cross"] > 0, f"the second round should mutate and cross over: {out['counts']}", r)
    for line in order:
        words = line.split()
        expect([w[4] for w in words] == list("abcdef") and all(w[5] in "012" for w in words),
               f"every candidate holds one written alternative of each choice point: {line}", r)


def test_search_first_round_of_a_template_neither_mutates_nor_crosses_over(base):
    log = Path(base) / "order.log"
    p = search_project(base, files={"tools/search_build.py": ORDER_BUILD_PY.replace("LOG", repr(str(log)))})
    tune(p, workers=1, budget=40)
    r, out = search(p, grid(6))
    expect(out is not None and "arm_picks" not in out["counts"], f"a first block has no parents: {out}", r)


def load_tool():
    """decomp.py as a module, for the one rule no command line can set up: how the samplers' shares move."""
    import importlib.util
    kept, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec = importlib.util.spec_from_file_location("decomp_tool", TOOL)
        tool = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(tool)
    finally:
        sys.dont_write_bytecode = kept
    return tool


def share_of_arms(tool, rewarded, picks=150):
    """Run the arms for `picks` picks where only candidates of the `rewarded` sampler bring the best score down."""
    import random
    template = tool.parse_template(grid(6))
    rng = random.Random(3)
    sampler = tool.Sampler(template, set(), [0], None, rng)
    parents = [(1000.0, f"o{i}", v) for i, v in enumerate(([1] * 6, [2] * 6, [0, 1, 2, 0, 1, 2]))]
    arms = tool.Arms(sampler, parents, rng)
    results, best = [{"seed": 0, "differ_bytes": 1000.0, "object": "o-base"}], 1000.0
    for _ in range(picks):
        sampler.learn(results)
        arms.learn(results)
        seed = arms.pick()
        d = best * 0.95 if arms.owner[seed] == rewarded else 5000.0
        best = min(best, d)
        # A rewarded candidate carries no object hash, so it never becomes a parent: the parents stay
        # as diverse as they began, and only the share each sampler earns by its gains is measured.
        results.append({"seed": seed, "differ_bytes": d, "object": None if d < 5000.0 else f"s{seed}"})
    return arms.picked


def test_search_gives_a_sampler_that_keeps_finding_gains_a_larger_share_of_the_compiles(base):
    tool = load_tool()
    for winner in ("mutate", "cross"):
        got = share_of_arms(tool, winner)
        others = [n for a, n in got.items() if a != winner]
        expect(got[winner] > 1.5 * max(others), f"the sampler that finds gains should lead: {got}")
        expect(min(others) >= 0.05 * sum(got.values()), f"a sampler that fell behind keeps a share: {got}")


def test_search_advises_stopping_after_two_rounds_with_no_new_best_score(base):
    p = search_project(base)
    r, out = search(p, NEVER)
    expect(out is not None and "stop" not in out, f"one flat round is no reason to stop: {out}", r)
    r, out = search(p, wide(2))
    expect(out is not None and "no new best" in out.get("stop", ""), f"two flat rounds should carry stop advice: {out}", r)
    expect("repeat" not in out, f"a round that built its candidates is no repeat: {out}", r)
    r, out = search(p, MATCHING)
    expect(out is not None and out["end"] == "match" and "stop" not in out, f"a round that matches carries none: {out}", r)


def test_search_stop_advice_counts_flat_rounds_across_a_check_that_scores_no_better(base):
    p = search_project(base)
    search(p, NEVER)
    r, out = search(p, wide(2))
    expect(out is not None and "2 rounds" in out.get("stop", ""), f"two flat rounds: {out}", r)
    check_with(p, 9, "--category", "register-allocation")
    r, out = search(p, wide(3))
    expect(out is not None and out.get("stop", "").startswith("3 rounds"), f"the check is passed over: {out}", r)


def test_search_stop_advice_restarts_after_a_check_that_scores_lower_than_every_earlier_attempt(base):
    p = search_project(base, source=MARK + "int f(void) { " + "int WRONG; " * 2 + "return 1; }\n")  # 4 bytes
    r, out = search(p, NEVER)
    expect(out is not None and out["best"]["differ_bytes"] == 4, f"the rounds score no better than the check: {out}", r)
    r, out = search(p, wide(2))
    expect(out is not None and "2 rounds" in out.get("stop", ""), f"two flat rounds: {out}", r)
    check_with(p, 1, "--category", "register-allocation")
    r, out = search(p, wide(3))
    expect(out is not None and "stop" not in out, f"a new best by hand restarts the count: {out}", r)


def test_search_stop_advice_counts_from_the_last_match_on(base):
    p = search_project(base)
    search(p, NEVER)
    search(p, wide(2))
    r, out = search(p, MATCHING)
    expect(out is not None and out["end"] == "match" and "stop" not in out, f"a matching round holds none: {out}", r)
    check_with(p, 1, "--category", "register-allocation")
    r, out = search(p, wide(3))
    expect(out is not None and "stop" not in out, f"the first flat round after the match: {out}", r)
    r, out = search(p, wide(4))
    expect(out is not None and out.get("stop", "").startswith("2 rounds"), f"the second says 2 rounds: {out}", r)


# ---------- template search: a round with nothing new ----------

# NEVER with one more alternative: four of its six candidates are NEVER's own, and two are new.
NEVER_AND_MORE = NEVER.replace("int WRONG_c;)", "int WRONG_c;, int WRONG_h; int WRONG_i; int WRONG_j;)", 1)


def test_search_refuses_a_template_with_no_choice_point_before_any_build(base):
    p, builds = counting_project(base)
    built = builds()
    r, out = search(p, STUCK)
    expect(r.returncode != 0 and out is None, "a plain source file is no template", r)
    expect("choice point" in r.stderr and "check" in r.stderr,
           f"the message names the missing choice point and points to check: {r.stderr!r}", r)
    expect(builds() == built, "nothing is built for it", r)
    expect(len(trail(p)) == 1, f"and it is no attempt: {trail(p)}", r)
    r, out = search(p, MARK + "int f(void) { PERM_IGNORE(int WRONG_now;) return 1; }\n")
    expect(r.returncode != 0 and "choice point" in r.stderr, "PERM_IGNORE is no choice point either", r)
    expect(builds() == built, "nothing is built for it", r)


def test_search_marks_a_second_run_of_an_unchanged_template_a_repeat(base):
    p, builds = counting_project(base)
    r, first = search(p, TWINS)
    expect(first is not None and "repeat" not in first, f"the first run builds, so it is no repeat: {first}", r)
    built, before = builds(), trail(p)
    r, again = search(p, TWINS)
    expect(again is not None and again.get("repeat") is True, f"the second run should be marked a repeat: {again}", r)
    expect(builds() == built and again["counts"]["compiled"] == 0, "a repeat builds nothing", r)
    expect(again["best"] == first["best"], "a repeat still returns its summary", r)
    expect(trail(p) == before, f"a repeat adds no record to the check trail: {trail(p)}", r)


def test_search_repeats_do_not_count_towards_stop_advice(base):
    p = search_project(base)
    r, out = search(p, NEVER)
    expect(out is not None and "stop" not in out and "repeat" not in out, f"one real round: {out}", r)
    for _ in range(2):
        r, out = search(p, NEVER)
        expect(out is not None and out.get("repeat") is True and "stop" not in out,
               f"a repeat run gives no stop advice: {out}", r)
    expect([e["by"] for e in trail(p)] == ["check", "search"], f"the repeats are no attempts: {trail(p)}", r)
    r, out = search(p, wide(2))
    expect(out is not None and "repeat" not in out and "no new best" in out.get("stop", ""),
           f"a second real round with no new best score still carries stop advice: {out}", r)


def test_search_round_that_builds_one_new_candidate_is_no_repeat(base):
    p = search_project(base)
    r, out = search(p, NEVER)
    expect(out is not None and out["counts"]["compiled"] == 4, f"the first round builds its four candidates: {out}", r)
    r, out = search(p, NEVER_AND_MORE)
    expect(out is not None and out["counts"]["cache_hits"] == 4 and out["counts"]["compiled"] == 2,
           f"four candidates come from the cache and two are built: {out and out['counts']}", r)
    expect("repeat" not in out, f"a round that builds a candidate is no repeat: {out}", r)
    expect([e["by"] for e in trail(p)] == ["check", "search", "search"], f"it counts as an attempt: {trail(p)}", r)
    expect("no new best" in out.get("stop", ""), f"and towards stop advice, as before: {out}", r)


def test_search_logs_a_repeat_marked_with_the_round_it_repeated(base):
    p, builds = counting_project(base)
    for template in (TWINS, TWINS, NEVER):
        r, out = search(p, template)
        expect(out is not None, "the round should run", r)
    mine = [x for x in perf_log(p) if x["kind"] == "block"]
    expect([(x["round"], x.get("repeat")) for x in mine] == [(1, None), (1, True), (2, None)],
           f"round 1, its repeat (numbered 1, marked), then round 2: {[(x['round'], x.get('repeat')) for x in mine]}", r)
    expect([x["block"] for x in mine] == [1, 2, 3], f"every record takes a block number: {mine}", r)
    expect(len({x["round"] for x in mine if not x.get("repeat")}) == 2, "no two counted rounds share a number", r)
    expect([e["by"] for e in trail(p)].count("search") == 2, f"the trail holds 2 search records: {trail(p)}", r)


def test_search_repeat_leaves_the_round_end_time_so_the_next_block_is_not_shortened(base):
    build = PY + ' "{tools}/slow_build.py" "{source}" "{obj}"'
    p = search_project(base, config={"build": build}, files={"tools/slow_build.py": SLOW_BUILD_PY})
    tune(p, workers=1, floor_s=1, floor_compiles=3, ceiling_s=60)
    r, out = search(p, TWINS)
    expect(out is not None and "repeat" not in out, f"round 1 builds: {out}", r)
    ended = p.root / ".decomp" / "search" / TID / "ended"
    ended.write_text(str(time.time() - 40), encoding="utf-8")  # round 1 ended 40 s ago
    r, out = search(p, TWINS)
    expect(out is not None and out.get("repeat") is True, f"the same template is a repeat: {out}", r)
    expect(time.time() - float(ended.read_text(encoding="utf-8")) >= 40, "a repeat does not write the round-end time", r)
    r, out = search(p, wide(4))
    expect(out is not None, "round 2 runs", r)
    rec = [x for x in perf_log(p) if x["kind"] == "block"][-1]
    expect(rec["model_latency_s"] >= 40, f"the latency is measured from round 1's end: {rec}", r)
    expect(rec["wall_s"] > 1 and out["counts"]["compiled"] >= 3,
           f"the block runs past the floor's seconds, for the floor's compiles: {rec}", r)


def test_search_repeat_starts_no_background_search(base):
    p = search_project(base, config={"build": PY + ' "{tools}/bare_build.py" "{source}" "{obj}"'},
                       files={"tools/bare_build.py": BARE_BUILD_PY})
    template = wide(8, ("/* {c}0 */", "/* {c}1 */"))
    tune(p, workers=1, plateau_compiles=8)
    r, out = search(p, template)
    expect(out is not None and out["end"] == "plateau" and out["counts"]["compiled"] == 9,
           f"the first round ends on a plateau after its sweep: {out}", r)
    forget_latency(p)  # the round's ceiling is the setting, not the seconds since the first round
    tune(p, workers=1, plateau_compiles=8, background=1)
    try:
        r, out = search(p, template)
        expect(out is not None and out["end"] == "plateau" and out.get("repeat") is True,
               f"the same template ends on the same plateau, from the cache: {out}", r)
        expect("continues_s" not in out and not background_folder(p).exists(),
               f"a repeat leaves no background search: {out}", r)
    finally:
        stop_background(p)


# ---------- template search: background search ----------

# A fake compiler that takes 0.3 s and logs when each build starts and ends, with the TAG_ word its
# source holds. On a candidate holding HANG it first starts a grandchild that keeps adding to a
# heartbeat file for up to 12 minutes, then hangs for 15.
BG_BUILD_PY = """import os, re, subprocess, sys, time
src, obj, folder = sys.argv[1:4]
text = open(src).read()
tag = (re.findall(r"TAG_([a-z]+)", text) or ["none"])[0]
os.makedirs(folder, exist_ok=True)
def note(what):
    open(os.path.join(folder, "builds.log"), "a").write("%s %s %.3f%s" % (tag, what, time.time(), chr(10)))
note("start")
if "HANG" in text:
    code = "import sys, time" + chr(10) + "for i in range(7200):" + chr(10) + "    open(sys.argv[1], 'a').write('x')" + chr(10) + "    time.sleep(0.1)"
    subprocess.Popen([sys.executable, "-c", code, os.path.join(folder, "beat")])
    time.sleep(900)
time.sleep(0.3)
open(obj, "w").write(text)
note("end")
"""
# The sweep builds the baseline, then each alternative in turn: the one that hangs is the fourth build.
HANGING = MARK + ("int f(void) { PERM_GENERAL(int WRONG_a;, int WRONG_b; int WRONG_c;, "
                  "int WRONG_d; int WRONG_e; int WRONG_f;, int HANG;) return 1; }\n")


# The search's hang limit, floor and start, above the fake hang's 15 minutes: a search left in the hang stays
# there until a case stops it, however late that comes.
HANG_LIMIT = {"hang_floor_s": 3600, "hang_start_s": 3600}


def background_project(base, folder=None, **search):
    """A search project with the slow fake compiler, whose blocks end after half a second and search on in the background."""
    folder = Path(folder or Path(base) / "bg")
    build = PY + f' "{{tools}}/bg_build.py" "{{source}}" "{{obj}}" "{folder.as_posix()}"'
    p = search_project(base, config={"build": build}, files={"tools/bg_build.py": BG_BUILD_PY})
    tune(p, **dict({"workers": 1, "deadline_s": 0.5, "ceiling_s": 30, "background": 1}, **search))
    return p


def background_folder(p):
    return p.root / ".decomp" / "search" / TID / "background"


def background_tried(p):
    """How many candidates the running background search has written down."""
    f = background_folder(p) / "results.jsonl"
    return len(f.read_text().splitlines()) if f.exists() else 0


def wait_for(cond, seconds=40):
    end = time.time() + seconds
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.1)
    return False


def stop_background(p, **kw):
    """Stop a project's background search. Returns (process, what it reports or None)."""
    r = p.run("search", TID, "--stop", **kw)
    try:
        return r, json.loads(r.stdout.splitlines()[0])["background"]
    except (ValueError, IndexError, KeyError):
        return r, None


def test_search_returns_while_its_background_search_goes_on(base):
    p = background_project(base)
    began = time.time()
    r, out = search(p, wide(8))
    took = time.time() - began
    try:
        expect(out is not None and out["end"] == "deadline", f"the block should end on its deadline: {out}", r)
        expect(0 < out.get("continues_s", 0) <= 30, f"the summary says the search goes on, up to the ceiling: {out}", r)
        expect(took < 20, f"search should return long before the 30 s ceiling, it took {took:.1f} s", r)
        before = background_tried(p)
        expect(wait_for(lambda: background_tried(p) >= before + 2), "the background search should keep building candidates")
        expect(not (background_folder(p) / "done.json").exists(), "and still be running")
    finally:
        stop_background(p)


def test_the_next_search_reports_what_the_background_search_found(base):
    p = background_project(base)
    try:
        r, out = search(p, wide(8))
        expect(out is not None and out.get("continues_s"), f"the search should go on in the background: {out}", r)
        expect(wait_for(lambda: background_tried(p) >= 2), "the background search should build candidates")
        tune(p, workers=1)
        r, out = search(p, NEVER)
        expect(out is not None and out["end"] == "exhausted" and out["best"] == {"code": "A1 B0", "differ_bytes": 4},
               f"the new template is searched as usual: {out}", r)
        found = out.get("background")
        expect(found is not None and found["end"] == "stopped" and found["tried"] >= 2,
               f"the summary reports the background search, stopped by this call: {out}", r)
        picks = [int(word[1:]) for word in found["best"]["code"].split()]
        expect(found["best"]["differ_bytes"] == 20 and len(picks) == 8 and sum(picks) == 1,
               f"its best is a one-change candidate of the old template: {found}", r)
        expect(not background_folder(p).exists(), "the background search's files are cleared away")
        r, out = search(p, NEVER)
        expect(out is not None and "background" not in out, f"a background search is reported once: {out}", r)
    finally:
        stop_background(p)


def expect_collected_report(p, r, code, word):
    """A refused call that had collected a background search: one JSON line holding the report, the refusal as it was."""
    lines = r.stdout.splitlines()
    expect(len(lines) == 1, f"standard output holds one line: {r.stdout!r}", r)
    out = json.loads(lines[0])
    found = out.get("background")
    expect(list(out) == ["background"] and isinstance(found, dict), f"the line holds the report alone: {out}", r)
    expect(found["end"] in ("stopped", "exhausted") and found["tried"] >= 2 and "differ_bytes" in found.get("best", {}),
           f"it is the search's report: {found}", r)
    expect(r.returncode == code and word in r.stderr, f"the refusal and its exit code are unchanged: {r.stderr!r}", r)
    expect(not background_folder(p).exists(), "the background search's files are cleared away")
    r, found = stop_background(p)
    expect(r.returncode == 0 and found is None, f"the search is reported once: {found}", r)


def test_a_search_refused_for_no_choice_point_still_prints_the_background_report_it_collected(base):
    p = background_project(base)
    try:
        r, out = search(p, wide(8))
        expect(out is not None and out.get("continues_s"), f"the search should go on in the background: {out}", r)
        expect(wait_for(lambda: background_tried(p) >= 2), "the background search should build candidates")
        r, out = search(p, STUCK)
        expect_collected_report(p, r, 1, "choice point")
    finally:
        stop_background(p)


def test_a_search_refused_for_a_misspelt_constant_still_prints_the_background_report_it_collected(base):
    p = background_project(base)
    try:
        r, out = search(p, wide(3))
        expect(out is not None and out.get("continues_s"), f"the search should go on in the background: {out}", r)
        # The search ends by itself first: stopping a live one reads the block constants, and is refused before it collects.
        expect(wait_for(lambda: (background_folder(p) / "done.json").exists()), "the background search should end by itself")
        tune(p, deadline=1)
        r, out = search(p, NEVER)
        expect_collected_report(p, r, 1, "deadline_s")
    finally:
        tune(p)
        stop_background(p)


def test_a_natural_match_found_in_the_background_is_returned_and_the_new_template_dropped(base):
    p = background_project(base)
    try:
        r, out = search(p, MATCHING)
        expect(out is not None and out["end"] == "deadline" and out.get("continues_s"),
               f"the block should end before it reaches the match: {out}", r)
        expect(wait_for(lambda: (background_folder(p) / "done.json").exists()), "the background search should end on the match")
        attempts = len(trail(p))
        tune(p, workers=1)
        r, out = search(p, NEVER)
        expect(out is not None and out["end"] == "match" and out["best"] == {"code": "A1 B2", "differ_bytes": 0},
               f"the call returns the background's match, named in the old template's choices: {out}", r)
        expect(Path(out["winner"]).read_text() == MARK + "int f(void) { int right_a; int right_b; return 1; }\n",
               "the winner is the old template's matching candidate", r)
        expect(out["background"]["natural"] is True and "discarded" in out["background"],
               f"the summary says the new template was not searched: {out}", r)
        expect(len(trail(p)) == attempts, "the dropped template is no attempt")
        r = p.run("search", TID, "--detail", "A1 B2")
        expect(r.returncode == 0 and json.loads(r.stdout.splitlines()[0])["result"] == "bytes-match",
               "the kept round is still the old template's, with the background's results", r)
    finally:
        stop_background(p)


def hung_background(base):
    """A project whose background search is stuck in a compile that hangs. Returns (project, the grandchild's heartbeat)."""
    p = background_project(base, **HANG_LIMIT)
    beat = Path(base) / "bg" / "beat"
    r, out = search(p, HANGING)
    expect(out is not None and out.get("continues_s"), f"the search should go on in the background: {out}", r)
    if not wait_for(lambda: beat.exists() and beat.stat().st_size > 0):
        stop_background(p)
        expect(False, "the background search should reach the compile that hangs")
    return p, beat


def expect_background_dead(p, beat, r):
    size = beat.stat().st_size
    time.sleep(0.6)
    expect(beat.stat().st_size == size, "the compile's grandchild should be dead: its heartbeat still grows", r)
    expect(not background_folder(p).exists(), "the background search's files are cleared away", r)
    left = sorted(f.name for f in slot_folder(p).iterdir())
    expect(left == [], f"the background search should hold no slot and no heartbeat in the pool: {left}", r)


def test_search_stop_ends_the_background_search_and_its_children(base):
    p, beat = hung_background(base)
    r, found = stop_background(p)
    expect(r.returncode == 0 and found is not None and found["end"] == "stopped" and found["tried"] >= 1,
           f"the stop form reports what the background search found: {r.stdout}", r)
    expect_background_dead(p, beat, r)
    r, found = stop_background(p)
    expect(r.returncode == 0 and found is None and '"background": null' in r.stdout, "with none running it says so", r)


def test_release_ends_the_background_search_and_its_children(base):
    p = background_project(base, **HANG_LIMIT)
    r = p.run("claim", TID, "--by", "w1")
    expect(r.returncode == 0, "claim should pass", r)
    beat = Path(base) / "bg" / "beat"
    try:
        r, out = search(p, HANGING)
        expect(out is not None and out.get("continues_s"), f"the search should go on in the background: {out}", r)
        expect(wait_for(lambda: beat.exists() and beat.stat().st_size > 0), "the background search should reach the hang")
        r = p.run("release", TID)
        expect(r.returncode == 0 and f"{TID} -> open" in r.stdout, "release to open", r)
        expect_background_dead(p, beat, r)
    finally:
        stop_background(p)


def build_starts(folder, tag):
    """When each build of the sources tagged `tag` started, in order."""
    lines = [x.split() for x in (Path(folder) / "builds.log").read_text().splitlines()]
    return sorted(float(x[2]) for x in lines if len(x) == 3 and x[0] == tag and x[1] == "start")


def test_a_foreground_block_gets_its_slots_back_from_a_background_search(base):
    folder = Path(base) / "bg"
    one = background_project(sub(base, "one"), folder, workers=2, slots=2, ceiling_s=60)
    two = background_project(sub(base, "two"), folder)
    shared = {"DECOMP_LOCAL": str(one.root / ".decomp")}  # one machine folder: its settings and its pool

    def run(p, tag):
        path = p.base / "template.c"
        path.write_text(wide(8).replace("int f(void) {", f"int f(void) {{ /* TAG_{tag} */"), encoding="utf-8")
        r = p.run("search", TID, str(path), env=shared)
        return r, json.loads(r.stdout.splitlines()[0]) if r.stdout.startswith("{") else None

    try:
        r, out = run(one, "one")
        expect(out is not None and out.get("continues_s"), f"the first search should go on in the background: {out}", r)
        returned = time.time()
        expect(wait_for(lambda: len([t for t in build_starts(folder, "one") if t > returned]) >= 2),
               "the background search should be building on both slots")
        r, out = run(two, "two")
        expect(out is not None and out["end"] == "deadline", f"the second search should run its block: {out}", r)
        built = out["counts"]["compiled"]
        expect(built >= 2, f"the foreground block should get slots while a background search wants them all: {out}", r)
        mine = build_starts(folder, "two")[:2 + built]  # the calibration's two builds, then the block's
        yielded = [t for t in build_starts(folder, "one") if mine[0] < t < mine[-1]]
        expect(len(yielded) <= 2, "the background search should start no build while the foreground block runs, beyond "
               f"what it had in hand: it started {len(yielded)} in {mine[-1] - mine[0]:.1f} s", r)
        ended = time.time()
        expect(wait_for(lambda: any(t > ended for t in build_starts(folder, "one"))),
               "the background search should take its slots again once the foreground block has ended")
    finally:
        stop_background(one, env=shared)
        stop_background(two, env=shared)


def kept_log(p):
    return p.root / ".decomp" / "search" / TID / "background.log"


def forget_latency(p):
    """Drop when the last round ended, so the next round's ceiling is the setting and not the seconds since."""
    (p.root / ".decomp" / "search" / TID / "ended").unlink()


def waits_on(p, name):
    """Whether the running background search has logged that it waits on the foreground search `name`."""
    log = background_folder(p) / "log"
    return log.exists() and name in log.read_text(encoding="utf-8", errors="replace")


def test_a_background_search_that_built_nothing_leaves_its_log(base):
    p = background_project(base)
    try:
        writer(p, "4242-feed", -600)  # another search's foreground block, for as long as the test runs
        r, out = search(p, wide(8))
        expect(out is not None and out.get("continues_s"), f"the search should go on in the background: {out}", r)
        expect(wait_for(lambda: waits_on(p, "4242-feed")), "the background search should wait on the foreground block")
        r, found = stop_background(p)
        expect(found is not None and found["tried"] == 0, f"it should have built nothing: {r.stdout}", r)
        expect(found.get("log") and Path(found["log"]) == kept_log(p) and kept_log(p).exists(),
               f"the report names the kept log, beside the round's files: {found}", r)
        first = kept_log(p).read_text(encoding="utf-8", errors="replace")
        expect("4242-feed" in first, f"the log names the foreground search it waited on: {first}", r)
        expect(not background_folder(p).exists(), "the background search's other files are cleared away", r)

        (slot_folder(p) / "4242-feed.writer").unlink()
        forget_latency(p)
        r, out = search(p, wide(7))
        expect(out is not None and out.get("continues_s"), f"the search should go on in the background: {out}", r)
        expect(wait_for(lambda: background_tried(p) >= 2), "with no foreground block the background search builds")
        r, found = stop_background(p)
        expect(found is not None and found["tried"] >= 2 and "log" not in found,
               f"a background search that tried candidates keeps no log: {found}", r)
        expect(kept_log(p).read_text(encoding="utf-8", errors="replace") == first, "the last kept log stays as it was", r)

        writer(p, "4343-beef", -600)
        forget_latency(p)
        r, out = search(p, wide(6))
        expect(out is not None and out.get("continues_s"), f"the search should go on in the background: {out}", r)
        expect(wait_for(lambda: waits_on(p, "4343-beef")), "the background search should wait on the foreground block")
        r, found = stop_background(p)
        expect(found is not None and found["tried"] == 0 and found.get("log"), f"it should have built nothing: {r.stdout}", r)
        last = kept_log(p).read_text(encoding="utf-8", errors="replace")
        expect("4343-beef" in last and "4242-feed" not in last, f"the new log replaces the last kept one: {last}", r)
    finally:
        stop_background(p)


def run_waiting_background_search(base, workers):
    """A background search with a short time, left waiting on another search's foreground heartbeat that stays fresh.

    Returns (project, the builds folder, when the starting call returned, the collected report, the call's result)."""
    folder = Path(base) / "bg"
    p = background_project(base, folder, workers=workers, slots=workers, ceiling_s=4)
    writer(p, "4242-feed", -600)
    path = p.base / "template.c"
    path.write_text(wide(8).replace("int f(void) {", "int f(void) { /* TAG_one */"), encoding="utf-8")
    r = p.run("search", TID, str(path))
    returned = time.time()
    out = json.loads(r.stdout.splitlines()[0]) if r.stdout.startswith("{") else None
    expect(out is not None and out.get("continues_s"), f"the search should go on in the background: {out}", r)
    expect(wait_for(lambda: (background_folder(p) / "done.json").exists()), "the background search ends by itself", r)
    r, found = stop_background(p)
    return p, folder, returned, found, r


def a_background_search_that_waited_its_whole_budget(base, workers):
    p, folder, returned, found, r = run_waiting_background_search(base, workers)
    try:
        expect(found is not None and found["end"] == "deadline" and found["tried"] == 0
               and found.get("waited_on_foreground") is True, f"it reports that it waited its whole budget: {found}", r)
        expect(found.get("log") and Path(found["log"]).exists(), f"the report names a log that exists: {found}", r)
        log = Path(found["log"]).read_text(encoding="utf-8", errors="replace")
        waiting = log.find("waiting on the foreground: 4242-feed")
        ended = log.find("ended: deadline, waited its whole budget on the foreground: 4242-feed, no build started")
        expect(0 <= waiting < ended, f"the log holds the waiting line, then the ended line: {log}", r)
        later = [t for t in build_starts(folder, "one") if t > returned]
        expect(not later, f"no build of the background search started: {later}", r)
    finally:
        stop_background(p)


def test_a_background_search_starts_no_build_after_its_time_and_says_it_waited_on_the_foreground(base):
    a_background_search_that_waited_its_whole_budget(base, 1)


def test_a_background_search_with_several_workers_starts_no_build_after_its_time(base):
    a_background_search_that_waited_its_whole_budget(base, 3)


def test_a_background_search_whose_foreground_clears_before_its_time_builds_and_reports_no_wait(base):
    p = background_project(base, ceiling_s=30)
    try:
        beat = writer(p, "4242-feed", -600)
        r, out = search(p, wide(8))
        expect(out is not None and out.get("continues_s"), f"the search should go on in the background: {out}", r)
        expect(wait_for(lambda: waits_on(p, "4242-feed")), "the background search should wait on the foreground block")
        beat.unlink()
        expect(wait_for(lambda: background_tried(p) >= 2), "once the foreground is clear the background search builds")
        r, found = stop_background(p)
        expect(found is not None and found["tried"] >= 2 and "waited_on_foreground" not in found and "log" not in found,
               f"it reports what it tried and no wait: {found}", r)
    finally:
        stop_background(p)


def test_a_background_search_does_not_yield_to_the_call_that_started_it(base):
    p = background_project(base)
    try:
        r, out = search(p, wide(8))
        expect(out is not None and out.get("continues_s"), f"the search should go on in the background: {out}", r)
        caller = json.loads((background_folder(p) / "spawn.json").read_text()).get("writer")
        expect(caller, "the background search is told the name its caller had in the pool", r)
        beat = writer(p, caller, -600)  # the call has exited, and its heartbeat in the pool is still fresh
        before = background_tried(p)
        expect(wait_for(lambda: background_tried(p) >= before + 2, seconds=out["continues_s"]),
               "the background search should build candidates within its budget", r)
        expect(beat.exists(), "the caller's heartbeat stayed in the pool all the while", r)
    finally:
        stop_background(p)


def test_collecting_a_background_search_stuck_in_a_compile_is_bounded(base):
    p, beat = hung_background(base)
    began = time.time()
    r, found = stop_background(p)
    took = time.time() - began
    expect(r.returncode == 0 and found is not None and found["end"] == "stopped",
           f"the stop form returns what the background search had: {r.stdout}", r)
    expect(took < 15, f"collecting should wait no longer than its 10 s bound, it took {took:.1f} s", r)
    expect("overrun" not in found and "error" not in found and found.get("ran_s") is not None and found.get("budget_s"),
           f"a search stopped within its time is no overrun and no error, and the report holds its seconds: {found}", r)
    expect_background_dead(p, beat, r)


def once_a_search_is_in_the_pool(p, act):
    """Start a thread that calls act(the heartbeat) once, as soon as a foreground search has joined the slot pool.

    By then the search has read its settings, and its block is still to run. An act that raises
    OSError is tried again. Returns (the names of the heartbeats acted on, a function that ends the thread).
    """
    import threading
    slots, seen, done = slot_folder(p), [], threading.Event()

    def watch():
        while not (seen or done.is_set()):
            for beat in slots.glob("*.writer"):
                if beat.name.startswith("bg-") or seen:
                    continue
                try:
                    act(beat)
                    seen.append(beat.name)
                except OSError:
                    pass
            time.sleep(0.005)

    thread = threading.Thread(target=watch, daemon=True)
    thread.start()

    def end():
        done.set()
        thread.join()
    return seen, end


def test_a_background_search_that_dies_of_an_error_reports_it_and_its_log_holds_the_traceback(base):
    p = background_project(base)
    local = p.root / ".decomp" / "local.json"
    settings = local.read_text()
    # The settings file stops being JSON once the call has read it: the background search it leaves raises on reading it.
    seen, end = once_a_search_is_in_the_pool(p, lambda beat: local.write_text("{ not JSON"))
    try:
        r, out = search(p, wide(8))
        end()
        expect(seen, "the test should have changed the settings file while the call's block ran", r)
        expect(out is not None and out.get("continues_s"), f"the search should go on in the background: {out}", r)
        expect(wait_for(lambda: (background_folder(p) / "done.json").exists()), "the background search should die of the error")
        local.write_text(settings)
        r, found = stop_background(p)
        expect(found is not None and found["end"] == "error" and "JSONDecodeError" in found.get("error", "")
               and found["tried"] == 0, f"a search that died of an error says so, with the error's text: {r.stdout}", r)
        log = kept_log(p).read_text(encoding="utf-8", errors="replace")
        expect(found.get("log") and "Traceback (most recent call last)" in log and "died of an error: " + found["error"] in log,
               f"the kept log holds the error and its traceback: {log}", r)
        expect(not background_folder(p).exists(), "the background search's other files are cleared away", r)
    finally:
        end()
        local.write_text(settings)
        stop_background(p)


def end_outright(pid):
    """Kill a process from outside, with no chance to write anything, and return once the host no longer runs it."""
    if os.name == "nt":
        def gone():  # the host knows no such process: taskkill fails
            return subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True).returncode != 0
    else:
        import signal
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass

        def gone():  # no such process, or a zombie that only waits to be reaped
            state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
            return not state or state.startswith("Z")
    expect(wait_for(gone, seconds=30), f"process {pid} should be gone once killed")


def test_a_background_search_killed_from_outside_is_collected_as_an_error_with_no_report(base):
    p = background_project(base)
    try:
        r, out = search(p, wide(8))
        expect(out is not None and out.get("continues_s"), f"the search should go on in the background: {out}", r)
        d = background_folder(p)
        expect(wait_for(lambda: (d / "run.json").exists() and "pid" in (d / "run.json").read_text()),
               "the background search should say which process it is")
        for pid in sorted({json.loads((d / "run.json").read_text())["pid"], int((d / "pid").read_text())}):
            end_outright(pid)
        expect(not (d / "done.json").exists(), "a killed process writes no report")
        r, found = stop_background(p)
        expect(r.returncode == 0 and found is not None and found["end"] == "error"
               and "left no report" in found.get("error", ""),
               f"a search whose process was gone with no report is an error that says so: {r.stdout}", r)
        expect(not background_folder(p).exists(), "the background search's files are cleared away", r)
    finally:
        stop_background(p)


def backdate_background(p, seconds):
    """Make a running background search read as started `seconds` earlier than it was. Returns its budget."""
    path = background_folder(p) / "spawn.json"
    spawn = json.loads(path.read_text())
    spawn["at"] -= seconds
    fresh = path.with_name("spawn.new")
    fresh.write_text(json.dumps(spawn))

    def swap():  # in one step, so the search never reads a half-written file; a reader can hold the old one a moment
        try:
            os.replace(fresh, path)
        except OSError:
            return False
        return True
    expect(wait_for(swap, seconds=20), "spawn.json should take the new start time")
    return spawn["budget_s"]


def test_a_background_search_alive_long_past_its_budget_is_collected_as_killed_and_marked_overrun(base):
    p, beat = hung_background(base)  # stuck in a compile, so its time's end does not end it
    budget = backdate_background(p, 600)
    r, found = stop_background(p)
    expect(r.returncode == 0 and found is not None and found["end"] == "killed" and found.get("overrun") is True,
           f"a search still alive long after its budget is killed, and the report marks the overrun: {r.stdout}", r)
    expect(found["budget_s"] == budget and found["ran_s"] > budget + 10,
           f"the report holds the seconds it ran against its budget: {found}", r)
    expect_background_dead(p, beat, r)


def test_a_heartbeat_the_call_could_not_remove_is_named_in_the_next_background_log(base):
    p = background_project(base)

    def hold(beat):
        """Turn the call's heartbeat into a folder that is not empty: no search can remove that, on any host."""
        if beat.is_file():
            beat.unlink()
        beat.mkdir(exist_ok=True)  # fails when the call wrote its heartbeat again in between: the next pass tries again
        (beat / "held").write_text("x")

    seen, end = once_a_search_is_in_the_pool(p, hold)
    try:
        r, out = search(p, wide(8))
        end()
        expect(seen, "the test should have held the call's heartbeat while its block ran", r)
        expect(r.returncode == 0 and out is not None and out.get("continues_s"),
               f"a heartbeat that cannot be removed fails nothing, and the search goes on in the background: {out}", r)
        line = f"could not remove the heartbeat {seen[0]}"

        def log():
            f = background_folder(p) / "log"
            return f.read_text(encoding="utf-8", errors="replace") if f.exists() else ""
        expect(wait_for(lambda: line in log() and "ready: " in log()),
               f"the background search's log should hold the line: {line}\n{log()}", r)
        text = log()
        expect(text.index("started: process") < text.index(line) < text.index("ready: "),
               f"the line is copied at the search's start: {text}", r)
    finally:
        end()
        stop_background(p)


def test_search_counts_the_seconds_it_spent_collecting_a_background_search(base):
    p = background_project(base)
    try:
        r, out = search(p, wide(8))
        expect(out is not None and out.get("continues_s"), f"the search should go on in the background: {out}", r)
        first = out["counts"]
        expect(isinstance(first.get("collect_s"), float) and 0 <= first["collect_s"] <= first["call_s"],
               f"a call with nothing to collect still states the seconds: {first}", r)
        expect(wait_for(lambda: background_tried(p) >= 1), "the background search should build candidates")
        tune(p, workers=1)
        r, out = search(p, NEVER)
        expect(out is not None and out.get("background"), f"the call collects the background search: {out}", r)
        c, rec = out["counts"], perf_log(p)[-1]
        expect(isinstance(c.get("collect_s"), float) and 0 <= c["collect_s"] <= c["call_s"],
               f"the summary's collecting seconds are no larger than the whole call's: {c}", r)
        expect(rec["collect_s"] == c["collect_s"] and rec["collect_s"] <= rec["call_s"],
               f"the performance record holds the same collecting seconds, within its own call seconds: {rec}", r)
    finally:
        stop_background(p)


# ---------- temp folders ----------

# A fake compiler that also writes down where it ran and the object and report paths it was given.
SEEN_BUILD_PY = """import json, os, sys
src, obj, report, log = sys.argv[1:5]
open(log, "a").write(json.dumps([os.getcwd(), obj, report]) + chr(10))
open(obj, "w").write(open(src).read())
"""
# A fake diff that reports a match once another process holds the object open. That process lets go
# when a file named `drop` appears in the folder it was given, or after a minute.
HOLD_PY = """import os, sys, time
obj, folder = sys.argv[1:3]
held = open(obj)
open(os.path.join(folder, "held"), "w").close()
end = time.time() + 60
while time.time() < end and not os.path.exists(os.path.join(folder, "drop")):
    time.sleep(0.05)
"""
HOLD_DIFF_PY = """import json, os, subprocess, sys, time
obj, folder, holder = sys.argv[1:4]
none = subprocess.DEVNULL
subprocess.Popen([sys.executable, holder, obj, folder], stdin=none, stdout=none, stderr=none)
end = time.time() + 30
while time.time() < end and not os.path.exists(os.path.join(folder, "held")):
    time.sleep(0.05)
print(json.dumps(dict(match=True, differ_bytes=0)))
"""
# A fake gh that is logged in, writes down each body file it is given, and answers a new issue with its address.
GH_PY = """import os, sys
args = sys.argv[2:]
if "--body-file" in args:
    body = args[args.index("--body-file") + 1]
    open(sys.argv[1], "a").write("%s %s%s" % (int(os.path.isfile(body)), body, chr(10)))
if args[:2] == ["issue", "create"]:
    print("https://github.com/o/r/issues/7")
"""


def expect_no_temp_left():
    """The shared assertion, made by the runner after every case: no project of the case holds, in the
    temp folder its tool runs were given, anything but what the case planted there."""
    for p in Project.made:
        left = p.temp_left()
        expect(not left, f"the tool left {len(left)} paths in the temp folder: {left[:6]}")


def in_state_folder(p, path):
    return Path(path).is_file() and (p.root / ".decomp").resolve() in Path(path).resolve().parents


def seen_project(base, **kw):
    """A project whose fake compiler writes down the paths it was given. Returns (project, a reader of them)."""
    log = Path(base) / "seen.jsonl"
    build = PY + f' "{{tools}}/seen_build.py" "{{source}}" "{{obj}}" "{{report}}" "{log.as_posix()}"'
    p = Project(base, config={"build": build}, files={"tools/seen_build.py": SEEN_BUILD_PY}, **kw)
    return p, lambda: [json.loads(x) for x in log.read_text().splitlines()]


def temp_parent(p, seen):
    """The one folder that holds the tool's temp folders, read from where a `check` put its object."""
    expect(p.run("check", TID).returncode == 0, "check should run")
    return Path(seen()[-1][1]).parent.parent


def worktrees(p):
    return [l for l in p.git("worktree", "list", "--porcelain").splitlines() if l.startswith("worktree ")]


def test_check_leaves_no_temp_folder_and_keeps_its_report_in_the_state_folder(base):
    ends = [("bytes-match", {}), ("differ", {"source": MARK + "int f(void) { return 2; }\n"}),
            ("build-fail", {"config": {"build": PY + ' -c "import sys;sys.exit(1)"'}}),
            ("guardrail", {"source": CLEAN + "void g(void) { __asm nop }\n"})]
    for d, (result, kw) in each(base, ends):
        p = Project(d, **kw)
        r, out = p.check()
        expect(out is not None and out["result"] == result, f"check should end as {result}", r)
        expect(not p.temp_left(), f"{result}: the temp folder should hold nothing: {p.temp_left()}", r)
        expect(in_state_folder(p, out["report"]), f"{result}: the report path should exist in the state folder", r)


def test_a_second_check_leaves_one_report_and_release_removes_it_with_the_winner(base):
    p = Project(sub(base, "plain"))
    r, first = expect_match(p)
    r, second = expect_match(p)
    report = Path(second["report"])
    expect(first["report"] == second["report"], "a ticket's report path is reused", r)
    expect([x.name for x in report.parent.iterdir()] == [report.name], "one report is left, not two", r)
    expect(report.read_text().count("symbols=") == 1, f"the second check replaces the report: {report.read_text()!r}", r)
    p = search_project(sub(base, "search"), status="claimed")
    r = p.run("check", TID, "--category", "register-allocation")
    report = Path(json.loads(r.stdout.splitlines()[0])["report"])
    r, out = search(p, MATCHING)
    expect(out is not None and out["end"] == "match", "the search should match", r)
    winner = Path(out["winner"])
    expect(in_state_folder(p, report) and in_state_folder(p, winner), "the report and the winner are kept", r)
    r = p.run("release", TID)
    expect(r.returncode == 0, "release should pass", r)
    expect(not report.exists() and not winner.exists(), "release removes the ticket's report and winning source", r)


def test_every_temp_folder_sits_under_one_parent_named_for_the_tool_and_the_project(base):
    p, seen = seen_project(base, source=MARK + "int f(void) { return 2; }\n")
    r = p.run("check", TID, "--category", "register-allocation")
    expect(r.returncode == 0, "check should run", r)
    r, out = search(p, MARK + "int f(void) { PERM_GENERAL(int WRONG_a;, int right_a; /* MATCH */) return 1; }\n")
    expect(out is not None and out["end"] == "match", "the search should match", r)
    p.advance("integrated")  # verify builds in a temp worktree
    r = p.run("revalidate")  # so does revalidate, with its report in a temp folder
    expect(r.returncode == 0, "revalidate should pass", r)
    inside = [Path(x) for line in seen() for x in line if x and p.tmp in Path(x).parents]
    parents = {x.relative_to(p.tmp).parts[0] for x in inside}
    kinds = {x.relative_to(p.tmp).parts[1].split("-")[0] for x in inside}
    expect(len(parents) == 1, f"every temp path should be under one parent: {sorted(parents)}")
    expect(len(kinds) >= 4, f"the paths seen should cover objects, a search, worktrees and a report: {sorted(kinds)}")
    name = parents.pop()
    expect(name.startswith("decomp-") and p.root.name in name, f"the parent is named for the tool and the project: {name}")


def test_revalidate_over_several_matched_tickets_leaves_no_temp_folder(base):
    third = "u0003-00403000"
    files = dict(second_ticket(), **{"src/u0003.c": f"// @decomp {third}\nint h(void) {{ return 3; }} /* MATCH */\n",
                                     f"tickets/u0003/{third}.md": ticket_text(third, "0x00403000", "src/u0003.c", "integrated")})
    p = Project(base, status="integrated", files=files)
    r = p.run("revalidate")
    expect(r.returncode == 0 and "revalidated 3 on main: 0 regressed" in r.stdout, "three tickets should be rebuilt", r)
    expect(not p.temp_left(), f"the temp folder should hold nothing: {p.temp_left()}", r)


def test_sync_removes_each_body_file_after_the_call_that_used_it(base):
    bin_dir, log = Path(base) / "fake-bin", Path(base) / "gh.log"
    bin_dir.mkdir()
    (bin_dir / "gh.py").write_text(GH_PY)
    if os.name == "nt":
        (bin_dir / "gh.cmd").write_text(f'@echo off\r\n{PY} "{bin_dir / "gh.py"}" "{log}" %*\r\n')
    else:
        (bin_dir / "gh").write_text(f'#!/bin/sh\nexec {PY} "{bin_dir / "gh.py"}" "{log}" "$@"\n')
        (bin_dir / "gh").chmod(0o755)
    p = gh_project(base)
    r = p.run("sync", env={"PATH": hermetic_path(base, bin_dir)})
    expect(r.returncode == 0 and "synced 1 unit issues" in r.stdout, "sync should mirror the unit and the progress", r)
    bodies = [line.split(" ", 1) for line in log.read_text().splitlines()]
    expect(len(bodies) == 2 and all(there == "1" for there, _ in bodies), f"gh should be given two body files: {bodies}", r)
    expect(all(p.tmp in Path(body).parents for _, body in bodies), f"each body is in the temp folder: {bodies}", r)
    expect(not p.temp_left(), f"the temp folder should hold nothing: {p.temp_left()}", r)


def test_a_temp_entry_two_days_old_is_swept_by_any_command_and_a_new_one_stays(base):
    p, seen = seen_project(base)
    parent = temp_parent(p, seen)
    expect(not parent.exists(), "a command that leaves nothing removes the parent too")
    old, new, tree = parent / "obj-old", parent / "obj-new", parent / "wt-old"
    p.planted.append(new)
    for folder in (old, new):
        folder.mkdir(parents=True)
        (folder / "u0001.obj").write_text("x")
    (parent / "old-file").write_text("x")
    p.git("worktree", "add", "-q", "--detach", str(tree), "main")  # as a killed command leaves one
    then = time.time() - 2 * 86400
    for entry in (old, tree, parent / "old-file"):
        os.utime(entry, (then, then))
    r = p.run("next")
    expect(r.returncode == 0, "next should run", r)
    expect(not old.exists() and not tree.exists() and not (parent / "old-file").exists(),
           f"entries two days old should be gone: {p.temp_left()}", r)
    expect((new / "u0001.obj").exists(), "an entry dated now may belong to a running command, and stays", r)
    expect(len(worktrees(p)) == 1, f"a swept worktree leaves git's list too: {worktrees(p)}", r)


def test_a_file_held_open_in_the_object_folder_does_not_fail_check(base):
    folder = Path(base) / "hold"
    folder.mkdir()
    diff = PY + f' "{{tools}}/hold_diff.py" "{{obj}}" "{folder.as_posix()}" "{{tools}}/hold.py"'
    p = Project(base, config={"diff": diff}, files={"tools/hold_diff.py": HOLD_DIFF_PY, "tools/hold.py": HOLD_PY})
    try:
        r, out = p.check()
        expect((folder / "held").exists(), "the object should be held open while check ends", r)
        expect(r.returncode == 0 and out is not None and out["result"] == "bytes-match" and "Traceback" not in r.all,
               "check should end as it would with no file held", r)
        if os.name == "nt":  # elsewhere an open file does not stop its removal
            expect(any(x.endswith(".obj") for x in p.temp_left()),
                   f"the held object stays, left to the sweep: {p.temp_left()}", r)
    finally:
        (folder / "drop").write_text("")

    def cleared():  # the sweep would take the folder a day later: the case takes it away itself
        for entry in p.tmp.iterdir():
            shutil.rmtree(entry, ignore_errors=True)
        return not p.temp_left()
    expect(wait_for(cleared), f"the holder should let go: {p.temp_left()}")


def test_a_temp_worktree_leaves_gits_list_also_when_the_command_ends_by_an_error(base):
    p = started_project(base)
    r = p.run("revalidate")
    expect(r.returncode == 0 and len(worktrees(p)) == 1, f"revalidate leaves no worktree listed: {worktrees(p)}", r)
    p.git("checkout", "-q", "-b", "c/bare", "main")
    p.git("rm", "-q", "tools/decomp.py")
    p.git("commit", "-q", "-m", "c/bare")
    p.git("checkout", "-q", "main")
    r = p.run("revalidate", "--candidate", "c/bare")
    expect(r.returncode == 2 and "holds no tools/decomp.py" in r.stderr, "the candidate should be refused in its worktree", r)
    expect(len(worktrees(p)) == 1 and not p.temp_left(),
           f"an error exit leaves no worktree listed or on disk: {worktrees(p)} {p.temp_left()}", r)
    p.branch("c/diff", {"decomp.json": config_with(p, build=PY + ' -c "import sys;sys.exit(1)"')})
    r = p.run("revalidate", "--candidate", "c/diff")
    expect(r.returncode == 5 and len(worktrees(p)) == 1, f"nor does a run that regressed: {worktrees(p)}", r)


def test_a_background_search_keeps_its_scratch_under_the_temp_parent_until_it_is_stopped(base):
    p = background_project(base)
    r, out = search(p, wide(8))
    try:
        expect(wait_for(lambda: background_tried(p) >= 1), "the background search should build candidates", r)
        scratch = Path(json.loads((background_folder(p) / "run.json").read_text())["scratch"])
        expect(scratch.is_dir() and scratch.parent.parent == p.tmp and scratch.parent.name.startswith("decomp-"),
               f"its scratch folder is under the temp parent: {scratch}")
        expect(all(x.startswith(scratch.relative_to(p.tmp).as_posix()) or x == scratch.parent.name for x in p.temp_left()),
               f"everything it makes is under its scratch folder: {p.temp_left()}")
    finally:
        stop_background(p)
    expect(not p.temp_left(), f"stopping it removes its scratch folder: {p.temp_left()}")


def test_a_case_receives_its_scratch_folder_in_resolved_form(base):
    expect(base == str(Path(base).resolve()), f"the scratch folder {base} differs from its resolved form {Path(base).resolve()}")


def test_the_tool_index_names_its_section_banners_in_order(base):
    import re
    source = TOOL.read_text(encoding="utf-8")
    banners = re.findall(r"^# -{10} (.+?) -{10}$", source, re.M)
    doc = ast.get_docstring(ast.parse(source), clean=True)
    start = doc.index("Sections, in file order: ") + len("Sections, in file order: ")
    index = " ".join(doc[start:].split()).rstrip(".").split("; ")
    expect(banners, "the tool should have section banners")
    expect(index == banners, f"the index names {index} but the banners are {banners}")


def rmtree(path):
    def retry(func, p, _):
        os.chmod(p, stat.S_IWRITE)
        func(p)
    shutil.rmtree(path, onerror=retry)


NO_MATCH_EXIT, COLLISION_EXIT = 2, 3


def module_level_collisions(source):
    """One message per module-level name that a def, a class or a plain assignment binds more than once."""
    seen, found = {}, []

    def bind(name, line):
        if name in seen:
            found.append(f"{name} is bound at line {seen[name]} and again at line {line}")
        else:
            seen[name] = line

    def targets(node):
        if isinstance(node, ast.Name):
            yield node.id
        elif isinstance(node, (ast.Tuple, ast.List)):
            for e in node.elts:
                yield from targets(e)

    for node in ast.parse(source).body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bind(node.name, node.lineno)
        elif isinstance(node, ast.Assign):
            for t in node.targets:
                for name in targets(t):
                    bind(name, node.lineno)
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            for name in targets(node.target):
                bind(name, node.lineno)
    return found


def select_cases(names, filters):
    """The case names the filters select, in order, and the filters that select none."""
    chosen, unmatched = set(), []
    for flt in filters:
        if flt in names:
            hit = {flt}
        else:
            words = flt.split("_")
            hit = {n for n in names if any(n.split("_")[i:i + len(words)] == words for i in range(len(n.split("_"))))}
        chosen |= hit
        if not hit:
            unmatched.append(flt)
    return [n for n in names if n in chosen] if filters else list(names), unmatched


def say(text):
    print(text, flush=True)


def main(argv=None, namespace=None, source=None):
    """Run a module's test_ cases. The module is this one unless a caller passes its globals and its file."""
    argv = sys.argv[1:] if argv is None else argv
    namespace = globals() if namespace is None else namespace
    source = Path(source or __file__)
    list_only = "--list" in argv
    filters = [a for a in argv if a != "--list"]
    clashes = module_level_collisions(source.read_text(encoding="utf-8"))
    if clashes:
        for c in clashes:
            say(f"COLLISION {source.name}: {c}")
        sys.exit(COLLISION_EXIT)
    names, unmatched = select_cases([n for n in namespace if n.startswith("test_")], filters)
    if unmatched:
        for f in unmatched:
            say(f"NO CASE matches the filter {f!r}")
        sys.exit(NO_MATCH_EXIT)
    if list_only:
        for n in names:
            say(n)
        sys.exit(0)
    failed = 0
    for name in names:
        base = str(Path(tempfile.mkdtemp(prefix="decomp-test-")).resolve())
        try:
            Project.made.clear()
            namespace[name](base)
            expect_no_temp_left()
            say(f"PASS {name}")
        except Exception as e:  # a crash in one case must not hide the others
            failed += 1
            say(f"FAIL {name}: {e if isinstance(e, AssertionError) else traceback.format_exc()}")
        finally:
            try:
                rmtree(base)
            except OSError:
                pass
    say(f"{len(names) - failed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
