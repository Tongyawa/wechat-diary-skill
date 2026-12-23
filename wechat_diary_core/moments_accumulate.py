"""Accumulate-only Moments store: full pulls, add-only receipts with deltas.

Every pull is a full timeline export. The store keeps each distinct version of
every post that was ever pulled, so raw data is lossless; merging versions is
left to the renderer. A pull writes one new JSON file and never changes or
deletes an existing one:

* ``posts`` holds only post versions the store did not already contain,
  verbatim as mapped from this pull;
* ``accumulate.seen`` lists every post of this pull with its version
  fingerprint, so the complete state of any pull can be reconstructed.

The file name never matches the range or daily patterns, so range retirement
(export root and archive ingestion) cannot touch it.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

from .raw_schema import validate_moments_json


ACCUMULATE_SCHEMA = 1
ACCUMULATE_PATTERN = re.compile(
    r"^朋友圈导出_累积_([0-9]{8}-[0-9]{6})_([0-9a-f]{8})(?:_([0-9]+))?\.json$"
)
# CDN links (media URLs, thumbnails, sticker url/encryptUrl) may carry tokens
# that differ between pulls of the same unchanged post. They are dropped from
# the version fingerprint inside media, Live Photo and comment-sticker objects.
# Local CAS paths (md5-named) and sticker md5 stay part of a version.
PostKey = tuple[str, str]


def _is_volatile_key(key: Any) -> bool:
    name = str(key).lower()
    return name.endswith("url") or name == "thumb"


def accumulate_digest(path: Path) -> str | None:
    match = ACCUMULATE_PATTERN.fullmatch(Path(path).name)
    return match.group(2) if match else None


def is_accumulate_file(path: Path) -> bool:
    return accumulate_digest(path) is not None


def accumulate_ordinal(path: Path) -> int:
    """Same-second receipts carry ``_2``, ``_3``…; they were published in that order."""
    match = ACCUMULATE_PATTERN.fullmatch(Path(path).name)
    return int(match.group(3)) if match and match.group(3) else 1


def accounts_digest(usernames: Iterable[str]) -> str:
    """Same digest as ``mapper.moments_filename`` for the same account set."""
    joined = "".join(sorted(str(value) for value in usernames if str(value)))
    return hashlib.sha1(joined.encode("utf-8")).hexdigest()[:8]


def _without_links(item: Any) -> Any:
    if not isinstance(item, Mapping):
        return item
    return {key: value for key, value in item.items() if not _is_volatile_key(key)}


def _stable_media(item: Any) -> Any:
    stable = _without_links(item)
    if isinstance(stable, dict) and isinstance(item.get("livePhoto"), Mapping):
        stable["livePhoto"] = _without_links(item["livePhoto"])
    return stable


def _strip_links(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _strip_links(item) for key, item in value.items() if not _is_volatile_key(key)}
    if isinstance(value, list):
        return [_strip_links(item) for item in value]
    return value


def _stable_comment(comment: Any) -> Any:
    # Comments may gain attachment fields (stickers today); drop every CDN
    # link at any depth, keep md5 and the rest.
    return _strip_links(comment)


COMMENT_NAME_FIELDS = frozenset({"nickname", "refNickname", "id", "refCommentId"})
# Images are recovered separately from the text and may be missing from one
# pull, so having them or not never makes it another comment.
COMMENT_RECOVERED_FIELDS = frozenset({"images"})


def comment_identity(comment: Mapping[str, Any]) -> str:
    """What a comment says, independent of who it names (names change).

    Text, stickers (by md5) and any future attachment field count; display
    names, the always-empty WeFlow ids and recovered images do not.
    """
    ignored = COMMENT_NAME_FIELDS | COMMENT_RECOVERED_FIELDS
    body = {key: value for key, value in _strip_links(comment).items() if key not in ignored}
    return json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def version_fingerprint(post: Mapping[str, Any]) -> str:
    """Identify one post version; everything but volatile CDN links counts."""
    stable = dict(post)
    if isinstance(post.get("media"), list):
        stable["media"] = [_stable_media(item) for item in post["media"]]
    if isinstance(post.get("comments"), list):
        stable["comments"] = [_stable_comment(item) for item in post["comments"]]
    text = json.dumps(stable, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def post_key(post: Mapping[str, Any]) -> PostKey:
    return str(post.get("username") or "").strip(), str(post.get("id") or "").strip()


def receipt_of(data: Mapping[str, Any]) -> dict[str, Any] | None:
    """The validated accumulate block of a loaded JSON, or None."""
    block = data.get("accumulate")
    if not isinstance(block, Mapping) or block.get("schema") != ACCUMULATE_SCHEMA:
        return None
    seen = block.get("seen")
    if not isinstance(seen, list) or any(
        not isinstance(row, list) or len(row) != 3 or not all(isinstance(v, str) and v for v in row)
        for row in seen
    ):
        return None
    if not isinstance(block.get("pulledAt"), str):
        return None
    return dict(block)


def parse_pulled_at(value: Any) -> float | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.astimezone()
    return moment.timestamp()


@dataclass(frozen=True)
class StoredFile:
    path: Path
    data: dict[str, Any]
    receipt: dict[str, Any] | None


@dataclass
class StoreState:
    """What a store already holds for one exact account set."""

    files: list[StoredFile] = field(default_factory=list)
    # Versions held by add-only accumulate files: the only storage a receipt
    # may rely on. Daily and range snapshots can be overwritten or retired.
    versions: dict[PostKey, set[str]] = field(default_factory=dict)
    # Everything any snapshot shows, for reporting new / historical / unseen.
    known: dict[PostKey, set[str]] = field(default_factory=dict)
    create_times: dict[PostKey, int] = field(default_factory=dict)

    @property
    def latest_receipt(self) -> StoredFile | None:
        receipts = [item for item in self.files if item.receipt is not None]
        if not receipts:
            return None
        return max(receipts, key=lambda item: (parse_pulled_at(item.receipt["pulledAt"]) or float("-inf"),
                                               accumulate_ordinal(item.path)))


def load_store(root: Path, accounts: Iterable[str]) -> StoreState:
    """Read root-level Moments JSON whose actual account set equals ``accounts``.

    Only posts physically present in accumulate files count as stored
    versions. A daily or range snapshot may later be replaced without backup,
    so a receipt must never lean on it; a receipt's ``seen`` list never proves
    storage either, so deleting a file self-heals on the next pull.
    """
    wanted = {str(value) for value in accounts if str(value)}
    state = StoreState()
    if not root.is_dir():
        return state
    for path in sorted(root.glob("*.json")):
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError, UnicodeError):
            continue
        if not isinstance(data, dict) or not isinstance(data.get("posts"), list):
            continue
        filters = data.get("filters")
        names = filters.get("usernames") if isinstance(filters, dict) else None
        if not isinstance(names, list) or {str(v) for v in names if str(v)} != wanted:
            continue
        try:
            validate_moments_json(data)
        except ValueError:
            continue
        state.files.append(StoredFile(path, data, receipt_of(data) if is_accumulate_file(path) else None))
        for post in data["posts"]:
            if not isinstance(post, dict):
                continue
            key = post_key(post)
            if not all(key):
                continue
            fingerprint = version_fingerprint(post)
            state.known.setdefault(key, set()).add(fingerprint)
            if is_accumulate_file(path):
                state.versions.setdefault(key, set()).add(fingerprint)
            state.create_times.setdefault(key, int(post.get("createTime") or 0))
    return state


@dataclass(frozen=True)
class AccumulateResult:
    path: Path | None
    total_seen: int
    new_posts: tuple[tuple[PostKey, int], ...] = ()
    new_historical: tuple[tuple[PostKey, int], ...] = ()
    new_versions: tuple[tuple[PostKey, int], ...] = ()
    unseen: tuple[tuple[PostKey, int], ...] = ()
    # Versions already in other snapshots, stored into the accumulate store
    # for the first time (a first pull in a folder of range or daily files).
    adopted: int = 0
    needs_review: bool = False
    reason: str = ""

    @property
    def written(self) -> bool:
        return self.path is not None


def accumulate_filename(digest: str, pulled: datetime, ordinal: int = 1) -> str:
    suffix = "" if ordinal <= 1 else f"_{ordinal}"
    return f"朋友圈导出_累积_{pulled:%Y%m%d-%H%M%S}_{digest}{suffix}.json"


def write_accumulate(
    root: Path,
    data: Mapping[str, Any],
    *,
    usernames: Sequence[str],
    start: date,
    end: date,
    pulled_at: datetime | None = None,
) -> AccumulateResult:
    """Write one add-only receipt (plus new versions) for a full pull.

    ``data`` is canonical Moments JSON already mapped for ``usernames`` with
    its media published under ``root``. Nothing existing is modified.
    """
    accounts = sorted({str(value) for value in usernames if str(value)})
    if not accounts:
        raise ValueError("朋友圈累积导出 usernames 不能为空")
    if start > end:
        raise ValueError("朋友圈累积区间无效")
    validate_moments_json(dict(data))
    pulled = (pulled_at or datetime.now()).astimezone()
    current: dict[PostKey, dict[str, Any]] = {}
    for post in data["posts"]:
        key = post_key(post)
        if not all(key) or key[0] not in accounts or key in current:
            raise ValueError(f"动态身份为空、重复或不在账号集合：{key}")
        current[key] = dict(post)

    state = load_store(root, accounts)
    known_keys = set(state.known)
    latest_known = max(state.create_times.values(), default=None)
    seen_rows = [[key[0], key[1], version_fingerprint(post)] for key, post in current.items()]
    fresh: list[dict[str, Any]] = []
    new_posts, new_historical, new_versions = [], [], []
    for (key, post), (_, _, fingerprint) in zip(current.items(), seen_rows):
        created = int(post.get("createTime") or 0)
        if fingerprint not in state.versions.get(key, ()):
            fresh.append(post)
        if key not in known_keys:
            new_posts.append((key, created))
            if latest_known is not None and created < latest_known:
                new_historical.append((key, created))
        elif fingerprint not in state.known[key]:
            new_versions.append((key, created))

    def unseen_in(window_start: date, window_end: date, seen_keys: set[PostKey]):
        return sorted(((key, created) for key, created in state.create_times.items()
                       if key not in seen_keys and created > 0
                       and window_start <= datetime.fromtimestamp(created).date() <= window_end),
                      key=lambda item: (item[1], item[0]))

    unseen = unseen_in(start, end, set(current))
    common = dict(total_seen=len(current), new_posts=tuple(new_posts), new_historical=tuple(new_historical),
                  new_versions=tuple(new_versions), unseen=tuple(unseen),
                  adopted=len(fresh) - len(new_posts) - len(new_versions))

    if not current and unseen:
        return AccumulateResult(None, needs_review=True,
                                reason="本次拉到 0 条动态，库里在本次区间内有动态；未写回执（多半是本机缓存或账号问题）", **common)
    if not current:
        return AccumulateResult(None, reason="本次拉到 0 条动态，库里在本次区间内也没有；未写文件。"
                                "请核对账号是否为 wxid、对方朋友圈是否已在本机微信加载", **common)
    latest = state.latest_receipt
    if not fresh and latest is not None:
        previous = {tuple(row) for row in latest.receipt["seen"]}
        window = latest.receipt.get("requestedRange") or {}
        try:
            old_unseen = unseen_in(date.fromisoformat(window["start"]), date.fromisoformat(window["end"]),
                                   {(row[0], row[1]) for row in previous})
        except (KeyError, TypeError, ValueError):
            old_unseen = None
        # A daily or range snapshot exported after that receipt may show other
        # versions; the renderer ranks it, so this pull must be re-asserted.
        latest_pulled = parse_pulled_at(latest.receipt["pulledAt"]) or float("-inf")
        newer_snapshot = any(item.receipt is None and not is_accumulate_file(item.path)
                             and (parse_pulled_at(item.data.get("exportTime")) or float("-inf")) > latest_pulled
                             for item in state.files)
        # Same versions seen, and the unseen verdict would not change (a wider
        # range that newly covers a missing post must be recorded).
        if previous == {tuple(row) for row in seen_rows} and old_unseen == unseen and not newer_snapshot:
            return AccumulateResult(None, reason=f"无变化，未写文件（与 {latest.path.name} 相同）", **common)

    payload = {
        "exportTime": str(data.get("exportTime") or pulled.isoformat(timespec="seconds")),
        "filters": {"usernames": accounts},
        "totalPosts": len(fresh),
        "posts": fresh,
        "accumulate": {
            "schema": ACCUMULATE_SCHEMA,
            "pulledAt": pulled.isoformat(timespec="seconds"),
            "requestedRange": {"start": start.isoformat(), "end": end.isoformat()},
            "seen": seen_rows,
            "stats": {"seen": len(current), "newPosts": len(new_posts),
                      "newHistoricalPosts": len(new_historical), "newVersions": len(new_versions),
                      "adoptedVersions": common["adopted"], "unseen": len(unseen)},
        },
    }
    validate_moments_json(payload)
    root.mkdir(parents=True, exist_ok=True)
    digest = accounts_digest(accounts)
    temporary = root / f".moments-accumulate-{uuid.uuid4().hex}.tmp"
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        ordinal = 1
        while True:
            target = root / accumulate_filename(digest, pulled, ordinal)
            try:
                # link() refuses an existing name, so no earlier receipt is ever replaced.
                os.link(temporary, target)
            except FileExistsError:
                ordinal += 1
                continue
            except OSError:
                # No hard links here: reserve the name exclusively, then publish.
                try:
                    os.close(os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
                except FileExistsError:
                    ordinal += 1
                    continue
                try:
                    os.replace(temporary, target)
                except BaseException:
                    # Do not leave our empty placeholder behind: an unreadable
                    # receipt would freeze range retirement for this account.
                    if target.exists() and target.stat().st_size == 0:
                        target.unlink()
                    raise
            break
    finally:
        temporary.unlink(missing_ok=True)
    return AccumulateResult(target, **common)


def describe_result(result: AccumulateResult, accounts: Sequence[str]) -> list[str]:
    """Console lines answering: anything new, including historical posts?"""

    def when(created: int) -> str:
        return datetime.fromtimestamp(created).strftime("%Y-%m-%d %H:%M") if created else "未知时间"

    def listing(items: Sequence[tuple[PostKey, int]], limit: int = 5) -> str:
        shown = "、".join(when(created) for _, created in items[:limit])
        return shown + (f" 等 {len(items)} 条" if len(items) > limit else "")

    lines = [f"累积拉取 {', '.join(accounts)}：本次看到 {result.total_seen} 条。"]
    new_text = f"新动态 {len(result.new_posts)} 条"
    if result.new_posts:
        new_text += f"（{listing(result.new_posts)}）"
    if result.new_historical:
        new_text += f"；其中历史新增 {len(result.new_historical)} 条（{listing(result.new_historical)}），多为新开放可见或本机新加载的旧动态"
    lines.append(new_text + "。")
    lines.append(f"已有动态的新版本 {len(result.new_versions)} 条（评论、点赞、昵称、正文或媒体有变化）。")
    if result.adopted:
        lines.append(f"另有 {result.adopted} 个已在区间或单日快照里的版本首次存进累积库（快照可能被覆写，累积库只信自己的文件）。")
    if result.unseen:
        lines.append(f"本次未见 {len(result.unseen)} 条（{listing(result.unseen)}）；库里照旧保留，不做删除。")
    if result.path is not None:
        lines.append(f"已写入 {result.path.name}。")
    elif result.reason:
        lines.append(result.reason + "。")
    return lines
