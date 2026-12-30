"""Offline-only archival-photo native weekly acceptance; synthetic weather, no provider or Telegram."""
import asyncio
from datetime import date, timedelta
from pathlib import Path
import tempfile
import os
import sys
import unittest
from unittest.mock import patch, AsyncMock
from types import SimpleNamespace
from copy import deepcopy
import json

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT/'tools'))
import send_weekly_forecast as weekly
import weekly_architecture_cover_cy as cover
from test_cyprus_weekly_architecture_r12 import SAFE, verified_weather
from PIL import Image

START = date(2027, 1, 4)
TEXT = SAFE.replace("02–08 ноября", "04–10 января").replace("20–26°C; переменная облачность", "12–18°C; переменная облачность").replace("23–24°C", "17–18°C")

def weather(start=START, code=1):
    out = verified_weather(code)
    days = [(start+timedelta(days=i)).isoformat() for i in range(7)]
    for item in out.values():
        item['daily']['time']=days[:]
        item['daily']['temperature_2m_max']=[18.0]*7
        item['_weekly_meta'].update(requested_start=days[0],requested_end=days[-1], returned_dates=days[:])
    return out


class ArchiveNative(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.path=Path(self.temp.name)/'preview.png'
        self.flag=patch.dict(os.environ, {'WEEKLY_PHOTO_COVER_ENABLED':'1','TELEGRAM_TOKEN':'synthetic'})
        self.flag.start()
        self.addCleanup(self.flag.stop)
        self.addCleanup(self.temp.cleanup)

    def render(self, text=TEXT, wx=None, start=START):
        return weekly._render_qualified_weekly_publication_cover(text,start=start,output_path=self.path,trusted_weather=wx)

    def test_explicit_archive_photo_and_caption(self):
        got=self.render(wx=weather())
        self.assertIsNotNone(got)
        self.assertEqual(got['landmark'],'akamas_winter')
        self.assertEqual(got['temperature'],'12–18°C')
        self.assertEqual(got['marine_observation'],'17–18°C')
        self.assertTrue(got['photo_is_illustration'])
        self.assertEqual(got['visual_weather_assertion'],'none')
        self.assertFalse(got['warning_text_changed'])
        self.assertIn('не снимок прогнозируемой погоды',got['publication_caption'])
        self.assertIn('Michal Klajban',got['publication_caption'])
        self.assertIn('CC BY-SA 4.0',got['publication_caption'])
        self.assertIn('http',got['publication_caption'])
        self.assertLessEqual(len(got['publication_caption'].encode('utf-16-le'))//2,1024)
        with Image.open(got['path']) as im:
            self.assertEqual(im.size,(1080,1350))
            self.assertEqual(im.info['archive_photo'],'True')
            self.assertEqual(im.info['photo_author'],'Michal Klajban')
            self.assertEqual(im.info['photo_license'],'CC BY-SA 4.0')
        preview=os.environ.get('AKAMAS_SYNTHETIC_PREVIEW')
        if preview:
            from shutil import copyfile
            copyfile(got['path'],preview)

    def test_weather_neutral_overcast_clear_mixed_without_location_specific_match(self):
        for code, text in [(0,TEXT.replace('переменная облачность','ясно')),(3,TEXT.replace('переменная облачность','пасмурно'))]:
            with self.subTest(code=code):
                self.assertIsNotNone(self.render(text,weather(code=code)))
        wx=weather();next(iter(wx.values()))['daily']['weather_code'][2]=3
        self.assertIsNotNone(self.render(TEXT,wx))

    def test_hazards_missing_data_and_warning(self):
        for code in (45,61,71,95):
            with self.subTest(code=code):
                self.assertIsNone(self.render(TEXT,weather(code=code)))
        for hazard,value in [('wind_gusts_10m_max',10),('uv_index_max',6),('precipitation_probability_max',40),('precipitation_sum',1)]:
            wx=weather();next(iter(wx.values()))['daily'][hazard][0]=value
            with self.subTest(hazard=hazard): self.assertIsNone(self.render(TEXT,wx))
        self.assertIsNone(self.render())
        self.assertIsNone(self.render(TEXT+'\n⚠️ Официальное предупреждение.',weather()))
        self.assertIsNone(self.render(TEXT.replace('12–18°C; переменная облачность','Прогноз не подтверждён.'),weather()))

    def test_wrong_season_and_consecutive_week(self):
        for start in (date(2027,7,5),START+timedelta(days=7)):
            with self.subTest(start=start):
                self.assertIsNone(self.render(TEXT,weather(start),start))

    def test_flag_off_and_tampered_asset(self):
        with patch.dict(os.environ,{'WEEKLY_PHOTO_COVER_ENABLED':'0'}):
            self.assertIsNone(self.render(wx=weather()))
        manifest=json.loads(cover.ARCHIVE_MANIFEST.read_text())
        manifest['assets'][0]['sha256']='0'*64
        tampered=Path(self.temp.name)/'tampered.json'
        tampered.write_text(json.dumps(manifest))
        with patch.object(cover,'ARCHIVE_MANIFEST',tampered):
            self.assertIsNone(self.render(wx=weather()))

    def test_native_send_text_first_then_one_photo_and_no_legacy(self):
        history=[]
        async def message(**kwargs):
            history.append(('text',kwargs['text'])); return SimpleNamespace(message_id=23)
        async def photo(**kwargs):
            history.append(('photo',kwargs['caption'])); return SimpleNamespace(message_id=24)
        bot=SimpleNamespace(send_message=AsyncMock(side_effect=message),send_photo=AsyncMock(side_effect=photo))
        before=Path.cwd()
        try:
            os.chdir(self.temp.name)
            with patch('telegram.Bot',return_value=bot),patch.object(weekly,'render_weekly_cover',side_effect=AssertionError('legacy')):
                result=asyncio.run(weekly._send(TEXT,'777',START,trusted_weather=weather()))
        finally: os.chdir(before)
        self.assertEqual(result,23)
        self.assertEqual([x[0] for x in history],['text','photo'])
        self.assertEqual(history[0][1],TEXT)
        self.assertIn('Michal Klajban',history[1][1])
        bot.send_photo.assert_awaited_once()

if __name__=='__main__': unittest.main(verbosity=2)
