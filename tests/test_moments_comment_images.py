"""Images attached to Moments comments: recovery, pairing, keeping and rendering.

Synthetic data only. The fake script speaks the public report protocol and
knows nothing about how a real one obtains images.
"""
from __future__ import annotations

import copy
import hashlib
import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from datetime import date
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlparse

from PIL import Image

from scripts import backfill_moments_comment_images as offline, export_bulk_raw as driver
from wechat_diary_core import moments_comment_images as images, moments_ranges as ranges, raw_archive
from wechat_diary_core.backends.weflow_api import mapper
from wechat_diary_core.backends.weflow_api.backend import WeflowApiBackend
from wechat_diary_core.backends.weflow_api.client import WeflowApiClient
from wechat_diary_core.config import load_config
from wechat_diary_core.moments_accumulate import version_fingerprint
from wechat_diary_core.preprocessing.moments import archive_moments_for
from wechat_diary_core.raw_schema import RawSchemaError, validate_moments_json
from test_moments_accumulate import AUTHOR, comment, post, pulled
from test_self_moments_bulk import _Response, _config, _export_fixture


START, END = date(2010, 1, 1), date(2031, 12, 31)
DAY = date(2031, 2, 3)

FAKE_SCRIPT = '''
import json, pathlib, shutil, sys, time
args = dict(zip(sys.argv[1::2], sys.argv[2::2]))
here = pathlib.Path(__file__).parent
plan = json.loads((here / "plan.json").read_text(encoding="utf-8"))
request = json.loads(pathlib.Path(args["--request"]).read_text(encoding="utf-8"))
out = pathlib.Path(args["--out-dir"])
(here / "calls.txt").open("a").write(json.dumps(request["posts"]) + "\\n")
for name in plan.get("files", []):
    shutil.copy2(here / name, out / name)
time.sleep(plan.get("sleep", 0))
if plan.get("raw_report") is not None:
    report = plan["raw_report"]
else:
    known = {(p["username"], p["id"]): p for p in plan["posts"]}
    report = {"schema_version": 1, "status": "completed", "posts": [
        known.get((p["username"], p["id"]), {**p, "found": True, "comments": []}) for p in request["posts"]]}
pathlib.Path(args["--report-json"]).write_text(json.dumps(report), encoding="utf-8")
sys.exit(plan.get("exit", 0))
'''


def reported(nickname, content, files=(), *, by_author=False, to="", download_failed=0, decrypt_failed=0):
    return {"nickname": nickname, "refNickname": to, "by_author": by_author, "content": content,
            "images": [{"file": name} for name in files],
            "download_failed": download_failed, "decrypt_failed": decrypt_failed}


def answer(pid, *comments, found=True):
    return {"username": AUTHOR, "id": pid, "found": found, "comments": list(comments)}


class Case(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="comment-images-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.raw = self.root / "raw"
        self.tool = self.root / "tool"
        self.tool.mkdir()
        self.script = self.tool / "recover.py"
        self.script.write_text(FAKE_SCRIPT, encoding="utf-8")
        for number, name in enumerate(("a.png", "b.png")):
            Image.new("RGB", (4 + number, 3), (number * 90, 10, 10)).save(self.tool / name)
        (self.tool / "broken.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"not an image")
        self.pull_number = 0

    def answer(self, *posts, **plan):
        files = {image["file"] for p in posts for c in p["comments"] for image in c["images"]}
        plan.setdefault("files", sorted(name for name in files if not Path(name).is_absolute()))
        (self.tool / "plan.json").write_text(json.dumps({"posts": list(posts), **plan}), encoding="utf-8")

    def export(self, *posts, script=True, **kwargs):
        """One pull through the real writer."""
        self.pull_number += 1
        stage = self.root / f"stage-{self.pull_number}"
        stage.mkdir()
        if not {"export_date", "start"} & set(kwargs):
            kwargs.update(start=START, end=END, accumulate=True)
        # Exported before "now", which is when receipts say they were pulled.
        source = pulled(copy.deepcopy(list(posts)), f"2021-02-04 12:{self.pull_number:02d}:00")
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            result = mapper.write_moments_export(
                self.raw, source, usernames=[AUTHOR], staging_dir=stage,
                comment_images_script=self.script if script else None, **kwargs)
        self.assertEqual(list(stage.glob("comment-images-*")), [], "nothing the script wrote is left")
        return result, out.getvalue()

    def fill(self, *posts, **kwargs):
        data = pulled(copy.deepcopy(list(posts)))
        work = self.root / "work"
        work.mkdir(exist_ok=True)
        options = {"script": self.script, "config_path": None, "work_dir": work,
                   "media_store": self.raw / "_media", **kwargs}
        result = images.fill_comment_images(data, **options)
        self.assertEqual(list(work.iterdir()), [], "the caller removes everything the script wrote")
        return data["posts"][0]["comments"], result

    def names(self, comments):
        return [[Path(i["localPath"]).name for i in c.get("images", [])] for c in comments]

    def stored(self, name):
        return hashlib.md5((self.tool / name).read_bytes()).hexdigest() + ".png"


class PairingTests(Case):
    def test_image_never_moves_to_the_same_words_of_another_person(self):
        # The database still has A's comment, the export no longer does.
        self.answer(answer("1", reported("A", "nice", ["a.png"]), reported("B", "nice")))
        comments, result = self.fill(post("1", comments=[comment("B", "nice")]))
        self.assertNotIn("images", comments[0])
        self.assertEqual((result.attached, result.gaps["ambiguous"], result.degraded), (0, 1, True))

    def test_equal_words_pair_by_name_then_by_order(self):
        self.answer(answer("1", reported("A", "nice"), reported("B", "nice", ["a.png"]), reported("B", "nice", ["b.png"])))
        comments, result = self.fill(post("1", comments=[comment("A", "nice"), comment("B", "nice"), comment("B", "nice")]))
        self.assertEqual(self.names(comments), [[], [self.stored("a.png")], [self.stored("b.png")]])
        self.assertFalse(result.degraded)

    def test_one_of_a_persons_equal_comments_missing_is_ambiguous(self):
        self.answer(answer("1", reported("B", "nice", ["a.png"]), reported("B", "nice")))
        comments, result = self.fill(post("1", comments=[comment("B", "nice")]))
        self.assertEqual(self.names(comments), [[]])
        self.assertEqual(result.gaps["ambiguous"], 1)

    def test_another_name_needs_proof_that_it_is_the_author(self):
        old_name = post("1", nickname="Before", comments=[comment("Before", "nice")])
        self.answer(answer("1", reported("After", "nice", ["a.png"], by_author=True)))
        comments, result = self.fill(old_name)
        self.assertEqual(self.names(comments), [[self.stored("a.png")]])
        self.assertEqual({"width": 4, "height": 3}, {k: comments[0]["images"][0][k] for k in ("width", "height")})
        self.assertFalse(result.degraded)
        # The only comment left on either side, yet nothing says it is the same one.
        self.answer(answer("1", reported("Somebody", "nice", ["a.png"])))
        comments, result = self.fill(old_name)
        self.assertEqual((self.names(comments), result.gaps["ambiguous"]), ([[]], 1))

    def test_same_words_to_somebody_else_are_another_comment(self):
        self.answer(answer("1", reported("A", "nice", ["a.png"], to="C")))
        comments, result = self.fill(post("1", comments=[comment("A", "nice", refNickname="B")]))
        self.assertEqual((self.names(comments), result.gaps["ambiguous"]), ([[]], 1))
        self.answer(answer("1", reported("A", "nice", to="B"), reported("A", "nice", ["a.png"], to="C")))
        comments, result = self.fill(post("1", comments=[comment("A", "nice", refNickname="C")]))
        self.assertEqual(self.names(comments), [[self.stored("a.png")]], "whom it answers tells them apart")

    def test_unknown_comment_is_counted_and_not_added(self):
        self.answer(answer("1", reported("A", "elsewhere", ["a.png"])))
        comments, result = self.fill(post("1", comments=[comment("A", "nice")]))
        self.assertEqual(len(comments), 1)
        self.assertEqual(result.gaps["unmatched"], 1)


class FaultTests(Case):
    def test_without_script_nothing_changes(self):
        original = post("1", comments=[comment("A", "nice")])
        comments, result = self.fill(original, script=None)
        self.assertEqual(comments, original["comments"])
        self.assertIsNone(images.format_summary(result))
        self.assertFalse(result.degraded)

    def test_every_kind_of_partial_gap_is_reported_with_its_post(self):
        base = post("1", comments=[comment("A", "nice")])
        cases = {
            "posts_not_found": answer("1", found=False),
            "download_failed": answer("1", reported("A", "nice", download_failed=1)),
            "decrypt_failed": answer("1", reported("A", "nice", decrypt_failed=1)),
            "invalid": answer("1", reported("A", "nice", ["broken.png"])),
        }
        for gap, report in cases.items():
            with self.subTest(gap=gap):
                self.answer(report)
                comments, result = self.fill(base)
                self.assertNotIn("images", comments[0])
                self.assertEqual({k: v for k, v in result.gaps.items() if v}, {gap: 1})
                self.assertTrue(result.degraded)
                text = images.format_summary(result)
                self.assertTrue(text.startswith("[WARN]"))
                self.assertIn(images.GAP_LABELS[gap] + " 1", text)
                self.assertIn(base["createTimeStr"], text)

    def test_file_outside_the_output_folder_is_refused(self):
        self.answer(answer("1", reported("A", "nice", [str(self.tool / "a.png")])))
        comments, result = self.fill(post("1", comments=[comment("A", "nice")]))
        self.assertNotIn("images", comments[0])
        self.assertEqual(result.gaps["invalid"], 1)

    def test_failed_runs_leave_the_comments_and_name_the_reason(self):
        base = post("1", comments=[comment("A", "nice")])
        good = answer("1", reported("A", "nice", ["a.png"]))
        cases = [
            ("failed", {"exit": 2, "raw_report": {"reason": "no key"}}, {}, "no key"),
            ("failed", {"raw_report": {"schema_version": 9, "status": "completed", "posts": []}}, {}, "版本"),
            ("failed", {"raw_report": {"schema_version": 1, "status": "completed", "posts": []}}, {}, "不一致"),
            ("timed_out", {"sleep": 30}, {"timeout": 0.5}, "超过"),
            ("unavailable", {}, {"script": self.root / "missing.py"}, "missing.py"),
        ]
        for status, plan, options, reason in cases:
            with self.subTest(status=status, reason=reason):
                self.answer(good, **plan)
                comments, result = self.fill(base, **options)
                self.assertEqual(comments, base["comments"])
                self.assertEqual(result.status, status)
                self.assertIn(reason, images.format_summary(result))
                self.assertTrue(result.degraded)

    def test_schema_checks_images_only_when_present(self):
        valid = {"localPath": "_media/images/aa/" + "a" * 32 + ".jpg", "width": 1, "height": 1}
        for value, ok in (([valid], True), ([], True), ({}, False), (["x"], False), ([{}], False),
                          ([{"localPath": "a.jpg"}], False),
                          ([{**valid, "localPath": valid["localPath"].replace("images", "videos")}], False),
                          ([{**valid, "width": "1"}], False)):
            with self.subTest(value=value):
                data = pulled([post("1", comments=[comment("A", "nice", images=value)])])
                if ok:
                    validate_moments_json(data)
                else:
                    with self.assertRaises(RawSchemaError):
                        validate_moments_json(data)


class KeepingTests(Case):
    """An image that was recovered once keeps its comment afterwards."""

    def setUp(self):
        super().setUp()
        self.base = post("1", comments=[comment("A", "nice"), comment("B", "other")])
        self.good = answer("1", reported("A", "nice", ["a.png"]), reported("B", "other"))

    def load(self, path):
        data = json.loads(path.read_text(encoding="utf-8"))
        validate_moments_json(data)
        return data

    def test_accumulate_does_not_grow_a_worse_version_when_recovery_fails(self):
        self.answer(self.good)
        first, _ = self.export(self.base)
        self.assertEqual(self.names(self.load(first.path)["posts"][0]["comments"]), [[self.stored("a.png")], []])
        self.answer(self.good, exit=2)
        failed, _ = self.export(self.base)
        self.assertTrue(failed.comment_images.degraded)
        self.assertEqual(failed.comment_images.inherited, 1)
        skipped, _ = self.export(self.base, script=False)
        self.assertIsNone(failed.path)
        self.assertIsNone(skipped.path)
        self.assertEqual(len(list(self.raw.glob("*.json"))), 1)

    def test_images_arriving_later_make_one_new_version(self):
        self.export(self.base, script=False)
        self.answer(self.good)
        later, _ = self.export(self.base)
        self.assertEqual(len(self.load(later.path)["posts"]), 1)
        again, _ = self.export(self.base)
        self.assertIsNone(again.path)

    def test_kept_image_does_not_move_to_a_new_reply_with_the_same_words(self):
        self.answer(answer("1", reported("A", "nice", ["a.png"], to="B")))
        self.export(post("1", comments=[comment("A", "nice", refNickname="B")]))
        self.answer(answer("1", reported("A", "nice", to="C")))
        later, _ = self.export(post("1", comments=[comment("A", "nice", refNickname="C")]))
        self.assertEqual(self.names(self.load(later.path)["posts"][0]["comments"]), [[]])

    def test_a_new_complete_answer_replaces_a_different_kept_image(self):
        self.answer(self.good)
        self.export(self.base)
        self.answer(answer("1", reported("A", "nice", ["b.png"]), reported("B", "other")))
        later, _ = self.export(self.base)
        self.assertEqual(self.names(self.load(later.path)["posts"][0]["comments"])[0], [self.stored("b.png")])
        self.assertEqual(later.comment_images.replaced, 1)
        self.assertIn("1 条评论的图与以前不同", images.format_summary(later.comment_images))

    def test_a_known_gap_is_reported_again_on_the_next_pull(self):
        only = post("1", comments=[comment("A", "nice")])
        self.answer(answer("1", reported("A", "nice", ["a.png"], download_failed=1)))
        for _ in range(2):
            result, _ = self.export(only)
            self.assertEqual(result.comment_images.gaps["download_failed"], 1)
            self.assertEqual(result.comment_images.present, 1)

    def test_same_day_rerun_keeps_the_image_from_raw_and_from_the_archive(self):
        self.answer(self.good)
        first, _ = self.export(self.base, export_date=DAY)
        self.answer(self.good, exit=2)
        rerun, _ = self.export(self.base, export_date=DAY)
        self.assertEqual(rerun.path, first.path)
        self.assertEqual(self.names(self.load(rerun.path)["posts"][0]["comments"])[0], [self.stored("a.png")])
        archive = self.root / "archived" / "raw"
        archive.parent.mkdir()
        self.raw.rename(archive)
        moved, _ = self.export(self.base, export_date=DAY, earlier_roots=(archive,))
        entry = self.load(moved.path)["posts"][0]["comments"][0]["images"][0]
        self.assertTrue((self.raw / entry["localPath"]).is_file(), "the file comes along")

    def test_same_day_rerun_without_the_comment_leaves_the_older_file(self):
        self.answer(self.good)
        first, _ = self.export(self.base, export_date=DAY)
        before = first.path.read_bytes()
        rerun, text = self.export(post("1", comments=[comment("B", "other")]), export_date=DAY)
        self.assertEqual(first.path.read_bytes(), before)
        self.assertRegex(rerun.path.name, r"_保留_[0-9a-f]{32}\.json$")
        self.assertTrue(rerun.replacement_needs_review)
        self.assertIn("保留旧单日文件", text)
        # Without images at stake a rerun replaces the day as before.
        plain, _ = self.export(post("2", "2031/02/05 10:00:00", comments=[comment("A", "x")]), script=False,
                               export_date=date(2031, 2, 5))
        after, _ = self.export(post("2", "2031/02/05 10:00:00"), script=False, export_date=date(2031, 2, 5))
        self.assertEqual(after.path, plain.path)

    def test_range_is_covered_only_when_each_comment_still_has_its_image(self):
        both = answer("1", reported("A", "nice", ["a.png"]), reported("B", "nice", ["a.png"]))
        base = post("1", comments=[comment("A", "nice"), comment("B", "nice")])
        self.answer(both)
        old, _ = self.export(base, start=START, end=END)
        data = self.load(old.path)
        newer = self.root / "newer" / old.path.name
        newer.parent.mkdir()
        del data["posts"][0]["comments"][1]["images"]
        newer.write_text(json.dumps(data), encoding="utf-8")
        compared = ranges.compare_coverage(old.path, newer, new_media_root=self.raw)
        self.assertFalse(compared.covered, "the same file on another comment is no substitute")
        self.assertIn("第 2 条评论的配图", compared.reasons[0])
        data["posts"][0]["comments"][1]["images"] = data["posts"][0]["comments"][0]["images"]
        data["posts"][0]["comments"][1]["nickname"] = "B renamed"
        newer.write_text(json.dumps(data), encoding="utf-8")
        self.assertTrue(ranges.compare_coverage(old.path, newer, new_media_root=self.raw).covered)

    def test_the_same_image_under_two_renamed_comments_proves_nothing(self):
        shared = [{"localPath": "_media/images/aa/" + "a" * 32 + ".png"}]
        old = post("1", comments=[comment("A", "nice", images=shared), comment("B", "nice", images=shared)])
        new = post("1", comments=[comment("C", "nice", images=shared), comment("D", "nice", images=shared)])
        found = lambda name, names: None if name in names else "gone"
        self.assertEqual(len(ranges._comment_image_gaps(old, new, found)), 2)
        for item in (old, new):
            del item["comments"][1]
        self.assertEqual(ranges._comment_image_gaps(old, new, found), [], "one on each side is a rename")

    def test_archiving_holds_a_daily_json_back_when_its_image_cannot_land(self):
        self.answer(self.good)
        first, _ = self.export(self.base, export_date=DAY)
        reference = self.load(first.path)["posts"][0]["comments"][0]["images"][0]["localPath"]
        for blocked in (False, True):
            with self.subTest(blocked=blocked):
                archive = self.root / f"archive-{blocked}" / "raw"
                archive.mkdir(parents=True)
                if blocked:
                    (archive / reference).mkdir(parents=True)
                plan = raw_archive.plan_raw_ingest(archive, [self.raw], policy="daily")
                action = next(a for a in plan.actions if a.source == first.path)
                self.assertEqual(action.status == "ready", not blocked)


class RenderTests(Case):
    def render(self, *folders, layout="per_post"):
        config = self.root / "config.toml"
        config.write_text(f'[preprocessing.moments]\nlayout = "{layout}"\n', encoding="utf-8")
        cfg = load_config(config)
        cfg = replace(cfg, paths=replace(cfg.paths, processed=self.root / "processed", archived=self.root / "archived"))
        source = self.root / "all"
        source.mkdir(exist_ok=True)
        for folder in folders:
            for path in folder.glob("*.json"):
                (source / path.name).write_bytes(path.read_bytes())
        for folder in folders:
            if (folder / "_media").is_dir():
                for path in (folder / "_media").rglob("*.png"):
                    target = source / path.relative_to(folder)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(path.read_bytes())
        written = archive_moments_for(raw_path=source, config=cfg)
        self.assertEqual(len(written), 1)
        return written[0], written[0].read_text(encoding="utf-8")

    def snapshot(self, name, minute, *comments):
        self.raw.mkdir(exist_ok=True)
        (self.raw / name).write_text(json.dumps(pulled([post("1", comments=list(comments))],
                                                       f"2031-02-04 12:{minute:02d}:00")), encoding="utf-8")

    def image(self, name):
        stored = images.store_media_file(self.tool / name, self.raw / "_media", "images")
        return [{"localPath": images.root_media_reference(stored.relative_path)}]

    def test_newer_version_without_the_image_still_shows_it_once(self):
        self.snapshot("朋友圈导出_累积_1.json", 1, comment("A", "nice", images=self.image("a.png")), comment("B", "other"))
        self.snapshot("朋友圈导出_累积_2.json", 2, comment("A", "nice"), comment("B", "other"))
        path, text = self.render(self.raw)
        self.assertIn("- A：nice\n  ![评论配图 1](c01_1.png)\n- B：other", text)
        self.assertEqual(text.count("nice"), 1)
        self.assertEqual((path.parent / "c01_1.png").read_bytes(), (self.tool / "a.png").read_bytes())

    def test_uncertain_image_keeps_its_own_line(self):
        self.snapshot("朋友圈导出_累积_1.json", 1, comment("A", "nice", images=self.image("a.png")), comment("B", "nice"))
        self.snapshot("朋友圈导出_累积_2.json", 2, comment("B", "nice"))
        _, text = self.render(self.raw)
        self.assertIn("- A：nice（最新一版未见）\n  ![评论配图 1](c01_1.png)\n- B：nice\n", text)

    def test_renamed_friend_with_the_same_image_is_one_comment(self):
        self.snapshot("朋友圈导出_累积_1.json", 1, comment("Old", "nice", images=self.image("a.png")))
        self.snapshot("朋友圈导出_累积_2.json", 2, comment("New", "nice", images=self.image("a.png")))
        _, text = self.render(self.raw)
        self.assertIn("## 评论 1\n- New：nice\n  ![评论配图 1](c01_1.png)", text)

    def test_rename_then_failed_recovery_still_shows_one_comment(self):
        self.snapshot("朋友圈导出_累积_1.json", 1, comment("Old", "nice", images=self.image("a.png")))
        self.snapshot("朋友圈导出_累积_2.json", 2, comment("New", "nice", images=self.image("a.png")))
        self.snapshot("朋友圈导出_累积_3.json", 3, comment("New", "nice"))
        _, text = self.render(self.raw)
        self.assertIn("## 评论 1\n- New：nice\n  ![评论配图 1](c01_1.png)\n\n", text)

    def test_image_stays_with_the_reply_it_belongs_to(self):
        self.snapshot("朋友圈导出_累积_1.json", 1, comment("A", "nice", refNickname="B", images=self.image("a.png")))
        self.snapshot("朋友圈导出_累积_2.json", 2, comment("A", "nice", refNickname="C"))
        _, text = self.render(self.raw)
        self.assertIn("- A 回复 B：nice（最新一版未见）\n  ![评论配图 1](c01_1.png)\n- A 回复 C：nice\n\n", text)

    def test_missing_file_is_marked_and_single_version_works(self):
        entry = self.image("a.png")
        self.snapshot("朋友圈导出_累积_1.json", 1, comment("A", "nice", images=entry))
        (self.raw / entry[0]["localPath"]).unlink()
        _, text = self.render(self.raw)
        self.assertIn("  [评论配图 1 缺失]", text)

    def test_daily_layout_copies_images_even_without_post_media(self):
        self.snapshot("朋友圈导出_累积_1.json", 1, comment("A", "nice", images=self.image("a.png")))
        path, text = self.render(self.raw, layout="daily")
        self.assertIn(f"💬 A：nice\n[评论配图：media/{self.stored('a.png')}]", text)
        self.assertTrue((path.parent / "media" / self.stored("a.png")).is_file())

    def test_image_names_count_toward_the_path_limit(self):
        self.snapshot("朋友圈导出_累积_1.json", 1, comment("A", "nice", images=self.image("a.png")))
        path, _ = self.render(self.raw)
        # Longest allowed folder for index.md (8) but not for c01_1.png (9).
        original = len
        folder = str(path.parent)
        def fake(value):
            if isinstance(value, bytes) and value.decode("utf-16-le", "ignore").startswith(folder):
                return original(value) + 2 * (259 - original(folder) - 1 - original("index.md"))
            return original(value)
        with patch("wechat_diary_core.preprocessing.moments.len", fake, create=True):
            with self.assertRaisesRegex(ValueError, "MAX_PATH"):
                self.render(self.raw)


class OfflineTests(Case):
    def setUp(self):
        super().setUp()
        self.base = post("1", comments=[comment("A", "nice")])
        self.plain = post("2", "2031/02/03 11:00:00", comments=[comment("A", "x")])
        self.export(self.base, script=False, start=START, end=END)
        self.export(self.base, self.plain, script=False)
        self.report = self.root / "report.json"
        self.report.write_text(json.dumps({"schema_version": 1, "status": "completed", "posts": [
            answer("1", reported("A", "nice", ["a.png"]))]}), encoding="utf-8")
        self.backup = self.root / "backup"

    def run_tool(self, *extra):
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            code = offline.main(["--raw-root", str(self.raw), *extra])
        return code, out.getvalue()

    def files(self):
        return {p.name: p.read_bytes() for p in self.raw.glob("*.json")}

    def test_kept_files_are_attached_to_every_export_and_receipts_follow(self):
        before = self.files()
        given = ("--report", str(self.report), "--images-dir", str(self.tool))
        code, text = self.run_tool(*given)
        self.assertEqual((code, self.files()), (0, before))
        self.assertFalse((self.raw / "_media").exists(), "a preview writes nothing at all")
        self.assertIn("会改写 2 份", text)
        code, _ = self.run_tool(*given, "--apply", "--backup-dir", str(self.backup))
        self.assertEqual(code, 0)
        self.assertEqual({p.name: p.read_bytes() for p in self.backup.iterdir()}, before)
        for path in self.raw.glob("*.json"):
            data = json.loads(path.read_text(encoding="utf-8"))
            target = next(p for p in data["posts"] if p["id"] == "1")
            self.assertEqual(self.names(target["comments"]), [[self.stored("a.png")]])
            if "accumulate" in data:
                self.assertEqual({tuple(row) for row in data["accumulate"]["seen"]},
                                 {(AUTHOR, p["id"], version_fingerprint(p)) for p in data["posts"]})
        self.assertFalse((self.tool / "calls.txt").exists(), "kept files need no script")
        after = self.files()
        self.assertEqual(self.run_tool(*given, "--apply", "--backup-dir", str(self.root / "again"))[0], 0)
        self.assertEqual(self.files(), after)
        # The next regular pull recovers the same image and finds nothing new.
        self.answer(answer("1", reported("A", "nice", ["a.png"])), answer("2", reported("A", "x")))
        result, _ = self.export(self.base, self.plain)
        self.assertIsNone(result.path)

    def test_a_cut_off_write_is_finished_by_the_next_run(self):
        # Three pulls saw versions 1, 2, 1; the last receipt stores no post.
        changed = copy.deepcopy(self.base)
        changed["likes"] = [{"nickname": "X"}]
        self.export(changed, self.plain, script=False)
        third, _ = self.export(self.base, self.plain, script=False)
        self.assertEqual(json.loads(third.path.read_text(encoding="utf-8"))["posts"], [])
        given = ("--report", str(self.report), "--images-dir", str(self.tool), "--apply")
        real, count = offline.os.replace, []
        def cut(source, target):
            if Path(source).suffix == ".json":
                count.append(1)
                if len(count) > 2:
                    raise KeyboardInterrupt
            real(source, target)
        with patch.object(offline.os, "replace", cut), self.assertRaises(KeyboardInterrupt):
            self.run_tool(*given, "--backup-dir", str(self.backup))
        code, text = self.run_tool(*given[:-1])
        self.assertEqual(code, 1)
        self.assertIn("中途断了", text)
        code, text = self.run_tool(*given, "--backup-dir", str(self.root / "second"))
        self.assertEqual(code, 0)
        self.assertIn("接着换完剩下的 2 份", text)
        stored, seen = set(), set()
        for path in self.raw.glob("*.json"):
            data = json.loads(path.read_text(encoding="utf-8"))
            if "accumulate" in data:
                stored |= {(AUTHOR, p["id"], version_fingerprint(p)) for p in data["posts"]}
                seen |= {tuple(row) for row in data["accumulate"]["seen"]}
        self.assertEqual(seen, stored, "every receipt points at a version that exists")
        self.assertEqual([p.name for p in self.raw.iterdir() if p.name.startswith(".")], [])

    def test_script_runs_once_for_all_exports_and_gaps_exit_1(self):
        self.answer(answer("1", reported("A", "nice", ["a.png"])), answer("2", reported("A", "x", download_failed=1)))
        code, text = self.run_tool("--script", str(self.script), "--apply", "--backup-dir", str(self.backup))
        self.assertEqual(code, 1)
        self.assertIn("下载失败 1", text)
        self.assertEqual(len((self.tool / "calls.txt").read_text().splitlines()), 1)

    def test_unsafe_arguments_and_conflicting_backup_write_nothing(self):
        before = self.files()
        given = ("--report", str(self.report), "--images-dir", str(self.tool))
        for extra in (("--apply",), ("--apply", "--backup-dir", str(self.raw / "backup")), ("--report", str(self.report))):
            with self.subTest(extra=extra), self.assertRaises(SystemExit) as stopped:
                self.run_tool(*(given if "--apply" in extra else ()), *extra)
            self.assertEqual(stopped.exception.code, 2)
        self.backup.mkdir()
        (self.backup / sorted(before)[0]).write_text("something else", encoding="utf-8")
        self.assertEqual(self.run_tool(*given, "--apply", "--backup-dir", str(self.backup))[0], 1)
        self.assertEqual(self.files(), before)


class EntryPointTests(Case):
    def test_real_bulk_entry_recovers_by_default_warns_on_gaps_and_can_skip(self):
        config = _config(self.root)
        with config.open("a", encoding="utf-8") as stream:
            stream.write('[moments_comment_images]\nscript = "tool/recover.py"\n')
        words = []

        def opener(request, timeout):
            path = urlparse(request.full_url).path
            if path == "/health":
                return _Response({"status": "ok"})
            if path == "/api/v1/sessions":
                return _Response({"success": True, "sessions": [], "count": 0})
            stage = Path(json.loads(request.data)["outputDir"])
            source = _export_fixture(stage)
            item = dict(source["posts"][0], id="1", username=AUTHOR, media=[], comments=[comment("A", text) for text in words])
            source["posts"] = [item]
            output = stage / "fixture.json"
            output.write_text(json.dumps(source), encoding="utf-8")
            return _Response({"success": True, "postCount": 1, "filePath": str(output), "mediaCount": 0})

        def run(*flags):
            backend = WeflowApiBackend(load_config(config) if not flags else replace(
                load_config(config), moments_comment_images=type(load_config(config).moments_comment_images)()),
                client_factory=lambda *a, **kw: WeflowApiClient(*a, **kw, opener=opener))
            out, err = io.StringIO(), io.StringIO()
            with patch.object(driver, "WeflowApiBackend", side_effect=lambda cfg: (
                    self.assertEqual(cfg.moments_comment_images.script is None, bool(flags)), backend)[1]):
                with redirect_stdout(out), redirect_stderr(err):
                    code = driver.main(["--moments-user", AUTHOR, "--out", str(self.raw), "--config", str(config), *flags])
            return code, out.getvalue(), err.getvalue(), backend

        words[:] = ["nice"]
        self.answer(answer("1", reported("A", "nice", ["a.png"])))
        code, out, _, backend = run()
        self.assertEqual((code, backend.partial_failures), (0, []))
        self.assertIn("朋友圈评论配图：共 1 张，本次新补 1 张。", out)
        words[:] = ["nice", "more"]
        self.answer(answer("1", reported("A", "nice", ["a.png"]), reported("A", "more", download_failed=1)))
        code, _, err, backend = run()
        self.assertEqual(code, 0)
        self.assertIn("共 1 张，本次新补 0 张；还缺：下载失败 1（动态：", err)
        self.assertTrue(backend.partial_failures[0].startswith("export_moments_comment_images:朋友圈导出_累积_"))
        calls = (self.tool / "calls.txt").read_text().splitlines()
        code, out, err, _ = run("--skip-comment-images")
        self.assertEqual(code, 0)
        self.assertIn("无变化", out)
        self.assertNotIn("评论配图", out + err)
        self.assertEqual((self.tool / "calls.txt").read_text().splitlines(), calls)


if __name__ == "__main__":
    unittest.main()
