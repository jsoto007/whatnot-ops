#!/usr/bin/env python3
"""Generate platform token files from a design system's tokens.json.

Copy this file into the project (scripts/design_tokens.py) and set the
outputs once in tokens.json under "outputs", for example:

    "outputs": [
      {"kind": "css", "path": "webapp/src/tokens.css", "prefix": "ds"},
      {"kind": "ts",  "path": "mobile/src/theme/tokens.ts"}
    ]

    python3 scripts/design_tokens.py          # regenerate every output
    python3 scripts/design_tokens.py --check  # exit 1 if any output is stale

The source defaults to docs/design-system/tokens.json; pass --source to change it.
"""

from __future__ import annotations

import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE = "docs/design-system/tokens.json"
SKIP = {"name", "version", "color", "type", "outputs", "meta"}


def families(tokens: dict):
    """Every family except colour and type: spacing, radius, shadow, and any the project adds."""
    for key, value in tokens.items():
        if key not in SKIP and isinstance(value, dict) and "tokens" in value:
            yield key, value["tokens"]


def theme_ids(tokens: dict) -> list[str]:
    return [theme["id"] for theme in tokens["color"].get("themes", [{"id": "light"}])]


def colour(token: dict, theme: str, first: str) -> str:
    value = token["value"]
    if isinstance(value, str):
        return value
    return value.get(theme, value[first])


def render_css(tokens: dict, source: str, prefix: str) -> str:
    themes = theme_ids(tokens)
    first = themes[0]
    p = f"--{prefix}-" if prefix else "--"
    out = [f"/* Generated from {source} by scripts/design_tokens.py. Do not edit by hand. */", "", ":root {"]
    for token in tokens["color"]["tokens"]:
        out.append(f"  {p}{token['name']}: {colour(token, first, first)};")
    for _, items in families(tokens):
        for token in items:
            out.append(f"  {p}{token['name']}: {token['value']};")
    for name, stack in tokens["type"].get("families", {}).items():
        out.append(f"  {p}font-{name}: {stack};")
    for group in tokens["type"].get("groups", []):
        family = group.get("family", "sans")
        for style in group["styles"]:
            # The `font` shorthand: weight size/line-height family.
            out.append(
                f"  {p}type-{style['name']}: {style['fontWeight']} "
                f"{style['fontSize']}/{style['lineHeight']} var({p}font-{family});"
            )
            # The size alone, for a rule that keeps its own weight and line height.
            out.append(f"  {p}type-{style['name']}-size: {style['fontSize']};")
    out.append("}")
    for theme in themes[1:]:
        changed = [
            f"{p}{t['name']}: {colour(t, theme, first)};"
            for t in tokens["color"]["tokens"]
            if colour(t, theme, first) != colour(t, first, first)
        ]
        if not changed:
            continue
        # The system setting applies unless the page pins the first theme; an explicit choice always wins.
        out += ["", f"@media (prefers-color-scheme: {theme}) {{", f'  :root:not([data-theme="{first}"]) {{']
        out += [f"    {line}" for line in changed] + ["  }", "}", "", f':root[data-theme="{theme}"] {{']
        out += [f"  {line}" for line in changed] + ["}"]
    return "\n".join(out) + "\n"


def render_ts(tokens: dict, source: str) -> str:
    themes = theme_ids(tokens)
    first = themes[0]
    data = {
        "color": {th: {t["name"]: colour(t, th, first) for t in tokens["color"]["tokens"]} for th in themes},
        **{key: {t["name"]: t["value"] for t in items} for key, items in families(tokens)},
        "font": tokens["type"].get("families", {}),
        "type": {
            s["name"]: {k: s[k] for k in ("fontSize", "lineHeight", "fontWeight") if k in s}
            for g in tokens["type"].get("groups", [])
            for s in g["styles"]
        },
    }
    body = json.dumps(data, indent=2)
    return f"// Generated from {source} by scripts/design_tokens.py. Do not edit by hand.\n\nexport const tokens = {body} as const;\n"


def main(argv: list[str]) -> int:
    source = argv[argv.index("--source") + 1] if "--source" in argv else DEFAULT_SOURCE
    tokens = json.loads((ROOT / source).read_text())
    outputs = tokens.get("outputs", [])
    if not outputs:
        print(f'{source} has no "outputs" list; nothing to generate.', file=sys.stderr)
        return 1
    stale = []
    for output in outputs:
        if output["kind"] == "css":
            text = render_css(tokens, source, output.get("prefix", "ds"))
        elif output["kind"] == "ts":
            text = render_ts(tokens, source)
        else:
            print(f"Unknown output kind: {output['kind']}", file=sys.stderr)
            return 1
        target = ROOT / output["path"]
        if "--check" in argv:
            if not target.is_file() or target.read_text() != text:
                stale.append(output["path"])
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
    if stale:
        print("Out of date: " + ", ".join(stale) + ". Run python3 scripts/design_tokens.py", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
