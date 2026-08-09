#!/usr/bin/env python3
"""List comments on a GitHub issue."""
import json
import subprocess
import sys
import os

token = os.environ["GITHUB_TOKEN"]
issue = sys.argv[1] if len(sys.argv) > 1 else "3219"

cmd = [
    "curl", "-sS",
    "-H", f"Authorization: token {token}",
    "-H", "Accept: application/vnd.github+json",
    "-H", "X-GitHub-Api-Version: 2022-11-28",
    f"https://api.github.com/repos/Untrivial-ai/agent-orchestrator/issues/{issue}/comments?per_page=100",
]
data = json.loads(subprocess.check_output(cmd))
print(f"Total comments on issue #{issue}: {len(data)}")
for i, c in enumerate(data):
    print(f"\n--- comment {i} (id={c['id']}, author={c['user']['login']}, created={c['created_at']}, updated={c.get('updated_at')}) ---")
    body = c.get('body', '')
    print(f"body_repr: {repr(body)}")
