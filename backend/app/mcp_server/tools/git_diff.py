from pathlib import Path
import subprocess


def get_git_recent_diff(repo: Path, limit: int) -> list[dict]:
    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "--no-pager", *args], cwd=repo, check=True, timeout=5,
            capture_output=True, encoding="utf8", errors="replace"
        ).stdout

    history = git("log", f"-{limit}", "--format=%H%x09%ct%x09%s", "HEAD", "--")
    commits = []
    for line in history.splitlines():
        sha, ts, subject = line.split("\t", 2)
        diff = git("show", "--no-ext-diff", "--no-textconv", "--format=", sha, "--")
        commits.append(dict(sha=sha, timestamp=int(ts), subject=subject, diff=diff))
    return commits
