"""Mask Rattle and Rust comments and literals, keeping offsets and line numbers."""
import re

# Replace comments and literal contents with spaces without changing offsets.
# This prevents a fixture string containing example Rust from becoming a test.
TOKEN = re.compile(
    r"""//|/\*|(?:br|cr|r)(#{0,255})"|"(?:\\.|[^"\\])*"|'(?:\\(?:x..|u\{[^}]+\}|.)|[^'\\\n])'""",
    re.S,
)
NEST = re.compile(r"/\*|\*/")


def code(text):
    parts = []
    cursor = 0
    while hit := TOKEN.search(text, cursor):
        parts.append(text[cursor:hit.start()])
        end = hit.end()
        if hit[0] == "//":
            end = text.find("\n", end)
            if end < 0:
                end = len(text)
        elif hit[0] == "/*":
            depth = 1
            for item in NEST.finditer(text, end):
                depth += 1 if item[0] == "/*" else -1
                if depth == 0:
                    end = item.end()
                    break
            else:
                raise ValueError("unterminated comment")
        elif hit[1] is not None:
            suffix = '"' + hit[1]
            index = text.find(suffix, end)
            if index < 0:
                raise ValueError("unterminated raw string")
            end = index + len(suffix)
        parts.append(re.sub(r"[^\n]", " ", text[hit.start():end]))
        cursor = end
    parts.append(text[cursor:])
    return "".join(parts)
