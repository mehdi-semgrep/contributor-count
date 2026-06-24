"""
GitLab Contributor Count
------------------------
Counts unique human contributors across PRIVATE projects in all groups of a
GitLab instance over a rolling window (default 90 days), aligned to how Semgrep
calculates contributors for licensing.

Methodology alignment (changed from the original):
- Only PRIVATE projects are counted (visibility == 'private'); public/internal excluded.
- Bots and automation accounts are excluded.
- Contributors are deduplicated by email local-part (falling back to author name).

Setup:
- pip3 install requests
- export GITLAB_PRIVATE_TOKEN=...   (token needs read_api scope)
- Run: python3 gitlab_contributor_count.py BASE_URL [NUMBER_OF_DAYS]
  e.g. python3 gitlab_contributor_count.py https://gitlab.example.com 90
  NUMBER_OF_DAYS defaults to 90 (Semgrep's billing window).
"""
import requests
import time
import csv
import os
import re
import argparse
from datetime import datetime, timedelta
from collections import defaultdict
import logging

# --- Semgrep methodology helpers -------------------------------------------
_BOT_PATTERNS = re.compile(
    r"(\[bot\]|(^|[\W_])bot([\W_]|$)|bot@|dependabot|renovate|github-actions|"
    r"gitlab-ci|semgrep-ci|snyk-bot|mergify|greenkeeper|whitesource|imgbot|"
    r"netlify|vercel|codecov|circleci|travis-ci|jenkins|service[\W_]?account|"
    r"automation)",
    re.IGNORECASE,
)

def is_bot(*identifiers):
    for ident in identifiers:
        if ident and _BOT_PATTERNS.search(str(ident)):
            return True
    return False

def normalize_identity(email=None, name=None):
    if email:
        local = email.strip().lower().split("@", 1)[0]
        if "+" in local:
            local = local.split("+", 1)[1]
        if local:
            return local
    if name:
        return name.strip().lower()
    return None
# ---------------------------------------------------------------------------


class GitLabContributorCounter:
    def __init__(self, base_url, private_token, days):
        self.base_url = base_url
        self.headers = {"PRIVATE-TOKEN": private_token}
        self.days = days
        self.since_date = (datetime.now() - timedelta(days=days)).isoformat()

        logging.basicConfig(level=logging.INFO,
                            format='%(asctime)s - %(levelname)s - %(message)s',
                            handlers=[
                                logging.FileHandler("gitlab_contributor_count.log"),
                                logging.StreamHandler()
                            ])
        self.logger = logging.getLogger(__name__)

    def get_all_groups(self):
        groups = []
        page = 1
        while True:
            response = self.make_request(f"{self.base_url}/api/v4/groups?page={page}&per_page=100")
            if not response:
                break
            groups.extend(response)
            page += 1
        self.logger.debug(f"Retrieved {len(groups)} groups")
        return groups

    def get_all_projects(self, group):
        """Return only PRIVATE projects in the group. Public/internal are excluded."""
        projects = []
        page = 1
        while True:
            response = self.make_request(f"{self.base_url}/api/v4/groups/{group['id']}/projects?page={page}&per_page=100")
            if not response:
                break
            projects.extend(response)
            page += 1
        private_projects = [p for p in projects if p.get('visibility') == 'private']
        self.logger.info(f"Retrieved {len(private_projects)} private projects (of {len(projects)} total) for group '{group['name']}' (ID: {group['id']})")
        return private_projects

    def get_commits(self, project):
        commits = []
        page = 1
        while True:
            response = self.make_request(f"{self.base_url}/api/v4/projects/{project['id']}/repository/commits?since={self.since_date}&page={page}&per_page=100")
            if not response:
                break
            commits.extend(response)
            page += 1
        self.logger.info(f"Retrieved {len(commits)} commits for project '{project['name']}' (ID: {project['id']})")
        return commits

    def make_request(self, url, retries=5):
        response = None
        for attempt in range(retries):
            try:
                response = requests.get(url, headers=self.headers)
                response.raise_for_status()
                return response.json()
            except requests.exceptions.RequestException as e:
                if response is not None and response.status_code == 429:
                    wait_time = 2 ** attempt
                    self.logger.warning(f"Rate limit exceeded. Waiting for {wait_time} seconds.")
                    time.sleep(wait_time)
                else:
                    self.logger.error(f"Error making request: {e}")
                    return None
        self.logger.error(f"Max retries reached for URL: {url}")
        return None

    def count_contributors(self):
        all_contributors = set()
        repo_contributors = defaultdict(set)

        groups = self.get_all_groups()
        for group in groups:
            projects = self.get_all_projects(group)
            for project in projects:
                commits = self.get_commits(project)
                for commit in commits:
                    name = commit.get('author_name')
                    email = commit.get('author_email')
                    # Exclude bots / automation.
                    if is_bot(name, email):
                        continue
                    contributor = normalize_identity(email=email, name=name)
                    if not contributor:
                        continue
                    all_contributors.add(contributor)
                    repo_contributors[project['path_with_namespace']].add(contributor)

                self.logger.info(f"Repository: {project['path_with_namespace']} - Contributors: {len(repo_contributors[project['path_with_namespace']])}")

        self.logger.info(f"Total unique contributors: {len(all_contributors)}")
        return all_contributors, repo_contributors

    def write_to_csv(self, all_contributors, repo_contributors):
        with open('contributor_summary.csv', 'w', newline='') as csvfile:
            writer = csv.writer(csvfile)
            writer.writerow(['Repository', 'Number of Contributors', 'Contributors'])
            for repo, contributors in repo_contributors.items():
                writer.writerow([repo, len(contributors), ', '.join(sorted(contributors))])
            writer.writerow([])
            writer.writerow(['Total Unique Contributors', len(all_contributors)])
            writer.writerow(['All Contributors', ', '.join(sorted(all_contributors))])

    def run(self):
        self.logger.info(f"Starting contributor count for the last {self.days} days (private projects, bots excluded)")
        all_contributors, repo_contributors = self.count_contributors()
        self.write_to_csv(all_contributors, repo_contributors)
        self.logger.info(f"Total unique contributors in the last {self.days} days: {len(all_contributors)}")
        self.logger.info(f"Results written to contributor_summary.csv")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Count unique human contributors across PRIVATE GitLab projects."
    )
    parser.add_argument("base_url", help="GitLab instance URL, e.g. https://gitlab.example.com")
    parser.add_argument("number_of_days", type=int, nargs='?', default=90,
                        help="Number of days to look over (default: 90, Semgrep's billing window).")
    args = parser.parse_args()

    token = os.environ.get("GITLAB_PRIVATE_TOKEN")
    if not token:
        raise ValueError("Please set your GITLAB_PRIVATE_TOKEN as an environment variable.")

    counter = GitLabContributorCounter(args.base_url.rstrip("/"), token, args.number_of_days)
    counter.run()
