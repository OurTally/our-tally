"""Stops web/ from using what our oldest browsers do not know: Chrome 80, Samsung Internet 13, Safari 14, Firefox 79.
One word they do not know stops every script of a page. Needs only Python. Support: https://developer.mozilla.org"""
import re
import sys
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "web"
# Not in all our oldest browsers, but js/old.js fills the gap.
FILLED = {"at": r"\.at\(", "findLastIndex": r"\.findLastIndex\(", "hasOwn": r"Object\.hasOwn\(", "replaceAll": r"\.replaceAll\(",
          "replaceChildren": r"\.replaceChildren\(", "getAnimations": r"\.getAnimations\(", "timeout": r"AbortSignal\.timeout\(",
          "showModal": r"\.showModal\(", "requestSubmit": r"\.requestSubmit\("}
JS = {
    "write x = x ?? y": r"\?\?=|\|\|=|&&=",
    "no await outside a function: use .then()": r"^(?:(?:export )?(?:const|let) .*= )?await\b",
    "no look-behind in a pattern": r"\(\?<[=!]",
    "no private or static parts of a class": r"^\s*static\b|this\.#",
    "no 1_000": r"\b\d+_\d+\b(?![\"'])",
    "add it to js/old.js first": r"structuredClone\(|\.(?:findLast|toSorted|toReversed|toSpliced|checkVisibility|showPicker"
                                 r"|showPopover|scrollIntoViewIfNeeded)\(|Object\.groupBy|Promise\.(?:any|withResolvers)|randomUUID|AbortSignal\.any"
                                 r"|startViewTransition|new URLPattern|\.inert\b",
}
CSS = {
    "write :not(a):not(b)": r":not\([^()]*,",
    "write the selectors out": r"^(?!.*:has\().*:(?:is|where)\(",  # with :has() the rule is an extra for newer browsers anyway
    "give the vh height before the dvh one": r"^(?!.*\d(?:vh|vw)\b.*\d[dsl]vh).*\d[dsl]vh\b",
    "too new": r"@layer|@container|@scope|@starting-style|okl(?:ch|ab)\(|light-dark\(|^\s*&|\bpopover\b",
}


def scripts(path: Path, seen: list[Path]) -> list[Path]:
    """This script and all that it loads."""
    if path not in seen:
        seen.append(path)
        for name in re.findall(r"""^import [^;]*?["'](\.[^"']+)["'];""", path.read_text(), re.MULTILINE):
            scripts((path.parent / name).resolve(), seen)
    return seen


def main() -> None:
    faults, filled = [], (WEB / "js/old.js").read_text()
    for path in sorted([*WEB.rglob("*.js"), *WEB.rglob("*.css")]):
        rules = CSS if path.suffix == ".css" else JS
        if path.name == "old.js" or "text" in path.parts:
            continue
        if path.suffix == ".css" and "color-mix(" in path.read_text() and "@supports not (color:color-mix(" not in path.read_text().replace(": ", ":"):
            faults.append(f"{path.relative_to(WEB)}: color-mix() needs an @supports not rule for older browsers")
        for n, line in enumerate(path.read_text().splitlines(), 1):
            bare = line if path.suffix == ".css" else re.sub(r"(^|\s)//.*", "", line)
            faults += [f"{path.relative_to(WEB)}:{n}: {why}: {line.strip()[:90]}" for why, rule in rules.items() if re.search(rule, bare)]
            if path.suffix == ".js":
                faults += [f"{path.relative_to(WEB)}:{n}: js/old.js has no {name}" for name, rule in FILLED.items() if re.search(rule, bare) and name not in filled]
    for page in sorted((WEB / "pages").glob("*.html")):
        text = page.read_text()
        for entry in re.findall(r'<script type="module" src="/web/([^"]+)"', text):
            needed = {str(p.relative_to(WEB)) for p in scripts(WEB / entry, [])}
            early = set(re.findall(r'rel="modulepreload" href="/web/([^"]+)"', text))
            if "js/old.js" not in needed:
                faults.append(f"pages/{page.name}: {entry} does not load js/old.js")
            if early and early != needed - {"js/common.js"}:  # that one is in shell.html
                faults.append(f"pages/{page.name}: the modulepreload lines should be exactly what {entry} loads: {sorted(early ^ (needed - {'js/common.js'}))}")
    print("\n".join(faults) or "web/ fits our oldest browsers.")
    sys.exit(bool(faults))


if __name__ == "__main__":
    main()
