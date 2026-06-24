"""
Bitbucket Contributor Counter
-----------------------------
Counts unique human contributors across PRIVATE repositories in a Bitbucket
workspace over a rolling window (default 90 days), aligned to how Semgrep
calculates contributors for licensing.

Methodology alignment (changed from the original):
- Window defaults to 90 days (was 1000).
- Only PRIVATE repositories are counted (is_private == True).
- Bots and automation accounts are excluded.
- Contributors are deduplicated by email local-part (Bitbucket account_id /
  nickname used as a fallback) instead of raw display name.
- The date filter and pagination params are now actually sent on every request
  (the original dropped them on the first call).

Setup:
- pip3 install requests
- export BITBUCKET_ACCESS_TOKEN=...
- Run: python3 bitbucket_contributor_count.py WORKSPACE [NUMBER_OF_DAYS] [--output FILE]
  NUMBER_OF_DAYS defaults to 90 (Semgrep's billing window).
  If --output is omitted, a timestamped JSON file is written to the current directory.
"""
import time
import requests
import json
import logging
import os
import re
import argparse
from datetime import datetime, timedelta

# Constants
BASE_URL = "https://api.bitbucket.org/2.0"

# --- Semgrep methodology helpers -------------------------------------------
_BOT_PATTERNS = re.compile(
    r"(\[bot\]|(^|[\W_])bot([\W_]|$)|bot@|dependabot|renovate|github-actions|"
    r"gitlab-ci|semgrep-ci|snyk-bot|mergify|greenkeeper|whitesource|imgbot|"
    r"netlify|vercel|codecov|circleci|travis-ci|jenkins|service[\W_]?account|"
    r"automation)",
    re.IGNORECASE,
)
_EMAIL_RE = re.compile(r"<([^>]+)>")

def is_bot(*identifiers):
    for ident in identifiers:
        if ident and _BOT_PATTERNS.search(str(ident)):
            return True
    return False

def identity_from_commit(commit):
    """Return (key, is_bot_flag) for a Bitbucket commit author.
    Prefer email local-part, then nickname/account_id, then display name."""
    author = commit.get('author', {})
    raw = author.get('raw', '') or ''
    user = author.get('user') or {}
    display_name = user.get('display_name')
    nickname = user.get('nickname')
    account_id = user.get('account_id')

    m = _EMAIL_RE.search(raw)
    email = m.group(1).strip().lower() if m else None

    if is_bot(raw, display_name, nickname, email):
        return None, True

    if email:
        local = email.split("@", 1)[0]
        if "+" in local:
            local = local.split("+", 1)[1]
        if local:
            return local, False
    if nickname:
        return nickname.strip().lower(), False
    if account_id:
        return account_id, False
    if display_name:
        return display_name.strip().lower(), False
    return (raw.strip().lower() or None), False
# ---------------------------------------------------------------------------


def get_repositories(workspace, token):
    """Get all PRIVATE repositories in a workspace."""
    url = f"{BASE_URL}/repositories/{workspace}"
    headers = {'Authorization': f'Bearer {token}'}
    params = {}
    repositories = []
    page = 1
    while url:
        logging.debug(f"Fetching repositories page {page}")
        response = make_request_with_retry(url, headers, params)
        for repo in response.get('values', []):
            if repo.get('is_private'):
                repositories.append(repo['full_name'])
        url = response.get('next', None)
        params = {}  # 'next' already encodes pagination/query params
        page += 1
    logging.info(f'Found total of {len(repositories)} private repositories across {page-1} pages')
    return repositories


def get_commits(repository, since_date, token):
    """Get commits for a repository since a specific date."""
    url = f"{BASE_URL}/repositories/{repository}/commits"
    headers = {'Authorization': f'Bearer {token}'}
    params = {'q': f'date > {since_date}'}
    commits = []
    page_count = 0
    while url:
        page_count += 1
        response = make_request_with_retry(url, headers, params)
        current_commits = response.get('values', [])
        for commit in current_commits:
            commit_date = commit['date']
            if commit_date <= since_date:
                return commits, page_count
            commits.append(commit)
        url = response.get('next', None)
        params = {}  # 'next' already encodes the query
    return commits, page_count


def make_request_with_retry(url, headers, params, max_retries=5, initial_delay=2):
    """Make API request with retry on rate limit errors (status 429)."""
    retries = 0
    delay = initial_delay
    while retries < max_retries:
        # NOTE: params is now passed (the original dropped it, ignoring the date filter).
        response = requests.get(url, headers=headers, params=params)
        logging.debug(f"Request URL: {response.url}")
        logging.debug(f"Response Status Code: {response.status_code}")
        if response.status_code == 200:
            return response.json()
        elif response.status_code == 429:
            retry_after = int(response.headers.get('Retry-After', delay))
            logging.warning(f"Rate limit exceeded. Retrying after {retry_after} seconds...")
            time.sleep(retry_after)
            retries += 1
            delay = delay * 2
        else:
            raise Exception(f"Failed to fetch data: {response.status_code} - {response.text}")
    raise Exception(f"Max retries exceeded for URL: {url}")


def extract_contributors(commits, since_date):
    """Extract unique human contributors from commits, bots excluded."""
    contributors = set()
    for commit in commits:
        if commit['date'] <= since_date:
            continue
        key, bot = identity_from_commit(commit)
        if bot or not key:
            continue
        contributors.add(key)
    return contributors


def report_contributors(workspace, number_of_days, token, output_file=None):
    repositories = get_repositories(workspace, token)

    since_date = (datetime.now() - timedelta(days=number_of_days)).strftime('%Y-%m-%dT%H:%M:%S%z')

    all_contributors = set()
    for repo in repositories:
        logging.info(f'working on repo- {repo}')
        commits, page_count = get_commits(repo, since_date, token)
        logging.info(f'number of commits in this repo- {repo} is {len(commits)} across {page_count} pages')
        contributors = extract_contributors(commits, since_date)
        logging.info(f"Repository '{repo}' has {len(contributors)} unique human contributors.")
        all_contributors.update(contributors)

    logging.info(f"Unique human contributors (private repos, bots excluded) in the last {number_of_days} days: {len(all_contributors)}")

    output_file = output_file or f"contributors_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    with open(output_file, 'w') as f:
        json.dump({
            'workspace': workspace,
            'period_days': number_of_days,
            'scope': 'private repositories only; bots excluded',
            'total_contributors': len(all_contributors),
            'contributors': sorted(all_contributors)
        }, f, indent=2)

    logging.info(f"Contributors list has been written to {output_file}")
    return all_contributors


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Count unique human contributors across PRIVATE Bitbucket repositories.",
        usage="%(prog)s WORKSPACE [NUMBER_OF_DAYS] [--output FILE]"
    )
    parser.add_argument("workspace", help="The Bitbucket workspace name.")
    parser.add_argument("number_of_days", type=int, nargs='?', default=90,
                        help="Number of days to look over (default: 90, Semgrep's billing window).")
    parser.add_argument("--output", dest="output_filename", default=None,
                        help="Optional JSON file to write the report to (defaults to a timestamped file).")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG,
        format='%(asctime)s - %(levelname)s - %(message)s',
        datefmt='%Y-%m-%d %H:%M:%S'
    )

    token = os.environ.get("BITBUCKET_ACCESS_TOKEN")
    if not token:
        raise ValueError("Please set your BITBUCKET_ACCESS_TOKEN as an environment variable.")

    report_contributors(args.workspace, args.number_of_days, token, args.output_filename)
