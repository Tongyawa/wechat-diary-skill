from __future__ import annotations

import copy
import hashlib
import json
import os
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch

from wechat_diary_core.backends.weflow_api.mapper import (
    ImageMediaStats,
    map_moments_json,
    map_session_json,
    moments_filename,
    session_directory_name,
    write_moments_export,
    write_session_export,
)
from wechat_diary_core.raw_schema import validate_moments_json, validate_session_json


FIXTURES = Path(__file__).parent / "fixtures" / "weflow_api"


def _fixture(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class WeflowApiMapperTests(unittest.TestCase):
    def test_group_member_name_policy_preserves_facts_and_ignores_roster_display_name(self) -> None:
        snapshot_bytes = (
            b'[{"wxid":"wxid_member_placeholder","displayName":"ignored-roster-display",'
            b'"nickname":"wechat-nickname","remark":"","alias":"alias-placeholder",'
            b'"groupNickname":"group-nickname","avatarUrl":"",'
            b'"isOwner":false,"isFriend":true,"messageCount":0}]'
        )
        self.assertFalse(snapshot_bytes.endswith(b"\n"))
        snapshot = json.loads(snapshot_bytes)
        self.assertEqual(
            set(snapshot[0]),
            {
                "wxid",
                "displayName",
                "nickname",
                "remark",
                "alias",
                "groupNickname",
                "avatarUrl",
                "isOwner",
                "isFriend",
                "messageCount",
            },
        )

        session = {"username": "room-placeholder@chatroom", "displayName": "Group Placeholder"}
        contacts = [
            {"username": session["username"], "displayName": "Group Placeholder"},
            {
                "username": "wxid_member_placeholder",
                "displayName": "contact-fallback",
                "nickname": "contact-nickname",
                "remark": "",
            },
        ]
        template = copy.deepcopy(_fixture("messages.json")["messages"][0])
        template.update(
            {
                "isSend": 0,
                "senderUsername": "wxid_member_placeholder",
                "quote": {
                    "sender": "wxid_member_placeholder",
                    "accountName": "",
                    "content": "quoted-placeholder",
                },
            }
        )
        cases = (
            ("remark", "remark-name", "group-name", "wechat-name", "remark-name"),
            ("group nickname", "", "group-name", "wechat-name", "group-name"),
            ("wechat nickname", "", "", "wechat-name", "wechat-name"),
        )
        for label, remark, group_nickname, nickname, expected in cases:
            with self.subTest(label=label):
                member = {
                    **snapshot[0],
                    "displayName": "must-not-drive-derived-name",
                    "remark": remark,
                    "groupNickname": group_nickname,
                    "nickname": nickname,
                }
                data = map_session_json(
                    session,
                    [template],
                    contacts=contacts,
                    group_members=[member],
                )
                mapped = data["messages"][0]
                self.assertEqual(mapped["senderDisplayName"], expected)
                self.assertEqual(mapped["quotedSenderDisplayName"], expected)
                self.assertEqual(mapped["senderRemark"], remark)
                self.assertEqual(mapped["senderGroupNickname"], group_nickname)
                self.assertEqual(mapped["senderNickname"], nickname)
                self.assertNotIn("alias", mapped)

    def test_private_sender_display_name_behavior_is_unchanged(self) -> None:
        session = {"username": "wxid_peer_placeholder", "displayName": "session-snapshot"}
        contacts = [
            {
                "username": session["username"],
                "displayName": "private-display-name",
                "remark": "private-remark",
                "nickname": "private-nickname",
            }
        ]
        message = copy.deepcopy(_fixture("messages.json")["messages"][0])
        message.update({"isSend": 0, "senderUsername": session["username"]})

        mapped = map_session_json(session, [message], contacts=contacts)["messages"][0]

        self.assertEqual(mapped["senderDisplayName"], "private-display-name")
        self.assertEqual(mapped["senderRemark"], "private-remark")
        self.assertEqual(mapped["senderNickname"], "private-nickname")
        self.assertNotIn("senderGroupNickname", mapped)

    def test_directory_name_uses_contact_roster_fallback_chain(self) -> None:
        export_day = date(2026, 8, 25)
        session = {"username": "wxid_directory_placeholder", "displayName": "会话快照"}
        cases = (
            (
                "remark",
                [{"username": session["username"], "remark": "实时备注"}],
                "私聊_实时备注_20260825",
            ),
            (
                "nickname",
                [{"username": session["username"], "remark": "", "nickname": "实时昵称"}],
                "私聊_实时昵称_20260825",
            ),
            (
                "wxid",
                [{"username": session["username"], "remark": "", "nickname": ""}],
                "私聊_wxid_directory_placeholder_20260825",
            ),
            ("missing contact", [], "私聊_会话快照_20260825"),
        )
        for label, contacts, expected in cases:
            with self.subTest(label=label):
                self.assertEqual(
                    session_directory_name(session, export_day, export_day, contacts=contacts),
                    expected,
                )

        no_snapshot = {"username": "wxid_only_placeholder", "displayName": ""}
        self.assertEqual(
            session_directory_name(no_snapshot, export_day, export_day, contacts=[]),
            "私聊_wxid_only_placeholder_20260825",
        )

    def test_group_directory_name_uses_group_contact_display_name(self) -> None:
        export_day = date(2026, 8, 25)
        session = {"username": "room_placeholder@chatroom", "displayName": "陈旧群名"}
        contacts = [
            {
                "username": "room_placeholder@chatroom",
                "type": "group",
                "displayName": "实时群名",
            }
        ]

        self.assertEqual(
            session_directory_name(session, export_day, export_day, contacts=contacts),
            "群聊_实时群名_20260825",
        )

    def test_writer_publishes_to_contact_roster_name_not_session_snapshot(self) -> None:
        session = {"username": "wxid_contact_placeholder", "displayName": "陈旧会话名"}
        contacts = [
            {
                "username": "wxid_contact_placeholder",
                "displayName": "实时备注名",
                "remark": "实时备注名",
                "nickname": "昵称占位",
            },
            *_fixture("contacts.json")["contacts"][1:],
        ]
        with tempfile.TemporaryDirectory() as tmp:
            destination = write_session_export(
                Path(tmp) / "raw",
                session,
                _fixture("messages.json")["messages"],
                start=date(2026, 8, 25),
                end=date(2026, 8, 25),
                contacts=contacts,
            )
            payload = json.loads(
                (destination / f"{destination.name}.json").read_text(encoding="utf-8")
            )

        self.assertEqual(destination.name, "私聊_实时备注名_20260825")
        self.assertEqual(payload["session"]["displayName"], "实时备注名")

    def test_real_shape_messages_cover_server_id_empty_sender_quote_and_voice_fallback(self) -> None:
        sessions = _fixture("sessions.json")["sessions"]
        contacts = _fixture("contacts.json")["contacts"]
        messages = _fixture("messages.json")["messages"]
        timestamp = messages[0]["createTime"]
        system = {
            **copy.deepcopy(messages[0]),
            "localId": 2333,
            "serverId": "system-server-id",
            "localType": 10000,
            "isSend": 1,
            "senderUsername": "",
            "content": "系统提示",
        }
        emoji = {
            **copy.deepcopy(messages[0]),
            "localId": 2332,
            "serverId": "emoji-server-id",
            "localType": 47,
            "isSend": 0,
            "senderUsername": "wxid_contact_placeholder",
            "content": "[动画表情]",
            "replyToMessageId": "6277496717170092270",
            "quote": {
                "platformMessageId": "6277496717170092270",
                "sender": "wxid_self_placeholder",
                "accountName": "本人占位",
                "content": "被引用原文",
                "type": 1,
            },
        }
        voice = {
            **copy.deepcopy(messages[0]),
            "localId": 2331,
            "serverId": "voice-server-id",
            "localType": 34,
            "content": "[语音]",
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            emoji_file = root / "source.gif"
            emoji_file.write_bytes(b"GIF89a")
            voice_file = root / "voice.wav"
            voice_file.write_bytes(b"RIFF\x00\x00\x00\x00WAVE")
            emoji.update({"mediaLocalPath": str(emoji_file), "mediaFileName": "source.gif", "mediaType": "emoji"})
            voice.update({"mediaLocalPath": str(voice_file), "mediaFileName": "voice.wav", "mediaType": "voice"})
            data = map_session_json(
                sessions[0],
                [messages[0], system, emoji, voice],
                contacts=contacts,
                self_wxids=["wxid_self_placeholder"],
                media_dir=root / "session" / "media",
                transcriber=None,
            )

        validate_session_json(data)
        self.assertEqual([message["localId"] for message in data["messages"]], [2331, 2332, 2333, 2334])
        mapped_by_local_id = {message["localId"]: message for message in data["messages"]}
        self.assertEqual(mapped_by_local_id[2334]["platformMessageId"], "6277496717170092270")
        self.assertEqual(mapped_by_local_id[2334]["formattedTime"], datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M:%S"))
        self.assertEqual(mapped_by_local_id[2333]["senderUsername"], "wxid_self_placeholder")
        self.assertEqual(mapped_by_local_id[2332]["type"], "动画表情")
        self.assertEqual(mapped_by_local_id[2332]["replyToMessageId"], "6277496717170092270")
        self.assertEqual(mapped_by_local_id[2332]["quotedContent"], "被引用原文")
        self.assertEqual(mapped_by_local_id[2332]["quotedSenderDisplayName"], "本人占位")
        self.assertNotEqual(mapped_by_local_id[2331]["content"], "[语音]")
        self.assertIn("转文字失败", mapped_by_local_id[2331]["content"])

    def test_descending_api_fixture_maps_to_ascending_canonical_messages(self) -> None:
        session = _fixture("sessions.json")["sessions"][0]
        messages = _fixture("messages_descending.json")["messages"]

        self.assertEqual(
            [message["createTime"] for message in messages],
            [3000, 2000, 2000, 1000],
        )
        data = map_session_json(
            session,
            messages,
            contacts=_fixture("contacts.json")["contacts"],
        )

        validate_session_json(data)
        self.assertEqual([message["localId"] for message in data["messages"]], [101, 102, 103, 104])
        self.assertEqual(
            [message["createTime"] for message in data["messages"]],
            [1000, 2000, 2000, 3000],
        )

    def test_empty_group_system_sender_falls_back_to_chatroom(self) -> None:
        message = copy.deepcopy(_fixture("messages.json")["messages"][0])
        message.update({"localType": 10000, "senderUsername": "", "isSend": 0})
        session = {"username": "sample@chatroom", "displayName": "示例群聊"}
        data = map_session_json(
            session,
            [message],
            contacts=_fixture("contacts.json")["contacts"],
            group_members=_fixture("group-members.json")["members"],
        )

        validate_session_json(data)
        self.assertEqual(data["messages"][0]["senderUsername"], "sample@chatroom")
        self.assertEqual(data["messages"][0]["senderDisplayName"], "示例群聊")

    def test_single_voice_worker_failure_only_writes_placeholder(self) -> None:
        class BrokenWorker:
            def transcribe(self, audio_path):
                raise RuntimeError("fixture worker crash")

        session = _fixture("sessions.json")["sessions"][0]
        text_message = copy.deepcopy(_fixture("messages.json")["messages"][0])
        voice_message = {**copy.deepcopy(text_message), "localId": 2335, "serverId": "voice", "localType": 34, "content": "[语音]"}
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            voice_file = root / "voice.wav"
            voice_file.write_bytes(b"RIFF\x00\x00\x00\x00WAVE")
            voice_message.update({"mediaLocalPath": str(voice_file), "mediaFileName": "voice.wav"})
            data = map_session_json(
                session,
                [voice_message, text_message],
                contacts=_fixture("contacts.json")["contacts"],
                media_dir=root / "session" / "media",
                transcriber=BrokenWorker(),
            )

        validate_session_json(data)
        mapped_by_local_id = {message["localId"]: message for message in data["messages"]}
        self.assertIn("转文字失败", mapped_by_local_id[2335]["content"])
        self.assertNotEqual(mapped_by_local_id[2335]["content"], "[语音]")
        self.assertEqual(mapped_by_local_id[text_message["localId"]]["content"], text_message["content"])

    def test_real_missing_image_shape_preserves_all_voice_transcripts_and_publishes(self) -> None:
        class EchoWorker:
            def transcribe(self, audio_path):
                return {"text": f"完整转写 {audio_path.stem}"}

        session = _fixture("sessions.json")["sessions"][0]
        template = copy.deepcopy(_fixture("messages.json")["messages"][0])
        images = []
        voices = []
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for index in range(28):
                image = copy.deepcopy(template)
                image.update(
                    {
                        "localId": 3000 + index,
                        "serverId": f"image-server-placeholder-{index}",
                        "localType": 3,
                        "createTime": 1785921000 + index,
                        "content": "",
                        "mediaLocalPath": "",
                    }
                )
                images.append(image)
            for index in range(21):
                voice_file = root / f"voice-{index:02d}.wav"
                voice_file.write_bytes(b"RIFF\x00\x00\x00\x00WAVE")
                voice = copy.deepcopy(template)
                voice.update(
                    {
                        "localId": 4000 + index,
                        "serverId": f"voice-server-placeholder-{index}",
                        "localType": 34,
                        "createTime": 1785922000 + index,
                        "content": "[语音]",
                        "mediaLocalPath": str(voice_file),
                        "mediaFileName": voice_file.name,
                    }
                )
                voices.append(voice)

            image_media_stats = ImageMediaStats()
            destination = write_session_export(
                root / "raw",
                session,
                [*images, *voices],
                start=date(2026, 8, 5),
                end=date(2026, 8, 5),
                contacts=_fixture("contacts.json")["contacts"],
                transcriber=EchoWorker(),
                image_media_stats=image_media_stats,
            )
            payload = json.loads(
                (destination / f"{destination.name}.json").read_text(encoding="utf-8")
            )

        validate_session_json(payload)
        self.assertEqual(image_media_stats.missing_image_paths, 28)
        self.assertEqual(image_media_stats.missing_image_files, 0)
        self.assertEqual(set(payload), {"session", "messages", "weflow"})
        self.assertEqual(sum(message["content"] == "[图片]" for message in payload["messages"]), 28)
        voice_contents = [
            message["content"] for message in payload["messages"] if message["type"] == "语音消息"
        ]
        self.assertEqual(len(voice_contents), 21)
        self.assertEqual(len(set(voice_contents)), 1)
        self.assertRegex(voice_contents[0], r"^\[语音转文字\] 完整转写 [0-9a-f]{32}$")

    def test_range_export_uses_type_prefix_and_range_suffix_and_validates(self) -> None:
        session = _fixture("sessions.json")["sessions"][0]
        messages = _fixture("messages.json")["messages"]
        contacts = _fixture("contacts.json")["contacts"]
        with tempfile.TemporaryDirectory() as tmp:
            raw = Path(tmp) / "raw"
            destination = write_session_export(
                raw,
                session,
                messages,
                start=date(2026, 7, 1),
                end=date(2026, 8, 5),
                contacts=contacts,
                self_wxids=["wxid_self_placeholder"],
            )
            payload = json.loads((destination / f"{destination.name}.json").read_text(encoding="utf-8"))

        self.assertEqual(destination.name, "私聊_示例联系人_20260701-20260805")
        validate_session_json(payload)

    def test_video_cas_success_and_two_degradation_reasons_are_enumerable(self) -> None:
        session = _fixture("sessions.json")["sessions"][0]
        template = copy.deepcopy(_fixture("messages.json")["messages"][0])
        token = "0123456789abcdef0123456789abcdef"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            video = root / "中文 视频.MP4"
            video.write_bytes(b"real-shape-video-placeholder")
            available = {
                **template,
                "localId": 5101,
                "serverId": "video-available",
                "localType": 43,
                "createTime": 1785921801,
                "content": f'<msg><videomsg md5="{token}" /></msg>',
                "mediaLocalPath": str(video),
                "mediaFileName": video.name,
                "mediaType": "video",
            }
            missing_md5 = {
                **template,
                "localId": 5102,
                "serverId": "video-no-md5",
                "localType": 43,
                "createTime": 1785921802,
                "content": "[视频]",
                "mediaLocalPath": "",
            }
            missing_file = {
                **template,
                "localId": 5103,
                "serverId": "video-missing-file",
                "localType": 43,
                "createTime": 1785921803,
                "content": f'<msg><videomsg rawmd5="{token}" /></msg>',
                "mediaLocalPath": "",
            }
            stats = ImageMediaStats()
            destination = write_session_export(
                root / "raw",
                session,
                [missing_file, available, missing_md5],
                start=date(2026, 8, 5),
                end=date(2026, 8, 5),
                contacts=_fixture("contacts.json")["contacts"],
                image_media_stats=stats,
            )
            json_path = destination / f"{destination.name}.json"
            raw_bytes = json_path.read_bytes()
            payload = json.loads(raw_bytes)

            self.assertFalse(raw_bytes.endswith(b"\n"))
            self.assertEqual(payload["weflow"]["mediaScheme"], "cas-v1")
            self.assertEqual(stats.missing_video_md5, 1)
            self.assertEqual(stats.missing_video_files, 1)
            videos = [message for message in payload["messages"] if message["type"] == "视频消息"]
            self.assertEqual(len(videos), 3)
            self.assertEqual(sum(bool(message["source"]) for message in videos), 1)
            self.assertEqual(sum(message["content"] == "[视频]" for message in videos), 2)
            reference = next(message["source"] for message in videos if message["source"])
            digest = hashlib.md5(video.read_bytes()).hexdigest()
            self.assertEqual(reference, f"../_media/videos/{digest[:2]}/{digest}.mp4")
            self.assertTrue((json_path.parent / reference).is_file())
            validate_session_json(payload)

    def test_session_failure_never_publishes_partial_live_directory(self) -> None:
        session = _fixture("sessions.json")["sessions"][0]
        with tempfile.TemporaryDirectory() as tmp:
            raw = Path(tmp) / "raw"
            expected = raw / session_directory_name(session, date(2026, 8, 5), date(2026, 8, 5))
            write_session_export(
                raw,
                session,
                _fixture("messages.json")["messages"],
                start=date(2026, 8, 5),
                end=date(2026, 8, 5),
                contacts=_fixture("contacts.json")["contacts"],
            )
            with self.assertRaises(ValueError):
                invalid_session = dict(session)
                invalid_session["username"] = ""
                write_session_export(
                    raw,
                    invalid_session,
                    _fixture("messages.json")["messages"],
                    start=date(2026, 8, 5),
                    end=date(2026, 8, 5),
                    contacts=_fixture("contacts.json")["contacts"],
                )
            # A failed rerun leaves the previous complete live snapshot intact.
            self.assertTrue(expected.exists())
            preserved = json.loads((expected / f"{expected.name}.json").read_text(encoding="utf-8"))
            self.assertEqual(preserved["messages"][0]["type"], "文本消息")

    def test_session_publish_surfaces_persistent_lock_and_restores_previous_snapshot(self) -> None:
        session = _fixture("sessions.json")["sessions"][0]
        export_day = date(2026, 8, 5)
        with tempfile.TemporaryDirectory() as tmp:
            raw = Path(tmp) / "raw"
            expected = raw / session_directory_name(session, export_day, export_day)
            write_session_export(
                raw,
                session,
                _fixture("messages.json")["messages"],
                start=export_day,
                end=export_day,
                contacts=_fixture("contacts.json")["contacts"],
            )
            preserved_bytes = (expected / f"{expected.name}.json").read_bytes()
            real_replace = os.replace
            publish_attempts = 0

            def replace_with_persistent_lock(source_path, destination_path):
                nonlocal publish_attempts
                source_path = Path(source_path)
                destination_path = Path(destination_path)
                if source_path.name.startswith(f"{expected.name}-") and destination_path == expected:
                    publish_attempts += 1
                    raise PermissionError("injected persistent directory lock")
                return real_replace(source_path, destination_path)

            with (
                patch(
                    "wechat_diary_core.backends.weflow_api.mapper.os.replace",
                    side_effect=replace_with_persistent_lock,
                ),
                patch("wechat_diary_core.backends.weflow_api.mapper.time.sleep") as retry_sleep,
                self.assertRaisesRegex(PermissionError, "persistent directory lock"),
            ):
                write_session_export(
                    raw,
                    session,
                    _fixture("messages.json")["messages"],
                    start=export_day,
                    end=export_day,
                    contacts=_fixture("contacts.json")["contacts"],
                )

            self.assertEqual(publish_attempts, 7)
            self.assertEqual(retry_sleep.call_count, 6)
            self.assertEqual((expected / f"{expected.name}.json").read_bytes(), preserved_bytes)

    def test_moments_real_shape_filters_locally_and_passes_validator(self) -> None:
        post = _fixture("timeline.json")["timeline"][0]
        export_day = datetime.fromtimestamp(post["createTime"]).date()
        foreign = {**post, "id": "foreign", "tid": "foreign", "username": "wxid_foreign_placeholder"}
        data = map_moments_json(
            [post, foreign],
            usernames=["wxid_contact_placeholder"],
            start=export_day,
            end=export_day,
        )

        validate_moments_json(data)
        self.assertEqual(len(data["posts"]), 1)
        self.assertEqual(data["posts"][0]["username"], "wxid_contact_placeholder")
        filename = moments_filename(["wxid_contact_placeholder"], export_day)
        self.assertRegex(filename, rf"^朋友圈导出_{export_day:%Y%m%d}_[0-9a-f]{{8}}\.json$")
        self.assertNotIn("wxid", filename)

    def test_sns_export_is_renamed_and_publishes_relative_media_with_degradation(self) -> None:
        exported = _fixture("sns-export.json")
        export_day = datetime.fromtimestamp(exported["posts"][0]["createTime"]).date()
        exported["posts"].append(
            {**copy.deepcopy(exported["posts"][0]), "id": "foreign", "username": "wxid_foreign_placeholder"}
        )
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = root / "raw"
            staging = root / ".raw.weflow-api-moments-staging" / "run"
            media = staging / "media"
            media.mkdir(parents=True)
            source = staging / "朋友圈导出_2026-08-05T12-03-20.json"
            source.write_text(json.dumps(exported, ensure_ascii=False), encoding="utf-8")
            (media / "post-placeholder-1_0.jpg").write_bytes(b"jpeg-placeholder")
            (media / "post-placeholder-1_0_live.mp4").write_bytes(b"mp4-placeholder")
            (media / "foreign_0.jpg").write_bytes(b"must-not-publish")

            result = write_moments_export(
                raw,
                source,
                usernames=["wxid_contact_placeholder"],
                export_date=export_day,
                staging_dir=staging,
            )
            payload = json.loads(result.path.read_text(encoding="utf-8"))

            validate_moments_json(payload)
            self.assertEqual(result.path.name, moments_filename(["wxid_contact_placeholder"], export_day))
            self.assertFalse(source.exists())
            self.assertEqual(len(payload["posts"]), 2)
            primary_ref = payload["posts"][0]["media"][0]["localPath"]
            live_ref = payload["posts"][0]["media"][0]["livePhoto"]["localPath"]
            self.assertRegex(primary_ref, r"^_media/images/[0-9a-f]{2}/[0-9a-f]{32}\.jpg$")
            self.assertRegex(live_ref, r"^_media/videos/[0-9a-f]{2}/[0-9a-f]{32}\.mp4$")
            self.assertTrue((raw / primary_ref).is_file())
            self.assertTrue((raw / live_ref).is_file())
            self.assertNotIn("localPath", payload["posts"][1]["media"][0])
            self.assertIn("url", payload["posts"][1]["media"][0])
            self.assertEqual(result.missing_media_posts, 1)
            self.assertEqual(result.published_media, 2)
            foreign_digest = hashlib.md5(b"must-not-publish").hexdigest()
            self.assertFalse(any((raw / "_media").rglob(f"{foreign_digest}.*")))
            self.assertEqual(list(raw.glob("朋友圈导出_*T*.json")), [])

    def test_sns_export_without_live_key_still_pairs_live_sibling(self) -> None:
        # WeFlow 5.1 real shape (2026-12-13): media/<id>_<n>_live.mp4 is downloaded,
        # but the exported JSON items carry only url/thumb/localPath, no livePhoto.
        exported = _fixture("sns-export.json")
        post = exported["posts"][0]
        post["media"] = [
            {"url": "u0", "thumb": "t0", "localPath": "media/post-placeholder-1_0.jpg"},
            {"url": "u1", "thumb": "t1", "localPath": "media/post-placeholder-1_1.jpg"},
        ]
        exported["posts"] = [post]
        export_day = datetime.fromtimestamp(post["createTime"]).date()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = root / "raw"
            staging = root / ".raw.weflow-api-moments-staging" / "run"
            media = staging / "media"
            media.mkdir(parents=True)
            source = staging / "朋友圈导出_2026-12-13T09-35-26.json"
            source.write_text(json.dumps(exported, ensure_ascii=False), encoding="utf-8")
            (media / "post-placeholder-1_0.jpg").write_bytes(b"still-0")
            (media / "post-placeholder-1_1.jpg").write_bytes(b"still-1")
            (media / "post-placeholder-1_1_live.mp4").write_bytes(b"motion-1")

            result = write_moments_export(
                raw, source, usernames=["wxid_contact_placeholder"],
                export_date=export_day, staging_dir=staging,
            )
            payload = json.loads(result.path.read_text(encoding="utf-8"))
            validate_moments_json(payload)
            items = payload["posts"][0]["media"]
            self.assertNotIn("livePhoto", items[0])
            live_ref = items[1]["livePhoto"]["localPath"]
            self.assertRegex(live_ref, r"^_media/videos/[0-9a-f]{2}/[0-9a-f]{32}\.mp4$")
            self.assertEqual((raw / live_ref).read_bytes(), b"motion-1")
            self.assertEqual(result.published_media, 3)
            self.assertEqual(result.missing_media_posts, 0)


if __name__ == "__main__":
    unittest.main()
