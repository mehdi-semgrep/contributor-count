# contributor-count

Scripts to count unique **human** contributors across an organization's **private**
repositories on GitHub, GitLab, Azure DevOps, and Bitbucket over a rolling window
(default 90 days). The methodology mirrors how Semgrep counts contributors for
licensing: private repos only, bots/automation excluded, and each person
deduplicated to a single identity.

## Scripts

| Platform     | Script                            | Token environment variable      |
| ------------ | --------------------------------- | ------------------------------- |
| GitHub       | `github_recent_contributors.py`   | `GITHUB_PERSONAL_ACCESS_TOKEN`  |
| GitLab       | `gitlab_contributor_count.py`     | `GITLAB_PRIVATE_TOKEN`          |
| Azure DevOps | `ado_contributor_count.py`        | `AZURE_PERSONAL_ACCESS_TOKEN`   |
| Bitbucket    | `bitbucket_contributor_count.py`  | `BITBUCKET_ACCESS_TOKEN`        |
| cgit         | `cgit_contributor_count.py`       | none — git over HTTP / `~/.netrc` |

## Methodology

- **Private repos only** — public/internal repositories are excluded.
- **Bots excluded** — dependabot, renovate, github-actions, CI/service accounts, etc.
- **Deduplicated identities** — someone who commits under multiple emails/logins is
  counted once (by email local-part, falling back to login/name). Contributors using a
  provider's private "noreply" email are counted as real people.
- **Rolling window** — defaults to 90 days.

> **cgit note:** cgit has no REST API, tokens, or private/public distinction. The
> cgit script discovers repos from the index page, clones each one (bare, blobless,
> date-bounded — metadata only), and counts authors via `git log`. The "private repos
> only" filter doesn't apply; every discovered repo is counted. Requires `git` on PATH.
>
> ⚠️ **`cgit_contributor_count.py` is untested end-to-end.** Its unit tests pass and
> repo discovery has been checked against a live cgit instance, but the full
> clone → `git log` → count flow has not been run against a real instance. Treat it as
> experimental and verify results before relying on them.

## Requirements

- Python 3.11+ (the GitHub script uses `datetime.UTC`)
- `pip3 install requests`

Each script reads its token from an environment variable (see the table above) — no
credentials are stored in the code.

## Usage

```bash
# GitHub
export GITHUB_PERSONAL_ACCESS_TOKEN=...   # scopes: repo, read:org, read:user, user:email
python3 github_recent_contributors.py ORG_NAME [NUMBER_OF_DAYS] [--output FILE] [--repos REPO1 REPO2 ...]

# GitLab  (token needs read_api scope)
export GITLAB_PRIVATE_TOKEN=...
python3 gitlab_contributor_count.py https://gitlab.example.com [NUMBER_OF_DAYS]

# Azure DevOps  (scopes: Code/Git/Project read, Graph read)
export AZURE_PERSONAL_ACCESS_TOKEN=...
python3 ado_contributor_count.py ORG_NAME PROJECT_NAME [NUMBER_OF_DAYS] [--output FILE]

# Bitbucket
export BITBUCKET_ACCESS_TOKEN=...
python3 bitbucket_contributor_count.py WORKSPACE [NUMBER_OF_DAYS] [--output FILE]

# cgit  (no token; needs git on PATH)
python3 cgit_contributor_count.py https://git.example.com/cgit [NUMBER_OF_DAYS] \
    [--output FILE] [--repos /repo-a/ /repo-b/] [--clone-base https://git.example.com]
```

`NUMBER_OF_DAYS` defaults to `90` for every script.

## Tests

Offline unit tests for the GitHub and cgit scripts (mocked — no network or token needed):

```bash
python3 -m unittest test_github_recent_contributors test_cgit_contributor_count -v
```
