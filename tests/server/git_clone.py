"""A stand-in for someone's copy of a project's files, for the server tests.

Drives plain git commands, like the app does, so the server's project file
routes can be tested on their own (tests/client/test_local_repo.py tests the
app's own client code).
"""

import os
import subprocess
from pathlib import Path

from fastapi.testclient import TestClient

from tests.server.conftest import Account


def run_git(cwd: Path, *args: str, email: str = "nobody@example.com") -> str:
    """Run git in a clone, as ``email``."""
    env = {
        **{k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_AUTHOR_NAME": "Someone",
        "GIT_AUTHOR_EMAIL": email,
        "GIT_COMMITTER_NAME": "Someone",
        "GIT_COMMITTER_EMAIL": email,
    }
    result = subprocess.run(
        ["git", *args], cwd=cwd, env=env, capture_output=True, check=False, timeout=60
    )
    assert result.returncode == 0, result.stderr.decode()
    return result.stdout.decode().strip()


class Clone:
    """Someone's copy of a project, talking to the server like the app does."""

    def __init__(self, client: TestClient, account: Account, project_id: int, folder: Path):
        self.client, self.account, self.project_id, self.folder = (
            client,
            account,
            project_id,
            folder,
        )
        folder.mkdir(parents=True)
        run_git(folder, "init", "-q", "-b", "main")

    def git(self, *args: str) -> str:
        return run_git(self.folder, *args, email=self.account.email)

    @property
    def origin(self) -> str | None:
        try:
            return self.git("rev-parse", "--verify", "-q", "refs/remotes/origin/main")
        except AssertionError:
            return None

    def pull(self) -> int:
        """Fetch what's new and fast-forward or merge it in. Returns the HTTP status."""
        params = {"have": self.origin} if self.origin else {}
        response = self.client.get(
            f"/projects/{self.project_id}/files/bundle",
            params=params,
            headers=self.account.headers,
        )
        if response.status_code == 200:
            bundle = self.folder.parent / f"{self.folder.name}-pull.bundle"
            bundle.write_bytes(response.content)
            self.git("fetch", "-q", str(bundle), "+refs/heads/main:refs/remotes/origin/main")
            has_commits = subprocess.run(
                ["git", "rev-parse", "-q", "--verify", "HEAD"], cwd=self.folder, check=False
            )
            if has_commits.returncode:
                self.git("reset", "-q", "--hard", "refs/remotes/origin/main")
            else:
                self.git("merge", "-q", "--no-edit", "refs/remotes/origin/main")
        return response.status_code

    def write(self, path: str, data: bytes) -> None:
        target = self.folder / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def commit(self, message: str = "edit") -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.git("rev-parse", "HEAD")

    def bundle(self) -> Path:
        bundle = self.folder.parent / f"{self.folder.name}-push.bundle"
        args = ["bundle", "create", "-q", str(bundle), "main"]
        if self.origin:
            args.append(f"^{self.origin}")
        self.git(*args)
        return bundle

    def push(self, bundle: Path | None = None):
        bundle = bundle or self.bundle()
        with open(bundle, "rb") as f:
            response = self.client.post(
                f"/projects/{self.project_id}/files/push",
                files={"bundle": ("push.bundle", f, "application/octet-stream")},
                headers=self.account.headers,
            )
        # After "merged" the server holds a combining commit this copy hasn't
        # got yet: it arrives with the next pull, like in the app.
        if response.status_code == 200 and response.json()["outcome"] == "fast_forward":
            self.git("update-ref", "refs/remotes/origin/main", response.json()["head"])
        return response
