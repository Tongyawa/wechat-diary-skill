"""Synthetic evidence-shaped posts; no private IDs or source text."""
import copy
from dataclasses import replace
from datetime import date
import io
import json
from contextlib import redirect_stdout
from pathlib import Path
import tempfile
import unittest
import unicodedata
from unittest.mock import patch

from test_moments import _post
from wechat_diary_core.config import load_config
from wechat_diary_core.preprocessing.moments import (
    archive_moments_for, load_moments_export, per_post_entries, render_moments_flow)
from wechat_diary_core.workspace import plan_processed_merge, rotate_export_workspace
from scripts.process_existing_raw import process_existing_raw
from scripts.run_daily_export import run_daily_export, DailyExportDeps
from test_run_daily_export_script import FakeBackend


class PerPostTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='moments-post-')
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config_path = self.root / 'config.toml'
        self.config_path.write_text('[paths]\nraw="raw"\nprocessed="processed"\narchived="archived"\n'
            '[daily_export]\nself_moments_usernames=["wxid_author"]\ntarget_usernames=["wxid_target"]\n', encoding='utf-8')
        self.cfg = load_config(self.config_path)
        self.cfg.paths.raw.mkdir()

    def save(self, name, posts, exported='2031-02-03T12:00:00', root=None):
        path = (root or self.cfg.paths.raw) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(dict(exportTime=exported, totalPosts=len(posts),
            filters=dict(usernames=['wxid_author']), posts=posts)), encoding='utf-8')
        return path

    def post(self, pid='10000000000000000001', **kwargs):
        return _post(pid=pid, username='wxid_author', nickname='Author',
                     create_time_str=kwargs.pop('create_time_str', '2031/2/3 10:11:12'), **kwargs)

    def render(self, raw=None, cfg=None, **kwargs):
        return archive_moments_for(['wxid_author'], raw_path=raw, config=cfg or self.cfg,
                                   subroot='own', **kwargs)

    def test_default_dedup_realistic_shape_media_and_content(self):
        self.assertEqual(self.cfg.preprocessing.moments.layout, 'per_post')
        image = self.cfg.paths.raw / 'asset.JPG'
        image.write_bytes(b'IMAGE')
        (self.cfg.paths.raw / 'clip.mp4').write_bytes(b'VIDEO')
        post = self.post(content='[Smile] First line\nSecond line',
            media=[{'localPath':'asset.JPG'}, {'localPath':'missing.png'}, {'localPath':'clip.mp4'}],
            comments=[dict(nickname='Reader', content='Comment', refNickname='Author')], likes=['Reader'])
        self.save('old.json', [post])
        latest = copy.deepcopy(post)
        latest['likes'].append('Other')
        self.save('new.json', [latest, self.post('10000000000000000002', content='',
            create_time_str='2031/2/3 10:11:25', media=[{'localPath':'clip.mp4'}])], '2031-02-04T12:00:00')
        written = self.render()
        self.assertEqual(len(written), 2)
        index = self.cfg.paths.processed / 'own/2031/20310203-101112_First line Second li/index.md'
        self.assertIn(index, written)
        body = index.read_text(encoding='utf-8')
        for token in ('First line  \nSecond line', '![图片 1](01.JPG)', '[媒体 2 缺失]',
                      '<video controls src="03.mp4">', '## 点赞 2', 'Reader 回复 Author',
                      '10000000000000000001', 'new.json'):
            self.assertIn(token, body)
        self.assertEqual((index.parent / '01.JPG').read_bytes(), b'IMAGE')
        self.assertFalse((index.parent / '02.png').exists())
        self.assertEqual((index.parent / '03.mp4').read_bytes(), b'VIDEO')
        self.assertTrue(any(p.parent.name.endswith('_视频') for p in written))
        self.assertFalse((self.cfg.paths.processed / 'own/index.md').exists())

    def test_same_post_single_day_and_multi_day_batch_keep_name(self):
        day = self.save('day.json', [self.post(content='A post')])
        first = self.render(day)[0].relative_to(self.cfg.paths.processed)
        self.save('range.json', [self.post(content='A post'), self.post('10000000000000000002',
            create_time_str='2031/2/4 10:11:12', content='A post')])
        self.assertIn(first, [p.relative_to(self.cfg.paths.processed) for p in self.render()])
        self.assertEqual(first.as_posix(), 'own/2031/20310203-101112_A post/index.md')

    def test_collision_hash_stable_order_other_days_and_casefold(self):
        posts = [self.post(content='SAME'), self.post('10000000000000000002', content='same')]
        path = self.save('batch.json', posts)
        export = load_moments_export(path)
        expected = {p['id']: r for r, p, _ in per_post_entries([export], None, 'own')}
        export.posts.reverse()
        export.posts.append(self.post('10000000000000000003', create_time_str='2031/2/4 10:11:12'))
        actual = {p['id']: r for r, p, _ in per_post_entries([export], None, 'own')}
        self.assertTrue(all(actual[k] == v for k, v in expected.items()))
        self.assertEqual(len({str(v).casefold() for v in actual.values()}), 3)
        self.assertTrue(all(len(v.parent.name.rsplit('_', 1)[1]) == 6 for v in expected.values()))

    def test_safe_names_emoji_and_path_limit_before_clear(self):
        self.save('batch.json', [self.post(content=' .CON<>:"/\\|?* [Smile] '+ '😀'*30+' .')])
        path = self.render()[0]
        self.assertFalse(any(c in path.parent.name for c in '<>:"/\\|?*'))
        self.assertEqual(path.parent.name, '20310203-101112_CON '+ '😀'*16)
        long_cfg = replace(self.cfg, paths=replace(self.cfg.paths, processed=self.root/('x'*170)))
        with self.assertRaisesRegex(ValueError, 'MAX_PATH'):
            self.render(cfg=long_cfg)

    def test_daily_bytes_exact_including_duplicates_and_media(self):
        post = self.post(content='Line one\nLine two', likes=['Reader'], media=[{'localPath':'asset.jpg'}])
        (self.cfg.paths.raw / 'asset.jpg').write_bytes(b'IMAGE')
        self.save('a.json', [post])
        self.save('b.json', [post])
        cfg = replace(self.cfg, preprocessing=replace(self.cfg.preprocessing,
            moments=replace(self.cfg.preprocessing.moments, layout='daily')))
        written = self.render(cfg=cfg)
        expected = ('2031-02-03 10:11:12\nAuthor：Line one | Line two\n[图片：media/asset.jpg]\n\n'
                    '2031-02-03 10:11:12\nAuthor：Line one | Line two\n[图片：media/asset.jpg]\n')
        # Path.write_text retains the original platform newline convention.
        import os
        self.assertEqual(written[0].read_bytes(), expected.replace('\n', os.linesep).encode('utf-8'))
        self.assertEqual(written[0].name, '2031-02-03.md')
        self.assertEqual((written[0].parent/'media/asset.jpg').read_bytes(), b'IMAGE')

    def test_invisible_controls_removed_and_emoji_boundary_is_atomic(self):
        # Evidence shape: a newline followed by ZWSP; all controls use escapes.
        woman_technologist = '\U0001f469\u200d\U0001f4bb'
        cases = [
            ('First\n\u200bSecond\ufeff\u200e', 'First Second'),
            ('\u200b . Alpha \u200b Beta . \ufeff', 'Alpha Beta'),
            ('A\u200c\u00ad\u202e\u2066B\u2069', 'AB'),
            ('A\u034f\u115f\u3164\uffa0\u2800B', 'AB'),
            ('A\u200dB\ufe0f\ufe0e', 'AB'),
            ('\u200b\ufeff\u200e', '无正文'),
            ('A\U0001f3f4\U000e0067\U000e0062\U000e0065\U000e006e\U000e0067\U000e007fB', 'AB'),
            ('\ufe0f\u200d' + woman_technologist + '\u200d', woman_technologist),
            ('A' * 18 + woman_technologist + ' tail', 'A' * 18),
            ('A' * 17 + woman_technologist + ' tail', 'A' * 17 + woman_technologist),
            ('A' * 19 + '\u2764\ufe0f', 'A' * 19),
            ('A' * 18 + '\u2764\ufe0f', 'A' * 18 + '\u2764\ufe0f'),
        ]
        for body, expected in cases:
            with self.subTest(body=ascii(body)):
                source = self.save('unicode.json', [self.post(content=body)])
                path = self.render(source)[0]
                summary = path.parent.name.removeprefix('20310203-101112_')
                self.assertEqual(summary, expected)
                self.assertLessEqual(len(summary), 20)
                # Independent oracle for this fixture's only valid ZWJ pair.
                for index, char in enumerate(summary):
                    if unicodedata.category(char) == 'Cf':
                        self.assertEqual(char, '\u200d')
                        self.assertGreater(index, 0)
                        self.assertLess(index + 1, len(summary))
                        self.assertEqual(summary[index - 1:index + 2], woman_technologist)
                self.assertFalse(summary.endswith(('\u200d',)))
                self.assertIn(body.replace('\n', '  \n'), path.read_text(encoding='utf-8'))

    def test_other_emoji_components_and_selectors_are_not_split(self):
        family = '\U0001f468\u200d\U0001f469\u200d\U0001f467\u200d\U0001f466'
        emojis = [family, '\U0001f469\U0001f3fd\u200d\U0001f4bb',
                  '\U0001f3f3\ufe0f\u200d\U0001f308', '\U0001f1fa\U0001f1f8',
                  '1\ufe0f\u20e3', '\U0001f44d\U0001f3fd']
        for emoji in emojis:
            for available in (len(emoji) - 1, len(emoji)):
                prefix = 'A' * (20 - available)
                with self.subTest(emoji=ascii(emoji), available=available):
                    source = self.save('emoji.json', [self.post(content=prefix + emoji)])
                    summary = self.render(source)[0].parent.name.removeprefix('20310203-101112_')
                    self.assertEqual(summary, prefix + (emoji if available == len(emoji) else ''))
        # A visible non-emoji card symbol must not license a ZWJ.
        source = self.save('emoji.json', [self.post(content='\U0001f0a1\u200d\U0001f0a1')])
        self.assertNotIn('\u200d', self.render(source)[0].parent.name)

    def test_bprime_protects_whole_bundle_and_introduces_missing_bundle(self):
        post = self.post(content='Held', media=[{'localPath':'asset.jpg'}])
        (self.cfg.paths.raw/'asset.jpg').write_bytes(b'NEW')
        source = self.save('held.json', [post])
        relative = self.render()[0].relative_to(self.cfg.paths.processed)
        cfg = replace(self.cfg, daily_export=replace(self.cfg.daily_export, self_moments_usernames=['wxid_author'],
            target_usernames=[], target_processed_subroot='own'))
        # Render the real configured self root, rather than guessing production mappings.
        actual = archive_moments_for(['wxid_author'], config=cfg, subroot='朋友圈_自己')[0]
        relative = actual.relative_to(cfg.paths.processed)
        destination = cfg.paths.archived/'processed'
        old = destination/relative
        old.parent.mkdir(parents=True)
        old.write_bytes(b'OLD')
        plan = plan_processed_merge(cfg.paths.processed, destination, retained_sources=[source], config=cfg)
        self.assertIn(relative, plan.skipped_multi)
        self.assertIn(relative.parent/'01.jpg', plan.skipped_multi)
        old.unlink()
        old.parent.rmdir()
        plan = plan_processed_merge(cfg.paths.processed, destination, retained_sources=[source], config=cfg)
        self.assertIn(relative, plan.introduced_multi)
        self.assertIn(relative.parent/'01.jpg', plan.introduced_multi)

    def test_existing_raw_default_empty_has_no_moments_placeholder(self):
        self.save('empty.json', [])
        with redirect_stdout(io.StringIO()):
            result = process_existing_raw(self.cfg, day='2031-02-03', skip_voice_fallback=True)
        self.assertEqual(result.self_moment_files, [])
        self.assertEqual(result.sidecar_moment_files, [])

    def test_rotation_collision_batch_includes_ready_inputs_after_raw_moves(self):
        post = self.post(content='Same', media=[{'localPath':'asset.jpg'}])
        (self.cfg.paths.raw/'asset.jpg').write_bytes(b'NEW')
        name = '朋友圈导出_20310203_abcdef12.json'
        held = self.save(name, [post])
        other = self.post('10000000000000000002', content='Same')
        self.save('ready.json', [other])
        self.save(name, [post, self.post('10000000000000000003', content='Archived extra')],
                  root=self.cfg.paths.archived/'raw')
        actual = archive_moments_for(['wxid_author'], config=self.cfg, subroot='朋友圈_自己')
        held_index = next(p for p in actual if '10000000000000000001' in p.read_text(encoding='utf-8'))
        relative = held_index.relative_to(self.cfg.paths.processed)
        destination = self.cfg.paths.archived/'processed'/relative
        destination.parent.mkdir(parents=True)
        destination.write_bytes(b'OLD INDEX')
        image = destination.parent/'01.jpg'
        image.write_bytes(b'OLD IMAGE')
        with redirect_stdout(io.StringIO()):
            rotation = rotate_export_workspace(self.cfg)
        self.assertTrue(rotation.retained_sources)
        self.assertEqual(destination.read_bytes(), b'OLD INDEX')
        self.assertEqual(image.read_bytes(), b'OLD IMAGE')
        self.assertTrue(held_index.exists())
        self.assertTrue((held_index.parent/'01.jpg').exists())
        ready = next(p for p in actual if p != held_index)
        self.assertFalse(ready.exists())
        self.assertTrue((self.cfg.paths.archived/'processed'/ready.relative_to(self.cfg.paths.processed)).exists())

    def test_target_bundle_protection_and_latest_snapshot_are_order_independent(self):
        old = self.post(content='Snapshot')
        old['username'] = 'wxid_target'
        source = self.save('old.json', [old])
        new = copy.deepcopy(old)
        new['likes'] = ['New reader']
        newer = self.save('new.json', [new], exported='2031-02-04T00:00:00')
        exports = [load_moments_export(p) for p in (source, newer)]
        forward = per_post_entries(exports, ['wxid_target'], '_targets/moments')
        backward = per_post_entries(exports[::-1], ['wxid_target'], '_targets/moments')
        self.assertEqual(forward, backward)
        self.assertEqual(forward[0][1]['likes'], ['New reader'])
        actual = archive_moments_for(['wxid_target'], config=self.cfg, subroot='_targets/moments')[0]
        relative = actual.relative_to(self.cfg.paths.processed)
        destination = self.cfg.paths.archived/'processed'
        (destination/relative).parent.mkdir(parents=True)
        (destination/relative).write_bytes(b'FULL')
        plan = plan_processed_merge(self.cfg.paths.processed, destination, retained_sources=[source], config=self.cfg)
        self.assertIn(relative, plan.skipped_multi)

    def test_share_url_never_rendered(self):
        post = self.post(content='Shared title')
        post.update(type=5, media=[{'url':'https://example.invalid/private?token=secret', 'thumb':'preview'}])
        self.save('share.json', [post])
        text = self.render()[0].read_text(encoding='utf-8')
        self.assertIn('[分享链接]', text)
        self.assertNotIn('token=secret', text)

    def test_multiline_body_uses_invisible_hardbreaks_and_literal_block_markers(self):
        body = '# First\n1. Second\n\u200b\n- Third\n> Fourth\n\n<div>\n`code`\n**bold**\n---\n===\n    indented\nlast\\'
        self.save('lines.json', [self.post(content=body)])
        text = self.render()[0].read_text(encoding='utf-8')
        expected = ('\u200b# First  \n\u200b1. Second  \n\u200b  \n\u200b- Third  \n'
                    '&gt; Fourth  \n\u200b  \n&lt;div&gt;  \n\\`code\\`  \n'
                    '\\*\\*bold\\*\\*  \n\u200b---  \n\u200b===  \n\u200b    indented  \nlast\\\\')
        self.assertIn('\n\n' + expected + '\n\n## 评论 0', text)
        self.assertNotIn('<br', text)

    def test_share_media_and_missing_downloads_are_distinct(self):
        cases = [
            (5, {'url':'https://example.invalid/watch?token=hidden', 'thumb':'preview'}, '[分享链接]'),
            (42, {'url':'https://example.invalid/song?token=hidden'}, '[分享链接]'),
            (28, {'url':'https://example.invalid/channel?token=hidden'}, '[分享链接]'),
            (1, {'url':'https://example.invalid/image.jpg?token=hidden'}, '[媒体 1 缺失]'),
            (15, {'url':'https://example.invalid/video.mp4?token=hidden', 'localPath':'missing.mp4'}, '[媒体 1 缺失]'),
            (5, {'url':'https://example.invalid/watch?token=hidden', 'localPath':'missing.jpg'}, '[媒体 1 缺失]'),
            (5, {'url':'https://example.invalid/watch?token=hidden', 'source':'expected.jpg'}, '[媒体 1 缺失]'),
            (5, {'thumb':'preview'}, '[媒体 1 缺失]'),
        ]
        for typ, media, placeholder in cases:
            with self.subTest(typ=typ, fields=tuple(media)):
                post = self.post(content='A shared item', media=[media])
                post['type'] = typ
                source = self.save('placeholder.json', [post])
                text = self.render(source)[0].read_text(encoding='utf-8')
                self.assertIn(placeholder, text)
                other = '[媒体 1 缺失]' if placeholder == '[分享链接]' else '[分享链接]'
                self.assertNotIn(other, text)
                self.assertNotIn('token=hidden', text)

    def test_existing_raw_and_daily_runner_both_render_self_and_target(self):
        def populate(*args):
            target = self.post('10000000000000000002', content='Target post')
            target['username'], target['nickname'] = 'wxid_target', 'Target'
            self.save('both.json', [self.post(content='Own post'), target])
        populate()
        with redirect_stdout(io.StringIO()):
            result = process_existing_raw(self.cfg, day='2031-02-03', skip_voice_fallback=True)
        self.assertEqual(len(result.self_moment_files), 1)
        self.assertEqual(len(result.sidecar_moment_files), 1)
        backend = FakeBackend(export_moments_action=populate)
        deps = DailyExportDeps(backend=backend, wait_for_raw_exports_stable=lambda *a, **kw: None)
        with redirect_stdout(io.StringIO()):
            result = run_daily_export(self.cfg, day=date(2031, 2, 3), deps=deps)
        self.assertEqual(len(result.self_moment_files), 1)
        self.assertEqual(len(result.sidecar_moment_files), 1)
        for p in result.self_moment_files + result.sidecar_moment_files:
            self.assertEqual(p.name, 'index.md')

    def test_vision_receives_local_images_never_video_or_missing(self):
        from PIL import Image
        from wechat_diary_core.preprocessing.vision_transport import VisionResponse
        from test_vision_contract import response
        Image.new('RGB', (100, 100)).save(self.cfg.paths.raw/'asset.jpg')
        # Valid image bytes with video suffix must still be excluded.
        (self.cfg.paths.raw/'clip.mp4').write_bytes((self.cfg.paths.raw/'asset.jpg').read_bytes())
        self.save('post.json', [self.post(content='Image context', media=[{'localPath':'asset.jpg'},
            {'localPath':'absent.jpg'}, {'localPath':'clip.mp4'}])])
        cfg = replace(self.cfg, preprocessing=replace(self.cfg.preprocessing,
            image_vision=replace(self.cfg.preprocessing.image_vision, enabled=True),
            image_label=replace(self.cfg.preprocessing.image_label, enabled=False)))
        calls = []
        class Describer:
            def request(self, paths, context_text, *args, **kwargs):
                calls.append((paths, context_text))
                return VisionResponse(response(1, gist='Synthetic visual'))
        written = self.render(cfg=cfg, vision_describer=Describer())
        self.assertEqual(len(calls), 1)
        self.assertEqual(len(calls[0][0]), 1)
        self.assertEqual(Path(calls[0][0][0]).name, '01.jpg')
        self.assertIn('Image context', calls[0][1])
        self.assertIn('Synthetic visual', written[0].read_text(encoding='utf-8'))

    def test_invalid_layout_is_rejected(self):
        with self.config_path.open('a', encoding='utf-8') as stream:
            stream.write('\n[preprocessing.moments]\nlayout="invalid"\n')
        with self.assertRaisesRegex(ValueError, 'moments.layout'):
            load_config(self.config_path)

    # Live Photo shapes observed in real exports (names anonymised):
    # canonical raw  -> media[i].localPath '_media/images/<hh>/<md5>.jpg'
    #                   + media[i].livePhoto.localPath '_media/videos/<hh>/<md5>.mp4'
    # older GUI json -> no livePhoto key; 'media/<id>_<n>_live.mp4' sits beside the still
    # newer GUI json -> livePhoto.localPath 'media/<id>_<n>_live.mp4'
    def _cas(self, media_class, digest, payload, suffix):
        path = self.cfg.paths.raw / '_media' / media_class / digest[:2] / f'{digest}{suffix}'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        return path.relative_to(self.cfg.paths.raw).as_posix()

    def test_live_photo_canonical_pairs_motion_with_still_and_marks_missing(self):
        from PIL import Image
        from wechat_diary_core.preprocessing.vision_transport import VisionResponse
        from test_vision_contract import response
        stills = []
        for n, digest in enumerate(('58aa', '61bb', '7fcc')):
            stills.append(self._cas('images', digest * 8, b'', '.jpg'))
            Image.new('RGB', (100 + n, 100)).save(self.cfg.paths.raw / stills[-1])
        motion = self._cas('videos', 'cfdd' * 8, b'LIVE-MOTION', '.mp4')
        self.save('朋友圈导出_区间_20310101-20310203_abcd1234.json', [self.post(content='Live set', media=[
            {'url': 'https://example.invalid/a', 'localPath': stills[0], 'livePhoto': {'localPath': motion}},
            {'url': 'https://example.invalid/b', 'localPath': stills[1]},
            # Declared Live Photo whose motion half was never decrypted: URL only.
            {'url': 'https://example.invalid/c', 'localPath': stills[2],
             'livePhoto': {'url': 'https://example.invalid/c-live'}},
        ])])
        cfg = replace(self.cfg, preprocessing=replace(self.cfg.preprocessing,
            image_vision=replace(self.cfg.preprocessing.image_vision, enabled=True),
            image_label=replace(self.cfg.preprocessing.image_label, enabled=False)))
        sent = []
        class Describer:
            def request(self, paths, context_text, *args, **kwargs):
                sent.extend(Path(p).name for p in paths)
                return VisionResponse(response(len(paths), gist='Synthetic visual'))
        index = self.render(cfg=cfg, vision_describer=Describer())[0]
        folder = index.parent
        self.assertEqual(sorted(p.name for p in folder.iterdir()),
                         ['01.jpg', '01_live.mp4', '02.jpg', '03.jpg', 'index.md'])
        self.assertEqual((folder / '01_live.mp4').read_bytes(), b'LIVE-MOTION')
        body = index.read_text(encoding='utf-8')
        live_tag = '<video controls src="01_live.mp4" title="实况 1"></video>'
        self.assertIn(live_tag, body)
        self.assertLess(body.index('![图片 1](01.jpg)'), body.index(live_tag))
        self.assertLess(body.index(live_tag), body.index('![图片 2](02.jpg)'))
        self.assertIn('[实况 3 视频缺失]', body)
        self.assertNotIn('实况 2', body)
        self.assertNotIn('example.invalid', body)
        self.assertTrue(sent)
        self.assertFalse([name for name in sent if 'live' in name or not name.endswith('.jpg')])

    def test_live_photo_older_gui_sibling_without_key_is_kept(self):
        media = self.cfg.paths.raw / 'media'
        media.mkdir()
        stem = '10000000000000000077'
        for n in range(2):
            (media / f'{stem}_{n}.jpg').write_bytes(f'STILL{n}'.encode())
        (media / f'{stem}_1_live.mp4').write_bytes(b'MOTION1')
        self.save('朋友圈导出_2031-02-03T12-00-00.json', [self.post(pid=stem, content='Gui set',
            media=[{'url': 'u0', 'thumb': 't0', 'localPath': f'media/{stem}_0.jpg'},
                   {'url': 'u1', 'thumb': 't1', 'localPath': f'media/{stem}_1.jpg'}])])
        index = self.render()[0]
        self.assertEqual(sorted(p.name for p in index.parent.iterdir()),
                         ['01.jpg', '02.jpg', '02_live.mp4', 'index.md'])
        self.assertEqual((index.parent / '02_live.mp4').read_bytes(), b'MOTION1')
        body = index.read_text(encoding='utf-8')
        self.assertIn('<video controls src="02_live.mp4" title="实况 2"></video>', body)
        self.assertNotIn('实况 1', body)

    def test_live_photo_newer_gui_declared_reference(self):
        media = self.cfg.paths.raw / 'media'
        media.mkdir()
        stem = '10000000000000000088'
        (media / f'{stem}_0.jpg').write_bytes(b'STILL')
        (media / f'{stem}_0_live.mp4').write_bytes(b'MOTION')
        path = self.cfg.paths.raw / '朋友圈导出_2031-02-03T12-00-00.json'
        path.write_text(json.dumps(dict(format='weflow-sns', schemaVersion=2,
            mediaSelection=dict(images=True, videos=True, livePhotos=True),
            exportTime='2031-02-03T12:00:00', totalPosts=1, filters=dict(usernames=['wxid_author']),
            posts=[self.post(pid=stem, content='Declared live', media=[{'url': 'u', 'thumb': 't',
                'localPath': f'media/{stem}_0.jpg', 'livePhoto': {'localPath': f'media/{stem}_0_live.mp4'}}])])),
            encoding='utf-8')
        index = self.render()[0]
        self.assertEqual((index.parent / '01_live.mp4').read_bytes(), b'MOTION')
        self.assertIn('<video controls src="01_live.mp4" title="实况 1"></video>',
                      index.read_text(encoding='utf-8'))

    def test_live_photo_name_counts_toward_path_limit_before_clear(self):
        still = self._cas('images', 'ab' * 16, b'STILL', '.jpg')
        motion = self._cas('videos', 'cd' * 16, b'MOTION', '.mp4')
        self.save('live.json', [self.post(content='Live', media=[
            {'localPath': still, 'livePhoto': {'localPath': motion}}])])
        # Pad the processed root so only '01_live.mp4' reaches 260 UTF-16 units.
        folder_tail = Path('own/2031/20310203-101112_Live')
        base = self.root / 'p'
        pad = 260 - len(str((base / folder_tail / '01_live.mp4').absolute()))
        processed = self.root / ('p' + 'x' * pad)
        folder = processed / folder_tail
        self.assertEqual(len(str((folder / '01_live.mp4').absolute())), 260)
        self.assertLess(len(str((folder / 'index.md').absolute())), 260)
        cfg = replace(self.cfg, paths=replace(self.cfg.paths, processed=processed))
        with self.assertRaisesRegex(ValueError, 'MAX_PATH'):
            self.render(cfg=cfg)
        self.assertFalse(processed.exists())
