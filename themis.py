#!/usr/bin/env python3
"""Themis: mechanical "for X use Y" reuse check for any git repository. Stdlib only.

  themis.py --changed --base origin/main --head <sha>   # CI: only lines ADDED; exit 1 on any
  themis.py --full --out report.md                      # audit: counts per rule, whole tree

Rules live in the project's catalog (default <root>/themis.json). Existing
violations never fail a PR (ratchet): cleanup cards own them. File contents
come from the HEAD tree (never the checkout), every added line is checked as-is (no comment
heuristics; `themis-ignore: <reason>` skips one line), and any
input that cannot be read or decoded fails closed (exit 2).
"""
import argparse
import json
import os
import re
import subprocess
import sys
from collections import defaultdict

SKIP_LINE = re.compile(r"^(import\b|export .* from\b)")


class DoctrineError(Exception):
    """Unreadable or undecodable input: the run fails closed."""


def glob_re(pat):
    out, i = "", 0
    while i < len(pat):
        if pat.startswith("**/", i):
            out += "(?:.*/)?"; i += 3
        elif pat.startswith("**", i):
            out += ".*"; i += 2
        elif pat[i] == "*":
            out += "[^/]*"; i += 1
        else:
            out += re.escape(pat[i]); i += 1
    return re.compile("^" + out + "$")


def matches(path, pats):
    return any(glob_re(p).match(path) for p in pats)


def load_catalog(path):
    """The project catalog; `roots` and `extensions` default to src and .ts/.tsx."""
    try:
        with open(path, encoding="utf-8") as fh:
            cat = json.load(fh)
    except (OSError, ValueError) as exc:
        raise DoctrineError(f"cannot load catalog {path}: {exc}")
    cat["roots"] = tuple(cat.get("roots", ["src"]))
    cat["extensions"] = tuple(cat.get("extensions", [".ts", ".tsx"]))
    return cat


IGNORE = re.compile(r"themis-ignore(?P<colon>:\s*(?P<reason>\S.*))?")
IGNORE_RULE = "themis-ignore"
IGNORE_MSG = "themis-ignore needs a reason: write `themis-ignore: <why>`."
COMMENT_LEAD = ("//", "/*", "*")  # only decides which lines count for duplicate windows


def has_reasoned_ignore(line):
    m = IGNORE.search(line)
    return bool(m and m.group("reason"))


def check_lines(path, lines, catalog, only=None):
    """(line_no, rule_id, message) for regex rules. `only` limits to those line numbers.
    Every line is checked as-is; `themis-ignore: <reason>` skips it, a bare one is itself a violation."""
    if matches(path, catalog["exclude"]):
        return []
    rules = [(r, re.compile(r["regex"])) for r in catalog["rules"]
             if matches(path, r["globs"]) and not matches(path, r["allow"])]
    found = []
    for n, line in enumerate(lines, 1):
        if only is not None and n not in only:
            continue
        if IGNORE.search(line):
            if not has_reasoned_ignore(line):
                found.append((n, IGNORE_RULE, IGNORE_MSG))
            continue
        for rule, rx in rules:
            if rx.search(line):
                found.append((n, rule["id"], rule["message"]))
    return found


def ignored_lines(path, lines, catalog):
    """Line numbers skipped through a reasoned themis-ignore (shown by --full)."""
    if matches(path, catalog["exclude"]) or not matches(path, [r + "/**" for r in catalog["roots"]]):
        return []
    return [n for n, line in enumerate(lines, 1) if has_reasoned_ignore(line)]


def significant(lines):
    """[(line_no, normalized)] for non-blank, non-import lines that do not start like a comment."""
    out = []
    for n, raw in enumerate(lines, 1):
        s = " ".join(raw.split())
        if len(s) >= 4 and not SKIP_LINE.match(s) and not s.startswith(COMMENT_LEAD):
            out.append((n, s))
    return out


def dup_candidates(path, catalog):
    return matches(path, catalog["duplicate"]["globs"]) and not matches(path, catalog["exclude"])


def build_index(files, catalog):
    """window hash -> files containing it; per_file[path] = (significant lines, window hashes)."""
    k = catalog["min_duplicate_lines"]
    index, per_file = defaultdict(set), {}
    for path, lines in files.items():
        if not dup_candidates(path, catalog):
            continue
        sig = significant(lines)
        hashes = [hash("\n".join(s for _, s in sig[i:i + k])) for i in range(len(sig) - k + 1)]
        for h in hashes:
            index[h].add(path)
        per_file[path] = (sig, hashes)
    return index, per_file


def duplicates(path, index, per_file, catalog, only=None):
    """(first_line, other_file) once per other file. With `only`, the window must contain an
    ADDED significant line, so touching a comment or blank inside an old duplicate is silent."""
    k = catalog["min_duplicate_lines"]
    sig, hashes = per_file.get(path, ([], []))
    seen, out = set(), []
    for i, h in enumerate(hashes):
        others = index[h] - {path}
        if not others:
            continue
        window = [n for n, _ in sig[i:i + k]]
        if only is not None and not any(n in only for n in window):
            continue
        for o in sorted(others):
            if o not in seen:
                seen.add(o)
                out.append((window[0], o))
    return out


def git_lines(text):
    """Split like Git counts lines: on LF only (never \\v, \\f, \\x85, U+2028...), CR of CRLF dropped."""
    lines = [line[:-1] if line.endswith("\r") else line for line in text.split("\n")]
    if lines and lines[-1] == "":
        lines.pop()
    return lines


def decode(data, label):
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise DoctrineError(f"cannot decode {label} as UTF-8")
    if "\0" in text:
        raise DoctrineError(f"{label} contains a NUL byte; cannot verify it")
    return git_lines(text)


def read_tree(root, catalog):
    """Working-tree files (full audit); any unreadable input fails closed."""
    def walk_error(exc):
        raise DoctrineError(f"cannot read {exc.filename}: {exc.strerror}")

    files = {}
    for base in catalog["roots"]:
        top = os.path.join(root, base)
        if not os.path.isdir(top):
            raise DoctrineError(f"{top} is not a directory")
        for d, _, names in os.walk(top, onerror=walk_error):
            for name in names:
                if name.endswith(catalog["extensions"]):
                    full = os.path.join(d, name)
                    rel = os.path.relpath(full, root).replace(os.sep, "/")
                    try:
                        with open(full, "rb") as fh:
                            files[rel] = decode(fh.read(), rel)
                    except OSError as exc:
                        raise DoctrineError(f"cannot read {rel}: {exc.strerror}")
    return files


def git(args, root, text=False):
    try:
        res = subprocess.run(["git", *args], cwd=root, capture_output=True, check=True)
    except (subprocess.CalledProcessError, OSError) as exc:
        raise DoctrineError(f"git {' '.join(args[:3])} failed: {exc}")
    return res.stdout.decode("utf-8", "replace") if text else res.stdout


def split_z(data):
    try:
        return [p.decode("utf-8") for p in data.split(b"\0") if p]
    except UnicodeDecodeError:
        raise DoctrineError("a changed path is not valid UTF-8")


def read_tree_at(head, root, catalog):
    """Files of the HEAD tree via one `git cat-file --batch`; any undecodable file fails closed."""
    paths = [p for p in split_z(git(["ls-tree", "-r", "-z", "--name-only", head, "--", *catalog["roots"]], root))
             if p.endswith(catalog["extensions"])]
    if any("\n" in p for p in paths):
        raise DoctrineError("a path contains a newline")
    proc = subprocess.Popen(["git", "cat-file", "--batch"], cwd=root, stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE)
    files = {}
    try:
        for p in paths:
            proc.stdin.write(f"{head}:{p}\n".encode("utf-8")); proc.stdin.flush()
            header = proc.stdout.readline().split()
            if len(header) != 3 or header[1] != b"blob":
                raise DoctrineError(f"cannot read {p} at {head}")
            data = proc.stdout.read(int(header[2]) + 1)[:-1]
            files[p] = decode(data, p)
    finally:
        proc.stdin.close(); proc.stdout.close(); proc.wait()
    return files


def changed_paths(base, head, root, catalog):
    """[(old_path, new_path)] for added, modified and renamed .ts/.tsx files (old == new unless renamed)."""
    tokens = split_z(git(["diff", "--name-status", "-z", "-M", "--diff-filter=AMR", f"{base}...{head}",
                          "--", *catalog["roots"]], root))
    out, i = [], 0
    while i < len(tokens):
        status = tokens[i]
        width = 3 if status[0] in "RC" else 2
        if i + width > len(tokens):
            raise DoctrineError("truncated git name-status output")
        old, new = tokens[i + 1], tokens[i + width - 1]
        if new.endswith(catalog["extensions"]):
            out.append((old, new))
        i += width
    return out


def added_lines(base, head, root, old, new):
    """Head-side line numbers really added to `new`; a pure rename adds none."""
    specs = [f":(literal){new}"] + ([f":(literal){old}"] if old != new else [])
    out = git(["diff", "--text", "-U0", "--no-color", "-M", f"{base}...{head}", "--", *specs], root, text=True)
    nums, in_hunk = set(), False
    for line in out.split("\n"):  # LF only: a content line may hold \v, \f, U+2028...
        if line.startswith("diff --git "):
            in_hunk = False
        elif line.startswith("@@"):
            in_hunk = True
            m = re.search(r"\+(\d+)(?:,(\d+))?", line)
            start, count = int(m.group(1)), int(m.group(2) if m.group(2) is not None else 1)
            nums.update(range(start, start + count))
        elif not in_hunk and (line == "GIT binary patch" or (line.startswith("Binary files ") and line.endswith(" differ"))):
            raise DoctrineError(f"{new} is reported as binary by git; cannot check it")
    return nums


def run_changed(base, head, root, catalog):
    paths = changed_paths(base, head, root, catalog)
    files = read_tree_at(head, root, catalog)
    index, per_file = build_index(files, catalog)
    dup = catalog["duplicate"]
    problems = []
    for old, path in sorted(paths, key=lambda p: p[1]):
        if path not in files:
            raise DoctrineError(f"{path} is in the diff but not in {head}")
        nums = added_lines(base, head, root, old, path)
        for n, rid, msg in check_lines(path, files[path], catalog, nums):
            problems.append(f"{path}:{n}: [{rid}] {msg}")
        for n, other in duplicates(path, index, per_file, catalog, nums):
            problems.append(f"{path}:{n}: [{dup['id']}] {dup['message']} (same block in {other})")
    return problems


def run_full(root, catalog):
    """({rule id: sites}, [ignored sites])."""
    files = read_tree(root, catalog)
    hits, ignored = defaultdict(list), []
    for path, lines in sorted(files.items()):
        for n, rid, _ in check_lines(path, lines, catalog):
            hits[rid].append(f"{path}:{n}")
        ignored += [f"{path}:{n}: {lines[n - 1].strip()}" for n in ignored_lines(path, lines, catalog)]
    index, per_file = build_index(files, catalog)
    for path in sorted(per_file):
        for n, other in duplicates(path, index, per_file, catalog):
            hits[catalog["duplicate"]["id"]].append(f"{path}:{n} (also {other})")
    return hits, ignored


def report(hits, ignored, catalog):
    rules = catalog["rules"] + [catalog["duplicate"], {"id": IGNORE_RULE, "message": IGNORE_MSG}]
    rows = ["# Themis full audit", "", "| Rule | Violations | Use instead |", "|---|---|---|"]
    for r in rules:
        rows.append(f"| {r['id']} | {len(hits.get(r['id'], []))} | {r['message']} |")
    rows.append(f"| reasoned ignores (skipped) | {len(ignored)} | Each skip is listed below for review. |")
    for r in rules:
        sites = hits.get(r["id"], [])
        if sites:
            rows += ["", f"## {r['id']} ({len(sites)})", ""] + [f"- {s}" for s in sites]
    if ignored:
        rows += ["", f"## Reasoned ignores ({len(ignored)})", ""] + [f"- {s}" for s in ignored]
    return "\n".join(rows) + "\n"


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--changed", action="store_true")
    mode.add_argument("--full", action="store_true")
    ap.add_argument("--base", default="origin/main")
    ap.add_argument("--head", default="HEAD")
    ap.add_argument("--out")
    ap.add_argument("--root", default=".")
    ap.add_argument("--catalog", help="default: <root>/themis.json")
    args = ap.parse_args(argv)
    try:
        catalog = load_catalog(args.catalog or os.path.join(args.root, "themis.json"))
        if args.changed:
            problems = run_changed(args.base, args.head, args.root, catalog)
            for p in problems:
                print(p)
            print(f"themis: {len(problems)} new violation(s)")
            return 1 if problems else 0
        text = report(*run_full(args.root, catalog), catalog)
    except DoctrineError as exc:
        print(f"themis: FAIL CLOSED: {exc}", file=sys.stderr)
        return 2
    if args.out:
        with open(args.out, "w", encoding="utf-8") as fh:
            fh.write(text)
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
