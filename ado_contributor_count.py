"""
Azure DevOps Contributors Script
---------------------------------
Counts unique human contributors across PRIVATE repositories in an Azure DevOps
organization/project over a rolling window (default 90 days), aligned to how
Semgrep calculates contributors for licensing.

Methodology alignment (changed from the original):
- Only repos in PRIVATE projects are counted (project visibility == 'private').
  ADO repos are private by default, so repos with unknown visibility are kept.
- Bots and automation accounts are excluded.
- Window defaults to 90 days (Semgrep's billing window) instead of being required.
- Deduplication by lowercased author email (already present) is retained.

Requirements: Python 3.x, requests
Token scopes: Code (Read), Graph (Read), Git (Read), Project and Team (Read)

Before running:
- export AZURE_PERSONAL_ACCESS_TOKEN=...
- Run: python3 ado_contributor_count.py ORG_NAME PROJECT_NAME [NUMBER_OF_DAYS] [--output FILE]
  NUMBER_OF_DAYS defaults to 90.
"""
import requests
import os
import re
from datetime import datetime, timedelta
import argparse
import json
import base64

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
# ---------------------------------------------------------------------------


class AzureDevOpsAPI:
    def __init__(self, org_name, project_name, token):
        self.org_name = org_name
        self.project_name = project_name

        print(f"\nInitializing connection to Azure DevOps...")
        print(f"Organization: {org_name}")
        print(f"Project: {project_name}")

        token = token.strip()
        if not token:
            raise ValueError("Token is empty")
        print(f"Token length: {len(token)} characters")

        token_bytes = f":{token}".encode('ascii')
        base64_token = base64.b64encode(token_bytes).decode('ascii')

        self.headers = {
            'Authorization': f'Basic {base64_token}',
            'Accept': 'application/json',
            'Content-Type': 'application/json'
        }
        self.base_url = f"https://dev.azure.com/{org_name}"
        self.test_connection()

    def test_connection(self):
        """Test basic connectivity to Azure DevOps."""
        print("\nTesting Azure DevOps connection...")
        org_url = f"https://dev.azure.com/{self.org_name}/_apis/projects?api-version=7.1"
        print(f"Testing organization access: {org_url}")
        try:
            response = requests.get(org_url, headers=self.headers)
            print(f"Organization access status code: {response.status_code}")
            if response.status_code != 200:
                print("\nAuthentication Error Details:")
                print(f"Full response: {response.text}")
                raise ValueError(f"Organization access failed with status code: {response.status_code}")
        except requests.exceptions.RequestException as e:
            print(f"Connection error: {str(e)}")
            raise

    def get_repositories(self):
        """Fetch repositories in the project, keeping only those in PRIVATE projects."""
        repositories = []
        page = 1
        while True:
            url = f"{self.base_url}/{self.project_name}/_apis/git/repositories"
            params = {
                'api-version': '7.1',
                '$top': 100,
                '$skip': (page - 1) * 100
            }
            print(f"\nFetching repositories page {page}...")
            try:
                response = requests.get(url, headers=self.headers, params=params)
                print(f"Repository request status code: {response.status_code}")
                if response.status_code != 200:
                    print(f"Error response content: {response.text}")
                    raise ValueError(f"Error fetching repositories. Status code: {response.status_code}")
                data = response.json()
                page_repos = data['value']
                repositories.extend(page_repos)
                if len(page_repos) < 100:
                    break
                page += 1
            except requests.exceptions.RequestException as e:
                print(f"Repository request error: {str(e)}")
                raise

        # Keep only repos in private projects. ADO repos are private by default,
        # so treat unknown/missing visibility as private.
        private_repos = [
            r for r in repositories
            if str(r.get('project', {}).get('visibility', 'private')).lower() == 'private'
        ]
        print(f"Successfully found {len(private_repos)} private repositories (of {len(repositories)} total)")
        return private_repos

    def get_repository_commits(self, repo_id, since_date):
        """Fetch commits for a specific repository since the given date."""
        all_commits = []
        page = 1
        while True:
            url = f"{self.base_url}/{self.project_name}/_apis/git/repositories/{repo_id}/commits"
            params = {
                'api-version': '7.1',
                'searchCriteria.fromDate': since_date,
                '$top': 100,
                '$skip': (page - 1) * 100
            }
            response = requests.get(url, headers=self.headers, params=params)
            if response.status_code != 200:
                print(f"Error fetching commits for repo {repo_id}. Status code: {response.status_code}")
                return []
            data = response.json()
            page_commits = data['value']
            all_commits.extend(page_commits)
            if len(page_commits) < 100:
                break
            page += 1
            if page % 5 == 0:
                print(f"  Retrieved {len(all_commits)} commits so far...")
        return all_commits

    def get_commit_authors(self, repo_id, since_date):
        """Get unique human commit authors (by email) for a repository, bots excluded."""
        commits = self.get_repository_commits(repo_id, since_date)
        authors = set()
        for commit in commits:
            author = commit.get('author', {})
            email = author.get('email')
            name = author.get('name')
            if not email:
                continue
            if is_bot(name, email):
                continue
            authors.add(email.lower())
        print(f"  Found {len(commits)} total commits from {len(authors)} unique human authors")
        return authors


def report_contributors(org_name, project_name, number_of_days, output_file):
    token = os.environ.get("AZURE_PERSONAL_ACCESS_TOKEN")
    if not token:
        raise ValueError("Please set your AZURE_PERSONAL_ACCESS_TOKEN as an environment variable.")

    print(f"Connecting to Azure DevOps organization: {org_name}")
    print(f"Project: {project_name}")

    try:
        azure_client = AzureDevOpsAPI(org_name, project_name, token)

        from datetime import timezone
        since_date = (datetime.now(timezone.utc) - timedelta(days=number_of_days)).isoformat()

        repositories = azure_client.get_repositories()
        print(f"\nFound {len(repositories)} private repositories")

        all_contributors = set()
        repo_stats = []
        for repo in repositories:
            print(f"\nProcessing repository: {repo['name']}")
            authors = azure_client.get_commit_authors(repo['id'], since_date)
            all_contributors.update(authors)
            repo_stats.append({
                "name": repo['name'],
                "contributors": len(authors),
                "contributor_emails": sorted(authors)
            })
            print(f"Found {len(authors)} contributors in this repository")

        output_data = {
            "organization": org_name,
            "project": project_name,
            "date": datetime.today().date().strftime('%Y-%m-%d'),
            "number_of_days_history": number_of_days,
            "scope": "private repositories only; bots excluded",
            "total_contributors": len(all_contributors),
            "total_repositories": len(repositories),
            "repositories": repo_stats,
            "all_contributor_emails": sorted(all_contributors)
        }

        if output_file:
            with open(output_file, 'w') as file:
                json.dump(output_data, file, indent=2)

        print(f"\nContributor Report for {org_name}/{project_name}")
        print(f"Period: Last {number_of_days} days (private repos, bots excluded)")
        print(f"Total repositories: {len(repositories)}")
        print(f"Total unique contributors: {len(all_contributors)}")
        print("\nRepository breakdown:")
        for repo in repo_stats:
            print(f"- {repo['name']}: {repo['contributors']} contributors")

    except Exception as e:
        print(f"\nError: {str(e)}")
        raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description="Get unique human contributors from Azure DevOps PRIVATE repositories.")
    parser.add_argument("org_name", help="The name of the Azure DevOps organization.")
    parser.add_argument("project_name", help="The name of the Azure DevOps project.")
    parser.add_argument("number_of_days", type=int, nargs='?', default=90,
                        help="Number of days to look over (default: 90, Semgrep's billing window).")
    parser.add_argument("--output", dest="output_filename", default=None,
                        help="Optional JSON file to write the full report to.")
    args = parser.parse_args()
    report_contributors(args.org_name, args.project_name, args.number_of_days, args.output_filename)
