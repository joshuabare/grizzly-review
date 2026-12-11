"""Work out which lines of a PR can carry an inline review comment.

GitHub only accepts inline comments on lines that appear in the PR's diff:
added lines and the unchanged context lines around them, on the new
("RIGHT") side. A comment on any other line makes GitHub reject the whole
review with a 422, so every inline comment is checked against this first.
"""

import re

_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def commentable_lines(patch: str) -> set[int]:
    """New-file line numbers of added and context lines in a unified-diff patch."""
    lines: set[int] = set()
    new_line: int | None = None
    for raw in patch.split("\n"):
        hunk = _HUNK.match(raw)
        if hunk:
            new_line = int(hunk.group(1))
            continue
        if new_line is None:
            continue
        if raw.startswith("+") or raw.startswith(" "):
            lines.add(new_line)
            new_line += 1
        # "-" lines exist only on the old side; "\" is "No newline at end of file".
    return lines


def number_patch(patch: str) -> str:
    """Prefix each added/context line with its new-file line number (e.g. ``L12 +x = 1``),
    so the model can point findings at exact lines."""
    out: list[str] = []
    new_line: int | None = None
    for raw in patch.split("\n"):
        hunk = _HUNK.match(raw)
        if hunk:
            new_line = int(hunk.group(1))
            out.append(raw)
            continue
        if new_line is not None and (raw.startswith("+") or raw.startswith(" ")):
            out.append(f"L{new_line} {raw}")
            new_line += 1
        else:
            out.append(f"     {raw}")
    return "\n".join(out)
