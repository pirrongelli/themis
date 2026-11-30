# Themis

A mechanical check that code reuses a project's shared pieces instead of
re-implementing them. You list "for X use Y" rules in a catalog; Themis fails a
pull request that adds a line breaking one, or that copies a block already in
the codebase. One Python file, standard library only.

## Use it in a project

1. Add `themis.json` at the repository root. Start from
   [`examples/themis.example.json`](examples/themis.example.json).
2. Run it in CI on every pull request:

```yaml
- uses: actions/checkout@v4
  with:
    fetch-depth: 0
- uses: actions/checkout@v4
  with:
    repository: pirrongelli/themis
    ref: a01ce636fc3f0439f8465f1871e901643edf743a  # pin a full commit SHA of this repo; bump it on purpose
    path: .themis
- run: python3 .themis/themis.py --changed --base origin/${{ github.base_ref }} --head ${{ github.sha }}
```

3. Optional: copy `skills/themis/` into your agent skills folder for the
   `/themis pr <n>` and `/themis full` workflows.

## Commands

```bash
python3 themis.py --changed --base origin/main [--head HEAD] [--catalog themis.json]
python3 themis.py --full [--out report.md]
python3 tests/test_themis.py
```

| Exit | Meaning |
|---|---|
| 0 | no new violations |
| 1 | new violations (printed as `file:line: [rule] message`) |
| 2 | fail closed: missing catalog, unreadable or binary file, bad git ref |

## How it decides

- Only lines added by the PR count (ratchet); existing violations are left to cleanup work.
- File contents come from the head commit's tree, not the working checkout.
- Every added line is checked as written, comments included. A deliberate
  exception carries `themis-ignore: <reason>` on that line; `--full` lists them all.
- `duplicate` flags a run of `min_duplicate_lines` significant lines identical
  to a block in another file.

Line-based regexes cannot see multi-line patterns or renamed copies; pair the
check with a reviewer who searches for existing equivalents.

## License

MIT, see [LICENSE](LICENSE).
