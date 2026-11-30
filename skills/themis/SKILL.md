---
name: themis
description: Verify that code reuses the project's shared pieces instead of re-implementing them, with a mechanical "for X use Y" catalog check plus a meaning-based reuse search. Use for `/themis full` (audit the whole tree), `/themis pr <n>` (check one PR), or when asked whether code duplicates or bypasses an existing helper, component or guard.
argument-hint: full | pr <n>
---

# Themis — reuse and doctrine compliance

Themis checks that a project's written rules ("for X use Y") are actually
followed. It reads and reports; it never fixes.

## Catalog and check

Each project keeps its own `themis.json` at the repository root (see
`examples/themis.example.json` in the Themis repo). It lists:

- `roots` / `extensions`: which files Themis reads (defaults: `src`, `.ts`/`.tsx`).
- `rules`: one per shared piece — `regex` that spots a re-implementation,
  `globs` where it applies, `allow` for the shared piece itself, and the
  `message` naming what to use instead.
- `duplicate`: copied blocks of at least `min_duplicate_lines` lines.
- `exclude`: tests and generated code.

```bash
python3 themis.py --changed --base origin/main   # added lines only; exit 1 on any violation
python3 themis.py --full --out themis-report.md  # counts and sites per rule
```

Exit codes: 0 clean, 1 new violations, 2 fail closed (unreadable input,
missing catalog, bad ref). Existing violations never fail a PR (ratchet).

## `/themis pr <n>`

1. Run `--changed --base <the PR's base branch>` on the PR's head.
2. For each new function or component in the diff, search the repository for an
   existing equivalent. The catalog only knows listed pieces; this search covers the rest.
3. Report each hit as `file:line — shared piece to use`. Do not fix.

## `/themis full`

1. Run `--full --out <scratch>/themis.md` on the default branch.
2. Per rule with hits, look for an existing cleanup ticket before proposing one.
3. Propose one cleanup ticket per uncovered rule, listing its sites.
4. Report the counts table first; the full report goes in the file.

## Limits

Every added line is checked as-is, comments included. To keep a deliberate
mention, put `themis-ignore: <reason>` on that line (a reason is required;
`--full` lists every ignore). The regexes are line-based: multi-line patterns
and renamed copies slip through, which is why step 2 of `/themis pr` searches
by meaning.
