"""Accumulate-only Moments: add-only receipts, lossless versions, merged render.

Synthetic, evidence-shaped data only; no private IDs or source text.
"""
from __future__ import annotations

import copy
import io
import json
import os
import re
import tempfile
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlparse

from scripts import archive_exports, export_bulk_raw as driver
from wechat_diary_core.backends.weflow_api.backend import WeflowApiBackend
from wechat_diary_core.backends.weflow_api.client import WeflowApiClient
from wechat_diary_core.config import load_config
from wechat_diary_core.moments_accumulate import (
    ACCUMULATE_PATTERN, accounts_digest, accumulate_filename, version_fingerprint, write_accumulate)
from wechat_diary_core import moments_ranges as ranges
from wechat_diary_core.preprocessing.moments import (
    archive_moments_for, declared_single_day, load_moments_export, per_post_entries)
from test_self_moments_bulk import _Response, _export_fixture


AUTHOR = "wxid_author_placeholder"
DIGEST = accounts_digest([AUTHOR])
START, END = date(2010, 1, 1), date(2031, 12, 31)


def post(pid, day="2031/02/03 10:11:12", *, content="Body", nickname="Author", comments=None, likes=None,
         media=None, location=None):
    when = datetime.strptime(day, "%Y/%m/%d %H:%M:%S")
    return {
        "id": pid, "username": AUTHOR, "nickname": nickname,
        "createTime": int(when.timestamp()), "createTimeStr": day,
        "contentDesc": content, "type": 1, "media": media or [],
        "likes": likes or [], "comments": comments or [],
        "location": location or {"poiName": "", "address": "", "cityName": ""},
    }


def comment(nickname, content, **extra):
    return {"id": "", "nickname": nickname, "content": content, "refCommentId": "", "refNickname": "", **extra}


def pulled(data_posts, export_time="2031-02-04 12:00:00"):
    return {"filters": {"usernames": [AUTHOR]}, "posts": data_posts,
            "totalPosts": len(data_posts), "exportTime": export_time}


class WriterTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="moments-accumulate-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "raw"
        self.clock = datetime(2031, 2, 4, 12, 0, 0)

    def pull(self, posts, *, start=START, end=END, minutes=0):
        when = self.clock + timedelta(minutes=minutes)
        return write_accumulate(self.root, pulled(copy.deepcopy(posts), when.strftime("%Y-%m-%d %H:%M:%S")),
                                usernames=[AUTHOR], start=start, end=end, pulled_at=when)

    def snapshot(self):
        return {p.name: p.read_bytes() for p in self.root.iterdir()} if self.root.exists() else {}

    def test_first_pull_writes_all_then_identical_pull_writes_nothing(self):
        a, b = post("1001"), post("1002", "2031/02/03 11:00:00")
        first = self.pull([a, b])
        self.assertTrue(first.written)
        data = json.loads(first.path.read_text(encoding="utf-8"))
        self.assertEqual([p["id"] for p in data["posts"]], ["1001", "1002"])
        self.assertEqual(len(data["accumulate"]["seen"]), 2)
        self.assertEqual(data["accumulate"]["requestedRange"], {"start": "2010-01-01", "end": "2031-12-31"})
        before = self.snapshot()
        again = self.pull([b, a], minutes=1, end=END + timedelta(days=1))
        self.assertFalse(again.written)
        self.assertIn("无变化", again.reason)
        self.assertEqual(self.snapshot(), before)

    def test_new_latest_and_new_historical_posts_only_carry_new_versions(self):
        self.pull([post("1001", "2031/02/03 10:00:00")])
        result = self.pull([post("1001", "2031/02/03 10:00:00"), post("1002", "2031/02/05 10:00:00"),
                            post("0999", "2030/05/04 00:42:48")], minutes=1)
        data = json.loads(result.path.read_text(encoding="utf-8"))
        self.assertEqual(sorted(p["id"] for p in data["posts"]), ["0999", "1002"])
        self.assertEqual(len(data["accumulate"]["seen"]), 3)
        self.assertEqual([key[1] for key, _ in result.new_historical], ["0999"])
        self.assertEqual(data["accumulate"]["stats"]["newHistoricalPosts"], 1)

    def test_disappeared_post_writes_receipt_only_and_keeps_old_bytes(self):
        self.pull([post("1001"), post("1002", "2031/02/03 11:00:00")])
        before = self.snapshot()
        result = self.pull([post("1001")], minutes=1)
        self.assertTrue(result.written)
        data = json.loads(result.path.read_text(encoding="utf-8"))
        self.assertEqual(data["posts"], [])
        self.assertEqual([key[1] for key, _ in result.unseen], ["1002"])
        for name, raw in before.items():
            self.assertEqual((self.root / name).read_bytes(), raw)

    def test_removed_comment_and_rename_store_a_new_version(self):
        self.pull([post("1001", comments=[comment("Author", "a"), comment("Reader", "b")])])
        removed = self.pull([post("1001", comments=[comment("Author", "a")])], minutes=1)
        self.assertEqual([key[1] for key, _ in removed.new_versions], ["1001"])
        renamed = self.pull([post("1001", nickname="Renamed", comments=[comment("Renamed", "a")])], minutes=2)
        self.assertEqual(len(renamed.new_versions), 1)

    def test_cdn_links_do_not_create_versions_but_md5_does(self):
        sticker = {"url": "https://cdn.invalid/a", "encryptUrl": "https://cdn.invalid/b", "md5": "f" * 32}
        base = post("1001", media=[{"url": "https://cdn.invalid/x?t=1", "thumb": "https://cdn.invalid/t?1",
                                     "localPath": "_media/images/aa/" + "a" * 32 + ".jpg",
                                     "livePhoto": {"url": "https://cdn.invalid/l?1", "localPath": "_media/videos/bb/" + "b" * 32 + ".mp4"}}],
                     comments=[comment("Reader", "hi", emojis=[sticker])])
        changed = copy.deepcopy(base)
        changed["media"][0].update(url="https://cdn.invalid/x?t=2", thumb="https://cdn.invalid/t?2")
        changed["media"][0]["livePhoto"]["url"] = "https://cdn.invalid/l?2"
        changed["comments"][0]["emojis"][0].update(url="https://cdn.invalid/c", encryptUrl="https://cdn.invalid/d")
        self.assertEqual(version_fingerprint(base), version_fingerprint(changed))
        upgraded = copy.deepcopy(base)
        upgraded["media"][0]["localPath"] = "_media/images/cc/" + "c" * 32 + ".jpg"
        self.assertNotEqual(version_fingerprint(base), version_fingerprint(upgraded))
        self.pull([base])
        self.assertFalse(self.pull([changed], minutes=1).written)

    def test_zero_post_pull_never_writes_and_reviews_only_when_range_had_posts(self):
        self.pull([post("1001", "2031/02/03 10:00:00")])
        before = self.snapshot()
        inside = self.pull([], minutes=1)
        self.assertFalse(inside.written)
        self.assertTrue(inside.needs_review)
        outside = self.pull([], minutes=2, start=date(2031, 3, 1), end=date(2031, 3, 2))
        self.assertFalse(outside.written)
        self.assertFalse(outside.needs_review)
        self.assertEqual(self.snapshot(), before)

    def test_snapshots_are_reported_but_never_trusted_as_storage(self):
        # Range and daily files can later be overwritten or retired, so the
        # first accumulate pull stores its own copy of every version.
        self.root.mkdir(parents=True)
        legacy = self.root / f"朋友圈导出_区间_20310203-20310203_{DIGEST}.json"
        legacy.write_text(json.dumps(pulled([post("1001")]), ensure_ascii=False), encoding="utf-8")
        before = legacy.read_bytes()
        result = self.pull([post("1001"), post("1002", "2031/02/03 11:00:00")])
        data = json.loads(result.path.read_text(encoding="utf-8"))
        self.assertEqual([p["id"] for p in data["posts"]], ["1001", "1002"])
        self.assertEqual([key[1] for key, _ in result.new_posts], ["1002"])
        self.assertEqual(result.adopted, 1)
        self.assertEqual(legacy.read_bytes(), before)

    def test_overwritten_daily_snapshot_cannot_take_a_version_with_it(self):
        self.root.mkdir(parents=True)
        daily = self.root / f"朋友圈导出_20310203_{DIGEST}.json"
        daily.write_text(json.dumps(pulled([post("1001", comments=[comment("Reader", "kept")])])), encoding="utf-8")
        self.pull([post("1001", comments=[comment("Reader", "kept")])])
        # A same-day daily rerun replaces its file without backup.
        daily.write_text(json.dumps(pulled([post("1001")])), encoding="utf-8")
        stored = [p for f in self.root.glob("朋友圈导出_累积_*.json")
                  for p in json.loads(f.read_text(encoding="utf-8"))["posts"]]
        self.assertTrue(any(c["content"] == "kept" for p in stored for c in p["comments"]))

    def test_wider_range_that_newly_covers_a_missing_post_writes_a_receipt(self):
        self.pull([post("0601", "2031/06/01 10:00:00"), post("0701", "2031/07/01 10:00:00")],
                  start=date(2031, 6, 1), end=date(2031, 7, 31))
        narrow = self.pull([post("0701", "2031/07/01 10:00:00")], minutes=1,
                           start=date(2031, 7, 1), end=date(2031, 7, 31))
        self.assertTrue(narrow.written)
        same = self.pull([post("0701", "2031/07/01 10:00:00")], minutes=2,
                         start=date(2031, 7, 1), end=date(2031, 8, 1))
        self.assertFalse(same.written)  # end rolled forward, verdict unchanged
        wider = self.pull([post("0701", "2031/07/01 10:00:00")], minutes=3,
                          start=date(2031, 6, 1), end=date(2031, 8, 1))
        self.assertTrue(wider.written)
        self.assertEqual([key[1] for key, _ in wider.unseen], ["0601"])

    def test_without_hard_links_same_second_receipts_never_overwrite(self):
        # exists() answering False models two processes racing past a check.
        with patch("wechat_diary_core.moments_accumulate.os.link", side_effect=PermissionError("no links")), \
                patch.object(Path, "exists", return_value=False):
            first = self.pull([post("1001")])
            second = self.pull([post("1001", content="Changed")])
        self.assertNotEqual(first.path, second.path)
        self.assertEqual(json.loads(first.path.read_text(encoding="utf-8"))["posts"][0]["contentDesc"], "Body")
        self.assertEqual(json.loads(second.path.read_text(encoding="utf-8"))["posts"][0]["contentDesc"], "Changed")

    def test_other_account_sets_are_not_the_same_store(self):
        self.root.mkdir(parents=True)
        other = pulled([post("1001")])
        other["filters"]["usernames"] = [AUTHOR, "wxid_second_placeholder"]
        (self.root / "other.json").write_text(json.dumps(other), encoding="utf-8")
        result = self.pull([post("1001")])
        self.assertEqual(len(json.loads(result.path.read_text(encoding="utf-8"))["posts"]), 1)

    def test_same_second_gets_ordinal_and_name_never_matches_range_daily_or_day_patterns(self):
        first = self.pull([post("1001")])
        second = self.pull([post("1001", content="Changed")])
        self.assertNotEqual(first.path, second.path)
        self.assertTrue(second.path.name.endswith(f"_{DIGEST}_2.json"))
        for path in (first.path, second.path):
            self.assertRegex(path.name, ACCUMULATE_PATTERN)
            self.assertIsNone(ranges.range_digest(path))
            self.assertIsNone(ranges.moments_digest(path))
            # Like range names, the digest may be 8 digits; root files never take
            # the two-level chat route, so DAY_PATTERN is not relied on here.
            self.assertIsNone(declared_single_day(path, moments=True))
        self.assertEqual(accumulate_filename(DIGEST, datetime(2031, 2, 4, 9, 8, 7)),
                         f"朋友圈导出_累积_20310204-090807_{DIGEST}.json")

    def test_failed_publish_leaves_no_empty_placeholder(self):
        with patch("wechat_diary_core.moments_accumulate.os.link", side_effect=PermissionError("no links")), \
                patch("wechat_diary_core.moments_accumulate.os.replace", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.pull([post("1001")])
        self.assertEqual([p.name for p in self.root.iterdir()], [])

    def test_deleted_store_file_self_heals_on_next_pull(self):
        first = self.pull([post("1001")])
        first.path.unlink()
        again = self.pull([post("1001")], minutes=1)
        self.assertEqual(len(json.loads(again.path.read_text(encoding="utf-8"))["posts"]), 1)


class RenderTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="moments-accumulate-render-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "config.toml").write_text(
            '[paths]\nraw="raw"\nprocessed="processed"\narchived="archived"\n'
            f'[daily_export]\nself_moments_usernames=["{AUTHOR}"]\ntarget_usernames=[]\n', encoding="utf-8")
        self.cfg = load_config(self.root / "config.toml")
        self.raw = self.cfg.paths.raw
        self.raw.mkdir()
        self.minute = 0

    def accumulate(self, posts, root=None):
        self.minute += 1
        when = datetime(2031, 2, 4, 12, self.minute, 0)
        result = write_accumulate(root or self.raw, pulled(copy.deepcopy(posts), when.isoformat()),
                                  usernames=[AUTHOR], start=START, end=END, pulled_at=when)
        return result

    def render(self):
        written = archive_moments_for([AUTHOR], config=self.cfg, subroot="own")
        return {p.parent.name: p.read_text(encoding="utf-8") for p in written}

    def only(self):
        bodies = self.render()
        self.assertEqual(len(bodies), 1)
        return next(iter(bodies.values()))

    def test_deleted_comment_survives_once_across_three_versions(self):
        a, b, c = comment("Reader", "A"), comment("Reader", "B"), comment("Reader", "C")
        self.accumulate([post("1001", comments=[a, b])])
        self.accumulate([post("1001", comments=[a, b, c])])
        self.accumulate([post("1001", comments=[a, c])])
        body = self.only()
        lines = [line for line in body.splitlines() if line.startswith("- ")]
        self.assertEqual(lines, ["- Reader：A", "- Reader：B（最新一版未见）", "- Reader：C"])
        self.assertIn("## 评论 3", body)
        self.assertIn("（并入 3 份导出）", body)

    def test_author_rename_never_doubles_comments_or_likes(self):
        old = post("1001", nickname="Old name", comments=[comment("Old name", "mine"), comment("Reader", "same")],
                   likes=["Old name", "Reader"])
        new = post("1001", nickname="New name", comments=[comment("New name", "mine"), comment("Reader", "same")],
                   likes=["New name", "Reader"])
        gone = post("1002", "2031/01/01 09:00:00", nickname="Old name", comments=[comment("Old name", "bye")])
        self.accumulate([old, gone])
        self.accumulate([new])
        bodies = self.render()
        first = next(body for name, body in bodies.items() if name.startswith("20310203"))
        self.assertIn("# 2031-02-03 10:11:12 New name", first)
        self.assertEqual([l for l in first.splitlines() if l.startswith("- ")], ["- New name：mine", "- Reader：same"])
        self.assertIn("## 点赞 2\nNew name、Reader", first)
        self.assertNotIn("Old name", first)
        deleted = next(body for name, body in bodies.items() if name.startswith("20310101"))
        self.assertIn("New name：bye", deleted)
        self.assertIn("> 最近一次全量拉取（2031-02-04 12:02）未见这条；最后见于 2031-02-04 12:01", deleted)

    def test_one_freshly_loaded_post_does_not_rename_the_whole_stream(self):
        # Real pulls mix per-post name stamps: most posts carry the remark,
        # one newly loaded post carries the new nickname.
        self.accumulate([post("1001", nickname="Remark"), post("1002", "2031/02/03 11:00:00", nickname="Remark"),
                         post("1003", "2031/02/03 12:00:00", nickname="Remark", comments=[comment("Remark", "note")])])
        self.accumulate([post("1001", nickname="Remark"), post("1002", "2031/02/03 11:00:00", nickname="Remark"),
                         post("1003", "2031/02/03 12:00:00", nickname="Fresh", comments=[comment("Fresh", "note")])])
        bodies = self.render()
        self.assertTrue(all("Fresh" not in body for body in bodies.values()))
        third = next(body for name, body in bodies.items() if name.startswith("20310203-12"))
        self.assertEqual([l for l in third.splitlines() if l.startswith("- ")], ["- Remark：note"])

    def test_author_and_friend_same_short_comment_are_not_merged(self):
        self.accumulate([post("1001", comments=[comment("Author", "ok"), comment("Reader", "ok")])])
        self.accumulate([post("1001", comments=[comment("Author", "ok")])])
        body = self.only()
        self.assertEqual([l for l in body.splitlines() if l.startswith("- ")],
                         ["- Author：ok", "- Reader：ok（最新一版未见）"])

    def test_changed_text_keeps_other_version_and_md5_upgrade_does_not(self):
        cas = self.raw / "_media" / "images"
        (cas / "aa").mkdir(parents=True); (cas / "bb").mkdir(parents=True)
        thumb = cas / "aa" / ("a" * 32 + ".jpg"); thumb.write_bytes(b"THUMB")
        full = cas / "bb" / ("b" * 32 + ".jpg"); full.write_bytes(b"FULL")
        rel = lambda p: p.relative_to(self.raw).as_posix()
        self.accumulate([post("1001", content="Before", media=[{"localPath": rel(thumb)}])])
        self.accumulate([post("1001", content="Before", media=[{"localPath": rel(full)}])])
        body = self.only()
        self.assertNotIn("其他版本", body)
        folder = next((self.cfg.paths.processed / "own").rglob("index.md")).parent
        self.assertEqual((folder / "01.jpg").read_bytes(), b"FULL")
        self.accumulate([post("1001", content="After", media=[{"localPath": rel(full)}])])
        bodies = self.render()
        body = next(iter(bodies.values()))
        self.assertIn("After", body.split("## 评论")[0])
        self.assertIn("## 其他版本 1", body)
        self.assertIn("### 较早版本 1", body)
        self.assertIn("![图片 1](v1_01.jpg)", body)
        folder = next((self.cfg.paths.processed / "own").rglob("index.md")).parent
        self.assertEqual((folder / "v1_01.jpg").read_bytes(), b"FULL")

    def test_missing_newest_media_falls_back_per_slot_even_from_another_folder(self):
        elsewhere = self.raw / "older-pull"
        (elsewhere / "_media" / "images" / "aa").mkdir(parents=True)
        (elsewhere / "_media" / "images" / "aa" / ("a" * 32 + ".jpg")).write_bytes(b"OLD-FILE")
        (elsewhere / "_media" / "videos" / "cc").mkdir(parents=True)
        (elsewhere / "_media" / "videos" / "cc" / ("c" * 32 + ".mp4")).write_bytes(b"OLD-LIVE")
        old = post("1001", media=[{"localPath": "_media/images/aa/" + "a" * 32 + ".jpg",
                                   "livePhoto": {"localPath": "_media/videos/cc/" + "c" * 32 + ".mp4"}}])
        self.accumulate([old], root=elsewhere)
        # Newest pull failed to decrypt both: URL only, no livePhoto key at all.
        self.accumulate([post("1001", media=[{"url": "https://cdn.invalid/x"}])])
        body = self.only()
        self.assertNotIn("其他版本", body)
        self.assertIn("![图片 1](01.jpg)", body)
        self.assertIn('src="01_live.mp4"', body)
        folder = next((self.cfg.paths.processed / "own").rglob("index.md")).parent
        self.assertEqual((folder / "01.jpg").read_bytes(), b"OLD-FILE")
        self.assertEqual((folder / "01_live.mp4").read_bytes(), b"OLD-LIVE")

    def test_unseen_note_only_inside_latest_receipt_range(self):
        self.accumulate([post("1001", "2031/02/03 10:00:00"), post("0001", "2015/01/01 10:00:00")])
        self.minute += 1
        when = datetime(2031, 2, 4, 12, self.minute)
        write_accumulate(self.raw, pulled([], when.isoformat()), usernames=[AUTHOR],
                         start=date(2031, 1, 1), end=END, pulled_at=when)
        bodies = self.render()
        recent = next(body for name, body in bodies.items() if name.startswith("20310203"))
        older = next(body for name, body in bodies.items() if name.startswith("20150101"))
        self.assertNotIn("未见这条", older)
        self.assertNotIn("未见这条", recent)  # zero-post pull wrote no receipt
        self.accumulate([post("0001", "2015/01/01 10:00:00")])
        bodies = self.render()
        recent = next(body for name, body in bodies.items() if name.startswith("20310203"))
        self.assertIn("未见这条", recent)

    def test_merge_is_independent_of_input_order(self):
        self.accumulate([post("1001", comments=[comment("Reader", "A")], likes=["X"])])
        self.accumulate([post("1001", comments=[comment("Reader", "B")], likes=["Y"])])
        exports = [load_moments_export(p) for p in sorted(self.raw.glob("*.json"))]
        forward = per_post_entries(exports, [AUTHOR], "own")
        backward = per_post_entries(exports[::-1], [AUTHOR], "own")
        self.assertEqual(forward, backward)
        self.assertEqual(forward[0][1]["likes"], ["Y", "X（最新一版未见）"])

    def test_version_seen_again_by_a_receipt_becomes_current(self):
        self.accumulate([post("1001", likes=["X"])])
        self.accumulate([post("1001", likes=["X", "Y"])])
        self.accumulate([post("1001", likes=["X"])])  # receipt only: the first version again
        self.assertEqual(len(list(self.raw.glob("*.json"))), 3)
        body = self.only()
        self.assertIn("## 点赞 2\nX、Y（最新一版未见）", body)

    def test_restore_after_a_newer_plain_snapshot_is_reasserted(self):
        self.accumulate([post("1001", likes=["X"])])
        daily = self.raw / f"朋友圈导出_20310203_{DIGEST}.json"
        daily.write_text(json.dumps(pulled([post("1001")], datetime(2031, 2, 4, 12, 30).isoformat())),
                         encoding="utf-8")
        self.minute = 40
        restored = self.accumulate([post("1001", likes=["X"])])
        self.assertTrue(restored.written)
        body = self.only()
        self.assertIn("## 点赞 1\nX", body)
        self.assertNotIn("未见", body.split("## 点赞")[1])

    def test_same_second_receipts_rank_by_publication_order(self):
        def at(posts, when):
            return write_accumulate(self.raw, pulled(copy.deepcopy(posts), when.isoformat()),
                                    usernames=[AUTHOR], start=START, end=END, pulled_at=when)
        first, later = datetime(2031, 2, 4, 12, 0, 0), datetime(2031, 2, 4, 12, 5, 0)
        at([post("1001", likes=["X"])], first)
        at([post("1001", likes=["X", "Y"])], later)
        again = at([post("1001", likes=["X"])], later)  # same second, published after
        self.assertTrue(again.path.name.endswith("_2.json"))
        body = self.only()
        self.assertIn("X、Y（最新一版未见）", body)

    def test_folder_name_ignores_media_fallback_so_bprime_matches_after_raw_moves(self):
        elsewhere = self.raw / "older-pull"
        clip = elsewhere / "_media" / "videos" / "cc" / ("c" * 32 + ".mp4")
        clip.parent.mkdir(parents=True); clip.write_bytes(b"CLIP")
        self.accumulate([post("1001", content="", media=[{"localPath": "_media/videos/cc/" + "c" * 32 + ".mp4"}])],
                        root=elsewhere)
        self.accumulate([post("1001", content="", media=[{"url": "https://cdn.invalid/x"}])])
        exports = [load_moments_export(p) for p in sorted(self.raw.rglob("朋友圈导出_*.json"))]
        before = per_post_entries(exports, [AUTHOR], "own")[0][0]
        clip.unlink()  # the older input has moved away
        after = per_post_entries(exports, [AUTHOR], "own")[0][0]
        self.assertEqual(before, after)

    def test_plain_batch_with_mixed_name_stamps_is_unified(self):
        source = self.raw / "plain.json"
        source.write_text(json.dumps(pulled([
            post("1001", nickname="Remark"), post("1002", "2031/02/03 11:00:00", nickname="Remark"),
            post("1003", "2031/02/03 12:00:00", nickname="Old", likes=["Old"])])), encoding="utf-8")
        bodies = self.render()
        third = next(body for name, body in bodies.items() if name.startswith("20310203-12"))
        self.assertIn("Remark", third.splitlines()[0])
        self.assertIn("## 点赞 1\nRemark", third)

    def test_plain_single_version_post_is_returned_unchanged(self):
        source = self.raw / "plain.json"
        original = post("1001", comments=[comment("Reader", "A")], likes=[{"nickname": "Z"}])
        source.write_text(json.dumps(pulled([original])), encoding="utf-8")
        entries = per_post_entries([load_moments_export(source)], [AUTHOR], "own")
        self.assertEqual(entries[0][1], original)


class RangeGuardTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="moments-accumulate-guard-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def range_file(self, folder, posts, name=None):
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / (name or f"朋友圈导出_区间_20310203-20310203_{DIGEST}.json")
        path.write_text(json.dumps(pulled(posts), ensure_ascii=False), encoding="utf-8")
        return path

    def test_publish_range_in_accumulate_store_never_overwrites_or_retires(self):
        store = self.root / "store"
        old = self.range_file(store, [post("1001", comments=[comment("Reader", "kept")])])
        sibling = self.range_file(store, [post("1001")], f"朋友圈导出_区间_20310101-20310203_{DIGEST}.json")
        before = {p.name: p.read_bytes() for p in store.iterdir()}
        write_accumulate(store, pulled([post("1001")]), usernames=[AUTHOR], start=START, end=END)
        staged = self.range_file(self.root / "stage", [post("1001")])
        with redirect_stdout(io.StringIO()):
            publication = ranges.publish_range(staged, old)
        self.assertNotEqual(publication.path, old)
        self.assertIn("_保留_", publication.path.name)
        for name, raw in before.items():
            self.assertEqual((store / name).read_bytes(), raw)
        self.assertTrue(sibling.exists())

    def test_publish_range_without_accumulate_store_keeps_current_behaviour(self):
        store = self.root / "store"
        old = self.range_file(store, [post("1001", comments=[comment("Reader", "lost")])])
        staged = self.range_file(self.root / "stage", [post("1001")])
        with redirect_stdout(io.StringIO()):
            publication = ranges.publish_range(staged, old)
        self.assertEqual(publication.path, old)
        self.assertNotIn("lost", old.read_text(encoding="utf-8"))

    def test_archive_ingest_keeps_accumulate_files_and_covered_ranges(self):
        cfg_path = self.root / "config.toml"
        cfg_path.write_text('[paths]\nraw="raw"\nprocessed="processed"\narchived="archived"\n', encoding="utf-8")
        archive_raw = self.root / "archived" / "raw"
        old = self.range_file(archive_raw, [post("1001", comments=[comment("Reader", "kept")])])
        incoming = self.root / "incoming"
        receipt = write_accumulate(incoming, pulled([post("1001")]), usernames=[AUTHOR], start=START, end=END)
        self.range_file(incoming, [post("1001")], f"朋友圈导出_区间_20310101-20310203_{DIGEST}.json")
        before = old.read_bytes()
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            code = archive_exports.main(["--raw-root", str(incoming), "--config", str(cfg_path)])
        self.assertEqual(code, 0)
        self.assertEqual(old.read_bytes(), before)
        self.assertTrue((archive_raw / receipt.path.name).is_file())
        self.assertTrue((archive_raw / f"朋友圈导出_区间_20310101-20310203_{DIGEST}.json").is_file())

    def test_archive_ingest_without_accumulate_still_retires_covered_range(self):
        cfg_path = self.root / "config.toml"
        cfg_path.write_text('[paths]\nraw="raw"\nprocessed="processed"\narchived="archived"\n', encoding="utf-8")
        archive_raw = self.root / "archived" / "raw"
        old = self.range_file(archive_raw, [post("1001")])
        incoming = self.root / "incoming"
        self.range_file(incoming, [post("1001")], f"朋友圈导出_区间_20310101-20310203_{DIGEST}.json")
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(archive_exports.main(["--raw-root", str(incoming), "--config", str(cfg_path)]), 0)
        self.assertFalse(old.exists())


def _config(root: Path, bulk: str = "") -> Path:
    path = root / "config.toml"
    path.write_text(
        '[export_backend]\nbackend = "weflow_api"\n'
        '[export_backend.weflow_api]\naccess_token = "token-placeholder"\n'
        '[daily_export]\ntarget_usernames = []\nself_moments_usernames = []\n' + bulk, encoding="utf-8")
    return path


class CliTests(unittest.TestCase):
    def test_flag_combinations_are_rejected_with_usage_error(self):
        for flags in (["--accumulate"], ["--snapshot"], ["--moments-user", AUTHOR, "--snapshot", "--accumulate"],
                      ["--self-moments", "--moments-user", AUTHOR],
                      ["--moments-user", AUTHOR, "--session", "x"], ["--moments-user", AUTHOR, "--force"],
                      ["--moments-user", " "]):
            with self.subTest(flags=flags), redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as captured:
                    driver.main(["--out", "unused-placeholder", *flags])
                self.assertEqual(captured.exception.code, 2)

    def test_print_range_defaults_to_today_but_respects_explicit_config_end(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for bulk, end in (("", date.today()), ('[bulk_export]\nend="2030-01-01"\n', date(2030, 1, 1))):
                with self.subTest(bulk=bulk):
                    cfg = _config(root, bulk); stdout = io.StringIO()
                    with patch.object(driver, "WeflowApiBackend", side_effect=AssertionError("backend")), redirect_stdout(stdout):
                        self.assertEqual(driver.main(["--moments-user", AUTHOR, "--accumulate", "--print-range",
                                                      "--out", str(root / "raw"), "--config", str(cfg)]), 0)
                    payload = json.loads(stdout.getvalue())
                    self.assertEqual((payload["start"], payload["end"]), ("2010-01-01", end.isoformat()))
            self.assertFalse((root / "raw").exists())

    def test_snapshot_flag_keeps_range_publication_and_default_passes_accumulate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); cfg = _config(root)
            for flags, expected in (([], True), (["--accumulate"], True), (["--snapshot"], False)):
                with self.subTest(flags=flags), patch.object(driver, "WeflowApiBackend") as backend, \
                        redirect_stdout(io.StringIO()):
                    backend.return_value.export_moments_range.return_value.accumulate = None
                    backend.return_value.export_moments_range.return_value.replacement_needs_review = False
                    backend.return_value.export_moments_range.return_value.year_counts = ()
                    driver.main(["--moments-user", AUTHOR, *flags, "--out", str(root / "raw"), "--config", str(cfg)])
                    kwargs = backend.return_value.export_moments_range.call_args.kwargs
                    self.assertIs(kwargs["accumulate"], expected)

    def test_real_backend_accumulates_reruns_and_reports_historical_posts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); cfg_path = _config(root); raw = root / "raw"
            revision = [0]; bodies = []

            def opener(request, timeout):
                path = urlparse(request.full_url).path
                if path == "/health":
                    return _Response({"status": "ok"})
                if path == "/api/v1/sessions":
                    return _Response({"success": True, "sessions": [], "count": 0})
                self.assertEqual(path, "/api/v1/sns/export")
                body = json.loads(request.data); bodies.append(body)
                stage = Path(body["outputDir"]); source = _export_fixture(stage)
                template = source["posts"][0]
                newest = dict(template, id="post-new", username=AUTHOR)
                posts = [newest]
                if revision[0]:
                    old_day = int(datetime(2022, 3, 4, 12).timestamp())
                    posts.append(dict(template, id="post-history", username=AUTHOR, createTime=old_day,
                                      createTimeStr=datetime.fromtimestamp(old_day).strftime("%Y/%m/%d %H:%M:%S")))
                source["posts"] = posts
                output = stage / "fixture.json"; output.write_text(json.dumps(source), encoding="utf-8")
                return _Response({"success": True, "postCount": len(posts), "filePath": str(output), "mediaCount": 0})

            backend = WeflowApiBackend(load_config(cfg_path),
                                       client_factory=lambda *a, **kw: WeflowApiClient(*a, **kw, opener=opener))
            # No mode flag: accumulate is the default for moments.
            argv = ["--moments-user", AUTHOR, "--moments-user", AUTHOR,
                    "--out", str(raw), "--config", str(cfg_path)]
            stdout = io.StringIO()
            with ExitStack() as stack:
                stack.enter_context(patch.object(driver, "WeflowApiBackend", return_value=backend))
                stack.enter_context(patch.object(driver.BulkExportPlan, "load", side_effect=AssertionError("plan")))
                stack.enter_context(redirect_stdout(stdout)); stack.enter_context(redirect_stderr(io.StringIO()))
                self.assertEqual(driver.main(argv), 0)
                self.assertEqual(driver.main(argv), 0)
                revision[0] = 1
                self.assertEqual(driver.main(argv), 0)
            files = sorted(raw.glob("*.json"))
            self.assertEqual(len(files), 2)
            self.assertTrue(all(ACCUMULATE_PATTERN.fullmatch(p.name) for p in files))
            self.assertEqual([b["usernames"] for b in bodies], [[AUTHOR]] * 3)
            self.assertEqual(bodies[0]["end"], date.today().strftime("%Y%m%d"))
            text = stdout.getvalue()
            self.assertIn("无变化，未写文件", text)
            self.assertIn("历史新增 1 条（2022-03-04 12:00）", text)
            self.assertFalse((root / ".raw.weflow-api-moments-staging").exists())


if __name__ == "__main__":
    unittest.main()
