#!/usr/bin/env python3
"""Project tool for byte-for-byte decompilation.

Copied into a decomp project's tools/ by decomp-setup and frozen at the
decomp-setup tag. It is the only writer of ticket statuses and ledger records.
Standard library only. Run from the project root: python tools/decomp.py <cmd>.

Sections are marked by a banner line `# ---------- name ----------`; search for it.
A new banner also goes in the index below, which a test compares with the banners.
Sections, in file order: environment; tickets; ledger; ticket lifecycle; build and
compare; commands; twins; port; check trail and the template-search gate; flag claims;
template search; template search: the priors, and which candidates a block tries when it cannot try
them all; template search: the compile-slot pool; template search: the compiler
launcher; template search: the block scheduler; template search: tuning and the
performance log; template search: learning across rounds, mutation, crossover, and
stop advice; calibration probes; background search.
"""
import argparse
import atexit
import codecs
import collections
import contextlib
import functools
import hashlib
import heapq
import itertools
import json
import math
import os
import random
import re
import shlex
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

TIERS = [("TINY", 25), ("SMALL", 256), ("MEDIUM", 511)]  # else LARGE
MATCHED = {"matched", "integrated", "revalidated"}
READY = ("open", "regressed")  # work a writer may claim
REGRESSABLE = tuple(sorted(MATCHED)) + ("regressed",)  # statuses a regress leaves, in `revalidate` and the lifecycle
BUSY = ("claimed", "bytes-match", "matched")  # a writer holds the unit
FINISHED = ("integrated", "revalidated")  # merged into the integration branch
STATUSES = {"open", "claimed", "blocked-reference", "blocked-contract", "bytes-match"} | MATCHED | {"regressed"}
CATEGORIES = {
    "build-fail", "reference-gap", "signedness", "width", "operator", "control-flow",
    "statement-order", "expression-shape", "register-allocation", "stack-layout",
    "data-layout", "calling-convention", "inlining", "optimization", "unit-order", "unknown",
}
BANNED = [
    (r"\b_{0,2}asm\b|\b__asm__\b", "assembly"),
    (r"\b_?_emit\b", "assembly"),
]
TRIGRAPH = re.compile(r"\?\?[=/'()!<>-]")
CONTINUATION = re.compile(r"\\[ \t]*$")
DIRECTIVE_PRAGMA = re.compile(r"\s*#\s*pragma\b")
PRAGMA_OPERATOR = re.compile(r"\b(__pragma|_Pragma)\b")
ATTRIBUTE = re.compile(r"\b(__attribute__|__attribute|__declspec|_declspec)\b")
BRACKET_ATTRIBUTE = re.compile(r"\[\[[^\[\]]*\]\]")
# Inside an attribute, in any compiler's spelling. No allowlist reaches these.
NAKED = re.compile(r"(?<![A-Za-z0-9])_*naked_*(?![A-Za-z0-9])")
PLACEMENT = re.compile(r"(?<![A-Za-z0-9])_*(section|allocate|code_seg|init_seg)_*(?![A-Za-z0-9])")
CHAR_LITERAL = re.compile(r"'(?:\\[^\n]|[^'\\\n]){1,4}'")
RAW_STRING = re.compile(r'R"([^()\\\s]{0,16})\(')
FAKEMATCH = re.compile(r"\bfakematch:")
IDENTIFIER = re.compile(r"\b[A-Za-z_]\w*")
MARKER = re.compile(r"@decomp [\w.-]+")  # the ticket's marker: no comment ban reads it
# The contract's lists of regexes. Their entries are the user's: this tool holds none.
PATTERN_KEYS = ("leftover_patterns", "comment_ban_patterns", "placeholder_patterns")
# The language's own byte types; scan adds each name a typedef or `using` in the project gives one of them.
BYTE_TYPES = (r"(?:(?:un)?signed\s+)?char", r"(?:std\s*::\s*)?u?int8_t", r"std\s*::\s*byte")
QUALIFIERS = r"(?:(?:const|volatile)\b\s*)*"
POINTER_TYPE = re.compile(
    r"\s*[A-Za-z_][\w\s]*(?:::\s*[A-Za-z_][\w\s]*)*(?:<[^()]*>\s*)?(?:\*\s*" + QUALIFIERS + r")+"
    r"|[\w\s*]+\(\s*\*[\s*]*\)\s*\([^()]*\)\s*")  # a pointer to a type, or to a function
POINTER_CAST_CPP = re.compile(r"\b(?:reinterpret|static)_cast\s*<[^<>()]*\*\s*" + QUALIFIERS + r">\s*$")
_ATOM = r"(?:(?:0[xX][0-9a-fA-F]+|\d+)[uUlL]*|sizeof\s*\([^()]*\))"
CONSTANT_TERM = re.compile(r"[\s(+-]*" + _ATOM + r"(?:[\s)]*(?:\*|<<)[\s(]*" + _ATOM + r")*[\s)]*")
# What type_definitions reads, in lexed code with directives and layout attributes blanked.
PREPROCESSOR = re.compile(r"^[ \t]*#(?:[^\n]*\\[ \t]*\n)*[^\n]*", re.M)
TYPE_ATTRIBUTE = re.compile(
    r"\b(?:__attribute__|__attribute|__declspec|_declspec|alignas|_Alignas)\s*\((?:[^()]|\((?:[^()]|\([^()]*\))*\))*\)"
    r"|\[\[[^\[\]]*\]\]")
TAG_DEFINITION = re.compile(r"\b(?P<key>struct|class|union|enum(?:\s+(?:class|struct))?)\s+(?P<name>[A-Za-z_]\w*)"
                            r"(?:\s+final)?\s*(?::(?!:)(?:::|[^;:{}()=])*)?\{")
UNNAMED_BODY = re.compile(r"\b(?P<key>struct|class|union)\s*\{")
POINTER_DECLARATOR = re.compile(r"\(\s*(?:\w+\s+|\w+\s*::\s*)*[*&^][*&^\s]*(?:(?:const|volatile)\s+)*([A-Za-z_]\w*)")
SELF_TYPEDEF = re.compile(r"\s*(?:(?:const|volatile)\s+)*(?:struct|class|union|enum)\s+([A-Za-z_]\w*)\s+\1\s*")
USING_ALIAS = re.compile(r"\busing\s+(?P<name>[A-Za-z_]\w*)\s*=(?P<of>[^;]*);")
INCLUDE = re.compile(r"[ \t\f\v]*#[ \t]*(include_next|include|import)\b[ \t]*(.*)")
INCLUDE_NAME = re.compile(r'"([^"\n]+)"|<([^>\n]+)>')
KEY = re.compile(r"[0-9A-Za-z_.]+")  # a function's key: the part of its ticket id after the unit
HEX = re.compile(r"(0[xX])?[0-9A-Fa-f]+")
SYMBOLS = "symbols.json"  # the symbol map: symbol name to address in the original
OPEN_THRESHOLD = 3
EARLY_WARNING_ATTEMPTS = 10
FIELDS = ["id", "unit", "address", "size", "tier", "source", "expected", "status", "claimed_by", "claimed_at"]


def die(msg, code=1):
    die.last = msg  # a background search that stops here quotes it in its report (see Background.died)
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(code)


def now():
    return int(time.time())


def git(*args, cwd=None, check=True):
    r = subprocess.run(["git", *args], cwd=cwd or ROOT, capture_output=True, text=True, errors="replace")
    if check and r.returncode != 0:
        die(f"git {' '.join(args)}: {r.stderr.strip()}")
    return r.stdout


def git_bytes(*args):
    r = subprocess.run(["git", *args], cwd=ROOT, capture_output=True)
    if r.returncode != 0:
        die(f"git {' '.join(args)}: {r.stderr.decode(errors='replace').strip()}")
    return r.stdout


def tier(size):
    for name, limit in TIERS:
        if size <= limit:
            return name
    return "LARGE"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def expand(template, **values):
    """Replace each {name} given here. Any other brace in a command stays as written."""
    return re.sub(r"\{(\w+)\}", lambda m: str(values.get(m.group(1), m.group(0))), template)


def address_parts(address):
    """An address split at its colons: plain (`0x00401000`), or with a segment, bank, or module in front."""
    return [int(p, 16) if HEX.fullmatch(p) else p for p in address.split(":")]


def address_order(address):
    return [(0, p, "") if isinstance(p, int) else (1, 0, p) for p in address_parts(address)]


def same_address(address):
    """One spelling per address, so `0x401000` and `00401000` compare equal."""
    return ":".join(f"{p:X}" if isinstance(p, int) else p for p in address_parts(address))


def function_key(f):
    """What names an inventory function in its ticket id and expected file: its `key`, else its address."""
    if f.get("key"):
        key = f["key"]
    elif HEX.fullmatch(f["address"]):
        key = f"{int(f['address'], 16):08X}"
    else:
        key = re.sub(r"[^0-9A-Za-z_.]", "_", f["address"])
    if not KEY.fullmatch(key):
        die(f"inventory: key '{key}' may hold only letters, digits, '_' and '.'")
    return key


def function_keys(functions):
    """Each function's key, by position. Stops when two functions share one."""
    keys, seen = [], {}
    for f in functions:
        key = function_key(f)
        if key in seen:
            die(f"inventory: {f['address']} in unit {f['unit']} and {seen[key]['address']} in unit "
                f"{seen[key]['unit']} share the key '{key}'. Give each a `key` of its own "
                "(a module or overlay name in front of the address).")
        seen[key] = f
        keys.append(key)
    return keys


def ticket_address(address):
    """An inventory address as a ticket writes it: a plain one in eight hex digits, any other as it is."""
    return f"0x{int(address, 16):08X}" if HEX.fullmatch(address) else address


def expected_path(f):
    """The file of an inventory function's original bytes."""
    return f.get("expected") or f"expected/{f['key']}.bin"


def read_inventory():
    """The one reader of inventory.json: its units and functions, each function with its `key` and ticket `id` set."""
    inv = json.loads((ROOT / "inventory.json").read_text(encoding="utf-8"))
    for f, key in zip(inv["functions"], function_keys(inv["functions"])):
        f["key"] = key
        f["id"] = f"{f['unit']}-{key}"
    return inv


# ---------- environment ----------

ENV_EXIT = 6  # the machine's target or toolchain differs from toolchain.json
LINK_UNAVAILABLE_EXIT = 7  # the contract records that this target cannot be linked whole
_TOOLCHAIN = None


def file_sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def checkout_dir():
    """The .decomp/ directory of this repository's main checkout, which its worktrees share."""
    common = git("rev-parse", "--git-common-dir").strip()  # relative to ROOT in the main checkout
    return (ROOT / common).resolve().parent / ".decomp"


def local_dir():
    """Where this machine's target path, tools, and downloads live. DECOMP_LOCAL names another checkout's."""
    if os.environ.get("DECOMP_LOCAL"):
        return Path(os.environ["DECOMP_LOCAL"])
    return checkout_dir()


TEMP_SWEEP_S = 86400  # a temp entry older than this belongs to no command that is still running
TEMP_HELD_S = 2.0  # how long the removal of a temp folder waits for a held file to be let go
_TEMP = {"parent": None, "under": None, "made": []}


def temp_parent():
    """The one folder in the system temp folder that holds every temp folder this tool makes for this project.

    It is named for the tool and the project: `decomp-`, the main checkout's folder name, and a short hash
    of that folder's path. Every worktree of the checkout shares it.
    """
    if _TEMP["parent"] is None:
        home = checkout_dir().parent
        name = re.sub(r"[^0-9A-Za-z_.]", "_", home.name)[:40]
        mark = sha(os.path.normcase(str(home)).encode("utf-8", "replace"))[:8]
        _TEMP["parent"] = Path(tempfile.gettempdir()) / f"decomp-{name}-{mark}"
    return _TEMP["parent"]


def temp_dir(kind):
    """Make a temp folder of this command, the only way the tool makes one. The command's exit removes it, at the latest."""
    parent = _TEMP["under"] or temp_parent()
    for _ in range(40):
        try:
            os.makedirs(parent, exist_ok=True)
            path = tempfile.mkdtemp(prefix=kind + "-", dir=parent)
        except OSError:  # another command removed the parent, empty, as it left: make it again
            time.sleep(0.05)
            continue
        _TEMP["made"].append(path)
        return path
    die(f"cannot make a temp folder under {parent}")


def drop_temp(path):
    """Remove a temp folder this command made. A worktree leaves git's list first.

    A folder that a held file keeps is tried again for a short while, then left to a later command's
    sweep: the command does not fail.
    """
    if os.path.basename(path).startswith("wt-"):
        git("worktree", "remove", "--force", path, check=False)
    remove_tree(path, TEMP_HELD_S)
    with contextlib.suppress(ValueError):
        _TEMP["made"].remove(path)


@contextlib.contextmanager
def temp_folder(kind):
    """A temp folder for the length of a `with` block, removed however the block ends."""
    path = temp_dir(kind)
    try:
        yield path
    finally:
        drop_temp(path)


def drop_temps():
    """As a command exits, by any road but a kill: remove its temp folders that are left, and the parent once empty."""
    for path in reversed(list(_TEMP["made"])):
        drop_temp(path)
    if _TEMP["parent"] is not None:
        with contextlib.suppress(OSError):
            os.rmdir(_TEMP["parent"])


def sweep_temp():
    """As a command starts: remove the entries of the temp parent older than a day, left by a command that was killed.

    A younger entry may belong to a command that is still running, so it stays. With nothing to remove
    this is one folder listing. An entry that cannot be removed is left where it is.
    """
    old = []
    try:
        with os.scandir(temp_parent()) as entries:
            for e in entries:
                with contextlib.suppress(OSError):
                    if time.time() - e.stat(follow_symlinks=False).st_mtime > TEMP_SWEEP_S:
                        old.append(e.path)
    except OSError:
        return
    for path in old:
        if os.path.basename(path).startswith("wt-"):
            git("worktree", "remove", "--force", path, check=False)
        if os.path.isdir(path) and not os.path.islink(path):
            shutil.rmtree(path, ignore_errors=True)
        else:
            with contextlib.suppress(OSError):
                os.unlink(path)


def on_host(entry):
    """True when a manifest entry applies to this system: no `hosts`, or one that sys.platform starts with."""
    hosts = entry.get("hosts")
    return not hosts or any(sys.platform.startswith(h) for h in hosts)


def toolchain():
    """toolchain.json (committed requirements) joined with .decomp/local.json (this machine's paths)."""
    global _TOOLCHAIN
    if _TOOLCHAIN is None:
        p = ROOT / "toolchain.json"
        if not p.exists():
            die("no toolchain.json; run /decomp-setup", ENV_EXIT)
        tc = json.loads(p.read_text(encoding="utf-8"))
        loc = local_dir()
        lp = loc / "local.json"
        local = json.loads(lp.read_text(encoding="utf-8")) if lp.exists() else {}
        tgt = tc["target"]
        if "editions" not in tgt:  # the single size-and-hash form is one accepted edition
            tgt["editions"] = [{"name": "contract target", "sha256": tgt["sha256"], "size": tgt["size"]}]
        tgt.setdefault("probes", [])
        tgt.setdefault("known_wrong", [])
        tgt["path"] = os.environ.get("DECOMP_TARGET") or local.get("target", "")
        tc["elsewhere"] = {t["name"] for t in tc["tools"] if not on_host(t)}
        tc["tools"] = [t for t in tc["tools"] if on_host(t)]
        tc["prerequisites"] = [h for h in tc.get("prerequisites", []) if on_host(h)]
        names = [t["name"] for t in tc["tools"]]
        twice = sorted({n for n in names if names.count(n) > 1})
        if twice:
            die(f"toolchain.json lists {twice} more than once for this host ({sys.platform})", ENV_EXIT)
        for t in tc["tools"]:
            t["root"] = str(Path(local.get("roots", {}).get(t["name"]) or loc / "toolchain" / t["name"]))
        _TOOLCHAIN = tc
    return _TOOLCHAIN


def tool_env():
    """Adapters and tool commands find the target and each tool through these variables."""
    tc = toolchain()
    env = dict(os.environ, DECOMP_TARGET=tc["target"]["path"])
    for t in tc["tools"]:
        env["DECOMP_TOOL_" + re.sub(r"\W", "_", t["name"]).upper()] = t["root"]
    return env


def tool_command(template, **values):
    """A manifest command with its placeholders filled. {python} is the interpreter running this tool."""
    return expand(template, tools=ROOT / "tools", python=sys.executable, **values)


def version_output(cmd, env):
    """What a version command prints, on stdout and stderr together."""
    try:
        r = subprocess.run(cmd, shell=True, cwd=ROOT, env=env, capture_output=True, text=True,
                           errors="replace", timeout=300)
        return r.stdout + r.stderr
    except subprocess.TimeoutExpired:
        return "(the command timed out)"


def recognise(tgt):
    """Which edition the target file is. Returns (accepted edition or None, report line)."""
    path = Path(tgt["path"])
    size, digest = path.stat().st_size, file_sha(path)
    for e in tgt["editions"]:
        if e.get("sha256") == digest and e.get("size", size) == size:
            return e, f"target ok: {e['name']}: {size} B sha256 {digest[:16]}"
    for w in tgt["known_wrong"]:
        if w["sha256"] == digest:
            return None, f"target: {path} is the known-wrong edition '{w['name']}': {w['message']}"
    hits = 0
    with open(path, "rb") as f:
        for p in tgt["probes"]:  # file offsets, so no executable format is parsed here
            f.seek(p["offset"])
            data = f.read(p["size"])
            hits += len(data) == p["size"] and sha(data) == p["sha256"]
    count = f"{hits} of {len(tgt['probes'])} probes matched"
    by_probe = [e for e in tgt["editions"] if 0 < e.get("probes_needed", 0) <= hits]
    if by_probe:
        e = max(by_probe, key=lambda e: e["probes_needed"])
        return e, f"target ok: {e['name']}: {count}; {size} B sha256 {digest[:16]}"
    whole = [e for e in tgt["editions"] if e.get("sha256")]
    wanted = f"; the contract's is {whole[0].get('size')} B sha256 {whole[0]['sha256']}" if len(whole) == 1 else ""
    return None, f"target: {path} is {size} B sha256 {digest}: not an accepted edition; {count}{wanted}"


def edition_named(name):
    return next((e for e in toolchain()["target"]["editions"] if e["name"] == name), None)


def prerequisite_failure(tc, env, lines):
    """The first host prerequisite that is missing or the wrong version, as a message. Passed ones go to lines."""
    for h in tc["prerequisites"]:  # the user installs these; a tool behind a missing one fails confusingly
        out = version_output(tool_command(h["version_cmd"]), env)
        if h["version"] not in out:
            return (f"prerequisite {h['name']}: missing or the wrong version: `{h['version_cmd']}` must print "
                    f"'{h['version']}'; it printed: {out.strip()[:300]}. The user installs it; provision never does.")
        lines.append(f"{h['name']} ok: {h['version']}")
    return None


def file_text(path):
    """A text file's contents in whatever encoding it holds: UTF-8, UTF-16 with or without a mark, or one byte per character."""
    data = Path(path).read_bytes()
    if data.startswith(codecs.BOM_UTF8):
        return data.decode("utf-8-sig", errors="replace")
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16", errors="replace")
    if b"\0" in data:  # UTF-16 with no mark: ASCII text has its zero bytes on one side of each pair
        little = data[1::2].count(0) >= data[0::2].count(0)
        return data.decode("utf-16-le" if little else "utf-16-be", errors="replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def tool_failure(t, env):
    """Why tool t is not the one toolchain.json pins, or None when it is."""
    pins = [k for k in ("banner_file", "banner_cmd") if t.get(k)]
    if len(pins) != 1:
        return (f"{t['name']}: toolchain.json gives it {'both' if pins else 'neither'} banner_file "
                f"{'and' if pins else 'nor'} banner_cmd; a tool has exactly one")
    missing = [f for f in t.get("files", []) if not (Path(t["root"]) / f).exists()]
    if missing:
        return f"{t['name']}: missing under {t['root']}: {missing}"
    if t.get("banner_file"):
        banner_file = Path(t["root"]) / t["banner_file"]
        if not banner_file.is_file():
            return f"{t['name']}: banner file {banner_file} not found"
        if t["banner"] not in file_text(banner_file):
            return f"{t['name']}: banner lacks '{t['banner']}'; read from {banner_file}"
        return None
    out = version_output(tool_command(t["banner_cmd"], root=t["root"]), env)
    if t["banner"] not in out:
        return f"{t['name']}: banner lacks '{t['banner']}'; the command printed: {out.strip()[:300]}"
    return None


def environment_stamp(tc):
    """Changes whenever toolchain.json, the target, a required file, or a banner file does."""
    tgt = tc["target"]
    watched = ([Path(tgt["path"])] if tgt["path"] else []) + [
        Path(t["root"]) / f for t in tc["tools"]
        for f in t.get("files", []) + ([t["banner_file"]] if t.get("banner_file") else [])]
    stamp = [sha((ROOT / "toolchain.json").read_bytes()), tgt["path"]]
    for p in watched:
        try:
            st = p.stat()
            stamp.append(f"{p}:{st.st_size}:{st.st_mtime_ns}")
        except OSError:
            stamp.append(f"{p}:missing")
    return sha("\n".join(stamp).encode())


# What doctor found on this machine. edition: the recognised accepted edition. unusable: tool
# name to why it failed, for tools outside doctor's need. vars: the tool environment variables
# for adapters and tool commands. lines: doctor's report lines (none when the cache was trusted).
Environment = collections.namedtuple("Environment", "edition unusable vars lines")


def doctor(full=True, need=None):
    """Stop unless the target, host prerequisites, and tools equal toolchain.json. Returns the Environment.

    need names the tools that must pass (None: all of them). A tool outside need that fails
    is reported and returned in the Environment's unusable, so only the units built with it stop.
    The cached toolchain is never changed.

    full=False trusts the last check that passed in full while toolchain.json, the target,
    and every required file keep the same size and modification time.
    """
    tc = toolchain()
    loc = local_dir()
    tgt = tc["target"]
    unusable = {}
    stamp = environment_stamp(tc)
    cache = loc / "doctor.json"
    if not full and cache.exists():
        last = json.loads(cache.read_text(encoding="utf-8"))
        edition = edition_named(last.get("edition"))
        if last.get("ok") == stamp and edition:
            return Environment(edition=edition, unusable={}, vars=tool_env(), lines=[])
    bad, lines, edition = [], [], None
    if not tgt["path"]:
        bad.append('target: no path; set "target" in .decomp/local.json or DECOMP_TARGET')
    elif not Path(tgt["path"]).is_file():
        bad.append(f"target: {tgt['path']} not found")
    else:
        edition, line = recognise(tgt)
        (lines if edition else bad).append(line)
    env = tool_env()
    behind = prerequisite_failure(tc, env, lines)
    if behind:
        bad.append(behind)
    else:
        for t in tc["tools"]:
            why = tool_failure(t, env)
            if why is None:
                lines.append(f"{t['name']} ok: {t['banner']}")
            elif need is None or t["name"] in need:
                bad.append(why)
            else:
                unusable[t["name"]] = why
                lines.append(f"not usable here: {why}")
    if bad:
        cache.unlink(missing_ok=True)
        for b in bad:
            print(f"ENVIRONMENT: {b}", file=sys.stderr)
        die("this machine does not match toolchain.json; nothing was built or recorded. "
            "Fix it with `decomp.py provision` or the user's own install, never by editing toolchain.json.", ENV_EXIT)
    if unusable:
        cache.unlink(missing_ok=True)
    else:
        loc.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps({"ok": stamp, "unix": now(), "edition": edition["name"]}), encoding="utf-8")
    return Environment(edition=edition, unusable=unusable, vars=env, lines=lines)


def edition_differs(environment, t):
    """True when doctor's recognised edition holds ticket t's function differently."""
    held = environment.edition.get("differs", [])
    return (t["id"] in held or t["id"].split("-", 1)[1] in held
            or same_address(t["address"]) in {same_address(a) for a in held if ":" in a or HEX.fullmatch(a)})


def compiler_name(unit):
    """The tool name the contract gives for this unit's compiler, or '' when it names none."""
    own, named = CFG.get("unit_compilers", {}).get(unit), unit_alternate(unit)
    return own or (named and alternates()[named].get("compiler")) or CFG.get("compiler", "")


def compiler_for(unit):
    """The manifest tool that builds this unit: its own when the contract maps one, else the default.

    Stops with the environment exit when toolchain.json has no such tool for this host.
    """
    name = compiler_name(unit)
    stop_if_unlisted(name, f"unit {unit}", "a unit is never built with another compiler than its own")
    return name


def stop_if_unlisted(name, built, rule):
    """Stop with the environment exit when toolchain.json has no tool `name` for this host. An empty name passes."""
    tc = toolchain()
    if name and name not in {t["name"] for t in tc["tools"]}:
        where = f"lists only for another host than this one ({sys.platform})" if name in tc["elsewhere"] else "does not list"
        print(f"ENVIRONMENT: {built} is built with '{name}', which toolchain.json {where}", file=sys.stderr)
        die(f"nothing was built or recorded; {rule}.", ENV_EXIT)


def tools_needed(compilers):
    """Every tool but the compilers outside these ones (each from compiler_for or an alternate)."""
    every = {CFG.get("compiler", "")} | set(CFG.get("unit_compilers", {}).values())
    every |= {e["compiler"] for e in alternates().values() if e.get("compiler")}
    return {t["name"] for t in toolchain()["tools"]} - (every - set(compilers))


def stop_if_edition_differs(environment, t):
    """Stop with the environment exit when doctor's edition cannot judge ticket t."""
    if edition_differs(environment, t):
        e = environment.edition
        print(f"ENVIRONMENT: edition '{e['name']}' holds {t['id']} ({t['address']}) differently from the "
              "contract's expected bytes", file=sys.stderr)
        die("nothing was built or recorded; this function is matched only on an edition that holds it unchanged.",
            ENV_EXIT)


def prepare(t, full=False, judge=True):
    """Resolve ticket t's compiler, run doctor for the tools it needs, and (when judge) stop if the edition
    holds t differently. Returns (environment, compiler)."""
    compiler = compiler_for(t["unit"])
    environment = doctor(full=full, need=tools_needed([compiler]))
    if judge:
        stop_if_edition_differs(environment, t)
    return environment, compiler


FAKEMATCH_RULES = ("forbidden", "allowed")
UPGRADE_HINT = "It reaches a project past setup through the skill-upgrade section of /decomp-setup, as a change on a candidate branch."


def contract_rules():
    """The contract's template-search and fakematch rules as decomp.json holds them: (allowed, fakematch).

    Stops, naming the upgrade step, when either key is missing or malformed.
    """
    search, fake = CFG.get("template_search"), CFG.get("fakematch")
    missing = [k for k, ok in (("template_search", isinstance(search, bool)), ("fakematch", fake in FAKEMATCH_RULES)) if not ok]
    if missing:
        die(f"decomp.json lacks a valid {' and '.join('`' + k + '`' for k in missing)} "
            f"(`template_search`: true or false; `fakematch`: {' or '.join(repr(r) for r in FAKEMATCH_RULES)}). "
            f"{UPGRADE_HINT} `decomp.py contract-keys` prints the values the contract's lines give.")
    return search, fake


def cmd_doctor(a):
    for line in doctor(full=True).lines:
        print(line)
    if (ROOT / "decomp.json").exists():
        search, fake = contract_rules()
        print(f"template search: {'allowed' if search else 'not allowed'}")
        print(f"fakematch: {fake}")
    print("doctor: ok")


def contract_line(text, *names):
    """The value of the first contract bullet `- <name>: <value>` (any of names, case-insensitive), or None.

    Markdown emphasis (asterisks, underscores, backticks) around the name and at the start of the value is
    ignored, so `- **Name:** value` and `- **Name**: value` both read as `Name` and `value`.
    """
    markup = "*_` \t"
    for line in text.splitlines():
        m = re.match(r"\s*[-*]\s*([^:]+):(.*)$", line)
        if m and m.group(1).strip(markup).lower() in names:
            return m.group(2).lstrip(markup).rstrip()
    return None


def reads_as_allowed(value):
    """True for an 'allowed' value, False for 'not allowed' or 'forbidden'; None when it says neither."""
    v = value.lower().strip("*_` .")
    if re.match(r"(not allowed|no\b|forbidden|not\b|never)", v):
        return False
    if re.match(r"(allowed|yes\b)", v):
        return True
    return None


OPTIONAL_KEYS = {  # decomp.json keys a project may leave out, and then behaves as it did before the key
    "reference": "the reference adapter's command; no contract line gives it, so it is the user's decision",
    "leftover_patterns": "identifiers to refuse; the user decides each entry",
    "comment_ban_patterns": "comments to refuse; the user decides each entry",
    "placeholder_patterns": "names counted as debt; the user decides each entry",
    "alternates": "other flag sets the evidence left plausible; the user decides each entry",
    "unit_alternates": "the alternate each unit is built under, once the user accepted its flag claims; the user decides each entry",
}


ALTERNATE_NAME = re.compile(r"[A-Za-z0-9][\w.-]*")  # it goes into a command line as written


def alternates():
    """The contract's alternate flag sets as {name: entry}, in its order. Empty when decomp.json has no list,
    or holds "None".

    Stops, naming the entry, on one without a usable name of its own, its flags or compiler, or its evidence.
    """
    entries = CFG.get("alternates", "None")
    if entries == "None":
        return {}
    shape = '{"name": "<name>", "flags": "<flags>" and/or "compiler": "<tool>", "evidence": "<why>"}'
    if not isinstance(entries, list):
        die(f'decomp.json `alternates` must be "None" or a list of {shape}')
    found = {}
    for i, e in enumerate(entries, 1):
        def reject(why):
            die(f"decomp.json `alternates` entry {i} {json.dumps(e)}: {why}")

        if not isinstance(e, dict):
            reject(f"it must be {shape}")
        name, flags, compiler, evidence = (e.get(k) for k in ("name", "flags", "compiler", "evidence"))
        if not (isinstance(name, str) and ALTERNATE_NAME.fullmatch(name)):
            reject('it needs a "name" of letters, digits, `.`, `_` and `-`')
        if name in found:
            reject("another entry has this name")
        if flags is None and not compiler:
            reject('it needs its "flags", or the "compiler" it names')
        if not (isinstance(flags or "", str) and isinstance(compiler or "", str)):
            reject('"flags" and "compiler" are strings')
        if not (isinstance(evidence, str) and evidence.strip()):
            reject('it needs its "evidence"')
        found[name] = e
    return found


def unit_alternate(unit):
    """The name of the alternate the contract builds this unit under, or '' when it names none (the contract's own flags).

    Stops, naming the key, when `unit_alternates` is not a map of unit to one of the contract's alternates.
    """
    named = CFG.get("unit_alternates")
    if named is None or named == "None":
        return ""
    if not isinstance(named, dict):
        die('decomp.json `unit_alternates` must be "None" or a map of unit to the name of one of its `alternates`')
    name = named.get(unit, "")
    if name and name not in alternates():
        die(f"decomp.json `unit_alternates` gives unit {unit} the alternate `{name}`, which `alternates` does not list")
    return name


def pattern_list(key):
    """The contract list `key` as [(compiled regex, reason)], empty when decomp.json has none.

    Stops, naming the list and the entry, on an entry that is not a valid regex with a reason.
    """
    entries = CFG.get(key, [])
    if not isinstance(entries, list):
        die(f'decomp.json `{key}` must be a list of {{"pattern": "<regex>", "reason": "<why>"}}')
    found = []
    for i, e in enumerate(entries, 1):
        def reject(why):
            die(f"decomp.json `{key}` entry {i} {json.dumps(e)}: {why}")

        pattern, reason = (e.get("pattern"), e.get("reason")) if isinstance(e, dict) else (None, None)
        if not isinstance(pattern, str) or not pattern:
            reject('it needs a "pattern", a regex')
        if not isinstance(reason, str) or not reason.strip():
            reject('it needs a "reason"')
        try:
            found.append((re.compile(pattern), reason.strip()))
        except re.error as error:
            reject(f"not a valid regex: {error}")
    return found


def cmd_contract_keys(a):
    """Print the decomp.json keys the contract's lines give, for the skill upgrade. An old 'Permuter:' line
    is read as the 'Template search:' line. The optional keys are listed on stderr, apart from that JSON."""
    path = ROOT / "DECOMP.md"
    if not path.exists():
        die("no DECOMP.md; run /decomp-setup")
    text = path.read_text(encoding="utf-8")
    search_line = contract_line(text, "template search")
    if search_line is None:
        search_line = contract_line(text, "permuter")
    fake_line = contract_line(text, "fakematch rule")
    search = reads_as_allowed(search_line) if search_line is not None else None
    fake = reads_as_allowed(fake_line) if fake_line is not None else None
    if search is None or fake is None:
        die("the contract's template-search (or old permuter) line or fakematch line is missing or unclear; "
            "ask the user which it is and record the answer in the upgrade's ADR.")
    print(json.dumps({"template_search": search, "fakematch": "allowed" if fake else "forbidden"}))
    for key, what in OPTIONAL_KEYS.items():
        print(f"optional key `{key}`: {what}", file=sys.stderr)


def cmd_provision(a):
    """Fetch and unpack every tool that has a source, verifying size and SHA-256 first."""
    tc = toolchain()
    dl = local_dir() / "downloads"
    dl.mkdir(parents=True, exist_ok=True)
    env = tool_env()
    behind = prerequisite_failure(tc, env, [])
    if behind:  # an unpack step behind a missing archive tool fails without saying why
        print(f"ENVIRONMENT: {behind}", file=sys.stderr)
        die("nothing was downloaded or unpacked.", ENV_EXIT)
    for t in tc["tools"]:
        if a.tool and t["name"] != a.tool:
            continue
        src, root = t.get("source"), Path(t["root"])
        if not src:
            print(f"{t['name']}: no source; the user installs it and names its folder in .decomp/local.json \"roots\"")
            continue
        if t.get("files") and all((root / f).exists() for f in t["files"]) and not a.force:
            print(f"{t['name']}: already unpacked at {root}")
            continue
        if not src["url"].startswith("https://"):
            die(f"{t['name']}: source url must be https")
        archive = dl / (src.get("file") or src["url"].split("?")[0].rsplit("/", 1)[-1])
        digest = file_sha(archive) if archive.exists() else None
        stale = digest is not None and src.get("sha256") and digest != src["sha256"]
        if digest is None or (stale and a.force):
            print(f"{t['name']}: downloading {src['url']}")
            part = archive.with_name(archive.name + ".part")
            try:
                with urllib.request.urlopen(src["url"]) as r, open(part, "wb") as f:
                    shutil.copyfileobj(r, f, 1 << 20)
            except OSError as e:
                die(f"{t['name']}: download failed: {e}", ENV_EXIT)
            part.replace(archive)
            digest = file_sha(archive)
        size = archive.stat().st_size
        if not src.get("sha256"):
            print(f"{t['name']}: downloaded {archive.name}: {size} B sha256 {digest}")
            die(f"{t['name']}: toolchain.json has no sha256 for this source. Record the size and hash above "
                "with where they come from, then run provision again. Nothing was unpacked.", ENV_EXIT)
        if digest != src["sha256"] or size != src.get("size", size):
            die(f"{t['name']}: {archive} is {size} B sha256 {digest}; toolchain.json says "
                f"{src.get('size')} B sha256 {src['sha256']}. Nothing was unpacked. "
                "`provision --force` downloads it again.", ENV_EXIT)
        root.mkdir(parents=True, exist_ok=True)
        for c in t.get("unpack", []):
            c = tool_command(c, archive=archive, root=root)
            if subprocess.run(c, shell=True, cwd=dl, env=env).returncode != 0:
                die(f"{t['name']}: unpack step failed: {c}", ENV_EXIT)
        print(f"{t['name']}: unpacked to {root}")
    print("provisioned; run `decomp.py doctor`")


# ---------- tickets ----------

def ticket_path(tid, root=None):
    unit = tid.split("-")[0]
    return (root or ROOT) / "tickets" / unit / f"{tid}.md"


def read_ticket(tid, root=None):
    p = ticket_path(tid, root)
    if not p.exists():
        die(f"no ticket {tid}")
    text = p.read_text(encoding="utf-8").replace("\r\n", "\n")
    m = re.match(r"---\n(.*?)\n---\n(.*)", text, re.S)
    if not m:
        die(f"malformed ticket {tid}")
    fields = {}
    for line in m.group(1).splitlines():
        k, _, v = line.partition(":")
        fields[k.strip()] = v.strip()
    fields["size"] = int(fields["size"])
    return fields, m.group(2)


def write_ticket(fields, body):
    p = ticket_path(fields["id"])
    p.parent.mkdir(parents=True, exist_ok=True)
    head = "\n".join(f"{k}: {fields.get(k, '')}".rstrip() for k in FIELDS)
    p.write_text(f"---\n{head}\n---\n{body}", encoding="utf-8", newline="\n")


def all_tickets(root=None):
    out = []
    for p in sorted(((root or ROOT) / "tickets").glob("*/*.md")):
        out.append(read_ticket(p.stem, root)[0])
    return out


def append_note(tid, text):
    fields, body = read_ticket(tid)
    if "## Notes" not in body:
        body = body.rstrip("\n") + "\n\n## Notes\n"
    body = body.rstrip("\n") + f"\n- {now()} {' '.join(text.split())}\n"
    write_ticket(fields, body)


# ---------- ledger ----------

def ledger(name):
    p = ROOT / "ledger" / name
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def append(name, rec):
    with ledger(name).open("a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(rec, sort_keys=True) + "\n")


def next_attempt_id(tid):
    """The id of the ticket's next attempt: one numbering for verify and a failed audit."""
    return f"{tid}-a{1 + sum(r['ticket'] == tid for r in records('attempts.jsonl')):03d}"


def event_out_of_order(tid, reason):
    append("events.jsonl", {"unix": now(), "ticket": tid, "event": "out-of-order", "reason": reason})


def event_integrated(tid):
    append("events.jsonl", {"unix": now(), "ticket": tid, "event": "integrated"})


def event_revalidated(tid):
    append("events.jsonl", {"unix": now(), "ticket": tid, "event": "revalidated"})


def event_regressed(tid):
    append("events.jsonl", {"unix": now(), "ticket": tid, "event": "regressed"})


def event_blocked_at_dispatch(tid):
    append("events.jsonl", {"unix": now(), "ticket": tid, "event": "blocked-at-dispatch"})


def event_unblocked(tid):
    append("events.jsonl", {"unix": now(), "ticket": tid, "event": "unblocked"})


def event_unparked(t, alternate):
    """A parked ticket returned to the coordinator because the contract now names its claimed alternate for the unit."""
    append("events.jsonl", {"unix": now(), "ticket": t["id"], "event": "unparked", "unit": t["unit"],
                            "alternate": alternate})


def event_flag_claim(t, alternate, source_sha256, evidence, attempt):
    """A flag claim that `verify` confirmed in a clean tree: evidence about the unit's flags, never a match."""
    append("events.jsonl", {"unix": now(), "ticket": t["id"], "event": "flag-claim", "unit": t["unit"],
                            "alternate": alternate, "source_sha256": source_sha256, "evidence": evidence,
                            "attempt": attempt})


def blocked_at_dispatch(tickets):
    """The tickets the gap list is blocking now: blocked, and not reopened since the gap list blocked them."""
    last = {e["ticket"]: e["event"] for e in records("events.jsonl")
            if e["event"] in ("blocked-at-dispatch", "unblocked")}
    return [t["id"] for t in tickets
            if t["status"] == "blocked-reference" and last.get(t["id"]) == "blocked-at-dispatch"]


def event_rejected_repair(ref):
    append("events.jsonl", {"unix": now(), "ref": ref, "event": "rejected-repair"})


def event_link(result, *, edition, units, source_bytes, in_scope_bytes, **more):
    append("events.jsonl", dict({"unix": now(), "ref": CFG["integration_branch"], "event": "link", "edition": edition,
                                 "units": units, "source_bytes": source_bytes, "in_scope_bytes": in_scope_bytes,
                                 "result": result}, **more))


def records(name):
    p = ROOT / "ledger" / name
    if not p.exists():
        return []
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


# ---------- ticket lifecycle ----------

UNCLAIMED = {"claimed_by": "", "claimed_at": ""}
Move = collections.namedtuple("Move", "froms to writes")  # statuses it may leave, the status it reaches, fields it writes
EVENTS = {  # event: its Move
    "claim": Move(READY, "claimed", {}),
    "release": Move(("claimed",), "open", UNCLAIMED),
    "block": Move(("claimed",), "blocked-reference", UNCLAIMED),
    "unblock": Move(("blocked-reference",), "open", {}),
    "park": Move(("claimed",), "blocked-contract", UNCLAIMED),
    "unpark": Move(("blocked-contract",), "claimed", {}),
    "bytes-match": Move(("claimed",), "bytes-match", {}),
    "audit-pass": Move(("bytes-match",), "matched", {}),
    "audit-fail": Move(("bytes-match",), "claimed", {}),
    "integrate": Move(("matched",), "integrated", UNCLAIMED),
    "revalidate-pass": Move(("integrated", "regressed"), "revalidated", {}),
    "regress": Move(REGRESSABLE, "regressed", UNCLAIMED),
}
MOVES = {(s, e): m.to for e, m in EVENTS.items() for s in m.froms}  # (status, event): new status


def may_move(t, event):
    return (t["status"], event) in MOVES


def refuse_unless(t, event):
    """Stop, exit 1, unless the ticket `t` may take `event`: one message shape for every command."""
    if not may_move(t, event):
        froms = EVENTS[event].froms
        allowed = " or ".join(froms) if len(froms) < 3 else ", ".join(froms[:-1]) + " or " + froms[-1]
        die(f"{t['id']} is {t['status']}; {event} needs {allowed}")


def record_audit_pass(t, last, auditor):
    if not any(m["ticket"] == t["id"] for m in records("matches.jsonl")):  # a match is recorded once
        append("matches.jsonl", {"ticket": t["id"], "unix": now(), "attempt": last["id"],
                                 "model": last["model"], "size": t["size"], "auditor": auditor})


def record_audit_fail(t, last, auditor):
    append("attempts.jsonl", dict(last, id=next_attempt_id(t["id"]), unix=now(), result="audit-fail",
                                  category="unknown", auditor=auditor))


RECORDS = {  # event: what the move writes to the ledger
    "audit-pass": record_audit_pass,
    "audit-fail": record_audit_fail,
    "block": lambda t, gap_list=False: gap_list and event_blocked_at_dispatch(t["id"]),
    "unblock": lambda t: event_unblocked(t["id"]),
    "park": event_flag_claim,
    "unpark": event_unparked,
    "integrate": lambda t: event_integrated(t["id"]),
    "revalidate-pass": lambda t: event_revalidated(t["id"]),
    "regress": lambda t: event_regressed(t["id"]),
}


RECORD_FIRST = ("audit-pass", "audit-fail")  # events whose ledger record is written before the ticket moves


def move(tid, event, by=None, **args):
    """Move ticket `tid` by `event`, the one writer of a ticket's status.

    Refuses an illegal move, takes the unit lock on a claim (`by` names the claimant), writes the new status
    and fields, releases the unit lock when the move leaves the claim, and records the move's ledger event
    (`args` go to that record). Returns the new status.
    """
    fields, body = read_ticket(tid)
    refuse_unless(fields, event)
    before, after = fields["status"], MOVES[(fields["status"], event)]
    assert after in STATUSES
    lock = f"unit-{fields['unit']}"
    if after in BUSY and before not in BUSY:
        take_lock(lock, by)
        fields.update(claimed_by=by, claimed_at=str(now()))
    fields["status"] = after
    fields.update(EVENTS[event].writes)
    if event in RECORD_FIRST:  # a failed write here leaves the ticket where it was
        RECORDS[event](fields, **args)
    write_ticket(fields, body)
    if before in BUSY and after not in BUSY:
        lockfile(lock).unlink(missing_ok=True)
    if event in RECORDS and event not in RECORD_FIRST:
        RECORDS[event](fields, **args)
    return after


# ---------- build and compare ----------

def lexed(text):
    """Two copies of a source text, each the same length with the same line breaks.

    code: comments, and the insides of string and character literals, blanked.
    bare: comments blanked, literals kept.
    Text that only looks like a literal (an unclosed quote, a digit separator) stays code.
    """
    code, bare = list(text), list(text)

    def blank(out, a, b):
        for k in range(a, b):
            if out[k] != "\n":
                out[k] = " "

    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if text.startswith("//", i):
            j = text.find("\n", i)
            j = n if j < 0 else j
            blank(code, i, j), blank(bare, i, j)
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            blank(code, i, j), blank(bare, i, j)
        elif c == '"':
            raw = RAW_STRING.match(text, i - 1) if i and text[i - 1] == "R" else None
            if raw:
                j = text.find(")" + raw.group(1) + '"', raw.end())
                j = -1 if j < 0 else j + len(raw.group(1)) + 1
            else:
                j = i + 1
                while j < n and text[j] not in '"\n':
                    j += 2 if text[j] == "\\" else 1
                j = j if j < n and text[j] == '"' else -1
            if j < 0:
                j = i  # not closed: leave it as code
            else:
                blank(code, i + 1, j)
            j += 1
        elif c == "'" and CHAR_LITERAL.match(text, i):
            j = CHAR_LITERAL.match(text, i).end()
            blank(code, i + 1, j - 1)
        else:
            j = i + 1
        i = j
    return "".join(code), "".join(bare)


def parenthesised(code, bare, start):
    """The (...) that opens at or after start: (its text from bare, the index after it). None when it does not close.

    Parentheses are counted in code, where no literal can hold one.
    """
    m = re.compile(r"\s*\(").match(code, start)
    if not m:
        return None
    depth = 1
    for i in range(m.end(), len(code)):
        depth += {"(": 1, ")": -1}.get(code[i], 0)
        if depth == 0:
            return bare[m.end():i], i + 1
    return None


def as_directive(inner):
    """What a pragma operator stands for: `#pragma` and its argument, a string literal unquoted."""
    inner = inner.strip()
    lit = re.fullmatch(r'L?"(.*)"', inner)
    return "#pragma " + (re.sub(r"\\(.)", r"\1", lit.group(1)) if lit else inner)


def byte_types(codes):
    """A pattern for every byte type name in these lexed texts: the language's own, and the project's names for them."""
    names = list(BYTE_TYPES)
    while True:
        either = "(?:" + "|".join(names) + r")"
        alias = re.compile(r"\btypedef\s+" + QUALIFIERS + either + r"\s+([A-Za-z_]\w*)\s*;"
                           r"|\busing\s+([A-Za-z_]\w*)\s*=\s*" + QUALIFIERS + either + r"\s*;")
        found = [m.group(1) or m.group(2) for code in codes for m in alias.finditer(code)]
        new = [n for n in dict.fromkeys(found) if n + r"(?!\w)" not in names]
        if not new:
            return either
        names += [n + r"(?!\w)" for n in new]


def pointer_arithmetic(code, byte_type):
    """Where, in lexed code, a field is reached by pointer arithmetic: the offset of each second cast.

    The shape: a pointer cast to a byte pointer, a constant added or taken away, the sum cast to a pointer
    again, and that pointer dereferenced (`*`, `->` or `[`).
    """
    pointed = r"\s*" + QUALIFIERS + byte_type + r"\s*" + QUALIFIERS + r"\*\s*" + QUALIFIERS
    cast = re.compile(r"\(" + pointed + r"\)|\b(?:reinterpret|static)_cast\s*<" + pointed + r">")
    casts = [m.start() for m in cast.finditer(code)]
    if not casts:
        return []
    pair, enclosing, stack = {}, [None] * len(code), []
    for i, c in enumerate(code):
        enclosing[i] = stack[-1] if stack else None
        if c in "([{":
            stack.append(i)
        elif c in ")]}" and stack:
            o = stack.pop()
            pair[o], pair[i] = i, o

    def before(i):
        """The index of the last character before i that is not space, or -1."""
        i -= 1
        while i >= 0 and code[i].isspace():
            i -= 1
        return i

    def after(i):
        """The index of the first character past i that is not space, or len(code)."""
        i += 1
        while i < len(code) and code[i].isspace():
            i += 1
        return i

    def wrapped(left, right):
        """The parentheses that hold exactly code[left..right], or None."""
        o, c = before(left), after(right)
        return (o, c) if o >= 0 and code[o] == "(" and pair.get(o) == c else None

    def terms(a, end):
        """The (start, end) of each term of the sum between a and end."""
        out, depth, i = [], 0, a
        while i < end:
            if code[i:i + 2] in ("++", "--", "->"):
                i += 2
                continue
            if code[i] in "([{":
                depth += 1
            elif code[i] in ")]}":
                depth -= 1
            elif depth == 0 and code[i] in "+-":
                k = before(i)
                if k >= a and code[k] not in "*/%<>=&|^!~?:,(+-":  # else it is a sign
                    out.append((a, i))
                    a = i + 1
            i += 1
        return out + [(a, end)]

    found = []
    for s in casts:
        group, parts = enclosing[s], []
        while group is not None and code[group] == "(" and group in pair:
            parts = terms(group + 1, pair[group])
            if len(parts) > 1:
                break
            # Parentheses around the byte pointer alone, as in ((char *)p) + 4: the sum is outside them.
            if code[group + 1:s].strip("( \t\n") or before(group) < 0 or code[before(group)] not in "(+-":
                break
            group = enclosing[group]
        if len(parts) < 2:
            continue
        starts_with_cast = any(a <= s < b and not code[a:s].strip("( \t\n") for a, b in parts)
        if not starts_with_cast or not any(CONSTANT_TERM.fullmatch(code, a, b) for a, b in parts if not a <= s < b):
            continue
        left, right = group, pair[group]
        while wrapped(left, right):
            left, right = wrapped(left, right)
        k = before(left)
        if k >= 0 and code[k] == ")" and k in pair and POINTER_TYPE.fullmatch(code, pair[k] + 1, k):
            left = pair[k]
        else:
            cpp = POINTER_CAST_CPP.search(code, max(0, left - 200), left)
            if not cpp:
                continue
            left = cpp.start()
        second = left
        k = before(left)
        while k >= 0 and code[k] == "(":
            k = before(k)
        deref = k >= 0 and code[k] == "*"
        while not deref and wrapped(left, right):
            left, right = wrapped(left, right)
            name = re.search(r"([A-Za-z_]\w*)\s*$", code[max(0, left - 80):left])
            if name and name.group(1) != "return":  # a call's parentheses: what follows is its result's
                break
            deref = code.startswith(("->", "["), after(right))
        if deref:
            found.append(second)
    return found


@functools.lru_cache(maxsize=4096)  # a revalidate reads the same headers per ticket
def type_definitions(text, handles=False):
    """Each type a source text defines under a plain name: [(name, line number)].

    A struct, class, union or enum with a body, a typedef, and a `using` alias. A use, a forward
    declaration, and a name given back to its own type (`typedef struct S S;`) define nothing. A type
    nested in a class, struct or union body belongs to that type, so its name is not listed.
    With handles, `typedef struct S S;` counts: in a shared header it makes S the header's name.
    """
    code = lexed(text.replace("\r\n", "\n").replace("\r", "\n"))[0]

    def blank(m):
        return re.sub(r"[^\n]", " ", m.group())

    code = TYPE_ATTRIBUTE.sub(blank, PREPROCESSOR.sub(blank, code))
    tags = list(TAG_DEFINITION.finditer(code))
    bodies = {m.end() - 1 for m in tags + list(UNNAMED_BODY.finditer(code)) if m.group("key") != "enum"}
    found = [(m.group("name"), m.start()) for m in tags]
    for m in re.finditer(r"\btypedef\b", code):
        depth, parts, start = 0, [], m.end()
        for i in range(m.end(), len(code)):
            c = code[i]
            if c in "([{<":
                depth += 1
            elif c in ")]}>":
                depth -= 1
            elif depth == 0 and c in ",;":
                parts.append((start, i))
                start = i + 1
                if c == ";":
                    break
        if parts and (handles or not SELF_TYPEDEF.fullmatch(code, m.end(), parts[-1][1])):
            for a, b in parts:
                name = declared_name(code[a:b])
                if name:
                    found.append((name[0], a + name[1]))
    for m in USING_ALIAS.finditer(code):
        name = m.group("name")
        if not re.fullmatch(r"\s*(?:(?:struct|class|union|enum)\s+)?(?:\w*\s*::\s*)*" + name + r"\s*", m.group("of")):
            found.append((name, m.start("name")))
    inside, depth, at = [], 0, 0  # inside: the brace depth of each class body that is open
    nested = {}
    for i in sorted({p for _, p in found}):
        for k in range(at, i):
            if code[k] == "{":
                depth += 1
                if k in bodies:
                    inside.append(depth)
            elif code[k] == "}":
                if inside and inside[-1] == depth:
                    inside.pop()
                depth -= 1
        at, nested[i] = i, bool(inside)
    return sorted({(name, code.count("\n", 0, p) + 1) for name, p in found if not nested[p]}, key=lambda d: d[1])


def declared_name(declarator):
    """The name one typedef declarator gives, and where it stands in it: (name, offset), or None."""
    flat = declarator
    while "{" in flat:  # a body's members are not what the typedef names
        shorter = re.sub(r"\{[^{}]*\}", lambda m: " " * len(m.group()), flat)
        if shorter == flat:
            return None
        flat = shorter
    m = POINTER_DECLARATOR.search(flat)
    if m:
        return m.group(1), m.start(1)
    flat = flat.rstrip()
    while flat.endswith((")", "]")):  # an array's size, or a function type's parameters
        close, depth = flat[-1], 0
        for i in range(len(flat) - 1, -1, -1):
            depth += (flat[i] == close) - (flat[i] == ("(" if close == ")" else "["))
            if depth == 0:
                break
        flat = flat[:i].rstrip()
    m = re.search(r"[A-Za-z_]\w*$", flat)
    return (m.group(), m.start()) if m else None


def shared_types(tree):
    """The names of the types the shared headers (every file under include/) define."""
    names = set()
    for f in (Path(tree) / "include").rglob("*"):
        if f.is_file():
            text = f.read_text(encoding="utf-8", errors="replace")
            names.update(n for n, _ in type_definitions(text, handles=True))
    return names


def scan(text, headers=(), shared=()):
    """Guardrail scan of one source file. Returns (refusals, debt).

    A refusal is a line of text and fails the attempt. Debt is accepted and only listed, as
    {"kind", "line", "text"}. headers are the texts of the project files the source includes, read for the
    names they give the byte types. shared are the type names the shared headers define: the source of a
    unit may not define one again.

    Comments and literals are set aside first, so neither can hide code nor be mistaken for it.
    Forms that hide a directive or a keyword from a line scan are refused, never interpreted.
    """
    bad, debt = [], []
    pragmas = [re.compile(a) for a in CFG.get("pragma_allow", [])]
    attributes = [re.compile(a) for a in CFG.get("attribute_allow", [])]
    banned = BANNED + [(b, "contract ban") for b in CFG.get("banned", [])]
    leftovers, comment_bans, placeholders = (pattern_list(k) for k in PATTERN_KEYS)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    code_text, bare_text = lexed(text)
    lines = text.split("\n")
    rows = zip(lines, code_text.split("\n"), bare_text.split("\n"))
    for n, (line, code, bare) in enumerate(rows, 1):
        def refuse(why):
            bad.append(f"line {n}: {why}: {line.strip()}")

        if TRIGRAPH.search(line):
            refuse("trigraph")
        if CONTINUATION.search(line):
            refuse("line continuation")
        if "%:" in code:
            refuse("digraph directive")
        if "##" in code:
            refuse("token pasting")
        inc = INCLUDE.match(code)
        if inc and not INCLUDE_NAME.match(inc.group(2)):  # a macro names the file, so no scan can follow it
            refuse("computed include")
        for m in PRAGMA_OPERATOR.finditer(code):  # held to the allowlist as the #pragma it stands for
            found = parenthesised(code, bare, m.end())
            if not found or not any(a.search(as_directive(found[0])) for a in pragmas):
                refuse(f"{m.group(1)} not in allowlist")
        spans = [(m.start(), m.end()) for m in BRACKET_ATTRIBUTE.finditer(code)]
        for m in ATTRIBUTE.finditer(code):
            found = parenthesised(code, bare, m.end())
            spans.append((m.start(), found[1] if found else None))
        for start, end in spans:
            if end is None:
                refuse("attribute does not close on its line")
                continue
            written = bare[start:end]
            if NAKED.search(written):
                refuse("naked function")
            elif PLACEMENT.search(written):
                refuse("section placement")
            elif not any(a.search(written) for a in attributes):
                refuse("attribute not in allowlist")
        for pat, why in banned:
            if re.search(pat, code):
                refuse(why)
        if DIRECTIVE_PRAGMA.match(code) and not any(a.search(bare) for a in pragmas):
            refuse("pragma not in allowlist")
        comment = "".join(c if c != b else " " for c, b in zip(line, bare))  # what bare blanked
        used = [] if inc else IDENTIFIER.findall(code)  # an include names a file, not an identifier
        for pattern, reason in leftovers:
            left = next((x for x in used if pattern.fullmatch(x)), None)
            if left:
                refuse(f"decompiler leftover {left} ({reason})")
        said = MARKER.sub("", comment)
        for pattern, reason in comment_bans:
            if pattern.search(said):
                refuse(f"banned in a comment ({reason})")
        if any(pattern.fullmatch(x) for pattern, _ in placeholders for x in used):
            debt.append({"kind": "placeholder-name", "line": n, "text": line.strip()})
        if FAKEMATCH.search(comment):
            if CFG.get("fakematch") == "forbidden":
                refuse("fakematch comment while the fakematch rule is forbidden")
            else:
                debt.append({"kind": "steering", "line": n, "text": line.strip()})
    if shared:
        for name, n in type_definitions(text):
            if name in shared:
                bad.append(f"line {n}: defines {name}, which a shared header defines (guardrail 5: remove the "
                           f"copy, and report a reference gap if the shared one does not fit): {lines[n - 1].strip()}")
    names = byte_types([code_text] + [lexed(h)[0] for h in headers])
    reached = {code_text.count("\n", 0, at) + 1 for at in pointer_arithmetic(code_text, names)}
    debt += [{"kind": "pointer-arithmetic", "line": n, "text": lines[n - 1].strip()} for n in reached]
    return bad, sorted(debt, key=lambda d: (d["line"], d["kind"]))


def fill(template, t, compiler, obj, report, tree, source=None, alternate=""):
    alternate = alternate or unit_alternate(t["unit"])  # a unit the user moved to an alternate is built under it
    return expand(
        template, id=t["id"], unit=t["unit"], source=source or t["source"], expected=t["expected"],
        address=t["address"], obj=obj, report=report,
        symbols=Path(tree) / SYMBOLS, compiler=compiler, alternate=alternate,
        tools=Path(tree) / "tools", python=sys.executable,
    )


def launch(command, cwd, environment, capture=True):
    """The one place an adapter runs: through the host shell, in cwd, with the tools' environment.

    Captured output is in the tool's encoding, never assumed to be this system's. With capture off, it goes
    straight through to the caller.
    """
    if not capture:
        return subprocess.run(command, shell=True, cwd=cwd, env=environment.vars)
    if getattr(environment, "run", None):  # a search block's Launcher: no shell where it can, and a kill on a hang
        return environment.run(command, cwd)
    return subprocess.run(command, shell=True, cwd=cwd, env=environment.vars,
                          capture_output=True, text=True, errors="replace")


def adapter(template, t, compiler, obj, report, tree, environment, source=None, alternate=""):
    """Run one filled build or diff adapter command."""
    return launch(fill(template, t, compiler, obj, report, tree, source, alternate), tree, environment)


def build_unit(environment, t, compiler, tree, source, objdir, report="", alternate=""):
    """Run the build adapter on source (as the template should see it) into objdir. Returns (obj, failure log or '').

    alternate names one of the contract's alternate flag sets. Only a flag claim's trial gives one; with none,
    the unit's own set is used: the alternate the contract's `unit_alternates` names for it, else the contract's flags.
    """
    obj = str(Path(objdir) / f"{t['unit']}.obj")
    b = adapter(CFG["build"], t, compiler, obj, report, tree, environment, source, alternate)
    if b.returncode != 0:
        return obj, (b.stderr or b.stdout)[-4000:]
    return obj, ""


def diff_unit_first(environment, t, compiler, tree, source, obj, report, fields=None):
    """Run the diff adapter on a built obj. Returns (result, differ_bytes, log, first_differ or None).

    A dict given as fields is filled with the adapter's whole JSON, for a caller that reads more of it.
    """
    d = adapter(CFG["diff"], t, compiler, obj, report, tree, environment, source)
    try:
        out = json.loads(d.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return "build-fail", None, f"diff adapter gave no JSON: {d.stderr[-2000:]}", None
    if fields is not None and isinstance(out, dict):
        fields.update(out)
    first = out.get("first_differ")  # optional: the byte offset of the first difference
    first = first if isinstance(first, int) and not isinstance(first, bool) and first >= 0 else None
    if out.get("match") is True and out.get("differ_bytes", 0) == 0:
        return "bytes-match", 0, "", first
    return "differ", int(out.get("differ_bytes", -1)), "", first


def diff_unit(environment, t, compiler, tree, source, obj, report):
    """Run the diff adapter on a built obj. Returns (result, differ_bytes, log) as build_and_diff does."""
    return diff_unit_first(environment, t, compiler, tree, source, obj, report)[:3]


def marker_count(text, tid):
    """How often the ticket's marker stands in a source: `// @decomp <id>` or `/* @decomp <id> */`."""
    return len(re.findall(r"(?://|/\*)[ \t]*@decomp " + re.escape(tid) + r"(?![\w.-])", text))


def refusals(tree, source, shared):
    """What the guardrails refuse in the unit at source in tree, and its source's debt: (refusals, debt).

    shared are the type names the shared headers define (see shared_types).
    """
    text = (Path(tree) / source).read_text(encoding="utf-8", errors="replace")
    headers, outside = included(tree, source)
    texts = {rel: (Path(tree) / rel).read_text(encoding="utf-8", errors="replace") for rel in headers}
    bad, owed = scan(text, texts.values(), shared)
    bad += outside
    for rel in headers:  # project headers obey the same guardrails, however deep the include chain
        bad += [f"{rel}: {v}" for v in scan(texts[rel])[0]]
    return bad, owed


def added_refusals(bad, before, source, shared):
    """Those of bad that the unit in the tree `before` does not already trip, line numbers aside."""
    def bare(v):
        return re.sub(r"(^|: )line \d+: ", r"\1", v, count=1)

    held = collections.Counter()
    if (Path(before) / source).is_file():
        held.update(bare(v) for v in refusals(before, source, shared)[0])
    new = []
    for v in bad:
        if held[bare(v)]:
            held[bare(v)] -= 1
        else:
            new.append(v)
    return new


def build_and_diff(environment, t, compiler, tree, report, debt=None, failing=None):
    """Build t's unit in tree with compiler (from compiler_for) and compare. Returns (result, differ_bytes, log).

    A list given as debt is filled with the debt of the unit's source (see scan), whatever the result.
    A function given as failing takes the refusals and returns those that still fail: only `revalidate`
    gives one, to build a match made before a rule was on.
    """
    src = Path(tree) / t["source"]
    if not src.exists():
        return "build-fail", None, f"missing {t['source']}"
    text = src.read_text(encoding="utf-8", errors="replace")
    bad, owed = refusals(tree, t["source"], shared_types(tree))
    if debt is not None:
        debt += owed
    marks = marker_count(text, t["id"])
    if marks != 1:
        return "guardrail", None, f"expected one '@decomp {t['id']}' marker comment, found {marks}"
    if bad and failing:
        bad = failing(bad)
    if bad:
        return "guardrail", None, "\n".join(bad)
    with temp_folder("obj") as objdir:
        obj, failure = build_unit(environment, t, compiler, tree, t["source"], objdir, report)
        if failure:
            return "build-fail", None, failure
        return diff_unit(environment, t, compiler, tree, t["source"], obj, report)


def frozen_check():
    """Frozen paths on the integration branch must equal the tag that froze them."""
    for tag, paths in CFG["frozen"].items():
        if not git("tag", "--list", tag).strip():
            if tag == "decomp-setup":
                die("no decomp-setup tag; run /decomp-setup", 2)
            continue
        changed = git("diff", "--name-only", tag, CFG["integration_branch"], "--", *paths).split()
        if changed:
            die(f"frozen files differ from tag {tag}: {changed}. Only the skill that set the tag changes them.", 2)


class Worktree:
    def __init__(self, ref):
        self.ref = ref

    def __enter__(self):
        self.path = temp_dir("wt")
        git("worktree", "add", "--detach", self.path, self.ref)
        return self.path

    def __exit__(self, *exc):
        drop_temp(self.path)  # from git's list as well as from disk


# ---------- commands ----------

def cmd_gen_specs(a):
    inv = read_inventory()
    funcs = sorted(inv["functions"], key=lambda f: address_order(f["address"]))
    for u in inv["units"]:
        mine = [f for f in funcs if f["unit"] == u["id"]]
        inn = [f for f in mine if f["scope"] == "in"]
        out = [f for f in mine if f["scope"] != "in"]
        lines = [
            f"# Unit {u['id']}", "",
            f"Source: `{u['source']}`. Range {u['start']} to {u['end']}. Evidence: {u.get('evidence', 'address order')}.", "",
            "**Success:** every ticket below reaches `matched` through `tools/decomp.py`, with the functions "
            "in the contract's order in the source file (address order unless it says otherwise), each "
            "under its `@decomp <id>` marker comment.", "",
            f"In scope: {len(inn)} functions, {sum(f['size'] for f in inn)} B.", "",
            "| Ticket | Size | Tier |", "| --- | --- | --- |",
        ]
        for f in inn:
            lines.append(f"| {f['id']} | {f['size']} | {tier(f['size'])} |")
        if out:
            lines += ["", "## Excluded", "", "| Address | Size | Scope | Evidence |", "| --- | --- | --- | --- |"]
            for f in out:
                lines.append(f"| {f['address']} | {f['size']} | {f['scope']} | {f.get('evidence', '')} |")
        p = ROOT / "units" / f"{u['id']}.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(f"wrote {len(inv['units'])} unit specs")


def cmd_gen_tickets(a):
    inv = read_inventory()
    units = {u["id"]: u for u in inv["units"]}
    made = kept = 0
    for f in inv["functions"]:
        if f["scope"] != "in":
            continue
        tid = f["id"]
        fields = {
            "id": tid, "unit": f["unit"], "address": ticket_address(f["address"]),
            "size": f["size"], "tier": tier(f["size"]), "source": units[f["unit"]]["source"],
            "expected": expected_path(f), "status": "open", "claimed_by": "", "claimed_at": "",
        }
        body = "## Notes\n"
        if ticket_path(tid).exists():
            old, body = read_ticket(tid)
            for k in ("status", "claimed_by", "claimed_at"):
                fields[k] = old.get(k, "")
            kept += 1
        else:
            made += 1
        write_ticket(fields, body)
    print(f"tickets: {made} new, {kept} kept")


def next_twins(tickets):
    """What the twin groups say about the order of `next`: ({ticket id: its open twins}, {ticket id: donor id}).

    An open twin is another member of the ticket's group that is not matched. The second holds the ready tickets
    a port may settle. Both are empty where the project lacks the inventory or any expected bytes the index is
    built from.
    """
    if not (ROOT / "inventory.json").is_file():
        return {}, {}
    lacking = lacking_expected()
    if lacking:
        print(f"next: no twin order, since {lacking} has no expected bytes", file=sys.stderr)
        return {}, {}
    index = twin_index()
    if not CFG.get("reference"):
        print("no reference adapter in decomp.json: twins are the byte-identical functions only", file=sys.stderr)
    status = {t["id"]: t["status"] for t in tickets}
    groups = twin_groups(index)
    open_twins = {}
    for g in groups:
        unmatched = {tid for tid in g if tid in status and status[tid] not in MATCHED}
        open_twins.update((tid, len(unmatched - {tid})) for tid in g)
    return open_twins, awaiting_port(groups, port_tries())


def cmd_next(a):
    if bool(a.first) != bool(a.reason):
        die("next: --first and --reason go together")
    ts = [t for t in all_tickets()]
    busy = {t["unit"] for t in ts if t["status"] in BUSY}
    ready = [t for t in ts if t["status"] in READY and t["unit"] not in busy]
    order = {name: i for i, name in enumerate([n for n, _ in TIERS] + ["LARGE"])}
    open_twins, held = next_twins(ts)
    ready.sort(key=lambda t: (order[t["tier"]], -open_twins.get(t["id"], 0), int(t["size"]),
                              address_order(t["address"])))
    if a.first in held and any(t["id"] == a.first for t in ready):
        die(f"next --first: {a.first} awaits a port from its twin {held[a.first]}: run port {a.first} first")
    ready = [t for t in ready if t["id"] not in held]
    if a.first:
        head = next((t for t in ready if t["id"] == a.first), None)
        if not head:
            die(f"next --first: {a.first} is not a ready ticket")
        ready.remove(head)
        ready.insert(0, head)
    picked, units = [], set()
    for t in ready:  # one ticket per unit: units are one writer at a time
        if t["unit"] not in units:
            picked.append(t)
            units.add(t["unit"])
    if a.first:
        event_out_of_order(a.first, a.reason)
    for t in picked[: a.n]:
        print(f"{t['id']} {t['tier']} {t['size']}B {ticket_path(t['id']).relative_to(ROOT).as_posix()}")


def lockfile(name):
    d = checkout_dir() / "locks"  # one set per repository, so every worktree sees a claim
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{name}.lock"


def take_lock(name, by):
    try:
        fd = os.open(lockfile(name), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        die(f"locked: {name}: {lockfile(name).read_text().strip()}", 3)
    os.write(fd, f"{by} {now()}\n".encode())
    os.close(fd)


def cmd_claim(a):
    move(a.id, "claim", by=a.by)
    print(f"claimed {a.id}")


def cmd_unpark(a):
    """Return a parked ticket to the coordinator once the contract names its claimed alternate for the unit.

    The ticket is then claimed, and the ordinary `verify` and audit judge its kept branch. One that does not
    match is released to open as any other. A ticket whose unit's flags did not change stays parked.
    """
    t, _ = read_ticket(a.id)
    refuse_unless(t, "unpark")
    claim = next((e for e in reversed(records("events.jsonl")) if e["event"] == "flag-claim" and e["ticket"] == a.id), None)
    if not claim:
        die(f"{a.id} is blocked-contract with no flag claim on record; nothing names the flags it waits for")
    named = unit_alternate(t["unit"])
    if named != claim["alternate"]:
        die(f"{a.id} stays blocked-contract: its flag claim is for the alternate `{claim['alternate']}`, and the "
            f"contract builds unit {t['unit']} under {'`' + named + '`' if named else 'its own flags'}. "
            "The user accepts a unit's flags through /decomp-setup.")
    print(f"{a.id} -> {move(a.id, 'unpark', by=a.by, alternate=claim['alternate'])}")


def cmd_release(a):
    t, _ = read_ticket(a.id)
    if a.to not in ("open", "blocked-reference"):
        die("release --to open|blocked-reference")
    event = ("block" if a.to == "blocked-reference" else
             "unblock" if t["status"] == "blocked-reference" else "release")
    if not may_move(t, event):  # the user typed `release`, so name it and every status it accepts for --to
        accepted = "claimed" if a.to == "blocked-reference" else "claimed or blocked-reference"
        die(f"{a.id} is {t['status']}; release needs {accepted}")
    gaps = []
    if a.gap_list:  # read before anything changes: the record must be true
        if event != "block":
            die("release --gap-list needs --to blocked-reference")
        gaps = gap_lines(references_of(t, twin_index()))
        if not gaps:
            die(f"{a.id} has no unresolved reference to block on; see `dossier {a.id} --gaps`")
    discard_background(a.id)
    for kept in (check_dir(a.id), *winner_dirs(a.id)):  # the ticket's diff report and winning sources
        remove_tree(kept)
    with contextlib.suppress(OSError):
        (search_dir(a.id) / NOTICES_FILE).unlink()  # the ticket's next round states each adapter notice in full
    after = move(a.id, event, **({"gap_list": True} if gaps else {}))
    if gaps:
        append_note(a.id, "gap: " + "; ".join(gaps))
    print(f"{a.id} -> {after}")


def run_adapter(name, environment, **values):
    """Run an adapter that reports to the caller, in the project root. Exit 1, naming its exit code, when it fails.

    Its output goes straight through, in whatever encoding the tool writes.
    """
    if not CFG.get(name):
        die(f"decomp.json has no `{name}` adapter command; run /decomp-setup")
    code = launch(tool_command(CFG[name], **values), ROOT, environment, capture=False).returncode
    if code:
        die(f"the {name} adapter failed (exit {code})")


def cmd_inventory(a):
    environment = doctor(full=True)
    if git("tag", "--list", "decomp-start").strip() and not a.redo:
        die("the decomp-start tag exists, so inventory.json and expected/ are frozen; nothing was written. "
            "Redoing the inventory is /decomp-start's redo flow: with the user's go-ahead, run `inventory --redo`.", 2)
    run_adapter("inventory", environment)


def cmd_disasm(a):
    t, _ = read_ticket(a.id)
    environment, _ = prepare(t, judge=False)
    run_adapter("disasm", environment, expected=t["expected"], address=t["address"])


REFERENCE_KINDS = ("call", "jump", "data")
MASKED_HASH = re.compile(r"[0-9a-f]{64}")


def reference_fault(out, size):
    """What keeps the reference adapter's answer for a function of `size` bytes from its shape, or ''."""
    if not isinstance(out, dict):
        return "its output is not a JSON object"
    if not (isinstance(out.get("masked_sha256"), str) and MASKED_HASH.fullmatch(out["masked_sha256"])):
        return "`masked_sha256` must be a SHA-256 in 64 lower-case hex digits"
    if not isinstance(out.get("references"), list):
        return "`references` must be a list"
    last = 0
    for i, ref in enumerate(out["references"]):
        ref = ref if isinstance(ref, dict) else {}
        offset, target = ref.get("offset"), ref.get("target")
        if not (type(offset) is int and last <= offset < size):
            return f"reference {i}: `offset` must be a byte offset inside the function, no lower than the one before"
        if ref.get("kind") not in REFERENCE_KINDS:
            return f"reference {i}: `kind` must be one of {', '.join(REFERENCE_KINDS)}"
        if not (isinstance(target, str) and target):
            return f"reference {i}: `target` must be an address, written as inventory.json writes one"
        if not isinstance(ref.get("text", ""), str):
            return f"reference {i}: `text`, where given, must be the string its target holds"
        last = offset
    try:
        masked = bytes.fromhex(out.get("masked_bytes"))
    except (TypeError, ValueError):
        masked = b""
    if len(masked) != size or sha(masked) != out["masked_sha256"]:
        return f"`masked_bytes` must be the function's {size} bytes in hex, the ones `masked_sha256` is the hash of"
    return ""


def read_references(environment, t):
    """The reference adapter's answer for function t: its masked bytes, their hash and its references. Exit 1, naming the
    adapter, when it fails or answers in another shape."""
    command = tool_command(CFG["reference"], expected=t["expected"], address=t["address"])
    r = launch(command, ROOT, environment)
    if r.returncode != 0:
        die(f"the reference adapter failed (exit {r.returncode}) on {t['id']}: {r.stderr.strip()[-2000:]}")
    try:
        out = json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        out = None
    fault = reference_fault(out, t["size"])
    if fault:
        die(f"the reference adapter's output for {t['id']} is wrong: {fault}")
    return out


def find_function(name):
    """A ticket by id; before tickets exist, an inventory function by id, key or address."""
    if ticket_path(name).exists():
        return read_ticket(name)[0]
    if not (ROOT / "inventory.json").exists():
        die(f"no ticket {name} and no inventory.json")
    functions = read_inventory()["functions"]
    found = [f for f in functions if name in (f["id"], f["key"])]
    found = found or [f for f in functions if same_address(f["address"]) == same_address(name)]
    if len(found) != 1:
        die(f"no one function is named {name}: {', '.join(f['id'] for f in found) or 'inventory.json holds none'}")
    return dict(found[0], expected=expected_path(found[0]))


def alternate_fault(environment, t, compiler, name, entry, tree):
    """Why the build adapter did not build t's unit under the alternate `name`, or ''.

    Given a name, the adapter answers with a JSON line naming the set it built with. One that ignores
    the name cannot. The object is thrown away: nothing is compared or recorded.
    """
    with temp_folder("obj") as objdir:
        obj = str(Path(objdir) / f"{t['unit']}.obj")
        b = adapter(CFG["build"], t, compiler, obj, "", tree, environment, alternate=name)
    if b.returncode != 0:
        return f"the build adapter failed under alternate `{name}`: {(b.stderr or b.stdout)[-2000:]}"
    said = None
    for line in b.stdout.splitlines():
        with contextlib.suppress(ValueError):
            out = json.loads(line)
            if isinstance(out, dict) and "alternate" in out:
                said = out
    if not said or said["alternate"] != name:
        return (f"the build adapter ignored alternate `{name}`: it printed no JSON line "
                f"naming it, {json.dumps({'alternate': name})}")
    if "flags" in entry and said.get("flags") != entry["flags"]:
        return (f"under alternate `{name}` the build adapter built with the flags {json.dumps(said.get('flags'))}, "
                f"not the contract's {json.dumps(entry['flags'])}")
    return ""


def cmd_alternates(a):
    """Build one known function under each alternate, to prove the build adapter honours the name. The
    pipeline check runs it."""
    sets = alternates()
    if not sets:
        print("no alternates in decomp.json: nothing to build")
        return
    t, _ = read_ticket(a.id)
    compilers = {}
    for name, entry in sets.items():  # every compiler is resolved before anything is built
        compilers[name] = entry.get("compiler") or compiler_for(t["unit"])
        stop_if_unlisted(compilers[name], f"alternate `{name}`", "an alternate is built only with its own compiler")
    environment = doctor(full=False, need=tools_needed(compilers.values()))
    faults = []
    for name, entry in sets.items():
        fault = alternate_fault(environment, t, compilers[name], name, entry, os.getcwd())
        if fault:
            faults.append(fault)
        else:
            print(f"alternate `{name}`: built {t['id']}" + (f" with {compilers[name]}" if compilers[name] else ""))
    if faults:
        die("\n".join(faults))


def cmd_refs(a):
    """Run the reference adapter on one function, check its answer's shape, and print it. The pipeline check
    proves the adapter with --expect, on a function with a known reference."""
    if not CFG.get("reference"):
        if a.expect:
            die("decomp.json has no `reference` adapter command, so no reference can be proven")
        print("no reference adapter in decomp.json: nothing to check")
        return
    t = find_function(a.function)
    environment, _ = prepare(t, judge=False)
    out = read_references(environment, t)
    if a.expect:
        offset, kind, target = a.expect
        if not any(r["offset"] == int(offset, 0) and r["kind"] == kind
                   and same_address(r["target"]) == same_address(target) for r in out["references"]):
            die(f"the reference adapter does not report the {kind} at offset {offset} to {target} in {t['id']}; "
                f"it reports {json.dumps(out['references'])}")
    print(json.dumps(out))


# ---------- twins ----------

def twin_index_path():
    """The twin index: on this machine only, under .decomp/, shared by every worktree and never committed."""
    return checkout_dir() / "twins.json"


def lacking_expected():
    """The id of the first in-scope function with no expected bytes, so no twin index can be built, or None."""
    return next((f["id"] for f in read_inventory()["functions"]
                 if f["scope"] == "in" and not (ROOT / expected_path(f)).is_file()), None)


def twin_index():
    """Every in-scope function by id, in address order: its size, masked hash, references and masked bytes.

    Without a reference adapter the hash is that of the bytes as they are, there are no references, and
    no masked bytes are kept.
    The kept index is used while inventory.json and the adapter's command are the ones it was built from.
    """
    command = CFG.get("reference") or ""
    stamp = {"inventory": sha((ROOT / "inventory.json").read_bytes()), "reference": command, "format": 2}
    path = twin_index_path()
    try:
        kept = json.loads(path.read_text(encoding="utf-8"))
        if kept["stamp"] == stamp:
            return kept["functions"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    mine = sorted((f for f in read_inventory()["functions"] if f["scope"] == "in"),
                  key=lambda f: address_order(f["address"]))
    environment = doctor(full=False, need=tools_needed([])) if command else None  # no compiler is run here
    functions = {}
    for f in mine:
        t = dict(f, address=ticket_address(f["address"]), expected=expected_path(f))
        if not (ROOT / t["expected"]).is_file():
            die(f"{f['id']} has no expected bytes at {t['expected']}")
        if command:
            answer = read_references(environment, t)
        else:
            answer = {"masked_sha256": file_sha(ROOT / t["expected"]), "references": []}
        functions[f["id"]] = {"size": f["size"], "masked_sha256": answer["masked_sha256"],
                              "references": answer["references"], "masked_bytes": answer.get("masked_bytes")}
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps({"stamp": stamp, "functions": functions}), encoding="utf-8")
    os.replace(tmp, path)
    return functions


def twin_key(f):
    """What the twins of one group share, of an entry of the twin index."""
    return f["size"], f["masked_sha256"], tuple((r["offset"], r["kind"]) for r in f["references"])


def twin_groups(index):
    """The groups of two or more twins, each a list of ids in address order, the largest group first.

    Twins have the same size, the same masked hash, and the same kinds of reference at the same offsets.
    """
    groups = {}
    for tid, f in index.items():
        groups.setdefault(twin_key(f), []).append(tid)
    return sorted((g for g in groups.values() if len(g) > 1), key=lambda g: (-len(g), -index[g[0]]["size"]))


def cmd_twins(a):
    index = twin_index()
    if not CFG.get("reference"):
        print("no reference adapter in decomp.json: twins are the byte-identical functions only", file=sys.stderr)
    groups = twin_groups(index)
    if a.id:
        if a.id not in index:
            die(f"inventory.json has no in-scope function {a.id}")
        groups = [g for g in groups if a.id in g]
    if not groups:
        print(f"{a.id} has no twins" if a.id else "no twins")
    for g in groups:
        matched = sum(ticket_path(tid).is_file() and read_ticket(tid)[0]["status"] in MATCHED for tid in g)
        print(f"{index[g[0]]['size']}B {len(g)} members {matched} matched: {' '.join(g)}")


def twin_line(tickets, attempts):
    """The `twins:` line of `report`, or None where the twins cannot be counted, which stderr then explains.

    A report never fails over its twins: building the index may stop on the machine or the reference adapter.
    An open function is one that is not matched. A match is by port when the ticket's latest byte match, the one
    that was audited, was verified under the model `twin-port`.
    """
    lacking = lacking_expected()
    if lacking:
        print(f"report: no twin count, since {lacking} has no expected bytes", file=sys.stderr)
        return None
    try:
        groups = twin_groups(twin_index())
    except SystemExit:  # the message is on stderr already
        print("report: no twin count, since the twin index could not be built", file=sys.stderr)
        return None
    if not CFG.get("reference"):
        print("no reference adapter in decomp.json: twins are the byte-identical functions only", file=sys.stderr)
    matched = {t["id"] for t in tickets if t["status"] in MATCHED}
    unmatched = {t["id"] for t in tickets} - matched
    waiting = sum(len(unmatched.intersection(g)) for g in groups if matched.intersection(g))
    verified_by = {r["ticket"]: r["model"] for r in attempts if r["result"] == "bytes-match"}
    ported = sum(verified_by.get(tid) == PORT_MODEL for tid in matched)
    return f"twins:     {len(groups)} groups, {waiting} open with a matched twin, {ported} matched by port"


# ---------- port ----------

PORTS = "ports.jsonl"  # the ledger of ports tried: one record per pair of ticket and donor source
PORT_MODEL = "twin-port"  # the model `verify` records for a ported source
PORTABLE = READY + ("claimed",)  # statuses of a ticket a port may be tried for
IDENTIFIER = re.compile(r"(?<![\w$])[A-Za-z_$][\w$]*")


def marked_span(text, tid):
    """Where a function's text stands in its unit's source: (its marker's start, the next marker's start or the end).
    None unless its marker stands once."""
    marks = list(MARKER.finditer(text))
    at = [k for k, m in enumerate(marks) if m.group(1) == tid]
    if len(at) != 1:
        return None
    return marks[at[0]].start(), marks[at[0] + 1].start() if at[0] + 1 < len(marks) else len(text)


def port_tries():
    """The pairs of ticket and donor source a port was tried for: {(ticket id, SHA-256 of the donor's text)}."""
    return {(r["ticket"], r["donor_sha256"]) for r in records(PORTS)}


def port_donors(group, read):
    """The twins of a group a port may copy, in address order: (ticket, its function's text) for each that is audited
    and integrated. read gives a source file's text by its path, or None."""
    out = []
    for tid in group:
        if not ticket_path(tid).is_file():
            continue
        o = read_ticket(tid)[0]
        text = read(o["source"]) if o["status"] in FINISHED else None
        span = marked_span(text, tid) if text is not None else None
        if span:
            out.append((o, text[span[0]:span[1]]))
    return out


def untried_donor(tid, donors, tried):
    """The first donor whose source no port of ticket tid has tried, or None."""
    return next(((o, text) for o, text in donors if (tid, sha(text.encode())) not in tried), None)


def awaiting_port(groups, tried):
    """{ticket id: donor id} for each ready ticket that has a donor no port has tried, in the groups' order.
    The donors' sources are read from this checkout."""
    out = {}
    for g in groups:
        donors = None
        for tid in g:
            if ticket_path(tid).is_file() and read_ticket(tid)[0]["status"] in READY:
                donors = port_donors(g, checkout_text) if donors is None else donors
                donor = untried_donor(tid, donors, tried)
                if donor:
                    out[tid] = donor[0]["id"]
    return out


def checkout_text(path):
    """A file of this checkout as text with its line endings kept, or None."""
    try:
        with open(ROOT / path, encoding="utf-8", errors="replace", newline="") as f:
            return f.read()
    except OSError:
        return None


def branch_text(ref, path):
    """A file as a branch holds it, as text with its line endings kept, or None."""
    r = subprocess.run(["git", "show", f"{ref}:{path}"], cwd=ROOT, capture_output=True)
    return r.stdout.decode("utf-8", errors="replace") if r.returncode == 0 else None


def names_at(symbols, address, unit):
    """The names the symbol map gives an address, as code in `unit` may spell them: the global ones first, then the
    ones private to that unit, without the unit in front."""
    out = []
    for name, at in symbols.items():
        if isinstance(at, str) and same_address(at) == same_address(address):
            owner, private, own = name.rpartition(":")
            if not private or owner == unit:
                out.append((bool(private), own))
    return [name for _, name in sorted(out)]


def source_names(donor, recipient, words):
    """How a pair of symbol names is spelled in a source holding `words`: (the donor's spelling, the recipient's).

    A name is read as the symbol map spells it. Where no such word stands in the source, the object file decorates
    the name: the spelling is the longest word the donor's name holds, when the recipient's name is the same but
    for that word. None when neither reading finds the donor's name.
    """
    if donor in words:
        return donor, recipient
    for word in sorted((w for w in words if w in donor), key=lambda w: (-len(w), w)):
        at = donor.find(word)
        while at >= 0:
            head, tail = donor[:at], donor[at + len(word):]
            core = recipient[len(head):len(recipient) - len(tail)]
            if (recipient.startswith(head) and recipient.endswith(tail) and len(recipient) > len(head) + len(tail)
                    and IDENTIFIER.fullmatch(core)):
                return word, core
            at = donor.find(word, at + 1)
    return None


def port_renames(donor, t, block, index, symbols):
    """What a port of donor's function text to ticket t renames: (renames, missing, conflict).

    renames is {donor's spelling: recipient's spelling}. missing lists the addresses that need a name the symbol map
    lacks. conflict says which donor name would become two recipient names, and comes before any missing name. The
    functions' own addresses are paired, then their references by position: a pair of equal addresses needs no name.
    """
    pairs = [(donor["address"], t["address"])] + [
        (d["target"], r["target"]) for d, r in zip(index[donor["id"]]["references"], index[t["id"]]["references"])]
    to, missing, named = {}, [], []
    for d, r in pairs:  # a conflict is one by address, so no name the map gains can settle it
        theirs, mine = names_at(symbols, d, donor["unit"]), names_at(symbols, r, t["unit"])
        first = to.setdefault(same_address(d), r)
        if same_address(first) != same_address(r):
            first = (names_at(symbols, first, t["unit"]) or [first])[0]
            return {}, [], f"{(theirs or [d])[0]} would become {first} and {(mine or [r])[0]}"
        if same_address(d) != same_address(r):
            missing += [a for a, names in ((d, theirs), (r, mine)) if not names and a not in missing]
            named.append((theirs, mine))
    if missing:
        return {}, missing, ""
    words, renames = set(IDENTIFIER.findall(lexed(block)[0])), {}
    for theirs, mine in named:
        spelled = next(filter(None, (source_names(name, mine[0], words) for name in theirs)), None)
        if spelled and renames.setdefault(spelled[0], spelled[1]) != spelled[1]:
            return {}, [], f"{spelled[0]} would become {renames[spelled[0]]} and {spelled[1]}"
    return renames, [], ""


def ported_text(block, tid, renames):
    """A donor's function text as the ticket tid's: its marker names tid, and each renamed word in code (never in a
    comment or a literal) is replaced as a whole identifier."""
    marker = MARKER.match(block)
    out, at = [block[:marker.start(1)], tid], marker.end(1)
    for word in IDENTIFIER.finditer(lexed(block)[0], at):
        if word.group() in renames:
            out += [block[at:word.start()], renames[word.group()]]
            at = word.end()
    text = "".join(out + [block[at:]])
    return text if text.endswith("\n") else text + "\n"


def placed(text, t, block):
    """A unit's source with a function's text under ticket t's marker.

    It replaces what stands from the marker to the next one. Where the source has no such marker, it goes in
    address order: before the first marked function at a higher address, else at the end. A marker that stands
    twice is left for the guardrail scan to refuse.
    """
    marks = list(MARKER.finditer(text))
    span = marked_span(text, t["id"])
    if not span and any(m.group(1) == t["id"] for m in marks):
        return text
    if not span:
        later = (m.start() for m in marks if ticket_path(m.group(1)).is_file()
                 and address_order(read_ticket(m.group(1))[0]["address"]) > address_order(t["address"]))
        span = (next(later, len(text)),) * 2
    head = text[:span[0]]
    return head + ("\n" if head and not head.endswith("\n") else "") + block + text[span[1]:]


def cmd_port(a):
    """Port an audited and integrated twin's source to an open ticket, and build and compare it as `check` does.
    With no ticket, list each ready ticket that has such a twin not yet tried."""
    index = twin_index()
    if not CFG.get("reference"):
        print("no reference adapter in decomp.json: twins are the byte-identical functions only", file=sys.stderr)
    groups, tried = twin_groups(index), port_tries()
    if not a.id:
        for tid, donor in awaiting_port(groups, tried).items():
            print(f"{tid} {donor}")
        return
    t, _ = read_ticket(a.id)
    if t["status"] not in PORTABLE:
        die(f"{a.id} is {t['status']}; port needs {', '.join(PORTABLE[:-1])} or {PORTABLE[-1]}")
    group = next((g for g in groups if a.id in g), None)
    if not group:
        die(f"{a.id} has no twins")
    integ, branch = CFG["integration_branch"], f"w/{a.id}"
    donors = port_donors(group, lambda path: branch_text(integ, path))
    if not donors:
        die(f"no twin of {a.id} is integrated with its source on {integ}: only an audited and integrated twin is a donor")
    found = untried_donor(a.id, donors, tried)
    if not found:
        die(f"already tried: a port of {a.id} from {', '.join(o['id'] for o, _ in donors)}. "
            "A port is tried once per ticket and donor source, so the ticket goes to a writer")
    if git("branch", "--list", branch).strip():
        die(f"the branch {branch} exists, and a port starts it from {integ}: a writer's work is never overwritten. "
            "Remove the branch first")
    donor, block = found
    try:
        symbols = json.loads(branch_text(integ, SYMBOLS) or "{}")
    except ValueError:
        die(f"{SYMBOLS} on {integ} is not JSON")
    out = {"twin": donor["id"], "result": "", "differ_bytes": None}
    renames, missing, conflict = port_renames(donor, t, block, index, symbols)
    if missing:  # no try: the port runs once the map holds the names
        note = f"gap: a port from twin {donor['id']} needs a name in the symbol map for {', '.join(missing)}"
        if note not in " ".join(read_ticket(a.id)[1].split()):
            append_note(a.id, note)
        print(json.dumps(dict(out, result="gap", missing=missing)))
        return
    record = {"ticket": a.id, "unix": now(), "twin": donor["id"], "donor_sha256": sha(block.encode())}
    if conflict:
        append(PORTS, dict(record, result="name-conflict", differ_bytes=None))
        append_note(a.id, f"port of twin {donor['id']}: name-conflict: {conflict}")
        print(json.dumps(dict(out, result="name-conflict", conflict=conflict)))
        return
    environment, compiler = prepare(t)
    report = check_dir(a.id) / "port.txt"  # beside the report of `check`, which it leaves as it is
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_bytes(b"")
    with Worktree(integ) as tree:
        dest = Path(tree) / t["source"]
        dest.parent.mkdir(parents=True, exist_ok=True)
        with open(dest, "w", encoding="utf-8", newline="") as f:
            f.write(placed(branch_text(integ, t["source"]) or "", t, ported_text(block, a.id, renames)))
        result, n, log = build_and_diff(environment, t, compiler, tree, str(report))
        if result == "bytes-match":  # the one file, as a writer commits it
            git("add", "--", t["source"], cwd=tree)
            git("commit", "-q", "--allow-empty", "-m", f"decomp: {a.id} port of twin {donor['id']}", cwd=tree)
            git("branch", branch, "HEAD", cwd=tree)
    append(PORTS, dict(record, result=result, differ_bytes=n))
    if result == "bytes-match":
        out["branch"] = branch
    else:
        append_note(a.id, f"port of twin {donor['id']}: {result}" + ("" if n is None else f" {n}B"))
    print(json.dumps(dict(out, result=result, differ_bytes=n, report=str(report))))
    if log:
        print(log)


# ---------- check trail and the template-search gate ----------

TRAIL = "trail.jsonl"  # the check trail: this machine only, never committed, shared by every worktree
GATE_OPENS = ("register-allocation", "statement-order", "expression-shape")  # categories small source variations fix
GATE_CLOSES = ("reference-gap", "data-layout", "calling-convention", "optimization", "unit-order", "build-fail")
GATE_STALL = 3  # attempts with no fall in differ_bytes that open the gate


def trail(tid):
    """The ticket's check trail, oldest first: one record per `check` run and per template round."""
    p = checkout_dir() / TRAIL
    if not p.exists():
        return []
    return [r for r in (json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()) if r["ticket"] == tid]


def append_trail(tid, by, result, differ_bytes, category, **more):
    """Add one attempt to the check trail. by is `check` or `search`; more holds the fields only a `check` has."""
    p = checkout_dir() / TRAIL
    p.parent.mkdir(parents=True, exist_ok=True)
    rec = {"unix": now(), "ticket": tid, "by": by, "result": result, "differ_bytes": differ_bytes, "category": category,
           **more}
    with p.open("a", encoding="utf-8", newline="\n") as f:
        f.write(json.dumps(rec, sort_keys=True) + "\n")


def stalled(entries):
    """True when the last GATE_STALL attempts show no fall in differ_bytes: none is closer than the first of them."""
    last = [float("inf") if e["differ_bytes"] is None else e["differ_bytes"] for e in entries[-GATE_STALL:]]
    return len(last) == GATE_STALL and last[-1] != float("inf") and min(last[1:]) >= last[0]


def gate(t):
    """Whether template search is open for ticket t, from its tier and check trail: (open, reason)."""
    entries = trail(t["id"])
    if CFG.get("template_search") is not True:
        return False, "the contract does not allow template search"
    if t["tier"] == "TINY":
        return False, "a TINY ticket never uses template search"
    if not entries:
        return False, "no check has run for this ticket on this machine"
    latest = entries[-1]
    if latest["by"] == "check" and latest["result"] == "bytes-match":  # a round's match is not one until check says so
        return False, "the latest check matched"
    claimed = claimed_alternate(t["id"], entries)
    if claimed:
        return False, (f"the latest check made a flag claim: its source matches under the alternate `{claimed}`, "
                       "which no template fixes")
    category = latest["category"]
    if category in GATE_CLOSES:
        return False, f"the latest category, {category}, needs a stop or a report, which no template fixes"
    if category in GATE_OPENS:
        return True, f"the latest category is {category}"
    if stalled(entries):
        return True, f"differ_bytes has not fallen over the last {GATE_STALL} attempts"
    return False, (f"it opens on a latest category of {', '.join(GATE_OPENS[:-1])} or {GATE_OPENS[-1]}, "
                   f"or after {GATE_STALL} attempts with no fall in differ_bytes")


def check_dir(tid):
    """Where a ticket's last `check` keeps its diff report: on this machine only, shared by every worktree."""
    return checkout_dir() / "check" / tid


def input_fingerprint(t, compiler, tree):
    """One hash over all that decides what `check` finds for ticket t in tree. The writer's category is not part of it.

    The files are the source, every project header it reaches, the symbol map, the expected bytes, and
    everything under tools/ (the adapter scripts that the contract's commands run, and this tool).
    """
    tree = Path(tree)
    files = [t["source"], SYMBOLS, t["expected"]]
    copied = []  # shared type names the source defines: a header it does not include can give it one
    if (tree / t["source"]).is_file():
        files += included(tree, t["source"])[0]
        text = (tree / t["source"]).read_text(encoding="utf-8", errors="replace")
        copied = sorted({n for n, _ in type_definitions(text)} & shared_types(tree))
    files += sorted(p.relative_to(tree).as_posix() for p in (tree / "tools").rglob("*")
                    if p.is_file() and "__pycache__" not in p.parts)
    inputs = {"compiler": compiler, "contract": CFG, "address": t["address"],
              "copied": copied, "environment": environment_stamp(toolchain()),
              "files": [[f, file_sha(tree / f) if (tree / f).is_file() else None] for f in files]}
    return sha(json.dumps(inputs, sort_keys=True).encode())


def unchanged_check(tid, fingerprint, report):
    """The ticket's latest `check` record when its result still stands, else None.

    It stands, whatever its result, when it was made from these inputs and the report on disk is the one it
    left: a check that was killed leaves another. A record without a fingerprint never stands.
    """
    last = next((r for r in reversed(trail(tid)) if r["by"] == "check"), {})
    stands = (last.get("fingerprint") == fingerprint
              and report.is_file() and file_sha(report) == last.get("report_sha256"))
    return last if stands else None


# ---------- flag claims ----------

ALTERNATES_TRIED = "alternates.json"  # in check_dir: what the ticket's last trial of the alternates found
FLAG_CLAIM_LINE = ("flag claim: this source equals the original in every byte under the alternate `{name}`, and not "
                   "under the contract's flags. It is no match. Stop: commit the source and report `local: differ`, "
                   "category `optimization`, with `{name}` in the note.")


def claim_dir(tid):
    """Where a ticket's flag claim keeps its checkpoint: on this machine only, shared by every worktree."""
    return checkout_dir() / "claim" / tid


def alternates_tried(tid, fingerprint):
    """What the trial of the alternates found for these inputs of ticket tid, or None when none ran on them."""
    state = read_json(check_dir(tid) / ALTERNATES_TRIED)
    return state if fingerprint and state.get("fingerprint") == fingerprint else None


def claimed_alternate(tid, entries):
    """The alternate the ticket's latest `check` (in entries, its trail) made a flag claim under, or None."""
    last = next((r for r in reversed(entries) if r["by"] == "check"), {})
    return (alternates_tried(tid, last.get("fingerprint")) or {}).get("flag_claim")


def try_alternates(environment, t, compiler, tree):
    """Build t's unit as tree holds it once under each of the contract's alternates, and compare each build.

    Returns the names (tried, matched, skipped), each in the contract's order. An alternate is skipped when
    its own compiler is not usable on this machine: the check it belongs to goes on. Each diff report is
    thrown away with its object, so the report of the contract's build stays the ticket's.
    """
    usable = {x["name"] for x in toolchain()["tools"]} - set(environment.unusable)
    tried, matched, skipped = [], [], []
    for name, entry in alternates().items():
        if name == unit_alternate(t["unit"]):  # already the unit's own build
            continue
        own = entry.get("compiler") or compiler
        if own and own not in usable:
            skipped.append(name)
            continue
        tried.append(name)
        with temp_folder("obj") as objdir:
            report = str(Path(objdir) / "diff.txt")
            obj, failure = build_unit(environment, t, own, tree, t["source"], objdir, report, alternate=name)
            if not failure and diff_unit(environment, t, own, tree, t["source"], obj, report)[0] == "bytes-match":
                matched.append(name)
    return tried, matched, skipped


def keep_claim(t, tree, matched):
    """Keep the source that matched under the alternates `matched`, and its hash, as the claim's checkpoint."""
    data = (Path(tree) / t["source"]).read_bytes()
    kept = claim_dir(t["id"])
    remove_tree(kept)
    kept.mkdir(parents=True)
    (kept / Path(t["source"]).name).write_bytes(data)
    claim = {"ticket": t["id"], "unit": t["unit"], "alternate": matched[0], "matched": matched,
             "source": t["source"], "source_sha256": sha(data), "unix": now()}
    (kept / "claim.json").write_text(json.dumps(claim, sort_keys=True) + "\n", encoding="utf-8")


def alternate_fields(environment, t, compiler, fingerprint, result, asked):
    """What `check` says about the alternates for a result on these inputs: (fields, whether it built now).

    The alternates are tried once per input fingerprint, only on a `differ`, and only when the writer
    asked (the `optimization` category or `--alternates`) or the ticket's attempts have stalled. A later
    check of the same inputs replays what the trial found.
    """
    state, built = alternates_tried(t["id"], fingerprint), False
    if state is None:
        if result != "differ" or not alternates() or not (asked or stalled(trail(t["id"]))):
            return {}, False
        tried, matched, skipped = try_alternates(environment, t, compiler, os.getcwd())
        state = {"fingerprint": fingerprint, "tried": tried, "skipped": skipped,
                 "flag_claim": matched[0] if matched else None}
        if matched:
            keep_claim(t, os.getcwd(), matched)
        (check_dir(t["id"]) / ALTERNATES_TRIED).write_text(json.dumps(state, sort_keys=True) + "\n", encoding="utf-8")
        built = True
    fields = {"alternates_tried": state["tried"]}
    if state["skipped"]:
        fields["alternates_skipped"] = state["skipped"]
    if state["flag_claim"]:
        fields["flag_claim"] = state["flag_claim"]
    return fields, built


def clean_tree_claim(environment, t, compiler, tree, name, aid):
    """Build t's unit in the clean tree under the alternate `name`, and compare: `verify` confirming a flag claim.

    Returns the diff report kept as the claim's evidence, or None, with nothing kept, when that build fails
    or differs. The source has passed the guardrail scan by now: only a `differ` reaches this.
    """
    evidence = ledger(f"evidence/{aid}.{name}.txt")
    with temp_folder("obj") as objdir:
        obj, failure = build_unit(environment, t, compiler, tree, t["source"], objdir, str(evidence), alternate=name)
        if not failure and diff_unit(environment, t, compiler, tree, t["source"], obj, str(evidence))[0] == "bytes-match":
            evidence.touch()
            return evidence
    evidence.unlink(missing_ok=True)
    return None


def print_check(t, result, differ_bytes, report, debt, **more):
    """The one JSON line of `check`, with the gate as the trail has it now, then the line of a flag claim."""
    is_open, reason = gate(t)
    print(json.dumps({"result": result, "differ_bytes": differ_bytes, "report": str(report),
                      "search_open": is_open, "search_reason": reason, "debt": debt, **more}))
    if more.get("flag_claim"):
        print(FLAG_CLAIM_LINE.format(name=more["flag_claim"]))


def cmd_check(a):
    t, _ = read_ticket(a.id)
    if a.category and a.category not in CATEGORIES:
        die(f"unknown category {a.category}; the mismatch categories are {', '.join(sorted(CATEGORIES))}")
    environment, compiler = prepare(t)
    report = check_dir(t["id"]) / "diff.txt"  # one path per ticket: this check's report replaces the last one's
    fingerprint = input_fingerprint(t, compiler, os.getcwd())
    asked = a.alternates or a.category == "optimization"
    last = None if a.force else unchanged_check(t["id"], fingerprint, report)
    if last:  # the contract's build is not repeated and nothing is recorded, so it is no attempt
        more, built = alternate_fields(environment, t, compiler, fingerprint, last["result"], asked)
        note = ("nothing that decides the result changed since the last check, so " +
                ("the contract's build was not repeated and nothing was recorded. The alternates were not yet "
                 "tried on this source, so each was built once" if built else
                 "nothing was built or recorded: make a change or stop"))
        if a.category and a.category != last["category"]:  # a category belongs to the attempt that read it
            note += f". The category was not updated: that check's stays {last['category'] or 'unset'}"
        print_check(t, last["result"], last["differ_bytes"], report, last.get("debt", []), unchanged=True, note=note,
                    **more)
        if last.get("message"):
            print(last["message"])
        return
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_bytes(b"")
    if a.force:  # judged again in full: what the last trial of the alternates found no longer stands
        (report.parent / ALTERNATES_TRIED).unlink(missing_ok=True)
    debt = []
    result, n, log = build_and_diff(environment, t, compiler, os.getcwd(), str(report), debt)
    category = "" if result == "bytes-match" else a.category or ("build-fail" if result == "build-fail" else "")
    append_trail(t["id"], "check", result, n, category, fingerprint=fingerprint,
                 report_sha256=file_sha(report) if report.is_file() else None, message=log, debt=debt)
    more, _ = alternate_fields(environment, t, compiler, fingerprint, result, asked)
    print_check(t, result, n, report, debt, **more)
    if log:
        print(log)


def cmd_verify(a):
    frozen_check()
    t, _ = read_ticket(a.id)
    compiler = own = compiler_for(t["unit"])
    if a.alternate:  # the alternate a writer's flag claim names: it comes from the contract or not at all
        listed = alternates()
        if a.alternate not in listed:
            die(f"verify --alternate: `{a.alternate}` is not one of the contract's alternates "
                f"({', '.join(listed) or 'it lists none'}); nothing was built or recorded")
        own = listed[a.alternate].get("compiler") or compiler
        stop_if_unlisted(own, f"alternate `{a.alternate}`", "an alternate is built only with its own compiler")
    environment = doctor(full=True, need=tools_needed([compiler, own]))
    refuse_unless(t, "bytes-match")
    if a.category == "none":  # a writer that matched reports no category
        a.category = None
    if a.category and a.category not in CATEGORIES:
        die(f"unknown category {a.category}")
    template_round = kept_round(a.id) if a.template_round else None
    stop_if_edition_differs(environment, t)
    integ, branch = CFG["integration_branch"], a.branch or f"w/{a.id}"
    changed = git("diff", "--name-only", f"{integ}...{branch}").split()
    stamp = now()
    aid = next_attempt_id(a.id)
    evidence = ledger(f"evidence/{aid}.txt")
    rec = {"id": aid, "ticket": a.id, "unix": stamp, "model": a.model, "tier": t["tier"],
           "category": a.category or "", "differ_bytes": None, "evidence": evidence.relative_to(ROOT).as_posix()}
    outside = [p for p in changed if p != t["source"]]
    debt, claim = [], None
    if outside:
        result, n, log = "guardrail", None, f"branch touches guarded paths: {outside}"
        swept = [q for q in outside if q.startswith(("tickets/", "ledger/"))]
        if swept:
            log += f"\n{swept} are status files: the branch was committed too broadly (stage named paths only)"
        src = b""
    else:
        src = git_bytes("show", f"{branch}:{t['source']}")
        with Worktree(integ) as tree:
            dest = Path(tree) / t["source"]
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(src)
            result, n, log = build_and_diff(environment, t, compiler, tree, str(evidence), debt)
            if a.alternate and result == "differ":
                claim = clean_tree_claim(environment, t, own, tree, a.alternate, aid)
    if claim:  # the attempt stays a difference: a flag claim is never a match
        rec["flag_claim"] = a.alternate
    rec.update(result=result, differ_bytes=n, source_sha256=sha(src),
               debt=dict(collections.Counter(d["kind"] for d in debt)))
    if result == "bytes-match":
        rec["category"] = ""
    elif not rec["category"]:
        rec["category"] = {"build-fail": "build-fail", "guardrail": "unknown"}.get(result, "unknown")
    if log:
        with evidence.open("a", encoding="utf-8", newline="\n") as f:
            f.write(log + "\n")
    if template_round:  # in the evidence file, so the ledger's committed fields stay as they are
        with evidence.open("a", encoding="utf-8", newline="\n") as f:
            f.write(ROUND_EVIDENCE + json.dumps(template_round, sort_keys=True) + "\n")
    append("attempts.jsonl", rec)
    out = {"attempt": aid, "result": result, "differ_bytes": n}
    if a.alternate:
        out["flag_claim"] = a.alternate if claim else None
    if result == "bytes-match":
        move(a.id, "bytes-match")
    elif claim:  # parked until the contract names the unit's flags; the writer's branch is left as it is
        out["status"] = move(a.id, "park", alternate=a.alternate, source_sha256=rec["source_sha256"],
                             evidence=claim.relative_to(ROOT).as_posix(), attempt=aid)
    print(json.dumps(out))
    sys.exit(0 if result == "bytes-match" else 4)


def cmd_audit(a):
    t, _ = read_ticket(a.id)
    refuse_unless(t, f"audit-{a.verdict}")
    last = [r for r in records("attempts.jsonl") if r["ticket"] == a.id][-1]
    branch = a.branch or f"w/{a.id}"
    if a.verdict == "pass" and sha(git_bytes("show", f"{branch}:{t['source']}")) != last["source_sha256"]:
        die("branch changed since verify; record a fail, then verify again", 2)
    if a.verdict == "pass":
        move(a.id, "audit-pass", last=last, auditor=a.auditor)
        print(f"matched {a.id} (attempt {last['id']})")
    else:
        move(a.id, "audit-fail", last=last, auditor=a.auditor)
        append_note(a.id, f"audit-fail: {a.note or 'see auditor'}")
        print(f"audit failed {a.id}; ticket back to claimed")


def cmd_integrate(a):
    t, _ = read_ticket(a.id)
    refuse_unless(t, "integrate")
    branch = a.branch or f"w/{a.id}"
    r = subprocess.run(["git", "merge-base", "--is-ancestor", branch, CFG["integration_branch"]], cwd=ROOT)
    if r.returncode != 0:
        die(f"{branch} is not merged into {CFG['integration_branch']}")
    move(a.id, "integrate")
    print(f"integrated {a.id}")


def includes(text):
    """The file each include directive of a source text names. Comments and literals cannot fake one."""
    code, bare = lexed(text.replace("\r\n", "\n").replace("\r", "\n"))
    names = set()
    for c, b in zip(code.split("\n"), bare.split("\n")):
        m = INCLUDE.match(c)
        name = m and INCLUDE_NAME.match(b, m.start(2))
        if name:
            names.add(name.group(1) or name.group(2))
    return names


def in_tree(tree, parts):
    """The file under tree that these path parts name, whatever case they are written in. None when none.

    A compiler on a case-blind file system, or behind a compatibility layer, opens `Types.h`
    for `types.h`, so the scan follows it there too.
    """
    here = Path(tree)
    for part in parts:
        if not here.is_dir():
            return None
        same = [e for e in here.iterdir() if e.name.casefold() == part.casefold()]
        if not same:
            return None
        here = next((e for e in same if e.name == part), same[0])
    return here if here.is_file() else None


def included(tree, source):
    """Every file in the tree that source includes, directly or through another header.

    Returns (their paths relative to tree, violations). A name is looked up beside the
    including file and under include/. One that points outside the project is a violation.
    One found nowhere in the tree is taken to be the toolchain's own header.
    """
    found, bad, todo = [], [], [source]
    seen = {source.casefold()}
    while todo:
        rel = todo.pop()
        text = (Path(tree) / rel).read_text(encoding="utf-8", errors="replace")
        for name in sorted(includes(text)):
            spelled = name.replace("\\", "/")
            inside = 0
            if not spelled.startswith("/") and not re.match(r"[A-Za-z]:", spelled):
                for base in (os.path.dirname(rel), "include"):
                    parts = os.path.normpath(os.path.join(base, spelled)).replace("\\", "/").split("/")
                    if parts[0] == "..":
                        continue
                    inside += 1
                    hit = in_tree(tree, parts)
                    hit = hit and hit.relative_to(tree).as_posix()
                    if hit and hit.casefold() not in seen:
                        seen.add(hit.casefold())
                        found.append(hit)
                        todo.append(hit)
            if not inside:
                bad.append(f"{rel}: include outside the project: {name}")
    return sorted(found), bad


CANDIDATE = re.compile(r"c/[0-9A-Za-z_.-]+")  # a candidate ref: a branch holding a change to frozen paths


def candidate_ref(a):
    """The candidate ref a `revalidate` was given, or exit 2 when it was not given one, alone."""
    ref = a.candidate or ""
    if a.ref or a.header:
        die("--candidate rebuilds every matched ticket on a c/<slug> branch: it takes no --ref and no --header", 2)
    known = subprocess.run(["git", "show-ref", "--verify", "--quiet", f"refs/heads/{ref}"], cwd=ROOT).returncode == 0
    if not CANDIDATE.fullmatch(ref) or not known:
        die(f"--candidate takes a branch named c/<slug>; '{ref}' is not one. "
            "A repair ref goes to `revalidate --ref`.", 2)
    return ref


def judge_candidate(ref):
    """Hand a candidate ref to its own copy of this tool, run in a clean worktree of it. Records nothing.

    The copy in that tree rebuilds every ticket this project holds matched, so the candidate's
    tool, adapters, manifest, and contract are the ones that judge it.
    """
    with Worktree(ref) as tree:
        own = Path(tree) / "tools" / "decomp.py"
        if not own.exists():
            die(f"{ref} holds no tools/decomp.py to judge it", 2)
        cmd = [sys.executable, str(own), "revalidate", "--candidate", ref, "--judged-for", str(ROOT)]
        code = subprocess.run(cmd, cwd=tree).returncode
    sys.exit(code)


def cmd_revalidate(a):
    judging = bool(a.judged_for)  # this copy sits in the candidate's worktree and judges it
    if a.candidate or judging:
        candidate = candidate_ref(a)
        if not judging:
            judge_candidate(candidate)
        if git("rev-parse", "HEAD") != git("rev-parse", f"refs/heads/{candidate}"):
            die("--judged-for is set only by this tool, in its own worktree of the candidate; "
                "run `revalidate --candidate c/<slug>`", 2)
    gone = []
    if judging:  # the one exception to the frozen check: the candidate exists to change frozen paths
        matched_ids = [t["id"] for t in all_tickets(Path(a.judged_for)) if t["status"] in MATCHED]
        gone = [i for i in matched_ids if not ticket_path(i).exists()]
        ts = [read_ticket(i)[0] for i in matched_ids if i not in gone]
    else:
        frozen_check()
        ts = [t for t in all_tickets() if t["status"] in REGRESSABLE]
    built_with = {t["unit"]: compiler_for(t["unit"]) for t in ts}  # stops here, before any status is written
    environment = doctor(need=tools_needed([]) | {CFG.get("compiler", "")})
    unusable = environment.unusable
    ref = candidate if judging else a.ref or CFG["integration_branch"]
    on_integ = not judging and ref == CFG["integration_branch"]
    if not on_integ and not judging:
        outside = [p for p in git("diff", "--name-only", f"{CFG['integration_branch']}...{ref}").split()
                   if not p.startswith("include/") and p != SYMBOLS]
        if outside:
            event_rejected_repair(ref)
            die(f"{ref} touches paths outside include/ and {SYMBOLS}: {outside}", 5)
    bad, skipped, measured = len(gone), 0, 0
    for i in gone:
        print(f"REGRESSED {i} on {ref}: the candidate holds no such ticket")
    # One report path for the whole run: nothing reads a report after its ticket is judged.
    with (contextlib.nullcontext(str(ROOT)) if judging else Worktree(ref)) as tree, temp_folder("rep") as reports, \
            contextlib.ExitStack() as opened:
        before = []  # the integration branch's tree, checked out once a ref trips a rule
        report = str(Path(reports) / "diff.txt")
        if a.header:
            name = Path(a.header).name.casefold()  # every ticket that reaches the header, through any chain
            ts = [t for t in ts if (Path(tree) / t["source"]).exists() and any(
                Path(h).name.casefold() == name for h in included(tree, t["source"])[0])]
        for t in ts:
            why = ("this machine's edition holds it differently" if edition_differs(environment, t) else
                   f"its compiler '{built_with[t['unit']]}' is not usable here" if built_with[t["unit"]] in unusable
                   else "")
            if why:  # its bytes cannot be measured on this machine, either way
                skipped += 1
                print(f"SKIPPED {t['id']}: {why}")
                continue
            measured += 1
            with contextlib.suppress(OSError):
                os.unlink(report)
            legacy = []

            def failing(bad):
                """A rule the match already trips is legacy debt. What a ref itself writes still fails."""
                new = []
                if not on_integ:
                    if not before:
                        before.append(opened.enter_context(Worktree(CFG["integration_branch"])))
                    new = added_refusals(bad, before[0], t["source"], shared_types(tree))
                if not new:
                    legacy.extend(bad)
                return new

            result, n, _ = build_and_diff(environment, t, built_with[t["unit"]], tree, report, failing=failing)
            ok = result == "bytes-match"
            for line in legacy if ok else []:
                print(f"LEGACY {t['id']} on {ref}: {line}")
            if not ok:
                bad += 1
                print(f"REGRESSED {t['id']} on {ref}: {result} {n}")
            if on_integ:
                if ok and may_move(t, "revalidate-pass"):
                    move(t["id"], "revalidate-pass")
                elif not ok:
                    move(t["id"], "regress")
    if bad and not on_integ and not judging:
        event_rejected_repair(ref)
    print(f"revalidated {measured} on {ref}: {bad} regressed, {skipped} skipped")
    if bad and not (judging and skipped):  # a candidate that was not fully measured is exit 6, whatever it broke
        sys.exit(5)
    if skipped and not on_integ:  # a repair or candidate is proven only where every match it could break was rebuilt
        print(f"ENVIRONMENT: {skipped} matched tickets could not be measured on this machine", file=sys.stderr)
        die(f"{ref} is not proven here; revalidate it on a machine that can build every ticket above.", ENV_EXIT)


def cmd_note(a):
    append_note(a.id, " ".join(a.text))


def grams(data):
    if len(data) < 3:
        return {data} if data else set()
    return {data[i:i + 3] for i in range(len(data) - 2)}


def cmd_similar(a):
    t, _ = read_ticket(a.id)
    if not CFG.get("reference"):
        print("no reference adapter in decomp.json: raw bytes are compared, and twins are the byte-identical "
              "functions only", file=sys.stderr)
    for s, o, _, twin in closest_solved(t, a.n):
        print(f"{s:.2f} {o['id']} {o['size']}B {o['source']}{' twin' if twin else ''}")


def symbol_names(unit):
    """The symbol map as `unit` reads it: address to name, a global name before one private to the unit.

    A name private to another unit (`<unit>:<name>`) names nothing here.
    """
    path = ROOT / SYMBOLS
    entries = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    names = {}
    for name, address in sorted(entries.items(), key=lambda e: e[0].startswith(f"{unit}:")):
        private = re.match(r"u\d+:", name)  # a C++ name holds `::`, which is not this prefix
        if not private or private[0] == f"{unit}:":
            names.setdefault(same_address(address), name)
    return names


def notes_of(body):
    """The ticket's attempt notes, oldest first, as `note` writes them."""
    section = body.partition("## Notes\n")[2].split("\n## ")[0]
    return [line[2:] for line in section.splitlines() if line.startswith("- ")]


def last_check(tid):
    last = next((r for r in reversed(trail(tid)) if r["by"] == "check"), None)
    if not last:
        return None
    report = check_dir(tid) / "diff.txt"
    return {"result": last["result"], "category": last["category"] or None, "differ_bytes": last["differ_bytes"],
            "report": str(report) if report.is_file() else None}


def references_of(t, index):
    """The ticket's references with their names from the symbol map, or "unavailable" with no reference adapter."""
    if t["id"] not in index:
        die(f"inventory.json has no in-scope function {t['id']}")
    if not CFG.get("reference"):
        return "unavailable"
    names = symbol_names(t["unit"])
    return [{"offset": r["offset"], "kind": r["kind"], "target": r["target"],
             "name": names.get(same_address(r["target"]))} for r in index[t["id"]]["references"]]


def gap_lines(references):
    """The lines `dossier --gaps` prints: one per reference the symbol map cannot name."""
    if references == "unavailable":
        return []
    return [f"{r['target']} {r['offset']} {r['kind']}" for r in references if r["name"] is None]


def cmd_dossier(a):
    """Print what the tool knows about one ticket, as one JSON line. It builds nothing and changes no project file."""
    t, body = read_ticket(a.id)
    index = twin_index()
    references = references_of(t, index)
    strings = unresolved = "unavailable"
    if references != "unavailable":
        strings = [{"offset": r["offset"], "target": r["target"], "text": r["text"].strip()}
                   for r in index[t["id"]]["references"] if r["kind"] == "data" and "text" in r]
        unresolved = sum(r["name"] is None for r in references)
    if a.gaps:
        if references == "unavailable":
            print("no reference adapter in decomp.json: unresolved references cannot be listed", file=sys.stderr)
            return
        for line in gap_lines(references):
            print(line)
        return
    group = next((g for g in twin_groups(index) if t["id"] in g), [])
    is_open, reason = gate(t)
    notes = notes_of(body)
    print(json.dumps({
        **{k: t[k] for k in ("id", "unit", "address", "size", "tier", "status")},
        "compiler": compiler_name(t["unit"]) or None,
        "unresolved": unresolved, "references": references, "strings": strings,
        "twins": [{"id": tid, "status": read_ticket(tid)[0]["status"] if ticket_path(tid).is_file() else None}
                  for tid in group],
        "similar": [{"closeness": round(c, 2), "id": o["id"], "size": o["size"], "source": o["source"], "twin": twin}
                    for c, o, _, twin in closest_solved(t)],
        "last_check": last_check(t["id"]),
        "search_open": is_open, "search_reason": reason,
        "notes": {"count": len(notes), "latest": notes[-1] if notes else None},
    }))


def cmd_lock(a):
    take_lock(a.name, a.by)
    print(f"locked {a.name}")


def cmd_unlock(a):
    lockfile(a.name).unlink(missing_ok=True)
    print(f"unlocked {a.name}")


LINK_MISMATCH_EXIT = 4  # the linked file is not the edition on this machine


def link_plan(environment, ts, inv):
    """Which units link from source, and the raw blocks of the target around them, on doctor's environment.

    Returns (source units: unit id to its in-scope functions in offset order, blocks, in-scope bytes).
    A unit links from source only when every in-scope function in it is integrated or revalidated
    and none is on this edition's differs list. Every other byte is a raw block.
    """
    status = {t["id"]: t for t in ts}
    funcs = inv["functions"]
    inn = [f for f in funcs if f["scope"] == "in"]
    by_unit = {}
    for f in inn:
        by_unit.setdefault(f["unit"], []).append(f)
    source = {}
    for unit, mine in by_unit.items():
        held = [status.get(f["id"]) for f in mine]
        if all(t and t["status"] in FINISHED and not edition_differs(environment, t) for t in held):
            missing = [f["id"] for f in mine if not isinstance(f.get("offset"), int)]
            if missing:
                die(f"inventory.json gives no file `offset` for {missing}; the link places a function by it. "
                    "Add it through the change flow (an inventory redo).")
            source[unit] = sorted(mine, key=lambda f: f["offset"])
    size = Path(toolchain()["target"]["path"]).stat().st_size
    placed = sorted((f["offset"], f["offset"] + f["size"]) for mine in source.values() for f in mine)
    blocks, at = [], 0
    for start, end in placed + [(size, size)]:
        if start > at:
            blocks.append({"offset": at, "size": start - at})
        at = max(at, end)
    return source, blocks, sum(f["size"] for f in inn)


def link_owner(offset, source, blocks, inv):
    """What owns a file offset of the target: a unit's function, the header, or a raw block."""
    for unit, mine in source.items():
        for f in mine:
            if f["offset"] <= offset < f["offset"] + f["size"]:
                return f"unit {unit} function {f['id']}"
    first = min((f["offset"] for f in inv["functions"] if isinstance(f.get("offset"), int)), default=None)
    if first is not None and offset < first:
        return "header"
    for b in blocks:
        if b["offset"] <= offset < b["offset"] + b["size"]:
            return f"raw block 0x{b['offset']:X} to 0x{b['offset'] + b['size']:X}"
    return "past the end of the target"


def cmd_link(a):
    if CFG.get("link_unavailable"):
        die(f"a whole-binary link is not available for this target: {CFG['link_unavailable']}", LINK_UNAVAILABLE_EXIT)
    if not CFG.get("link"):
        die("this project has no link adapter: decomp.json has no `link` command. It reaches a project past "
            "setup through the skill-upgrade section of /decomp-setup, as a change on a candidate branch.")
    ts = all_tickets()
    inv = read_inventory()
    whole = {t["unit"] for t in ts} - {t["unit"] for t in ts if t["status"] not in FINISHED}
    built_with = {u: compiler_for(u) for u in sorted(whole)}
    environment = doctor(need=tools_needed(built_with.values()))
    edition = environment.edition
    target = Path(toolchain()["target"]["path"])
    source, blocks, in_scope = link_plan(environment, ts, inv)
    out = local_dir() / "link" / target.name
    out.parent.mkdir(parents=True, exist_ok=True)
    out.unlink(missing_ok=True)
    from_source = sum(f["size"] for mine in source.values() for f in mine)
    linked = dict(edition=edition["name"], units=sorted(source), source_bytes=from_source, in_scope_bytes=in_scope)
    first, why = None, ""
    with Worktree(CFG["integration_branch"]) as tree, temp_folder("link") as objdir:
        objdir = Path(objdir)
        objects = []
        for unit, mine in sorted(source.items()):
            t = next(t for t in ts if t["unit"] == unit)
            obj = objdir / f"{unit}.obj"
            b = adapter(CFG["build"], t, built_with[unit], str(obj), "", tree, environment, alternate=unit_alternate(unit))
            if b.returncode != 0:
                why = f"unit {unit} did not build: {(b.stderr or b.stdout)[-2000:]}"
                break
            objects.append({"unit": unit, "source": t["source"], "obj": str(obj), "functions": [
                {k: f[k] for k in ("id", "address", "offset", "size")} for f in mine]})
        if not why:
            plan = objdir / "plan.json"
            plan.write_text(json.dumps({"objects": objects, "blocks": blocks, "output": str(out)}, indent=1),
                            encoding="utf-8")
            r = launch(tool_command(CFG["link"], plan=plan, out=out), tree, environment)
            if r.returncode != 0 or not out.is_file():
                why = f"the link adapter failed (exit {r.returncode}): {(r.stderr or r.stdout)[-2000:]}"
    share = f"{from_source} / {in_scope} in-scope code B from source ({100 * from_source / in_scope:.2f}%)" \
        if in_scope else "no in-scope code"
    if why:
        event_link("fail", **linked)
        print(f"link: fail; {share}; output {out}")
        die(why)
    got, want = out.read_bytes(), target.read_bytes()
    more = {"sha256": sha(got), "size": len(got)}
    result = "pass"
    if got != want:
        result = "mismatch"
        first = next((i for i, (x, y) in enumerate(zip(got, want)) if x != y), min(len(got), len(want)))
        more["first_differ"] = first
    event_link(result, **linked, **more)
    print(f"link: {result}; {share}; output {out}")
    if first is not None:
        print(f"first difference at file offset 0x{first:X}: {link_owner(first, source, blocks, inv)}; "
              f"output {len(got)} B sha256 {sha(got)[:16]}, edition '{edition['name']}' {len(want)} B sha256 "
              f"{sha(want)[:16]}")
        sys.exit(LINK_MISMATCH_EXIT)


LINK_MILESTONE_FLOOR = 16 * 1024  # bytes: the default milestone never drops below this


def link_milestone(total):
    """The milestone size in bytes: `link_milestone` in decomp.json (a percentage like "10%" or a byte
    count), else 5% of the in-scope bytes with a floor of 16 KB. An override is used as given."""
    want = CFG.get("link_milestone")
    if want is None:
        return max(LINK_MILESTONE_FLOOR, -(-total * 5 // 100))
    text = str(want).strip()
    try:
        if text.endswith("%"):
            return -(-int(float(text[:-1]) * total) // 100)
        return int(text)
    except ValueError:
        die(f"decomp.json `link_milestone` is {want!r}; use a percentage such as \"5%\" or a byte count.")


def milestone_line(ts):
    """The report's milestone state: due when units fully matched since the last link reach the milestone."""
    if CFG.get("link_unavailable"):
        return "not due (link unavailable for this target)"
    linked = set()
    for e in records("events.jsonl"):
        if e.get("event") == "link":
            linked = set(e.get("units", []))
    open_units = {t["unit"] for t in ts if t["status"] not in FINISHED}
    fresh = sum(t["size"] for t in ts if t["unit"] not in open_units and t["unit"] not in linked)
    size = link_milestone(sum(t["size"] for t in ts))
    return f"{'due' if fresh >= size else 'not due'} ({fresh} B newly matched of {size} B)"


def project_state(ts):
    """finished, stuck or more. Regressed, blocked-reference and blocked-contract tickets are not ready work here."""
    if ts and all(t["status"] == "revalidated" for t in ts):
        return "finished"
    if any(t["status"] not in ("regressed", "blocked-reference", "blocked-contract", "revalidated") for t in ts):
        return "more"
    return "stuck"


DEBT_KINDS = ("steering", "pointer-arithmetic", "placeholder-name", "legacy")
REFUSAL_LINE = re.compile(r"line (\d+): ")


def matched_debt(ts):
    """The debt of the matched functions, from the integration branch's source as it stands: {ticket id: [kinds]}.

    Each unit's source is read and scanned once, and a line belongs to the function whose marker precedes it.
    A refusal a matched function trips now is `legacy` debt. A ticket whose marker the source does not hold
    (a match not merged yet) carries none. Paid debt is gone from the source, so it is gone from here.
    """
    mine = [t for t in ts if t["status"] in MATCHED]
    out = {}
    if not mine:
        return out
    with Worktree(CFG["integration_branch"]) as tree:
        shared = shared_types(tree)
        for source in sorted({t["source"] for t in mine}):
            if not (Path(tree) / source).is_file():
                continue
            text = (Path(tree) / source).read_text(encoding="utf-8", errors="replace")
            marks = [(text.count("\n", 0, m.start()) + 1, m.group(1)) for m in MARKER.finditer(text)]

            def owner(n):
                before = [tid for at, tid in marks if at <= n]
                return before[-1] if before else None

            bad, owed = refusals(tree, source, shared)
            found = [(d["line"], d["kind"]) for d in owed]
            found += [(int(m[1]), "legacy") for m in (REFUSAL_LINE.match(v) for v in bad) if m]
            for n, kind in found:
                tid = owner(n)
                if tid and sum(1 for _, k in marks if k == tid) == 1:
                    out.setdefault(tid, set()).add(kind)
    ids = {t["id"] for t in mine}
    return {tid: [k for k in DEBT_KINDS if k in kinds] for tid, kinds in out.items() if tid in ids}


def claim_lines(ts):
    """Print one line per unit with open flag claims, and the FLAG-CLAIM line. Prints nothing when none is open.

    A claim is open while its ticket is `blocked-contract`, under its latest `flag-claim` event. A unit with
    claims and matches under its own flags is a suspect boundary: a unit has one flag set."""
    latest = {}
    for e in records("events.jsonl"):
        if e["event"] == "flag-claim":
            latest[e["ticket"]] = e
    per_unit = {}
    for t in ts:
        e = latest.get(t["id"])
        if t["status"] == "blocked-contract" and e:
            per_unit.setdefault(t["unit"], {}).setdefault(e["alternate"], []).append(t["id"])
    for unit in sorted(per_unit):
        matched = sum(1 for t in ts if t["unit"] == unit and t["status"] in MATCHED)
        parts = [f"{name}: {', '.join(sorted(ids))}" for name, ids in sorted(per_unit[unit].items())]
        print(f"flag-claim: {unit} | " + " | ".join(parts) + f" | matched under own flags: {matched}"
              + (" | SUSPECT-BOUNDARY" if matched else ""))
    if per_unit:
        n = sum(len(ids) for u in per_unit.values() for ids in u.values())
        print(f"FLAG-CLAIM: {n} parked tickets in {len(per_unit)} units match only under another flag set. "
              "Tell the user to run /decomp-setup to decide the units' flags.")


def cmd_report(a):
    ts = all_tickets()
    atts = records("attempts.jsonl")
    matches = records("matches.jsonl")
    inv = read_inventory()
    total_b = sum(t["size"] for t in ts)
    done = [t for t in ts if t["status"] in MATCHED]
    done_b = sum(t["size"] for t in done)
    pct = lambda x, y: f"{100 * x / y:.2f}%" if y else "n/a"
    print(f"bytes:     {done_b} / {total_b} ({pct(done_b, total_b)})")
    print(f"functions: {len(done)} / {len(ts)} ({pct(len(done), len(ts))})")
    for name in ("TINY", "SMALL", "MEDIUM", "LARGE"):
        tt = [t for t in ts if t["tier"] == name]
        dd = [t for t in tt if t["status"] in MATCHED]
        print(f"  {name:<6} {len(dd)} / {len(tt)} functions, {sum(t['size'] for t in dd)} / {sum(t['size'] for t in tt)} B")
    status = {}
    for t in ts:
        status[t["status"]] = status.get(t["status"], 0) + 1
    print("status:    " + ", ".join(f"{k} {v}" for k, v in sorted(status.items())))
    held = [f"{t['id']} {t['claimed_by']}" for t in ts if t["status"] in BUSY and t["claimed_by"]]
    print("claims:    " + (", ".join(held) or "none"))
    excl = {}
    for f in inv["functions"]:
        if f["scope"] != "in":
            excl[f["scope"]] = excl.get(f["scope"], 0) + 1
    print("excluded:  " + (", ".join(f"{k} {v}" for k, v in sorted(excl.items())) or "none"))
    print(f"state:     {project_state(ts)}")
    print(f"milestone: {milestone_line(ts)}")
    twins = twin_line(ts, atts)
    if twins:
        print(twins)
    print(f"gaps:      {len(blocked_at_dispatch(ts))} blocked at dispatch by the gap list")
    claim_lines(ts)
    by_model = {}
    for m in matches:
        c = by_model.setdefault(m["model"], [0, 0])
        c[0] += 1
        c[1] += m["size"]
    print("credit:    " + (", ".join(f"{k} {v[0]} fn {v[1]} B" for k, v in sorted(by_model.items())) or "none"))
    days = {}
    for m in matches:
        d = time.strftime("%Y-%m-%d", time.gmtime(m["unix"]))
        days[d] = days.get(d, 0) + m["size"]
    for d in sorted(days)[-7:]:
        print(f"  {d} UTC +{days[d]} B")
    tried = {r["ticket"] for r in atts}
    if matches:
        print(f"attempts per match: {len([r for r in atts if r['ticket'] in {m['ticket'] for m in matches}]) / len(matches):.2f}")

    # Learning: match rate of attempts before and after the latest pattern, excluding its proof tickets.
    pats = parse_patterns()
    if pats:
        last = max(p["added"] for p in pats)
        proof = {p["proven"] for p in pats}
        pool = [r for r in atts if r["ticket"] not in proof and r["result"] in ("bytes-match", "differ", "build-fail")]
        before = [r for r in pool if r["unix"] < last]
        after = [r for r in pool if r["unix"] >= last]
        rate = lambda rs: pct(sum(r["result"] == "bytes-match" for r in rs), len(rs))
        print(f"learning:  match rate {rate(before)} over {len(before)} attempts before latest pattern, {rate(after)} over {len(after)} after")

    # Early warning: many small attempts, no match at all.
    small = [r for r in atts if r["tier"] in ("TINY", "SMALL")]
    if len(small) >= EARLY_WARNING_ATTEMPTS and not any(r["result"] == "bytes-match" for r in atts):
        first = (" Test the contract's alternates first: " + ", ".join(alternates()) + ".") if alternates() else ""
        print(f"EARLY-WARNING: {len(small)} TINY/SMALL attempts, no match. Suspect the contract's compiler or flags;{first} "
              "stop and tell the user to revisit /decomp-setup.")

    # OPEN.md: latest category of every unsolved ticket, grouped.
    latest = {}
    for r in atts:
        latest[r["ticket"]] = r
    groups = {}
    for t in ts:
        r = latest.get(t["id"])
        if t["status"] not in MATCHED and r and r["result"] != "bytes-match" and r.get("category"):
            groups.setdefault(r["category"], []).append(t["id"])
    lines = ["# Open problems", "", f"Generated by `decomp.py report` at {now()}. Categories with {OPEN_THRESHOLD}+ unsolved tickets.", ""]
    for c, ids in sorted(groups.items(), key=lambda x: -len(x[1])):
        if len(ids) >= OPEN_THRESHOLD:
            lines.append(f"- `{c}`: {len(ids)} tickets ({', '.join(ids[:5])}{', ...' if len(ids) > 5 else ''})")
    (ROOT / "OPEN.md").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(f"open:      {sum(len(v) >= OPEN_THRESHOLD for v in groups.values())} recurring categories (OPEN.md)")

    # DEBT.md: the matched functions that carry debt, by kind, from the integration branch's source.
    owed = matched_debt(ts)
    by_kind = {k: sorted(tid for tid, kinds in owed.items() if k in kinds) for k in DEBT_KINDS}
    print("debt:      " + ", ".join(f"{k} {len(v)}" for k, v in by_kind.items())
          + f" ({len(owed)} matched functions affected)")
    lines = ["# Debt", "", f"Generated by `decomp.py report` at {now()}. Matched functions that carry debt, by kind, "
             f"read from `{CFG['integration_branch']}`'s source: a line removed there is gone from this list.", ""]
    for k, ids in by_kind.items():
        lines += [f"## {k} ({len(ids)})", ""] + ([f"- {i}" for i in ids] or ["None."]) + [""]
    (ROOT / "DEBT.md").write_text("\n".join(lines), encoding="utf-8", newline="\n")

    # PATTERNS.md lint.
    status_of = {t["id"]: t["status"] for t in ts}
    for p in pats:
        if status_of.get(p["proven"]) not in MATCHED:
            print(f"PATTERN-UNPROVEN: line {p['line']}: {p['proven']} is not matched")
    for n in bad_pattern_lines():
        print(f"PATTERN-MALFORMED: line {n}")
    print(f"tried:     {len(tried)} tickets, {len(atts)} attempts")


PATTERN = re.compile(r"^- .+\[proven: (u\d{4,}-[0-9A-Za-z_.]+)\] \[added: (\d+)\]\s*$")


def pattern_lines():
    p = ROOT / "PATTERNS.md"
    return p.read_text(encoding="utf-8").splitlines() if p.exists() else []


def parse_patterns():
    out = []
    for n, line in enumerate(pattern_lines(), 1):
        m = PATTERN.match(line)
        if m:
            out.append({"line": n, "proven": m.group(1), "added": int(m.group(2))})
    return out


def bad_pattern_lines():
    return [n for n, l in enumerate(pattern_lines(), 1) if l.startswith("- ") and not PATTERN.match(l)]


def cmd_sync(a):
    gh = CFG.get("github") or {}
    if not gh.get("enabled"):
        print("github sync disabled in decomp.json")
        return
    gh_path = shutil.which("gh")
    if not gh_path:
        die("gh was not found on PATH; install it to mirror progress to GitHub.", ENV_EXIT)
    if subprocess.run([gh_path, "auth", "status"], capture_output=True).returncode != 0:
        die("gh is not logged in; run `gh auth login`.", ENV_EXIT)
    repo = gh["repo"]
    state_p = ledger("github.json")
    state = json.loads(state_p.read_text()) if state_p.exists() else {"units": {}, "progress": None}
    ts = all_tickets()
    units = {}
    for t in ts:
        units.setdefault(t["unit"], []).append(t)

    def push(key, title, body, close):
        entry = state["units"].get(key) if key != "progress" else state.get("progress")
        h = sha(body.encode())
        if not entry or entry["hash"] != h:
            with temp_folder("gh") as folder:  # the body file is gone once the call that used it returns
                f = Path(folder) / "body.md"
                f.write_text(body, encoding="utf-8")
                if not entry:
                    out = subprocess.run([gh_path, "issue", "create", "--repo", repo, "--title", title, "--body-file", str(f)],
                                         capture_output=True, text=True, check=True).stdout.strip()
                    entry = {"number": int(out.rstrip("/").split("/")[-1]), "hash": h, "closed": False}
                else:
                    subprocess.run([gh_path, "issue", "edit", str(entry["number"]), "--repo", repo, "--body-file", str(f)],
                                   check=True)
                    entry["hash"] = h
        if close and not entry["closed"]:
            subprocess.run([gh_path, "issue", "close", str(entry["number"]), "--repo", repo], check=True)
            entry["closed"] = True
        if key == "progress":
            state["progress"] = entry
        else:
            state["units"][key] = entry
        return entry["number"]

    nums = {}
    for u, tt in sorted(units.items()):
        tt.sort(key=lambda t: address_order(t["address"]))
        body = "\n".join([f"Unit `{u}`: `{tt[0]['source']}`. Generated by `decomp.py sync`; do not edit.", ""] + [
            f"- [{'x' if t['status'] in MATCHED else ' '}] `{t['id']}` {t['size']} B {t['tier']} ({t['status']})" for t in tt])
        nums[u] = push(u, f"decomp unit {u}", body + "\n", all(t["status"] in MATCHED for t in tt))
    total = sum(t["size"] for t in ts)
    done = sum(t["size"] for t in ts if t["status"] in MATCHED)
    lines = [f"Verified byte progress: **{done} / {total} B** ({100 * done / max(total, 1):.2f}%), "
             f"{sum(t['status'] in MATCHED for t in ts)} / {len(ts)} functions. Generated by `decomp.py sync`.", ""]
    for u, tt in sorted(units.items()):
        d = sum(t["status"] in MATCHED for t in tt)
        lines.append(f"- [{'x' if d == len(tt) else ' '}] #{nums[u]} `{u}` {d} / {len(tt)}")
    first = state.get("progress") is None
    n = push("progress", "decomp progress", "\n".join(lines) + "\n", False)
    if first:
        subprocess.run([gh_path, "issue", "pin", str(n), "--repo", repo], check=False)
    state_p.write_text(json.dumps(state, indent=1, sort_keys=True), encoding="utf-8")
    print(f"synced {len(units)} unit issues and progress issue #{n}")


# ---------- template search ----------
#
# The stages, in the order a round runs them:
#   parse_template   template text -> Template (the choice points and the text between them)
#   one_change       Template -> the seeds that open a round: the baseline and the one-change sweep
#   candidates       Template -> the seeds to try after them, in order
#   Memo.entry       one candidate's source -> its result, through the dedupe layers and a Worker's
#                    build and diff adapters, which a Launcher starts
#   run_block        the workers' loop over candidates: keeps the best, ends by Block's rules
#   summary          the round's result -> the capped JSON the writer reads
# A round's template and results stay in this machine's folder, where the detail form reads them.

SUMMARY_TOKENS = 600  # the summary's size cap
TOKEN_CHARS = 4  # how the cap is measured: characters of the summary's JSON per token
WINDOW_LINES = 7  # diff report lines the summary shows for the best candidate
WINDOW_WIDTH = 120  # characters kept of each of those lines
CUT_MARK = " ..."  # ends a window line that was cut, inside the width
# What the summary says when the best candidate's report holds fewer than 2 lines: a header at most.
EMPTY_NAME = "no-instruction-diff"  # the name that starts its sentence, and stands alone once the ticket has read it
EMPTY_REPORT = (f"{EMPTY_NAME}: the diff report holds no instruction diff, so the window shows nothing to plan the next "
                "template on: the fix is a diff adapter whose report holds one line per instruction")
FAILURE_CHARS = 400  # what the summary keeps of a failure log when no candidate was scored
PERM_MACRO = re.compile(r"\bPERM_[A-Z_]+\b")
CHOICE_CODE = re.compile(r"([A-Za-z_]+)(\d+)")
MAX_CHOICES = 12  # choice points in one template
MAX_LINESWAP_LINES = 5  # lines in one PERM_LINESWAP
MAX_INT_VALUES = 64  # values in one PERM_INT range
KINDS = ("decl-order", "stmt-order", "loop-form", "temp-type", "signedness", "width", "operator",
         "expression-shape", "branch-order", "inlining", "other")  # the levers of decomp-match's MISMATCH.md
HEAD = re.compile(r"@([A-Za-z_]+)(?:[ \t]+(\S+))?")  # a choice point's first argument: @label kind
LIKELIHOOD = re.compile(r"%(\d+(?:\.\d*)?|\.\d+)(?:\s+|$)")  # an alternative's leading %0.7
STEER_TAG = re.compile(r"/\*\s*steer:(.*?)\*/\s*", re.S)  # leads a steering alternative: /* steer: <reason> */
# A choice point: its label, its alternatives' source text, its kind, one likelihood per alternative
# (None: all alike), and per alternative the reason it steers the compiler (None: the alternative is
# natural; an empty tuple: all natural). A Reference is a later PERM_VAR(label): the same pick again.
# A Paired is a later PERM_VAR(label, a, b, ...): its own alternative at the index the choice point
# picked. A choice point with a steering paired alternative counts that pick as steering, so its steers
# hold the reason of the first steering place at each index, and own keeps the reasons of its own
# alternatives (None: steers are its own), which is what its lines in a candidate are tagged with.
Choice = collections.namedtuple("Choice", "label alternatives kind likelihoods steers own", defaults=("other", None, (), None))
Reference = collections.namedtuple("Reference", "label")
Paired = collections.namedtuple("Paired", "label alternatives steers")
Score = collections.namedtuple("Score", "result differ_bytes log first_differ", defaults=(None,))  # first_differ: optional


def steer(choice, pick):
    """The reason one alternative of a choice point steers the compiler, or None when it is natural."""
    return choice.steers[pick] if choice.steers else None


def picked(self, pick):
    """The source one alternative of a choice point, or of a paired use, stands for."""
    steers = getattr(self, "own", None)
    steers = self.steers if steers is None else steers
    why = steers[pick] if steers else None
    text = self.alternatives[pick]
    if why is None:
        return text
    note = f" /* fakematch: {why} */"
    return "\n".join(line + note if line.strip() else line for line in text.split("\n"))


Choice.picked = Paired.picked = picked


def choice_label(n):
    """The label of the n-th choice point: A to Z, then AA, AB, and on."""
    return (choice_label(n // 26 - 1) if n >= 26 else "") + chr(ord("A") + n % 26)


def split_alternatives(code, text, start, end):
    """The alternatives between start and end: text split at the commas that sit inside no bracket in code."""
    out, depth, at = [], 0, start
    for i in range(start, end):
        depth += {"(": 1, "[": 1, "{": 1, ")": -1, "]": -1, "}": -1}.get(code[i], 0)
        if code[i] == "," and depth == 0:
            out.append(text[at:i].strip())
            at = i + 1
    return out + [text[at:end].strip()]


class Template:
    """A unit's source with choice points: parts holds the text between them and each Choice, in order.

    A candidate is one alternative per choice point. It is named three ways: a vector (one index per
    choice point), a seed (the vector as one mixed-radix integer, the first choice point lowest), and a
    choice code (`A1 B0`). Seed 0 is the baseline: every first alternative.
    """

    def __init__(self, parts):
        self.parts = parts
        self.choices = [p for p in parts if isinstance(p, Choice)]

    def space(self):
        n = 1
        for c in self.choices:
            n *= len(c.alternatives)
        return n

    def vector(self, seed):
        out = []
        for c in self.choices:
            seed, pick = divmod(seed, len(c.alternatives))
            out.append(pick)
        return out

    def seed(self, vector):
        seed = 0
        for c, pick in reversed(list(zip(self.choices, vector))):
            seed = seed * len(c.alternatives) + pick
        return seed

    def code(self, vector):
        return " ".join(f"{c.label}{pick}" for c, pick in zip(self.choices, vector))

    def from_code(self, code):
        """The vector a choice code names. A choice point the code leaves out keeps its first alternative."""
        picks = {}
        for word in code.split():
            m = CHOICE_CODE.fullmatch(word)
            choice = m and next((c for c in self.choices if c.label == m.group(1)), None)
            if not choice or int(m.group(2)) >= len(choice.alternatives):
                die(f"'{word}' names no alternative of this template; a choice code looks like "
                    f"'{self.code([0] * len(self.choices))}'")
            picks[choice.label] = int(m.group(2))
        return [picks.get(c.label, 0) for c in self.choices]

    def steering(self, vector):
        """The choice points whose pick steers the compiler, as (index into choices, reason) pairs."""
        return [(i, steer(c, pick)) for i, (c, pick) in enumerate(zip(self.choices, vector))
                if steer(c, pick) is not None]

    def render(self, vector):
        """The candidate as plain source: each choice point replaced by its picked alternative.

        A steering alternative's tag becomes a `fakematch: <why>` comment on each of its lines.
        """
        return render_parts(self.parts, vector)


def render_parts(parts, vector):
    """Template.render, apart: each choice point replaced by its picked alternative, each reference by that pick again.

    A paired use is replaced by its own alternative at the index its choice point picked.
    """
    picks, at, said, out = iter(vector), {}, {}, []
    for p in parts:
        if isinstance(p, Choice):
            at[p.label] = next(picks)
            said[p.label] = p.picked(at[p.label])
            out.append(said[p.label])
        elif isinstance(p, Paired):
            out.append(p.picked(at[p.label]))
        else:
            out.append(said[p.label] if isinstance(p, Reference) else p)
    return "".join(out)


def read_head(where, args, default_kind):
    """A macro's arguments split into (label or None, kind, the rest). A first argument @label kind names the choice point."""
    if not args or not args[0].startswith("@"):
        return None, default_kind, args
    m = HEAD.fullmatch(args[0])
    if not m:
        die(f"template {where}: a choice point's name looks like '@label kind' (label: letters and underscores)")
    kind = m.group(2) or default_kind
    if kind not in KINDS:
        die(f"template {where}: '{kind}' is not a kind of choice; the kinds are {', '.join(KINDS)}")
    return m.group(1), kind, args[1:]


def read_alternatives(where, alternatives):
    """Each alternative's text without its leading likelihood and steering tag, which come in either order.

    Returns (texts, likelihoods or None when none was given, per alternative its steering reason or None).
    """
    texts, weights, steers = [], [], []
    for alt in alternatives:
        weight = why = None
        while True:
            tag = STEER_TAG.match(alt) if why is None else None
            if tag:
                why = " ".join(tag.group(1).split())
                if not why:
                    die(f"template {where}: a steering tag needs a reason: /* steer: <why> */")
                alt = alt[tag.end():].strip()
            elif weight is None and alt.startswith("%"):
                m = LIKELIHOOD.match(alt)
                if not m or float(m.group(1)) <= 0:
                    die(f"template {where}: a likelihood is a positive number after %, such as '%0.7 alternative'")
                weight, alt = float(m.group(1)), alt[m.end():]
            else:
                break
        texts.append(alt)
        weights.append(1.0 if weight is None else weight)
        steers.append(why)
    return texts, weights if any(w != 1.0 for w in weights) else None, tuple(steers)


def line_orders(where, body):
    """The alternatives of a PERM_LINESWAP: its non-blank lines in every order, the written order first."""
    nl = "\r\n" if "\r\n" in body else "\n"
    lines = [x.strip() for x in body.split(nl) if x.strip()]
    if len(lines) > MAX_LINESWAP_LINES:
        die(f"template {where}: PERM_LINESWAP has {len(lines)} lines; the limit is {MAX_LINESWAP_LINES}")
    if len(lines) < 2:
        die(f"template {where}: PERM_LINESWAP needs two or more lines, one per line of source")
    lead, trail = body[:len(body) - len(body.lstrip())], body[len(body.rstrip()):]
    last = body.rstrip().split(nl)[-1]
    indent = last[:len(last) - len(last.lstrip())]
    return [lead + (nl + indent).join(order) + trail for order in itertools.permutations(lines)]


def parse_template(text):
    """Read a template's choice points. Comments and literals cannot hold one. Stops on a malformed template.

    The macros, each with an optional first argument '@label kind' naming its choice point, and each
    alternative taking a leading '%0.7' likelihood:
      PERM_GENERAL(a, b, ...)   one of the alternatives
      PERM_VAR(@name, a, b ...) as PERM_GENERAL; a later PERM_VAR(name) repeats the pick
      PERM_VAR(name, a, b ...)  a paired use, no choice point: its own alternative at the index the
                                earlier PERM_VAR(@name, ...) picked; steering tags only
      PERM_ONCE(a, b, ...)      nothing, or one of the alternatives
      PERM_INT(lo, hi)          one integer from lo to hi
      PERM_LINESWAP(lines)      the lines in every order (at most MAX_LINESWAP_LINES)
      PERM_IGNORE(text)         the text itself: no choice, only a marked stretch to leave alone
    """
    code, _ = lexed(text)
    parts, choices, variables, at = [], [], {}, 0  # variables: each PERM_VAR name's index in parts

    def where(i):
        return f"line {text.count(chr(10), 0, i) + 1}"

    for m in PERM_MACRO.finditer(code):
        if m.start() < at:
            die(f"template {where(m.start())}: a choice point inside another is not supported")
        here, macro = where(m.start()), m.group()
        if macro not in ("PERM_GENERAL", "PERM_VAR", "PERM_ONCE", "PERM_INT", "PERM_LINESWAP", "PERM_IGNORE"):
            die(f"template {here}: {macro} is not supported; the macros are PERM_GENERAL, PERM_VAR, PERM_ONCE, "
                "PERM_INT, PERM_LINESWAP, PERM_IGNORE")
        inner = parenthesised(code, text, m.end())
        if not inner:
            die(f"template {here}: {macro} has no closing parenthesis")
        end = inner[1]
        body_at = end - 1 - len(inner[0])
        parts.append(text[at:m.start()])
        at = end
        if macro == "PERM_IGNORE":
            parts.append(inner[0])
            continue
        if macro == "PERM_LINESWAP":
            first = inner[0].lstrip().startswith("@")
            head, _, body = inner[0].partition("\n") if first else ("", "", inner[0])
            label, kind, _ = read_head(here, [head.strip()] if first else [], "stmt-order")
            alternatives, weights, steers = line_orders(here, body), None, ()
        else:
            args = split_alternatives(code, text, body_at, end - 1)
            name = (args[0].split() or [""])[0] if macro == "PERM_VAR" else ""
            if re.fullmatch(r"[A-Za-z_]+", name) and (name == args[0] or name in variables):
                if name not in variables:
                    die(f"template {here}: PERM_VAR({name}{', ...' * (len(args) > 1)}) comes before the "
                        f"PERM_VAR(@{name}, ...) that defines it")
                if len(args) == 1 and name == args[0]:
                    parts.append(Reference(name))
                    continue
                parts.append(read_paired(here, name, args, parts[variables[name]]))
                continue
            label, kind, args = read_head(here, args, "other")
            if macro == "PERM_VAR" and label is not None and not args:
                die(f"template {here}: PERM_VAR(@{label}) holds no alternatives; write PERM_VAR({label}) to repeat the "
                    f"pick of the PERM_VAR(@{label}, ...) that defines it, or PERM_VAR({label}, a, b, ...) to pair with it")
            if macro == "PERM_VAR" and label is None:
                die(f"template {here}: PERM_VAR(@name, a, b, ...) defines a variable; PERM_VAR(name) repeats its pick, "
                    "and PERM_VAR(name, a, b, ...) pairs with it")
            if macro == "PERM_INT":
                try:
                    lo, hi = (int(x) for x in args)
                except ValueError:
                    die(f"template {here}: PERM_INT(lo, hi) takes two integers")
                if not lo <= hi or hi - lo + 1 > MAX_INT_VALUES:
                    die(f"template {here}: PERM_INT needs lo <= hi and at most {MAX_INT_VALUES} values")
                args = [str(i) for i in range(lo, hi + 1)]
            alternatives, weights, steers = read_alternatives(here, args)
            if macro == "PERM_ONCE":
                alternatives, weights, steers = [""] + alternatives, weights and [1.0] + weights, (None,) + steers
            if len(alternatives) < 2:
                die(f"template {here}: a choice point needs two or more alternatives")
        label = label or choice_label(len(choices))
        if any(c.label == label for c in choices):
            die(f"template {here}: the label '{label}' is used twice; labels are what choice codes name")
        choice = Choice(label, alternatives, kind, weights, steers)
        choices.append(choice)
        parts.append(choice)
        if macro == "PERM_VAR":
            variables[label] = len(parts) - 1
    if len(choices) > MAX_CHOICES:
        die(f"template has {len(choices)} choice points; the limit is {MAX_CHOICES}")
    for i in variables.values():  # a pick is steering when any paired alternative at its index is
        paired = [p.steers for p in parts if isinstance(p, Paired) and p.label == parts[i].label]
        own = parts[i].steers or (None,) * len(parts[i].alternatives)
        steers = tuple(next((w for w in at_index if w is not None), None) for at_index in zip(own, *paired))
        if steers != own:
            parts[i] = parts[i]._replace(steers=steers, own=own)
    return Template(parts + [text[at:]])


def read_paired(where, name, args, definition):
    """The paired use PERM_VAR(name, a, b, ...) of the variable definition defines. Stops on one it cannot read."""
    if args[0] != name:
        die(f"template {where}: PERM_VAR({name}, a, b, ...) is a paired use of PERM_VAR(@{name}, ...) and takes "
            "no kind: the choice point's kind is its definition's")
    for alt in args[1:]:
        bare = STEER_TAG.sub("", alt, count=1) if STEER_TAG.match(alt) else alt
        if alt.startswith("@") or bare.startswith("%"):
            die(f"template {where}: PERM_VAR({name}, a, b, ...) is a paired use of PERM_VAR(@{name}, ...) and takes "
                f"no {'label' if alt.startswith('@') else 'likelihood'}: it is no choice point, and follows its definition's pick")
    alternatives, _, steers = read_alternatives(where, args[1:])
    if len(alternatives) != len(definition.alternatives):
        die(f"template {where}: PERM_VAR({name}, ...) holds {len(alternatives)} alternatives and the "
            f"PERM_VAR(@{name}, ...) it pairs with holds {len(definition.alternatives)}; a paired use needs as many")
    return Paired(name, alternatives, steers)


def candidates(template, boost=None):
    """The seeds a round tries after its opening one-change sweep, in order: the whole space, most likely first.

    A candidate's likelihood is the product of its alternatives' likelihoods. With no likelihoods,
    no steering alternative and no history the order is the seeds', baseline first. boost maps a kind
    to the times it fixed the ticket's category (see history): it raises the likelihood of that
    kind's alternatives.
    """
    boosted = any(boost.get(c.kind) for c in template.choices) if boost else False
    if not boosted and all(c.likelihoods is None and not any(c.steers) for c in template.choices):
        return range(template.space())
    return most_likely_first(template, boost)


def likelihoods(template, boost=None):
    """Each choice point's likelihood per alternative: the writer's (1.0 where none was given), raised by history.

    A change from the baseline (alternative 0) is what a kind fixed, so boost raises every other alternative.
    """
    weights = [c.likelihoods or [1.0] * len(c.alternatives) for c in template.choices]
    for i, c in enumerate(template.choices):
        if boost and boost.get(c.kind):
            weights[i] = weights[i][:1] + [w * (1 + boost[c.kind]) for w in weights[i][1:]]
    return weights


def most_likely_first(template, boost=None):
    """Every seed, the likeliest candidate first, produced lazily so a large space costs nothing until it is read.

    Each choice point's alternatives are ranked by likelihood (a natural one before a steering one,
    then written order, breaking ties). A heap holds the frontier of rank vectors: raising one rank
    never raises the likelihood, and each vector is reached by one route, raising ranks left to right.
    At equal likelihood the candidate with fewer steering alternatives goes first.
    """
    weights = likelihoods(template, boost)
    ranked = [sorted(range(len(w)), key=lambda i, w=w, c=c: (-w[i], steer(c, i) is not None, i))
              for w, c in zip(weights, template.choices)]
    cost = [[-math.log(w[i]) for i in order] for w, order in zip(weights, ranked)]

    def entry(ranks, last):
        vector = [order[r] for order, r in zip(ranked, ranks)]
        return (sum(k[r] for k, r in zip(cost, ranks)), len(template.steering(vector)), template.seed(vector), ranks, last)

    heap = [entry((0,) * len(ranked), 0)]
    while heap:
        _, _, seed, ranks, last = heapq.heappop(heap)
        yield seed
        for j in range(last, len(ranks)):
            if ranks[j] + 1 < len(ranked[j]):
                heapq.heappush(heap, entry(ranks[:j] + (ranks[j] + 1,) + ranks[j + 1:], j))


def one_change(template, boost=None):
    """The seeds that open a round: the baseline, then each candidate with one choice point changed.

    The one-change candidates go most likely first. Where likelihoods tie or none was given, a natural
    alternative goes before a steering one, then template order decides.
    """
    changed = []
    for (i, c), weights in zip(enumerate(template.choices), likelihoods(template, boost)):
        for pick in range(1, len(c.alternatives)):
            vector = [0] * len(template.choices)
            vector[i] = pick
            changed.append((-weights[pick] / weights[0], steer(c, pick) is not None, len(changed), template.seed(vector)))
    return [0] + [seed for *_, seed in sorted(changed)]


def freezes(template, results):
    """The choice points frozen as inert among results so far, as (label, objects the freeze held against, objects found).

    A choice point is frozen when its alternatives all gave the baseline's object, and stays so
    until a candidate that varies it alone gives another result than the candidate it was made
    from (a retry: see Block.meet). Its freeze held against an object when a candidate that gave
    the object, the choice point at its first alternative, was tried with every other alternative
    of the choice point and gave that object each time. The baseline's object is one of them.
    """
    by_seed = {r["seed"]: r for r in results}
    base = by_seed.get(0, {}).get("object")
    if not base:
        return []
    vectors = {seed: template.vector(seed) for seed in by_seed}
    found = {r["object"] for r in results if r.get("object")}
    out = []
    for i, c in enumerate(template.choices):
        picks = range(1, len(c.alternatives))

        def tries(vector):
            return [by_seed.get(template.seed(vector[:i] + [pick] + vector[i + 1:])) for pick in picks]

        if any(r is None or r.get("object") != base for r in tries(vectors[0])):
            continue
        held = set()
        for seed, vector in vectors.items():
            if vector[i]:
                continue
            obj, tried = by_seed[seed].get("object"), tries(vector)
            if any(r is not None and r.get("object") != obj for r in tried):
                break  # unfrozen
            if obj and None not in tried:
                held.add(obj)
        else:
            out.append((c.label, len(held), len(found)))
    return out


def inert_choices(template, results):
    """The labels of the choice points frozen as inert, among results so far (see freezes)."""
    return [label for label, _, _ in freezes(template, results)]


# ---------- template search: the priors, and which candidates a block tries when it cannot try them all ----------

EXPLORE_FRAC = 0.2  # of the sampled picks, the share made against the likelihoods, at least
EXPLORE_DRAWS = 8  # random candidates an exploratory pick chooses among: the one holding the most untried pairs
THOMPSON_DRAWS = 4  # draws a likelihood pick makes before it takes the likeliest untried candidate instead
PRIOR_WEIGHT = 4.0  # the scored candidates a prior likelihood weighs as much as
STEER_RANK = 0.9  # a steering alternative's likelihood in the sampler, against a natural one's of 1
PAIRWISE_BELOW = 100  # a budget of fewer compiles than this opens with a pairwise covering sample,
PAIRWISE_PAIRS = 4000  # unless the alternatives make more pairs than this: no such budget covers them
SIMILAR_N = 3  # the closest matched functions a prior looks at
SIMILAR_BONUS = 1.0  # an alternative written as a function of closeness c is written has its likelihood times 1 + this x c
PAIR_ROWS = 3  # interacting pairs the summary names
C_WORDS = frozenset("auto break case char const continue default do double else enum extern float for goto if int "
                    "long register return short signed sizeof static struct switch typedef union unsigned void "
                    "volatile while".split())
SHAPE_TOKEN = re.compile(r"[A-Za-z_]\w*|\d[\w.]*|\S")
MARKER = re.compile(r"(?://|/\*)[ \t]*@decomp ([\w.-]+)")


def shape(text):
    """Source as its shape, one token per word: keywords and punctuation kept, any other name as I, any number as N."""
    return " ".join(w if w in C_WORDS or not (w[0].isalnum() or w[0] == "_") else "N" if w[0].isdigit() else "I"
                    for w in SHAPE_TOKEN.findall(lexed(text)[0]))


def closest_solved(t, n=SIMILAR_N, with_source=False):
    """The matched functions closest to the ticket, as (closeness, ticket, the function's source, whether it is
    a twin) tuples: the twins first, then closest first.

    Closeness is over the bytes with the address operands masked, from the twin index, where the project has
    a reference adapter, and over the bytes as they are otherwise.

    This is the one answer `similar` prints and the bonus of `search` reads. A function's source is
    its unit's text from its marker to the next marker, read only with_source: the bonus leaves out
    one whose source cannot be read, `similar` does not need it. A function whose ticket or expected
    bytes cannot be read is left out, as is every one when the ticket's own expected bytes are missing. The candidates
    are the tickets the matches ledger names, so no other ticket file is read: a project's open
    tickets can outnumber its matched ones by thousands.
    """
    try:
        solved = list(dict.fromkeys(m["ticket"] for m in records("matches.jsonl")))
    except (OSError, ValueError, KeyError, TypeError):
        return []
    solved = [tid for tid in solved if isinstance(tid, str) and tid != t["id"] and ticket_path(tid).is_file()]
    if not solved:
        return []
    try:
        raw = (ROOT / t["expected"]).read_bytes()
    except OSError:
        return []
    index = twin_index() if CFG.get("reference") else {}
    own = index.get(t["id"])
    mine = grams(bytes.fromhex(own["masked_bytes"]) if own else raw)
    scored = []
    for tid in solved:
        try:
            o = read_ticket(tid)[0]
        except (OSError, ValueError, KeyError):
            continue
        if o["status"] not in MATCHED:  # a match that has since regressed is no model
            continue
        try:
            theirs = (ROOT / o["expected"]).read_bytes()
            text = (ROOT / o["source"]).read_text(encoding="utf-8", errors="replace") if with_source else ""
        except OSError:
            continue
        body = ""
        if with_source:
            marks = list(MARKER.finditer(text))
            at = next((k for k, m in enumerate(marks) if m.group(1) == o["id"]), None)
            if at is None:
                continue
            body = text[marks[at].end():marks[at + 1].start() if at + 1 < len(marks) else len(text)]
        other = index.get(tid)
        if CFG.get("reference"):
            twin = bool(own and other) and twin_key(own) == twin_key(other)
        else:
            twin = o["size"] == t["size"] and theirs == raw
        g = grams(bytes.fromhex(other["masked_bytes"]) if own and other else theirs)
        if mine and g:
            scored.append((len(mine & g) / len(mine | g), o, body, twin))
    return sorted(scored, key=lambda x: (not x[3], -x[0], x[1]["id"]))[:n]


def with_similar(template, near):
    """The template with each likelihood raised where the alternative is written as the closest solved functions are.

    near is closest_solved's, with its sources. An alternative gets the bonus when its shape, two tokens or more, stands
    in such a function, by that function's closeness. A choice point whose alternatives all get the
    same bonus is left alone: the functions say nothing about it.
    """
    near = [(s, f" {shape(text)} ") for s, _, text, _ in near if s > 0]
    parts = []
    for p in template.parts:
        if near and isinstance(p, Choice):
            shapes = [shape(a) for a in p.alternatives]
            bonus = [max((s for s, text in near if x.count(" ") and f" {x} " in text), default=0.0) for x in shapes]
            if len(set(bonus)) > 1:
                weights = p.likelihoods or [1.0] * len(shapes)
                p = p._replace(likelihoods=[w * (1 + SIMILAR_BONUS * b) for w, b in zip(weights, bonus)])
        parts.append(p)
    return Template(parts)


def unfrozen_first(template, frozen, boost=None):
    """Every seed that keeps the choice points labelled in frozen at their first alternative, likeliest first, lazily."""
    narrow = Template([p._replace(alternatives=p.alternatives[:1], likelihoods=None, steers=())
                       if isinstance(p, Choice) and p.label in frozen else p for p in template.parts])
    return (template.seed(narrow.vector(seed)) for seed in most_likely_first(narrow, boost))


class Sampler:
    """Picks the candidates of a space too large to try whole: best-first from the priors, learning as results come.

    Each alternative of a free (not frozen) choice point holds a Beta belief that it helps. Its prior
    mean is its likelihood's share of its choice point's (history and closeness to solved functions
    are already in the likelihoods; a steering alternative's counts STEER_RANK, so at equal
    likelihood the natural one ranks above it), weighing PRIOR_WEIGHT results. A scored candidate
    moves the belief of every alternative it holds by how far its differing bytes fall below the
    baseline's (toward helps) or rise above (toward hurts); a candidate that does not build counts
    as the worst.

    The first pick is the likeliest untried candidate. After it a pick is Thompson sampling: one draw
    from each belief, the highest draw of each choice point taken. At least EXPLORE_FRAC of the picks
    are exploratory instead: uniform at random, never the candidate of every top-ranked alternative,
    and of EXPLORE_DRAWS the one holding the most pairs of alternatives no tried candidate held,
    so a pair that only helps together is reached even when the priors point away from it.
    Every pick is a candidate not tried before, built only from the template's alternatives.
    """

    def __init__(self, template, frozen, tried, boost, rng):
        self.template, self.rng = template, rng
        self.free = [i for i, c in enumerate(template.choices) if c.label not in frozen]
        self.sizes = [len(c.alternatives) for c in template.choices]
        self.prior = []
        for c, weights in zip(template.choices, likelihoods(template, boost)):
            weights = [w * (STEER_RANK if steer(c, a) is not None else 1.0) for a, w in enumerate(weights)]
            self.prior.append([w / sum(weights) for w in weights])
        self.helped = [[0.0] * n for n in self.sizes]
        self.hurt = [[0.0] * n for n in self.sizes]
        self.tried, self.covered = set(), set()  # seeds handed out; the pairs of alternatives they hold
        self.left = math.prod(self.sizes[i] for i in self.free)  # candidates of the free space not tried
        self.likely = unfrozen_first(template, frozen, boost)
        self.read, self.base = 0, None  # results learnt from; the differing bytes they are judged against
        self.picks = self.explored = 0
        for seed in tried:
            self.mark(seed)

    def pairs(self, vector):
        return [(i, vector[i], j, vector[j]) for i, j in itertools.combinations(self.free, 2)]

    def in_space(self, vector):
        return not any(pick for i, pick in enumerate(vector) if i not in self.free)

    def mark(self, seed):
        """Count a seed as tried."""
        vector = self.template.vector(seed)
        if seed not in self.tried and self.in_space(vector):
            self.tried.add(seed)
            self.left -= 1
            self.covered.update(self.pairs(vector))

    def learn(self, results):
        """Move the beliefs by the results not read before. The first call needs the baseline's result among them."""
        scored = [r["differ_bytes"] for r in results if r["differ_bytes"] is not None and r["differ_bytes"] >= 0]
        if self.base is None and scored:
            first = next((r["differ_bytes"] for r in results if r["seed"] == 0), None)
            self.base = first if first is not None and first >= 0 else scored[0]
        for r in results[self.read:]:
            vector, d = self.template.vector(r["seed"]), r["differ_bytes"]
            if self.base is None or not self.in_space(vector):
                continue
            gain = -1.0 if d is None or d < 0 else (self.base - d) / max(self.base, d, 1)
            for i in self.free:
                (self.helped if gain > 0 else self.hurt)[i][vector[i]] += abs(gain)
        self.read = len(results)

    def belief(self, i, a):
        """The Beta parameters of one alternative's belief."""
        p = self.prior[i][a]
        return PRIOR_WEIGHT * p + self.helped[i][a], PRIOR_WEIGHT * (1 - p) + self.hurt[i][a]

    def top(self):
        """Each choice point's top-ranked alternative by its belief's mean: together, the current best-ranked candidate."""
        def mean(i, a):
            helps, hurts = self.belief(i, a)
            return helps / (helps + hurts)
        return [max(range(n), key=lambda a, i=i: (mean(i, a), -a)) if i in self.free else 0
                for i, n in enumerate(self.sizes)]

    def explore(self):
        """An untried candidate outside the best-ranked one, chosen for the untried pairs it holds. None when no draw gave one."""
        top, best, most = self.top(), None, -1
        for _ in range(EXPLORE_DRAWS):
            vector = [self.rng.randrange(n) if i in self.free else 0 for i, n in enumerate(self.sizes)]
            seed = self.template.seed(vector)
            new = sum(1 for pair in self.pairs(vector) if pair not in self.covered)
            if seed not in self.tried and vector != top and new > most:
                best, most = seed, new
        return best

    def thompson(self):
        """An untried candidate from one draw per belief. None when every draw gave a tried one."""
        for _ in range(THOMPSON_DRAWS):
            vector = [0] * len(self.sizes)
            for i in self.free:
                draws = [self.rng.betavariate(*self.belief(i, a)) for a in range(self.sizes[i])]
                vector[i] = max(range(len(draws)), key=lambda a: (draws[a], -a))
            seed = self.template.seed(vector)
            if seed not in self.tried:
                return seed
        return None

    def pick(self):
        """The next seed to try, or None when the free space is spent."""
        if self.left <= 0:
            return None
        seed = self.explore() if self.picks and self.explored < EXPLORE_FRAC * (self.picks + 1) else None
        explored = seed is not None
        if seed is None and self.picks:
            seed = self.thompson()
        if seed is None:
            seed = next(s for s in self.likely if s not in self.tried)
        self.picks += 1
        self.explored += explored
        self.mark(seed)
        return seed


def pairwise_cover(sampler):
    """Seeds that between them hold every pair of alternatives of two free choice points, likeliest first.

    A pair a tried candidate held needs no seed. Each seed starts from a pair still to cover and
    gives every other choice point the alternative that covers the most further pairs (the likelier
    one among equals). Returns None when the alternatives make more than PAIRWISE_PAIRS pairs.
    """
    free, sizes, prior = sampler.free, sampler.sizes, sampler.prior
    if sum(sizes[i] * sizes[j] for i, j in itertools.combinations(free, 2)) > PAIRWISE_PAIRS:
        return None
    need = {(i, a, j, b) for i, j in itertools.combinations(free, 2)
            for a in range(sizes[i]) for b in range(sizes[j])} - sampler.covered
    rows = []
    while need:
        i, a, j, b = min(need)
        held = {i: a, j: b}
        for k in free:
            if k not in held:
                def covers(c, k=k):
                    return sum(1 for m, at in held.items() if ((m, at, k, c) if m < k else (k, c, m, at)) in need)
                held[k] = max(range(sizes[k]), key=lambda c, k=k: (covers(c), prior[k][c], -c))
        vector = [held.get(k, 0) for k in range(len(sizes))]
        need.difference_update(sampler.pairs(vector))
        rows.append((-sum(math.log(prior[k][vector[k]]) for k in free), sampler.template.seed(vector)))
    return [seed for _, seed in sorted(rows)]


def block_budget(block):
    """The compiles the block is expected to fit, from start to end. None when nothing tells.

    `budget` in the block constants sets it. Otherwise it is the compile rate so far over the time
    the deadline leaves; a block that has built nothing (every result came from the cache) has no rate.
    """
    s, built, t = block.settings, block.counts["compiled"], block.elapsed()
    if s["budget"]:
        return int(s["budget"])
    if not built or t <= 0:
        return None
    rate = built / t
    return int(rate * (s["deadline_s"] or max(s["floor_s"], min(s["floor_compiles"] / rate, block.ceiling))))


def space_fits(block, inert):
    """Whether the block can try every candidate not handed out yet, the inert choice points frozen."""
    budget = block_budget(block)
    t = block.template
    frozen = {i for i, c in enumerate(t.choices) if c.label in inert}
    left = math.prod(len(c.alternatives) for i, c in enumerate(t.choices) if i not in frozen)
    left -= sum(1 for seed in block.given if not any(pick for i, pick in enumerate(t.vector(seed)) if i in frozen))
    return budget is None or left <= budget - block.counts["compiled"]


def sampled(block, inert):
    """The seeds after the sweep when the space does not fit the budget, chosen one at a time as results come.

    First a pairwise covering sample, when the budget is under PAIRWISE_BELOW compiles; then the
    Sampler's picks, each made from every result in so far. The random generator is seeded from
    the block constants, so one worker tries the same candidates in the same order on every run.
    Take each seed with the block's lock held. The counts gain `budget`, `pairwise`, `sampled`, and `explored`.
    A block with parents (a later block) shares its picks between the Sampler, mutation and crossover (Arms).
    A block makes it again when a choice point is unfrozen: the counts then go on from where they stood.
    """
    rng = random.Random(int(block.settings["seed"]))
    sampler = Sampler(block.template, set(inert), block.given, block.boost, rng)
    arms = Arms(sampler, block.parents, rng)
    budget = block_budget(block)
    before = {k: block.counts.get(k) or 0 for k in ("pairwise", "sampled", "explored")}
    block.counts.update(budget=budget, **before)
    for seed in (pairwise_cover(sampler) or []) if budget < PAIRWISE_BELOW else []:
        sampler.mark(seed)
        block.counts["pairwise"] += 1
        yield seed
    while True:
        sampler.learn(block.results)
        arms.learn(block.results)
        seed = arms.pick()
        if seed is None:
            return
        block.counts.update(sampled=before["sampled"] + sampler.picks, explored=before["explored"] + sampler.explored)
        if arms.active:
            block.counts.update(arm_picks=dict(arms.picked))
        yield seed


def interacting_pairs(template, results):
    """The pairs of alternatives whose joint effect differs most from the sum of their single effects, as summary lines.

    For alternatives a and b of two choice points, over the scored candidates: the mean differing
    bytes of those holding both, less those holding only a, less those holding only b, plus those
    holding neither. With only the baseline, the two one-change candidates and their pair scored,
    that is the pair's change against the baseline less the two single changes. Negative: the two
    help more together than apart. A pair needs a scored candidate of each of the four kinds.
    """
    scored = [(template.vector(r["seed"]), r["differ_bytes"]) for r in results
              if r["differ_bytes"] is not None and r["differ_bytes"] >= 0]
    one, both = collections.defaultdict(lambda: [0, 0]), collections.defaultdict(lambda: [0, 0])
    for vector, d in scored:
        changed = [(i, a) for i, a in enumerate(vector) if a]
        for x in changed:
            one[x][0] += d
            one[x][1] += 1
        for pair in itertools.combinations(changed, 2):
            both[pair][0] += d
            both[pair][1] += 1
    total, found = sum(d for _, d in scored), []
    for (x, y), (ab, n_ab) in both.items():
        a_only, n_a = one[x][0] - ab, one[x][1] - n_ab
        b_only, n_b = one[y][0] - ab, one[y][1] - n_ab
        neither, n_0 = total - one[x][0] - one[y][0] + ab, len(scored) - one[x][1] - one[y][1] + n_ab
        if n_a and n_b and n_0:
            joint = round(ab / n_ab - a_only / n_a - b_only / n_b + neither / n_0)
            if joint:
                found.append((-abs(joint), x, y, joint))
    labels = [c.label for c in template.choices]
    return [f"{labels[x[0]]}{x[1]}+{labels[y[0]]}{y[1]}: {joint:+d} bytes" for _, x, y, joint in sorted(found)[:PAIR_ROWS]]


def beside(tree, source, text):
    """The tree's files a source at this path reaches through includes looked up beside the including file.

    They are what a copy of the source elsewhere needs next to it. A header found only on the
    compiler's include path is not listed: the build still finds it from the tree.
    """
    found, todo, seen = [], [(source, text)], {source.casefold()}
    while todo:
        rel, body = todo.pop()
        for name in sorted(includes(body)):
            spelled = name.replace("\\", "/")
            if spelled.startswith("/") or re.match(r"[A-Za-z]:", spelled):
                continue
            parts = os.path.normpath(os.path.join(os.path.dirname(rel), spelled)).replace("\\", "/").split("/")
            hit = None if parts[0] == ".." else in_tree(tree, parts)
            hit = hit and hit.relative_to(tree).as_posix()
            if hit and hit.casefold() not in seen:
                seen.add(hit.casefold())
                found.append(hit)
                todo.append((hit, (Path(tree) / hit).read_text(encoding="utf-8", errors="replace")))
    return found


def source_text(data):
    """Source bytes as text that source_bytes turns back into the same bytes, whatever their encoding."""
    return data.decode("utf-8", errors="surrogateescape")


def source_bytes(text):
    return text.encode("utf-8", errors="surrogateescape")


class Worker:
    """One build slot: a scratch copy of the unit's folder layout, its file names fixed and overwritten per candidate.

    The candidate sits at the unit's own path under the scratch folder, with every header the template
    includes beside itself, so those includes still resolve. Adapters run in tree, as for `check`.
    """

    def __init__(self, folder, environment, t, compiler, tree, template_text):
        """environment is the block's Launcher."""
        self.environment, self.t, self.compiler, self.tree = environment, t, compiler, tree
        self.source = Path(folder) / "unit" / t["source"]
        self.objdir = Path(folder) / "obj"
        self.report = Path(folder) / "diff.txt"
        self.objdir.mkdir(parents=True)
        self.shared = shared_types(tree)
        for rel in beside(tree, t["source"], template_text):
            dest = Path(folder) / "unit" / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(Path(tree) / rel, dest)
        self.source.parent.mkdir(parents=True, exist_ok=True)

    def refuse(self, text):
        """The guardrail Score for a source that must not be built, or None."""
        marks = marker_count(text, self.t["id"])
        if marks != 1:
            return Score("guardrail", None, f"expected one '@decomp {self.t['id']}' marker comment, found {marks}")
        bad = scan(text, shared=self.shared)[0]
        if bad:
            return Score("guardrail", None, "\n".join(bad))
        return None

    def build(self, text):
        """Build one candidate's source. Returns (obj, failure log or ''). A build that passes is timed."""
        wait = self.environment.settings["lock_retry_s"]
        began = time.perf_counter()
        if getattr(self.environment, "single", False):  # the single-function build, kept by its calibration probe
            text = single_function(text, self.t["id"]) or text
        retrying(lambda: self.source.write_bytes(source_bytes(text)), wait)
        retrying(lambda: self.report.unlink(missing_ok=True), wait)
        self.environment.add("write", time.perf_counter() - began)
        with compile_slot(self):  # the wait for a slot is neither write time nor compile time
            start = time.perf_counter()
            obj, failure = build_unit(*self.args(), self.objdir, str(self.report))
            took = time.perf_counter() - start
            self.environment.add("compile", took)
            if not failure:
                self.environment.sample(took)
        return obj, failure

    def diff(self, obj, fields=None):
        """Diff a built object. The diff report of this candidate is left in self.report."""
        start = time.perf_counter()
        try:
            return Score(*diff_unit_first(*self.args(), obj, str(self.report), fields))
        finally:
            self.environment.add("compare", time.perf_counter() - start)

    def args(self):
        return (self.environment, self.t, self.compiler, self.tree, str(self.source))

    def score(self, text):
        """Build and diff one candidate's source. The diff report of this candidate is left in self.report."""
        refused = self.refuse(text)
        if refused:
            return refused
        obj, failure = self.build(text)
        if failure:
            return Score("build-fail", None, failure)
        return self.diff(obj)


def rank(score):
    """A score's sort key, lower being closer to the original. None when the candidate gave no score."""
    if score.result not in ("bytes-match", "differ") or score.differ_bytes is None or score.differ_bytes < 0:
        return None
    if score.first_differ is None:
        return (score.differ_bytes,)
    return (score.differ_bytes, -score.first_differ)  # equal bytes: the later first difference is closer


LEAD_OFFSET = re.compile(r"^[\s!-/:-@\[-`{-~]*(0[xX])?([0-9A-Fa-f]+)(?![0-9A-Za-z_])")  # only white space and punctuation before it


def line_offset(line):
    """A report line's own offset as (digits, written with 0x), or None: the first whole number, with only white space
    and punctuation before it. A line led by a word, such as a header, has none. A letters-only token needs a colon after it."""
    m = LEAD_OFFSET.match(line)
    if not m or not (m.group(1) or re.search(r"[0-9]", m.group(2)) or line[m.end():m.end() + 1] == ":"):
        return None
    return m.group(2), bool(m.group(1))


def offset_line(lines, offset):
    """Index of the report line holding the instruction that contains the byte at offset, or None.

    That is the line whose own offset is the greatest one not above offset (the first of several equal ones).
    An offset written with 0x is hex. One without it is hex when any line's own offset holds a hex letter, else decimal."""
    own = [line_offset(line) for line in lines]
    hexed = any(o and re.search(r"[A-Fa-f]", o[0]) for o in own)
    best, at = None, None
    for i, o in enumerate(own):
        if o is None:
            continue
        value = int(o[0], 16 if o[1] or hexed else 10)
        if value <= offset and (best is None or value > best):
            best, at = value, i
    return at


def window(report, first_differ=None):
    """The lines of a diff report the summary shows, each cut to a fixed width.

    A line longer than WINDOW_WIDTH is cut inside the width and ends in CUT_MARK, so a cut never passes for the whole line.
    With first_differ, the window is centred on the line of the instruction that contains that byte (see offset_line),
    with WINDOW_LINES // 2 lines of context each side. Without it, or when no line's offset is at or below it, it is the
    report's first lines.
    """
    try:
        with open(report, encoding="utf-8", errors="replace") as f:
            lines = [line.rstrip("\n") for line in f]
        lines = [line if len(line) <= WINDOW_WIDTH else line[:WINDOW_WIDTH - len(CUT_MARK)] + CUT_MARK for line in lines]
    except OSError:
        return []
    at = None if first_differ is None else offset_line(lines, first_differ)
    start = 0 if at is None else max(0, at - WINDOW_LINES // 2)
    return lines[start:start + WINDOW_LINES]


SEARCH_DEFAULTS = {  # a block's constants; "search" in this machine's local.json overrides any of them
    "workers": 0,  # worker threads; 0 is the physical cores divided by the active writers
    "deadline_s": 0,  # a fixed block deadline; 0 leaves it to the floor and the ceiling
    "floor_s": 10.0,  # a block runs at least this long,
    "floor_compiles": 200,  # and on until it has built this many candidates,
    "ceiling_s": 60.0,  # or until the ceiling: the last round's model latency, never above this
    "plateau_compiles": 200,  # a plateau: this many scored candidates with no new best score and no new object,
    "plateau_frac": 0.25,  # and no fewer than this share of the block's scored candidates
    "buildfail_frac": 0.5,  # the block aborts when more than this share of its first 2 x workers builds fail
    "repeat_window": 100,  # the block is exhausted when, of its last this many candidates,
    "repeat_frac": 0.9,  # more than this share only repeated a source it had already tried
    "hang_factor": 10.0,  # an adapter run is killed after this many times the median compile time,
    "hang_floor_s": 5.0,  # though never sooner than this,
    "hang_start_s": 120.0,  # and after this long while fewer than 2 x workers compiles are timed
    "lock_retry_s": 2.0,  # how long an overwrite retries on a file another process still holds
    "probe_gain": 0.05,  # a calibration probe keeps a build mode only when it is faster by this share
    "probe_runs": 2,  # builds a calibration probe times of each mode; the fastest counts
    "probe_min_chars": 2000,  # the single-function probe is skipped when it would cut less body text (an unmeasured estimate)
    "probe_cost_frac": 0.5,  # the batching and resolved-compiler probes together cost at most this share of the block's ceiling; 0 is off
    "budget": 0,  # the compiles a block fits, and its end once it built them; 0 works it out from the deadline
    "seed": 0,  # seeds the random picks of a space too large to try whole
    "cores": 0,  # the physical cores to plan for; 0 asks the platform
    "slots": 0,  # compile slots in the machine-wide pool; 0 is the cores, or `workers` when that is set higher
    "slot_heartbeat_s": 2.0,  # how often a running search renews its heartbeat in the pool,
    "slot_stale_s": 30.0,  # and how old a heartbeat makes its search's slots free for the taking
    "background": 1,  # 1 searches on in the background after a block that ends on a plateau or at the floor; 0 never does
    "tune_s": 2.0,  # the tuning tick: how often a block adjusts its worker count; 0 keeps the count it started with
    "tune_gain": 0.05,  # a rise this large in compiles per second, against the tick before, adds a worker,
    "tune_loss": 0.1,  # a fall this large takes one back,
    "tune_spread": 2.0,  # as does a p95 compile time above this many times the tick's median
    "reference_s": 30.0,  # how often a block recompiles its reference candidate, the baseline; 0 is never
}


# ---------- template search: the compile-slot pool ----------


def search_settings():
    """The block constants for this machine: the defaults with local.json's "search" entries over them."""
    path = local_dir() / "local.json"
    local = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    given = local.get("search", {})
    bad = [k for k, v in given.items() if k not in SEARCH_DEFAULTS or isinstance(v, bool)
           or not isinstance(v, (int, float)) or v < 0] if isinstance(given, dict) else ["search"]
    if bad:
        die(f'{path}: "search" holds {sorted(bad)}; it takes a number, zero or more, for any of {sorted(SEARCH_DEFAULTS)}')
    return dict(SEARCH_DEFAULTS, **given)


def retrying(overwrite, seconds):
    """Run a file overwrite, again for a short while when a lingering handle or a scanner still holds the file."""
    end, pause = time.perf_counter() + seconds, 0.005
    while True:
        try:
            return overwrite()
        except PermissionError:
            if time.perf_counter() >= end:
                raise
            time.sleep(pause)
            pause = min(pause * 2, 0.1)


# What makes a command need the host's shell: the characters the shell itself reads.
SHELL_ONLY = re.compile(r"[%&|<>^\n]" if os.name == "nt" else r"[$`&|;<>()*?\[\]{}~#!\n]")
_KERNEL32 = None


def kernel32():
    """Windows' Job Object calls, with their handle types declared (a handle is pointer-sized)."""
    global _KERNEL32
    if _KERNEL32 is None:
        import ctypes
        k, handle = ctypes.WinDLL("kernel32"), ctypes.c_void_p
        k.CreateJobObjectW.restype, k.CreateJobObjectW.argtypes = handle, [ctypes.c_void_p, ctypes.c_wchar_p]
        k.AssignProcessToJobObject.argtypes = [handle, handle]
        k.TerminateJobObject.argtypes = [handle, ctypes.c_uint]
        k.CloseHandle.argtypes = [handle]
        _KERNEL32 = k
    return _KERNEL32


def tree_handle(proc):
    """What kill_tree needs to end a started process with its descendants.

    On Windows it is a new Job Object holding the process (None when it cannot be made). Elsewhere
    the process leads its own process group (see Launcher.start), and nothing more is needed.
    """
    if os.name != "nt":
        return None
    try:
        k = kernel32()
        job = k.CreateJobObjectW(None, None)
        if job and not k.AssignProcessToJobObject(job, int(proc._handle)):
            k.CloseHandle(job)
            job = None
        return job
    except (OSError, AttributeError):
        return None


def kill_tree(proc, job):
    """Kill a process and every descendant. Killing only proc would leave a compiler running, holding the worker's files."""
    if os.name != "nt":
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)
    elif job:
        kernel32().TerminateJobObject(job, 1)
    else:
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
    with contextlib.suppress(OSError):
        proc.kill()


def physical_core_call():
    """The physical core count as the platform reports it. Raises, or counts nothing, where the platform cannot say."""
    if os.name == "nt":
        import ctypes
        k, size = ctypes.WinDLL("kernel32"), ctypes.c_ulong(0)
        k.GetLogicalProcessorInformationEx(0, None, ctypes.byref(size))  # 0 is RelationProcessorCore: one record per core
        buf = ctypes.create_string_buffer(size.value)
        if not k.GetLogicalProcessorInformationEx(0, buf, ctypes.byref(size)):
            raise OSError("GetLogicalProcessorInformationEx failed")
        raw, at, count = buf.raw[:size.value], 0, 0
        while at < len(raw):
            step = int.from_bytes(raw[at + 4:at + 8], "little")  # a record starts with its relationship, then its size
            if step <= 0:
                raise OSError("GetLogicalProcessorInformationEx returned a record of no size")
            at, count = at + step, count + 1
        return count
    if sys.platform == "darwin":
        import ctypes
        n, size = ctypes.c_int(0), ctypes.c_size_t(ctypes.sizeof(ctypes.c_int))
        if ctypes.CDLL(None).sysctlbyname(b"hw.physicalcpu", ctypes.byref(n), ctypes.byref(size), None, 0):
            raise OSError("sysctlbyname hw.physicalcpu failed")
        return n.value
    usable, seen = os.sched_getaffinity(0), set()  # Linux has no such call: the kernel lists each core's threads
    for cpu in usable:
        seen.add(Path(f"/sys/devices/system/cpu/cpu{cpu}/topology/thread_siblings_list").read_text().strip())
    return len(seen)


def cores():
    """This machine's physical cores, or its logical ones when the platform's call fails."""
    try:
        count = physical_core_call()
    except Exception:
        count = 0
    return count if isinstance(count, int) and count > 0 else os.cpu_count() or 1


BACKGROUND = "bg-"  # leads a background search's name in the pool
SLOT_HOLDER = re.compile(r"(?:bg-)?\d+-[0-9a-f]+")  # a search's name in the pool: its process id and a random part


class SlotPool:
    """The compile slots every search on this machine shares, so concurrent writers do not oversubscribe the CPU.

    The pool is a folder under the machine-only .decomp/: `<n>.slot` is slot n, held by the search named
    inside it, and `<name>.writer` is a running search's heartbeat, touched every few seconds. A build
    runs only while its worker holds a slot, taken by creating the file and given back by removing it.
    A slot whose holder's heartbeat is missing or stale is reclaimed, so a search that died frees its
    slots within the stale time. No search holds more than its share (the slots divided by the active
    writers, rounded up) at once, so a search that takes a slot back the moment it frees one cannot
    starve another.
    """

    def __init__(self, settings):
        self.dir = local_dir() / "slots"  # beside local.json, whose settings size the pool
        self.cores = int(settings["cores"]) or cores()
        self.size = int(settings["slots"]) or max(self.cores, int(settings["workers"]))
        self.stale_s, self.beat_s, self.retry_s = settings["slot_stale_s"], settings["slot_heartbeat_s"], settings["lock_retry_s"]
        self.id = f"{os.getpid()}-{os.urandom(4).hex()}"
        self.beat = self.dir / f"{self.id}.writer"
        self.lock = threading.Condition()
        self.closed = threading.Event()
        self.held, self.busy, self.reclaimed = set(), 0, 0  # slots held; workers holding or waiting for one
        self.writers = self.writers_at_start = 1
        self.beaten = False  # whether the first heartbeat has counted the writers again
        self.on_recount = None  # called when that count is higher than the starting one: the tuner's cut
        self.left = None  # the line for a heartbeat this search could not remove as it left (see close)

    def open(self):
        """Join the pool: start the heartbeat and count the active writers, this one included."""
        self.dir.mkdir(parents=True, exist_ok=True)
        self.beat.write_text(self.id, encoding="utf-8")
        self.writers = self.writers_at_start = self.count_writers()
        atexit.register(self.close)  # a search that stops on an error still leaves the pool
        threading.Thread(target=self.heartbeat, daemon=True).start()
        return self

    def close(self):
        """Leave the pool: give back every slot and remove the heartbeat. Safe to call twice.

        A heartbeat that cannot be removed stays fresh for the stale time, and reads as a running
        foreground block. That is not fatal: the failure is kept in `left`, and the background
        search this call then starts copies it into its log.
        """
        if self.closed.is_set():
            return
        self.closed.set()
        with self.lock:
            for i in sorted(self.held):
                with contextlib.suppress(OSError):
                    self.drop(i)
            self.held.clear()
            try:
                self.beat.unlink()
            except FileNotFoundError:  # cleared as stale by another search: it is gone all the same
                pass
            except OSError as err:
                self.left = f"could not remove the heartbeat {self.beat.name}: {type(err).__name__}: {err}"

    def stale(self, path):
        """Whether a file was last written longer ago than the stale time, or is gone. By the wall clock: it spans processes."""
        try:
            return time.time() - path.stat().st_mtime > self.stale_s
        except OSError:
            return True

    def count_writers(self):
        """The searches whose heartbeat is fresh, this one included. A stale heartbeat is cleared away.

        Another search in the background is not counted: it yields its slots (see BackgroundPool).
        """
        return 1 + len(self.foreground())

    def foreground(self):
        """The names of the other foreground searches whose heartbeat is fresh. A stale heartbeat is cleared away."""
        names = []
        for beat in self.dir.glob("*.writer"):
            if beat == self.beat:
                continue
            if not self.stale(beat):
                if not beat.name.startswith(BACKGROUND):
                    names.append(beat.name[:-len(".writer")])
            else:
                with contextlib.suppress(OSError):
                    beat.unlink()
        return sorted(names)

    def heartbeat(self):
        while not self.closed.wait(self.beat_s):
            with self.lock:
                if self.closed.is_set():
                    return
                with contextlib.suppress(OSError):
                    try:
                        os.utime(self.beat)
                    except FileNotFoundError:  # cleared as stale while this process stood still
                        self.beat.write_text(self.id, encoding="utf-8")
            writers = self.count_writers()
            with self.lock:
                self.writers = writers
                self.lock.notify_all()
            if not self.beaten:
                self.beaten = True
                self.recounted(writers)

    def recounted(self, writers):
        """At the first heartbeat: a higher writer count than the search started with becomes its starting count.

        Two searches that joined in the same second each saw the other's heartbeat or not. A lower count
        changes nothing. The tuner, once it exists, cuts its worker count to match (see Tuner.recount).
        """
        if writers > self.writers_at_start:
            self.writers_at_start = writers
            if self.on_recount:
                self.on_recount()

    def start_workers(self):
        """The worker count a search starts with: the cores divided by the active writers."""
        return max(1, self.cores // self.writers_at_start)

    def share(self):
        """The slots this search may hold at once. Call with the lock held."""
        return max(1, -(-self.size // self.writers))

    def path(self, i):
        return self.dir / f"{i}.slot"

    def take(self, i):
        try:
            fd = os.open(self.path(i), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except OSError:  # held, or on Windows still being removed
            return False
        try:
            os.write(fd, self.id.encode())
        finally:
            os.close(fd)
        return True

    def acquire(self, prefer=0):
        """Wait for a free slot and take it, trying slot `prefer` first. Returns the slot's number."""
        with self.lock:
            while self.busy >= self.share():
                self.lock.wait(0.1)
            self.busy += 1
        pause, reap_at = 0.002, 0.0
        try:
            while True:
                for k in range(self.size):
                    i = (prefer + k) % self.size
                    if self.take(i):
                        with self.lock:
                            self.held.add(i)
                        return i
                if time.perf_counter() >= reap_at:
                    reap_at = time.perf_counter() + min(1.0, self.stale_s / 4)
                    if self.reap():
                        continue
                time.sleep(pause)
                pause = min(pause * 2, 0.05)
        except BaseException:
            with self.lock:
                self.busy -= 1
                self.lock.notify_all()
            raise

    def drop(self, i):
        """Remove slot i's file while it still names this search. Reclaimed from a search that stood still, it is another's."""
        slot = self.path(i)

        def remove():
            try:
                if slot.read_text(encoding="utf-8") == self.id:
                    slot.unlink()
            except FileNotFoundError:
                pass
        retrying(remove, self.retry_s)

    def release(self, i):
        try:
            self.drop(i)
            gone = True
        except OSError:  # another process still holds the file: close() tries again, and the stale time frees it at the latest
            gone = False
        with self.lock:
            self.busy -= 1
            if gone:
                self.held.discard(i)
            self.lock.notify_all()

    def abandoned(self, i):
        """Whether slot i is held by a search that stopped beating."""
        slot = self.path(i)
        try:
            holder = slot.read_text(encoding="utf-8")
        except (OSError, ValueError):
            return False  # free, or being written
        if holder == self.id:
            return False
        if SLOT_HOLDER.fullmatch(holder):
            return self.stale(self.dir / f"{holder}.writer")
        return slot.exists() and self.stale(slot)  # half written, or not a search's: judged by its own age

    def reap(self):
        """Free the slots of searches that stopped beating. Returns how many.

        One search reclaims at a time, under a lock file, and looks again once it holds the lock:
        without that, two waiting searches could each remove the slot the other had just taken.
        """
        found = [i for i in range(self.size) if self.abandoned(i)]
        if not found:
            return 0
        lock = self.dir / "reclaim.lock"
        try:
            os.close(os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        except OSError:
            if self.stale(lock):  # its taker died while reclaiming
                with contextlib.suppress(OSError):
                    lock.unlink()
            return 0
        freed = 0
        try:
            for i in found:
                if self.abandoned(i):
                    with contextlib.suppress(OSError):
                        self.path(i).unlink()
                        freed += 1
        finally:
            with contextlib.suppress(OSError):
                retrying(lock.unlink, self.retry_s)
        with self.lock:
            self.reclaimed += freed
        return freed


# ---------- template search: the compiler launcher ----------


class NoBuild(Exception):
    """Raised by a pool that refuses a build: the search's time is over or it was stopped (see BackgroundPool.look).
    The block's worker that meets it ends its loop; the block's end was set by whoever refused."""


@contextlib.contextmanager
def compile_slot(worker):
    """Hold one of the machine's compile slots for the length of a worker's build. A launcher with no pool builds freely."""
    pool = getattr(worker.environment, "pool", None)
    if pool is None:
        yield
        return
    worker.slot = pool.acquire(getattr(worker, "slot", 0))
    try:
        yield
    finally:
        pool.release(worker.slot)


class Launcher:
    """How a search block runs its adapters, standing where `check` passes doctor's Environment.

    It starts a command without the host's shell and falls back to the shell when the command
    needs one. It kills a run that hangs, as a whole process tree. It keeps the compile times that
    set the hang limit. Its counters are read after the block.
    """

    def __init__(self, environment, settings, workers):
        self.vars, self.settings, self.workers = environment.vars, settings, workers
        self.lock = threading.Lock()
        self.times, self.programs = [], {}
        self.killed = self.shell = 0
        self.samples, self.stage = [], dict.fromkeys(("write", "compile", "compare"), 0.0)  # the performance log's

    def sample(self, seconds):
        """Note the time one passing compile took."""
        with self.lock:
            self.times.append(seconds)
            self.samples.append(seconds)

    def add(self, stage, seconds):
        """Add to the time a stage of the block has taken (write, compile, compare), across its workers."""
        with self.lock:
            self.stage[stage] += seconds

    def restart_timing(self):
        """Begin the performance log's counts anew; the hang limit keeps its compile times."""
        with self.lock:
            self.samples, self.stage = [], dict.fromkeys(self.stage, 0.0)

    def limit(self):
        """Seconds a run may take before it counts as hung."""
        s = self.settings
        with self.lock:
            if len(self.times) < 2 * self.workers:
                return s["hang_start_s"]
            return max(s["hang_floor_s"], s["hang_factor"] * statistics.median(self.times[-512:]))

    def direct(self, command, cwd):
        """How to start a filled command with no shell: (Popen args, program file), or None when it needs the shell.

        It needs the shell for a character the shell reads (`%VAR%`, `&&`, a redirection), and for a
        program that is no executable file: a `.cmd` or `.bat` tool, or a shell builtin.
        """
        if SHELL_ONLY.search(command):
            return None
        try:
            words = shlex.split(command, posix=os.name != "nt")
        except ValueError:
            return None
        program = words[0].strip('"') if words else ""
        if not program or "=" in program:
            return None
        with self.lock:
            if program not in self.programs:
                named = os.path.join(cwd, program) if os.path.dirname(program) else program
                found = shutil.which(named, path=self.vars.get("PATH"))
                if found and os.name == "nt" and not found.lower().endswith((".exe", ".com")):
                    found = None
                self.programs[program] = found
            found = self.programs[program]
        if not found:
            return None
        # Windows hands the command line over as written: the program splits it as it would under cmd.exe.
        return (command, found) if os.name == "nt" else (words, None)

    def start(self, args, cwd, executable=None, shell=False):
        return subprocess.Popen(args, executable=executable, shell=shell, cwd=cwd, env=self.vars,
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, errors="replace", start_new_session=os.name != "nt")

    def run(self, command, cwd, scale=1):
        """Run one filled adapter command to its end or the hang limit. Returns it as subprocess.run would.

        scale is how many candidates the one run builds: a batch gets that many times the limit.
        """
        proc, direct = None, self.direct(command, cwd)
        if direct:
            with contextlib.suppress(OSError):
                proc = self.start(direct[0], cwd, executable=direct[1])
        if proc is None:
            proc = self.start(command, cwd, shell=True)
            with self.lock:
                self.shell += 1
        job, limit = tree_handle(proc), self.limit() * scale
        try:
            out, err = proc.communicate(timeout=limit)
            return subprocess.CompletedProcess(command, proc.returncode, out, err)
        except subprocess.TimeoutExpired:
            kill_tree(proc, job)
            try:
                out, err = proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:  # a survivor still holds the pipes: leave them
                out, err = "", ""
            with self.lock:
                self.killed += 1
            return subprocess.CompletedProcess(command, -9, out or "", f"{err or ''}\nkilled: still running after {limit:.1f} s")
        finally:
            if job:
                kernel32().CloseHandle(job)


def uses_wine():
    """True on a host that runs the toolchain under Wine: not Windows, and toolchain.json names wine as a prerequisite here."""
    return sys.platform != "win32" and any(h["name"] == "wine" for h in toolchain()["prerequisites"])


@contextlib.contextmanager
def persistent_wineserver(launcher):
    """Keep one wineserver running for a block, so each compile skips Wine's startup. Does nothing off Wine.

    The block starts it before the first compile and ends it after the last. A wineserver that cannot be
    found or started leaves the block as it was: Wine starts its own per compile.
    """
    proc = None
    found = shutil.which("wineserver", path=launcher.vars.get("PATH")) if uses_wine() else None
    if found:
        with contextlib.suppress(OSError):
            proc = subprocess.Popen([found, "-f", "-p"], env=launcher.vars, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    try:
        yield proc
    finally:
        if proc:
            with contextlib.suppress(OSError):
                os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                kill_tree(proc, None)
                proc.wait()


# ---------- template search: the block scheduler ----------


class Block:
    """One block's running state, shared by its workers under one lock: what was tried, and when to end.

    A block ends on, first that holds: a natural match; `abort-buildfail`, when most of its first builds
    fail; `exhausted`, when no candidate is left or nearly all of the last ones were repeats; `plateau`,
    when scored candidates stopped bringing a new best score or a new object; and `deadline`.
    A block whose deadline comes with no more candidates left than it runs workers builds them
    first, and so ends `exhausted` (see last_pass).

    The baseline goes first, then every one-choice-changed candidate, then the rest of the space, each
    group most likely first. The rest waits for the sweep's last result: a choice point whose
    alternatives all gave the baseline's object is inert, and is frozen at its first alternative.
    The freeze is a guess made at the baseline, tried again against each new object (see meet): a
    block is `exhausted` only when no such retry is owed. It does not wait once the round has no
    object identity (see Memo.blind), as nothing can then be frozen. A match that needs steering does not end the block: it is kept while the rest is tried
    for a natural one (see run_block). boost is the history's (see candidates).
    """

    def __init__(self, template, settings, workers, ceiling, boost=None, parents=None):
        self.template, self.settings, self.workers, self.ceiling = template, settings, workers, ceiling
        self.boost = boost
        self.parents = parents or []  # an earlier block's best candidates (see Arms); none in a template's first block
        self.lock = threading.Condition()
        self.sweep = collections.deque(one_change(template, boost))  # the opening seeds, not yet handed out
        self.swept = set(self.sweep)
        self.pending = set(self.sweep)  # the opening seeds with no result yet
        self.seeds = None  # the seeds after the sweep, made when its results are in
        self.given = set(self.sweep)  # every seed handed out, the sweep's from the start
        self.flying = set()  # the seeds handed out with no result yet
        self.frozen = None  # the indexes of the choice points frozen as inert, once the sweep's results are in
        self.objects = set()  # the distinct objects met since the freeze, the baseline's among them
        self.owed = collections.deque()  # the retries not handed out yet (see meet)
        self.retry = {}  # a retry's seed to (the frozen choice point it varies, the object it was made from)
        self.cut = False  # whether the last pass left a retry or an unfrozen choice point's candidates untried
        self.by_seed = {}  # seed to its result, for every candidate tried
        self.steered, self.natural = [], None  # seeds that match only through steering; the natural match
        self.start = time.perf_counter()  # monotonic and fine-grained: the wall clock steps about 15 ms on Windows
        self.end = self.best = self.error = None
        self.results, self.failure = [], ""
        self.counts = {"space": template.space(), "compiled": 0, "build_fail": 0, "guardrail": 0}
        self.early = []  # the first 2 x workers builds: whether each failed
        self.recent = collections.deque(maxlen=max(1, int(settings["repeat_window"])))  # per candidate: was it a repeat
        self.scored = self.since_gain = 0
        self.stage, self.expanded, self.best_at = {"expand": 0.0, "score": 0.0}, 0, None  # the performance log's
        self.waited, self.handed, self.unserved = 0.0, None, []  # see asked: the waits for a candidate
        self.running = lambda: self.workers  # how many workers run now: run_block asks its Tuner
        self.last = False  # whether the deadline came with one pass of the workers left (see last_pass)
        self.blind = lambda: False  # whether nothing can be frozen as inert: run_block sets the Memo's (see Memo.blind)

    def elapsed(self):
        return time.perf_counter() - self.start

    def due(self):
        """Whether the deadline has come: past the floor (its seconds and its compiles both), or at the ceiling."""
        s, t = self.settings, self.elapsed()
        if s["budget"] and self.counts["compiled"] >= s["budget"]:
            return True
        if s["deadline_s"]:
            return t >= s["deadline_s"]
        return t >= s["floor_s"] and (self.counts["compiled"] >= s["floor_compiles"] or t >= self.ceiling)

    def asked(self, since, got):
        """Note one worker's wait for a candidate, from since until now. got says whether it was handed one."""
        now = time.perf_counter()
        with self.lock:
            if got:
                self.waited, self.handed = self.waited + now - since, now
            else:
                self.unserved.append((since, now))

    def late(self):
        """Whether a batch a worker holds seeds for is not to be built: the block has ended, or its deadline has come
        and no last pass is under way. A deadline that has come ends the block here, as take does."""
        with self.lock:
            if self.end:
                return True
            if not self.last and self.due() and not self.last_pass():
                self.end = "deadline"
                return True
        return False

    def starved_s(self):
        """The seconds the workers waited for a candidate, up to the moment the last one was handed out. A wait
        that ended with no candidate counts up to that moment only: after it, there was nothing to wait for."""
        with self.lock:
            if self.handed is None:
                return 0.0
            return self.waited + sum(max(0.0, min(end, self.handed) - since) for since, end in self.unserved)

    def take(self):
        """The next seed for a worker, or None when the block has ended."""
        with self.lock:
            while True:
                if self.end:
                    return None
                if not self.last and self.due() and not self.last_pass():
                    self.end = "deadline"
                    return None
                if self.sweep:
                    return self.hand(self.sweep.popleft())
                if self.held():
                    self.lock.wait(0.05)  # the sweep's last builds are still out: what is inert is not known yet
                    continue
                if self.seeds is None:
                    self.seeds = self.rest()
                seed = self.following()
                if seed is not None:
                    return seed
                if not (self.frozen and self.flying) or self.last:
                    break
                self.lock.wait(0.05)  # a candidate still out may bring a new object, and with it a retry
            self.end = "deadline" if self.owed or self.cut else "exhausted"  # the last pass left some untried
            return None

    def hand(self, seed):
        """Note a seed as handed out. Call with the lock held."""
        self.given.add(seed)
        self.flying.add(seed)
        return seed

    def following(self):
        """The next seed after the sweep: an owed retry before the next of the rest. None when there is none now.
        The last pass hands out only what it counted. Call with the lock held, the rest made."""
        if self.owed and not self.last:
            return self.hand(self.owed.popleft())
        seed = next(self.seeds, None)
        return seed if seed is None else self.hand(seed)

    def held(self):
        """Whether the rest waits for the sweep's results. It does not once no choice point can be frozen. Call with the lock held."""
        return bool(self.pending) and not self.blind()

    def last_pass(self):
        """Whether no more candidates are left than workers run now. Call with the lock held, at the deadline.

        When so, the block goes on past its deadline until they are built: plateau and repeats end it
        no more, a match and a run of failed builds still do, and a hung compile is still killed.
        Before the sweep's results are in, what is left is counted as if no choice point were inert.
        Owed retries count among the candidates left. A retry that comes to be owed during the last
        pass is not built, nor are the candidates of a choice point unfrozen in it: the block then
        ends `deadline` (see take).
        """
        n = self.running()
        if self.sweep or self.held():
            self.last = len(self.sweep) + self.counts["space"] - len(self.swept) <= n
            return self.last
        if self.seeds is None:
            self.seeds = self.rest()
        counts = dict(self.counts)  # a sampled space counts its picks: these are not tried if the block ends here
        left = list(itertools.islice(self.owed, n + 1))
        left += itertools.islice(self.seeds, n + 1 - len(left))
        self.last = len(left) <= n
        if self.last:
            self.owed.clear()
            self.seeds = iter(left)
        else:
            self.counts = counts
        return self.last

    def take_batch(self, n):
        """Up to n seeds for a worker that builds them in one compiler call; none when the block has ended.

        The first is taken as take does. More are added only while they can be had without waiting: a
        worker that waited for the sweep's results while holding sweep seeds of its own would never get them.
        """
        first = self.take()
        if first is None:
            return []
        seeds = [first]
        with self.lock:
            while len(seeds) < n and not self.end:
                if self.sweep:
                    seeds.append(self.hand(self.sweep.popleft()))
                    continue
                seed = None if self.held() or self.seeds is None else self.following()
                if seed is None:
                    break
                seeds.append(seed)
        return seeds

    def rest(self):
        """The seeds after the sweep: the space, most likely first, less every seed handed out and every candidate
        that varies a frozen choice point. Made when the sweep's results are in, which is when the inert choice
        points are frozen, and again when one is unfrozen (see meet). Call with the lock held."""
        t = self.template
        if self.frozen is None:
            inert = inert_choices(t, self.results)
            self.frozen = {i for i, c in enumerate(t.choices) if c.label in inert}
            for r in sorted(self.results, key=lambda r: r["seed"] != 0) if self.frozen else []:  # the baseline's first
                self.meet(r["seed"], r["object"])
        frozen = set(self.frozen)
        inert = [c.label for i, c in enumerate(t.choices) if i in frozen]
        if not space_fits(self, inert):
            return sampled(self, inert)
        return (seed for seed in candidates(t, self.boost)
                if seed not in self.given and not any(pick for i, pick in enumerate(t.vector(seed)) if i in frozen))

    def meet(self, seed, obj):
        """Take in one result for the freeze. Call with the lock held, once the inert choice points are frozen.

        A retry is a candidate that brought a new object, with one frozen choice point set to one
        other alternative. One that gives anything but that object (another object, a failed
        build, a refusal) unfreezes its choice point for the rest of the block: the retries still
        owed for it are dropped, and the rest is made again with the choice point free. The first
        time an object appears, other than the baseline's, one retry is owed per other alternative
        of every choice point then frozen.
        """
        t = self.template
        at = self.retry.get(seed)
        if at and at[0] in self.frozen and obj != at[1]:
            self.frozen.discard(at[0])
            self.owed = collections.deque(s for s in self.owed if self.retry[s][0] != at[0])
            if self.last:
                self.cut = True
            elif self.seeds is not None:
                self.seeds = self.rest()
        if not obj or obj in self.objects:
            return
        self.objects.add(obj)
        if not seed:
            return  # the baseline's object: the sweep tried every frozen choice point against it
        vector = t.vector(seed)
        for i in sorted(self.frozen):
            for pick in range(1, len(t.choices[i].alternatives)):
                s = t.seed(vector[:i] + [pick] + vector[i + 1:])
                if s not in self.given and s not in self.retry:
                    self.retry[s] = (i, obj)
                    self.owed.append(s)

    def mostly_failing(self):
        return bool(self.early) and sum(self.early) > self.settings["buildfail_frac"] * len(self.early)

    def record(self, seed, e, how, new_object):
        """Count one tried candidate and end the block when a rule says so.

        e is its Memo entry; how is `built`, `cached`, `repeat`, or `refused`; new_object says
        whether its object was not seen before in this round.
        """
        s = self.settings
        score = Score(e["r"], e["d"], e.get("log", ""), e.get("f"))
        vector = self.template.vector(seed)
        with self.lock:
            self.results.append({"seed": seed, "code": self.template.code(vector), "result": score.result,
                                 "differ_bytes": score.differ_bytes, "object": e.get("o")})
            self.by_seed[seed] = score.result
            self.pending.discard(seed)
            self.flying.discard(seed)
            self.lock.notify_all()
            self.counts["guardrail"] += score.result == "guardrail"
            self.counts["compiled"] += how == "built"
            self.counts["build_fail"] += score.result == "build-fail"
            if self.frozen is not None:
                self.meet(seed, e.get("o"))
            gain = new_object
            if rank(score) is None:
                self.failure = self.failure or score.log
            elif self.best is None or (rank(score), seed) < (rank(self.best["score"]), self.best["seed"]):
                gain = gain or self.best is None or rank(score) < rank(self.best["score"])
                if gain and (self.best is None or rank(score) < rank(self.best["score"])):
                    self.best_at = self.elapsed()
                self.best = {"seed": seed, "score": score, "window": e.get("w", [])}
            if score.result == "bytes-match" and self.template.steering(vector):
                self.steered.append(seed)  # a match that needs steering: keep looking for a natural one
            elif score.result == "bytes-match":
                if self.natural is None or seed < self.natural["seed"]:
                    self.natural = {"seed": seed, "score": score, "window": e.get("w", [])}
                self.end = "match"  # even over an end another worker has set: the match is in hand
                return
            self.recent.append(how == "repeat")
            if how == "built" and len(self.early) < 2 * self.workers:
                self.early.append(score.result == "build-fail")
                if len(self.early) == 2 * self.workers and self.mostly_failing():
                    self.end = self.end or "abort-buildfail"
            if how in ("built", "cached"):
                self.scored += 1
                self.since_gain = 0 if gain else self.since_gain + 1
            if self.last:
                return  # the last pass is built whole
            if (len(self.recent) == self.recent.maxlen and sum(self.recent) > s["repeat_frac"] * len(self.recent)
                    and not self.owed):
                self.end = self.end or "exhausted"
            if self.since_gain >= max(s["plateau_compiles"], s["plateau_frac"] * self.scored, 1):
                self.end = self.end or "plateau"

    def attempt(self, seed, memo, worker):
        """Score one candidate in the worker's own folder and record it."""
        began = time.perf_counter()
        text = self.template.render(self.template.vector(seed))
        expanded = time.perf_counter()
        try:
            found = memo.entry(text, worker)
        except OSError as err:  # a file of the worker's stayed locked: this candidate is lost, not the block
            found = {"r": "build-fail", "d": None, "log": str(err)}, "built", False
        scoring = time.perf_counter()
        self.record(seed, *found)
        done = time.perf_counter()
        with self.lock:
            self.stage["expand"] += expanded - began
            self.stage["score"] += done - scoring
            self.expanded += 1

    def result(self, seed, memo, worker):
        """A candidate's result, scored now when the block did not try it."""
        if seed not in self.by_seed:
            self.attempt(seed, memo, worker)
        return self.by_seed[seed]

    def work(self, memo, worker, admit=None):
        """One worker's loop: take a seed, score it, record it. admit, when given, is asked before each
        candidate: it holds the worker back while the block runs fewer workers, and is false once the block ended."""
        try:
            while True:
                if admit and not admit():
                    return
                since = time.perf_counter()
                seed = self.take()
                self.asked(since, seed is not None)
                if seed is None:
                    return
                self.attempt(seed, memo, worker)
        except NoBuild:  # the pool refused the build: the candidate stays untried and the block has ended
            return
        except BaseException as err:  # raised again by run_block, on the main thread
            with self.lock:
                self.error, self.end = self.error or err, self.end or "stopped"

    def work_batch(self, memo, worker, admit=None):
        """A BatchWorker's loop: take several seeds, build the unseen ones in one compiler call, score and record each.
        admit is as for work, asked before each batch."""
        try:
            while True:
                if admit and not admit():
                    return
                since = time.perf_counter()
                seeds = self.take_batch(worker.size)
                self.asked(since, bool(seeds))
                if not seeds:
                    return
                texts = dict.fromkeys(self.template.render(self.template.vector(seed)) for seed in seeds)
                worker.late = self.late  # asked once the worker holds its compile slot, before the compiler call
                if not worker.prebuild([x for x in texts if not memo.known(x) and not worker.refuse(x)]):
                    return  # no time for the batch: its candidates are not tried
                for seed in seeds:
                    self.attempt(seed, memo, worker)
        except NoBuild:  # as for work
            return
        except BaseException as err:  # raised again by run_block, on the main thread
            with self.lock:
                self.error, self.end = self.error or err, self.end or "stopped"


class BlockOptions:
    """What run_block needs beside the template and the memo: plain data, built once per round.

    A new option is one field here, one line where a caller sets it and one where run_block reads it.
    workers are the Worker objects, settings the search settings, ceiling the block's time ceiling in
    seconds, boost the history's (see candidates). A dict given as perf is filled with the block's
    timings for the performance log. parents are an earlier block's best candidates, which open
    mutation and crossover (see Arms). A Tuner given as tuner sets how many of the workers run at
    once, from its starting count on; without one they all run. block_type is the kind of Block to
    run, for a background search.
    """

    def __init__(self, workers, settings, ceiling, boost=None, perf=None, parents=None, tuner=None, block_type=None):
        self.workers, self.settings, self.ceiling, self.boost = workers, settings, ceiling, boost
        self.perf, self.parents, self.tuner, self.block_type = perf, parents, tuner, block_type


def run_block(template, memo, options):
    """Try candidates on every worker until the block ends. Returns (end reason, best, counts, results).

    Each worker is a thread that drives one adapter process at a time, in its own folder, and takes
    its next candidate only when it is free, so a later candidate can use every earlier result.
    best is a dict: seed, score, and diff window of the closest candidate (the lowest seed among
    equals), or only the first failure log when no candidate was scored. results holds one record
    per candidate tried, by seed.
    A block that ends with no natural match but with one that needs steering ends as a match: the
    steered match, reduced to the steering it needs.
    options is a BlockOptions.
    """
    workers, settings, ceiling, boost = options.workers, options.settings, options.ceiling, options.boost
    perf, parents, tuner, block_type = options.perf, options.parents, options.tuner, options.block_type
    block = (block_type or Block)(template, settings, tuner.start if tuner else len(workers), ceiling, boost, parents)
    admits = [(lambda i=i: tuner.admit(i),) if tuner else () for i in range(len(workers))]
    threads = [threading.Thread(target=block.work_batch if hasattr(w, "prebuild") else block.work,
                                args=(memo, w, *a), daemon=True) for w, a in zip(workers, admits)]
    if tuner:
        block.running = lambda: tuner.target
        tuner.begin(block)
    block.blind = memo.blind
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    if tuner:
        tuner.finish()
    if block.error:
        raise block.error
    end, best = block.end, block.best or {"failure": block.failure}
    if end == "exhausted" and block.mostly_failing():  # the space ran out before 2 x workers builds were in
        end = "abort-buildfail"
    if block.natural:
        best = block.natural
    elif block.steered:
        seed = reduce_steering(template, block.steered, lambda at: block.result(at, memo, workers[0]), boost)
        end, best = "match", {"seed": seed, "score": Score("bytes-match", 0, ""), "window": []}
    if end == "abort-buildfail" and "score" in best:  # a scored baseline: the summary still gives the first failure log
        best = dict(best, failure=block.failure)
    wall = block.elapsed()
    block.counts.update(workers=block.workers, wall_s=round(wall, 2))
    if perf is not None:
        perf.update(wall=wall, starved=block.starved_s(), expanded=block.expanded, stage=dict(block.stage), best_at=block.best_at)
        if tuner:
            perf.update(tuning=tuner.report())
    return end, best, block.counts, sorted(block.results, key=lambda r: r["seed"])


REF_SLOW = 0.3  # a reference compile this much slower than its base is contention or throttling
TUNE_RETRY_TICKS = 10  # judged ticks before the tuner tries again a worker count it had to give up


def pool_capacity(pool):
    """The slots the pool could give this search now: its share, or what the other searches leave free when that is less."""
    with pool.lock:
        share = pool.share()
    others = 0
    for i in range(pool.size):
        try:
            others += pool.path(i).read_text(encoding="utf-8") != pool.id
        except (OSError, ValueError):
            pass  # free, or being written
    return min(share, pool.size - others)


# ---------- template search: tuning and the performance log ----------


def reference_compile(worker, text):
    """Seconds one build of the reference source takes in worker's folder, the wait for a slot left out. None when it fails.

    It holds a compile slot like any build, and stays out of the block's compile times.
    """
    wait = worker.environment.settings["lock_retry_s"]
    try:
        retrying(lambda: worker.source.write_bytes(source_bytes(text)), wait)
    except OSError:
        return None
    try:
        with compile_slot(worker):
            start = time.perf_counter()
            _, failure = build_unit(*worker.args(), worker.objdir, str(worker.report))
            return None if failure else time.perf_counter() - start
    except NoBuild:
        return None


class Tuner:
    """Sets how many of a block's workers run at once, and watches what the machine gives the block.

    The count starts at `start` (the cores divided by the active writers) and stays between the
    floor, half of that, and `most`, the worker threads the block has; it never rises past the
    pool's share. Every tuning tick it is judged on unique compiles per second against the tick
    before: the first judged tick adds a worker to try, a gain above `tune_gain` adds another, and a
    loss above `tune_loss`, or a p95 compile time above `tune_spread` medians, takes one back.
    Inside the noise band it holds. A tick with fewer than two compiles per worker is joined to the
    next. The tick after a cut only sets the new base, because it still holds compiles started
    before the cut, and a count the tuner gave up is not tried again for TUNE_RETRY_TICKS ticks.

    With a reference (a spare Worker and the baseline's source) it recompiles the baseline every
    `reference_s`. The base is the median of the block's first 2 x start compile times, or the
    first reference compile when the block has built nothing. A block that builds in batches
    (`batched`) has no such times, only a call's time shared out, so its base is the first
    reference compile, made as the block begins. A reference compile more than REF_SLOW over
    the base halves the worker count, down to the floor.

    At each tick it also notes whether the pool could give the block its floor: a block that spent
    over half its time below it was starved by the other writers.

    fixed (a worker count set in local.json) and a `tune_s` of 0 keep the count as it started.
    """

    def __init__(self, pool, launcher, settings, start, most, fixed=False, reference=None, batched=False):
        self.pool, self.launcher, self.settings, self.batched = pool, launcher, settings, batched
        self.start = self.target = self.low = self.high = start
        self.most, self.floor, self.fixed = most, max(1, start // 2), fixed
        self.adjusts = not fixed and settings["tune_s"] > 0
        self.tick_s = settings["tune_s"] or SEARCH_DEFAULTS["tune_s"]
        self.reference = reference if settings["reference_s"] > 0 else None
        self.lock = threading.Condition()
        self.stop = threading.Event()
        self.threads, self.block = [], None
        self.prev = None  # the compiles per second of the judged tick before
        self.moved = 0  # the last change to the count: below zero after a cut
        self.gave_up, self.gave_up_at, self.ticks = None, 0, 0
        self.compiled = self.seen = 0  # the block's compiles and compile times already counted
        self.span, self.built, self.times = 0.0, 0, []  # the tick being judged: seconds, compiles, compile times
        self.at = None  # when the block was last looked at
        self.short = False  # whether the pool then gave it less than the floor
        self.worker_s = self.starved_s = self.watched_s = 0.0
        self.refs, self.base = [], None
        pool.on_recount = self.recount
        self.recount()  # the first heartbeat may have counted more writers before this tuner existed

    def recount(self):
        """Cut the starting count to the cores divided by the writers the pool now counts, when it is above that.

        The floor follows, and so does the block's own worker count. A fixed worker count is never changed.
        """
        cap = self.pool.start_workers()
        with self.lock:
            if self.fixed or self.start <= cap:
                return
            self.start, self.floor = cap, max(1, cap // 2)
            if self.target > cap:
                self.set(cap)
            if self.block:
                self.block.workers = cap

    def admit(self, index):
        """Hold worker `index` back while the count is at or under it. False once the block has ended."""
        with self.lock:
            while index >= self.target:
                if self.block.end or self.stop.is_set():
                    return False
                self.lock.wait(0.05)
        return True

    def set(self, count):
        """Change the count. Call with the lock held."""
        self.target = count
        self.low, self.high = min(self.low, count), max(self.high, count)
        self.lock.notify_all()

    def begin(self, block):
        self.block, self.at = block, time.perf_counter()
        self.short = pool_capacity(self.pool) < self.floor
        runs = [self.tune] + ([self.watch] if self.reference else [])
        self.threads = [threading.Thread(target=run, daemon=True) for run in runs]
        for th in self.threads:
            th.start()

    def finish(self):
        """Stop tuning. A reference compile still running is waited for: it builds in the block's scratch folder."""
        self.stop.set()
        for th in self.threads:
            th.join()
        self.look()

    def look(self):
        """Add the time since the last look to the block's totals, and note what the pool gives now. Returns that time."""
        now = time.perf_counter()
        took, self.at = now - self.at, now
        with self.lock:
            self.worker_s += took * self.target
        self.watched_s += took
        if self.short:
            self.starved_s += took
        self.short = pool_capacity(self.pool) < self.floor
        return took

    def tune(self):
        while not self.stop.wait(self.tick_s):
            took = self.look()
            if self.adjusts and not self.block.end:
                self.judge(took)

    def judge(self, took):
        """One tuning tick: move the count by what the compiles since the last judged tick show."""
        s = self.settings
        with self.block.lock:
            compiled = self.block.counts["compiled"]
        with self.launcher.lock:
            times = self.launcher.samples[self.seen:]
            self.seen += len(times)
        self.span, self.built, self.compiled = self.span + took, self.built + compiled - self.compiled, compiled
        self.times += times
        with self.pool.lock:
            room = min(self.most, self.pool.share())
        with self.lock:
            if self.built < 2 * self.target:
                return  # too few compiles to say anything: this tick is judged with the next
            self.ticks += 1
            rate, times = self.built / self.span, sorted(self.times)
            self.span, self.built, self.times = 0.0, 0, []
            prev, self.prev = self.prev, rate
            p95 = times[min(len(times) - 1, math.ceil(0.95 * len(times)) - 1)] if times else 0.0
            spread = bool(times) and p95 > s["tune_spread"] * statistics.median(times)
            waited = self.ticks - self.gave_up_at >= TUNE_RETRY_TICKS
            may_add = self.target < room and (self.gave_up is None or self.target + 1 < self.gave_up or waited)
            if self.moved < 0:
                move = 0
            elif prev is not None and (rate < (1 - s["tune_loss"]) * prev or spread):
                move = -1 if self.target > self.floor else 0
            elif prev is None or rate > (1 + s["tune_gain"]) * prev:
                move = 1 if may_add else 0
            else:
                move = 0
            if move < 0:
                self.gave_up, self.gave_up_at = self.target, self.ticks
            self.moved = move
            if move:
                self.set(self.target + move)

    def watch(self):
        worker, text = self.reference
        wait = 0 if self.batched else self.settings["reference_s"]  # a batched block takes its base as it begins
        while not self.stop.wait(wait):
            wait = self.settings["reference_s"]
            took = reference_compile(worker, text)
            if took is None:
                continue
            with self.launcher.lock:
                first = self.launcher.samples[:2 * self.start]
            with self.lock:
                if self.base is None:
                    self.base = took if self.batched else statistics.median(first) if first else took
                self.refs.append(took)
                if took > (1 + REF_SLOW) * self.base and self.adjusts and self.target > self.floor:
                    self.gave_up, self.gave_up_at, self.moved = self.target, self.ticks, -1
                    self.set(max(self.floor, self.target // 2))

    def report(self):
        """What the block's record keeps of the tuning."""
        ms = [round(x * 1000, 2) for x in self.refs]
        return {"workers_min": self.low, "workers_max": self.high, "workers_end": self.target,
                "workers_floor": self.floor, "worker_s": self.worker_s,
                "starved_frac": round(self.starved_s / self.watched_s, 3) if self.watched_s > 0 else 0.0,
                "t_ref_ms": round(statistics.median(ms), 2) if ms else None, "t_ref_max_ms": max(ms) if ms else None,
                "t_ref_base_ms": None if self.base is None else round(self.base * 1000, 2)}


def reduce_steering(template, seeds, result, boost=None):
    """The seed of the steered match that keeps the fewest steer choices, each flipped to a natural alternative where
    the match survives it. result gives a seed's result, building only a candidate not scored before.

    Among steered matches the one with the fewest steer choices is kept, then the likeliest (boost is the
    history's, see candidates), then the lowest seed: the order their builds ended in decides nothing.
    """
    weights = likelihoods(template, boost)

    def order(seed):
        vector = template.vector(seed)
        return len(template.steering(vector)), -math.prod(w[pick] for w, pick in zip(weights, vector)), seed

    vector = template.vector(min(seeds, key=order))
    for i, _ in template.steering(vector):
        for pick in range(len(template.choices[i].alternatives)):
            if steer(template.choices[i], pick) is not None:
                continue
            flipped = vector[:i] + [pick] + vector[i + 1:]
            if result(template.seed(flipped)) == "bytes-match":
                vector = flipped
                break
    return template.seed(vector)


# ---------- template search: learning across rounds, mutation, crossover, and stop advice ----------
# Kept apart from the sampler and the block: cmd_search carries what a round learned to the next with
# with_learned and learned_weights, hands carried_parents to run_block, and asks stop_advice last.

LEARNED = "learned.json"  # a ticket's learned likelihoods by choice label, in its search folder
LEARNED_FLOOR = 0.01  # the least likelihood a round learns: the orders divide by one and take its logarithm
PARENTS = 4  # the best distinct objects mutation and crossover start from
MUTATE_COUNTS = (1, 2)  # choice points one mutation changes: one of these
CHILD_TRIES = 24  # draws a mutation or crossover makes for a candidate not tried before
ARM_WEIGHT = {"sample": 2.0, "mutate": 1.0, "cross": 1.0}  # the samplers' starting shares: the Sampler's, mutation's, crossover's
ARM_FLOOR = 0.1  # the least share of the picks a live sampler keeps, so one that fell behind can recover
ARM_DECAY = 0.9  # per pick, what remains of every sampler's gain and pulls: recent gains count most
ARM_PRIOR = (0.02, 1.0)  # a sampler's gain and pulls before any pick, so a fresh one is not trusted nor ignored
FLAT_ROUNDS = 2  # template rounds in a row with no new best score that make the summary advise stopping


def choice_sig(choice):
    """What the writer wrote for a choice point, apart from its label: a kept choice point has the same one in the next round."""
    data = json.dumps([choice.kind, choice.alternatives, choice.likelihoods, list(choice.steers)])
    return hashlib.sha256(data.encode("utf-8", errors="replace")).hexdigest()[:16]


def read_learned(state):
    """The learned likelihoods the ticket's last round kept, {label: {sig, weights}}. Empty when there are none."""
    try:
        data = json.loads((state / LEARNED).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def kept_likelihood(w):
    """A kept likelihood as read: the floor when it is zero, negative, not a number, or not finite."""
    if isinstance(w, bool) or not isinstance(w, (int, float)):
        return LEARNED_FLOOR
    try:
        w = float(w)
    except OverflowError:
        return LEARNED_FLOOR
    return w if math.isfinite(w) and w > 0 else LEARNED_FLOOR


def with_learned(template, learned):
    """The template with each kept choice point's likelihoods replaced by what the last round learned.

    A choice point is kept when its label is in learned and the signature of what the writer wrote
    for it is the same; one that is new or was edited keeps the writer's likelihoods, its priors.
    Each is read through kept_likelihood, so a file an older tool wrote a zero into stops no search.
    """
    parts = []
    for p in template.parts:
        got = learned.get(p.label) if isinstance(p, Choice) else None
        if isinstance(got, dict) and got.get("sig") == choice_sig(p) and isinstance(got.get("weights"), list) \
                and len(got["weights"]) == len(p.alternatives):
            p = p._replace(likelihoods=[kept_likelihood(w) for w in got["weights"]])
        parts.append(p)
    return Template(parts)


def learned_weights(template, results, written):
    """What a round's results show about each choice point, as likelihoods for the next round: {label: {sig, weights}}.

    The belief in each alternative is the Sampler's: its prior (the template's likelihoods, as a share
    of the choice point's) weighing PRIOR_WEIGHT results, moved by how far each scored candidate holding
    it fell below the baseline's differing bytes (toward helps) or rose above (toward hurts); a
    candidate that did not build counts as the worst. A choice point no result varies keeps its priors.
    Scaled to the largest of the choice point, which is 1, none is kept below LEARNED_FLOOR.
    A choice point that ended the round frozen as inert learns nothing in that round: it is tried again
    against each new object, and its entry holds the likelihoods it began the round with.
    Each is signed as written (the template as the writer wrote it, before with_learned). Empty when
    the baseline was not scored.
    """
    base = next((r["differ_bytes"] for r in results if r["seed"] == 0 and r["differ_bytes"] is not None
                 and r["differ_bytes"] >= 0), None)
    if base is None:
        return {}
    sizes = [len(c.alternatives) for c in template.choices]
    helped, hurt = [[0.0] * n for n in sizes], [[0.0] * n for n in sizes]
    for r in results:
        d = r["differ_bytes"]
        gain = -1.0 if d is None or d < 0 else (base - d) / max(base, d, 1)
        for i, pick in enumerate(template.vector(r["seed"])):
            (helped if gain > 0 else hurt)[i][pick] += abs(gain)
    out, frozen = {}, set(inert_choices(template, results))
    for i, (c, weights) in enumerate(zip(written.choices, likelihoods(template))):
        if c.label in frozen:
            out[c.label] = {"sig": choice_sig(c), "weights": list(weights)}
            continue
        if not any(helped[i]) and not any(hurt[i]):
            continue
        prior = [w / sum(weights) for w in weights]
        mean = [(PRIOR_WEIGHT * p + helped[i][a]) / (PRIOR_WEIGHT + helped[i][a] + hurt[i][a]) for a, p in enumerate(prior)]
        out[c.label] = {"sig": choice_sig(c), "weights": [max(LEARNED_FLOOR, round(m / max(mean), 6)) for m in mean]}
    return out


def save_learned(state, learned):
    """Keep the learned likelihoods for the next round. A round that learned none keeps the earlier ones."""
    if learned:
        (state / LEARNED).write_text(json.dumps(learned, sort_keys=True) + "\n", encoding="utf-8")


def carried_parents(state, template):
    """The best distinct objects of the ticket's last round as (differ_bytes, object, vector) in this template, best first.

    A candidate of the last round is read in this template choice point by choice point: by label,
    taking the alternative whose text is the same. A choice point that is new, or whose alternative
    was rewritten, takes its first alternative. Empty when this machine keeps no earlier round.
    """
    try:
        old = parse_template(source_text((state / "template").read_bytes()))
        rows = [json.loads(x) for x in (state / "results.jsonl").read_text(encoding="utf-8").splitlines()]
    except (OSError, ValueError):
        return []
    best = {}
    for r in rows:
        if r.get("object") and r.get("differ_bytes") is not None and r["differ_bytes"] >= 0:
            best[r["object"]] = min(best.get(r["object"], (r["differ_bytes"], r["seed"])), (r["differ_bytes"], r["seed"]))
    out = []
    for obj, (d, seed) in best.items():
        said = {c.label: c.alternatives[pick] for c, pick in zip(old.choices, old.vector(seed))}
        vector = [c.alternatives.index(said[c.label]) if said.get(c.label) in c.alternatives else 0 for c in template.choices]
        out.append((d, obj, vector))
    return sorted(out)[:PARENTS]


class Arms:
    """Shares a later block's picks between three samplers by their recent gain per pick.

    The samplers: the Sampler (Thompson sampling with its exploratory picks); mutation, which changes
    1 or 2 free choice points of one of the best distinct objects to another written alternative;
    and crossover, which takes each free choice point's alternative from one of two of those objects.
    Every candidate is built only from the template's alternatives. Mutation and crossover need
    parents carried from an earlier block (a template's first block has none: only the Sampler runs),
    and crossover needs two. A sampler's gain is how far its candidates brought the best differing
    bytes down, as a share of the best at the time; gains and pulls both decay at every pick. A live
    sampler's share of the picks is its weight times gain per pull, held to at least ARM_FLOOR.
    A mutation or crossover that finds no candidate not tried before falls back to the Sampler.
    """

    def __init__(self, sampler, parents, rng):
        self.sampler, self.rng, self.carried = sampler, rng, [p for p in parents if sampler.in_space(p[2])]
        self.active = bool(self.carried)
        self.gain = dict.fromkeys(ARM_WEIGHT, 0.0)
        self.pulls = dict.fromkeys(ARM_WEIGHT, 0.0)
        self.picked = dict.fromkeys(ARM_WEIGHT, 0)
        self.owner, self.read, self.best, self.found = {}, 0, None, []

    def learn(self, results):
        """Credit each sampler with the gains of its candidates among the results not read before."""
        for r in results[self.read:]:
            d = r["differ_bytes"]
            if d is None or d < 0:
                continue
            if self.best is not None and d < self.best and r["seed"] in self.owner:
                self.gain[self.owner[r["seed"]]] += (self.best - d) / max(self.best, 1)
            self.best = d if self.best is None else min(self.best, d)
            if r.get("object"):
                self.found.append((d, r["seed"], r["object"]))
        self.read = len(results)

    def parents(self):
        """The best distinct objects as vectors: the carried ones and this block's, best first, in the free space."""
        pool = {obj: (d, vector) for d, obj, vector in self.carried}
        for d, seed, obj in self.found:
            if obj not in pool or (d, self.sampler.template.vector(seed)) < pool[obj]:
                pool[obj] = (d, self.sampler.template.vector(seed))
        return [v for _, v in sorted((d, v) for d, v in pool.values()) if self.sampler.in_space(v)][:PARENTS]

    def shares(self, live):
        """Each live sampler's share of the picks."""
        rate = {a: ARM_WEIGHT[a] * (self.gain[a] + ARM_PRIOR[0]) / (self.pulls[a] + ARM_PRIOR[1]) for a in live}
        spare = 1 - ARM_FLOOR * len(live)
        return {a: ARM_FLOOR + spare * rate[a] / sum(rate.values()) for a in live}

    def mutate(self, parents):
        """An untried candidate: a parent with 1 or 2 free choice points set to another alternative. None when none was found."""
        free, sizes = self.sampler.free, self.sampler.sizes
        movable = [i for i in free if sizes[i] > 1]
        for _ in range(CHILD_TRIES):
            if not movable:
                return None
            vector = list(self.rng.choice(parents))
            for i in self.rng.sample(movable, min(len(movable), self.rng.choice(MUTATE_COUNTS))):
                vector[i] = self.rng.choice([a for a in range(sizes[i]) if a != vector[i]])
            seed = self.sampler.template.seed(vector)
            if seed not in self.sampler.tried:
                return seed
        return None

    def cross(self, parents):
        """An untried candidate: each free choice point's alternative from one of two parents. None when none was found."""
        for _ in range(CHILD_TRIES):
            one, two = self.rng.sample(parents, 2)
            vector = [self.rng.choice((a, b)) if i in self.sampler.free else 0 for i, (a, b) in enumerate(zip(one, two))]
            seed = self.sampler.template.seed(vector)
            if vector not in (one, two) and seed not in self.sampler.tried:
                return seed
        return None

    def pick(self):
        """The next seed to try, or None when the free space is spent."""
        parents = self.parents() if self.active else []
        live = ["sample"] + (["mutate"] if parents else []) + (["cross"] if len(parents) > 1 else [])
        arm = "sample"
        if len(live) > 1:
            shares, draw = self.shares(live), self.rng.random()
            arm = live[-1]
            for a in live:
                draw -= shares[a]
                if draw < 0:
                    arm = a
                    break
        seed = self.mutate(parents) if arm == "mutate" else self.cross(parents) if arm == "cross" else None
        if seed is None:
            arm, seed = "sample", self.sampler.pick()
            if seed is None:
                return None
        else:
            self.sampler.mark(seed)
        for a in ARM_WEIGHT:
            self.gain[a] *= ARM_DECAY
            self.pulls[a] *= ARM_DECAY
        self.pulls[arm] += 1
        self.picked[arm] += 1
        self.owner[seed] = arm
        return seed


def stop_advice(entries):
    """The summary's advice to stop after FLAT_ROUNDS template rounds with no new best score, or '' otherwise.

    entries is the ticket's check trail, the round just ended last. Only the records after the last
    bytes-match count. An attempt brought a new best score when its differ_bytes is below every
    earlier one's, checks included; one that scored nothing brought none. Walking back, a search
    with no new best adds one, a search or a check with a new best ends the count, and a check
    with none is passed over.
    """
    start = max([i + 1 for i, e in enumerate(entries) if e["result"] == "bytes-match"], default=0)
    flat = 0
    for i in range(len(entries) - 1, start - 1, -1):
        earlier = [e["differ_bytes"] for e in entries[start:i] if e["differ_bytes"] is not None and e["differ_bytes"] >= 0]
        mine = entries[i]["differ_bytes"]
        if mine is not None and mine >= 0 and (not earlier or mine < min(earlier)):
            break
        flat += entries[i]["by"] == "search"
    if flat >= FLAT_ROUNDS:
        return f"{flat} rounds in a row brought no new best score: stop, release the ticket with a note, or change approach"
    return ""


BUILD_FAILED_ROWS = 8  # choice points the summary's build_failed lists


def build_failed(template, results):
    """The rows of the summary's build_failed: each choice point with a one-change candidate that failed to build."""
    by_seed = {r["seed"]: r["result"] for r in results}
    rows = []
    for i, c in enumerate(template.choices):
        tried = failed = 0
        for pick in range(1, len(c.alternatives)):
            got = by_seed.get(template.seed([pick if j == i else 0 for j in range(len(template.choices))]))
            tried += got is not None
            failed += got == "build-fail"
        if failed:
            rows.append((-failed, c.label, f"{c.label}: {failed} of {tried} alternatives failed to build"))
    return [row for _, _, row in sorted(rows)[:BUILD_FAILED_ROWS]]


EFFECT_ROWS = 8  # choice points the effect table lists
NEXT_ROWS = 2  # runners-up the summary names


def insights(template, results, best):
    """What the round's results show: the effect table, the inert choice points, and the next two candidates.

    An `inert` entry names a frozen choice point and how many of the round's distinct objects its
    freeze held against (see freezes). The table lists each choice point that changes the score, with its alternatives' change in
    differing bytes against the baseline, largest effect first. A runner-up is the best other
    candidate, named by the choices where it departs from the best.
    """
    by_seed = {r["seed"]: r for r in results}
    base = by_seed.get(0, {}).get("differ_bytes")
    effects = []
    for i, c in enumerate(template.choices):
        deltas = {}
        for pick in range(1, len(c.alternatives)):
            vector = [0] * len(template.choices)
            vector[i] = pick
            got = by_seed.get(template.seed(vector), {}).get("differ_bytes")
            if base is not None and got is not None and got != base:
                deltas[f"{c.label}{pick}"] = got - base
        if deltas:
            effects.append((max(abs(d) for d in deltas.values()), c.label, deltas))
    effects.sort(key=lambda e: (-e[0], e[1]))
    frozen = freezes(template, results)
    out = {"effects": [{label: deltas} for _, label, deltas in effects[:EFFECT_ROWS]],
           "inert": [f"{label}: {held} of {found} objects" for label, held, found in frozen]}
    if "seed" in best:
        top = template.vector(best["seed"])
        scored = sorted((r for r in results if r["seed"] != best["seed"] and r["differ_bytes"] is not None
                         and r["differ_bytes"] >= 0), key=lambda r: (r["differ_bytes"], r["seed"]))
        out["next"] = [" ".join(w for w, a, b in zip(r["code"].split(), template.vector(r["seed"]), top) if a != b)
                       + f": {r['differ_bytes']} bytes" for r in scored[:NEXT_ROWS]]
    pairs = interacting_pairs(template, results)
    if pairs:
        out["pairs"] = pairs
    if template.choices and len(frozen) == len(template.choices) and all(held == found for _, held, found in frozen):
        out["stop"] = "every choice point is inert: no alternative changes the object, so stop searching this template"
    return out


def empty_report(best, winner):
    """Whether the round's summary carries the empty-report notice: the best candidate's report holds under 2 lines."""
    return not winner and "score" in best and len(best["window"]) < 2  # it holds 2 lines or more whenever the report does


def summary(template, end, best, counts, winner, results=(), history_line="", notices=(), stop="", stated=()):
    """The round as the writer reads it: one JSON object, held under the token cap. It never holds source.

    stated names the adapter notices the ticket has already read in full: the empty-report notice is then its name alone.
    """
    out = {"end": end, "best": None, "counts": counts}
    if history_line:
        out["history"] = history_line
    if notices:
        out["notice"] = list(notices)  # for the user; the cap never drops it
    if "score" in best:
        out["best"] = {"code": template.code(template.vector(best["seed"])), "differ_bytes": best["score"].differ_bytes}
    if winner:
        out["winner"] = str(winner)
    elif "score" in best:
        out["window"] = list(best["window"])
        if empty_report(best, winner):
            out["notice"] = out.get("notice", []) + [EMPTY_NAME if EMPTY_NAME in stated else EMPTY_REPORT]
    else:
        out["failure"] = best["failure"][-FAILURE_CHARS:]
    if end == "abort-buildfail":
        if best.get("failure"):
            out["failure"] = best["failure"][-FAILURE_CHARS:]
        rows = build_failed(template, results)
        if rows:
            out["build_failed"] = rows
    if results:
        out.update(insights(template, results, best))
    if stop and not out.get("stop"):
        out["stop"] = stop
    if end == "match":
        out.pop("stop", None)
    return capped(out)


def capped(out):
    """The summary held under the token cap, whatever it holds by now (`background`, `repeat`, `continues_s`).

    The `background` report is never dropped or cut: the other parts give way. Applying it again changes nothing.
    """
    cap = SUMMARY_TOKENS * TOKEN_CHARS
    for key in ("window", "next", "effects", "build_failed"):  # what the cap drops first, a row at a time
        while len(json.dumps(out)) > cap and out.get(key):
            out[key].pop()
    over = len(json.dumps(out)) - cap
    if over > 0 and out.get("failure"):
        out["failure"] = out["failure"][over:]
    return out


CACHE_ENTRIES = 50000  # what the cache keeps of each kind of entry; the oldest go first
CACHE_KINDS = ("stable", "src", "obj", "probe")  # probe: the build modes a calibration kept (see build_modes)


def search_cache_path():
    """The result cache: on this machine only, under .decomp/, shared by every worktree and never committed."""
    return checkout_dir() / "search-cache.json"


def load_cache():
    """The cache as three maps: stable (is a compile's object repeatable), src (source hash to result), obj (object hash to result)."""
    try:
        data = json.loads(search_cache_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    return {k: data[k] if isinstance(data, dict) and isinstance(data.get(k), dict) else {} for k in CACHE_KINDS}


def save_cache(cache):
    """Write the cache, first merging what another search wrote since it was read."""
    merged = load_cache()
    for kind in CACHE_KINDS:
        merged[kind].update(cache[kind])
    for kind in ("src", "obj"):
        while len(merged[kind]) > CACHE_ENTRIES:
            del merged[kind][next(iter(merged[kind]))]
    path = search_cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(merged), encoding="utf-8")
    os.replace(tmp, path)


def search_context(t, compiler, tree, text):
    """One hash of everything besides the candidate's source that a score depends on.

    The compiler's manifest entry, the build and diff commands, the tree's tools folder (where the
    wrappers and so the flags live), the expected bytes, the symbol map, and the headers beside the unit.
    """
    h = hashlib.sha256()

    def put(*parts):
        for part in parts:
            h.update(str(part).encode("utf-8", errors="replace") + b"\0")

    entry = next((x for x in toolchain()["tools"] if x["name"] == compiler), None)
    put(t["id"], compiler, CFG["build"], CFG["diff"], json.dumps(entry, sort_keys=True), unit_alternate(t["unit"]))
    put(json.dumps([CFG.get(k) for k in PATTERN_KEYS]))  # a cached score never outlives a list that now refuses it
    for rel in [t["expected"], SYMBOLS] + beside(tree, t["source"], text):
        f = Path(tree) / rel
        put(rel, file_sha(f) if f.is_file() else "")
    put(*sorted({n for n, _ in type_definitions(text)} & shared_types(tree)))  # a copy the scan now refuses
    tools = Path(tree) / "tools"
    for f in sorted(tools.rglob("*")) if tools.is_dir() else []:
        if f.is_file() and "__pycache__" not in f.parts and f.stat().st_size <= 1 << 20:
            put(f.relative_to(tools).as_posix(), file_sha(f))
    return h.hexdigest()


def objects_repeat(worker, spare, text, cache, ctx):
    """Whether compiling one source twice, in two folders, gives the same object file.

    COFF objects can carry a timestamp or the source's path. The answer is kept in the cache. The two
    builds run a second apart, so that a timestamp in whole seconds shows. When the source cannot be
    built there is no answer, and objects count as repeatable.
    """
    if ctx in cache["stable"]:
        return cache["stable"][ctx]
    hashes = []
    for w in (worker, spare):
        if hashes:
            time.sleep(1.1)
        obj, failure = w.build(text)
        if failure or not os.path.exists(obj):
            return True
        hashes.append(file_sha(obj))
    cache["stable"][ctx] = hashes[0] == hashes[1]
    return cache["stable"][ctx]


class Memo:
    """Scores candidates through the dedupe layers, so a build or a diff runs only for what is unseen.

    Order for one candidate: the source seen this round, the source in the cache, a refusal by the
    guardrails, the build, the object known to the cache (with `function` hashing: the function's bytes
    as the diff adapter reports them in `function_sha256`, known after the diff), and last the diff.
    A block's workers share one Memo. A source two workers hold at once is built by the first, and
    the other waits for that result.
    """

    def __init__(self, cache, ctx, hashing):
        self.cache, self.ctx, self.hashing = cache, ctx, hashing
        self.lock = threading.Lock()
        self.seen, self.objects = {}, set()  # seen: source key to its entry, or to an Event while a worker builds it
        self.src_hits = self.cache_hits = self.object_hits = 0
        self.unhashed = 0  # scored entries that carry no object key: with `function` hashing, no `function_sha256`
        self.unseen = 0  # candidates this round had to build or refuse itself: neither the round nor the cache held them

    def key(self, kind, data):
        h = hashlib.sha256(self.ctx.encode() + b"\0" + kind.encode() + b"\0")
        h.update(data if isinstance(data, bytes) else data.encode())
        return h.hexdigest()

    def known(self, text):
        """Whether a source needs no build: it was tried this round, a worker is building it, or the cache holds it."""
        skey = self.key("src", source_bytes(text))
        with self.lock:
            return skey in self.seen or skey in self.cache["src"]

    def new_object(self, e):
        """Whether the entry's object is the first of its hash this round. Call with the lock held."""
        new = bool(e.get("o")) and e["o"] not in self.objects
        self.unhashed += not e.get("o") and e["r"] in ("differ", "bytes-match")
        if new:
            self.objects.add(e["o"])
        return new

    def entry(self, text, worker):
        """One candidate's result, built in worker's folder when it is unseen. Returns (entry, how, new object).

        The entry holds the result `r`, the differing bytes `d`, a failure `log`, the diff window `w`,
        and the object key `o`. how is `repeat` (the source was tried this round), `cached` (served
        from the result cache), `refused` (by the guardrails), or `built`.
        """
        skey = self.key("src", source_bytes(text))
        while True:
            with self.lock:
                e = self.seen.get(skey)
                if e is None and skey in self.cache["src"]:
                    e = self.seen[skey] = self.cache["src"][skey]
                    self.cache_hits += 1
                    return e, "cached", self.new_object(e)
                if e is None:
                    building = self.seen[skey] = threading.Event()
                    break
                if not isinstance(e, threading.Event):
                    self.src_hits += 1
                    return e, "repeat", False
            e.wait()
        with self.lock:
            self.unseen += 1
        try:
            e = self.fresh(text, worker)
        except BaseException:
            with self.lock:
                del self.seen[skey]
            building.set()
            raise
        with self.lock:
            self.seen[skey] = e
            if e["r"] in ("differ", "bytes-match"):
                self.cache["src"][skey] = e
            new = self.new_object(e)
        building.set()
        return e, "refused" if e["r"] == "guardrail" else "built", new

    def fresh(self, text, w):
        refused = w.refuse(text)
        if refused:
            return {"r": refused.result, "d": None, "log": refused.log}
        obj, failure = w.build(text)
        if failure:
            return {"r": "build-fail", "d": None, "log": failure}
        okey = None
        if self.hashing == "object" and os.path.exists(obj):
            okey = self.key("obj", file_sha(obj).encode())
            with self.lock:
                if okey in self.cache["obj"]:
                    self.object_hits += 1
                    return dict(self.cache["obj"][okey], o=okey)
        fields = {}
        s = w.diff(obj, fields)
        e = {"r": s.result, "d": s.differ_bytes, "log": s.log, "w": window(w.report, s.first_differ), "f": s.first_differ}
        if self.hashing == "function" and isinstance(fields.get("function_sha256"), str):
            okey = self.key("fn", fields["function_sha256"].encode())
        with self.lock:
            if self.hashing == "function" and okey in self.cache["obj"]:
                self.object_hits += 1
            if okey and e["r"] in ("differ", "bytes-match"):
                e["o"] = okey
                self.cache["obj"][okey] = e
        return e

    def blind(self):
        """Whether the round has no object identity: objects are not repeatable, and no diff result carried `function_sha256`.

        Nothing is then deduped by object and no choice point is frozen as inert. No identity is made
        up from the score or the report: equal reports would freeze choices that are not inert.
        """
        with self.lock:
            return self.hashing == "function" and not self.objects and self.unhashed > 0

    def repeat(self):
        """Whether the round added nothing: every candidate it tried was served from the result cache."""
        with self.lock:
            return self.cache_hits > 0 and self.unseen == 0

    def counts(self):
        """What the layers did, for the summary. The two object counts are None when nothing was hashed (see blind)."""
        blind = self.blind()
        return {"src_dedupe_hits": self.src_hits, "cache_hits": self.cache_hits,
                "object_hits": None if blind else self.object_hits,
                "unique_objects": None if blind else len(self.objects), "hashing": self.hashing}


IDENTITY_NAME = "no-object-identity"  # the name that starts its sentence, and stands alone once the ticket has read it
NO_IDENTITY = (f"{IDENTITY_NAME}: object dedupe and the inert freeze are off, because the compiler's objects differ "
               "between two compiles and the diff adapter prints no function_sha256. The fix is a diff adapter that "
               "prints it: a contract change, made through /decomp-setup's upgrade.")
NOTICES_FILE = "notices.json"  # in the ticket's round state: the adapter notices it has stated in full, while they hold


def stated_notices(tid):
    """The adapter notices the ticket's rounds have stated in full and that have held in every round since."""
    names = read_json(search_dir(tid) / NOTICES_FILE).get("stated")
    return {n for n in names if isinstance(n, str)} if isinstance(names, list) else set()


def keep_notices(tid, held):
    """Record that these notices held this round and are stated: a notice not held loses its record, so it is stated in full when it returns."""
    state = search_dir(tid)
    state.mkdir(parents=True, exist_ok=True)
    (state / NOTICES_FILE).write_text(json.dumps({"stated": sorted(held)}), encoding="utf-8")


PERF = "perf.jsonl"  # the performance log: this machine only, never committed, shared by every worktree
PERF_WINDOW = 20  # blocks of the same compiler a flag is compared with
PERF_MIN = 3  # blocks a median needs before it can raise a flag
PERF_COMPILES = 2  # compiles per worker a block needs before it says anything about speed
PERF_STREAK = 3  # blocks in a row a flag is raised before the user is told
PERF_DROP = 0.3  # a fall this large in compiles per worker-second against the median raises slow-compile
PERF_SHARE = 0.2  # idle share of the workers, or diff and scoring share of the stage time, above which a flag is raised
PERF_JITTER = 3.0  # p95 compile time, in the block's own median compile times, above which io-jitter is raised
PERF_STARVED = 0.5  # share of a block's time below its worker floor above which starved-by-writers is raised
FLAG_FIXES = {  # the fix only the user can make, where there is one
    "slow-compile": "exclude the project folder and the system temp folder from antivirus scanning, stop other "
                    "CPU-heavy programs and check the power plan for throttling, or move the temp folder (TEMP) to a RAM disk",
    "io-jitter": "exclude the project folder and the system temp folder from antivirus scanning and the file indexer, "
                 "or move the temp folder (TEMP) to a RAM disk",
    "contention-or-throttle": "stop other CPU-heavy programs, and check the power plan and the cooling for throttling",
    "starved-by-writers": "lower the concurrent writer count in the contract, or stop the other searches on this machine",
}


def perf_records(compiler=None):
    """The performance log's records, oldest first, those of one compiler when it is given. A damaged line is skipped."""
    p = checkout_dir() / PERF
    out = []
    for line in p.read_text(encoding="utf-8", errors="replace").splitlines() if p.exists() else []:
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict) and (compiler is None or rec.get("compiler") == compiler):
            out.append(rec)
    return out


def append_perf(rec):
    """Add one record to the performance log. A log that cannot be written never stops a search."""
    p = checkout_dir() / PERF
    with contextlib.suppress(OSError):
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("a", encoding="utf-8", newline="\n") as f:
            f.write(json.dumps(rec, sort_keys=True) + "\n")


def block_rate(rec):
    """Compiles per worker-second of a block record, or None when it holds no rate."""
    try:
        rate = rec["compiled"] / (rec["workers_end"] * rec["wall_s"])
    except (KeyError, TypeError, ZeroDivisionError):
        return None
    return rate if rate > 0 else None


def tuning_flags(rec, past):
    """The flags the tuner's measurements raise: {flag: its measured cost as a sentence}.

    contention-or-throttle: a reference compile of the block ran more than REF_SLOW over the block's
    base, or the block's reference time is REF_SLOW or more over the median of the earlier blocks of
    the same unit, once PERF_MIN exist (another unit's compile time says nothing about this one's).
    starved-by-writers: the pool left the block below its worker floor for over PERF_STARVED of its
    time. past is the earlier block records of the same unit among the last PERF_WINDOW of the same compiler.
    """
    def number(x):
        return isinstance(x, (int, float)) and not isinstance(x, bool) and x > 0

    flags = {}
    base, slowest, ref = rec.get("t_ref_base_ms"), rec.get("t_ref_max_ms"), rec.get("t_ref_ms")
    refs = [r["t_ref_ms"] for r in past if number(r.get("t_ref_ms"))]
    median = statistics.median(refs) if len(refs) >= PERF_MIN else None
    if number(base) and number(slowest) and slowest > (1 + REF_SLOW) * base:
        flags["contention-or-throttle"] = (f"the reference compile took {slowest:.0f} ms, {round(100 * (slowest / base - 1))} "
                                           f"percent over the {base:.0f} ms a compile took as the block began")
    elif median and number(ref) and ref >= (1 + REF_SLOW) * median:
        flags["contention-or-throttle"] = (f"the reference compile took {ref:.0f} ms, {round(100 * (ref / median - 1))} "
                                           f"percent over the median of {median:.0f} ms over the last {len(refs)} blocks of this unit")
    starved = rec.get("starved_frac")
    if number(starved) and starved > PERF_STARVED and rec["compiled"] > 0:
        flags["starved-by-writers"] = (f"the slot pool left the block fewer than its floor of {rec.get('workers_floor')} "
                                       f"workers for {round(100 * starved)} percent of its time")
    return flags


def perf_flags(rec, past):
    """The flags a block record raises: {flag: its measured cost as a sentence}.

    past is the log's earlier records of the same compiler, oldest first. A block is compared only
    with the earlier blocks of its own unit among the last PERF_WINDOW of them: another unit's
    headers say nothing about this one's speed.
    slow-compile: compiles per worker-second PERF_DROP or more below the median of those blocks,
    once PERF_MIN exist. A block that killed a compile raises none, and its rate joins no median.
    io-jitter: the block's p95 compile time over PERF_JITTER times its own median. No history is read.
    expander-starved: the workers waited for a candidate for over PERF_SHARE of the block's worker
    time, counted up to the last candidate handed out.
    scorer-bound: the diff adapter and scoring together took over PERF_SHARE of the block's stage time.
    A block that built fewer than PERF_COMPILES per worker raises none of these four. The tuner's
    flags are tuning_flags'.
    """
    past = [r for r in past if r.get("kind") == "block"][-PERF_WINDOW:]
    past = [r for r in past if rec.get("unit") and r.get("unit") == rec["unit"]]
    flags = tuning_flags(rec, past)
    if rec["compiled"] < PERF_COMPILES * rec["workers_end"]:  # served by the cache or ended at once: nothing to measure
        return flags
    rate = block_rate(rec)
    rates = [x for x in map(block_rate, [r for r in past if not r.get("killed")]) if x is not None]  # a hang's rate is no baseline
    if rate is not None and not rec.get("killed") and len(rates) >= PERF_MIN:
        median = statistics.median(rates)
        if rate <= (1 - PERF_DROP) * median:
            flags["slow-compile"] = (f"each worker built {rate:.1f} compiles a second, {round(100 * (1 - rate / median))} "
                                     f"percent fewer than the median of {median:.1f} over the last {len(rates)} blocks of this unit")
    idle = rec.get("idle_frac")
    if isinstance(idle, (int, float)) and idle > PERF_SHARE:
        flags["expander-starved"] = (f"the workers sat idle {round(100 * idle)} percent of the block, waiting for "
                                     "candidates while candidates remained")
    stage = rec.get("stage_ms") or {}
    total = sum(v for v in stage.values() if isinstance(v, (int, float)))
    scoring = sum(v for v in (stage.get("compare"), stage.get("score")) if isinstance(v, (int, float)))
    if total > 0 and scoring / total > PERF_SHARE:
        flags["scorer-bound"] = (f"the diff adapter and scoring took {round(100 * scoring / total)} percent of the "
                                 "block's stage time")
    p95, base = rec.get("t_compile_p95_ms"), rec.get("t_compile_p50_ms")
    if isinstance(p95, (int, float)) and isinstance(base, (int, float)) and base > 0 and p95 > PERF_JITTER * base:
        flags["io-jitter"] = (f"the slowest compiles took {p95:.0f} ms, {p95 / base:.1f} times the block's median "
                              f"compile of {base:.0f} ms")
    return flags


TUNER_FLAGS = ("contention-or-throttle", "starved-by-writers")  # raised with no minimum of compiles


def could_measure(r):
    """Whether a block record built enough compiles per worker to raise the four measured flags."""
    return r.get("compiled", 0) >= PERF_COMPILES * r.get("workers_end", 1)


def perf_notices(flags, past, unit):
    """What to tell the user now: the sentence for each flag raised in PERF_STREAK blocks in a row, once per streak.

    past is the log's earlier records of the same compiler, oldest first; each block record holds the
    flags it raised and those it showed. A streak counts the blocks of this unit that could have raised
    the flag: another unit's block is passed over, and so is a block that built fewer than PERF_COMPILES
    per worker when the flag is one of the four measured ones (the tuner's flags have no such minimum).
    A block that could have raised it and did not ends the streak. Returns {flag: sentence}.
    """
    out = {}
    mine = [r for r in past if r.get("kind") == "block" and unit and r.get("unit") == unit]
    for flag, cost in flags.items():
        streak, shown = 1, False
        for r in reversed(mine):
            if flag not in TUNER_FLAGS and not could_measure(r):
                continue
            if flag == "slow-compile" and r.get("killed"):  # a hang says nothing about speed: passed over
                continue
            if flag not in (r.get("flags") or []):
                break
            streak += 1
            shown = shown or flag in (r.get("shown") or [])
        if streak >= PERF_STREAK and not shown:
            fix = FLAG_FIXES.get(flag)
            out[flag] = f"{flag} in {streak} blocks in a row of this unit: {cost}." + (f" Only you can fix it: {fix}." if fix else "")
    return out


def block_record(t, compiler, perf, counts, memo_counts, launcher, end, best, latency, start_best, round_no, block_no,
                 repeat=False):
    """The performance log's record of one finished block.

    A repeat's record carries `repeat: true` and the number of the last counted round it repeated.
    """
    ms = sorted(round(x * 1000, 2) for x in launcher.samples)
    workers, wall = counts["workers"], perf["wall"]
    stage = {k: round(v * 1000, 1) for k, v in {**launcher.stage, **perf["stage"]}.items()}
    final = best["score"].differ_bytes if "score" in best else None
    tuning = perf.get("tuning") or {}  # the Tuner's report: without one the worker count never moved
    worker_s = tuning.get("worker_s") or workers * wall
    rec = {
        "kind": "block", "unix": now(), "ticket": t["id"], "unit": t["unit"], "compiler": compiler,
        **({"repeat": True} if repeat else {}), "round": round_no, "block": block_no, "wall_s": round(wall, 3), "call_s": counts["call_s"],
        "collect_s": counts.get("collect_s", 0.0),
        "workers_min": tuning.get("workers_min", workers), "workers_max": tuning.get("workers_max", workers),
        "workers_end": tuning.get("workers_end", workers), "workers_floor": tuning.get("workers_floor", workers),
        "starved_frac": tuning.get("starved_frac", 0.0),
        "t_ref_base_ms": tuning.get("t_ref_base_ms"), "t_ref_max_ms": tuning.get("t_ref_max_ms"),
        "expanded": perf["expanded"], "compiled": counts["compiled"], "unique_objects": memo_counts["unique_objects"],
        "build_fail": counts["build_fail"], "killed": launcher.killed, "src_dedupe_hits": memo_counts["src_dedupe_hits"],
        "t_compile_p50_ms": round(statistics.median(ms), 2) if ms else None,
        "t_compile_p95_ms": ms[min(len(ms) - 1, math.ceil(0.95 * len(ms)) - 1)] if ms else None,
        "t_ref_ms": tuning.get("t_ref_ms") or (round(launcher.samples[0] * 1000, 2)
                                               if launcher.samples and counts.get("batch", 1) < 2 else None),
        "stage_ms": stage, "idle_frac": round(min(1.0, perf["starved"] / worker_s), 3) if worker_s > 0 else 0.0,
        "best_score_start": start_best, "best_score_end": final,
        "t_to_best_s": None if perf["best_at"] is None else round(perf["best_at"], 3),
        "end_reason": end, "model_latency_s": None if latency is None else round(latency, 2),
        "writers_active": counts.get("writers_active", 1),  # the searches in the slot pool when this one started
    }
    return {k: round(v, 3) if isinstance(v, float) else v for k, v in rec.items()}  # no number is written unrounded


def log_block(compiler, rec):
    """Flag the block record against the log, append it, and return the sentences to tell the user."""
    past = perf_records(compiler)
    flags = perf_flags(rec, past)
    notices = perf_notices(flags, past, rec.get("unit"))
    rec.update(flags=sorted(flags), shown=sorted(notices))
    append_perf(rec)
    return list(notices.values())


# ---------- calibration probes ----------

MARKER = re.compile(r"(?://|/\*)[ \t]*@decomp ([\w.-]+)")
DEFINITION_HEAD = re.compile(r"[^;{}=]*\)(?:\s+\w+)*\s*")  # what may stand between a marker and its function's body
CONDITIONAL = re.compile(r"^[ \t]*#[ \t]*(?:if|ifdef|ifndef|elif|else|endif)\b", re.M)
BRACE = re.compile(r"[{}]")
BATCH_SIZES = (4, 8, 16)  # candidates per compiler call the batching probe tries, in this order
PROBES = ("single-function", "batching", "resolved-compiler")


def function_bodies(text):
    """The body of each marked function in a source: {ticket id: (index of its `{`, index after its `}`, is a member)}.

    Found with the lexer and the `@decomp` markers, with no C parser: the body is the first brace pair
    after the marker. A function is left out wherever that reading is not certain: its marker stands
    twice, something other than a function's head stands between marker and brace (a `;`, a `=`,
    another brace, no closing parenthesis), the braces do not close, or the body holds a
    preprocessor conditional, which can hide a brace.
    """
    code, _ = lexed(text)
    out, twice = {}, set()
    for m in MARKER.finditer(text):
        tid = m.group(1)
        if tid in out or tid in twice:
            twice.add(tid)
            out.pop(tid, None)
            continue
        start = code.find("{", m.end())
        if start < 0 or not DEFINITION_HEAD.fullmatch(code, m.end(), start):
            continue
        depth, end = 0, None
        for b in BRACE.finditer(code, start):
            depth += 1 if b.group() == "{" else -1
            if depth == 0:
                end = b.end()
                break
        if end is not None and not CONDITIONAL.search(code, start, end):
            out[tid] = (start, end, "::" in code[m.end():start])
    return out


def cut_bodies(text, tid):
    """The bodies the single-function build cuts for a ticket: [(index of `{`, index after `}`, is a member)], in order.

    They are the bodies of the other marked functions, less any that lies inside one already cut
    or around the target. Empty when the target's own body is not found.
    """
    bodies = function_bodies(text)
    if tid not in bodies:
        return []
    mine, out, at = bodies[tid], [], 0
    for start, end, member in sorted(span for other, span in bodies.items() if other != tid):
        if start < at or (start < mine[1] and end > mine[0]):  # inside a body already cut, or around the target
            continue
        out.append((start, end, member))
        at = end
    return out


def cut_chars(text, tid):
    """How much source text the single-function build would cut: the characters of the bodies, braces included."""
    return sum(end - start for start, end, _ in cut_bodies(text, tid))


def single_function(text, tid):
    """The source with the body of every other marked function cut away, or None when there is nothing to cut.

    A cut body becomes `;`, which leaves the function declared, or an endless loop for a member
    function, which cannot be declared outside its class. The body's line breaks stay, so every
    line keeps its number. Functions with no marker, and those function_bodies leaves out, stay whole.
    """
    out, at = [], 0
    for start, end, member in cut_bodies(text, tid):
        out += [text[at:start], "{for(;;);}" if member else ";", "\n" * text.count("\n", start, end)]
        at = end
    return "".join(out + [text[at:]]) if at else None


def function_print(worker, obj):
    """What stands for the target function's bytes in a built object, or None when the diff gave no result.

    It is the diff adapter's `function_sha256`. Where the adapter prints none, it is the diff's
    result, its counts, and its report together.
    """
    fields = {}
    s = worker.diff(obj, fields)
    if rank(s) is None:
        return None
    if isinstance(fields.get("function_sha256"), str):
        return fields["function_sha256"]
    try:
        report = file_sha(worker.report)
    except OSError:
        report = ""
    return [s.result, s.differ_bytes, s.first_differ, report]


def object_print(worker, obj, hashing):
    """What two builds must share to count as byte-identical: the object file's hash, or the function's bytes
    where this compiler's objects do not repeat. None when there is no object."""
    if not os.path.exists(obj):
        return None
    return file_sha(obj) if hashing == "object" else function_print(worker, obj)


def best_build(worker, text, runs):
    """Build one source runs times. Returns (obj, failure log or '', seconds of the fastest build or None)."""
    obj, best = "", None
    for _ in range(max(1, int(runs))):
        start = time.perf_counter()
        obj, failure = worker.build(text)
        took = time.perf_counter() - start
        if failure:
            return obj, failure, None
        best = took if best is None else min(best, took)
    return obj, "", best


def faster(took, ref, settings):
    """Whether a mode's time per candidate beats the reference by the probe's margin."""
    return took < (1 - settings["probe_gain"]) * ref


def as_ms(seconds):
    return None if seconds is None else round(seconds * 1000, 2)


def probe_record(t, compiler, probe, began, outcome, reason, ref=None, took=None, **more):
    """Add one probe's calibration record to the performance log.

    A `skipped` record is written once per ticket, probe and reason: the log already holding one says the same.
    A record with another outcome, or a skip for another reason, is always written.
    """
    if outcome == "skipped" and any(r.get("kind") == "calibration" and r.get("outcome") == "skipped"
                                    and r.get("ticket") == t["id"] and r.get("probe") == probe and r.get("reason") == reason
                                    for r in perf_records()):
        return
    append_perf({"kind": "calibration", "probe": probe, "unix": now(), "ticket": t["id"], "compiler": compiler,
                 "wall_s": round(time.perf_counter() - began, 3), "outcome": outcome, "reason": reason,
                 "t_ref_ms": as_ms(ref), "t_probe_ms": as_ms(took), **more})


class ProbeShare:
    """What the batching and resolved-compiler probes of one calibration share: the cost bound in seconds, what
    the two have used so far, and the baseline's single build with its byte identity, taken at most once."""

    def __init__(self, bound):
        self.bound, self.spent, self.single = bound, 0.0, None

    def over(self, cost, extra=0.0):
        """Whether a step predicted to cost `cost` seconds does not fit: with the probes' use so far and `extra`."""
        return self.bound <= 0 or self.spent + extra + cost > self.bound

    def baseline(self, worker, text, hashing, ref):
        """(object, identity) of the baseline built singly; the identity is None when it does not build."""
        if self.single is None:
            obj, failure = worker.build(text) if ref is not None else ("", "no reference")
            self.single = (obj, None if failure else object_print(worker, obj, hashing))
        return self.single


class BatchWorker(Worker):
    """A build slot that compiles several candidates in one call of the `build_batch` adapter.

    It stands on a Worker's folder. The batch's sources sit beside the unit's own path, each under
    its own name (`<stem>.<n><suffix>`), and their objects go to one folder. Before a candidate is
    diffed it is put at the unit's own path, so the diff adapter reads what it reads after a
    single build. A candidate the last batch did not build is built singly.
    """

    late = None  # asked with the compile slot held: true when the batch is not to be built (see Block.late)

    def __init__(self, worker, size):
        vars(self).update(vars(worker))
        self.size, self.ready = size, {}
        self.batchdir = self.objdir / "batch"
        self.batchdir.mkdir(exist_ok=True)

    def shaped(self, text):
        """The source as a build takes it: cut to the target function when the single-function build is kept."""
        if getattr(self.environment, "single", False):
            return single_function(text, self.t["id"]) or text
        return text

    def place(self, text):
        """Put a candidate at the unit's own path and clear the report, as a single build leaves them."""
        wait, began = self.environment.settings["lock_retry_s"], time.perf_counter()
        retrying(lambda: self.source.write_bytes(source_bytes(self.shaped(text))), wait)
        retrying(lambda: self.report.unlink(missing_ok=True), wait)
        self.environment.add("write", time.perf_counter() - began)

    def build_batch(self, texts):
        """Build every text in one call of the adapter. Returns one (obj, failure log or '') per text.

        A text whose object is missing after the call failed to build. When the call fails and no
        object is missing, every text failed: nothing says which. None when the call was not made
        because the block's time came while the worker waited for its slot (see late).
        """
        wait, began = self.environment.settings["lock_retry_s"], time.perf_counter()
        src = self.source
        names = [src.with_name(f"{src.stem}.{i}{src.suffix}") for i in range(len(texts))]
        objs = [self.batchdir / (name.stem + ".obj") for name in names]
        for name, obj, text in zip(names, objs, texts):
            retrying(lambda: name.write_bytes(source_bytes(self.shaped(text))), wait)
            retrying(lambda: obj.unlink(missing_ok=True), wait)
        self.environment.add("write", time.perf_counter() - began)
        command = expand(fill(CFG["build_batch"], self.t, self.compiler, "", "", self.tree, str(src)),
                         sources=" ".join(f'"{name}"' for name in names), objdir=self.batchdir)
        with compile_slot(self):  # one compiler process, so one slot
            if self.late and self.late():
                return None  # the time came while this worker waited for the slot
            start = time.perf_counter()
            b = self.environment.run(command, self.tree, scale=len(texts))
            took = time.perf_counter() - start
        self.environment.add("compile", took)
        log = (b.stderr or b.stdout)[-4000:] or "the batch build wrote no object for this candidate"
        made = [obj.exists() for obj in objs]
        if b.returncode != 0 and all(made):
            made = [False] * len(made)
        for _ in range(sum(made)):
            self.environment.sample(took / len(texts))
        return [(str(obj), "" if ok else log) for obj, ok in zip(objs, made)]

    def prebuild(self, texts):
        """Build these distinct candidates in one call, for build to hand out. One candidate alone is left to a single build.
        Returns False when the call was not made because its time had come."""
        self.ready = {}
        if len(texts) > 1:
            with contextlib.suppress(OSError):  # a file stayed locked: each is built singly instead
                built = self.build_batch(texts)
                if built is None:
                    return False
                self.ready = dict(zip(texts, built))
        return True

    def build(self, text):
        if text not in self.ready:
            return super().build(text)
        self.place(text)
        return self.ready.pop(text)


def probe_single(t, compiler, worker, text, reference):
    """Probe the single-function build on the baseline. Returns (kept, seconds per build in the kept form or None).

    It is kept when the cut source gives the same function bytes as the full unit and builds faster.
    It is skipped when the bodies it would cut hold less text than `probe_min_chars`: the time a cut
    saves follows the amount of code cut, so a build pair there has a known answer.
    reference is best_build's answer for the full unit, or None when nothing asked for one.
    """
    began, launcher = time.perf_counter(), worker.environment
    chars, least = cut_chars(text, t["id"]), launcher.settings["probe_min_chars"]
    if not chars or chars < least:
        probe_record(t, compiler, PROBES[0], began, "skipped", "the unit holds no other marked function to cut" if not chars
                     else f"the bodies it would cut hold {chars} characters, fewer than probe_min_chars ({least:g})")
        return False, reference and reference[2]
    obj, failure, ref = reference
    if failure:
        probe_record(t, compiler, PROBES[0], began, "skipped", "the baseline does not build")
        return False, None
    whole = function_print(worker, obj)
    launcher.single = True
    try:
        obj, failure, took = best_build(worker, text, launcher.settings["probe_runs"])
        part = None if failure else function_print(worker, obj)
    finally:
        launcher.single = False
    identical = whole is not None and part == whole
    keep = identical and faster(took, ref, launcher.settings)
    reason = ("byte-identical and faster" if keep else "the single-function source does not build" if failure
              else "the function's bytes changed" if not identical else "not faster than the full unit")
    probe_record(t, compiler, PROBES[0], began, "kept" if keep else "dropped", reason, ref, took, identical=identical)
    return keep, took if keep else ref


def probe_batch(t, compiler, worker, text, hashing, ref, share):
    """Probe batching on the baseline. Returns the candidates per compiler call to use: 1 for no batching.

    Each size is one call that builds the baseline that many times. A size is kept when every
    object equals the single build's and the time per candidate beats the best so far. The first
    size that is not faster ends the probe, and one that changes the bytes drops batching.
    A size whose predicted cost (its candidates times the best time per candidate so far) does not fit
    the share's bound is not tried, nor are the larger ones: the best size so far is kept. Under
    `function` hashing one object of a batch, the last, is diffed; under `object` hashing every object's hash is compared.
    """
    began, launcher = time.perf_counter(), worker.environment

    def record(outcome, reason, took=None, **more):
        share.spent += time.perf_counter() - began
        probe_record(t, compiler, PROBES[1], began, outcome, reason, ref, took, **more)

    if not CFG.get("build_batch"):
        record("skipped", "decomp.json holds no build_batch adapter")
        return 1
    if ref is None:
        record("skipped", "the baseline does not build")
        return 1
    batcher, want = None, None
    size, best, sizes, reason, cut = 1, ref, {}, "", None
    for n in BATCH_SIZES:
        if share.over(n * best, time.perf_counter() - began):
            cut = (n, n * best)
            break
        if batcher is None:
            want = share.baseline(worker, text, hashing, ref)[1]
            if want is None:
                record("skipped", "the baseline does not build")
                return 1
            batcher = BatchWorker(worker, BATCH_SIZES[-1])
        start = time.perf_counter()
        try:
            built = batcher.build_batch([text] * n)
        except OSError as err:
            size, reason = 1, f"a batch of {n} could not be written: {err}"
            break
        for _ in built:
            batcher.place(text)  # what every candidate of a batch costs before its diff
        per = (time.perf_counter() - start) / n
        sizes[str(n)] = as_ms(per)
        if any(failed for _, failed in built):
            size, reason = 1, f"a batch of {n} did not build every object"
            break
        if any(object_print(batcher, o, hashing) != want for o, _ in (built if hashing == "object" else built[-1:])):
            size, reason = 1, f"a batch of {n} changed the bytes"
            break
        if not faster(per, best, launcher.settings):
            reason = reason or f"a batch of {n} is not faster"
            break
        size, best = n, per
    if size > 1:
        reason = f"batches of {size} are byte-identical and faster"
    more = {}
    if cut:  # only the first or a later size that fit and was kept can come before it
        used = share.spent + time.perf_counter() - began
        reason = (reason + "; " if reason else "") + (f"a batch of {cut[0]} was not tried: its predicted cost, {cut[1]:.1f} s, "
                                                      f"with the {used:.1f} s the probes used is over the bound of {share.bound:.1f} s")
        more = {"predicted_s": round(used + cut[1], 3), "bound_s": round(share.bound, 3)}
    record("kept" if size > 1 else "skipped" if cut else "dropped", reason, best if size > 1 else None,
           batch=size, sizes_ms=sizes, **more)
    return size


def probe_resolved(t, compiler, worker, text, hashing, ref, share):
    """Probe the resolved-compiler mode on the baseline, and record the outcome. Nothing uses the mode.

    The `build_resolve` adapter prints the compiler's argument list and environment once; the
    probe then runs the compiler itself, with no adapter and no wrapper in between, and compares
    the object and the time with the build adapter's. `eligible` means byte-identical and faster.
    Running tools outside the wrapper departs from the wrapper rule, so a block never does it:
    adopting the mode needs an ADR first. It is skipped when its predicted cost, the reference time
    times one more than the probe's runs, does not fit what is left of the share's bound.
    """
    began, launcher = time.perf_counter(), worker.environment

    def record(outcome, reason, took=None, **more):
        share.spent += time.perf_counter() - began
        probe_record(t, compiler, PROBES[2], began, outcome, reason, ref, took, **more)

    if not CFG.get("build_resolve"):
        return record("skipped", "decomp.json holds no build_resolve adapter")
    if ref is None:
        return record("skipped", "the baseline does not build")
    cost = ref * (1 + max(1, int(launcher.settings["probe_runs"])))
    if share.over(cost):
        return record("skipped", f"its predicted cost, {cost:.1f} s, with the {share.spent:.1f} s the probes used is over the "
                      f"bound of {share.bound:.1f} s", predicted_s=round(share.spent + cost, 3), bound_s=round(share.bound, 3))
    obj, want = share.baseline(worker, text, hashing, ref)
    if want is None:
        return record("skipped", "the baseline does not build")
    r = adapter(CFG["build_resolve"], t, compiler, "{obj}", "", worker.tree, launcher, "{source}")
    try:
        given = json.loads(r.stdout.strip().splitlines()[-1])
        argv, env = given["argv"], given.get("env") or {}
        if r.returncode != 0 or not argv or not all(isinstance(x, str) for x in argv) or not isinstance(env, dict):
            raise ValueError
    except (ValueError, IndexError, KeyError, TypeError, AttributeError):
        return record("dropped", "the build_resolve adapter gave no argument list")
    argv = [x.replace("{source}", str(worker.source)).replace("{obj}", obj) for x in argv]
    env = dict(launcher.vars, **{str(k): str(v) for k, v in env.items()})
    took = None
    for _ in range(max(1, int(launcher.settings["probe_runs"]))):
        with contextlib.suppress(OSError):
            os.remove(obj)
        with compile_slot(worker):
            start = time.perf_counter()
            try:
                done = subprocess.run(argv, cwd=worker.tree, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                                      timeout=launcher.limit())
            except (OSError, subprocess.TimeoutExpired):
                done = None
            spent = time.perf_counter() - start
        if done is None or done.returncode != 0 or not os.path.exists(obj):
            return record("dropped", "the resolved compiler did not build the baseline")
        took = min(took or math.inf, spent)
    identical = object_print(worker, obj, hashing) == want
    quick = faster(took, ref, launcher.settings)
    reason = ("byte-identical and faster; not used, adopting it needs an ADR" if identical and quick
              else "the bytes changed" if not identical else "not faster than the build adapter")
    record("eligible" if identical and quick else "dropped", reason, took, identical=identical)


def build_modes(t, compiler, worker, text, hashing, cache, ctx, ceiling):
    """The build modes a block uses for this ticket: {"single": bool, "batch": candidates per call, "key": cache key}.

    The batching and resolved-compiler probes together cost at most `probe_cost_frac` of `ceiling`,
    the ceiling of the block this call is about to run (see ProbeShare).

    They come from the calibration probes, run on the baseline and kept in the cache with the
    answer of the double compile. The key adds to the search context the source outside the target
    function, the two optional adapters, and whether the single-function probe was skipped for
    too little to cut, so a change to any of them probes again. Each probe
    writes one calibration record. With nothing to probe, nothing is built.
    """
    launcher, tid = worker.environment, t["id"]
    span = function_bodies(text).get(tid)
    frame = text[:span[0]] + text[span[1]:] if span else ""
    chars = cut_chars(text, tid)
    worth = chars and chars >= launcher.settings["probe_min_chars"]  # whether the single-function probe runs
    parts = [ctx, frame, CFG.get("build_batch") or "", CFG.get("build_resolve") or ""] + ([] if worth or not chars else ["little"])
    key = sha("\0".join(parts).encode("utf-8", errors="surrogateescape"))
    kept = cache["probe"].get(key)
    if isinstance(kept, dict):
        batch = kept.get("batch") if CFG.get("build_batch") else 1
        return {"single": kept.get("single") is True, "batch": batch if batch in BATCH_SIZES else 1, "key": key}
    needed = worth or CFG.get("build_batch") or CFG.get("build_resolve")
    reference = best_build(worker, text, launcher.settings["probe_runs"]) if needed else None
    single, ref = probe_single(t, compiler, worker, text, reference)
    launcher.single = single  # the later probes measure the form a block will build
    try:
        share = ProbeShare(launcher.settings["probe_cost_frac"] * ceiling)
        batch = probe_batch(t, compiler, worker, text, hashing, ref, share)
        probe_resolved(t, compiler, worker, text, hashing, ref, share)
    finally:
        launcher.single = False
    if not (reference and reference[1]):  # a baseline that does not build leaves no answer to keep
        cache["probe"][key] = {"single": single, "batch": batch}
    return {"single": single, "batch": batch, "key": key}


def mode_context(ctx, mode):
    """The context a block's results are cached under: single-function results never mix with the full unit's."""
    return sha((ctx + "\0single-function").encode()) if mode["single"] else ctx


def match_holds(t, compiler, template, best, worker, cache, mode):
    """Whether a match found under the single-function build is a match of the full unit too.

    The probe compared the two builds on the baseline only, and a candidate can differ where the
    baseline does not (it may call a function whose body was cut). So the winner is built once
    more, whole. When it does not match, the single-function build is dropped for this ticket and
    the drop is recorded.
    """
    began, launcher = time.perf_counter(), worker.environment
    launcher.single = False
    obj, failure = Worker.build(worker, template.render(template.vector(best["seed"])))
    held = not failure and worker.diff(obj).result == "bytes-match"
    launcher.single = held
    if not held:
        mode["single"] = False
        cache["probe"][mode["key"]] = {"single": False, "batch": mode["batch"]}
        probe_record(t, compiler, PROBES[0], began, "dropped",
                     "a match under the single-function build did not hold for the full unit", identical=False)
    return held


def search_dir(tid):
    """Where a ticket's last template round is kept: on this machine only, shared by every worktree."""
    return checkout_dir() / "search" / tid


def model_latency(state):
    """Seconds since the ticket's last round ended on this machine: the time the model took. None when unknown.

    This one timing is by the wall clock, because it spans two runs of the tool.
    """
    try:
        took = time.time() - float((state / "ended").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return took if took >= 0 else None


ROUND_EVIDENCE = "template-round: "  # starts the evidence line of an attempt `verify` recorded as a template round


def record_round(t, template, best, results, count=True):
    """Count a finished round as one attempt in the check trail, and keep what `verify --template-round` records.

    The round carries the category of the attempt before it: it worked on that difference.
    count is False for a match the round's background search found: the round is already counted.
    It is False too for a repeat, a round served wholly from the result cache: it is no attempt.
    """
    category = trail(t["id"])[-1]["category"]
    kept = {"unix": now(), "category": category, "best": None, "result": results[0]["result"] if results else "build-fail",
            "differ_bytes": None, "kinds": []}
    if "score" in best:
        vector = template.vector(best["seed"])
        kinds = [getattr(c, "kind", None) for c, pick in zip(template.choices, vector) if pick]
        kept.update(best=template.code(vector), result=best["score"].result, differ_bytes=best["score"].differ_bytes,
                    kinds=[k for k in kinds if k])
    (search_dir(t["id"]) / "round.json").write_text(json.dumps(kept, sort_keys=True) + "\n", encoding="utf-8")
    if count:
        append_trail(t["id"], "search", kept["result"], kept["differ_bytes"], category)


def history(compiler):
    """What template rounds fixed on this compiler, worked out from the attempts ledger: {category: {kind: [fixed, tried]}}.

    A round is an attempt whose evidence holds a ROUND_EVIDENCE line. It counts once toward each kind
    in that line, under the category it worked on; it fixed those kinds when the attempt is a
    bytes-match. Read afresh at every round start, so no file holds it and a win another writer
    recorded since the last round shows in this one.
    """
    out, units = {}, {}
    for rec in records("attempts.jsonl"):
        try:
            tid = rec["ticket"]
            if tid not in units:
                units[tid] = read_ticket(tid)[0]["unit"] if ticket_path(tid).exists() else None
            if units[tid] is None or compiler_for(units[tid]) != compiler:
                continue
            lines = (ROOT / rec["evidence"]).read_text(encoding="utf-8", errors="replace").splitlines()
            held = [json.loads(x[len(ROUND_EVIDENCE):]) for x in lines if x.startswith(ROUND_EVIDENCE)]
        except (OSError, ValueError, KeyError):
            continue
        for kept in held[-1:]:
            for kind in set(kept.get("kinds") or []):
                n = out.setdefault(kept.get("category") or "", {}).setdefault(kind, [0, 0])
                n[0] += rec.get("result") == "bytes-match"
                n[1] += 1
    return out


def history_line(past, category):
    """The summary's one line of project history for the ticket's category, or '' when none applies."""
    kinds = past.get(category or "", {})
    if not kinds:
        return ""
    kind, (fixed, tried) = max(kinds.items(), key=lambda kv: (kv[1][0], -kv[1][1], kv[0]))
    return f"{kind} fixed {category} {fixed} of {tried} times on this compiler"


def kept_round(tid):
    """The ticket's last template round as `verify --template-round` records it. Stops when this machine keeps none."""
    try:
        return json.loads((search_dir(tid) / "round.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        die(f"no template round is kept for {tid} on this machine, so --template-round has no evidence to record; "
            "nothing was recorded. Run verify on the machine that ran the round, or without the flag.")


def call_seconds(called, counts):
    """The seconds of the whole `search` call so far, never under the block's own `wall_s`."""
    return max(round(time.perf_counter() - called, 2), counts["wall_s"])


def cmd_search(a):
    """`search`. An error that ends a background search is told to it first, so that its report names it.

    A call that collected a background search and ends with no summary prints that search's report
    here, as `search --stop` does: the search's files are gone, so nothing could print it later.
    """
    try:
        return search_call(a)
    except BaseException as err:
        if Background.current:
            Background.current.died(err)
        if search_call.owed is not None:
            print(json.dumps({"background": search_call.owed}), flush=True)
        raise


def search_call(a):
    called = time.perf_counter()  # call_s counts from here: calibration, probes and the block
    t, _ = read_ticket(a.id)
    if a.detail is not None:
        return search_detail(t, a.detail)
    if a.stop:
        return search_stop(t)
    if not a.template:
        die("search <id> <template file>, or search <id> --detail '<choice code>' for one candidate of the last round, "
            "or search <id> --stop to end the ticket's background search")
    background = Background(t, a.background) if a.background else None
    environment, compiler = prepare(t)
    if not contract_rules()[0]:
        die("the contract does not allow template search (`template_search` is false in decomp.json); "
            "nothing was built.")
    collecting = time.perf_counter()
    found = None if background else collect_background(t)  # before the gate: a match in hand outweighs the new template
    collect_s = round(time.perf_counter() - collecting, 2)  # collect_s: stopping the background search and taking in its results
    if found and found["natural"]:
        return print(json.dumps(found["summary"]))
    search_call.owed = found and found["report"]  # until the summary is printed: see cmd_search
    is_open, reason = gate(t)
    if not is_open:
        die(f"template search is closed for {t['id']}: {reason}; nothing was built.")
    try:
        data = Path(a.template).read_bytes()
    except OSError as e:
        die(f"cannot read the template: {e}")
    text = source_text(data)
    state = search_dir(t["id"])
    written = parse_template(text)
    if not written.choices:
        die("the template holds no choice point, so there is nothing to search: a template needs at least one "
            "(PERM_GENERAL(a, b, ...) or another PERM_ macro with two or more alternatives). "
            "A plain compile is `check`'s job. Nothing was built.")
    template = with_learned(written, read_learned(state))  # a kept choice point starts from what the last round learned
    parents = carried_parents(state, template)
    searched = template  # what the round learned is judged against its own priors, without the similar-function bonus
    template = with_similar(template, closest_solved(t, with_source=True))
    if contract_rules()[1] == "forbidden" and any(c.steers and any(w is not None for w in c.steers) for c in template.choices):
        die("the contract's fakematch rule is forbidden, and this template holds a steering alternative "
            "(`/* steer: <why> */`); remove it or search natural alternatives only. Nothing was built.")
    settings = background.settings(search_settings()) if background else search_settings()
    latency = model_latency(state)
    ceiling = settings["ceiling_s"] if latency is None else min(latency, settings["ceiling_s"])
    pool = (background.pool(settings) if background else SlotPool(settings)).open()
    fixed = int(settings["workers"])
    start = max(1, min(fixed or pool.start_workers(), template.space()))
    count = start if fixed else max(start, min(pool.size, template.space()))  # threads: the tuner runs `start` of them at first
    launcher = Launcher(environment, settings, start)
    launcher.pool = pool
    tree = os.getcwd()
    scratch = temp_dir("search")
    try:
        workers = [Worker(Path(scratch) / f"w{i}", launcher, t, compiler, tree, text) for i in range(count)]
        cache, ctx = load_cache(), search_context(t, compiler, tree, text)
        spare = None
        if ctx not in cache["stable"]:
            spare = workers[1] if count > 1 else Worker(Path(scratch) / "spare", launcher, t, compiler, tree, text)
        baseline = template.render(template.vector(0))
        calibrating, began = spare is not None, time.perf_counter()
        hashing = "object" if objects_repeat(workers[0], spare, baseline, cache, ctx) else "function"
        if calibrating:
            append_perf({"kind": "calibration", "unix": now(), "ticket": t["id"], "compiler": compiler,
                         "wall_s": round(time.perf_counter() - began, 3),
                         "t_ref_ms": round(launcher.samples[0] * 1000, 2) if launcher.samples else None})
        mode = build_modes(t, compiler, workers[0], baseline, hashing, cache, ctx, ceiling)
        launcher.single = mode["single"]
        if mode["batch"] > 1:
            workers = [BatchWorker(w, mode["batch"]) for w in workers]
        launcher.restart_timing()
        memo = Memo(cache, mode_context(ctx, mode), hashing)
        if background:
            background.resume(memo, template)
        past = history(compiler)  # at each round start, so a win recorded since the last round counts
        category = (trail(t["id"]) or [{}])[-1].get("category")
        boost = {k: n[0] for k, n in past.get(category or "", {}).items()}
        trailed = trail(t["id"])
        timing = {}
        reference = (Worker(Path(scratch) / "ref", launcher, t, compiler, tree, text), baseline) if settings["reference_s"] else None
        tuner = Tuner(pool, launcher, settings, start, count, bool(fixed), reference, mode["batch"] > 1)
        with persistent_wineserver(launcher):
            kind = background and background.block_type()
            options = BlockOptions(workers, settings, ceiling, boost, timing, parents, tuner, kind)
            end, best, counts, results = run_block(template, memo, options)
            if end == "match" and mode["single"] and not match_holds(t, compiler, template, best, workers[0], cache, mode):
                launcher.single = False  # the match came from the cut source alone: run the block again on the full unit
                launcher.restart_timing()
                # (a background search's resumed results came from the cut source too: none is carried over)
                memo, timing = Memo(cache, mode_context(ctx, mode), hashing), {}
                options.perf = timing
                options.tuner = Tuner(pool, launcher, settings, start, count, bool(fixed), reference, mode["batch"] > 1)
                end, best, counts, results = run_block(template, memo, options)
        counts.update(memo.counts(), killed=launcher.killed, shell=launcher.shell,
                      single_function=mode["single"], batch=mode["batch"])
        counts.update(writers_active=pool.writers_at_start, slots=pool.size, slots_reclaimed=pool.reclaimed)
        save_cache(cache)
        if background:  # it is no round: nothing is printed, counted or logged, and the next call collects it
            return background.ended(end, best, memo.blind())
        mine = [r for r in perf_records(compiler) if r.get("ticket") == t["id"] and r.get("kind") == "block"]
        counts.update(call_s=max(call_seconds(called, counts), collect_s), collect_s=collect_s)
        repeat = memo.repeat()  # nothing built and nothing newly scored: no attempt, no trail record, no background search
        rounds = sum(r["by"] == "search" for r in trailed)  # a repeat adds none: it keeps the last counted round's number
        notices = log_block(compiler, block_record(
            t, compiler, timing, counts, memo.counts(), launcher, end, best, latency,
            trailed[-1]["differ_bytes"] if trailed else None, rounds if repeat else rounds + 1, len(mine) + 1, repeat))
    finally:
        pool.close()
        drop_temp(scratch)
    state.mkdir(parents=True, exist_ok=True)
    (state / "template").write_bytes(data)
    (state / "results.jsonl").write_text("".join(json.dumps(r) + "\n" for r in results), encoding="utf-8")
    record_round(t, template, best, results, count=not repeat)
    save_learned(state, learned_weights(searched, results, written))
    winner = None
    if end == "match":
        winner = winner_file(t, template, best["seed"], winner_dirs(t["id"])[0])
    held = ([IDENTITY_NAME] if memo.blind() else []) + ([EMPTY_NAME] if empty_report(best, winner) else [])
    stated = stated_notices(t["id"])  # a notice is in full the first round of the ticket that holds it
    if IDENTITY_NAME in held:
        notices = [IDENTITY_NAME if IDENTITY_NAME in stated else NO_IDENTITY] + notices
    if not repeat:  # a repeat states by the same rule and changes no record
        keep_notices(t["id"], held)
    out = summary(template, end, best, counts, winner, results, history_line(past, category), notices,
                  stop_advice(trail(t["id"])), stated)
    if found:
        out["background"] = found["report"]
    if repeat:
        out["repeat"] = True
    budget = 0 if repeat else start_background(t, end, counts, results, ceiling, settings, pool.id, pool.left)
    if budget:
        out["continues_s"] = budget  # the search goes on in the background this long; the next call reports it
    out["counts"]["call_s"] = call_seconds(called, counts)  # taken again: the summary's covers the work after the record
    print(json.dumps(capped(out)))
    search_call.owed = None
    if not repeat:  # a repeat is no round: the next block's ceiling is measured from the last counted round
        (state / "ended").write_text(str(time.time()), encoding="utf-8")


search_call.owed = None  # the report of the background search the call collected, while no summary has shown it


def search_detail(t, code):
    """Print one candidate of the ticket's last round: a JSON line with its score, then its source."""
    state = search_dir(t["id"])
    if not (state / "template").exists():
        die(f"no template round is kept for {t['id']} on this machine; run search with a template first")
    template = parse_template(source_text((state / "template").read_bytes()))
    vector = template.from_code(code)
    seed = template.seed(vector)
    tried = [json.loads(x) for x in (state / "results.jsonl").read_text(encoding="utf-8").splitlines()]
    hit = next((r for r in tried if r["seed"] == seed), {"result": "not-tried", "differ_bytes": None})
    print(json.dumps({"code": template.code(vector), "result": hit["result"], "differ_bytes": hit["differ_bytes"]}))
    sys.stdout.flush()
    sys.stdout.buffer.write(source_bytes(template.render(vector)))


# ---------- background search ----------
#
# A round whose block ends on a plateau or at the floor leaves a detached process searching the same
# template on, up to the ceiling. Its files are in the ticket's `background/` folder:
#   spawn.json     written by the search that started it: its token, its time budget and when it started
#   pid            the process the search started
#   run.json       written by the background search: its own process id and its scratch folder
#   heartbeat      touched every few seconds while it lives
#   results.jsonl  one line per candidate it tried, written as each comes, so a kill loses none
#   done.json      written as it ends on its own: the end reason, the seed of a match, the error it died of
#   log            its standard output and error, and a line for each step of its life
# The next `search` call for the ticket, `search --stop`, and `release` end it. A search collected
# with nothing tried leaves its log beside the round's files, as `background.log`.

BACKGROUND_MIN_S = 1.0  # a background search is not started for less time than this
BACKGROUND_YIELD_S = 0.05  # how often a background search that waits on a foreground block looks again
BACKGROUND_STOP_S = 10.0  # how long stopping a background search waits for its process to be gone
BACKGROUND_LOG_BYTES = 65536  # how much of a log's end is kept
SYNCHRONIZE = 0x00100000  # the right to wait on a Windows process
JOB_OBJECT_TERMINATE = 0x0008  # the right to end a Windows Job Object opened by name


def background_dir(tid):
    return search_dir(tid) / "background"


def read_json(path):
    """A file's JSON object, or {} when it is missing, half written, or something else."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def read_results(path):
    """The candidate records of a results file, in its order. A damaged line (a write cut short by a kill) is skipped."""
    try:
        lines = Path(path).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        if isinstance(r, dict) and isinstance(r.get("seed"), int) and not isinstance(r["seed"], bool):
            out.append(r)
    return out


def remove_tree(path, seconds=2.0):
    """Remove a folder, again for a short while: a process just killed holds its files a moment longer. True when it is gone."""
    end = time.perf_counter() + seconds
    while os.path.exists(path):
        shutil.rmtree(path, ignore_errors=True)
        if time.perf_counter() >= end:
            break
        time.sleep(0.05)
    return not os.path.exists(path)


def job_name(token):
    return f"decomp-search-{token}"


def own_job(token):
    """On Windows, put this process, and so every process it starts, in a Job Object that kill_background finds by name.

    Returns the job's handle, kept open for the process's life, or None where there is no such job.
    """
    if os.name != "nt":
        return None
    try:
        import ctypes
        k = kernel32()
        k.GetCurrentProcess.restype = ctypes.c_void_p
        job = k.CreateJobObjectW(None, job_name(token))
        if job and not k.AssignProcessToJobObject(job, k.GetCurrentProcess()):
            k.CloseHandle(job)
            job = None
        return job
    except (OSError, AttributeError):
        return None


def process_tree(pids, until):
    """The processes and every descendant of them that the host lists now, on a host with `ps`."""
    children = {}
    for line in run_until(["ps", "-A", "-o", "pid=,ppid="], until).splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            children.setdefault(int(parts[1]), []).append(int(parts[0]))
    tree, todo = [], list(pids)
    while todo:
        pid = todo.pop()
        if pid not in tree:
            tree.append(pid)
            todo.extend(children.get(pid, []))
    return tree


def run_until(command, until):
    """Run a host command no longer than until `until`. Returns its output, or "" when it could not run or ran out of time."""
    try:
        return subprocess.run(command, capture_output=True, text=True, errors="replace",
                              timeout=max(0.5, until - time.perf_counter())).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def process_gone(pid, until):
    """Whether a process has ended. One the host cannot answer for counts as gone: there is nothing to wait for.

    Never by a signal: on Windows the usual "is it alive" signal ends the process.
    """
    if os.name == "nt":
        try:
            import ctypes
            k = kernel32()
            k.OpenProcess.restype = ctypes.c_void_p
            k.OpenProcess.argtypes = [ctypes.c_uint, ctypes.c_int, ctypes.c_uint]
            k.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint]
            handle = k.OpenProcess(SYNCHRONIZE, 0, pid)
            if not handle:
                return True
            ended = k.WaitForSingleObject(handle, 0) == 0
            k.CloseHandle(handle)
            return ended
        except (OSError, AttributeError):
            return True
    state = run_until(["ps", "-o", "stat=", "-p", str(pid)], until).strip()
    return not state or state.startswith("Z")  # a zombie has ended: it only waits to be reaped


def kill_background(token, pids, until, by_job=True):
    """Kill a background search with every descendant, compilers and what they started included.

    On Windows that is its Job Object, or `taskkill /T` when it has not come far enough to have one
    (or when by_job is False). Elsewhere the search leads its own session and each compile its own
    process group, so no one signal reaches them all: the search is stopped first, so that it starts
    nothing more, then its process tree is listed and every group in it killed. No host command it
    runs is waited for past `until`.
    """
    if os.name == "nt":
        job = None
        with contextlib.suppress(OSError, AttributeError):
            import ctypes
            k = kernel32()
            k.OpenJobObjectW.restype = ctypes.c_void_p
            k.OpenJobObjectW.argtypes = [ctypes.c_uint, ctypes.c_int, ctypes.c_wchar_p]
            job = by_job and k.OpenJobObjectW(JOB_OBJECT_TERMINATE, 0, job_name(token))
            if job:
                k.TerminateJobObject(job, 1)
                k.CloseHandle(job)
        if not job:
            for pid in pids:
                run_until(["taskkill", "/T", "/F", "/PID", str(pid)], until)
        return
    for pid in pids:
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGSTOP)
    own = os.getpgid(0)
    for pid in process_tree(pids, until):
        with contextlib.suppress(OSError):
            group = os.getpgid(pid)
            if group != own:
                os.killpg(group, signal.SIGKILL)
        with contextlib.suppress(OSError):
            os.kill(pid, signal.SIGKILL)


def start_background(t, end, counts, results, ceiling, settings, caller, left=None):
    """Leave a detached process searching the round's template on. Returns the seconds it may run, or 0 when none was started.

    One is started when the block ended on a plateau or at its deadline with time left under the
    ceiling and candidates left untried. It inherits no standard handle and, on Windows, starts with
    no console of this one's and in its own process group (elsewhere in its own session): otherwise
    this call, and the shell that ran it, would wait until it ended. `caller` is this call's name in
    the slot pool: the search does not take a heartbeat this call left behind for a foreground block.
    `left` is the line for such a heartbeat, when this call could not remove its own (see SlotPool.close).
    """
    budget = round(ceiling - counts["wall_s"], 1)
    if (not settings["background"] or end not in ("plateau", "deadline") or budget < BACKGROUND_MIN_S
            or len(results) >= counts["space"]):
        return 0
    d, token = background_dir(t["id"]), os.urandom(8).hex()
    if not remove_tree(d):
        return 0
    command = [sys.executable, os.path.abspath(__file__), "search", t["id"], str(search_dir(t["id"]) / "template"),
               "--background", token]
    try:
        d.mkdir(parents=True)
        (d / "heartbeat").write_text(token, encoding="utf-8")
        spawn = {"token": token, "budget_s": budget, "unix": now(), "at": round(time.time(), 2), "writer": caller}
        if left:
            spawn["left"] = left
        (d / "spawn.json").write_text(json.dumps(spawn), encoding="utf-8")
        with (d / "log").open("ab") as log:
            how = dict(cwd=os.getcwd(), stdin=subprocess.DEVNULL, stdout=log, stderr=log, close_fds=True)
            if os.name == "nt":
                # No window rather than no console: with no console at all, each compiler would open its own window.
                flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
                try:  # out of the shell's Job Object where the shell allows it, so the shell's end does not end the search
                    proc = subprocess.Popen(command, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **how)
                except OSError:
                    proc = subprocess.Popen(command, creationflags=flags, **how)
            else:
                proc = subprocess.Popen(command, start_new_session=True, **how)
        (d / "pid").write_text(str(proc.pid), encoding="utf-8")
        proc.returncode = 0  # never waited for: this keeps the interpreter from warning about it
    except OSError:
        return 0
    return budget


class Background:
    """A background search's own side: what it tells the call that collects it, and when it gives up.

    It lives by its heartbeat file, not by a process signal: on Windows the usual "is it alive" signal
    ends the process. It stops by itself when the ticket's spawn.json no longer names it.
    """

    current = None  # the one this process is, once it has started: cmd_search tells it the error it died of

    def __init__(self, t, token):
        self.tid, self.dir, self.token = t["id"], background_dir(t["id"]), token
        spawn = read_json(self.dir / "spawn.json")
        if spawn.get("token") != token:
            die("search --background is set only by this tool, on the search it leaves running")
        self.budget = float(spawn.get("budget_s") or 0)
        self.caller = spawn.get("writer") if isinstance(spawn.get("writer"), str) else None
        self.began, self.waited, self.waiting_on = time.perf_counter(), 0.0, None
        self.lock, self.stopped = threading.Lock(), threading.Event()
        self.known, self.seed, self.until = set(), None, None
        self.block, self.before, self.denied = None, 0, []  # its block; the results it began with; the foreground it waited on when refused a build
        self.end, self.error = "error", "it ended before its block did"  # until `ended` or `died` says how
        self.blind = False  # whether its block had no object identity (see Memo.blind)
        self.whole = False  # whether it waited its whole budget on the foreground and started no build (see ended)
        self.job = own_job(token)
        # Every scratch folder of this process goes under one folder, which the call that kills it removes.
        self.scratch = _TEMP["under"] = temp_dir("background")
        (self.dir / "run.json").write_text(json.dumps({"pid": os.getpid(), "scratch": self.scratch}), encoding="utf-8")
        self.results = (self.dir / "results.jsonl").open("a", encoding="utf-8", newline="\n")
        atexit.register(self.close)
        Background.current = self
        self.say(f"started: process {os.getpid()}, budget {self.budget} s, started by {self.caller}")
        if isinstance(spawn.get("left"), str):
            self.say(f"the call that started this search {spawn['left']}")
        threading.Thread(target=self.heartbeat, args=(search_settings()["slot_heartbeat_s"],), daemon=True).start()

    def say(self, text):
        """Add a line to the log, with the seconds since this process began: what is left to read when it built nothing."""
        with contextlib.suppress(OSError, ValueError):
            print(f"[{time.perf_counter() - self.began:8.2f}] {text}", file=sys.stderr, flush=True)

    def yielding(self, names, seconds):
        """Note the foreground searches a build waits on (said when they change), or with no names the wait's end."""
        with self.lock:
            self.waited += seconds
            if names == self.waiting_on:
                return
            self.waiting_on = names
        self.say(f"waiting on the foreground: {' '.join(names)}" if names else "the foreground is clear: building")

    def heartbeat(self, every):
        beat = self.dir / "heartbeat"
        while not self.stopped.wait(every):
            if read_json(self.dir / "spawn.json").get("token") != self.token:
                self.stopped.set()  # another search has taken this one's place
                self.say("stopping: spawn.json no longer names this search")
                return
            with contextlib.suppress(OSError):
                os.utime(beat)

    def settings(self, settings):
        """The block constants of a background search: it runs for its budget, and no plateau or run of repeats ends it."""
        return dict(settings, deadline_s=max(self.budget, 0.001), plateau_compiles=sys.maxsize, repeat_frac=1.0, budget=0)

    def pool(self, settings):
        return BackgroundPool(settings, self)

    def block_type(self):
        BackgroundBlock.run = self
        return BackgroundBlock

    def resume(self, memo, template):
        """Give the block every result the round already has, so it builds only what is untried.

        Each is put in the Memo as a source seen this round: the block meets it as a repeat.
        """
        for r in read_results(search_dir(self.tid) / "results.jsonl"):
            e = {"r": r.get("result"), "d": r.get("differ_bytes"), "log": ""}
            if r.get("object"):
                e["o"] = r["object"]
                memo.objects.add(r["object"])
            memo.seen[memo.key("src", source_bytes(template.render(template.vector(r["seed"]))))] = e
            self.known.add(r["seed"])
        self.until, self.before = time.perf_counter() + self.budget, len(self.known)
        self.say(f"ready: {len(self.known)} candidates already tried, {self.budget} s from now")

    def over(self):
        """Whether the search's time is up."""
        return self.until is not None and time.perf_counter() >= self.until

    def note(self, seed, code, e):
        """Write one new candidate's result down at once."""
        with self.lock:
            if seed in self.known:
                return
            self.known.add(seed)
            self.results.write(json.dumps({"seed": seed, "code": code, "result": e["r"], "differ_bytes": e["d"],
                                           "object": e.get("o")}) + "\n")
            self.results.flush()

    def ended(self, end, best, blind=False):
        self.end, self.error, self.seed, self.blind = end, None, best.get("seed"), blind
        with self.lock:
            names, tried = list(self.denied), len(self.known) - self.before
        self.whole = bool(end == "deadline" and names and not tried)  # it never had the machine
        if self.whole:
            self.say(f"ended: {end}, waited its whole budget on the foreground: {' '.join(names)}, no build started")
        else:
            self.say(f"ended: {end}, {round(self.waited, 1)} worker-seconds spent waiting on the foreground")

    def died(self, err):
        """Take the error the process is leaving by: the end reason is `error`, and the report holds its text.

        The log gets the line here. The traceback of an error nothing caught follows it, written by
        the interpreter before the process exits (the log is its standard error).
        """
        if isinstance(err, SystemExit):
            if not err.code:
                return
            text = str(getattr(die, "last", None) or f"exit {err.code}")
        else:
            text = f"{type(err).__name__}: {err}"
        self.end, self.error = "error", text
        self.say(f"died of an error: {text}")

    def close(self):
        """Say how the search ended. Runs as the process ends, by any road but a kill."""
        with contextlib.suppress(OSError, ValueError):
            self.results.close()
        if read_json(self.dir / "spawn.json").get("token") == self.token:
            with contextlib.suppress(OSError):
                done = {"end": self.end, "seed": self.seed, "blind": self.blind}
                if self.whole:
                    done["waited_on_foreground"] = True
                if self.error:
                    done["error"] = self.error
                (self.dir / "done.json").write_text(json.dumps(done), encoding="utf-8")
        shutil.rmtree(self.scratch, ignore_errors=True)


class BackgroundBlock(Block):
    """A background search's block: each new result is written down as it comes, and the block ends as `stopped`
    once another search has taken its place."""

    run = None  # the Background it reports to: one per process, set before the block is made

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.run.block = self  # the pool asks it (see late) before a build starts

    def take(self):
        if self.run.stopped.is_set():
            with self.lock:
                self.end = self.end or "stopped"
        return super().take()

    def late(self):
        """As for Block, and also once the search was stopped or its own time is up (a last pass is still built whole)."""
        if self.run.stopped.is_set():
            with self.lock:
                self.end = self.end or "stopped"
        elif self.run.over():
            with self.lock:
                if not self.end and not self.last and not self.last_pass():
                    self.end = "deadline"
        return super().late()

    def record(self, seed, e, *more):
        super().record(seed, e, *more)
        self.run.note(seed, self.template.code(self.template.vector(seed)), e)


class BackgroundPool(SlotPool):
    """The slot pool as a background search uses it: it builds only while no foreground block is running.

    Its name starts with BACKGROUND, so no foreground search counts it as a writer or shares the slots
    with it. Before each build it waits until no foreground search beats. A build it has in hand runs
    to its end, so a foreground block has the slot back within one compile. The call that started it
    is no foreground block: it had left the pool before it started this search, so a heartbeat under
    its name is one it failed to remove, and is not waited on.
    """

    def __init__(self, settings, run):
        super().__init__(settings)
        self.run = run
        self.id = f"{BACKGROUND}{os.getpid()}-{run.token}"
        self.beat = self.dir / f"{self.id}.writer"

    def share(self):
        return self.size  # every slot no foreground block wants

    def foreground(self):
        return [name for name in super().foreground() if name != self.run.caller]

    def recounted(self, writers):
        """A background search yields to every foreground block, so a later writer changes nothing for it."""

    def acquire(self, prefer=0):
        while not (self.closed.is_set() or self.run.stopped.is_set() or self.run.over()):
            names = self.foreground()
            if not names:
                self.run.yielding([], 0)
                break
            self.run.yielding(names, BACKGROUND_YIELD_S)
            time.sleep(BACKGROUND_YIELD_S)
        self.look()
        slot = super().acquire(prefer)
        try:
            self.look()
        except NoBuild:
            self.release(slot)
            raise
        return slot

    def look(self):
        """Refuse a build once the search's time is over or it was stopped: it takes no slot, and its candidate stays untried.

        The block decides (see BackgroundBlock.late), so a last pass is still built whole. A refusal made while
        foreground searches were beating is noted, for the `ended` line (see Background.ended).
        """
        block = self.run.block
        if block is not None and block.late():
            with self.run.lock:
                if self.run.waiting_on:
                    self.run.denied = list(self.run.waiting_on)
            raise NoBuild()


def stop_background(tid):
    """End a ticket's background search now, with every process under it.

    Returns its folder and what the stop saw (for a kept log), or (None, {}) when the ticket has none.
    It is killed only while its heartbeat is fresh and it has not said it is done, so a process
    that has since taken its process id is never touched. The kill is asked for at once, and the
    stop then waits for the process to be gone, so that its results are whole and its files free.
    It waits no longer than BACKGROUND_STOP_S from its start: a process still there then is killed
    once more, by its process tree, and the stop goes on with what the search had written. Its
    slots, its heartbeat in the pool and its scratch folder are cleared away, since a killed search
    cannot do that. A search with no done.json whose process is gone before any kill, or whose
    heartbeat is stale, died: nothing is killed, and what the stop saw says so. What it saw also
    holds the seconds from the search's start to this stop, beside its budget.
    """
    d, began = background_dir(tid), time.perf_counter()
    until = began + BACKGROUND_STOP_S
    spawn = read_json(d / "spawn.json")
    token = spawn.get("token")
    if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]+", token):
        if d.exists():
            remove_tree(d)
        return None, {}
    run, done = read_json(d / "run.json"), read_json(d / "done.json")
    saw = {"spawn": spawn, "run": run, "done": done, "unix": now(), "heartbeat_age_s": None, "killed": False, "died": False,
           "ran_s": None, "budget_s": spawn.get("budget_s")}
    with contextlib.suppress(TypeError, ValueError):  # by the wall clock: it spans processes
        saw["ran_s"] = round(max(0.0, time.time() - float(spawn.get("at", spawn.get("unix")))), 1)
    with contextlib.suppress(OSError):
        saw["heartbeat_age_s"] = round(time.time() - (d / "heartbeat").stat().st_mtime, 1)  # by the wall clock: it spans processes
    if not (d / "done.json").exists():
        age = saw["heartbeat_age_s"]
        if age is not None and age <= search_settings()["slot_stale_s"]:
            pids = [run.get("pid")]
            with contextlib.suppress(OSError, ValueError):
                pids.append(int((d / "pid").read_text(encoding="utf-8")))
            pids = sorted({p for p in pids if isinstance(p, int) and not isinstance(p, bool) and p > 0})
            saw["died"] = all(process_gone(p, until) for p in pids)  # before any kill: it left by itself
            if not saw["died"]:
                kill_background(token, pids, until)
                gone = False
                while not gone:
                    gone = all(process_gone(p, until) for p in pids)
                    if gone or time.perf_counter() >= until:
                        break
                    time.sleep(0.05)
                if not gone:
                    kill_background(token, pids, time.perf_counter() + 2.0, by_job=False)
                saw.update(killed=True, gone=gone, stop_s=round(time.perf_counter() - began, 2))
        else:
            saw["died"] = True
    scratch = run.get("scratch")
    if isinstance(scratch, str) and Path(scratch).name.startswith("background-") and Path(scratch).parent == temp_parent():
        remove_tree(scratch)
    slots = local_dir() / "slots"
    for beat in slots.glob(f"{BACKGROUND}*-{token}.writer"):
        holder = beat.name[:-len(".writer")]
        for slot in slots.glob("*.slot"):
            with contextlib.suppress(OSError, ValueError):
                if slot.read_text(encoding="utf-8") == holder:
                    slot.unlink()
        with contextlib.suppress(OSError):
            beat.unlink()
    saw["foreground"] = sorted(b.name for b in slots.glob("*.writer") if not b.name.startswith(BACKGROUND))
    return d, saw


def discard_background(tid):
    """End a ticket's background search and drop what it found."""
    d, _ = stop_background(tid)
    if d:
        remove_tree(d)


def winner_dirs(tid):
    """Where a ticket's winning sources are kept, in its round state: a round's own, and a collected background search's."""
    return search_dir(tid) / "winner", search_dir(tid) / "winner-background"


def winner_file(t, template, seed, folder):
    """Write a candidate as plain C into folder, in place of the winner kept there, and return the file."""
    remove_tree(folder)
    folder.mkdir(parents=True, exist_ok=True)
    winner = folder / Path(t["source"]).name
    winner.write_bytes(source_bytes(template.render(template.vector(seed))))
    return winner


def keep_log(state, log, saw):
    """Keep the log of a background search that tried nothing, in place of the last kept one. Returns the file, or None.

    It is the evidence for why nothing was built: the search's own lines and any error it died of,
    then one line of what the call that stopped it saw. It stays on this machine, beside the round's files.
    """
    if log and not log.endswith(b"\n"):
        log += b"\n"
    path = state / "background.log"
    try:
        path.write_bytes(log + ("collected: " + json.dumps(saw, sort_keys=True) + "\n").encode("utf-8"))
    except OSError:
        return None
    return path


def background_end(done, saw):
    """The start of a collected search's report: its end reason, with `error` or `overrun` (see collect_background)."""
    if done.get("end"):
        report = {"end": str(done["end"])}
        if done.get("error"):
            report["error"] = str(done["error"])
        return report
    if not saw.get("killed"):
        age = saw.get("heartbeat_age_s")
        beat = "it has no heartbeat" if age is None else f"its heartbeat was {age} s old"
        return {"end": "error", "error": f"the process was gone and left no report: {beat}"}
    try:
        overrun = saw["ran_s"] > float(saw["budget_s"]) + BACKGROUND_STOP_S
    except (TypeError, ValueError):
        overrun = False
    if overrun:
        return {"end": "killed", "overrun": True}
    return {"end": "stopped" if saw.get("gone") else "killed"}


def collect_background(t):
    """Stop the ticket's background search and take in what it found. Returns None when the ticket had none.

    Its results join the kept round's, so `--detail` serves them. The report is what a summary shows
    under `background`: the end reason, how many candidates it tried, and the best of them (the
    fewest differing bytes, then the lowest seed), named in the old template's choices. A match is
    written as a winner and becomes what `verify --template-round` records; it adds no attempt, since
    its round is already counted. The match is the natural one with the lowest seed, or else the
    steered one the search reduced. With a natural match, `summary` is the whole summary to print in
    place of a new round. A search that tried nothing leaves its log (see keep_log), named in the
    report under `log`.

    The end reason of a search that did not end by itself says which of three things happened.
    `stopped`: this call cut it short while it was working. `killed`: it would not go within the
    stop's bound, or it was alive past its budget plus that bound (the report then holds `overrun`).
    `error`: it died, of an error it wrote down (the report's `error` is its text) or with no report
    at all. The report holds `ran_s` and `budget_s`, the seconds from its start to this call and
    the seconds it was given.
    """
    d, saw = stop_background(t["id"])
    if d is None:
        return None
    state = search_dir(t["id"])
    new, done = read_results(d / "results.jsonl"), read_json(d / "done.json")
    log = b""
    with contextlib.suppress(OSError):
        log = (d / "log").read_bytes()[-BACKGROUND_LOG_BYTES:]
    with contextlib.suppress(OSError):
        (d / "spawn.json").unlink()  # first, so that a folder a dying process still holds is not collected twice
    remove_tree(d)
    try:
        template = parse_template(source_text((state / "template").read_bytes()))
    except OSError:
        return None
    merged = {r["seed"]: r for r in read_results(state / "results.jsonl")}
    new = [r for r in new if r["seed"] not in merged and 0 <= r["seed"] < template.space()]
    merged.update((r["seed"], r) for r in new)
    results = [merged[seed] for seed in sorted(merged)]
    if new:
        (state / "results.jsonl").write_text("".join(json.dumps(r) + "\n" for r in results), encoding="utf-8")
    report = background_end(done, saw)
    report["tried"] = len(new)
    if done.get("waited_on_foreground") is True and not new:  # the search never had the machine: its log is kept below
        report["waited_on_foreground"] = True
    for key in ("ran_s", "budget_s"):
        if isinstance(saw.get(key), (int, float)) and not isinstance(saw[key], bool):
            report[key] = saw[key]
    if not new:
        kept = keep_log(state, log, saw)
        if kept:
            report["log"] = str(kept)
    natural = sorted(r["seed"] for r in new
                     if r.get("result") == "bytes-match" and not template.steering(template.vector(r["seed"])))
    seed = natural[0] if natural else None
    if seed is None and report["end"] == "match" and merged.get(done.get("seed"), {}).get("result") == "bytes-match":
        seed = done["seed"]
    scored = [r for r in new if isinstance(r.get("differ_bytes"), int) and r["differ_bytes"] >= 0]
    top = merged[seed] if seed is not None else min(scored, key=lambda r: (r["differ_bytes"], r["seed"]), default=None)
    if top:
        report["best"] = {"code": top.get("code"), "differ_bytes": top.get("differ_bytes")}
    found = {"report": report, "natural": bool(natural), "summary": None}
    if seed is not None:
        best = {"seed": seed, "score": Score("bytes-match", 0, ""), "window": []}
        record_round(t, template, best, results, count=False)
        winner = winner_file(t, template, seed, winner_dirs(t["id"])[1])
        report.update(end="match", natural=bool(natural), winner=str(winner))
        if natural:
            report["discarded"] = "the new template was not searched: the last one already matches with no steering"
            notices = []  # the notice the search's own block held, by the rule of a foreground round (a match holds no empty report)
            if done.get("blind") is True:
                notices = [IDENTITY_NAME if IDENTITY_NAME in stated_notices(t["id"]) else NO_IDENTITY]
            keep_notices(t["id"], [IDENTITY_NAME] if notices else [])
            found["summary"] = summary(template, "match", best, {"space": template.space(), "tried": len(results)},
                                       winner, results, notices=notices)
            found["summary"] = capped({**found["summary"], "background": report})
    return found


def search_stop(t):
    """Stop the ticket's background search and print what it found: {"background": its report, or null}."""
    found = collect_background(t)
    print(json.dumps({"background": found and found["report"]}))


def main():
    global ROOT, CFG
    top = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    if top.returncode != 0:
        die("run inside the decomp project repo")
    ROOT = Path(top.stdout.strip())
    p = argparse.ArgumentParser(prog="decomp.py")
    s = p.add_subparsers(dest="cmd", required=True)
    s.add_parser("doctor").set_defaults(f=cmd_doctor)
    s.add_parser("contract-keys").set_defaults(f=cmd_contract_keys)
    x = s.add_parser("provision"); x.add_argument("--tool"); x.add_argument("--force", action="store_true")
    x.set_defaults(f=cmd_provision)
    s.add_parser("gen-specs").set_defaults(f=cmd_gen_specs)
    s.add_parser("gen-tickets").set_defaults(f=cmd_gen_tickets)
    x = s.add_parser("next"); x.add_argument("--n", type=int, default=3); x.add_argument("--first"); x.add_argument("--reason"); x.set_defaults(f=cmd_next)
    x = s.add_parser("claim"); x.add_argument("id"); x.add_argument("--by", required=True); x.set_defaults(f=cmd_claim)
    x = s.add_parser("unpark"); x.add_argument("id"); x.add_argument("--by", required=True); x.set_defaults(f=cmd_unpark)
    x = s.add_parser("release"); x.add_argument("id"); x.add_argument("--to", default="open")
    x.add_argument("--gap-list", action="store_true"); x.set_defaults(f=cmd_release)
    x = s.add_parser("inventory"); x.add_argument("--redo", action="store_true"); x.set_defaults(f=cmd_inventory)
    x = s.add_parser("disasm"); x.add_argument("id"); x.set_defaults(f=cmd_disasm)
    x = s.add_parser("alternates"); x.add_argument("id"); x.set_defaults(f=cmd_alternates)
    x = s.add_parser("refs"); x.add_argument("function"); x.add_argument("--expect", nargs=3, metavar=("OFFSET", "KIND", "TARGET"))
    x.set_defaults(f=cmd_refs)
    x = s.add_parser("twins"); x.add_argument("id", nargs="?"); x.set_defaults(f=cmd_twins)
    x = s.add_parser("port"); x.add_argument("id", nargs="?"); x.set_defaults(f=cmd_port)
    x = s.add_parser("dossier"); x.add_argument("id"); x.add_argument("--gaps", action="store_true")
    x.set_defaults(f=cmd_dossier)
    x = s.add_parser("check"); x.add_argument("id"); x.add_argument("--category")
    x.add_argument("--force", action="store_true"); x.add_argument("--alternates", action="store_true")
    x.set_defaults(f=cmd_check)
    x = s.add_parser("verify"); x.add_argument("id"); x.add_argument("--model", required=True)
    x.add_argument("--category"); x.add_argument("--branch"); x.add_argument("--template-round", action="store_true")
    x.add_argument("--alternate")
    x.set_defaults(f=cmd_verify)
    x = s.add_parser("audit"); x.add_argument("id"); x.add_argument("verdict", choices=["pass", "fail"])
    x.add_argument("--auditor", required=True); x.add_argument("--note"); x.add_argument("--branch"); x.set_defaults(f=cmd_audit)
    x = s.add_parser("integrate"); x.add_argument("id"); x.add_argument("--branch"); x.set_defaults(f=cmd_integrate)
    x = s.add_parser("revalidate"); x.add_argument("--ref"); x.add_argument("--header"); x.add_argument("--candidate")
    x.add_argument("--judged-for", help=argparse.SUPPRESS)  # set only by this tool, on a candidate's own copy
    x.set_defaults(f=cmd_revalidate)
    x = s.add_parser("note"); x.add_argument("id"); x.add_argument("text", nargs="+"); x.set_defaults(f=cmd_note)
    x = s.add_parser("similar"); x.add_argument("id"); x.add_argument("--n", type=int, default=3); x.set_defaults(f=cmd_similar)
    x = s.add_parser("lock"); x.add_argument("name"); x.add_argument("--by", required=True); x.set_defaults(f=cmd_lock)
    x = s.add_parser("unlock"); x.add_argument("name"); x.set_defaults(f=cmd_unlock)
    x = s.add_parser("search"); x.add_argument("id"); x.add_argument("template", nargs="?")
    x.add_argument("--detail", metavar="CODE"); x.add_argument("--stop", action="store_true")
    x.add_argument("--background", help=argparse.SUPPRESS)  # set only by this tool, on the search it leaves running
    x.set_defaults(f=cmd_search)
    s.add_parser("link").set_defaults(f=cmd_link)
    s.add_parser("report").set_defaults(f=cmd_report)
    s.add_parser("sync").set_defaults(f=cmd_sync)
    a = p.parse_args()
    cfg = ROOT / "decomp.json"
    if cfg.exists():
        CFG = json.loads(cfg.read_text(encoding="utf-8"))
    elif a.cmd in ("doctor", "provision"):  # setup provisions before the rest of the system exists
        CFG = {}
    else:
        die("no decomp.json; run /decomp-setup")
    CFG.setdefault("integration_branch", "main")
    CFG.setdefault("frozen", {"decomp-setup": ["decomp.json", "toolchain.json", "DECOMP.md", "tools"],
                              "decomp-start": ["inventory.json", "expected"]})
    # A bad entry stops every command but the start of a candidate run, which may be the one that repairs it.
    if not (a.cmd == "revalidate" and a.candidate and not a.judged_for):
        for key in PATTERN_KEYS:
            pattern_list(key)
        alternates()
    sweep_temp()
    try:
        a.f(a)
    finally:
        drop_temps()


if __name__ == "__main__":
    main()
