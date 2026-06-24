"""
Offline test suite for github_recent_contributors.py.

No network and no token required: the GitHub API is mocked so we can exercise
pagination, the private-repo filter, bot exclusion, and identity dedup.
Run with: python3 -m unittest test_github_recent_contributors -v
"""
import unittest
from unittest.mock import patch, MagicMock

import github_recent_contributors as gh


def _resp(status=200, payload=None):
    m = MagicMock()
    m.status_code = status
    m.json.return_value = payload if payload is not None else []
    return m


class TestHelpers(unittest.TestCase):
    def test_is_bot_obvious(self):
        self.assertTrue(gh.is_bot("dependabot[bot]"))
        self.assertTrue(gh.is_bot(None, None, "github-actions@github.com"))
        self.assertTrue(gh.is_bot("renovate-bot"))
        self.assertTrue(gh.is_bot("github-actions[bot]"))

    def test_is_bot_negative(self):
        self.assertFalse(gh.is_bot("octocat"))
        self.assertFalse(gh.is_bot("alice", "Alice Smith", "alice@example.com"))

    def test_normalize_prefers_email_localpart(self):
        self.assertEqual(gh.normalize_identity(email="Alice@Example.com", login="alice123"), "alice")

    def test_normalize_strips_noreply_numeric_prefix(self):
        self.assertEqual(
            gh.normalize_identity(email="12345+octocat@users.noreply.github.com"),
            "octocat",
        )

    def test_normalize_falls_back_to_login_then_name(self):
        self.assertEqual(gh.normalize_identity(login="Bob"), "bob")
        self.assertEqual(gh.normalize_identity(name="Carol Jones"), "carol jones")
        self.assertIsNone(gh.normalize_identity())


class TestGetRepos(unittest.TestCase):
    @patch("github_recent_contributors.requests.get")
    def test_paginates_and_filters_private(self, mock_get):
        page1 = [{"name": f"r{i}", "private": True, "owner": {"login": "o"}} for i in range(100)]
        page2 = [
            {"name": "pub", "private": False, "owner": {"login": "o"}},
            {"name": "priv", "private": True, "owner": {"login": "o"}},
        ]
        mock_get.side_effect = [_resp(200, page1), _resp(200, page2), _resp(200, [])]
        repos = gh.get_repos("o", {})
        names = {r["name"] for r in repos}
        self.assertIn("priv", names)
        self.assertNotIn("pub", names)            # public excluded
        self.assertEqual(len(repos), 101)


class TestGetRepoCommits(unittest.TestCase):
    @patch("github_recent_contributors.requests.get")
    def test_paginates_commits(self, mock_get):
        full = [{"sha": str(i)} for i in range(100)]
        tail = [{"sha": "x"}]
        mock_get.side_effect = [_resp(200, full), _resp(200, tail)]
        commits = gh.get_repo_commits("o", "r", "s", "u", {})
        self.assertEqual(len(commits), 101)


class TestGetContributors(unittest.TestCase):
    def _commit(self, login, gh_type, name, email):
        return {
            "author": {"login": login, "type": gh_type},
            "commit": {"author": {"name": name, "email": email}},
        }

    @patch("github_recent_contributors.get_repo_commits")
    @patch("github_recent_contributors.get_repos")
    def test_dedup_and_bot_exclusion(self, mock_repos, mock_commits):
        mock_repos.return_value = [{"name": "r", "owner": {"login": "o"}}]
        mock_commits.return_value = [
            self._commit("alice", "User", "Alice", "alice@example.com"),
            self._commit("alice", "User", "Alice", "alice@example.com"),   # dup
            self._commit("bob", "User", "Bob", "bob@example.com"),
            self._commit("dependabot[bot]", "Bot", "dependabot", "dependabot@github.com"),
            self._commit("ghaction", "User", "gh", "github-actions@github.com"),  # bot by email
        ]
        unique, logins = gh.get_contributors("o", 90, {})
        self.assertEqual(unique, {"alice", "bob"})

    @patch("github_recent_contributors.get_repo_commits")
    @patch("github_recent_contributors.get_repos")
    def test_human_with_github_noreply_email(self, mock_repos, mock_commits):
        """A real human who hides their email behind GitHub's private noreply
        address. They should be COUNTED."""
        mock_repos.return_value = [{"name": "r", "owner": {"login": "o"}}]
        mock_commits.return_value = [
            self._commit("octocat", "User", "Octo Cat",
                         "12345678+octocat@users.noreply.github.com"),
        ]
        unique, logins = gh.get_contributors("o", 90, {})
        self.assertEqual(unique, {"octocat"},
                         msg="Human using a GitHub noreply email was dropped from the count")


if __name__ == "__main__":
    unittest.main(verbosity=2)
