"""Command line for independent re-checks of desk artifacts.

    python -m image_desk png-info --file path/to.png
    python -m image_desk verify-bundle --bundle desk-run/carriers/external-machine --offline
    python -m image_desk assemble-tree --archive desk-run/git-archive --ref compare/segment-replace --out v2.png
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict

from . import __version__
from .artwork import assemble_frames
from .codec import decode_png, png_info
from .errors import DeskError
from .gitarchive import GitArchive
from .pixels import sha256_bytes
from .selection import verify_carrier_bundle


def _print_json(payload: Dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=False))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m image_desk",
        description="验图台：图版组装、载体核验、PNG 信息与 Git 对照树复核",
    )
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    info = sub.add_parser("png-info", help="decode and describe a PNG file")
    info.add_argument("--file", required=True)

    verify = sub.add_parser("verify-bundle", help="independently verify an export carrier")
    verify.add_argument("--bundle", required=True)
    verify.add_argument("--authority-key", dest="authority_key")
    verify.add_argument("--selection-key", dest="selection_key")
    verify.add_argument("--offline", action="store_true",
                        help="verify using only trust material shipped inside the bundle")

    tree = sub.add_parser("assemble-tree", help="assemble the four tile segments at a Git ref")
    tree.add_argument("--archive", required=True, help="Git archive repository directory")
    tree.add_argument("--ref", default="main")
    tree.add_argument("--out", help="write the assembled PNG here")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.command == "png-info":
            raw = Path(args.file).read_bytes()
            info = png_info(raw)
            decoded_info, pixels = decode_png(raw)
            _print_json({
                "ok": True,
                "file": str(args.file),
                "width": info.width,
                "height": info.height,
                "bit_depth": info.bit_depth,
                "color_type": info.color_type,
                "color_mode": info.color_mode,
                "png_sha256": sha256_bytes(raw),
                "decoded_pixels_sha256": sha256_bytes(pixels),
                "decoded_matches_ihdr": (
                    decoded_info.width == info.width and decoded_info.height == info.height
                ),
            })
            return 0

        if args.command == "verify-bundle":
            verdict = verify_carrier_bundle(
                args.bundle,
                authority_key_path=args.authority_key,
                selection_key_path=args.selection_key,
                offline=args.offline,
            )
            _print_json(verdict)
            return 0 if verdict.get("ok") else 21

        if args.command == "assemble-tree":
            archive = GitArchive(args.archive)
            result = archive.assemble_tree(args.ref)
            png = result.canvas.encode_png()
            payload: Dict[str, Any] = {
                "ok": True,
                "archive": str(archive.repo),
                "ref": args.ref,
                "artwork_id": result.artwork_id,
                "tiles": [
                    {"index": idx, "revision": frame.revision,
                     "rect": frame.rect.to_dict(),
                     "pixel_sha256": sha256_bytes(frame.pixels)}
                    for idx, frame in sorted(result.frames.items())
                ],
                "width": result.canvas.width,
                "height": result.canvas.height,
                "png_sha256": sha256_bytes(png),
                "png_bytes": len(png),
            }
            if args.out:
                out = Path(args.out)
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(png)
                payload["out"] = str(out)
            _print_json(payload)
            return 0

    except DeskError as exc:
        _print_json(exc.to_dict())
        return exc.exit_code
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        _print_json({"ok": False, "code": "IMAGE_DESK_INTERNAL_ERROR", "error": str(exc)})
        return 1

    return 0  # pragma: no cover


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
