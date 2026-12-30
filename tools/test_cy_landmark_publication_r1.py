"""Offline publication-boundary acceptance of the stricter photo-only policy."""
import asyncio
import json
import os
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch, AsyncMock
from types import SimpleNamespace
from datetime import date

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))

import safe_test_post as safe
import post_common
import send_weekly_forecast as weekly
from test_cy_cycle_date import Harness, Clock, local, PRIMARY_ARGV, RECOVERY_ARGV, RECOVERY_1645
from test_cy_weekly_akamas_archive import ArchiveNative  # canonical PR-check coverage


class LandmarkPolicy(unittest.TestCase):
    def test_existing_assets_do_not_supply_documentary_provenance(self):
        manifest=json.loads((ROOT/'assets/weekly/cy/manifest.json').read_text())
        self.assertTrue(all('synthetic' in row['asset_origin'] for row in manifest['variants'].values()))
        art=json.loads((ROOT/'assets/weekly/cy/architecture/manifest.json').read_text())
        self.assertTrue(all(row['approved'] is False for row in art['assets']))
        old=json.loads((ROOT/'assets/weekly/cy/legacy_architecture/manifest.json').read_text())
        self.assertIn('AI-generated',old['origin'])
        atlas=json.loads((ROOT/'assets/fallback/cy/manifest.json').read_text())
        self.assertNotIn('license',atlas)

    def test_weekly_flags_text_receipt_snapshot_no_photo_or_renderer(self):
        for flag in ('0','1'):
            for ack in (None,False,True,0,'23',23):
                with self.subTest(flag=flag,ack=ack), patch.dict(os.environ, {'TELEGRAM_TOKEN':'fixture','WEEKLY_PHOTO_COVER_ENABLED':flag}):
                    bot=SimpleNamespace(send_message=AsyncMock(return_value=SimpleNamespace(message_id=ack)),
                                        send_photo=AsyncMock(side_effect=AssertionError('unqualified photo')))
                    with patch('telegram.Bot',return_value=bot), patch.object(weekly,'render_weekly_cover',side_effect=AssertionError('legacy renderer')), patch.object(weekly,'write_snapshot_atomic') as snapshot, patch.object(weekly,'finalize_snapshot',return_value={'positive_ack':ack}):
                        got=asyncio.run(weekly._send('Полный прогноз и предупреждения', '777', date(2026,12,28),snapshot_candidate={},production_snapshot_out=Path('fixture'),production_chat_id='777'))
                    self.assertEqual(got,23 if type(ack) is int and ack>0 else None)
                    self.assertEqual(snapshot.call_count,1 if got else 0)
                    bot.send_photo.assert_not_awaited()
                    self.assertEqual(bot.send_message.await_args.kwargs['text'],'Полный прогноз и предупреждения')

    def test_weekly_qualified_transport_requires_caption_and_positive_ack(self):
        # Synthetic transport fixture, NOT a qualified real picture or weather.
        # The real qualification function above is deliberately tested without
        # injection and returns no cover on current catalogs.
        from PIL import Image
        with tempfile.TemporaryDirectory() as td:
            image=Path(td)/'fixture.png';Image.new('RGB',(1080,1350)).save(image)
            for caption in (None,'', 'x'*1025, 'Synthetic fixture — credit included'):
                with self.subTest(caption=caption), patch.dict(os.environ, {'TELEGRAM_TOKEN':'fixture'}):
                    bot=SimpleNamespace(send_message=AsyncMock(return_value=SimpleNamespace(message_id=23)),
                                        send_photo=AsyncMock(return_value=SimpleNamespace(message_id=24)))
                    cover={'path':str(image),'publication_caption':caption,'renderer_version':'synthetic_test_fixture'}
                    with patch('telegram.Bot',return_value=bot),patch.object(weekly,'_render_qualified_weekly_publication_cover',return_value=cover):
                        got=asyncio.run(weekly._send('text','777',date(2026,12,28)))
                    self.assertEqual(got,23)
                    self.assertEqual(bot.send_photo.await_count,1 if caption and len(caption)<=1024 else 0)
                    if bot.send_photo.await_count:
                        self.assertEqual(bot.send_photo.await_args.kwargs['caption'],caption)

    def test_weekly_ambiguous_text_no_image_or_retry(self):
        with patch.dict(os.environ,{'TELEGRAM_TOKEN':'fixture','WEEKLY_PHOTO_COVER_ENABLED':'1'}):
            bot=SimpleNamespace(send_message=AsyncMock(side_effect=TimeoutError),send_photo=AsyncMock())
            with patch('telegram.Bot',return_value=bot):
                with self.assertRaises(TimeoutError):
                    asyncio.run(weekly._send('text','777',date(2026,12,28)))
            bot.send_message.assert_awaited_once()
            bot.send_photo.assert_not_awaited()

    def test_legacy_daily_flag_on_never_generates_or_sends_unqualified_photo(self):
        for mode in ('morning','evening'):
            with patch.dict(os.environ,{'CY_IMG_ENABLED':'1'}), patch.object(post_common,'build_message',return_value='Full warning text'), patch.object(post_common,'generate_astro_image',side_effect=AssertionError('provider')):
                bot=SimpleNamespace(send_message=AsyncMock(),send_photo=AsyncMock())
                asyncio.run(post_common.send_common_post(bot,777,'Кипр','sea',{},'other',{},'Asia/Nicosia',mode))
                bot.send_photo.assert_not_awaited()
                self.assertEqual(bot.send_message.await_args.kwargs['text'],'Full warning text')

    def test_native_daily_evening_and_image_recovery_no_provider(self):
        with tempfile.TemporaryDirectory() as td:
            clock=Clock(local(2026,10,12,16,5))
            with Harness(Path(td),clock,historical_visual_fixture=False) as h, patch.object(safe,'_build_safe_test_image',side_effect=AssertionError('unqualified route')):
                result=h.run(PRIMARY_ARGV)
                self.assertEqual(result['code'],0,result['stdout'][-2000:])
                self.assertEqual(result['photos'],[])
                self.assertEqual(len(result['messages']),1)
                self.assertIn('skipped_no_compatible_fallback',result['stdout'])
                self.assertTrue(h.receipts('text'))
                self.assertEqual(h.receipts('image'),{})
                clock.set(local(2026,10,12,17,5))
                recovery=h.run(RECOVERY_ARGV,schedule=RECOVERY_1645)
                self.assertEqual(recovery['code'],0,recovery['stdout'][-2000:])
                self.assertEqual(recovery['photos'],[])
                self.assertEqual(len(recovery['messages']),1)
                self.assertEqual(h.receipts('image'),{})

    def test_native_scheduled_morning_text_receipt_dedup_and_recovery(self):
        import cy_morning_cycle as cycle
        with tempfile.TemporaryDirectory() as td:
            clock=Clock(local(2026,12,27,11,53))
            with Harness(Path(td),clock,historical_visual_fixture=False) as h, patch.object(safe,'_build_safe_test_image',side_effect=AssertionError('unqualified route')), patch.object(cycle,'local_now',side_effect=lambda now=None: clock() if now is None else now.astimezone(cycle.TZ)):
                args=['safe_test_post.py','--mode','morning','--chat-id','777','--send','--no-test-label','--generate-image','--send-image-to-chat']
                env={cycle.ANCHOR:'2026-12-27',cycle.ANCHOR_SCHEDULE:'10 5 * * *'}
                first=h.run(args,schedule='10 5 * * *',anchor=False,extra_env=env)
                self.assertEqual(first['code'],0,first['stdout'][-2000:])
                self.assertEqual(len(first['messages']),1)
                self.assertEqual(first['photos'],[])
                self.assertTrue(h.receipts('text'))
                duplicate=h.run(args,schedule='45 9 * * *',anchor=False,extra_env={**env,cycle.ANCHOR_SCHEDULE:'45 9 * * *'})
                self.assertEqual(duplicate['code'],0,duplicate['stdout'][-2000:])
                self.assertEqual(len(duplicate['messages']),1)
                clock.set(local(2026,12,27,12,10))
                recovery=['safe_test_post.py','--mode','morning','--chat-id','777','--generate-image','--send-image-to-chat','--image-only-recovery']
                result=h.run(recovery,schedule='5 12 * * *',anchor=False,extra_env={**env,cycle.ANCHOR_SCHEDULE:'5 12 * * *'})
                self.assertEqual(result['code'],0,result['stdout'][-2000:])
                self.assertEqual(len(result['messages']),1)
                self.assertEqual(result['photos'],[])
                self.assertEqual(h.receipts('image'),{})
                for key in (cycle.ANCHOR,cycle.ANCHOR_SCHEDULE):
                    os.environ.pop(key,None)

    def test_native_manual_morning_override_never_generates_unqualified_photo(self):
        with tempfile.TemporaryDirectory() as td:
            clock=Clock(local(2026,10,12,10,0))
            with Harness(Path(td),clock,historical_visual_fixture=False) as h, patch.object(safe,'_build_safe_test_image',side_effect=AssertionError('unqualified route')):
                args=['safe_test_post.py','--mode','morning','--date','2026-10-12','--chat-id','777','--send','--no-test-label','--generate-image','--send-image-to-chat']
                result=h.run(args,event='workflow_dispatch',schedule='',anchor=False)
                self.assertEqual(result['code'],0,result['stdout'][-2000:])
                self.assertEqual(len(result['messages']),1)
                self.assertEqual(result['photos'],[])
                self.assertIn('skipped_no_compatible_fallback',result['stdout'])


if __name__=='__main__':
    unittest.main(verbosity=2)
