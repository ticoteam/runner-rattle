"""Read-only diagnostic against an exact Rattle toolchain checkout."""
import bisect
import collections
import json
from pathlib import Path
import re
import subprocess
import sys

from source_tokens import code

PIN = "3237c1496bb7566637d2bacf51c67d8c984d4e56"
TOOL = Path(sys.argv[1]).resolve()
OUT = Path("compatibility")
APP = Path("src")
if subprocess.check_output(["git", "-C", str(TOOL), "rev-parse", "HEAD"], text=True).strip() != PIN:
    raise SystemExit("unexpected toolchain revision")
if not (TOOL / "library/std/src/lib.rt").is_file() or not (TOOL / "library/core/src/lib.rt").is_file():
    raise SystemExit("include the Rattle standard library in this job")
OUT.mkdir(exist_ok=True)

NAME = re.compile(r"\b[A-Za-z_]\w*\b")
FN = re.compile(r"\bfn\s+([A-Za-z_]\w*)\b")
IMPORT_ALIAS = re.compile(r"\buse\s+(?:[a-z_]\w*::)+[a-z_]\w*\s+as\s+([a-z_]\w*)\s*;")
CALL = re.compile(r"(?P<prefix>\.|::)\s*(?P<name>[a-z_]\w*)\s*(?:::\s*<[^(){};]*?>)?\s*\(")
ASSOC = re.compile(r"\b([A-Z]\w*)::([a-z_]\w*)\s*(?:::\s*<[^(){};]*?>)?\s*\(")
MACRO = re.compile(r"\b([A-Za-z_]\w*)\s*!\s*[(\[{]")
DERIVE = re.compile(r"#\s*\[\s*derive\s*\(([^)]*)\)\s*\]")
DECL = re.compile(r"\b(?:struct|trait|enum|type)\s+([A-Z]\w*)")
MODULE = re.compile(r"\bmod\s+([a-z_]\w*)\s*;")
CONCRETE = {
    "File", "OpenOptions", "TcpStream", "TcpListener", "UdpSocket", "SocketAddr",
    "Instant", "SystemTime", "Duration", "Path", "PathBuf", "String", "Vec",
    "VecDeque", "HashMap", "HashSet", "BTreeSet", "BTreeMap", "BufReader",
    "BufWriter", "Cursor", "Mutex", "Arc", "Rc", "Box", "OsStr", "OsString",
}
IMPL = re.compile(r"\bimpl(?:\s*<[^;{}]*?>)?\s+([A-Z]\w*)\b([^;{}]*)\{")
RULES = [
    ("missing-process-launch", r"\b(?:std::)?process::(?:\{[^}]*\b)?(?:Command|Child|Stdio)\b"),
    ("unsupported-macro", r"\b(?:include_bytes|asm|global_asm)\s*!"),
    ("unsupported-abi", r"\b(?:union\s+[A-Za-z_]|static\s+mut\b|core::arch\b)|#\[repr\(packed"),
    ("reserved-word", r"\b(?:fn|struct|enum|mod|let(?:\s+mut)?)\s+(?:requires|ensures|ghost|gen)\b"),
    ("rt-conditional", r"#\s*\[\s*(?:cfg_attr\b|cfg\s*\((?!\s*test\s*\)))|\bcfg\s*!"),
    ("rt-module-path", r"#\s*\[\s*path\s*="),
    ("rust-lock-result", r"\.lock\(\)\s*\.\s*(?:unwrap|expect)\s*\("),
    ("environment-mutation", r"\benv::(?:set_var|remove_var)\s*\("),
    ("unproved-library-api", r"\bBox::new_uninit\s*\(|\.(?:spare_capacity_mut|as_mut_vec)\s*\("),
    ("unsupported-atomic-count", r"\b(?:Rc|Arc)::(?:increment_strong_count|new_cyclic)\s*\("),
]
rules = [(label, re.compile(expr)) for label, expr in RULES]


def files(folder):
    seen = set()
    if not folder.exists():
        return
    for file in sorted(folder.rglob("*")):
        if file.suffix not in (".rt", ".rs"):
            continue
        target = file.resolve()
        if target in seen or not target.is_file() or not target.is_relative_to(TOOL):
            continue
        seen.add(target)
        yield target


def derives(text):
    for block in DERIVE.finditer(text):
        yield from NAME.findall(block[1])


def body_end(text, pos):
    depth = 1
    for hit in re.finditer(r"[{}]", text[pos:]):
        depth += 1 if hit[0] == "{" else -1
        if not depth:
            return pos + hit.start()
    return len(text)


local_fn, local_type, local_macros = set(), set(), set()
application = {}
for file in sorted(APP.rglob("*.rt")):
    text = code(file.read_text(encoding="utf-8"))
    application[file] = text
    local_fn.update(FN.findall(text))
    local_fn.update(IMPORT_ALIAS.findall(text))
    local_type.update(DECL.findall(text))
    local_macros.update(re.findall(r"\bmacro_rules!\s*(\w+)", text))
used = {hit["name"] for text in application.values() for hit in CALL.finditer(text)}
observations = collections.Counter()
words, methods = set(), set()
lib_macro, used_derive, calls_seen, macro_seen = set(), set(), set(), set()
inherent = collections.defaultdict(set)
type_examples = set()
for group in ("library", "compiler", "examples", "tests/dialect"):
    for path in files(TOOL / group):
        try:
            text = code(path.read_text(encoding="utf-8"))
        except (ValueError, UnicodeDecodeError):
            observations["unreadable_sources"] += 1
            continue
        observations[group] += 1
        used_derive.update(derives(text))
        calls_seen.update(match["name"] for match in CALL.finditer(text) if match["name"] in used)
        type_examples.update(ASSOC.findall(text))
        macro_seen.update(MACRO.findall(text))
        if group != "library":
            continue
        methods.update(FN.findall(text))
        words.update(symbol for symbol in NAME.findall(text) if symbol in used)
        lib_macro.update(re.findall(r"\bmacro_rules!\s*(\w+)", text))
        for block in IMPL.finditer(text):
            name, tail = block.groups()
            if name not in CONCRETE or re.search(r"\bfor\b", tail):
                continue
            end = body_end(text, block.end())
            inherent[name].update(FN.findall(text, block.end(), end))

if not application or not observations["library"]:
    raise SystemExit("empty source inventory")
derive_src = TOOL / "compiler/resolve/src/steps/derive.rt"
if derive_src.is_file():
    used_derive.update(re.findall(r"LangItem::(\w+)", derive_src.read_text(encoding="utf-8")))

issues = []
evidence = collections.Counter()
for file, text in application.items():
    lines = [m.start() for m in re.finditer("\n", text)]

    def warn(pos, label, symbol, confidence):
        issues.append(dict(source=file.as_posix(), line=bisect.bisect_left(lines, pos) + 1,
                           category=label, symbol=symbol, confidence=confidence))

    for label, rule in rules:
        for hit in rule.finditer(text):
            warn(hit.start(), label, label, "high")
    for module in MODULE.finditer(text):
        folder = file.parent if file.stem in ("main", "lib", "mod") else file.with_suffix("")
        base = folder / module[1]
        if not any(candidate.is_file() for candidate in
                   (base.with_suffix(".rt"), base.with_suffix(".rs"), base / "mod.rs")):
            warn(module.start(), "module-lookup", module[1], "high")
    for block in DERIVE.finditer(text):
        for derive in NAME.findall(block[1]):
            if derive not in used_derive:
                warn(block.start(), "unseen-derive", derive, "review")
    for hit in CALL.finditer(text):
        method = hit["name"]
        if method in local_fn:
            evidence["local spelling"] += 1
        elif method in methods:
            evidence["library declaration"] += 1
        elif method in words:
            evidence["library mention only"] += 1
            if method not in calls_seen:
                warn(hit.start(), "mention-without-declaration", method, "review")
        elif method in calls_seen:
            evidence["other usage only"] += 1
        else:
            warn(hit.start(), "missing-library-spelling", method, "high")
    for hit in ASSOC.finditer(text):
        receiver, function = hit.groups()
        if receiver in local_type or receiver not in inherent or function in inherent[receiver]:
            continue
        if (receiver, function) in type_examples or function in {"from", "try_from", "default", "from_iter"}:
            continue
        warn(hit.start(), "unseen-associated-item", receiver + "::" + function, "review")
    for hit in MACRO.finditer(text):
        if hit[1] not in {"if", "while", "return", "else", "let"} and hit[1] not in macro_seen | local_macros | lib_macro:
            warn(hit.start(), "unseen-macro", hit[1], "review")

issues.sort(key=lambda r: (r["source"], r["line"], r["category"], r["symbol"]))
counts = collections.Counter((row["confidence"], row["category"], row["symbol"]) for row in issues)
summary = dict(pin=PIN, sources=dict(observations), application_modules=len(application),
               method_evidence=dict(evidence), findings=len(issues),
               unique_findings=[dict(confidence=c, category=k, symbol=n, sites=counts[(c, k, n)])
                                for c, k, n in sorted(counts)], checked_verdict=None)
with (OUT / "findings.jsonl").open("w", encoding="utf-8") as out:
    for issue in issues:
        out.write(json.dumps(issue, sort_keys=True) + "\n")
(OUT / "summary.json").write_text(json.dumps(summary, sort_keys=True, indent=2) + "\n")
print(json.dumps(summary, sort_keys=True))
