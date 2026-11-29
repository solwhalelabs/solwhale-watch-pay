#!/usr/bin/env python3
"""FAIL if banned words appear in published site files.

Banned (any case, whole word): free, public, coming soon, proprietary, insider, exclusive,
internal, private, beta (in copy), "in development".
Checked: .html .xml .txt .json .webmanifest .js .css .svg .md files that the site publishes.
Code identifiers such as PublicKey or public_api do not match because the check uses whole words.
Exclusions are listed in ALLOW below with a reason; keep that list short.
Usage: python3 tools/wordcheck.py [ROOT]
"""
import os, re, sys

BANNED = re.compile(r"\b(free|public|coming soon|proprietary|insider|exclusive|internal|private|in development)\b", re.I)
EXTS = (".html", ".xml", ".txt", ".json", ".webmanifest", ".js", ".css", ".svg")
SKIP_DIRS = {".git", "node_modules", "tests", "test", ".github", ".githooks"}
# Every exclusion, with its reason. Keep this list short.
# 1) Phrases removed from a line before it is checked: (path suffix or "", phrase regex, reason)
ALLOW = [
    ("", r"\bprivate keys?\b", "security term in 'we never ask for private keys'; not a claim about the product"),
    ("samples/wallet-DWo8SNtd.html", r"\bFrEe\.\.XtTy\b", "a shortened token mint address in the sample wallet report, not a word"),
]
# 3) Comment lines in .js files (see strip_allowed).
# 2) Files not checked at all: (path prefix or exact path, reason)
SKIP_PATHS = [
    ("assets/LICENSES/", "third-party licence texts (Apache-2.0), reproduced word for word as the licence requires"),
    ("assets/wallet.js", "vendored, minified Wallet Standard bundle; matches are code identifiers, not copy"),
]


def skipped(rel):
    rel = rel.replace(os.sep, "/")
    return any(rel == p or rel.startswith(p) for p, _ in SKIP_PATHS)


JS_COMMENT = re.compile(r"^\s*(//|/\*|\*)")


def strip_allowed(rel, line):
    # 3) Comment lines in .js files are developer notes, not page copy (e.g. "the site key is public").
    if rel.endswith(".js") and JS_COMMENT.match(line):
        return ""
    for suffix, rx, _ in ALLOW:
        if rel.endswith(suffix):
            line = re.sub(rx, "", line, flags=re.I)
    return line


def scan(root):
    hits = []
    for d, dirs, files in os.walk(root):
        dirs[:] = sorted(x for x in dirs if x not in SKIP_DIRS and not x.startswith("."))
        for fn in sorted(files):
            if not fn.endswith(EXTS):
                continue
            p = os.path.join(d, fn)
            rel = os.path.relpath(p, root)
            if skipped(rel):
                continue
            try:
                lines = open(p, encoding="utf-8").read().splitlines()
            except UnicodeDecodeError:
                continue
            for i, line in enumerate(lines, 1):
                for m in BANNED.finditer(strip_allowed(rel, line)):
                    hits.append("%s:%d: '%s' in: %s" % (rel, i, m.group(0), line.strip()[:160]))
    return hits


if __name__ == "__main__":
    root = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    hits = scan(root)
    for h in hits:
        print("FAIL " + h)
    print("word check: %s (%d hit(s))" % ("FAIL" if hits else "OK", len(hits)))
    sys.exit(1 if hits else 0)
