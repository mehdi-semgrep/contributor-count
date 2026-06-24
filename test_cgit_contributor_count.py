"""
Offline tests for cgit_contributor_count.py.

No network and no git required: we exercise the pure functions -- cgit index
parsing, git-log author parsing (bot exclusion + dedup), and clone-URL building.
Run with: python3 -m unittest test_cgit_contributor_count -v
"""
import unittest

import cgit_contributor_count as cg

SEP_F = cg._FIELD_SEP
SEP_R = cg._RECORD_SEP

# A representative slice of cgit index HTML (top-level + nested repos, with the
# per-repo 'about' links and a pager that must all be ignored).
INDEX_HTML = """
<table class='list nowrap'>
<tr class='nohover'><th class='left'>Name</th><th>Description</th></tr>
<tr><td class='toplevel-repo'><a title='wireguard-tools' href='/wireguard-tools/'>wireguard-tools</a></td>
<td><a href='/wireguard-tools/about/'>WireGuard userspace tools</a></td></tr>
<tr><td class='sublevel-repo'><a title='pub/scm/linux.git' href='/pub/scm/linux.git/'>linux.git</a></td>
<td><a href='/pub/scm/linux.git/about/'>the kernel</a></td></tr>
</table>
<div class='pager'><a href='/?ofs=50'>[next]</a><a href='/'>[root]</a></div>
"""


class TestParseRepoList(unittest.TestCase):
    def test_extracts_repo_paths_only(self):
        repos = cg.parse_repo_list(INDEX_HTML)
        self.assertEqual(repos, ["/wireguard-tools/", "/pub/scm/linux.git/"])

    def test_ignores_subpages_pager_and_root(self):
        repos = cg.parse_repo_list(INDEX_HTML)
        self.assertNotIn("/wireguard-tools/about/", repos)   # subpage
        self.assertNotIn("/pub/scm/linux.git/about/", repos)
        self.assertNotIn("/", repos)                         # root/logo link
        # the pager link carries '?ofs=' -> excluded
        self.assertFalse(any("ofs" in r for r in repos))


class TestAuthorsFromLog(unittest.TestCase):
    def _log(self, rows):
        # rows: list of (name, email)
        return "".join(f"{n}{SEP_F}{e}{SEP_R}\n" for n, e in rows)

    def test_dedup_and_bot_exclusion(self):
        out = self._log([
            ("Alice", "alice@example.com"),
            ("Alice", "alice@example.com"),                  # dup
            ("Bob", "bob@example.com"),
            ("dependabot[bot]", "49699333+dependabot[bot]@users.noreply.github.com"),
            ("CI", "github-actions@example.com"),            # bot by email
        ])
        self.assertEqual(cg.authors_from_log(out), {"alice", "bob"})

    def test_human_with_noreply_email_counted(self):
        out = self._log([("Octo Cat", "12345678+octocat@users.noreply.github.com")])
        self.assertEqual(cg.authors_from_log(out), {"octocat"})

    def test_empty_log(self):
        self.assertEqual(cg.authors_from_log(""), set())


class TestCloneUrlFor(unittest.TestCase):
    def test_default_uses_cgit_url(self):
        self.assertEqual(
            cg.clone_url_for("/wireguard-tools/", "https://git.zx2c4.com"),
            "https://git.zx2c4.com/wireguard-tools",
        )

    def test_clone_base_override(self):
        self.assertEqual(
            cg.clone_url_for("/cgit/foo.git/", "https://example.org/cgit",
                             clone_base="https://git.example.org"),
            "https://git.example.org/cgit/foo.git",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
