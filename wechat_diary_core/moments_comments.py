"""Tell which comment is which between two views of one Moments post.

WeFlow gives comments no usable id, and names change. Pairing is only made
where it is certain; callers decide what an unpaired comment means. Images
attached to comments (``comments[].images``) follow a comment only through a
pair found here, so an image never lands on somebody else's words.
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import PurePosixPath
from typing import Any, Callable, Collection, Iterable, Mapping, Sequence


def comment_images(comment: Any) -> list[dict[str, Any]]:
    images = comment.get("images") if isinstance(comment, Mapping) else None
    return [image for image in images if isinstance(image, dict)] if isinstance(images, list) else []


def image_names(comment: Any) -> set[str]:
    """CAS file names (md5 + suffix) of the images attached to a comment."""
    return {PurePosixPath(str(image.get("localPath") or "").replace("\\", "/")).name
            for image in comment_images(comment)} - {""}


def pair_comments(left: Sequence[Mapping[str, Any]], right: Sequence[Mapping[str, Any]], *,
                  says: Callable[[Mapping[str, Any]], Any], authors: Collection[str]) -> dict[int, int]:
    """Map indexes in ``left`` to indexes in ``right`` for certain pairs only.

    A pair says the same thing, by the same person, to the same person.
    ``authors`` are all names the post's own author goes by on either side, so
    their renames do not matter. Equal numbers pair up in order; WeChat never
    reorders. When numbers differ, one of several equal comments is gone and
    only those told apart by whom they answer still pair. A friend's rename is
    accepted on evidence: one comment on each side carrying the same image.
    """
    def name(comment: Mapping[str, Any], field: str) -> str:
        value = str(comment.get(field) or "")
        return "\0author" if value in authors and value else value

    def split(lefts: list[int], rights: list[int], field: str) -> Iterable[tuple[list[int], list[int]]]:
        groups: dict[str, tuple[list[int], list[int]]] = defaultdict(lambda: ([], []))
        for index in lefts:
            groups[name(left[index], field)][0].append(index)
        for index in rights:
            groups[name(right[index], field)][1].append(index)
        return groups.values()

    def answers_differ(one: int, other: int) -> bool:
        names = name(left[one], "refNickname"), name(right[other], "refNickname")
        return all(names) and names[0] != names[1]

    texts: dict[Any, tuple[list[int], list[int]]] = defaultdict(lambda: ([], []))
    for side, items in enumerate((left, right)):
        for index, comment in enumerate(items):
            texts[says(comment)][side].append(index)
    pairs: dict[int, int] = {}
    for lefts, rights in texts.values():
        for own, theirs in split(lefts, rights, "nickname"):
            groups = [(own, theirs)] if len(own) == len(theirs) else split(own, theirs, "refNickname")
            for some, others in groups:
                if len(some) == len(others):
                    pairs.update((i, j) for i, j in zip(some, others) if not answers_differ(i, j))
        used = set(pairs.values())
        rest = [i for i in lefts if i not in pairs and image_names(left[i])]
        free = [j for j in rights if j not in used]
        for index in rest:
            matches = [j for j in free if image_names(left[index]) & image_names(right[j])]
            rivals = [i for i in rest if image_names(left[i]) & image_names(left[index])]
            if len(matches) == len(rivals) == 1 and not answers_differ(index, matches[0]):
                pairs[index] = matches[0]
    return pairs
