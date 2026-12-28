"""Compare masking with an independent plain search. Invented labels only.
Failures name the case and never print a label or the text around it."""
import base64
import json
from pathlib import Path
import random
import subprocess
import sys
import tempfile
from urllib.parse import quote, quote_plus

MASK = "••••"


def check(ok, why):
    if not ok:
        raise AssertionError(why)


def run(exe, root, batch):
    lines = "".join(json.dumps(dict(req, op="redact", state_dir=root)) + "\n" for req in batch)
    proc = subprocess.run([exe, "--flight"], input=lines, text=True, capture_output=True,
                          cwd=root, timeout=120, env=dict(HOME=root, TICO_FLIGHT_RECORDER="0"))
    check(proc.returncode == 0, "flight process failed")
    rows = [json.loads(line) for line in proc.stdout.splitlines()]
    check(len(rows) == len(batch), "flight process lost a response")
    return rows


def escaped(char, upper):
    raw = char.encode("utf-16-be")
    words = [raw[i:i + 2].hex() for i in range(0, len(raw), 2)]
    return "".join("\\u" + (word.upper() if upper else word) for word in words)


def spellings(value):
    found = {value, quote(value, safe=""), quote_plus(value)}
    for encoding in ("utf-16-le", "utf-16-be"):
        raw = value.encode(encoding)
        found |= {raw.decode("latin-1"), raw.decode("utf-8", "replace")}
    for encode in (base64.b64encode, base64.urlsafe_b64encode):
        text = encode(value.encode()).decode()
        found |= {text, text.rstrip("=")}
    names = {'"': '\\"', "\\": "\\\\", "\n": "\\n", "\r": "\\r", "\t": "\\t"}
    for upper in (False, True):
        found.add("".join(escaped(c, upper) for c in value))
        for ascii_only in (False, True):
            for short in (False, True):
                table = dict(names, **({"\b": "\\b", "\f": "\\f"} if short else {}))
                text = "".join(table.get(c) or (escaped(c, upper) if ord(c) < 32 or
                               (ascii_only and ord(c) > 127) else c) for c in value)
                found |= {text, text.replace("/", "\\/")}
    return found


def masked(text, values):
    """Mark every character of every occurrence, joining only real overlaps."""
    spans = []
    for form in set().union(*map(spellings, values)):
        at = text.find(form)
        while at >= 0:
            spans.append((at, at + len(form)))
            at = text.find(form, at + 1)
    out, cursor, end = [], 0, 0
    for start, stop in sorted(spans):
        if start < end:
            end = max(end, stop)
        else:
            out.extend([text[cursor:start], MASK])
            end = stop
        cursor = end
    return "".join(out) + text[cursor:]


def compare(exe, root, cases, why):
    results = run(exe, root, [dict(values=values, text=text) for values, text in cases])
    for index, ((values, text), result) in enumerate(zip(cases, results)):
        check(result == masked(text, values), f"{why}, case {index}")


def test_mixtures(exe, root):
    rng = random.Random(4691)
    cases = []
    for _ in range(120):
        # A shared stem makes labels begin, contain and overlap one another.
        stem = "".join(rng.choice("ab/+é🌲\"\\\b\x1b ") for _ in range(12))
        values = []
        for _ in range(rng.randint(1, 5)):
            at = rng.randrange(4)
            values.append("q" + stem[at:at + rng.randint(4, 8)] + "".join(rng.choice("xyz") for _ in range(4)) + "wv")
        forms = [form for value in values for form in sorted(spellings(value))]
        parts = []
        for _ in range(16):
            form = rng.choice(forms)
            parts.append(form[rng.choice((0, 0, 0, 1)):len(form) - rng.choice((0, 0, 0, 1, 2))])
            parts.append("".join(rng.choice("abqxé🌲\\") for _ in range(rng.randrange(3))))
        cases.append((values, "".join(parts)))
    check(any(masked(text, values) != text for values, text in cases), "mixtures held no labels")
    compare(exe, root, cases, "mixed spellings")
    print("PASS mixed and overlapping spellings match a plain search")


def test_common_beginnings(exe, root):
    body = "aB3_xY9-" * 244
    labels = [f"synthetic-label-with-a-long-common-beginning.{i:04}{body}" for i in range(20)]
    near = labels[1][:-1]
    text = f"{labels[1]}{labels[0]} {labels[19]} {near} {json.dumps(labels[18])}"
    results = run(exe, root, [dict(values=labels[:19], text=text)])
    check(results == [f"{MASK}{MASK} {labels[19]} {near} \"{MASK}\""], "long labels that begin alike")
    print("PASS long labels that begin alike are masked whole and near misses stay")


def test_repetition(exe, root):
    # Each place in this text nearly matches a long label, which exhausts the
    # comparison allowance. The linear search must give the same answer.
    label = "ab" * 1000 + "c"
    filler = "ab" * 20000
    cases = [([label], filler), ([label], filler + "c tail"), ([label, "bc-fixture"], filler + "c-fixture"),
             ([label], "é" + filler + "d" + label + "🌲"), (["xyz" * 40], "xyz" * 4000 + "xy")]
    compare(exe, root, cases, "repetitive text")
    print("PASS repetitive text is masked in full after the fallback")


def test_small_inputs(exe, root):
    login = dict(synthetic_login_masks=["pw12", "aaaa"], synthetic_code_masks=["056088"])
    results = run(exe, root, [
        dict(login, text=""), dict(login, text="pw1"), dict(login, text="pw12"),
        dict(login, text="aaaaaa aaa"), dict(login, text="056088 10560881 pw12056088"),
        dict(text="pw12 056088"),
    ])
    check(results == ["", "pw1", MASK, f"{MASK} aaa", f"{MASK} 10560881 {MASK}{MASK}", "pw12 056088"],
          "short labels and codes")
    print("PASS short labels, codes and empty text")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as root:
        binary = str(Path(sys.argv[1]).resolve())
        test_mixtures(binary, root)
        test_common_beginnings(binary, root)
        test_repetition(binary, root)
        test_small_inputs(binary, root)
