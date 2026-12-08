"""Git-backed artwork archive and the comparison tree.

The original cabinet delivery is archived as a commit on ``main`` together
with the exact per-tile segment payloads.  A comparison branch
``compare/segment-replace`` is cut from that original commit and checked out
in a separate ``git worktree``; there one delivery segment is replaced by its
new version.  Tree diffs, blob-hash equality for unchanged segments and
ancestry checks establish that the continuation is the SAME complete artwork
lineage (one artwork, one tile layout, one ancestor commit) rather than a
second submission.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .artwork import (
    TILE_RECTS,
    AssemblyResult,
    TileFrame,
    assemble_frames,
    segment_text_to_frame,
)
from .errors import DeskError


class GitError(DeskError):
    code = "GIT_ARCHIVE_ERROR"
    exit_code = 22


@dataclass
class NameStatus:
    status: str
    path: str


class GitArchive:
    def __init__(self, repo_dir: str | Path):
        self.repo = Path(repo_dir)

    # -- low level ---------------------------------------------------------

    def git(
        self,
        *args: str,
        cwd: str | Path | None = None,
        check: bool = True,
    ) -> subprocess.CompletedProcess:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(cwd or self.repo),
            text=True,
            capture_output=True,
        )
        if check and proc.returncode != 0:
            raise GitError(
                f"git {' '.join(args)} failed: {proc.stderr.strip() or proc.stdout.strip()}",
                git_args=list(args),
                returncode=proc.returncode,
            )
        return proc

    def init(self) -> "GitArchive":
        self.repo.mkdir(parents=True, exist_ok=True)
        self.git("init", "-b", "main")
        self.git("config", "user.email", "image-desk-archive@example.local")
        self.git("config", "user.name", "验图台归档员")
        self.git("config", "commit.gpgsign", "false")
        return self

    def write_file(self, relpath: str, data: str | bytes, mode: int = 0o644) -> Path:
        path = self.repo / relpath
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, str):
            path.write_text(data, encoding="utf-8")
        else:
            path.write_bytes(data)
        try:
            path.chmod(mode)
        except OSError:
            pass
        return path

    def head_sha(self, ref: str = "HEAD") -> str:
        return self.git("rev-parse", ref).stdout.strip()

    def blob_sha(self, ref: str, relpath: str) -> Optional[str]:
        proc = self.git("rev-parse", f"{ref}:{relpath}", check=False)
        if proc.returncode != 0:
            return None
        return proc.stdout.strip()

    def show(self, ref: str, relpath: str) -> bytes:
        return self.git("show", f"{ref}:{relpath}").stdout.encode("utf-8", "surrogateescape")

    def show_text(self, ref: str, relpath: str) -> str:
        return self.git("show", f"{ref}:{relpath}").stdout

    def show_bytes(self, ref: str, relpath: str) -> bytes:
        proc = subprocess.run(
            ["git", "show", f"{ref}:{relpath}"],
            cwd=str(self.repo),
            capture_output=True,
        )
        if proc.returncode != 0:
            raise GitError(
                f"git show {ref}:{relpath} failed: {proc.stderr.decode('utf-8', 'replace')}"
            )
        return proc.stdout

    def commit_all(self, message: str) -> str:
        self.git("add", "-A")
        status = self.git("status", "--porcelain").stdout
        if not status.strip():
            return self.head_sha()
        self.git("commit", "-m", message)
        return self.head_sha()

    def create_branch(self, name: str, start: str = "main") -> None:
        self.git("branch", name, start)

    def add_worktree(self, path: str | Path, branch: str) -> Path:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        self.git("worktree", "add", str(target), branch)
        return target

    def is_ancestor(self, base: str, tip: str) -> bool:
        proc = self.git("merge-base", "--is-ancestor", base, tip, check=False)
        return proc.returncode == 0

    def name_status(self, base: str, tip: str) -> List[NameStatus]:
        out = self.git("diff", "--name-status", f"{base}..{tip}").stdout
        items: List[NameStatus] = []
        for line in out.splitlines():
            parts = line.split("\t")
            if len(parts) >= 2:
                items.append(NameStatus(status=parts[0], path=parts[-1]))
        return items

    def diff_stat(self, base: str, tip: str) -> str:
        return self.git("diff", "--stat", f"{base}..{tip}").stdout.strip()

    def worktree_list(self) -> str:
        return self.git("worktree", "list", "--porcelain").stdout.strip()

    def log_graph(self, ref: str = "--all") -> str:
        return self.git("log", ref, "--oneline", "--decorate", "--graph").stdout.strip()

    # -- tree-level assembly / provenance ----------------------------------

    TILE_PATH_TEMPLATE = "tiles/tile-{index}.frame.b64"

    def tile_path(self, index: int) -> str:
        return self.TILE_PATH_TEMPLATE.format(index=index)

    def assemble_tree(self, ref: str = "HEAD") -> AssemblyResult:
        """Read the four archived tile segment payloads at ``ref`` and assemble
        the complete image from the Git tree itself."""
        frames: List[TileFrame] = []
        for index in range(4):
            text = self.show_text(ref, self.tile_path(index)).strip()
            frames.append(segment_text_to_frame(text))
        return assemble_frames(frames)

    def change_range_for_tile(self, tile_index: int) -> Dict[str, Any]:
        rect = TILE_RECTS[tile_index]
        return {
            "tile_index": tile_index,
            "segment_path": self.tile_path(tile_index),
            "rect": rect.to_dict(),
            "rect_id": f"R-TILE-{tile_index}",
            "canvas": {"width": 96, "height": 64},
        }


def open_worktree(worktree_dir: str | Path) -> GitArchive:
    """A worktree directory is itself a git working tree (``.git`` is a file)."""
    return GitArchive(worktree_dir)
