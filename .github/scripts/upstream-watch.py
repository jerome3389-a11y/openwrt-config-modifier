#!/usr/bin/env python3
"""Upstream watch for openwrt-config-modifier.

Weekly check: for each upstream source the tool's rules are derived
from, compare the last-checked commit with the newest commit touching
that path. If anything moved, open a GitHub Issue listing the new
commits. The Issue is a tripwire for review -- it never changes the
tool itself. Rule changes still need a human (or Muse) to verify the
semantics against source before they are applied.

State lives in .github/upstream-state.json (source id -> last seen
commit). First run with no state just records current HEADs and
opens no Issue.
"""

import json
import os
import sys
import urllib.error
import urllib.request
from datetime import date

API = "https://api.github.com"
STATE_PATH = ".github/upstream-state.json"

# Sources the tool's knowledge base is grounded in (see index.html
# "verified reference (knowledge base)" comment). Only git-tracked
# sources are watched; the OpenWrt wiki pages the KB also cites are
# DokuWiki, not git, so they are out of scope for this check.
SOURCES = {
    "openwrt-dhcp-conf": {
        "repo": "openwrt/openwrt", "branch": "main",
        "path": "package/network/services/dnsmasq/files/dhcp.conf",
        "label": "dnsmasq dhcp.conf (DHCP stock config)",
    },
    "openwrt-dropbear": {
        "repo": "openwrt/openwrt", "branch": "main",
        "path": "package/network/services/dropbear/files/dropbear.config",
        "label": "dropbear stock config",
    },
    "openwrt-netifd": {
        "repo": "openwrt/openwrt", "branch": "main",
        "path": "package/network/config/netifd",
        "label": "netifd (network config handler)",
    },
    "openwrt-mac80211": {
        "repo": "openwrt/openwrt", "branch": "main",
        "path": "package/kernel/mac80211",
        "label": "mac80211 / ath11k (wireless)",
    },
    "firewall4": {
        "repo": "openwrt/firewall4", "branch": "master",
        "path": "root/etc/config/firewall",
        "label": "firewall4 stock config",
    },
    "odhcpd-readme": {
        "repo": "openwrt/odhcpd", "branch": "master",
        "path": "README.md",
        "label": "odhcpd README (UCI tables)",
    },
    "luci-wireless": {
        "repo": "openwrt/luci", "branch": "master",
        "path": "modules/luci-mod-network/htdocs/luci-static/resources/view/network/wireless.js",
        "label": "LuCI wireless view",
    },
    "luci-network": {
        "repo": "openwrt/luci", "branch": "master",
        "path": "modules/luci-mod-network/htdocs/luci-static/resources/view/network",
        "label": "LuCI network views",
    },
}


def api_get(url, token):
    req = urllib.request.Request(url)
    req.add_header("Accept", "application/vnd.github+json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def api_post(url, token, payload):
    data = json.dumps(payload).encode()
    req = urllib.request.Request(url, data=data, method="POST")
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.load(resp)


def commits_on_path(repo, branch, path, token, per_page=50):
    url = (f"{API}/repos/{repo}/commits?sha={branch}"
           f"&path={urllib.request.quote(path)}&per_page={per_page}")
    return api_get(url, token)


def main():
    token = os.environ.get("GITHUB_TOKEN", "")
    repo_full = os.environ.get("GITHUB_REPOSITORY", "")
    if not repo_full:
        print("GITHUB_REPOSITORY not set", file=sys.stderr)
        return 1

    # Load state (empty dict on first run).
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            state = json.load(f)
    except FileNotFoundError:
        state = {}
    first_run = not state

    changes = {}   # source id -> list of new commits (newest first)
    new_state = {}
    for sid, src in SOURCES.items():
        try:
            commits = commits_on_path(
                src["repo"], src["branch"], src["path"], token)
        except urllib.error.HTTPError as e:
            print(f"{sid}: API error {e.code}, skipping", file=sys.stderr)
            # Keep old state for this source so it is retried next run.
            if sid in state:
                new_state[sid] = state[sid]
            continue
        if not commits:
            print(f"{sid}: no commits returned, skipping", file=sys.stderr)
            if sid in state:
                new_state[sid] = state[sid]
            continue
        latest = commits[0]["sha"]
        new_state[sid] = {
            "repo": src["repo"], "branch": src["branch"],
            "path": src["path"], "sha": latest,
        }
        old_sha = state.get(sid, {}).get("sha")
        if first_run or not old_sha:
            # Bootstrap: record HEAD, report nothing.
            continue
        if old_sha == latest:
            continue
        # New commits are those before old_sha in the list.
        new = []
        for c in commits:
            if c["sha"] == old_sha:
                break
            new.append(c)
        else:
            # old_sha not in the returned page; cap the report.
            new = new[:20]
        if new:
            changes[sid] = new
            print(f"{sid}: {len(new)} new commit(s)")

    # Persist state (workflow commits it back).
    with open(STATE_PATH, "w", encoding="utf-8") as f:
        json.dump(new_state, f, indent=2)
        f.write("\n")

    if first_run:
        print("First run: recorded current HEADs, no Issue opened.")
        return 0
    if not changes:
        print("No upstream changes.")
        return 0

    # Build the Issue body.
    lines = [
        "Upstream sources the config-modifier rules are grounded in "
        "have new commits since the last check.",
        "",
        "This Issue is a tripwire for review. It does not change the "
        "tool. Before any rule is updated, verify the change against "
        "the upstream source and decide what it means for validation.",
        "",
    ]
    for sid, commits in changes.items():
        src = SOURCES[sid]
        lines.append(f"## {src['label']}")
        lines.append(f"{src['repo']} `{src['branch']}` `{src['path']}`")
        lines.append("")
        for c in commits:
            sha = c["sha"][:12]
            msg = c["commit"]["message"].splitlines()[0]
            d = c["commit"]["committer"]["date"][:10]
            url = c["html_url"]
            lines.append(f"- {d} `{sha}` {msg} ({url})")
        lines.append("")
    body = "\n".join(lines)
    title = f"Upstream changes detected ({date.today().isoformat()})"

    # Ensure the label exists (ignore failure), then open the Issue.
    try:
        api_post(f"{API}/repos/{repo_full}/labels", token, {
            "name": "upstream-watch",
            "color": "0e8a16",
            "description": "Upstream source moved; rules may need review",
        })
    except urllib.error.HTTPError:
        pass
    issue = api_post(f"{API}/repos/{repo_full}/issues", token, {
        "title": title, "body": body, "labels": ["upstream-watch"],
    })
    print(f"Issue opened: {issue.get('html_url')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
