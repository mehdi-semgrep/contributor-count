"""
cgit Contributor Count
-----------------------
Counts unique human contributors across the repositories served by a cgit web
frontend (e.g. https://git.zx2c4.com, https://git.kernel.org/cgit) over a
rolling window (default 90 days), aligned to how Semgrep calculates
contributors for licensing.

cgit has no REST API and no access tokens, so this script works differently
from the GitHub/GitLab/ADO/Bitbucket scripts:
  1. It discovers repositories by parsing the cgit index page (or you pass them
     explicitly with --repos).
  2. For each repo it does a bare, blobless, date-bounded `git clone` (commit
     metadata only -- no file contents) and reads authors with `git log`.
  3. The same methodology helpers apply: bots/automation excluded, and each
     person deduplicated to one identity (email local-part, falling back to name).

Methodology note: cgit has no concept of private vs public repositories -- access
control lives in the web server in front of it -- so the "private repos only"
filter used by the other scripts does not apply here. Every discovered repo is
counted. For an authenticated cgit/git endpoint, configure credentials via
~/.netrc or a git credential helper; both `requests` and `git` pick those up
automatically.

Setup:
- pip3 install requests   (git must also be on PATH)
- Run: python3 cgit_contributor_count.py CGIT_URL [NUMBER_OF_DAYS] [--output FILE]
                                         [--repos PATH1 PATH2 ...] [--clone-base URL]
  NUMBER_OF_DAYS defaults to 90 (Semgrep's billing window).
  --clone-base overrides the host/path used for cloning when the git endpoint
  differs from the cgit browse URL (some instances serve git from a different path).
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import tempfile
from datetime import datetime, timedelta, timezone
from urllib.parse import urljoin, urlparse

import requests

# --- Semgrep methodology helpers -------------------------------------------
_BOT_PATTERNS = re.compile(
    r"(\[bot\]|(^|[\W_])bot([\W_]|$)|bot@|dependabot|renovate|github-actions|"
    r"gitlab-ci|semgrep-ci|snyk-bot|mergify|greenkeeper|whitesource|imgbot|"
    r"netlify|vercel|codecov|circleci|travis-ci|jenkins|service[\W_]?account|"
    r"automation)",
    re.IGNORECASE,
)

def is_bot(*identifiers):
    """True if any identifier (name, email) looks like a bot/automation."""
    for ident in identifiers:
        if ident and _BOT_PATTERNS.search(str(ident)):
            return True
    return False

def normalize_identity(email=None, name=None):
    """Reduce a commit author to one stable dedup key.
    Prefer email local-part (stripping noreply numeric prefixes), then name."""
    if email:
        local = email.strip().lower().split("@", 1)[0]
        if "+" in local:  # 12345+user@users.noreply.github.com -> user
            local = local.split("+", 1)[1]
        if local:
            return local
    if name:
        return name.strip().lower()
    return None
# ---------------------------------------------------------------------------

# cgit repo links point at the repo summary (a trailing-slash path). These are
# the per-repo *subpages* whose links we must NOT mistake for a repository.
_CGIT_SUBPAGES = {
    "about", "log", "tree", "commit", "diff", "refs", "tag", "snapshot",
    "atom", "patch", "plain", "stats", "blame", "summary", "objects", "info",
}

# Unit/record separators used to parse `git log` output unambiguously.
_FIELD_SEP = "\x1f"
_RECORD_SEP = "\x1e"


def parse_repo_list(html):
    """Extract repo paths (URL paths, e.g. '/pub/scm/foo.git/') from a cgit
    index page. Heuristic: cgit links each repo's summary as a trailing-slash
    anchor; we drop query links, page anchors, and per-repo subpages."""
    repos = []
    seen = set()
    for m in re.finditer(r"<a\b[^>]*\bhref='([^']+)'", html):
        href = m.group(1)
        if "?" in href or not href.endswith("/"):
            continue
        path = urlparse(href).path
        segs = [s for s in path.split("/") if s]
        if not segs:                       # root '/' (header/logo links)
            continue
        if segs[-1] in _CGIT_SUBPAGES:     # '/repo/about/', '/repo/log/', ...
            continue
        if path in seen:
            continue
        seen.add(path)
        repos.append(path)
    return repos


def authors_from_log(log_output):
    """Parse `git log` output (FIELD_SEP between name/email, RECORD_SEP between
    commits) into a set of normalized human-contributor keys, bots excluded."""
    contributors = set()
    for record in log_output.split(_RECORD_SEP):
        record = record.strip("\n")
        if not record:
            continue
        parts = record.split(_FIELD_SEP)
        name = parts[0] if len(parts) > 0 else None
        email = parts[1] if len(parts) > 1 else None
        if is_bot(name, email):
            continue
        key = normalize_identity(email=email, name=name)
        if key:
            contributors.add(key)
    return contributors


def discover_repos(index_url, session):
    """Walk the cgit index (following ?ofs= pagination) and return repo paths."""
    repos = []
    seen = set()
    ofs = 0
    step = None
    while True:
        if ofs:
            sep = "&" if "?" in index_url else "?"
            url = f"{index_url}{sep}ofs={ofs}"
        else:
            url = index_url
        resp = session.get(url, timeout=30)
        resp.raise_for_status()
        page = parse_repo_list(resp.text)
        new = [r for r in page if r not in seen]
        if not new:
            break
        for r in new:
            seen.add(r)
            repos.append(r)
        if step is None:
            step = len(page)
        if not step or len(page) < step:   # last (short) page
            break
        ofs += step
    return repos


def clone_blobless(clone_url, since_iso, dest):
    """Bare, tagless, blobless clone bounded to the window. Falls back
    gracefully when the server doesn't support partial/shallow fetches."""
    attempts = [
        ["--filter=blob:none", f"--shallow-since={since_iso}"],
        [f"--shallow-since={since_iso}"],
        ["--filter=blob:none"],
        [],
    ]
    last_err = None
    for extra in attempts:
        shutil.rmtree(dest, ignore_errors=True)
        cmd = ["git", "clone", "--bare", "--no-tags", *extra, clone_url, dest]
        try:
            subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=1800)
            return
        except subprocess.CalledProcessError as e:
            last_err = e.stderr or str(e)
    raise RuntimeError(f"git clone failed for {clone_url}: {last_err}")


def repo_contributors(clone_url, since_iso, workdir):
    """Clone a repo and return its set of human contributor keys in the window."""
    dest = os.path.join(workdir, "repo.git")
    clone_blobless(clone_url, since_iso, dest)
    fmt = f"--format=%an{_FIELD_SEP}%ae{_RECORD_SEP}"
    out = subprocess.run(
        ["git", "-C", dest, "log", f"--since={since_iso}", fmt],
        check=True, capture_output=True, text=True, timeout=300,
    ).stdout
    shutil.rmtree(dest, ignore_errors=True)
    return authors_from_log(out)


def clone_url_for(repo_path, cgit_url, clone_base=None):
    """Build the git clone URL for a discovered repo path. Defaults to the same
    URL cgit browses; --clone-base overrides the host/path prefix."""
    base = clone_base or cgit_url
    return urljoin(base if base.endswith("/") else base + "/", repo_path.lstrip("/")).rstrip("/")


def count_contributors(cgit_url, number_of_days, repo_paths=None, clone_base=None):
    session = requests.Session()  # honors ~/.netrc for authenticated instances
    if repo_paths:
        repos = [p if p.startswith("/") else "/" + p for p in repo_paths]
        print(f"Using {len(repos)} repo(s) supplied via --repos")
    else:
        print(f"Discovering repositories from cgit index: {cgit_url}")
        repos = discover_repos(cgit_url, session)
        print(f"Discovered {len(repos)} repositories")

    since_iso = (datetime.now(timezone.utc) - timedelta(days=number_of_days)).isoformat()

    all_contributors = set()
    repo_stats = []
    for repo_path in repos:
        name = repo_path.rstrip("/").split("/")[-1]
        clone_url = clone_url_for(repo_path, cgit_url, clone_base)
        print(f"Processing {name} ({clone_url})")
        try:
            with tempfile.TemporaryDirectory() as workdir:
                contributors = repo_contributors(clone_url, since_iso, workdir)
        except (RuntimeError, subprocess.SubprocessError) as e:
            print(f"  ! skipped {name}: {e}")
            continue
        all_contributors |= contributors
        repo_stats.append({"name": name, "path": repo_path, "contributors": len(contributors)})
        print(f"  {len(contributors)} unique human contributors")

    return all_contributors, repo_stats


def report_contributors(cgit_url, number_of_days, output_file=None, repo_paths=None, clone_base=None):
    all_contributors, repo_stats = count_contributors(cgit_url, number_of_days, repo_paths, clone_base)

    if output_file:
        output_data = {
            "cgit_url": cgit_url,
            "date": datetime.today().date().strftime("%Y-%m-%d"),
            "number_of_days_history": number_of_days,
            "scope": "all repositories served by the cgit instance; bots excluded",
            "total_contributors": len(all_contributors),
            "contributors": sorted(all_contributors),
            "repositories": repo_stats,
        }
        with open(output_file, "w") as f:
            json.dump(output_data, f, indent=2)

    print(f"\nTotal unique human contributors (bots excluded) in the last "
          f"{number_of_days} days: {len(all_contributors)}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(
        description="Count unique human contributors across repos served by a cgit instance.",
        usage="%(prog)s CGIT_URL [NUMBER_OF_DAYS] [--output FILE] [--repos PATH ...] [--clone-base URL]",
    )
    parser.add_argument("cgit_url", help="Base URL of the cgit instance, e.g. https://git.zx2c4.com")
    parser.add_argument("number_of_days", type=int, nargs="?", default=90,
                        help="Number of days to look over (default: 90, Semgrep's billing window).")
    parser.add_argument("--output", dest="output_filename", default=None,
                        help="Optional JSON file to write the full report to.")
    parser.add_argument("--repos", nargs="+",
                        help="Optional explicit repo paths (skip index discovery), e.g. /wireguard-tools/")
    parser.add_argument("--clone-base", default=None,
                        help="Override the base URL used for git clone if it differs from CGIT_URL.")
    args = parser.parse_args()

    report_contributors(args.cgit_url.rstrip("/"), args.number_of_days,
                        args.output_filename, args.repos, args.clone_base)
