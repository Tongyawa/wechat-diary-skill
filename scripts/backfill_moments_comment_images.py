"""Attach comment images to Moments JSON that was exported without them.

Regular pulls already do this when ``[moments_comment_images].script`` is set.
This entry repairs exports written before that, either by calling the same
script or from a report and files that script left earlier (``--report``).

It is the only tool that edits published Moments JSON, accumulate files
included: previewing is the default, writing needs a backup folder, and
nothing but ``comments[].images`` and the matching version fingerprints in
accumulate receipts may change.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import uuid
from copy import deepcopy
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from wechat_diary_core.config import load_config  # noqa: E402
from wechat_diary_core.media_store import MEDIA_STORE_NAME  # noqa: E402
from wechat_diary_core.moments_accumulate import is_accumulate_file, post_key, receipt_of, version_fingerprint  # noqa: E402
from wechat_diary_core.moments_comment_images import (  # noqa: E402
    CommentImagesResult, attach_images, check_report, format_summary, request_posts, run_recovery)
from wechat_diary_core.raw_schema import validate_moments_json  # noqa: E402
from wechat_diary_core.workspace_discovery import WorkspaceResolutionError, resolve_config_path  # noqa: E402


# Holds the complete new files between "decided" and "done". Several files
# must change together; a run that was cut off is finished by the next one.
PENDING = ".moments-comment-images-pending"


class BackfillError(ValueError):
    pass


def _inside(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def load_exports(raw_root: Path) -> dict[Path, tuple[bytes, dict[str, Any]]]:
    exports = {}
    for path in sorted(raw_root.glob("朋友圈导出_*.json")):
        original = path.read_bytes()
        try:
            data = json.loads(original.decode("utf-8-sig"))
            validate_moments_json(data)
        except ValueError as exc:
            raise BackfillError(f"{path.name} 不是有效的朋友圈导出：{exc}") from exc
        exports[path] = original, data
    return exports


def _without_images(data: dict[str, Any]) -> dict[str, Any]:
    """The part this tool must not change."""
    plain = deepcopy(data)
    for post in plain["posts"]:
        for comment in post["comments"]:
            comment.pop("images", None)
    if isinstance(plain.get("accumulate"), dict):
        plain["accumulate"]["seen"] = [row[:2] for row in plain["accumulate"]["seen"]]
    return plain


def plan(exports: dict[Path, tuple[bytes, dict[str, Any]]], report, files: Path,
         media_store: Path) -> tuple[dict[Path, bytes], dict[Path, CommentImagesResult]]:
    """New bytes of every export that changes; images go to ``media_store``."""
    updated = {path: deepcopy(data) for path, (_, data) in exports.items()}
    results = {path: attach_images(data, report, files, media_store) for path, data in updated.items()}
    # A stored version is known by its fingerprint. Receipts of other pulls
    # may have seen the same version, so all of them follow the change.
    renamed: dict[tuple[str, str, str], str] = {}
    for path, data in updated.items():
        if not is_accumulate_file(path):
            continue
        for before, after in zip(exports[path][1]["posts"], data["posts"]):
            if before != after:
                renamed[(*post_key(before), version_fingerprint(before))] = version_fingerprint(after)
    changed = {}
    for path, data in updated.items():
        original, before = exports[path]
        if is_accumulate_file(path) and receipt_of(data) is not None:
            for row in data["accumulate"]["seen"]:
                row[2] = renamed.get(tuple(row), row[2])
        if data == before:
            continue
        validate_moments_json(data)
        if _without_images(data) != _without_images(before):
            raise BackfillError(f"{path.name} 除评论配图外还有别的变化，已停止")
        mark = b"\xef\xbb\xbf" if original.startswith(b"\xef\xbb\xbf") else b""
        changed[path] = mark + json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
    return changed, results


def finish_pending(raw_root: Path) -> int:
    """Put every file of a decided change in place; safe to repeat."""
    pending = raw_root / PENDING
    staged = sorted(pending.glob("*.json")) if pending.is_dir() else []
    for path in staged:
        os.replace(path, raw_root / path.name)
    if pending.is_dir():
        shutil.rmtree(pending)
    return len(staged)


def write(exports, changed: dict[Path, bytes], raw_root: Path, backup_dir: Path) -> None:
    """Back every file up, then switch all of them in one decision."""
    backup_dir.mkdir(parents=True, exist_ok=True)
    for path in changed:
        saved = backup_dir / path.name
        if not saved.exists():
            with saved.open("xb") as stream:
                stream.write(exports[path][0])
        if saved.read_bytes() != exports[path][0]:
            raise BackfillError(f"备份目录里已有不同内容的 {path.name}，请换一个目录")
        if path.read_bytes() != exports[path][0]:
            raise BackfillError(f"{path.name} 在处理期间被改动，已停止")
    staging = raw_root / f"{PENDING}-{uuid.uuid4().hex}"
    staging.mkdir()
    try:
        for path, content in changed.items():
            with (staging / path.name).open("xb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
        os.replace(staging, raw_root / PENDING)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    finish_pending(raw_root)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="给已有的朋友圈导出补评论配图；默认只预览，不写文件。")
    parser.add_argument("--raw-root", required=True, help="朋友圈 JSON 与 _media 所在的目录。")
    parser.add_argument("--config", help="配置文件；读取 [moments_comment_images].script。")
    parser.add_argument("--script", help="直接指定取回脚本，不读配置里的。")
    parser.add_argument("--report", help="用以前取回时留下的报告，不再调用脚本；须同时给 --images-dir。")
    parser.add_argument("--images-dir", help="报告里图片文件所在的目录。")
    parser.add_argument("--apply", action="store_true", help="真正写入；须同时给 --backup-dir。")
    parser.add_argument("--backup-dir", help="存放原 JSON 的目录，不能在 --raw-root 里面。")
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = _parser()
    args = parser.parse_args(argv)
    if bool(args.report) != bool(args.images_dir):
        parser.error("--report 与 --images-dir 必须同时给出")
    if args.report and (args.script or args.config):
        parser.error("--report 不能与 --script / --config 同用")
    if args.apply != bool(args.backup_dir):
        parser.error("--apply 与 --backup-dir 必须同时给出")
    raw_root = Path(args.raw_root).expanduser().resolve()
    if not raw_root.is_dir():
        parser.error(f"--raw-root 不是目录：{raw_root}")
    backup_dir = Path(args.backup_dir).expanduser().resolve() if args.backup_dir else None
    if backup_dir is not None and _inside(backup_dir, raw_root):
        parser.error("--backup-dir 不能在 --raw-root 里面")

    script = Path(args.script).expanduser().resolve() if args.script else None
    config_path = None
    if not args.report:
        try:
            if args.config or script is None:
                config_path = resolve_config_path(args.config)
            script = script or load_config(config_path).moments_comment_images.script
        except WorkspaceResolutionError as exc:
            parser.error(str(exc))
        if script is None or not script.is_file():
            parser.error("没有可用的取回脚本：在 config.toml 填 [moments_comment_images].script，或用 --script / --report")

    try:
        if (raw_root / PENDING).is_dir():
            if not args.apply:
                print("上次写入中途断了，还没换完；加 --apply --backup-dir <目录> 会先把它做完。", file=sys.stderr)
                return 1
            print(f"上次写入中途断了，已接着换完剩下的 {finish_pending(raw_root)} 份 JSON。")
        exports = load_exports(raw_root)
        if not exports:
            print(f"{raw_root} 下没有朋友圈导出 JSON。")
            return 0
        with tempfile.TemporaryDirectory(prefix="moments-comment-images-") as temporary:
            work = Path(temporary)
            if args.report:
                report = check_report(json.loads(Path(args.report).expanduser().read_text(encoding="utf-8")))
                files = Path(args.images_dir).expanduser().resolve()
            else:
                posts = request_posts(post for _, data in exports.values() for post in data["posts"])
                if not posts:
                    print("这些导出里没有带评论的动态。")
                    return 0
                report, files = run_recovery(posts, script=script, config_path=config_path, work_dir=work)
            store = raw_root / MEDIA_STORE_NAME if args.apply else work / MEDIA_STORE_NAME
            changed, results = plan(exports, report, files, store)
            for path, result in results.items():
                print(f"{path.name}：{format_summary(result)}")
            if args.apply and changed:
                write(exports, changed, raw_root, backup_dir)
                print(f"已改写 {len(changed)} 份 JSON，原件在 {backup_dir}。")
            elif changed:
                print(f"预览：会改写 {len(changed)} 份 JSON，没有写任何文件。加 --apply --backup-dir <目录> 执行。")
            else:
                print("没有需要改写的 JSON。")
    except Exception as exc:
        print(f"补图未完成：{type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    return 1 if any(result.degraded for result in results.values()) else 0


if __name__ == "__main__":
    raise SystemExit(main())
