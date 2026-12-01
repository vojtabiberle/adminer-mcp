"""Print the markup skeleton of recorded fixtures, for a diff between Adminer versions.

Usage: uv run python tests/fixtures/structure.py <fixtures dir> <output dir>

For every HTML file, the elements inside #content are written one per line as
`tag.class#id`, indented by depth, without text, tokens, times or numbers in ids. The
canary workflow diffs the skeleton of the pinned and the new version (RFC-0003): the parser
tests decide whether a change matters, the diff shows where to look.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

from selectolax.lexbor import LexborHTMLParser, LexborNode

_DIGITS = re.compile(r"\d+")


def skeleton(node: LexborNode, depth: int, lines: list[str]) -> None:
    child = node.child
    while child is not None:
        if child.tag not in ("-text", "-comment", None):
            classes = ".".join(sorted((child.attributes.get("class") or "").split()))
            node_id = _DIGITS.sub("N", child.attributes.get("id") or "")
            label = (
                child.tag + (f".{classes}" if classes else "") + (f"#{node_id}" if node_id else "")
            )
            lines.append("  " * depth + label)
            skeleton(child, depth + 1, lines)
        child = child.next


def main(source: Path, target: Path) -> int:
    for html_file in sorted(source.rglob("*.html")):
        tree = LexborHTMLParser(html_file.read_text(encoding="utf-8"))
        root = tree.css_first("#content") or tree.body
        lines: list[str] = []
        if root is not None:
            skeleton(root, 0, lines)
        out = target / html_file.relative_to(source).with_suffix(".txt")
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]), Path(sys.argv[2])))
