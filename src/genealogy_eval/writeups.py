"""Read a team's public write-up at a specific GitHub revision."""

from functools import lru_cache
from http.client import HTTPException, HTTPSConnection
from os import environ
from pathlib import PurePosixPath
from re import fullmatch, sub
from subprocess import CalledProcessError, CompletedProcess, SubprocessError, run
from tempfile import TemporaryDirectory
from time import monotonic
from urllib.parse import quote

from .errors import OrganizerError


def _read(host: str, path: str, accept: str, limit: int) -> bytes | None:
    connection = HTTPSConnection(host, timeout=6)
    try:
        connection.request(
            "GET", path, headers={"User-Agent": "genealogy-evaluator", "Accept": accept}
        )
        response = connection.getresponse()
        if response.status == 404:
            return None
        if response.status != 200:
            raise ValueError("GitHub request failed.")
        data = response.read(limit + 1)
        if len(data) > limit:
            raise ValueError("GitHub response exceeded its size limit.")
        return data
    finally:
        connection.close()


def _document(repo: str, revision: str, path: str) -> dict[str, str] | None:
    escaped = quote(path, safe="/")
    markdown = _read(
        "raw.githubusercontent.com", f"/{repo}/{revision}/{escaped}", "text/plain", 1_048_576
    )
    if markdown is None:
        return None
    return {
        "commit": revision,
        "url": f"https://github.com/{repo}/blob/{revision}/{escaped}",
        "markdown": markdown.decode("utf-8-sig"),
    }


def _repository_snapshot(repo: str) -> tuple[str, list[str]] | None:
    env = dict(
        environ,
        GIT_CONFIG_GLOBAL="/dev/null",
        GIT_CONFIG_NOSYSTEM="1",
        GIT_TERMINAL_PROMPT="0",
        LC_ALL="C",
    )
    with TemporaryDirectory(prefix="genealogy-writeup-") as directory:

        def git(*args: str, check: bool = True) -> CompletedProcess[bytes]:
            return run(
                ["git", *args],
                cwd=directory,
                env=env,
                capture_output=True,
                check=check,
                timeout=10,
            )

        # Git can list the default branch without using the anonymous REST quota or fetching file contents.
        try:
            git(
                "clone",
                "--bare",
                "--quiet",
                "--no-tags",
                "--depth=1",
                "--filter=blob:none",
                "--template=",
                f"https://github.com/{repo}.git",
                ".",
            )
        except CalledProcessError as error:
            if b"could not read Username for 'https://github.com'" in error.stderr:
                return None
            raise

        head = git("rev-parse", "--verify", "--quiet", "HEAD", check=False)
        if head.returncode == 1:
            return None
        head.check_returncode()
        revision = head.stdout.decode("ascii").strip()
        if not fullmatch(r"[a-f0-9]{40}", revision):
            raise ValueError("GitHub returned an invalid commit.")

        listing = git("ls-tree", "-rz", "--full-tree", revision).stdout
        files = []
        for entry in listing.split(b"\0"):
            if entry:
                header, path = entry.split(b"\t", 1)
                if header.split()[1] == b"blob":
                    files.append(path.decode("utf-8", "replace"))
        return revision, files


def _isolation_path(paths: list[str]) -> str | None:
    preferred = {
        "writeup_isolation": 0,
        "isolation_writeup": 0,
        "write_up_isolation": 0,
        "isolation_write_up": 0,
        "isolation_track": 1,
        "isolation": 1,
        "isolation_prereg": 2,
        "isolation_preregistration": 2,
    }
    candidates = []
    for entry in paths:
        path = PurePosixPath(entry)
        if path.suffix.lower() not in {".md", ".markdown", ".txt"}:
            continue
        stem = sub(r"[-\s]+", "_", path.stem.lower())
        rank = preferred.get(stem)
        if (
            rank is None
            and stem in {"readme", "writeup", "write_up"}
            and any(
                sub(r"[-\s]+", "_", part.lower()) in {"isolation", "isolation_track"}
                for part in path.parts[:-1]
            )
        ):
            rank = 3
        if rank is not None:
            candidates.append((rank, len(path.parts), entry))
    return min(candidates)[2] if candidates else None


@lru_cache(maxsize=64)
def _writeups(repo: str, _minute: int) -> dict[str, object]:
    result: dict[str, object] = {"writeup": None, "isolation_writeup": None}
    snapshot = _repository_snapshot(repo)
    if snapshot is None:
        return result
    revision, files = snapshot
    result["writeup"] = _document(repo, revision, "WRITEUP.md")
    papers = [file for file in files if PurePosixPath(file).name.lower() == "paper.pdf"]
    if papers:
        paper = min(papers, key=lambda file: (file.count("/"), file))
        result["paper"] = {
            "path": paper,
            "commit": revision,
            "url": f"https://github.com/{repo}/blob/{revision}/{quote(paper, safe='/')}",
        }
    path = _isolation_path(files)
    try:
        if path:
            result["isolation_writeup"] = _document(repo, revision, path)
            if result["isolation_writeup"] is None:
                raise ValueError("GitHub returned no file for the isolation write-up.")
    except (OSError, HTTPException, ValueError):
        result["isolation_unavailable"] = True
    return result


def read_writeups(repo_url: str | None) -> dict[str, object]:
    match = fullmatch(r"https://github\.com/([a-zA-Z0-9-]+/[a-zA-Z0-9_.-]+)", repo_url or "")
    if not match:
        return {"writeup": None, "isolation_writeup": None}
    try:
        return _writeups(match[1], int(monotonic()) // 60)
    except (OSError, HTTPException, SubprocessError, ValueError):
        raise OrganizerError(
            502, "github_unavailable", "GitHub could not load this write-up."
        ) from None
