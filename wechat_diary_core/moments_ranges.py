"""Publish and retire range Moments snapshots with one conservative predicate."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import uuid
from dataclasses import dataclass
from pathlib import Path

from .moments_accumulate import accumulate_digest, comment_identity
from .moments_comments import comment_images, pair_comments
from .raw_schema import validate_moments_json


RANGE_PATTERN = re.compile(
    r"^朋友圈导出_区间_(?:[0-9]{8}-[0-9]{8}|空)_([0-9a-f]{8})"
    r"(?:_保留_[0-9a-f]{32})?\.json$"
)
DAILY_PATTERN = re.compile(
    r"^朋友圈导出_[0-9]{8}_([0-9a-f]{8})(?:_保留_[0-9a-f]{32})?\.json$"
)
REVIEW_EXIT_CODE = 3


def range_digest(path: Path) -> str | None:
    match = RANGE_PATTERN.fullmatch(path.name)
    return match.group(1) if match else None


def moments_digest(path: Path) -> str | None:
    """Coverage supports daily and range names; range discovery stays unchanged."""
    match = DAILY_PATTERN.fullmatch(path.name)
    return match.group(1) if match else range_digest(path)


@dataclass(frozen=True)
class Coverage:
    reasons: tuple[str, ...]
    posts: int = 0
    changes: tuple[tuple[str, int], ...] = ()

    @property
    def covered(self) -> bool:
        return not self.reasons


@dataclass(frozen=True)
class RangePublication:
    path: Path
    needs_review: bool


@dataclass(frozen=True)
class RangePlan:
    target: Path
    retire: tuple[tuple[Path, Coverage], ...]
    preserved: tuple[tuple[Path, Coverage], ...]
    media_paths: tuple[Path, ...]


def accumulating_store(directory: Path, digest: str, accounts: set[str], extra: tuple[Path, ...] = ()) -> bool:
    """Whether an accumulate-only store for these accounts lives in ``directory``.

    Such a store keeps every version, so range publication there must not
    retire or overwrite any range snapshot. ``extra`` are incoming accumulate
    files of the same batch that are not on disk yet. An unreadable candidate
    with the same digest counts as present: staying add-only is the safe side.
    """
    candidates = list(extra)
    if directory.is_dir():
        candidates.extend(p for p in directory.iterdir() if p.is_file())
    for path in candidates:
        if accumulate_digest(path) != digest:
            continue
        try:
            names = json.loads(path.read_text(encoding="utf-8-sig"))["filters"]["usernames"]
        except (OSError, ValueError, TypeError, KeyError):
            return True
        if isinstance(names, list) and {str(v) for v in names} == accounts:
            return True
    return False


def plan_range_publication(source: Path, destination: Path, *, new_media_root: Path,
                           objects: dict[Path, Path] | None = None,
                           media_objects: dict[Path, Path] | None = None,
                           accumulate_extra: tuple[Path, ...] = ()) -> RangePlan:
    """Resolve the existing publication rules without creating a staging folder."""
    digest = range_digest(destination)
    if digest is None:
        raise ValueError('not a range filename')
    incoming = _read(source)
    accumulating = accumulating_store(destination.parent, digest,
                                      set(incoming['filters']['usernames']), accumulate_extra)
    media_paths = set()
    if objects is None:
        objects = {p: p for p in destination.parent.iterdir() if p.is_file()} if destination.parent.is_dir() else {}
    def coverage(path):
        # A physical case alias must be addressed as the publisher addresses
        # it; future objects instead read their bound producer's source bytes.
        provider = path if objects[path] == path else objects[path]
        return compare_coverage(provider, source, old_media_root=destination.parent,
            new_media_root=new_media_root, media_objects=media_objects, observed_media=media_paths)
    for post in incoming['posts']:
        for _role, reference in _references(post):
            media = _media_object(new_media_root, reference, media_objects, media_paths)
            _fingerprint(media)
    target = destination
    occupied = destination in objects
    if occupied and (not _same_bytes(source, objects[destination]) if accumulating
                     else not coverage(destination).covered):
        # Stable for a given input and occupied destination, including previews.
        # Preserve the established UUID-shaped retention suffix.
        seed = str(destination) + hashlib.sha256(source.read_bytes()).hexdigest()
        seed += hashlib.sha256(objects[destination].read_bytes()).hexdigest()
        stem = destination.stem.split('_保留_', 1)[0]
        number = 0
        while True:
            token = uuid.uuid5(uuid.NAMESPACE_URL, seed + str(number)).hex
            target = destination.with_name(f'{stem}_保留_{token}.json')
            if target not in objects or _same_bytes(source, objects[target]):
                break
            number += 1
    retire, preserved = [], []
    for old in sorted(objects):
        if accumulating or old == target or range_digest(old) != digest:
            continue
        proof = coverage(old)
        (retire if proof.covered else preserved).append((old, proof))
    return RangePlan(target, tuple(retire), tuple(preserved), tuple(sorted(media_paths)))


def _read(path: Path) -> dict:
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    validate_moments_json(data)
    return data


def _posts(data: dict) -> dict[tuple[str, str], dict]:
    result = {}
    accounts = data["filters"]["usernames"]
    if not isinstance(accounts, list) or any(not isinstance(v, str) or not v for v in accounts):
        raise ValueError("filters.usernames 无有效账号集合")
    for post in data["posts"]:
        key = (post["username"], post["id"])
        if not all(isinstance(v, str) and v for v in key) or key[0] not in accounts or key in result:
            raise ValueError(f"动态身份为空、重复或不在账号集合：{key}")
        result[key] = post
    return result


def _references(post: dict) -> list[tuple[str, str]]:
    """Every local file a post needs, images attached to comments included."""
    return _own_references(post) + [
        ("commentImage", image["localPath"]) for comment in post["comments"] for image in comment_images(comment)]


def _comment_image_gaps(old: dict, new: dict | None, found) -> list[str]:
    """Images of old comments that the same comment no longer carries in ``new``.

    The file still being somewhere in the post is not enough: whose comment an
    image belongs to is the information at stake. ``found(reference,
    candidates)`` returns a problem or None.
    """
    comments = new["comments"] if new is not None else []
    pairs = pair_comments(old["comments"], comments, says=comment_identity,
                          authors={old["nickname"], (new or old)["nickname"]})
    gaps = []
    for number, comment in enumerate(old["comments"]):
        candidates = [image["localPath"] for image in comment_images(comments[pairs[number]])] if number in pairs else []
        for image in comment_images(comment):
            problem = found(image["localPath"], candidates)
            if problem is not None:
                gaps.append(f"post {old['id']} 第 {number + 1} 条评论的配图 {image['localPath']} {problem}")
    return gaps


def _own_references(post: dict) -> list[tuple[str, str]]:
    refs = []
    for media in post["media"]:
        if media.get("localPath"):
            refs.append(("media", media["localPath"]))
        live = media.get("livePhoto")
        if isinstance(live, dict) and live.get("localPath"):
            refs.append(("livePhoto", live["localPath"]))
    return refs


def _media_path(root: Path, reference: str) -> Path:
    path = (root / reference).resolve()
    if not path.is_relative_to(root.resolve()):
        raise ValueError(f"媒体引用越界：{reference}")
    return path


def _media_object(root, reference, objects=None, observed=None):
    path = _media_path(root, reference)
    path = (objects or {}).get(path, path)
    if observed is not None:
        observed.add(path)
    return path


def _fingerprint(path: Path) -> tuple[int, str]:
    digest = hashlib.md5()
    size = 0
    with path.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            size += len(chunk)
            digest.update(chunk)
    actual = digest.hexdigest()
    if re.fullmatch(r"[0-9a-fA-F]{32}", path.stem) and path.stem.lower() != actual:
        raise ValueError(f"CAS 内容 md5 不符：{path.name}")
    return size, actual


def _same_bytes(first: Path, second: Path) -> bool:
    with first.open("rb") as a, second.open("rb") as b:
        while True:
            x, y = a.read(1024 * 1024), b.read(1024 * 1024)
            if x != y:
                return False
            if not x:
                return True


def compare_coverage(old: Path, new: Path, *, new_media_root: Path | None = None,
                     old_media_root: Path | None = None, media_objects: dict[Path, Path] | None = None,
                     observed_media: set[Path] | None = None) -> Coverage:
    """Only post identities and landed media constrain retirement; metadata may change.

    Staged JSON references are already anchored to its eventual publication root.
    Digest and the actual account set must both match; dates never prove coverage.
    """
    if moments_digest(old) is None or moments_digest(old) != moments_digest(new):
        return Coverage(("账号 digest 不同或不是区间文件",))
    def problem_with(reference: str, candidates: list[str]) -> str | None:
        """Why no candidate in the new export holds the same bytes, or None."""
        try:
            old_path = _media_object(old_media_root or old.parent, reference, media_objects, observed_media)
            identity = _fingerprint(old_path)
        except (OSError, ValueError) as exc:
            return f"旧媒体不可核验：{exc}"
        errors = []
        for candidate in candidates:
            try:
                new_path = _media_object(new_media_root or new.parent, candidate, media_objects, observed_media)
                if _fingerprint(new_path) == identity and _same_bytes(old_path, new_path):
                    return None
            except (OSError, ValueError) as exc:
                errors.append(f"{candidate}: {exc}")
        return "缺少或不可读" + (f"（{'; '.join(errors)}）" if errors else "")

    try:
        previous, incoming = _read(old), _read(new)
        old_posts, new_posts = _posts(previous), _posts(incoming)
        if set(previous["filters"]["usernames"]) != set(incoming["filters"]["usernames"]):
            return Coverage(("实际账号集合不同",))
        reasons = []
        changes = {key: 0 for key in ("comments", "likes", "nickname", "exportTime")}
        changes["exportTime"] = int(previous.get("exportTime") != incoming.get("exportTime"))
        for key, post in old_posts.items():
            current = new_posts.get(key)
            if current is None:
                reasons.append(f"缺少 post {key[0]}/{key[1]}")
                continue
            for field in ("comments", "likes", "nickname"):
                changes[field] += int(post.get(field) != current.get(field))
            new_refs = _own_references(current)
            for role, reference in _own_references(post):
                problem = problem_with(reference, [item for new_role, item in new_refs if new_role == role])
                if problem is not None:
                    reasons.append(f"post {key[1]} {role} {reference} {problem}")
            reasons.extend(_comment_image_gaps(post, current, problem_with))
        return Coverage(tuple(reasons), len(old_posts), tuple(changes.items()))
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return Coverage((f"区间快照不可核验：{exc}",))


def publish_range(source: Path, destination: Path) -> RangePublication:
    """Publish JSON after media, then retire covered siblings. Never delete CAS.

    An unsafe same-name collision publishes alongside the untouched old JSON.
    Failure to retire an old file is advisory: the new publication stays valid.
    """
    digest = range_digest(destination)
    if digest is None:
        raise ValueError(f"不是朋友圈区间文件：{destination.name}")
    _read(source)
    destination.parent.mkdir(parents=True, exist_ok=True)
    # A sibling temporary path carries the destination name for digest checks.
    staging = destination.parent / f".moments-publish-{uuid.uuid4().hex}"
    staging.mkdir()
    staged = staging / destination.name
    try:
        shutil.copy2(source, staged)
        incoming = _read(staged)
        # Publication is not successful while any declared local attachment is
        # unreadable or corrupt, even if the old snapshot has no media at all.
        for post in incoming["posts"]:
            for _role, reference in _references(post):
                _fingerprint(_media_path(destination.parent, reference))
        target = destination
        same_name = None
        accumulating = accumulating_store(destination.parent, digest, set(incoming["filters"]["usernames"]))
        if accumulating and destination.exists() and not _same_bytes(staged, destination):
            # An accumulate store keeps every version: never overwrite a range.
            stem = destination.stem.split("_保留_", 1)[0]
            target = destination.with_name(f"{stem}_保留_{uuid.uuid4().hex}.json")
        elif destination.exists() and not accumulating:
            same_name = compare_coverage(destination, staged, new_media_root=destination.parent)
            if not same_name.covered:
                stem = destination.stem.split("_保留_", 1)[0]
                target = destination.with_name(f"{stem}_保留_{uuid.uuid4().hex}.json")
        os.replace(staged, target)
        needs_review = False
        if same_name is not None and same_name.covered:
            _report_replaced(destination, same_name)
        if accumulating:
            print(f"[INFO] 目录里有同账号的朋友圈累积文件，按只增处理：不替换、不退役任何旧区间文件。")
        for old in sorted(destination.parent.iterdir()):
            if accumulating or old == target or range_digest(old) != digest:
                continue
            coverage = compare_coverage(old, target)
            if not coverage.covered:
                needs_review = True
                print(f"[WARN] 保留旧区间文件 {old.name}：" + "；".join(coverage.reasons))
                continue
            try:
                old.unlink()
            except OSError as exc:
                needs_review = True
                print(f"[WARN] 保留旧区间文件 {old.name}：删除失败：{exc}")
            else:
                _report_replaced(old, coverage)
        return RangePublication(target, needs_review)
    finally:
        shutil.rmtree(staging)


def publish_daily(source: Path, destination: Path) -> RangePublication:
    """Publish one day's JSON over the same day's older file.

    A same-day rerun normally wins. When it would cost an image its comment,
    the older file stays untouched and the new one is published beside it.
    """
    gaps: list[str] = []
    if destination.is_file():
        try:
            older, newer = _posts(_read(destination)), _posts(_read(source))
        except (OSError, ValueError, TypeError, KeyError):
            older, newer = {}, {}
        for key, post in older.items():
            # Same folder, same content-addressed store: equal names are equal bytes.
            gaps += _comment_image_gaps(post, newer.get(key), lambda name, names: None if name in names else "不再对应")
    if gaps:
        stem = destination.stem.split("_保留_", 1)[0]
        kept, destination = destination, destination.with_name(f"{stem}_保留_{uuid.uuid4().hex}.json")
        print(f"[WARN] 保留旧单日文件 {kept.name}，新文件另存为 {destination.name}：" + "；".join(gaps))
    os.replace(source, destination)
    return RangePublication(destination, bool(gaps))


def _report_replaced(old: Path, coverage: Coverage) -> None:
    counts = "；".join(f"{field} 变化 {count}" for field, count in coverage.changes)
    print(f"已替换旧区间文件 {old.name}（{coverage.posts} 条全部被新文件覆盖）；{counts}")
