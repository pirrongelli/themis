#!/usr/bin/env python3
"""Self-test for themis.py.

One fixture per rule that must fail and one that must pass, comments, narrow
rules, the duplicate detector, and the ratchet end to end in a throwaway repo.

    python3 tests/test_themis.py
"""
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))
import themis as dc  # noqa: E402

CAT_PATH = os.path.join(HERE, "..", "examples", "themis.example.json")
CAT = dc.load_catalog(CAT_PATH)

# rule id -> (path, failing line, passing line)
FIXTURES = {
    "confirm-dialog": ("src/components/X.tsx",
                       "import { AlertDialog } from '@/components/ui/alert-dialog';",
                       "import { ConfirmSheet } from '@/components/detail-sheet/ConfirmSheet';"),
    "money-format": ("src/pages/Y.tsx",
                     "const formatCurrency = (n: number) => n.toFixed(2);",
                     "import { formatMoney } from '@/lib/formatMoney';"),
    "inline-platform-admin": ("supabase/functions/f/index.ts",
                              "const r = await c.rpc('is_platform_admin', { _user_id: id });",
                              "const id = await requirePlatformAdmin(anon, service);"),
    "fr-token-fetch": ("supabase/functions/f/index.ts",
                       "const r = await fetch(`${base}/passport/oauth/token`, opts);",
                       "const t = await getCachedFRAccessToken();"),
    "raw-id-slice": ("src/components/Z.tsx",
                     "<span>{customer.id.slice(0, 8)}</span>",
                     "<span>{customer.name}</span>"),
}


def rules_hit(path, lines):
    return {rid for _, rid, _ in dc.check_lines(path, lines, CAT)}


class RuleFixtures(unittest.TestCase):
    def test_every_rule_has_a_fixture(self):
        self.assertEqual({r["id"] for r in CAT["rules"]}, set(FIXTURES))

    def test_bad_fails(self):
        for rid, (path, bad, _) in FIXTURES.items():
            with self.subTest(rule=rid):
                self.assertIn(rid, rules_hit(path, [bad]))

    def test_good_passes(self):
        for rid, (path, _, good) in FIXTURES.items():
            with self.subTest(rule=rid):
                self.assertNotIn(rid, rules_hit(path, [good]))

    def test_allowed_path_and_tests_are_exempt(self):
        self.assertFalse(rules_hit("supabase/functions/_shared/requirePlatformAdmin.ts",
                                   [FIXTURES["inline-platform-admin"][1]]))
        self.assertFalse(rules_hit("src/components/__tests__/X.test.tsx", [FIXTURES["confirm-dialog"][1]]))


class Ignore(unittest.TestCase):
    """No comment heuristics: every line is checked; only a reasoned themis-ignore skips one."""

    def test_comment_mentioning_a_forbidden_pattern_fails(self):
        for rid, (path, bad, _) in FIXTURES.items():
            with self.subTest(rule=rid):
                self.assertIn(rid, rules_hit(path, ["// " + bad]))

    def test_reasoned_ignore_skips_the_line(self):
        for rid, (path, bad, _) in FIXTURES.items():
            with self.subTest(rule=rid):
                self.assertFalse(rules_hit(path, ["// " + bad + " // themis-ignore: docs example"]))

    def test_bare_ignore_fails_and_asks_for_a_reason(self):
        bad = FIXTURES["money-format"][1]
        for text in (bad + " // themis-ignore", bad + " // themis-ignore:", bad + " // themis-ignore:   "):
            with self.subTest(text=text):
                hits = dc.check_lines("src/a.ts", [text], CAT)
                self.assertIn(("themis-ignore"), {r for _, r, _ in hits})
                self.assertIn("reason", hits[0][2])

    def test_ignored_lines_are_counted(self):
        lines = ["a // themis-ignore: why", "b", "c // themis-ignore"]
        self.assertEqual(dc.ignored_lines("src/a.ts", lines, CAT), [1])

    def test_tricky_lines_still_fail(self):
        bad = FIXTURES["money-format"][1]
        for text in ("/[ //]/; " + bad, 'const q = "quote: \\" // still string"; ' + bad,
                     "// ${" + bad + "}", " * ${" + bad + "}", "const u = \"http://x\"; " + bad):
            with self.subTest(text=text):
                self.assertIn("money-format", rules_hit("src/a.ts", [text]))


class NarrowRules(unittest.TestCase):
    def test_percent_and_date_formatters_pass(self):
        self.assertFalse(rules_hit("src/a.ts", ["const pct = new Intl.NumberFormat('en', { style: 'percent' });"]))
        self.assertFalse(rules_hit("src/a.ts", ["const formatDate = (d: Date) => d.toISOString();"]))

    def test_currency_style_fails(self):
        self.assertIn("money-format", rules_hit("src/a.ts", ["new Intl.NumberFormat('en', { style: 'currency' })"]))

    def test_non_id_slice_passes(self):
        self.assertFalse(rules_hit("src/a.tsx", ["const top = rows.slice(0, 8);"]))
        self.assertFalse(rules_hit("src/a.tsx", ["const v = valid.slice(0, 8);"]))

    def test_id_spellings_fail(self):
        for expr in ("id.slice(0, 8)", "customerId.slice(0, 8)", "row.customer_id.slice(0, 8)"):
            self.assertIn("raw-id-slice", rules_hit("src/a.tsx", [expr]), expr)


BLOCK = [f"const value{i} = compute(input, {i});" for i in range(16)]


class Duplicates(unittest.TestCase):
    def dups(self, files, path="src/b.ts"):
        index, per_file = dc.build_index(files, CAT)
        return dc.duplicates(path, index, per_file, CAT)

    def test_copy_fails(self):
        self.assertTrue(self.dups({"src/a.ts": BLOCK, "src/b.ts": ["// header"] + BLOCK}))

    def test_different_code_passes(self):
        self.assertFalse(self.dups({"src/a.ts": BLOCK, "src/b.ts": [f"const o{i} = run({i});" for i in range(20)]}))

    def test_short_overlap_passes(self):
        other = BLOCK[:10] + [f"const z{i} = {i};" for i in range(10)]
        self.assertFalse(self.dups({"src/a.ts": BLOCK, "src/b.ts": other}))

    def test_ui_primitives_skipped(self):
        self.assertFalse(self.dups({"src/components/ui/a.tsx": BLOCK, "src/b.ts": BLOCK}))

    def test_only_filter_requires_an_added_significant_line(self):
        files = {"src/a.ts": BLOCK, "src/b.ts": BLOCK[:8] + ["// note", ""] + BLOCK[8:]}
        index, per_file = dc.build_index(files, CAT)
        # lines 9 and 10 (comment, blank) were added: the old duplicate must stay silent
        self.assertFalse(dc.duplicates("src/b.ts", index, per_file, CAT, {9, 10}))
        # line 3 is real code: the window contains an added significant line
        self.assertTrue(dc.duplicates("src/b.ts", index, per_file, CAT, {3}))


class Ratchet(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory()
        self.tmp = self._td.name
        self.git("init", "-q", "-b", "base")
        self.git("config", "user.email", "t@example.test")
        self.git("config", "user.name", "t")

    def tearDown(self):
        self._td.cleanup()

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.tmp, check=True, capture_output=True)

    def write(self, rel, text):
        full = os.path.join(self.tmp, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as fh:
            fh.write(text)

    def save(self, msg):
        self.git("add", "-A")
        self.git("commit", "-qm", msg)

    def changed(self, head="HEAD"):
        return dc.run_changed("base", head, self.tmp, CAT)

    def seed(self):
        self.write("src/seed.ts", "export const s = 1;\n")
        self.save("base")
        self.git("checkout", "-qb", "work")

    def test_only_added_lines_fail(self):
        old = "const formatCurrency = (n) => n;\n"
        self.write("src/old.ts", old)
        self.save("base")
        self.git("checkout", "-qb", "work")
        self.write("src/old.ts", old + "export const keep = 1;\n")
        self.save("touch old")
        self.assertEqual(self.changed(), [])
        self.write("src/new.ts", "const formatAmount = (n) => n;\n")
        self.save("new violation")
        problems = self.changed()
        self.assertEqual(len(problems), 1)
        self.assertIn("src/new.ts:1: [money-format]", problems[0])
        self.assertIn("formatMoney", problems[0])

    def test_content_is_read_from_head_not_checkout(self):
        self.write("src/a.ts", "export const a = 1;\n")
        self.save("base")
        self.git("checkout", "-qb", "work")
        self.write("src/a.ts", "export const a = 1;\nconst formatAmount = (n) => n;\n")
        self.save("violation at line 2")
        self.git("checkout", "-q", "base")  # a checkout that lacks the violation, like a moved merge checkout
        self.write("src/a.ts", "// prepended on base\nexport const a = 1;\n")
        self.save("base moves")
        problems = self.changed("work")
        self.assertEqual(len(problems), 1)
        self.assertIn("src/a.ts:2: [money-format]", problems[0])

    def test_comment_inside_existing_duplicate_is_silent(self):
        self.write("src/a.ts", "\n".join(BLOCK) + "\n")
        self.write("src/b.ts", "\n".join(BLOCK) + "\n")  # pre-existing copy
        self.save("base")
        self.git("checkout", "-qb", "work")
        self.write("src/b.ts", "\n".join(BLOCK[:8] + ["// a comment", ""] + BLOCK[8:]) + "\n")
        self.save("comment and blank inside old duplicate")
        self.assertEqual(self.changed(), [])

    def test_new_copy_fails(self):
        self.write("src/a.ts", "\n".join(BLOCK) + "\n")
        self.save("base")
        self.git("checkout", "-qb", "work")
        self.write("src/c.ts", "\n".join(BLOCK) + "\n")
        self.save("copy")
        problems = self.changed()
        self.assertTrue(problems and "duplicate-block" in problems[0])

    def test_path_with_space_is_checked(self):
        self.seed()
        self.write("src/a file.ts", "const formatAmount = (n) => n;\n")
        self.save("space")
        problems = self.changed()
        self.assertEqual(len(problems), 1)
        self.assertIn("src/a file.ts:1: [money-format]", problems[0])

    def test_unicode_path_is_checked(self):
        self.seed()
        self.write("src/café.ts", "const formatAmount = (n) => n;\n")
        self.save("unicode")
        problems = self.changed()
        self.assertEqual(len(problems), 1)
        self.assertIn("src/café.ts:1: [money-format]", problems[0])

    def test_undecodable_changed_file_fails_closed(self):
        self.seed()
        with open(os.path.join(self.tmp, "src", "bad.ts"), "wb") as fh:
            fh.write(b"const x = '\xff\xfe';\n")
        self.save("bad bytes")
        with self.assertRaises(dc.DoctrineError):
            self.changed()
        self.assertEqual(dc.main(["--changed", "--base", "base", "--root", self.tmp, "--catalog", CAT_PATH]), 2)

    def test_bad_base_fails_closed(self):
        self.seed()
        self.assertEqual(dc.main(["--changed", "--base", "no-such-ref", "--root", self.tmp, "--catalog", CAT_PATH]), 2)

    def test_undecodable_unchanged_file_fails_closed(self):
        with open(os.path.join(self.tmp, "other.ts"), "wb") as fh:
            fh.write(b"x")
        os.makedirs(os.path.join(self.tmp, "src"))
        with open(os.path.join(self.tmp, "src", "other.ts"), "wb") as fh:
            fh.write(b"const x = '\xff';\n")
        self.save("base")
        self.git("checkout", "-qb", "work")
        self.write("src/ok.ts", "export const ok = 1;\n")
        self.save("ok")
        self.assertEqual(dc.main(["--changed", "--base", "base", "--root", self.tmp, "--catalog", CAT_PATH]), 2)

    def test_regex_literal_before_added_violation_exits_1(self):
        self.write("src/a.ts", "export const a = 1;\n")
        self.save("base")
        self.git("checkout", "-qb", "work")
        self.write("src/a.ts", "export const a = 1;\nconst r = /[/*]/;\nconst formatCurrency = (n) => n;\n")
        self.save("regex then violation")
        self.assertEqual(dc.main(["--changed", "--base", "base", "--root", self.tmp, "--catalog", CAT_PATH]), 1)

    def commit_and_run(self, text, raw=None):
        self.write("src/a.ts", "export const a = 1;\n")
        self.save("base")
        self.git("checkout", "-qb", "work")
        if raw is None:
            self.write("src/a.ts", "export const a = 1;\n" + text)
        else:
            with open(os.path.join(self.tmp, "src", "a.ts"), "wb") as fh:
                fh.write(raw)
        self.save("change")
        return dc.main(["--changed", "--base", "base", "--root", self.tmp, "--catalog", CAT_PATH])

    def test_tricky_added_lines_exit_1_through_the_ratchet(self):
        bad = "const formatCurrency = (n) => n;\n"
        for text in ("const r = /[ //]/; " + bad, 'const q = "a \\" // b"; ' + bad,
                     "`\n// ${1}\n`;\n" + bad, "// new Intl.NumberFormat('en', { style: 'currency' })\n"):
            with self.subTest(text=text):
                self.setUp()
                self.assertEqual(self.commit_and_run(text), 1)
                self.tearDown()

    def test_ignore_with_reason_exits_0_and_bare_exits_1(self):
        line = "const formatCurrency = (n) => n; // themis-ignore: docs example\n"
        self.assertEqual(self.commit_and_run(line), 0)

    def test_bare_ignore_exits_1(self):
        self.assertEqual(self.commit_and_run("const formatCurrency = (n) => n; // themis-ignore\n"), 1)

    def test_exotic_line_separators_keep_git_line_numbers(self):
        for sep in ("\x0b", "\x0c", "\x1c", "\x85", "\u2028", "\u2029"):
            with self.subTest(sep=repr(sep)):
                self.setUp()
                self.write("src/a.ts", "export const a = 1;\n")
                self.save("base")
                self.git("checkout", "-qb", "work")
                self.write("src/a.ts", f"export const a = 1;{sep}x\nconst formatCurrency = (n) => n;\n")
                self.save("change")
                problems = self.changed()
                self.assertEqual(len(problems), 1, problems)
                self.assertIn("src/a.ts:2: [money-format]", problems[0])
                self.tearDown()

    def test_crlf_file_is_checked_on_the_right_line(self):
        self.write("src/a.ts", "export const a = 1;\r\n")
        self.save("base")
        self.git("checkout", "-qb", "work")
        with open(os.path.join(self.tmp, "src", "a.ts"), "wb") as fh:
            fh.write(b"export const a = 1;\r\nconst formatCurrency = (n) => n;\r\n")
        self.save("crlf")
        self.assertIn("src/a.ts:2: [money-format]", self.changed()[0])

    def test_binary_marker_text_in_added_lines_is_not_a_binary_file(self):
        for text in ('const fixture = "GIT binary patch";\n', "GIT binary patch\n",
                     "Binary files a and b differ\n"):
            with self.subTest(text=text):
                self.setUp()
                self.assertEqual(self.commit_and_run(text), 0)
                self.tearDown()

    def test_clean_nul_file_fails_closed_in_changed_and_full(self):
        raw = b"export const a = 1;\x00\nexport const b = 2;\n"
        self.assertEqual(self.commit_and_run("", raw=raw), 2)
        os.makedirs(os.path.join(self.tmp, "supabase", "functions"))  # so only the NUL can fail it
        with self.assertRaises(dc.DoctrineError) as ctx:
            dc.run_full(self.tmp, CAT)
        self.assertIn("NUL", str(ctx.exception))
        self.assertEqual(dc.main(["--full", "--root", self.tmp, "--catalog", CAT_PATH]), 2)

    def test_nul_file_with_violation_is_non_zero(self):
        raw = b"export const a = 1;\x00\nconst formatCurrency = (n) => n;\n"
        self.assertEqual(self.commit_and_run("", raw=raw), 2)

    def test_file_with_nul_and_violation_is_never_a_pass(self):
        raw = b"export const a = 1;\x00\nconst formatCurrency = (n) => n;\n"
        self.assertIn(self.commit_and_run("", raw=raw), (1, 2))

    def test_pure_rename_of_old_violation_passes(self):
        self.write("src/old.ts", "export const a = 1;\nconst formatCurrency = (n) => n;\nexport const b = 2;\n")
        self.save("base")
        self.git("checkout", "-qb", "work")
        self.git("mv", "src/old.ts", "src/new name.ts")
        self.save("rename")
        self.assertEqual(self.changed(), [])
        self.assertEqual(dc.main(["--changed", "--base", "base", "--root", self.tmp, "--catalog", CAT_PATH]), 0)

    def test_rename_plus_added_violation_flags_only_that_line(self):
        self.write("src/old.ts", "export const a = 1;\nconst formatCurrency = (n) => n;\nexport const b = 2;\n")
        self.save("base")
        self.git("checkout", "-qb", "work")
        self.git("mv", "src/old.ts", "src/new.ts")
        self.write("src/new.ts", "export const a = 1;\nconst formatCurrency = (n) => n;\nexport const b = 2;\n"
                                 "const formatAmount = (n) => n;\n")
        self.save("rename and edit")
        problems = self.changed()
        self.assertEqual(len(problems), 1)
        self.assertIn("src/new.ts:4: [money-format]", problems[0])


class FullReport(unittest.TestCase):
    def test_invalid_ignore_is_listed_with_location_and_counted(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "supabase", "functions"))
            os.makedirs(os.path.join(tmp, "src"))
            with open(os.path.join(tmp, "src", "a.ts"), "w") as fh:
                fh.write("export const a = 1;\n"
                         "const formatCurrency = (n) => n; // themis-ignore:   \n"
                         "const formatAmount = (n) => n; // themis-ignore: docs example\n")
            out = os.path.join(tmp, "report.md")
            self.assertEqual(dc.main(["--full", "--root", tmp, "--out", out, "--catalog", CAT_PATH]), 0)
            text = open(out).read()
        self.assertIn("| themis-ignore | 1 |", text)
        self.assertIn("- src/a.ts:2", text)
        self.assertIn("needs a reason", text)
        self.assertIn("| reasoned ignores (skipped) | 1 |", text)
        self.assertIn("- src/a.ts:3:", text)


class FullFailsClosed(unittest.TestCase):
    def test_missing_root_exits_2(self):
        self.assertEqual(dc.main(["--full", "--root", "/nonexistent-doctrine-root", "--catalog", CAT_PATH]), 2)

    def test_missing_catalog_exits_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(dc.main(["--full", "--root", tmp]), 2)

    def test_default_roots_and_extensions(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "c.json")
            with open(path, "w") as fh:
                fh.write('{"rules": []}')
            cat = dc.load_catalog(path)
            self.assertEqual((cat["roots"], cat["extensions"]), (("src",), (".ts", ".tsx")))

    def test_undecodable_file_exits_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "src"))
            os.makedirs(os.path.join(tmp, "supabase", "functions"))
            with open(os.path.join(tmp, "src", "bad.ts"), "wb") as fh:
                fh.write(b"\xff\xfe")
            self.assertEqual(dc.main(["--full", "--root", tmp, "--catalog", CAT_PATH]), 2)

    @unittest.skipIf(os.name == "nt" or os.geteuid() == 0, "needs a non-root POSIX user")
    def test_unreadable_file_exits_2_and_names_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "src"))
            os.makedirs(os.path.join(tmp, "supabase", "functions"))
            path = os.path.join(tmp, "src", "locked.ts")
            with open(path, "w") as fh:
                fh.write("x")
            os.chmod(path, 0)
            try:
                with self.assertRaises(dc.DoctrineError) as ctx:
                    dc.run_full(tmp, CAT)
                self.assertIn("locked.ts", str(ctx.exception))
            finally:
                os.chmod(path, 0o600)


if __name__ == "__main__":
    unittest.main()
