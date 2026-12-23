"""Images attached to Moments comments, recovered by an optional local script.

WeFlow exports comment text but drops the images attached to comments. The
recovery itself (key access, database and media decryption) is a private local
extension configured as ``[moments_comment_images].script``; nothing here knows
how it works. This module asks it for images, checks every file, publishes
accepted ones into the CAS store and attaches them as ``comments[].images``.

Nothing here may break an export: any fault leaves the comments as they were
and is reported as a gap.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping, MutableMapping, Sequence

from .media_store import MEDIA_STORE_NAME, is_media_reference, root_media_reference, store_media_file
from .moments_accumulate import comment_identity, post_key
from .moments_comments import comment_images, image_names, pair_comments
from .on_demand_image_backfill import _run_script

SCHEMA_VERSION = 1
_MAGIC = ((b"\xff\xd8\xff", ".jpg"), (b"\x89PNG\r\n\x1a\n", ".png"), (b"GIF8", ".gif"))
GAP_LABELS = {
    "posts_not_found": "动态未找到",
    "download_failed": "下载失败",
    "decrypt_failed": "解密失败",
    "invalid": "文件无效",
    "unmatched": "对不上评论",
    "ambiguous": "分不清是哪条评论",
}


@dataclass
class CommentImagesResult:
    status: str = "not_configured"
    requested_posts: int = 0
    present: int = 0  # images on comments when the step is over, however they got there
    attached: int = 0  # recovered this time
    inherited: int = 0  # taken over from earlier exports
    replaced: int = 0  # comments whose earlier images gave way to different ones
    gaps: dict[str, int] = field(default_factory=lambda: dict.fromkeys(GAP_LABELS, 0))
    # When the posts with gaps were published, as a lead for a rerun.
    gap_posts: list[str] = field(default_factory=list)
    reason: str = ""

    @property
    def degraded(self) -> bool:
        """The step failed, or some comment image is known to be missing."""
        return self.status in {"unavailable", "failed", "timed_out"} or any(self.gaps.values())


def _suffix(head: bytes) -> str | None:
    for magic, suffix in _MAGIC:
        if head.startswith(magic):
            return suffix
    return ".webp" if head[:4] == b"RIFF" and head[8:12] == b"WEBP" else None


def _inspect(path: Path) -> tuple[str, dict[str, int]] | None:
    """``(suffix, {width, height})`` of a fully decodable image, else None."""
    from PIL import Image

    with path.open("rb") as stream:
        suffix = _suffix(stream.read(16))
    if suffix is None:
        return None
    try:
        with Image.open(path) as image:
            image.load()
            return suffix, {"width": image.width, "height": image.height}
    except Exception:  # Pillow raises many types for damaged files.
        return None


def request_posts(posts: Iterable[Mapping[str, Any]]) -> list[dict[str, str]]:
    """Posts with comments, once each.

    Comments that already carry images are asked about again: that is what
    notices an image still missing, and corrects one that was kept wrongly.
    """
    wanted = {post_key(post) for post in posts if all(post_key(post)) and post.get("comments")}
    return [{"username": username, "id": post_id} for username, post_id in sorted(wanted)]


def check_report(report: Any, posts: Sequence[Mapping[str, str]] | None = None) -> dict[tuple[str, str], dict[str, Any]]:
    """Index a report by post; with ``posts``, it must answer exactly those."""
    if (not isinstance(report, dict) or report.get("schema_version") != SCHEMA_VERSION
            or report.get("status") != "completed" or not isinstance(report.get("posts"), list)):
        raise ValueError("取回报告的结构或版本不对")
    index: dict[tuple[str, str], dict[str, Any]] = {}
    for post in report["posts"]:
        key = post_key(post) if isinstance(post, dict) else ("", "")
        if not all(key) or key in index or type(post.get("found")) is not bool or not isinstance(post.get("comments"), list):
            raise ValueError("取回报告里的动态条目不对")
        for comment in post["comments"]:
            if (not isinstance(comment, dict) or not isinstance(comment.get("content"), str)
                    or any(not isinstance(comment.get(name), str) for name in ("nickname", "refNickname"))
                    or type(comment.get("by_author")) is not bool or not isinstance(comment.get("images"), list)
                    or any(not isinstance(image, dict) or not isinstance(image.get("file"), str) for image in comment["images"])
                    or any(type(comment.get(name)) is not int or comment[name] < 0
                           for name in ("download_failed", "decrypt_failed"))):
                raise ValueError("取回报告里的评论条目不对")
        index[key] = post
    if posts is not None and set(index) != {(post["username"], post["id"]) for post in posts}:
        raise ValueError("取回报告与请求的动态不一致")
    return index


def attach_images(data: MutableMapping[str, Any], report: Mapping[tuple[str, str], Mapping[str, Any]],
                  files: Path, media_store: Path) -> CommentImagesResult:
    """Attach reported images to ``data``; comments change only after all files are published."""
    result = CommentImagesResult(status="completed", requested_posts=len(report))
    files = files.resolve()
    accepted: list[tuple[MutableMapping[str, Any], list[tuple[Path, str, dict[str, int]]]]] = []
    for post in data.get("posts") or []:
        reported = report.get(post_key(post))
        if reported is None:
            continue
        before = sum(result.gaps.values())
        if not reported["found"]:
            result.gaps["posts_not_found"] += 1
        comments = post.get("comments") or []
        # The report knows which comments are the author's own, so an export
        # from before a rename still pairs up.
        authors = {str(post.get("nickname") or "")} | {c["nickname"] for c in reported["comments"] if c["by_author"]}
        pairs = pair_comments(reported["comments"], comments, says=lambda c: str(c.get("content") or ""), authors=authors)
        texts = {str(comment.get("content") or "") for comment in comments}
        for number, comment in enumerate(reported["comments"]):
            total = len(comment["images"]) + comment["download_failed"] + comment["decrypt_failed"]
            if not total:
                continue
            if number not in pairs:
                result.gaps["ambiguous" if comment["content"] in texts else "unmatched"] += total
                continue
            target = comments[pairs[number]]
            kept = len(comment_images(target))
            checked = []
            for image in comment["images"]:
                path = (files / image["file"]).resolve()
                seen = _inspect(path) if path.is_relative_to(files) and path.is_file() else None
                if seen is not None:
                    checked.append((path, *seen))
            # A complete answer about this very comment outranks what was kept.
            if len(checked) == total or len(checked) > kept:
                accepted.append((target, checked))
            if max(len(checked), kept) < total:
                result.gaps["download_failed"] += comment["download_failed"]
                result.gaps["decrypt_failed"] += comment["decrypt_failed"]
                result.gaps["invalid"] += len(comment["images"]) - len(checked)
        if sum(result.gaps.values()) > before:
            result.gap_posts.append(str(post.get("createTimeStr") or post.get("id")))
    published = []
    for target, checked in accepted:
        images = []
        for path, suffix, size in checked:
            stored = store_media_file(path, media_store, "images", extension=suffix)
            images.append({"localPath": root_media_reference(stored.relative_path), **size})
        published.append((target, images))
    for target, images in published:
        before = image_names(target)
        fresh = image_names({"images": images}) - before
        if fresh:
            result.attached += len(fresh)
            result.replaced += bool(before)
            target["images"] = images
    result.present = _count_images(data)
    return result


def _count_images(data: Mapping[str, Any]) -> int:
    return sum(len(comment_images(comment)) for post in data.get("posts") or [] for comment in post.get("comments") or [])


def inherit_images(data: MutableMapping[str, Any], sources: Iterable[Path], media_store: Path) -> int:
    """Keep images that earlier exports attached to the very same comments.

    A pull whose recovery fails, or runs without the script, must not make an
    image that is already on disk lose its comment. ``sources`` may be missing
    or unreadable; the first one (newest) with an image wins.
    """
    wanted = {post_key(post): post for post in data.get("posts") or [] if post.get("comments")}
    inherited = 0
    for source in sources if wanted else ():
        try:
            earlier = json.loads(source.read_text(encoding="utf-8-sig"))["posts"]
        except (OSError, ValueError, TypeError, KeyError):
            continue
        for old in earlier if isinstance(earlier, list) else []:
            post = wanted.get(post_key(old)) if isinstance(old, dict) else None
            old_comments = [c for c in (old.get("comments") or []) if isinstance(c, dict)] if post else []
            if not any(comment_images(c) for c in old_comments):
                continue
            pairs = pair_comments(old_comments, post["comments"], says=comment_identity,
                                  authors={str(old.get("nickname") or ""), str(post.get("nickname") or "")})
            for number, target in pairs.items():
                images = comment_images(old_comments[number])
                target = post["comments"][target]
                if len(images) <= len(comment_images(target)):
                    continue
                kept = [_bring(image, source.parent, media_store) for image in images]
                if all(kept):
                    target["images"] = kept
                    inherited += len(kept)
    return inherited


def _bring(image: Mapping[str, Any], root: Path, media_store: Path) -> dict[str, Any] | None:
    """The image entry valid under ``media_store``, copying the file if it lives elsewhere."""
    reference = str(image.get("localPath") or "")
    path = (root / reference).resolve()
    if not is_media_reference(reference, "images") or not path.is_file() \
            or not path.is_relative_to((root / MEDIA_STORE_NAME).resolve()):
        return None
    if (root / MEDIA_STORE_NAME).resolve() == media_store.resolve():
        return dict(image)
    try:
        stored = store_media_file(path, media_store, "images")
    except (OSError, ValueError, RuntimeError):
        return None
    return {**image, "localPath": root_media_reference(stored.relative_path)}


def run_recovery(posts: Sequence[Mapping[str, str]], *, script: Path, config_path: Path | None,
                 work_dir: Path, timeout: float | None = None) -> tuple[dict[tuple[str, str], dict[str, Any]], Path]:
    """Run the local script on ``posts``; returns its checked report and files folder.

    Everything the script writes stays under ``work_dir``, which the caller
    removes, also when the script had to be killed.
    """
    files = work_dir / "files"
    files.mkdir()
    request, report = work_dir / "request.json", work_dir / "report.json"
    request.write_text(json.dumps({"schema_version": SCHEMA_VERSION, "posts": list(posts)}, ensure_ascii=False),
                       encoding="utf-8")
    command = [sys.executable, str(script), "--request", str(request), "--out-dir", str(files),
               "--report-json", str(report)]
    if config_path is not None:
        command += ["--config", str(config_path)]
    exit_code = _run_script(command, timeout=timeout if timeout is not None else 120 + 30 * len(posts))
    try:
        answer = json.loads(report.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        answer = None
    if exit_code != 0:
        detail = answer.get("reason") if isinstance(answer, dict) else ""
        raise ValueError(str(detail or f"脚本退出码 {exit_code}"))
    return check_report(answer, posts), files


def fill_comment_images(
    data: MutableMapping[str, Any],
    *,
    script: Path | None,
    config_path: Path | None,
    work_dir: Path,
    media_store: Path,
    earlier: Iterable[Path] = (),
    timeout: float | None = None,
) -> CommentImagesResult:
    """Inherit known comment images, then recover the rest; never raises for script faults."""
    inherited = inherit_images(data, earlier, media_store)
    posts = request_posts(data.get("posts") or [])
    result = CommentImagesResult(inherited=inherited, present=_count_images(data), requested_posts=len(posts))
    if script is None:
        return result
    if not posts:
        result.status = "not_needed"
        return result
    if not Path(script).is_file():
        result.status, result.reason = "unavailable", f"配置的脚本不存在：{script}"
        return result
    folder = None
    try:
        folder = Path(tempfile.mkdtemp(prefix="comment-images-", dir=work_dir))
        report, files = run_recovery(posts, script=script, config_path=config_path, work_dir=folder, timeout=timeout)
        result = attach_images(data, report, files, media_store)
        result.inherited = inherited
    except subprocess.TimeoutExpired as exc:
        result.status, result.reason = "timed_out", f"超过 {int(exc.timeout)} 秒"
    except (OSError, ValueError, RuntimeError, ImportError) as exc:
        result.status, result.reason = "failed", f"{type(exc).__name__}: {exc}"[:300]
    finally:
        if folder is not None:
            shutil.rmtree(folder, ignore_errors=True)
    return result


def format_summary(result: CommentImagesResult) -> str | None:
    if result.status in {"not_configured", "not_needed"}:
        return None
    if result.status != "completed":
        kept = f"以前补过的 {result.present} 张照旧保留，" if result.present else ""
        return f"[WARN] 朋友圈评论配图这次没取到（{result.status}）：{result.reason}；{kept}导出不受影响。"
    line = f"朋友圈评论配图：共 {result.present} 张，本次新补 {result.attached} 张" if result.present else "朋友圈评论配图：没有补上的图"
    if result.replaced:
        line += f"（其中 {result.replaced} 条评论的图与以前不同，已换成这次取到的）"
    if not result.degraded:
        return (line if result.present else "朋友圈评论配图：没有发现带图的评论") + "。"
    gaps = "、".join(f"{GAP_LABELS[name]} {count}" for name, count in result.gaps.items() if count)
    where = "、".join(result.gap_posts[:5]) + (f" 等 {len(result.gap_posts)} 条" if len(result.gap_posts) > 5 else "")
    return f"[WARN] {line}；还缺：{gaps}（动态：{where}）。"
