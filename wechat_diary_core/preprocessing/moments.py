from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
import json
import re
import shutil
import hashlib
import html
import unicodedata

from ..config import Config, load_config
from ..moments_accumulate import (accumulate_ordinal, comment_identity, is_accumulate_file, parse_pulled_at,
                                  receipt_of, version_fingerprint)
from ..moments_comments import comment_images, pair_comments
from ..raw_schema import RawSchemaError, validate_moments_json
from .exceptions import InvalidExportError
from .image_vision import VisionDescriber, annotate_moment_vision


Post = dict[str, Any]
TIME_PATTERN = "%Y/%m/%d %H:%M:%S"


@dataclass(frozen=True)
class MomentsExport:
    source_path: Path
    posts: list[Post]
    filters: dict[str, Any]
    export_time: str = ""
    # Accumulate receipt (``accumulate`` block) of an add-only pull, if any.
    accumulate: dict[str, Any] | None = None


def load_moments_export(path: str | Path) -> MomentsExport:
    """Parse a WeFlow Moments JSON export.

    Shape (from WeFlow ``朋友圈导出_*.json``):
      ``{exportTime, totalPosts, filters: {usernames, keyword}, posts: [...]}``

    Each post has ``id, username, nickname, createTime, createTimeStr,
    contentDesc, type, media, likes, comments, location``.
    """
    file = Path(path)
    with file.open("r", encoding="utf-8-sig") as fh:
        data = json.load(fh)
    if not isinstance(data, dict) or "posts" not in data:
        raise InvalidExportError(f"Not a Moments export: {file}")
    try:
        validate_moments_json(data)
    except RawSchemaError as exc:
        raise InvalidExportError(f"{file}: {exc}") from exc
    posts = list(data.get("posts") or [])
    filters = dict(data.get("filters") or {})
    return moments_export_from(file, data, posts=posts)


def moments_export_from(path: Path, data: dict[str, Any], *, posts: list[Post] | None = None) -> MomentsExport:
    """Build an export from already-read JSON, keeping any accumulate receipt.

    Rendering and B' planning must see the same receipts, or they could pick
    different newest versions of a post.
    """
    receipt = receipt_of(data) if is_accumulate_file(Path(path)) else None
    return MomentsExport(source_path=Path(path), posts=list(data.get("posts") or []) if posts is None else posts,
                         filters=dict(data.get("filters") or {}),
                         export_time=str(data.get("exportTime") or ""), accumulate=receipt)


def discover_moments_exports(root: str | Path) -> list[Path]:
    from ..raw_discovery import raw_json_files
    """Find Moments-export JSON files (depth-1 inside ``root``)."""
    path = Path(root)
    if path.is_file() and _looks_like_moments_export(path):
        return [path]
    if not path.exists():
        return []
    found: list[Path] = []
    for candidate in sorted(raw_json_files(path)):
        if _looks_like_moments_export(candidate):
            found.append(candidate)
    return found


def render_moments_flow(posts: Sequence[Post]) -> str:
    """Render a chronologically-ordered list of posts as a single markdown block.

    Per-post format::

        2026-05-14 12:22:55
        Alice：朋友吃八点钟咖啡
        [图片：media/...jpg]
        💬 Carol：好看
        💬 Alice 回复 Carol：是的
        📍 武汉 - 武汉大学

    Posts are separated by blank lines. Image / video paths come from
    ``media[].localPath`` verbatim — Agent reads the bytes multimodally later,
    resolving relative paths against the markdown file's own directory.
    """
    sorted_posts = sorted(posts, key=lambda post: int(post.get("createTime") or 0))
    blocks: list[str] = []
    for post in sorted_posts:
        block = _render_single_post(post)
        if block:
            blocks.append(block)
    return ("\n\n".join(blocks).rstrip() + "\n") if blocks else ""


def archive_moments_for(
    usernames: Sequence[str] | None = None,
    raw_path: str | Path | None = None,
    config: Config | None = None,
    subroot: str | Path = "_targets/moments",
    clear_first: bool = True,
    vision_describer: VisionDescriber | None = None,
) -> list[Path]:
    """Write per-post directories by default, or legacy daily Markdown.

    If ``usernames`` is given, posts first match by ``username`` / ``nickname``.
    WeFlow ``filters.usernames`` is only used as a display-name fallback when
    no post-level candidate matches, keeping separately exported target and
    self Moments streams from bleeding into each other's sidecar.
    """
    cfg = config or load_config()
    source = Path(raw_path) if raw_path is not None else cfg.paths.raw
    target_set: set[str] | None = (
        {str(name).strip() for name in usernames if str(name).strip()}
        if usernames is not None
        else None
    )

    root = cfg.paths.processed / Path(subroot)
    if cfg.preprocessing.moments.layout == "per_post":
        exports = [load_moments_export(p) for p in discover_moments_exports(source)]
        return _archive_per_post(exports, usernames, cfg, Path(subroot), clear_first, vision_describer)
    if clear_first and root.exists():
        shutil.rmtree(root, ignore_errors=True)
    root.mkdir(parents=True, exist_ok=True)

    all_posts: list[Post] = []
    targets: set[Path] = set()
    for export_path in discover_moments_exports(source):
        export = load_moments_export(export_path)
        targets.update(moments_render_targets(export, usernames, subroot, layout="daily"))
        for post in _selected_posts(export, target_set):
            all_posts.append(_with_localized_media(post, export.source_path.parent, root / "media"))

    annotate_moment_vision(
        all_posts,
        root,
        cfg.preprocessing.image_vision,
        cfg.paths.archived,
        describer=vision_describer,
        label_settings=cfg.preprocessing.image_label,
    )
    by_day = _group_posts_by_day(all_posts)
    written: list[Path] = []
    for relative in sorted(targets):
        posts = by_day.get(relative.stem)
        if not posts:
            continue
        out_path = cfg.paths.processed / relative
        out_path.write_text(render_moments_flow(posts), encoding="utf-8")
        written.append(out_path)
    return written


def _selected_posts(export: MomentsExport, target_set: set[str] | None) -> list[Post]:
    include_full = target_set is None or (
        _export_filter_belongs_to(export, target_set)
        and not any(_post_matches_usernames(post, target_set) for post in export.posts))
    return [post for post in export.posts if include_full or _post_matches_usernames(post, target_set)]


def moments_render_targets(export: MomentsExport, usernames: Sequence[str] | None, subroot: str | Path, *, layout: str = "daily") -> list[Path]:
    """Relative daily outputs, using the renderer's own recipient/day selection."""
    if layout == "per_post":
        return [relative for relative, _, _ in per_post_entries([export], usernames, subroot)]
    target_set = {str(name).strip() for name in usernames if str(name).strip()} if usernames is not None else None
    days = {_post_day(post) for post in _selected_posts(export, target_set)}
    # The existing-raw entrypoint can create a day placeholder for a zero-post
    # export. Include that potential path even though the renderer has no body.
    if not export.posts and target_set != set():
        filters = {str(name).strip() for name in export.filters.get('usernames', [])}
        relevant = target_set is None or not filters or bool(filters & target_set)
        declared = declared_single_day(export.source_path, moments=True)
        if relevant and declared:
            days.add(declared)
    return [Path(subroot) / f"{day}.md" for day in sorted(days)]


def declared_single_day(source_path: Path, *, moments: bool = False) -> str | None:
    """Read only the canonical single-day slot, never an arbitrary 8-digit hash.

    No range/unknown-date inference. A populated export's actual content dates
    take precedence; this hint is used only for a genuinely empty export.
    """
    stem = Path(source_path).stem
    pattern = r"^朋友圈导出_(\d{8})(?:_[0-9a-fA-F]+)?$" if moments else r"_(\d{8})$"
    match = re.search(pattern, stem)
    if not match:
        return None
    try:
        return datetime.strptime(match.group(1), '%Y%m%d').date().isoformat()
    except ValueError:
        return None


VIDEO_SUFFIXES = {".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v"}


# Unicode 17.0 Extended_Pictographic ranges, merged from the public UCD:
# https://www.unicode.org/Public/17.0.0/ucd/emoji/emoji-data.txt
# Unicode data copyright Unicode, Inc.; https://www.unicode.org/license.txt
# A pinned table avoids a new runtime dependency or network access at export.
_PICTOGRAPH_RANGES = tuple(tuple(int(n, 16) for n in item.split("-")) for item in """
A9-A9 AE-AE 203C-203C 2049-2049 2122-2122 2139-2139 2194-2199 21A9-21AA
231A-231B 2328-2328 23CF-23CF 23E9-23F3 23F8-23FA 24C2-24C2 25AA-25AB
25B6-25B6 25C0-25C0 25FB-25FE 2600-2604 260E-260E 2611-2611 2614-2615
2618-2618 261D-261D 2620-2620 2622-2623 2626-2626 262A-262A 262E-262F
2638-263A 2640-2640 2642-2642 2648-2653 265F-2660 2663-2663 2665-2666
2668-2668 267B-267B 267E-267F 2692-2697 2699-2699 269B-269C 26A0-26A1
26A7-26A7 26AA-26AB 26B0-26B1 26BD-26BE 26C4-26C5 26C8-26C8 26CE-26CF
26D1-26D1 26D3-26D4 26E9-26EA 26F0-26F5 26F7-26FA 26FD-26FD 2702-2702
2705-2705 2708-270D 270F-270F 2712-2712 2714-2714 2716-2716 271D-271D
2721-2721 2728-2728 2733-2734 2744-2744 2747-2747 274C-274C 274E-274E
2753-2755 2757-2757 2763-2764 2795-2797 27A1-27A1 27B0-27B0 27BF-27BF
2934-2935 2B05-2B07 2B1B-2B1C 2B50-2B50 2B55-2B55 3030-3030 303D-303D
3297-3297 3299-3299 1F004-1F004 1F02C-1F02F 1F094-1F09F 1F0AF-1F0B0
1F0C0-1F0C0 1F0CF-1F0D0 1F0F6-1F0FF 1F170-1F171 1F17E-1F17F 1F18E-1F18E
1F191-1F19A 1F1AE-1F1E5 1F201-1F20F 1F21A-1F21A 1F22F-1F22F 1F232-1F23A
1F23C-1F23F 1F249-1F25F 1F266-1F321 1F324-1F393 1F396-1F397 1F399-1F39B
1F39E-1F3F0 1F3F3-1F3F5 1F3F7-1F3FA 1F400-1F4FD 1F4FF-1F53D 1F549-1F54E
1F550-1F567 1F56F-1F570 1F573-1F57A 1F587-1F587 1F58A-1F58D 1F590-1F590
1F595-1F596 1F5A4-1F5A5 1F5A8-1F5A8 1F5B1-1F5B2 1F5BC-1F5BC 1F5C2-1F5C4
1F5D1-1F5D3 1F5DC-1F5DE 1F5E1-1F5E1 1F5E3-1F5E3 1F5E8-1F5E8 1F5EF-1F5EF
1F5F3-1F5F3 1F5FA-1F64F 1F680-1F6C5 1F6CB-1F6D2 1F6D5-1F6E5 1F6E9-1F6E9
1F6EB-1F6F0 1F6F3-1F6FF 1F7DA-1F7FF 1F80C-1F80F 1F848-1F84F 1F85A-1F85F
1F888-1F88F 1F8AE-1F8AF 1F8BC-1F8BF 1F8C2-1F8CF 1F8D9-1F8FF 1F90C-1F93A
1F93C-1F945 1F947-1F9FF 1FA58-1FA5F 1FA6E-1FAFF 1FC00-1FFFD
""".split())


def _is_pictograph(char: str) -> bool:
    return any(start <= ord(char) <= end for start, end in _PICTOGRAPH_RANGES)


def _clean_summary_text(text: str) -> str:
    # Cf includes bidi controls, BOM, ZWSP, ZWNJ and soft hyphen. The extra
    # ranges cover default-ignorables outside Cf (UCD DerivedCoreProperties).
    # ZWJ / emoji selectors are only candidates here; the unit scanner below
    # retains them only as part of an emoji, never as standalone characters.
    # Tag flags require other Cf characters, which are not permitted in names.
    # Omit the entire sequence rather than silently turning it into a black flag.
    text = re.sub(r"\U0001f3f4[\U000e0020-\U000e007e]+\U000e007f", "", text)
    extra = ((0x34F, 0x34F), (0x115F, 0x1160), (0x17B4, 0x17B5),
             (0x180B, 0x180F), (0x2065, 0x2065), (0x2800, 0x2800),
             (0x3164, 0x3164), (0xFE00, 0xFE0F), (0xFFA0, 0xFFA0),
             (0xFFF0, 0xFFF8), (0xE0000, 0xE0FFF))
    return "".join(char for char in text if char in {"\u200d", "\ufe0e", "\ufe0f"} or (
        unicodedata.category(char) not in {"Cc", "Cf", "Cs"}
        and not any(start <= ord(char) <= end for start, end in extra)))


def _summary_units(text: str):
    """Keep emoji components, ZWJ chains, flags and keycaps indivisible."""
    def component_end(start):
        end = start + 1
        if end < len(text) and text[end] in {"\ufe0e", "\ufe0f"}:
            end += 1
        if end < len(text) and 0x1F3FB <= ord(text[end]) <= 0x1F3FF:
            end += 1
        return end

    index = 0
    while index < len(text):
        char = text[index]
        end = index + 1
        if _is_pictograph(char):
            end = component_end(index)
            while end + 1 < len(text) and text[end] == "\u200d" and _is_pictograph(text[end + 1]):
                end = component_end(end + 1)
        elif 0x1F1E6 <= ord(char) <= 0x1F1FF:
            if end < len(text) and 0x1F1E6 <= ord(text[end]) <= 0x1F1FF:
                end += 1
        elif char in "#0123456789" and text[end:end + 2] == "\ufe0f\u20e3":
            end += 2
        elif char in "#0123456789" and text[end:end + 1] == "\u20e3":
            end += 1
        elif char in {"\u200d", "\ufe0e", "\ufe0f"} or unicodedata.category(char).startswith("M") or 0x1F3FB <= ord(char) <= 0x1F3FF:
            index = end
            continue
        else:
            while end < len(text) and unicodedata.category(text[end]).startswith("M") and text[end] not in {"\ufe0e", "\ufe0f"}:
                end += 1
        yield text[index:end]
        index = end


def _truncate_summary(text: str) -> str:
    units, length = [], 0
    text = " ".join(_clean_summary_text(text).split()).strip(" .")
    for unit in _summary_units(text):
        if length + len(unit) > 20:
            break
        units.append(unit)
        length += len(unit)
    return "".join(units).rstrip(" .")


def _post_summary(post: Post) -> str:
    text = re.sub(r"\[em\].*?\[_em\]|\[[^\[\]\n]{1,12}\]", "", str(post.get("contentDesc") or ""))
    text = " ".join(text.split())
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f\ud800-\udfff]', "", text)
    text = _truncate_summary(" ".join(text.split()).strip(" ."))
    if text:
        return text
    media = post.get("media") or []
    if any(Path(_safe(m.get("localPath"))).suffix.lower() in VIDEO_SUFFIXES or m.get("type") == 2
           for m in media if isinstance(m, dict)):
        return "视频"
    return "图片" if media else "无正文"


def _post_directory(post: Post) -> Path:
    # Timestamp prefix also makes CON/NUL and leading dots harmless on Windows.
    stamp = _format_time(post)
    try:
        when = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S")
        return Path(str(when.year)) / f'{when:%Y%m%d-%H%M%S}_{_post_summary(post)}'
    except ValueError:
        return Path("unknown") / f'unknown_{_post_summary(post)}'


def _export_rank(export: MomentsExport, post: Post) -> tuple:
    value = export.export_time.strip()
    try:
        rank = datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        try:
            rank = datetime.strptime(value, TIME_PATTERN).timestamp()
        except ValueError:
            rank = float("-inf")
    # A deterministic tie-break, independent of discovery/input order.
    return rank, export.source_path.as_posix(), json.dumps(post, sort_keys=True, ensure_ascii=True)


UNSEEN_MARK = "（最新一版未见）"


@dataclass(frozen=True)
class _Receipt:
    pulled: float
    pulled_text: str
    usernames: frozenset[str]
    start: str
    end: str
    seen: frozenset[tuple[str, str]]
    versions: frozenset[tuple[str, str, str]]
    ordinal: int = 1


@dataclass(frozen=True)
class _AuthorNames:
    current: str
    aliases: frozenset[str]

    def display(self, name: str) -> str:
        return self.current if name in self.aliases else name


def _author_names(versions) -> dict[str, _AuthorNames]:
    """Every author nickname seen in the batch maps to one display name.

    WeFlow stamps each post with the name current when the client loaded
    it, so one pull mixes old names, the new nickname and the user's remark
    (real 2026-12-20 pull: 183/1/1). The name carried by most posts' newest
    versions wins; ties go to the newest. A single freshly loaded post must
    not rename the whole stream.
    """
    aliases: dict[str, set[str]] = defaultdict(set)
    votes: dict[str, dict[str, list]] = defaultdict(lambda: defaultdict(list))
    for (username, _), items in versions.items():
        for rank, post, _export in items:
            name = _safe(post.get("nickname"))
            if name and name != username:
                aliases[username].add(name)
        rank, post, _export = max(items, key=lambda item: item[0])
        name = _safe(post.get("nickname"))
        if name and name != username:
            votes[username][name].append(rank)
    result = {}
    for username, names in aliases.items():
        ballot = votes.get(username) or {}
        current = max(ballot, key=lambda name: (len(ballot[name]), max(ballot[name]))) if ballot else sorted(names)[0]
        result[username] = _AuthorNames(current, frozenset(names))
    return result


def _receipts(exports: Sequence[MomentsExport]) -> list[_Receipt]:
    found = []
    for export in exports:
        block = export.accumulate
        if not block:
            continue
        pulled = parse_pulled_at(block.get("pulledAt"))
        window = block.get("requestedRange") if isinstance(block.get("requestedRange"), dict) else {}
        if pulled is None or not window.get("start") or not window.get("end"):
            continue
        found.append(_Receipt(pulled, _local_minute(pulled), frozenset(export.filters.get("usernames") or []),
                              str(window["start"]), str(window["end"]),
                              frozenset((row[0], row[1]) for row in block["seen"]),
                              frozenset(tuple(row) for row in block["seen"]),
                              accumulate_ordinal(export.source_path)))
    return found


def _local_minute(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M")


def _content_key(post: Post) -> tuple:
    # Never infer image/video/Live Photo from localPath: a pull that failed
    # to decrypt one file must not look like an edited post.
    location = post.get("location") or {}
    media = [m for m in post.get("media") or [] if isinstance(m, dict)]
    return (_safe(post.get("contentDesc")),
            tuple(_safe(location.get(k)) for k in ("poiName", "address", "cityName")),
            len(media), tuple(_safe(m.get("type")) for m in media))


def _comment_key(comment: dict[str, Any], author: _AuthorNames | None) -> tuple:
    is_author = author is not None and _safe(comment.get("nickname")) in author.aliases
    return is_author, comment_identity(comment)


def _with_author_names(comment: dict[str, Any], author: _AuthorNames | None) -> dict[str, Any]:
    if author is None:
        return comment
    shown = dict(comment)
    for field in ("nickname", "refNickname"):
        if _safe(shown.get(field)):
            shown[field] = author.display(_safe(shown[field]))
    return shown


def _merge_comments(newest_first: list[tuple[Post, MomentsExport]], author: _AuthorNames | None) -> list[dict[str, Any]]:
    """Union over versions (newest first): old-only comments keep their place.

    A comment takes its images from the newest version that has most of them on
    disk: one pull may have failed to recover what another one did. A version
    whose image cannot be tied to one certain comment keeps its own line, so
    an image is neither lost nor shown under somebody else's words.
    """
    @dataclass
    class Line:
        key: tuple
        source: dict[str, Any]  # as exported, for telling comments apart; gains the images found for it
        shown: dict[str, Any]
        found: int

    def line(comment: dict[str, Any], export: MomentsExport) -> Line:
        shown = _with_author_names(comment, author)
        images, found = _resolved_comment_images(comment, export)
        return Line(_comment_key(comment, author), comment, {**shown, "images": images} if images else shown, found)

    versions = [[line(c, export) for c in post.get("comments") or [] if isinstance(c, dict)]
                for post, export in newest_first]
    merged = versions[0]
    for older in versions[1:]:
        # Pairing against the lines present before this version adds its own.
        known = list(merged)
        pairs = pair_comments([item.source for item in older], [item.source for item in known], says=comment_identity,
                              authors=author.aliases if author is not None else ()) if any(item.shown.get("images") for item in older) else {}
        position = -1
        for number, item in enumerate(older):
            if item.shown.get("images"):
                target = known[pairs[number]] if number in pairs else None
                match = next((i for i, other in enumerate(merged) if other is target), None)
            else:
                match = next((i for i in range(position + 1, len(merged)) if merged[i].key == item.key), None)
            if match is None:
                item.shown = {**item.shown, "_unseen": True}
                position += 1
                merged.insert(position, item)
                continue
            position = match
            if item.shown.get("images"):
                merged[match].source = {**merged[match].source,
                                        "images": comment_images(merged[match].source) + comment_images(item.source)}
            if item.found > merged[match].found:
                merged[match].shown = {**merged[match].shown, "images": item.shown["images"]}
                merged[match].found = item.found
    return [item.shown for item in merged]


def _resolved_comment_images(comment: Any, export: MomentsExport) -> tuple[list[dict[str, Any]], int]:
    """The comment's images with absolute paths (empty when missing) and how many exist."""
    images = []
    for image in comment_images(comment):
        path = _locate_media_source(_safe(image.get("localPath")), export.source_path.parent)
        images.append({**image, "localPath": str(path.resolve()) if path is not None else ""})
    return images, sum(bool(image["localPath"]) for image in images)


def _like_name(like: Any) -> str:
    if isinstance(like, dict):
        return _safe(like.get("nickname")) or _safe(like.get("username")) or "未知"
    return str(like)


def _merge_likes(ordered: list[Post], author: _AuthorNames | None) -> list[Any]:
    show = (lambda name: author.display(name)) if author is not None else (lambda name: name)
    latest = ordered[0].get("likes") or []
    names = [show(_like_name(like)) for like in latest]
    counts: dict[str, int] = defaultdict(int)
    for name in names:
        counts[name] += 1
    extra = []
    for older in ordered[1:]:
        older_counts: dict[str, int] = defaultdict(int)
        for like in older.get("likes") or []:
            name = show(_like_name(like))
            older_counts[name] += 1
            if older_counts[name] > counts[name]:
                counts[name] += 1
                extra.append(name + UNSEEN_MARK)
    if not extra and names == [_like_name(like) for like in latest]:
        return list(latest)
    return names + extra


def _pick_media(main: Post, group: list[tuple[Post, MomentsExport]]) -> list[Any]:
    """Each slot and Live Photo independently takes the newest local file."""
    picked = []
    for ordinal, item in enumerate(main.get("media") or []):
        if not isinstance(item, dict):
            picked.append(item)
            continue
        chosen = dict(item)
        still = live = None
        for post, export in group:
            media = post.get("media") or []
            candidate = media[ordinal] if ordinal < len(media) and isinstance(media[ordinal], dict) else {}
            found = _locate_media_source(_safe(candidate.get("localPath")), export.source_path.parent)
            if still is None and found is not None:
                still = found
                if post is not main:
                    chosen["localPath"] = str(found.resolve())
            if live is None:
                motion, _declared = _locate_live_source(candidate, found, export.source_path.parent)
                if motion is not None:
                    live = motion
                    if post is not main:
                        declared = item.get("livePhoto")
                        chosen["livePhoto"] = dict(declared) if isinstance(declared, dict) else {}
                        chosen["livePhoto"]["localPath"] = str(motion.resolve())
            if still is not None and live is not None:
                break
        picked.append(chosen)
    return picked


def _absolute_media(post: Post, export: MomentsExport) -> list[Any]:
    result = []
    for item in post.get("media") or []:
        if not isinstance(item, dict):
            result.append(item)
            continue
        item = dict(item)
        found = _locate_media_source(_safe(item.get("localPath")), export.source_path.parent)
        if found is not None:
            item["localPath"] = str(found.resolve())
        motion, _declared = _locate_live_source(item, found, export.source_path.parent)
        if motion is not None:
            live = dict(item.get("livePhoto")) if isinstance(item.get("livePhoto"), dict) else {}
            live["localPath"] = str(motion.resolve())
            item["livePhoto"] = live
        result.append(item)
    return result


def _unseen_note(key: tuple[str, str], post: Post, items, receipts: list[_Receipt]) -> str:
    day = _post_day(post)
    covering = [r for r in receipts if key[0] in r.usernames and r.start <= day <= r.end]
    if not covering:
        return ""
    latest = max(covering, key=lambda r: (r.pulled, r.ordinal))
    if key in latest.seen:
        return ""
    times = [r.pulled for r in receipts if key in r.seen]
    for rank, _post, export in items:
        if export.accumulate is None and rank[0][0] != float("-inf"):
            times.append(rank[0][0])
        elif export.accumulate is not None:
            pulled = parse_pulled_at(export.accumulate.get("pulledAt"))
            if pulled is not None:
                times.append(pulled)
    last = f"；最后见于 {_local_minute(max(times))}" if times else ""
    return f"最近一次全量拉取（{latest.pulled_text}）未见这条{last}"


def _uses_old_author_name(post: Post, author: _AuthorNames | None) -> bool:
    if author is None:
        return False
    old = author.aliases - {author.current}
    names = [_safe(post.get("nickname"))]
    names += [_safe(c.get(field)) for c in post.get("comments") or [] if isinstance(c, dict)
              for field in ("nickname", "refNickname")]
    names += [_like_name(like) for like in post.get("likes") or []]
    return any(name in old for name in names)


def _merge_versions(key, items, author: _AuthorNames | None, receipts: list[_Receipt]) -> Post:
    """Merge ascending-ranked versions; a lone plain version stays as is."""
    _, main, main_export = items[-1]
    note = _unseen_note(key, main, items, receipts) if receipts else ""
    if len(items) == 1 and not note and not _uses_old_author_name(main, author):
        return main
    newest_first = [(post, export) for _, post, export in reversed(items)]
    merged = dict(main)
    if author is not None and _safe(main.get("nickname")) in author.aliases:
        merged["nickname"] = author.current
    main_key = _content_key(main)
    same = [(post, export) for post, export in newest_first if _content_key(post) == main_key]
    merged["media"] = _pick_media(main, same)
    ordered = [post for post, _ in newest_first]
    merged["comments"] = _merge_comments(newest_first, author)
    merged["likes"] = _merge_likes(ordered, author)
    others, keys = [], {main_key}
    for post, export in newest_first:
        content = _content_key(post)
        if content in keys:
            continue
        keys.add(content)
        other = dict(post)
        other["media"] = _absolute_media(post, export)
        other["_exported"] = export.export_time
        others.append(other)
    if others:
        merged["_other_versions"] = others
    if note:
        merged["_unseen_note"] = note
    sources = {export.source_path.name for _, _, export in items}
    if len(sources) > 1:
        merged["_merged_sources"] = len(sources)
    return merged


def per_post_entries(exports: Sequence[MomentsExport], usernames: Sequence[str] | None,
                     subroot: str | Path) -> list[tuple[Path, Post, MomentsExport]]:
    """Shared batch selection, version merging and naming for rendering and B'.

    Every version of a ``(username, id)`` in the batch is merged into one
    post. The newest version supplies the text and names the folder; "newest"
    is the latest moment a version was seen, so an accumulate receipt that saw
    an older version again (a like undone and redone) makes it current. The
    folder name comes from that version's own data, never from media fallback
    that depends on which files exist. Comments and likes are unions; media
    fall back per slot to the newest version with a local file; other content
    becomes ``_other_versions``.
    """
    target_set = {str(n).strip() for n in usernames if str(n).strip()} if usernames is not None else None
    receipts = _receipts(exports)
    last_seen: dict[tuple[str, str, str], tuple[float, int]] = {}
    for receipt in receipts:
        for version in receipt.versions:
            last_seen[version] = max(last_seen.get(version, (float("-inf"), 0)), (receipt.pulled, receipt.ordinal))
    versions: dict[tuple[str, str], list[tuple[tuple, Post, MomentsExport]]] = defaultdict(list)
    for export in exports:
        for post in _selected_posts(export, target_set):
            key = (_safe(post.get("username")), _safe(post.get("id")))
            rank = _export_rank(export, post)
            seen = last_seen.get((key[0], key[1], version_fingerprint(post))) if last_seen else None
            moment = (rank[0], 0) if seen is None else max((rank[0], 0), seen)
            versions[key].append(((moment, *rank), post, export))
    authors = _author_names(versions)
    selected: dict[tuple[str, str], tuple[Post, MomentsExport, Post]] = {}
    for key, items in versions.items():
        items.sort(key=lambda item: item[0])
        main = items[-1][1]
        selected[key] = _merge_versions(key, items, authors.get(key[0]), receipts), items[-1][2], main
    groups: dict[str, list] = defaultdict(list)
    for key, (post, export, main) in selected.items():
        relative = Path(subroot) / _post_directory(main)
        groups[relative.as_posix().casefold()].append((relative, key, post, export))
    entries = []
    for group in groups.values():
        for relative, key, post, export in group:
            if len(group) > 1:
                digest = hashlib.sha256(key[1].encode("utf-8")).hexdigest()[:6]
                relative = relative.with_name(f"{relative.name}_{digest}")
            entries.append((relative / "index.md", post, export))
    paths = [p.as_posix().casefold() for p, _, _ in entries]
    if len(paths) != len(set(paths)):
        raise ValueError("Moments short-hash collision; no output was written")
    return sorted(entries, key=lambda entry: entry[0].as_posix())


def _archive_per_post(exports, usernames, cfg, subroot, clear_first, describer):
    entries = per_post_entries(exports, usernames, subroot)
    root = cfg.paths.processed / subroot
    # Do not truncate by absolute root length: it would change names between
    # live and archived roots. Refuse before deleting previous output instead.
    for relative, post, export in entries:
        folder = cfg.paths.processed / relative.parent
        candidates = [cfg.paths.processed / relative]
        for prefix, media_list in _media_sets(post):
            candidates.extend(folder / name for name in
                              _localize_media(post, media_list, export.source_path.parent, folder, prefix, copy=False)[1])
        candidates.extend(folder / name for name in
                          _localize_comments(post, export.source_path.parent, folder, copy=False)[1])
        if any(len(str(p.absolute()).encode("utf-16-le")) // 2 >= 260 for p in candidates):
            raise ValueError("Moments output exceeds Windows MAX_PATH; shorten paths.processed")
    if clear_first and root.exists():
        shutil.rmtree(root, ignore_errors=True)
    root.mkdir(parents=True, exist_ok=True)
    written = []
    for relative, post, export in entries:
        out = cfg.paths.processed / relative
        out.parent.mkdir(parents=True, exist_ok=True)
        localized = dict(post)
        localized["media"] = _localize_media(post, post.get("media") or [], export.source_path.parent, out.parent, "")[0]
        others = []
        for number, other in enumerate(post.get("_other_versions") or [], 1):
            other = dict(other)
            other["media"] = _localize_media(other, other.get("media") or [], export.source_path.parent,
                                             out.parent, f"v{number}_")[0]
            others.append(other)
        if others:
            localized["_other_versions"] = others
        localized["comments"] = _localize_comments(post, export.source_path.parent, out.parent)[0]
        annotate_moment_vision([localized], out.parent, cfg.preprocessing.image_vision,
                               cfg.paths.archived, describer=describer,
                               label_settings=cfg.preprocessing.image_label, images_only=True)
        out.write_text(_render_post_index(localized, export.source_path.name), encoding="utf-8")
        written.append(out)
    return written


def _media_sets(post: Post):
    yield "", post.get("media") or []
    for number, other in enumerate(post.get("_other_versions") or [], 1):
        yield f"v{number}_", other.get("media") or []


def _localize_media(post: Post, media_list, export_dir: Path, folder: Path, prefix: str, *,
                    copy: bool = True) -> tuple[list[dict[str, Any]], list[str]]:
    """Copy one media list beside index.md as ``<prefix><nn>.<ext>``.

    Merged versions may point at absolute paths in other export folders;
    ``_locate_media_source`` accepts those as they are.
    """
    items, names = [], []
    for ordinal, media in enumerate(media_list, 1):
        item = dict(media)
        item["_share_link_placeholder"] = _is_share_link(post, media)
        source = _locate_media_source(_safe(media.get("localPath")), export_dir)
        item["localPath"] = ""
        if source is not None:
            name = f"{prefix}{ordinal:02d}{source.suffix}"
            names.append(name)
            if copy:
                shutil.copy2(source, folder / name)
            item["localPath"] = name
        # The motion half of a Live Photo shares the still's ordinal so the
        # pair reads as one item; it never enters vision (nested, not media[]).
        live_source, live_expected = _locate_live_source(media, source, export_dir)
        if live_expected:
            declared = media.get("livePhoto")
            live_item = dict(declared) if isinstance(declared, dict) else {}
            live_item["localPath"] = ""
            if live_source is not None:
                live_name = f"{prefix}{ordinal:02d}_live{live_source.suffix}"
                names.append(live_name)
                if copy:
                    shutil.copy2(live_source, folder / live_name)
                live_item["localPath"] = live_name
            item["livePhoto"] = live_item
        items.append(item)
    return items, names


def _localize_comments(post: Post, export_dir: Path, folder: Path, *, prefix: str = "",
                       copy: bool = True) -> tuple[list[Any], list[str]]:
    """Copy comment images beside the Markdown as ``c<comment>_<n>.<ext>``.

    With ``prefix`` (the shared folder of the daily layout) they keep their
    CAS names, like post media there.
    """
    localized, names = [], []
    for number, comment in enumerate(post.get("comments") or [], 1):
        images = comment_images(comment)
        if not images:
            localized.append(comment)
            continue
        shown = []
        for ordinal, image in enumerate(images, 1):
            source = _locate_media_source(_safe(image.get("localPath")), export_dir)
            item = {**image, "localPath": ""}
            if source is not None:
                name = source.name if prefix else f"c{number:02d}_{ordinal}{source.suffix}"
                names.append(name)
                if copy and not (prefix and (folder / name).exists()):
                    folder.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(source, folder / name)
                item["localPath"] = prefix + name
            shown.append(item)
        localized.append({**comment, "images": shown})
    return localized, names


def _is_share_link(post: Post, media: dict[str, Any]) -> bool:
    """Known share kinds with a URL but no evidence of an expected local file."""
    return (post.get("type") in {5, 42, 28} and bool(_safe(media.get("url")))
            and not _safe(media.get("localPath")) and not _safe(media.get("source")))


def _render_post_body(content: str) -> str:
    """Keep source lines visible in CommonMark/GFM without visible br tags."""
    if not content:
        return ""
    lines = []
    for line in content.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        # Neutralize inline code/HTML/link syntax, which can swallow hardbreaks.
        line = html.escape(line, quote=False)
        line = re.sub(r"([\\`*_\[\]])", r"\\\1", line)
        line = line.replace("~", "&#126;")
        # A zero-width anchor prevents empty-line folding, headings, lists,
        # setext underlines and indented code. Existing U+200B lines stay intact.
        if not line or re.match(r"^(?:[ \t]|[#>+\-=:|]|\d+[.)](?:\s|$))", line):
            line = "\u200b" + line
        lines.append(line)
    return "  \n".join(lines)


def _render_media_lines(media_list) -> list[str]:
    lines = []
    for ordinal, media in enumerate(media_list, 1):
        ref = _safe(media.get("localPath"))
        if not ref:
            placeholder = "[分享链接]" if media.get("_share_link_placeholder") else f"[媒体 {ordinal} 缺失]"
            lines.extend([placeholder, ""])
        elif Path(ref).suffix.lower() in VIDEO_SUFFIXES or media.get("type") == 2:
            lines.extend([f'<video controls src="{html.escape(ref, quote=True)}"></video>', ""])
        else:
            lines.append(f"![图片 {ordinal}]({ref})")
            description = _safe(media.get("image_vision_inline"))
            if description:
                lines.append(f"> 视觉描述：{description}")
            lines.append("")
        live = media.get("livePhoto")
        if isinstance(live, dict):
            live_ref = _safe(live.get("localPath"))
            if live_ref:
                lines.extend([f'<video controls src="{html.escape(live_ref, quote=True)}" title="实况 {ordinal}"></video>', ""])
            else:
                lines.extend([f"[实况 {ordinal} 视频缺失]", ""])
    return lines


def _location_line(post: Post) -> list[str]:
    location = post.get("location") or {}
    parts = [_safe(location.get("cityName")), _safe(location.get("poiName")) or _safe(location.get("address"))]
    return ["📍 " + " - ".join(p for p in parts if p), ""] if any(parts) else []


def _export_label(value: str) -> str:
    text = _safe(value)
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text or "时间未知"
    if moment.tzinfo is not None:
        moment = moment.astimezone().replace(tzinfo=None)
    return moment.strftime("%Y-%m-%d %H:%M")


def _render_post_index(post: Post, source_name: str) -> str:
    name = _safe(post.get("nickname")) or _safe(post.get("username")) or "未知"
    lines = [f"# {_format_time(post)} {name}", ""]
    note = _safe(post.get("_unseen_note"))
    if note:
        lines.extend([f"> {note}", ""])
    lines.extend([_render_post_body(str(post.get("contentDesc") or "")), ""])
    lines.extend(_render_media_lines(post.get("media") or []))
    lines.extend(_location_line(post))
    comments = post.get("comments") or []
    lines.append(f"## 评论 {len(comments)}")
    for comment in comments:
        speaker = _safe(comment.get("nickname")) or "未知"
        target = _safe(comment.get("refNickname"))
        mark = UNSEEN_MARK if comment.get("_unseen") else ""
        lines.append(f"- {speaker}" + (f" 回复 {target}" if target else "") + f"：{_comment_body(comment)}{mark}")
        for ordinal, image in enumerate(comment_images(comment), 1):
            ref = _safe(image.get("localPath"))
            lines.append(f"  ![评论配图 {ordinal}]({ref})" if ref else f"  [评论配图 {ordinal} 缺失]")
    likes = post.get("likes") or []
    names = [(_safe(like.get("nickname")) or _safe(like.get("username")) or "未知")
             if isinstance(like, dict) else str(like) for like in likes]
    lines.extend(["", f"## 点赞 {len(likes)}", "、".join(names), ""])
    others = post.get("_other_versions") or []
    if others:
        lines.extend([f"## 其他版本 {len(others)}", ""])
        for number, other in enumerate(others, 1):
            lines.extend([f"### 较早版本 {number}（导出于 {_export_label(str(other.get('_exported') or ''))}）", "",
                          _render_post_body(str(other.get("contentDesc") or "")), ""])
            lines.extend(_render_media_lines(other.get("media") or []))
            lines.extend(_location_line(other))
    merged = post.get("_merged_sources")
    source = f"来源 `{source_name}`" + (f"（并入 {merged} 份导出）" if merged else "")
    lines.extend(["---", f'动态 ID `{post.get("id", "")}` · 类型 {post.get("type", "")} · {source}'])
    return "\n".join(lines).rstrip() + "\n"


def _render_single_post(post: Post) -> str:
    timestamp = _format_time(post)
    nickname = _safe(post.get("nickname")) or _safe(post.get("username")) or "未知"
    content = _compact_text(_safe(post.get("contentDesc")))

    lines: list[str] = [timestamp, f"{nickname}：{content}" if content else f"{nickname}："]

    for media in post.get("media") or []:
        local_path = _safe(media.get("localPath"))
        if not local_path:
            continue
        suffix = Path(local_path).suffix.lower()
        if suffix in {".mp4", ".mov", ".avi", ".mkv", ".webm"}:
            lines.append(f"[视频：{local_path}]")
        else:
            description = _safe(media.get("image_vision_inline"))
            suffix_text = f"｜{description}" if description else ""
            lines.append(f"[图片：{local_path}{suffix_text}]")

    for comment in post.get("comments") or []:
        speaker = _safe(comment.get("nickname")) or "未知"
        target = _safe(comment.get("refNickname"))
        body = _comment_body(comment)
        if target:
            lines.append(f"💬 {speaker} 回复 {target}：{body}")
        else:
            lines.append(f"💬 {speaker}：{body}")
        lines.extend(f"[评论配图：{image['localPath']}]" for image in comment_images(comment) if image.get("localPath"))

    location = post.get("location") or {}
    poi = _safe(location.get("poiName")) or _safe(location.get("address"))
    city = _safe(location.get("cityName"))
    pieces = [piece for piece in (city, poi) if piece]
    if pieces:
        lines.append(f"📍 {' - '.join(pieces)}")

    return "\n".join(lines)


def _export_filter_belongs_to(export: MomentsExport, usernames: set[str]) -> bool:
    filter_names = {
        str(value).strip()
        for value in (export.filters.get("usernames") or [])
        if str(value).strip()
    }
    return bool(filter_names) and filter_names <= usernames


def _post_matches_usernames(post: Post, usernames: set[str] | None) -> bool:
    if usernames is None:
        return True
    candidates = {
        _safe(post.get("username")),
        _safe(post.get("nickname")),
    }
    return any(candidate and candidate in usernames for candidate in candidates)


def _with_localized_media(post: Post, export_dir: Path, media_dir: Path) -> Post:
    """Copy each media file next to the markdown (``<subroot>/media/``) and
    point ``localPath`` at the copy, relative to the markdown's directory.

    This keeps the moments sidecar self-contained the same way WeFlow's
    per-session-directory export does: after the raw export is merged away
    into the archive library, the markdown still resolves its own images.
    Unresolvable paths are kept verbatim so older exports degrade gracefully.
    """
    if any(map(comment_images, post.get("comments") or [])):
        post = {**post, "comments": _localize_comments(post, export_dir, media_dir, prefix="media/")[0]}
    media_items = post.get("media") or []
    if not media_items:
        return post

    localized_media: list[Any] = []
    changed = False
    for media in media_items:
        if not isinstance(media, dict):
            localized_media.append(media)
            continue
        next_media = dict(media)
        source = _locate_media_source(_safe(media.get("localPath")), export_dir)
        if source is not None:
            media_dir.mkdir(parents=True, exist_ok=True)
            destination = media_dir / source.name
            if not destination.exists():
                shutil.copy2(source, destination)
            next_media["localPath"] = f"media/{source.name}"
            changed = True
        localized_media.append(next_media)

    if not changed:
        return post
    next_post = dict(post)
    next_post["media"] = localized_media
    return next_post


def _locate_live_source(media: Any, still: Path | None, export_dir: Path) -> tuple[Path | None, bool]:
    """Return ``(motion file, whether this item is a Live Photo)``.

    Canonical raw and newer GUI exports name the motion half in
    ``livePhoto.localPath``. Older GUI exports omit the key yet still write
    ``<still stem>_live.<ext>`` beside the still, the same WeFlow naming the
    API mapper pairs on; such a sibling counts as a Live Photo too.
    """
    if not isinstance(media, dict):
        return None, False
    live = media.get("livePhoto")
    declared = isinstance(live, dict)
    if declared:
        reference = _safe(live.get("localPath")) or _safe(live.get("mediaLocalPath"))
        source = _locate_media_source(reference, export_dir)
        if source is not None:
            return source, True
    if still is not None:
        for suffix in sorted(VIDEO_SUFFIXES):
            sibling = still.with_name(f"{still.stem}_live{suffix}")
            if sibling.is_file():
                return sibling, True
    return None, declared


def _locate_media_source(local_path: str, export_dir: Path) -> Path | None:
    if not local_path:
        return None
    path = Path(local_path)
    if path.is_absolute():
        return path if path.exists() else None
    candidate = export_dir / path
    return candidate if candidate.exists() else None


def _group_posts_by_day(posts: Iterable[Post]) -> dict[str, list[Post]]:
    grouped: dict[str, list[Post]] = defaultdict(list)
    for post in posts:
        grouped[_post_day(post)].append(post)
    return dict(grouped)


def _post_day(post: Post) -> str:
    formatted = _safe(post.get("createTimeStr"))
    if formatted:
        try:
            return datetime.strptime(formatted, TIME_PATTERN).date().isoformat()
        except ValueError:
            pass
    timestamp = int(post.get("createTime") or 0)
    return datetime.fromtimestamp(timestamp).date().isoformat() if timestamp else "unknown"


def _format_time(post: Post) -> str:
    formatted = _safe(post.get("createTimeStr"))
    if formatted:
        try:
            return datetime.strptime(formatted, TIME_PATTERN).strftime("%Y-%m-%d %H:%M:%S")
        except ValueError:
            return formatted
    timestamp = int(post.get("createTime") or 0)
    return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M:%S") if timestamp else "未知时间"


def _compact_text(value: str) -> str:
    lines = [line.strip() for line in value.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    lines = [line for line in lines if line]
    return " | ".join(lines)


def _comment_body(comment: dict[str, Any]) -> str:
    body = _compact_text(_safe(comment.get("content")))
    if body in {"[表情包]", "[表情]"}:
        return "[表情]"
    if body:
        return body
    if comment.get("emojis") or comment.get("emoji"):
        return "[表情]"
    return ""


def _safe(value: Any) -> str:
    return str(value or "").strip()


def _looks_like_moments_export(path: Path) -> bool:
    try:
        with path.open("r", encoding="utf-8-sig") as fh:
            data = json.load(fh)
    except (OSError, json.JSONDecodeError, UnicodeError):
        return False
    if not (isinstance(data, dict) and isinstance(data.get("posts"), list)):
        return False
    # WeFlow moments exports also carry one of these markers — guards against
    # chat exports that happen to include a "posts" key.
    return any(key in data for key in ("totalPosts", "filters", "exportTime"))
