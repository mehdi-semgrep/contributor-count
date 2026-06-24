"""
GitHub Recent Contributors Script
---------------------------------
Counts the unique human contributors who committed to an organization's PRIVATE
repositories over a rolling window (default 90 days), matching how Semgrep
calculates contributors for licensing.

Methodology alignment (changed from the original):
- Window defaults to 90 days (Semgrep's billing window) instead of being required.
- Only PRIVATE repositories are counted. Public repos are excluded.
- Bots and automation accounts are excluded.
- Commits are fully paginated (the original only read the first page, ~30 commits).
- Contributors are deduplicated to a single identity key (login / email local-part),
  and the headline count is ALL unique contributors, not just org members.

Directions:
1. Save this script as `github_recent_contributors.py`.
2. `pip3 install requests`
3. export GITHUB_PERSONAL_ACCESS_TOKEN=ghp_...
4. Run: python3 github_recent_contributors.py ORG_NAME [NUMBER_OF_DAYS] [--output FILE] [--repos REPO1 REPO2 ...]
   NUMBER_OF_DAYS defaults to 90.

GitHub token scopes: repo, read:org, read:user, user:email
"""
import requests
import os
import re
from datetime import datetime, timedelta, timezone, UTC
import argparse
import json

# --- Semgrep methodology helpers -------------------------------------------
# Identifiers matching these are treated as bots/automation and excluded.
_BOT_PATTERNS = re.compile(
    r"(\[bot\]|(^|[\W_])bot([\W_]|$)|bot@|dependabot|renovate|github-actions|"
    r"gitlab-ci|semgrep-ci|snyk-bot|mergify|greenkeeper|whitesource|imgbot|"
    r"netlify|vercel|codecov|circleci|travis-ci|jenkins|service[\W_]?account|"
    r"automation)",
    re.IGNORECASE,
)

def is_bot(*identifiers):
    """True if any identifier (login, name, email) looks like a bot/automation."""
    for ident in identifiers:
        if ident and _BOT_PATTERNS.search(str(ident)):
            return True
    return False

def normalize_identity(email=None, login=None, name=None):
    """Reduce a commit author to one stable dedup key.
    Prefer email local-part (stripping GitHub noreply numeric prefixes),
    then login, then name."""
    if email:
        local = email.strip().lower().split("@", 1)[0]
        if "+" in local:  # 12345+user@users.noreply.github.com -> user
            local = local.split("+", 1)[1]
        if local:
            return local
    if login:
        return login.strip().lower()
    if name:
        return name.strip().lower()
    return None
# ---------------------------------------------------------------------------


def get_repos(org_name, headers):
    """Fetch PRIVATE repositories for the organization (public repos excluded)."""
    repos = []
    page = 1
    while True:
        response = requests.get(
            f'https://api.github.com/orgs/{org_name}/repos',
            headers=headers,
            params={'per_page': 100, 'page': page, 'type': 'private'}
        )
        if response.status_code != 200:
            raise ValueError(f"Error fetching repositories for organization {org_name}. Status code: {response.status_code}")
        data = response.json()
        if not data:
            break
        # Defense in depth: keep only repos explicitly marked private.
        repos.extend([r for r in data if r.get('private')])
        page += 1
    return repos


def get_organization_members(org_name, headers):
    """Fetch all members of the organization (kept for supplementary reporting)."""
    members = []
    page = 1
    while True:
        response = requests.get(
            f'https://api.github.com/orgs/{org_name}/members?page={page}&per_page=100',
            headers=headers
        )
        if response.status_code != 200:
            break
        members_page = response.json()
        if not members_page:
            break
        members.extend(members_page)
        page += 1
    return {member['login'] for member in members}


def get_repo_commits(owner, repo_name, since_date, until_date, headers):
    """Fetch ALL commits for a repo in the window (fully paginated)."""
    commits = []
    page = 1
    while True:
        response = requests.get(
            f'https://api.github.com/repos/{owner}/{repo_name}/commits',
            params={'since': since_date, 'until': until_date, 'per_page': 100, 'page': page},
            headers=headers
        )
        if response.status_code != 200:
            break
        batch = response.json()
        if not isinstance(batch, list) or not batch:
            break
        commits.extend(batch)
        if len(batch) < 100:
            break
        page += 1
    return commits


def get_contributors(org_name, number_of_days, headers, repo_list=None):
    repo_list = repo_list or []
    unique_contributors = set()      # normalized identity keys (the billing count)
    contributor_logins = set()       # GitHub logins, for org-member cross-ref

    if not repo_list:
        print(f"No repo names provided. Counting contributors to all PRIVATE repos in org [{org_name}]")

    repos = get_repos(org_name, headers)
    print(f"Number of private repos = {len(repos)}")

    since_date = (datetime.now(timezone.utc) - timedelta(days=number_of_days)).isoformat()
    until_date = datetime.now(UTC).isoformat()

    for repo in repos:
        owner = repo['owner']['login']
        repo_name = repo['name']

        if repo_list and repo_name not in repo_list:
            continue
        if repo_list:
            print(f"Processing repo: {repo_name}")

        commits = get_repo_commits(owner, repo_name, since_date, until_date, headers)
        if not commits:
            print(f"Repo: {repo_name} has no commits in window.")
            continue

        for commit in commits:
            author_obj = commit.get('author') or {}
            login = author_obj.get('login')
            gh_type = author_obj.get('type')  # 'User' or 'Bot'
            ca = commit.get('commit', {}).get('author', {})
            name = ca.get('name')
            email = ca.get('email')

            # Exclude bots / automation.
            if gh_type == 'Bot' or is_bot(login, name, email):
                continue

            key = normalize_identity(email=email, login=login, name=name)
            if key:
                unique_contributors.add(key)
            if login:
                contributor_logins.add(login)

    return unique_contributors, contributor_logins


def report_contributors(org_name, number_of_days, output_file, repo_list=None):
    token = os.environ.get("GITHUB_PERSONAL_ACCESS_TOKEN")
    if not token:
        raise ValueError("Please set your GITHUB_PERSONAL_ACCESS_TOKEN as an environment variable.")
    headers = {'Authorization': f'token {token}'}

    org_members = get_organization_members(org_name, headers)
    unique_contributors, contributor_logins = get_contributors(org_name, number_of_days, headers, repo_list)
    members_who_contributed = contributor_logins & org_members

    if output_file:
        output_data = {
            "organization": org_name,
            "date": datetime.today().date().strftime('%Y-%m-%d'),
            "number_of_days_history": number_of_days,
            "scope": "private repositories only; bots excluded",
            "total_contributors": len(unique_contributors),
            "contributors": sorted(unique_contributors),
            "org_members": sorted(org_members),
            "contributing_org_members": sorted(members_who_contributed),
        }
        with open(output_file, 'w') as file:
            json.dump(output_data, file, indent=2)

    print(f"Total unique contributors (private repos, bots excluded) in the last {number_of_days} days:", len(unique_contributors))
    print(f"  (of which are org members: {len(members_who_contributed)}; total org members: {len(org_members)})")


if __name__ == '__main__':
    parser = argparse.ArgumentParser(
        description="Get unique human contributors to an organization's PRIVATE GitHub repositories.",
        usage="%(prog)s ORG_NAME [NUMBER_OF_DAYS] [--output FILE] [--repos REPO1 REPO2 ...]"
    )
    parser.add_argument("org_name", help="The name of the GitHub organization.")
    parser.add_argument("number_of_days", type=int, nargs='?', default=90,
                        help="Number of days to look over (default: 90, Semgrep's billing window).")
    parser.add_argument("--output", dest="output_filename", default=None,
                        help="Optional JSON file to write the full report to.")
    parser.add_argument("--repos", nargs="+", help="Optional list of repo names. If omitted, all private repos are considered.")
    args = parser.parse_args()

    repo_list = args.repos if args.repos else []
    if repo_list:
        print(f"repo_list: {repo_list}")
    report_contributors(args.org_name, args.number_of_days, args.output_filename, repo_list)
