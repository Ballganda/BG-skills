# Toolchain signals

Check every signal for the target's format. Record each as present (with the value) or absent. A flag signal that a single function can show is also counted over every bounded function (the whole-image counts of `SKILL.md` step 4), and read with the caution its row carries.

## PE (Windows `.exe`, `.dll`)

| Signal | Where | Tells you |
| --- | --- | --- |
| Machine | COFF header | x86 (`0x14c`), x64 (`0x8664`), ARM64 (`0xaa64`) |
| Linker version | optional header, major.minor | Visual Studio generation (14.x is VS 2015 to 2022; the minor narrows the release). Linker and compiler can differ: confirm the compiler separately |
| OS and subsystem versions | optional header | Minimum OS the toolchain targeted, a rough era |
| Rich header | between the DOS stub and `PE\0\0`, XOR-masked | Every compiler and linker build that touched the file, with object counts per tool. Near proof when present; when stripped, say so |
| Debug directory | data directory 6 | CodeView `RSDS` record: PDB path (build machine paths, project names) and age; POGO record means profile-guided optimisation |
| Debug `feat` record | debug directory, `feat` entry | Build features per object, as counts: C and C++ objects, and objects built with `/GS`, `/sdl`, or guard checks. A non-zero `/GS` count means the security cookie was on for those objects. Caution: it does not say which objects, and not every linker writes it |
| Debug `coffgrp` and POGO records | debug directory, `coffgrp` and POGO entries | `LTCG` in the coffgrp record means the build used link-time code generation (`/GL` with `/LTCG`); `PGU` in the POGO record means a profile-guided update build (`/LTCG:PGUpdate`) |
| Timestamp | COFF header | Build time, unless reproducible builds replaced it with a hash |
| Imports | import table | Runtime DLL name and version (`msvcr71`, `msvcr80`, `msvcr90`, `msvcr100`, `vcruntime140`); none means the runtime is statically linked |
| Load config | data directory 10 | Security cookie address (`/GS`), CFG table (`/guard:cf`), the structure's size (grows with toolchain versions) |
| SafeSEH table | load config, SEH handler table (32-bit only) | Present means the image was linked with `/SAFESEH`; absent means it was not, or it has no SEH handlers |
| Exception handling | `.pdata` (x64), handler names in code | `__CxxFrameHandler3` versus `__CxxFrameHandler4` (VS 2019 and later default on x64); `/EHsc` versus `/EHa` |
| Unwind and exception data per function | x64: `.pdata` entry and the handler flags of its `UNWIND_INFO`; x86: a prologue that registers a handler at `fs:[0]` | The share of functions with exception handling, and where it sits. Caution: on x64 every function that calls or moves the stack has an unwind entry whatever the exception flag, so count handlers, not entries. A function with nothing to unwind or catch needs no handler under any exception model |
| Stack check per function | code: the security cookie stored in the prologue and checked before return | Where `/GS` was on. Caution: only functions with local buffers or similar get the check, so a low share does not show it was off. Compare with the share a candidate emits. A static runtime brings its own checked functions |
| Frame pointer per function | prologue: `push ebp; mov ebp, esp`, or the frame register of the x64 `UNWIND_INFO` | Where frame pointers were kept or omitted. Caution: a variable stack allocation, stack realignment, or exception handling can force a frame pointer under omission, and hand-written runtime assembly follows no flag |
| FuncInfo EH flags | FuncInfo structures (`__ehfuncinfo$...`) | The `EHFlags` bit for synchronous exceptions only (value 1): set under `/EHsc`, clear under `/EHa`. Check the bit against a known `/EHa` and a known `/EHsc` object before you trust it |
| RTTI | `.rdata` strings `.?AV<name>@@` | Class names, so struct and class work later has anchors |
| Assert and log strings | `.rdata` | Source file paths and names: evidence for unit boundaries |
| Runtime functions | code | `__security_check_cookie`, `__chkstk`, `_RTC_*` (debug runtime checks, `/RTC`), `__guard_check_icall_fptr` |
| Prologue shape | code | `push ebp; mov ebp, esp` everywhere suggests no `/Oy`; mixed suggests `/O2` with frame pointer omission; hot-patch `mov edi, edi` means `/hotpatch` |
| Instruction set | code | `/arch:SSE` (SSE1 scalar single with x87 doubles) shows `movss` and `addss` with doubles still on x87 (`fld` and `fstp` on qwords); SSE2 shows scalar double ops (`movsd`, `mulsd`); IA32 shows no SSE float ops at all. `rep movs` versus unrolled copies (`/O1` versus `/O2`) |
| Padding and `mov edi, edi` | padding between functions, function prologues | A split between user code and runtime: count each pattern per region. User objects and the static runtime often differ here, so use the split to separate the regions, not as a version signal |
| Vendor signature over Rich header | where the Rich header should sit | A vendor signature blob (protector or packer tag) can overwrite the Rich header. A missing Rich header does not prove Microsoft tools did not build the file: check for the blob first |
| Cross-function signals | code | Calls with non-standard conventions or arguments in odd registers, and inlining across what look like different units, suggest whole-program optimisation (`/GL`, `/LTCG`): flag it, it changes how matching works |

## ELF (Linux, many consoles)

| Signal | Where | Tells you |
| --- | --- | --- |
| `.comment` section | strings | `GCC: (...) <version>`, `clang version <version>`, one per contributing compiler |
| `.note.gnu.build-id`, `.note.ABI-tag` | notes | Build id, target ABI |
| `.gnu.version_r` | version needs | Minimum glibc and libstdc++ versions: an era |
| `.debug_*` | DWARF | `DW_AT_producer` holds the exact compiler and often the flags |
| Recorded switches | `.GCC.command.line`, `.gnu.build.attributes` notes | Build features per object: the switches, or settings such as stack protection and optimisation level by address range. Caution: written only when the build asked for them, so absence says nothing, and merged records may not say which object is which |
| Symbols | `.symtab`, `.dynsym` | Function names, mangling scheme |
| Unwind and exception data per function | `.eh_frame` entries, `.gcc_except_table` | The share of functions with unwind data, and of those with exception landing pads. Caution: unwind entries are often emitted for plain C too, so they do not show exceptions were on; a function with nothing to unwind has no landing pad under any setting |
| Stack check per function | code: a call to `__stack_chk_fail` | Where stack protection was on. Caution: all but the `-fstack-protector-all` level check only functions with buffers or addressed locals, so a low share does not show it was off |
| Frame pointer per function | prologue | Where frame pointers were kept or omitted. Caution: a variable stack allocation or stack realignment forces one under omission, and hand-written assembly follows no flag |
| Code idioms | code | `endbr64` (`-fcf-protection`), `__stack_chk_fail` (`-fstack-protector`), frame pointer use, `-fPIC` thunks |

## Other formats

Mach-O: `LC_BUILD_VERSION` and `LC_VERSION_MIN_*` (SDK and tool versions), `__LINKEDIT` signature. Console and embedded formats: identify the format first, then look for compiler strings, runtime library signatures, and the SDK's known linker map patterns. The whole-image counts apply to every format: exception or unwind data, stack check, and frame pointer per function, plus any record the format has of build features per object. When a format is not covered here, record that and research it from primary sources.
