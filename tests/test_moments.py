from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from wechat_diary_core.config import load_config as _load_config
from dataclasses import replace
from wechat_diary_core.preprocessing.moments import (
    archive_moments_for,
    discover_moments_exports,
    load_moments_export,
    render_moments_flow,
)
from wechat_diary_core.preprocessing.vision_transport import VisionResponse
from test_vision_contract import response


def load_config(path):
    """These legacy flow assertions intentionally exercise the daily fallback."""
    cfg = _load_config(path)
    return replace(cfg, preprocessing=replace(cfg.preprocessing, moments=replace(cfg.preprocessing.moments, layout="daily")))


def _moments_payload(posts: list[dict], usernames: list[str] | None = None) -> dict:
    return {
        "exportTime": "2026-05-15T00:00:00",
        "totalPosts": len(posts),
        "filters": {"usernames": usernames or ["wxid_target"], "keyword": ""},
        "posts": posts,
    }


def _write_moments_file(root: Path, name: str, posts: list[dict], usernames: list[str] | None = None) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(_moments_payload(posts, usernames=usernames), ensure_ascii=False), encoding="utf-8")
    return path


def _post(
    *,
    pid: str,
    username: str = "wxid_target",
    nickname: str = "Target",
    create_time_str: str = "2026/5/15 10:00:00",
    create_time: int = 1778839200,
    content: str = "",
    media: list[dict] | None = None,
    likes: list[str] | None = None,
    comments: list[dict] | None = None,
    location: dict | None = None,
) -> dict:
    return {
        "id": pid,
        "username": username,
        "nickname": nickname,
        "createTime": create_time,
        "createTimeStr": create_time_str,
        "contentDesc": content,
        "type": 1,
        "media": media or [],
        "likes": likes or [],
        "comments": comments or [],
        "location": location or {"latitude": 0, "longitude": 0},
    }


class MomentsTests(unittest.TestCase):
    def test_vision_description_appends_without_replacing_readable_path(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = root / "raw" / "朋友圈导出_2026-05-15"
            image = raw / "media" / "p1.jpg"
            image.parent.mkdir(parents=True)
            from PIL import Image
            Image.new("RGB", (600, 900)).save(image)
            _write_moments_file(
                raw,
                "朋友圈.json",
                [_post(pid="a", content="动态正文", media=[{"localPath": "media/p1.jpg"}])],
            )
            config_path = root / "config.toml"
            config_path.write_text(
                f'''[paths]\nraw="{(root / 'raw').as_posix()}"\nprocessed="{(root / 'processed').as_posix()}"\narchived="{(root / 'archived').as_posix()}"\n[preprocessing.image_vision]\nenabled=true''',
                encoding="utf-8",
            )
            from dataclasses import replace
            cfg = load_config(config_path)
            cfg = replace(cfg, preprocessing=replace(cfg.preprocessing, image_label=replace(cfg.preprocessing.image_label, enabled=False)))

            class Describer:
                def request(
                    self,
                    image_paths,
                    context_text: str,
                    system,
                    schema,
                    **kwargs,
                ):
                    self.context = context_text
                    return VisionResponse(response(1, gist="朋友圈视觉描述"))

            describer = Describer()
            written = archive_moments_for(["wxid_target"], config=cfg, subroot="朋友圈_自己", vision_describer=describer)
            body = written[0].read_text(encoding="utf-8")
            token = next(line for line in body.splitlines() if line.startswith("[图片："))
            self.assertEqual(token, "[图片：media/p1.jpg｜照片｜朋友圈视觉描述]")
            path_text = token.removeprefix("[图片：").split("｜", 1)[0]
            self.assertTrue((written[0].parent / path_text).is_file())
            self.assertIn("【语境·组1】本条动态正文（[发图人] 发布）：\n动态正文", describer.context)
            self.assertIn("本次共 1 张", describer.context)

    def test_load_moments_export_returns_filter_and_posts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = _write_moments_file(root, "朋友圈导出_2026-05-15.json", [_post(pid="p1", content="hi")])

            export = load_moments_export(path)

        self.assertEqual(export.filters["usernames"], ["wxid_target"])
        self.assertEqual(len(export.posts), 1)
        self.assertEqual(export.posts[0]["id"], "p1")

    def test_render_includes_images_comments_and_location_but_not_likes(self) -> None:
        post = _post(
            pid="p1",
            content="今天天气不错",
            media=[
                {"localPath": "media/p1_0.jpg"},
                {"localPath": "media/p1_1.mp4"},
            ],
            likes=["Alice", "Bob"],
            comments=[
                {"nickname": "Carol", "content": "好看", "refNickname": ""},
                {"nickname": "Target", "content": "谢谢", "refNickname": "Carol"},
                {"nickname": "Wenyao", "content": "", "refNickname": "", "emojis": [{"md5": "abc"}]},
            ],
            location={"latitude": 1, "longitude": 1, "poiName": "武汉大学"},
        )

        text = render_moments_flow([post])

        self.assertIn("2026-05-15 10:00:00", text)
        self.assertIn("Target：今天天气不错", text)
        self.assertIn("[图片：media/p1_0.jpg]", text)
        self.assertIn("[视频：media/p1_1.mp4]", text)
        self.assertNotIn("❤", text)
        self.assertNotIn("Alice、Bob", text)
        self.assertIn("💬 Carol：好看", text)
        self.assertIn("💬 Target 回复 Carol：谢谢", text)
        self.assertIn("💬 Wenyao：[表情]", text)
        self.assertIn("📍 武汉大学", text)

    def test_archive_moments_for_filters_by_username_and_writes_per_day(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = root / "raw" / "朋友圈导出_2026-05-15"
            _write_moments_file(
                raw,
                "朋友圈.json",
                [
                    _post(pid="a", username="wxid_target", create_time_str="2026/5/14 09:00:00", content="day1"),
                    _post(pid="b", username="wxid_target", create_time_str="2026/5/15 18:00:00", content="day2"),
                    _post(pid="c", username="wxid_other", create_time_str="2026/5/15 19:00:00", content="other"),
                ],
            )
            config_path = root / "config.toml"
            config_path.write_text(
                f"""
[paths]
raw = "{(root / 'raw').as_posix()}"
processed = "{(root / 'processed').as_posix()}"
""".strip(),
                encoding="utf-8",
            )
            cfg = load_config(config_path)

            written = archive_moments_for(["wxid_target"], config=cfg, subroot="_targets/moments")

            self.assertEqual({p.name for p in written}, {"2026-05-14.md", "2026-05-15.md"})
            day2 = next(p for p in written if p.name == "2026-05-15.md")
            body = day2.read_text(encoding="utf-8")
            self.assertIn("day2", body)
            self.assertNotIn("other", body)

    def test_archive_moments_for_uses_export_filters_to_separate_target_and_self_streams(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = root / "raw"
            _write_moments_file(
                raw / "朋友圈导出_target",
                "朋友圈.json",
                [_post(pid="target", username="wxid_target", nickname="Target", content="target post")],
                usernames=["Target"],
            )
            _write_moments_file(
                raw / "朋友圈导出_self",
                "朋友圈.json",
                [_post(pid="self", username="wxid_self", nickname="Self", content="self post")],
                usernames=["Self"],
            )
            config_path = root / "config.toml"
            config_path.write_text(
                f"""
[paths]
raw = "{raw.as_posix()}"
processed = "{(root / 'processed').as_posix()}"
""".strip(),
                encoding="utf-8",
            )
            cfg = load_config(config_path)

            target_written = archive_moments_for(["Target"], config=cfg, subroot="_targets/moments")
            self_written = archive_moments_for(["Self"], config=cfg, subroot="朋友圈_自己")

            target_body = target_written[0].read_text(encoding="utf-8")
            self_body = self_written[0].read_text(encoding="utf-8")
            self.assertIn("target post", target_body)
            self.assertNotIn("self post", target_body)
            self.assertIn("self post", self_body)
            self.assertNotIn("target post", self_body)
            self.assertEqual(self_written[0].parent.name, "朋友圈_自己")

    def test_archive_moments_for_copies_media_next_to_markdown_with_relative_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = root / "raw" / "朋友圈导出_2026-05-15"
            image = raw / "media" / "p1.jpg"
            image.parent.mkdir(parents=True)
            image.write_bytes(b"fake image")
            _write_moments_file(
                raw,
                "朋友圈.json",
                [
                    _post(
                        pid="a",
                        create_time_str="2026/5/15 09:00:00",
                        media=[{"localPath": "media/p1.jpg"}],
                    )
                ],
            )
            config_path = root / "config.toml"
            config_path.write_text(
                f"""
[paths]
raw = "{(root / 'raw').as_posix()}"
processed = "{(root / 'processed').as_posix()}"
""".strip(),
                encoding="utf-8",
            )
            cfg = load_config(config_path)

            written = archive_moments_for(["wxid_target"], config=cfg, subroot="朋友圈_自己")

            body = written[0].read_text(encoding="utf-8")
            # path is relative to the markdown's own directory…
            self.assertIn("[图片：media/p1.jpg]", body)
            # …and the bytes were copied next to it, so the sidecar survives
            # the raw export being merged away into the archive library.
            copied = root / "processed" / "朋友圈_自己" / "media" / "p1.jpg"
            self.assertTrue(copied.exists())
            self.assertEqual(copied.read_bytes(), b"fake image")

    def test_discover_moments_exports_skips_non_moments_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            moments = _write_moments_file(root, "ok.json", [_post(pid="a")])
            (root / "notmoments.json").write_text(json.dumps({"random": "object"}), encoding="utf-8")
            (root / "chat.json").write_text(
                json.dumps({"session": {"type": "私聊"}, "messages": []}, ensure_ascii=False),
                encoding="utf-8",
            )

            discovered = discover_moments_exports(root)

        self.assertEqual(discovered, [moments])


if __name__ == "__main__":
    unittest.main()
