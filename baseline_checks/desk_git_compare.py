"""Attached drill for the image desk: cut a comparison tree from the original
commit, replace one real tile segment on the branch, and prove the continuation
is the same complete artwork lineage rather than a second submission.

Run:  python3 baseline_checks/desk_git_compare.py
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from image_desk.artwork import (  # noqa: E402
    ARTWORK_ID,
    TILE_COUNT,
    TILE_RECTS,
    draw_artwork,
    draw_tile,
    encode_tile_frame,
    segment_text_to_frame,
    tile_segment_b64,
)
from image_desk.errors import DeskError  # noqa: E402
from image_desk.gitarchive import GitArchive  # noqa: E402
from image_desk.pixels import diff_outside_rect, diff_pixels  # noqa: E402

with tempfile.TemporaryDirectory() as temp:
    root = Path(temp)
    repo = GitArchive(root / "git-archive").init()

    def tile_text(index: int, revision: int) -> str:
        rect = TILE_RECTS[index]
        raw = encode_tile_frame(
            artwork_id=ARTWORK_ID, tile_index=index, tile_count=TILE_COUNT,
            revision=revision, rect=rect, pixels=draw_tile(index, revision).to_rgb(),
        )
        return tile_segment_b64(raw)

    original = [tile_text(i, 1) for i in range(TILE_COUNT)]
    for index, text in enumerate(original):
        repo.write_file(repo.tile_path(index), text)
    main_sha = repo.commit_all("original teaching image, four cabinet segments")

    branch = "compare/segment-replace"
    repo.create_branch(branch, "main")
    worktree = repo.add_worktree(root / "git-compare", branch)
    compare = GitArchive(worktree)
    compare.write_file(repo.tile_path(3), tile_text(3, 2))  # one delivery segment -> another version
    compare_sha = compare.commit_all("replace tile 3 with the alternate plate version")

    assert repo.is_ancestor(main_sha, compare_sha), "comparison tree must descend from the original commit"
    statuses = {item.path: item.status for item in repo.name_status("main", branch)}
    assert statuses[repo.tile_path(3)] == "M", statuses
    for index in (0, 1, 2):
        assert repo.blob_sha("main", repo.tile_path(index)) == repo.blob_sha(branch, repo.tile_path(index))
    assert repo.blob_sha("main", repo.tile_path(3)) != repo.blob_sha(branch, repo.tile_path(3))

    v1 = repo.assemble_tree("main").canvas
    v2 = compare.assemble_tree("HEAD").canvas
    assert v1.to_rgb() == draw_artwork(1).to_rgb()
    assert v2.to_rgb() == draw_artwork(2).to_rgb()
    change_rect = TILE_RECTS[3]
    inside = diff_pixels(v1, v2, rect=change_rect)["differing_pixels"]
    outside = diff_outside_rect(v1, v2, change_rect)
    assert inside > 0 and outside == 0, (inside, outside)

    print(
        f"Comparison tree {branch} ({compare_sha[:10]}) descends from original {main_sha[:10]}; "
        f"only tile-3 segment changed at rect {change_rect.to_dict()} "
        f"({inside} px inside, {outside} outside); both trees assemble the same "
        f"{ARTWORK_ID} complete image."
    )
