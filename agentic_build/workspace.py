"""The run's git repository: the only record of what agents changed.

Every step ends in a commit. Resuming a step resets to the last commit, so
partial edits from an interrupted session are discarded rather than trusted.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

IGNORED = ".agentic/\nnode_modules/\n__pycache__/\n*.pyc\n.venv/\n.pytest_cache/\n"


class Workspace:
    def __init__(self, path: str | Path):
        self.path = Path(path).resolve()

    def _git(self, *args, check=True, cwd=None):
        env = {**os.environ, "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
               "GIT_AUTHOR_NAME": "agentic-build", "GIT_AUTHOR_EMAIL": "agentic-build@localhost",
               "GIT_COMMITTER_NAME": "agentic-build", "GIT_COMMITTER_EMAIL": "agentic-build@localhost"}
        result = subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "core.safecrlf=false", *args],
                                cwd=cwd or self.path, env=env, capture_output=True, text=True,
                                encoding="utf-8", errors="replace")
        if check and result.returncode:
            raise RuntimeError(f"git {' '.join(args)} failed: {result.stderr.strip()[-800:]}")
        return result.stdout

    def init(self) -> str:
        self.path.mkdir(parents=True, exist_ok=False)
        self._git("init", "--quiet", "--initial-branch=main")
        (self.path / ".gitignore").write_text(IGNORED, encoding="utf-8")
        return self.commit("Empty project")

    @property
    def agentic(self) -> Path:
        path = self.path / ".agentic"
        path.mkdir(exist_ok=True)
        return path

    def head(self) -> str:
        return self._git("rev-parse", "HEAD").strip()

    def commit(self, message: str) -> str:
        self._git("add", "-A")
        self._git("commit", "--quiet", "--allow-empty", "-m", message)
        return self.head()

    def reset(self, sha: str) -> None:
        """Discard everything after `sha`, keeping ignored files such as dependencies and .agentic/."""
        self._git("reset", "--quiet", "--hard", sha)
        self._git("clean", "--quiet", "-fd")

    def changed_paths(self, since: str) -> list[str]:
        """Committed, staged, unstaged and untracked changes relative to `since`."""
        tracked = self._git("diff", "--name-only", "--no-renames", since).splitlines()
        untracked = self._git("ls-files", "--others", "--exclude-standard").splitlines()
        return sorted({p for p in tracked + untracked if p})

    def restore(self, paths: list[str], sha: str) -> None:
        """Put `paths` back exactly as they were at `sha`, deleting files that did not exist."""
        existing = set(self._git("ls-tree", "-r", "--name-only", sha).splitlines())
        for path in paths:
            if path in existing:
                self._git("checkout", sha, "--", path)
            else:
                target = self.path / path
                if target.is_file() or target.is_symlink():
                    target.unlink()

    def diff(self, since: str, exclude: str | None = None) -> str:
        args = ["diff", "--no-color", since, "--", "."]
        if exclude:
            args.append(f":(exclude){exclude}")
        return self._git(*args)

    def tree_hash(self, prefix: str) -> str:
        """Content hash of every file under `prefix` in the working tree."""
        root = self.path / prefix
        digest = hashlib.sha256()
        if root.is_dir():
            for file in sorted(p for p in root.rglob("*") if p.is_file() and "__pycache__" not in p.parts):
                digest.update(file.relative_to(self.path).as_posix().encode())
                digest.update(b"\0" + hashlib.sha256(file.read_bytes()).digest())
        return digest.hexdigest()

    def snapshot_with(self, sha: str, prefix: str) -> "Snapshot":
        """A temporary checkout of `sha` plus the current files under `prefix`."""
        return Snapshot(self, sha, prefix)


class Snapshot:
    def __init__(self, workspace: Workspace, sha: str, prefix: str):
        self.workspace, self.sha, self.prefix = workspace, sha, prefix
        self.path: Path | None = None

    def __enter__(self) -> Path:
        self.path = Path(tempfile.mkdtemp(prefix="agentic-red-")) / "tree"
        self.workspace._git("worktree", "add", "--quiet", "--detach", str(self.path), self.sha)
        source = self.workspace.path / self.prefix
        if source.is_dir():
            shutil.copytree(source, self.path / self.prefix, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("__pycache__"))
        tools = self.workspace.path / ".agentic" / "tools"
        if tools.is_dir():
            shutil.copytree(tools, self.path / ".agentic" / "tools", dirs_exist_ok=True)
        return self.path

    def __exit__(self, *_):
        self.workspace._git("worktree", "remove", "--force", str(self.path), check=False)
        shutil.rmtree(self.path.parent, ignore_errors=True)
        self.workspace._git("worktree", "prune", check=False)


def matches(path: str, prefix: str) -> bool:
    prefix = prefix.strip("/")
    return path == prefix or path.startswith(prefix + "/")
