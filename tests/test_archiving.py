from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from wechat_diary_core.archiving import archive, strip_date_suffix
from wechat_diary_core.preprocessing.cleaner import ProcessedChatExport


class ArchivingTests(unittest.TestCase):
    def test_strip_date_suffix(self) -> None:
        self.assertEqual(strip_date_suffix("Chat_20260513"), "Chat")
        self.assertEqual(strip_date_suffix("Chat_20260512-20260514"), "Chat")

    def test_archive_groups_by_message_day(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_root = Path(tmp) / "processed"
            export = ProcessedChatExport(
                source_path=Path(tmp) / "Chat_20260513" / "Chat_20260513.json",
                source_folder="Chat_20260513",
                data={
                    "weflow": {},
                    "session": {"type": "私聊", "messageCount": 2},
                    "messages": [
                        {"formattedTime": "2026-05-13 23:59:00", "content": "a"},
                        {"formattedTime": "2026-05-14 00:01:00", "content": "b"},
                    ],
                },
            )

            paths = archive([export], output_root=out_root)

            first = (out_root / "Chat" / "2026-05-13.md").read_text(encoding="utf-8")
            second = (out_root / "Chat" / "2026-05-14.md").read_text(encoding="utf-8")

        self.assertEqual(len(paths), 2)
        self.assertIn("2026-05-13 23:59:00\n未知：a\n", first)
        self.assertIn("2026-05-14 00:01:00\n未知：b\n", second)

    def test_archive_renders_compact_chat_flow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_root = Path(tmp) / "processed"
            export = ProcessedChatExport(
                source_path=Path(tmp) / "Chat_20260515" / "Chat_20260515.json",
                source_folder="Chat_20260515",
                data={
                    "session": {"type": "群聊", "messageCount": 6},
                    "messages": [
                        {
                            "localId": 137,
                            "createTime": 1778840003,
                            "formattedTime": "2026-05-15 18:13:23",
                            "type": "文本消息",
                            "content": "公主教就是工学部教1吗？",
                            "isSend": 1,
                            "senderDisplayName": "Me",
                            "platformMessageId": "a",
                        },
                        {
                            "localId": 138,
                            "createTime": 1778840038,
                            "formattedTime": "2026-05-15 18:13:58",
                            "type": "文本消息",
                            "content": "\n兑",
                            "isSend": 0,
                            "senderDisplayName": "学校-25-AI自强-同学甲",
                            "platformMessageId": "b",
                        },
                        {
                            "localId": 139,
                            "createTime": 1778840080,
                            "formattedTime": "2026-05-15 18:14:40",
                            "type": "文本消息",
                            "content": "\n拱猪教\n公主教如果从南门进来是三楼，要下一层到二楼",
                            "compressed_local_ids": [139, 140],
                            "isSend": 0,
                            "senderDisplayName": "学校-25-AI自强-巩子茗",
                            "platformMessageId": "c",
                        },
                        {
                            "localId": 141,
                            "createTime": 1778840115,
                            "formattedTime": "2026-05-15 18:15:15",
                            "type": "动画表情",
                            "content": "[表情]",
                            "isSend": 0,
                            "senderDisplayName": "学校-25-AI自强-同学甲",
                            "replyContext": {
                                "senderDisplayName": "学校-25-AI自强-巩子茗",
                                "content": "\n拱猪教",
                            },
                        },
                        {
                            "localId": 142,
                            "createTime": 1778840120,
                            "formattedTime": "2026-05-15 18:15:20",
                            "type": "文本消息",
                            "content": "确实[引用 小拱猪：拱猪教]",
                            "isSend": 0,
                            "senderDisplayName": "学校-25-AI自强-同学甲",
                            "replyContext": {
                                "senderDisplayName": "学校-25-AI自强-巩子茗",
                                "content": "\n拱猪教",
                            },
                        },
                        {
                            "localId": 143,
                            "createTime": 1778840128,
                            "formattedTime": "2026-05-15 18:15:28",
                            "type": "图片消息",
                            "content": "media/images/a.jpg",
                            "image_ocr": ["上传实验报告", "选择文件"],
                            "isSend": 0,
                            "senderDisplayName": "学校-25-AI自强-方明哲",
                        },
                        {
                            "localId": 144,
                            "createTime": 1778840130,
                            "formattedTime": "2026-05-15 18:15:30",
                            "type": "文本消息",
                            "content": "即日起本群群员必须信仰拱猪教",
                            "isSend": 0,
                            "senderDisplayName": "学校-25-AI自强-席圣洋",
                            "is_chatroom_top_message": True,
                        },
                        {
                            "localId": 145,
                            "createTime": 1778840135,
                            "formattedTime": "2026-05-15 18:15:35",
                            "type": "其他消息",
                            "content": '"同学甲" 拍了拍 "Me"',
                            "isSend": 0,
                            "senderDisplayName": "小团体",
                            "is_self_related_pat": True,
                        },
                    ],
                },
            )

            archive([export], output_root=out_root)
            text = (out_root / "Chat" / "2026-05-15.md").read_text(encoding="utf-8")

        self.assertIn("2026-05-15 18:13:23", text)
        self.assertIn("我：公主教就是工学部教1吗？", text)
        self.assertIn("同学甲：兑", text)
        self.assertIn("巩子茗：拱猪教 | 公主教如果从南门进来是三楼，要下一层到二楼", text)
        self.assertIn("同学甲：[表情][引用 巩子茗：拱猪教]", text)
        self.assertIn("同学甲：确实[引用 巩子茗：拱猪教]", text)
        self.assertNotIn("小拱猪", text)
        self.assertIn("方明哲：[图片：上传实验报告\n选择文件]", text)
        self.assertIn("席圣洋【置顶消息】：即日起本群群员必须信仰拱猪教", text)
        self.assertIn('拍一拍："同学甲" 拍了拍 "Me"', text)


    def test_archive_clears_processed_root_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_root = Path(tmp) / "processed"
            stale = out_root / "私聊_old" / "2025-12-31.md"
            stale.parent.mkdir(parents=True)
            stale.write_text("stale", encoding="utf-8")
            export = ProcessedChatExport(
                source_path=Path(tmp) / "Chat_20260516" / "Chat_20260516.json",
                source_folder="Chat_20260516",
                data={
                    "session": {"type": "私聊", "messageCount": 1},
                    "messages": [{"formattedTime": "2026-05-16 10:00:00", "content": "hi"}],
                },
            )

            archive([export], output_root=out_root)

            self.assertFalse(stale.exists())
            self.assertTrue((out_root / "Chat" / "2026-05-16.md").exists())

    def test_archive_keeps_existing_files_when_clear_first_false(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_root = Path(tmp) / "processed"
            existing = out_root / "私聊_keep" / "2025-12-31.md"
            existing.parent.mkdir(parents=True)
            existing.write_text("keep", encoding="utf-8")
            export = ProcessedChatExport(
                source_path=Path(tmp) / "Chat_20260516" / "Chat_20260516.json",
                source_folder="Chat_20260516",
                data={
                    "session": {"type": "私聊", "messageCount": 1},
                    "messages": [{"formattedTime": "2026-05-16 10:00:00", "content": "hi"}],
                },
            )

            archive([export], output_root=out_root, clear_first=False)

            self.assertTrue(existing.exists())
            self.assertTrue((out_root / "Chat" / "2026-05-16.md").exists())

    def test_quote_context_image_truncates_to_ten_chars(self) -> None:
        from wechat_diary_core.chat_flow import render_chat_flow

        long_ocr = "北京香壶ABCDEFGHIJ"
        messages = [
            {
                "createTime": 1778840000,
                "formattedTime": "2026-05-15 18:00:00",
                "type": "图片消息",
                "content": "media/images/x.jpg\n[OCR] " + long_ocr,
                "image_ocr": [long_ocr],
                "image_ocr_inline": long_ocr,
                "isSend": 0,
                "senderDisplayName": "Huuu.",
                "platformMessageId": "img-1",
            },
            {
                "createTime": 1778840060,
                "formattedTime": "2026-05-15 18:01:00",
                "type": "引用消息",
                "content": "回复瓜子脸",
                "isSend": 0,
                "senderDisplayName": "Bystander",
                "replyContext": {
                    "senderDisplayName": "Huuu.",
                    "type": "图片消息",
                    "content": "media/images/x.jpg\n[OCR] " + long_ocr,
                    "image_ocr": [long_ocr],
                    "image_ocr_inline": long_ocr,
                },
            },
        ]

        text = render_chat_flow(messages)

        self.assertIn("Huuu.：[图片：北京香壶ABCDEFGHIJ]", text)
        self.assertIn("Bystander：回复瓜子脸[引用 Huuu.：[图片：北京香壶ABCDEF…]]", text)
        self.assertNotIn("media/images/", text)

    def test_link_messages_keep_title_without_url(self) -> None:
        from wechat_diary_core.chat_flow import render_chat_flow

        link = (
            "[链接] 某同学(男)：妈妈出轨了怎么办… | "
            "https://mp.weixin.qq.com/s?__biz=MzYyMTY3MTg5Mg==&mid=2247485081#rd"
        )
        messages = [
            {
                "createTime": 1778864821,
                "formattedTime": "2026-05-16 09:07:01",
                "type": "链接消息",
                "content": link,
                "isSend": 1,
                "senderDisplayName": "SelfRawName",
                "platformMessageId": "link-1",
            },
            {
                "createTime": 1778864880,
                "formattedTime": "2026-05-16 09:08:00",
                "type": "引用消息",
                "content": "我是不管的[引用 SelfRawName：" + link + "]",
                "isSend": 0,
                "senderDisplayName": "浪前(_)-格子",
                "replyContext": {
                    "senderDisplayName": "SelfRawName",
                    "isSend": 1,
                    "type": "链接消息",
                    "content": link,
                },
            },
        ]

        text = render_chat_flow(messages)

        self.assertIn("我：[链接：某同学(男)：妈妈出轨了怎么办…]", text)
        self.assertIn("格子：我是不管的[引用 我：[链接：某同学(男)：妈妈出轨了怎么办…]]", text)
        self.assertNotIn("mp.weixin.qq.com", text)

    def test_recall_notice_uses_simplified_sender_without_colon_or_raw_name(self) -> None:
        from wechat_diary_core.chat_flow import render_chat_flow

        messages = [
            {
                "createTime": 1778864900,
                "formattedTime": "2026-05-16 09:08:20",
                "type": "其他消息",
                "content": '"浪前(*)-格子" 撤回了一条消息0',
                "isSend": 0,
                "senderDisplayName": "浪前(_)-格子",
            },
        ]

        text = render_chat_flow(messages)

        self.assertIn("格子 撤回了一条消息", text)
        self.assertNotIn("格子：", text)
        self.assertNotIn("浪前", text)
        self.assertNotIn("消息0", text)

    def test_recall_notice_uses_content_subject_for_group_system_messages(self) -> None:
        from wechat_diary_core.chat_flow import render_chat_flow

        messages = [
            {
                "createTime": 1778864900,
                "formattedTime": "2026-05-16 09:08:20",
                "type": "其他消息",
                "content": "你撤回了一条消息",
                "isSend": 0,
                "senderUsername": "group-placeholder@chatroom",
                "senderDisplayName": "群聊占位",
                "senderNickname": "群聊占位",
            },
            {
                "createTime": 1778864960,
                "formattedTime": "2026-05-16 09:09:20",
                "type": "系统消息",
                "content": '"组织-群成员" 撤回了一条消息0',
                "isSend": 0,
                "senderUsername": "group-placeholder@chatroom",
                "senderDisplayName": "群聊占位",
                "senderNickname": "群聊占位",
            },
            {
                "createTime": 1778865020,
                "formattedTime": "2026-05-16 09:10:20",
                "type": "系统消息",
                "content": '"前缀-私聊成员" 撤回了一条消息0',
                "isSend": 0,
                "senderUsername": "private-placeholder",
                "senderDisplayName": "前缀-私聊成员",
            },
        ]

        text = render_chat_flow(messages)

        self.assertIn("我 撤回了一条消息", text)
        self.assertIn("群成员 撤回了一条消息", text)
        self.assertIn("私聊成员 撤回了一条消息", text)
        self.assertNotIn("群聊占位 撤回了一条消息", text)
        self.assertNotIn("群成员：", text)
        self.assertNotIn("消息0", text)

    def test_recall_notice_uses_private_content_subject_when_sender_is_counterpart(self) -> None:
        from wechat_diary_core.chat_flow import render_chat_flow

        messages = [
            {
                "createTime": 1778865080,
                "formattedTime": "2026-05-16 09:11:20",
                "type": "系统消息",
                "content": "你撤回了一条消息",
                "isSend": 0,
                "senderUsername": "private-counterpart-placeholder",
                "senderDisplayName": "对方占位",
                "senderNickname": "对方占位",
            },
        ]

        text = render_chat_flow(messages)

        self.assertIn("我 撤回了一条消息", text)
        self.assertNotIn("对方占位 撤回了一条消息", text)

    def test_recall_notice_parses_revokemsg_xml_without_leaking_markup(self) -> None:
        from wechat_diary_core.chat_flow import render_chat_flow

        def system(second: int, content: str) -> dict:
            return {
                "createTime": 1778865100 + second,
                "formattedTime": f"2026-05-16 09:11:{40 + second:02d}",
                "type": "系统消息",
                "content": content,
                "isSend": 0,
                "senderUsername": "private-counterpart-placeholder",
                "senderDisplayName": "对方占位",
            }

        messages = [
            system(0, '<?xml version="1.0"?><sysmsg type="revokemsg"><revokemsg>'
                      "<content>你撤回了一条消息</content><revoketime>1778865100</revoketime>"
                      "</revokemsg></sysmsg>"),
            system(1, '<sysmsg type="revokemsg"><revokemsg><content>"前缀-合成成员" 撤回了一条消息</content>'
                      "</revokemsg></sysmsg>"),
            system(2, '<sysmsg type="revokemsg"><revokemsg><newmsgid>101</newmsgid>'
                      "<replacemsg><![CDATA[\"合成同学\" 撤回了一条消息]]></replacemsg></revokemsg></sysmsg>"),
            system(3, '<sysmsg type="revokemsg"><revokemsg><revoketime>1</revoketime></revokemsg></sysmsg>'),
            system(4, '<sysmsg type="revokemsg"><revokemsg><content>你撤回了'),
        ]

        lines = render_chat_flow(messages).splitlines()[1:]

        self.assertEqual(
            lines,
            ["我 撤回了一条消息", "合成成员 撤回了一条消息", "合成同学 撤回了一条消息",
             "撤回了一条消息", "撤回了一条消息"],
        )
        self.assertNotIn("<", "\n".join(lines))
        self.assertNotIn("对方占位", "\n".join(lines))

    def test_non_recall_system_text_and_other_sysmsg_keep_existing_rendering(self) -> None:
        from wechat_diary_core.chat_flow import render_chat_flow

        messages = [
            {
                "createTime": 1778865200,
                "formattedTime": "2026-05-16 09:13:20",
                "type": "系统消息",
                "content": "对方尝试撤回此消息",
                "isSend": 0,
                "senderDisplayName": "对方占位",
            },
            {
                "createTime": 1778865201,
                "formattedTime": "2026-05-16 09:13:21",
                "type": "系统消息",
                "content": '<sysmsg type="pat"><pat><template>合成</template></pat></sysmsg>',
                "isSend": 0,
                "senderDisplayName": "对方占位",
            },
            {
                "createTime": 1778865202,
                "formattedTime": "2026-05-16 09:13:22",
                "type": "文本消息",
                "content": '<sysmsg type="revokemsg"><revokemsg><content>你撤回了一条消息</content></revokemsg></sysmsg>',
                "isSend": 0,
                "senderDisplayName": "对方占位",
            },
        ]

        text = render_chat_flow(messages)

        self.assertIn("对方占位：对方尝试撤回此消息", text)
        self.assertIn('对方占位：<sysmsg type="pat">', text)
        self.assertNotIn("我 撤回了一条消息", text)

    def test_text_message_matching_recall_pattern_renders_as_ordinary_message(self) -> None:
        from wechat_diary_core.chat_flow import render_chat_flow

        messages = [
            {
                "createTime": 1778865140,
                "formattedTime": "2026-05-16 09:12:20",
                "type": "文本消息",
                "content": "你撤回了一条消息",
                "isSend": 0,
                "senderUsername": "counterpart-placeholder",
                "senderDisplayName": "对方昵称",
            },
        ]

        text = render_chat_flow(messages)

        self.assertIn("对方昵称：你撤回了一条消息", text)
        self.assertNotIn("对方昵称 撤回了一条消息", text)
        self.assertNotIn("我 撤回了一条消息", text)

    def test_recall_like_text_preserves_subject_in_quote_target_and_compression(self) -> None:
        from wechat_diary_core.chat_flow import render_chat_flow
        from wechat_diary_core.preprocessing.time_compress import compress_nearby_messages

        recalled_text = "你撤回了一条消息"
        quoted_text = '"另一位成员" 撤回了一条消息0'
        quoted_target = {
            "createTime": 1778865140,
            "formattedTime": "2026-05-16 09:12:20",
            "type": "文本消息",
            "content": recalled_text,
            "isSend": 0,
            "senderUsername": "counterpart-placeholder",
            "senderDisplayName": "对方昵称",
        }
        quote = {
            "createTime": 1778865200,
            "formattedTime": "2026-05-16 09:13:20",
            "type": "引用消息",
            "content": "回复这条消息",
            "isSend": 0,
            "senderUsername": "counterpart-placeholder",
            "senderDisplayName": "对方昵称",
            "replyContext": quoted_target,
        }
        compressed = compress_nearby_messages(
            [
                quoted_target,
                {
                    "createTime": 1778865150,
                    "formattedTime": "2026-05-16 09:12:30",
                    "type": "文本消息",
                    "content": quoted_text,
                    "isSend": 0,
                    "senderUsername": "counterpart-placeholder",
                    "senderDisplayName": "对方昵称",
                },
            ]
        )

        quote_text = render_chat_flow([quote])
        compressed_text = render_chat_flow(compressed)

        self.assertIn("对方昵称：回复这条消息[引用 对方昵称：你撤回了一条消息]", quote_text)
        self.assertIn('对方昵称：你撤回了一条消息 | "另一位成员" 撤回了一条消息0', compressed_text)

    def test_recall_notice_without_subject_is_neutral_and_never_falls_back_to_sender(self) -> None:
        from wechat_diary_core.chat_flow import render_chat_flow

        text = render_chat_flow(
            [
                {
                    "createTime": 1778865200,
                    "formattedTime": "2026-05-16 09:13:20",
                    "type": "系统消息",
                    "content": "撤回了一条消息",
                    "isSend": 0,
                    "senderDisplayName": "不可信发送者",
                }
            ]
        )

        self.assertIn("\n撤回了一条消息\n", text)
        self.assertNotIn("不可信发送者", text)

    def test_recall_notice_accepts_both_supported_message_types(self) -> None:
        from wechat_diary_core.chat_flow import render_chat_flow

        messages = [
            {
                "createTime": 1778865200,
                "formattedTime": "2026-05-16 09:13:20",
                "type": "系统消息",
                "content": "你撤回了一条消息",
                "isSend": 0,
                "senderUsername": "system-placeholder",
                "senderDisplayName": "系统占位",
            },
            {
                "createTime": 1778865260,
                "formattedTime": "2026-05-16 09:14:20",
                "type": "其他消息",
                "content": '"成员占位" 撤回了一条消息0',
                "isSend": 0,
                "senderUsername": "other-placeholder",
                "senderDisplayName": "其他占位",
            },
        ]

        text = render_chat_flow(messages)

        self.assertIn("我 撤回了一条消息", text)
        self.assertIn("成员占位 撤回了一条消息", text)
        self.assertNotIn("系统占位：", text)
        self.assertNotIn("其他占位：", text)

    def test_recall_like_message_without_type_does_not_raise(self) -> None:
        from wechat_diary_core.chat_flow import render_chat_flow

        messages = [
            {
                "createTime": 1778865320,
                "formattedTime": "2026-05-16 09:15:20",
                "content": "你撤回了一条消息",
                "isSend": 0,
                "senderUsername": "missing-type-placeholder",
                "senderDisplayName": "缺失类型占位",
            },
        ]

        text = render_chat_flow(messages)

        self.assertIn("缺失类型占位：你撤回了一条消息", text)
        self.assertNotIn("缺失类型占位 撤回了一条消息", text)

    def test_voice_fail_messages_collapse_to_voice_marker(self) -> None:
        from wechat_diary_core.chat_flow import render_chat_flow

        messages = [
            {
                "createTime": 1778840000,
                "formattedTime": "2026-05-15 18:00:00",
                "type": "语音消息",
                "content": "[语音消息 - 转文字失败: Silk 解码失败]",
                "transcribe_failed": True,
                "isSend": 0,
                "senderDisplayName": "Voicer",
            },
            {
                "createTime": 1778840060,
                "formattedTime": "2026-05-15 18:01:00",
                "type": "语音消息",
                "content": "晚安呢",
                "isSend": 0,
                "senderDisplayName": "Voicer",
            },
        ]

        text = render_chat_flow(messages)

        self.assertIn("Voicer：[语音]", text)
        self.assertIn("Voicer：晚安呢", text)
        self.assertNotIn("转文字失败", text)

    def test_nested_quote_appmsg_xml_is_rendered_from_resolved_context(self) -> None:
        from wechat_diary_core.chat_flow import render_chat_flow
        from wechat_diary_core.preprocessing.cleaner import clean_messages, resolve_reply_context
        from wechat_diary_core.config import load_config

        xml_quote = '<msg><appmsg appid="" sdkver="0"><title>nested quote body</title><type>57</type><content>'
        messages = [
            {
                "localId": 1,
                "createTime": 1778941200,
                "formattedTime": "2026-05-16 22:20:00",
                "type": "语音消息",
                "content": "[语音消息 - 转文字失败: Silk 解码失败]",
                "isSend": 0,
                "senderUsername": "other",
                "senderDisplayName": "Peer",
                "platformMessageId": "voice-1",
            },
            {
                "localId": 2,
                "createTime": 1778941299,
                "formattedTime": "2026-05-16 22:21:39",
                "type": "引用消息",
                "content": "nested quote body[引用 Peer：[语音]]",
                "isSend": 1,
                "senderUsername": "me",
                "senderDisplayName": "SelfRawName",
                "platformMessageId": "quote-1",
                "replyToMessageId": "voice-1",
                "quotedSender": "Peer",
                "quotedContent": "[语音]",
            },
            {
                "localId": 3,
                "createTime": 1778941543,
                "formattedTime": "2026-05-16 22:25:43",
                "type": "引用消息",
                "content": f"current message body[引用 SelfRawName：{xml_quote}]",
                "isSend": 1,
                "senderUsername": "me",
                "senderDisplayName": "SelfRawName",
                "platformMessageId": "quote-2",
                "replyToMessageId": "quote-1",
                "quotedSender": "SelfRawName",
                "quotedContent": xml_quote,
            },
            {
                "localId": 4,
                "createTime": 1778941571,
                "formattedTime": "2026-05-16 22:26:11",
                "type": "语音消息",
                "content": "[引用 [消息]]",
                "isSend": 0,
                "senderUsername": "other",
                "senderDisplayName": "Peer",
                "platformMessageId": "quote-3",
                "replyToMessageId": "quote-2",
                "quotedContent": "[消息]",
            },
        ]

        cfg = load_config(Path("missing.toml"))
        resolved = resolve_reply_context(clean_messages(messages, cfg.preprocessing))
        text = render_chat_flow(resolved)

        self.assertIn("我：current message body[引用 我：nested quote body[引用 Peer：[语音]]]", text)
        self.assertIn("Peer：[引用 我：current message body[引用 我：nested quote body[引用 Peer：[语音]]]]", text)
        self.assertNotIn("<msg", text)
        self.assertNotIn("SelfRawName", text)

    def test_compressed_quote_segment_preserves_reply_context_and_self_sender(self) -> None:
        from wechat_diary_core.chat_flow import render_chat_flow
        from wechat_diary_core.preprocessing.cleaner import clean_messages, resolve_reply_context
        from wechat_diary_core.preprocessing.time_compress import compress_nearby_messages
        from wechat_diary_core.config import load_config

        messages = [
            {
                "localId": 1,
                "createTime": 1778941434,
                "formattedTime": "2026-05-16 22:23:54",
                "type": "文本消息",
                "content": "self original text",
                "isSend": 1,
                "senderUsername": "me",
                "senderDisplayName": "SelfRawName",
                "platformMessageId": "self-1",
            },
            {
                "localId": 2,
                "createTime": 1778941545,
                "formattedTime": "2026-05-16 22:25:45",
                "type": "文本消息",
                "content": "first peer text",
                "isSend": 0,
                "senderUsername": "other",
                "senderDisplayName": "Peer",
                "platformMessageId": "other-1",
            },
            {
                "localId": 3,
                "createTime": 1778941549,
                "formattedTime": "2026-05-16 22:25:49",
                "type": "文本消息",
                "content": "second peer text",
                "isSend": 0,
                "senderUsername": "other",
                "senderDisplayName": "Peer",
                "platformMessageId": "other-2",
            },
            {
                "localId": 4,
                "createTime": 1778941560,
                "formattedTime": "2026-05-16 22:26:00",
                "type": "引用消息",
                "content": "third peer text[引用 SelfRawName：self original text]",
                "isSend": 0,
                "senderUsername": "other",
                "senderDisplayName": "Peer",
                "platformMessageId": "other-3",
                "replyToMessageId": "self-1",
                "quotedSender": "SelfRawName",
                "quotedContent": "self original text",
            },
        ]

        cfg = load_config(Path("missing.toml"))
        resolved = resolve_reply_context(clean_messages(messages, cfg.preprocessing))
        compressed = compress_nearby_messages(resolved, max_interval_sec=120)
        text = render_chat_flow(compressed)

        self.assertIn("Peer：first peer text | second peer text | third peer text[引用 我：self original text]", text)
        self.assertNotIn("SelfRawName", text)


if __name__ == "__main__":
    unittest.main()
