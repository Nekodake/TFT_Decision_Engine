from types import SimpleNamespace
from unittest.mock import patch
import hashlib
import cv2
import numpy as np
import pytest
from PIL import Image, ImageDraw, ImageFont
from pathlib import Path
from tft_assistant.data import DataStore
from tft_assistant.board_scanner import FastBoardScanner, _shop_reading
from tft_assistant.augment_pillar import _crop_glyph_square


@pytest.fixture
def scanner(monkeypatch):
    monkeypatch.setenv('TDE_TW', '1')
    return FastBoardScanner(DataStore().load())


def test_yone_both_scans(scanner):
    image = Image.new('RGB', (2560,1440), 'white')
    batch = SimpleNamespace(txts=['狂凝', '牙凝', '狡凝', '凝', '阿璃'], scores=[.62,.55,.71,.99,.71])
    crops = {f'shop_{i+1}': None for i in range(5)}
    expected = ['DA_Yone19'] * 3 + [None, None]
    with patch.object(scanner, '_recognize', return_value=batch), patch('tft_assistant.board_scanner._text_crops',return_value=crops):
        assert scanner.scan_shop_only(image)['shop_units'] == expected
        assert scanner._read_text(image)['shop_units'] == expected
    assert _shop_reading('狂凝', .54, scanner.catalog) is None
    assert _shop_reading('阿璃', .72, scanner.catalog) == 'DA_19_Ahri'


@pytest.mark.parametrize('font_name', ['msjhbd', 'msyhbd'])
def test_yone_fonts(scanner, font_name):
    path = Path('C:/Windows/Fonts') / (font_name + '.ttc')
    if not path.exists():
        pytest.skip('Windows Chinese font required')
    image = Image.new('RGB', (2560,1440), '#132335')
    draw = ImageDraw.Draw(image)
    for i in range(5):
        draw.text((646+268*i,1409), '犽凝', font=ImageFont.truetype(str(path),20+i*2),fill='white',anchor='lm')
    assert scanner.scan_shop_only(image)['shop_units'] == ['DA_Yone19']*5
    assert scanner._read_text(image)['shop_units'] == ['DA_Yone19']*5


@pytest.mark.parametrize('stage,choices,expected', [
    ('3-2', ['DA_SpreadingRootsPlus','DA_CyberneticImplants_Gold','DA_HealingOrbsII'], 'DA_SpreadingRootsPlus'),
    ('4-2', ['DA_GildedSteel','DA_GlassCannon_Gold','DA_ArcaneViktory'], 'DA_ArcaneViktory'),
])
def test_offer_icon_scales(scanner, stage, choices, expected):
    pillar = scanner.pillar
    path = pillar._loaded_dir / (hashlib.sha256(expected.encode()).hexdigest()[:20]+'.png')
    if not path.is_file():
        pytest.skip('Requires cached game icons')
    with Image.open(path) as icon:
        rgb = np.asarray(icon.convert('RGB'))
    for scale in (0,.04,.08,.12,.16,.19):
        crop = cv2.resize(_crop_glyph_square(rgb,scale),(38,38),interpolation=cv2.INTER_AREA)
        result = pillar.match_patch(crop, prefer_ids=set(choices), stage=stage,slot_idx=int(stage[0])-2)
        assert result['id'] == expected
    assert pillar.match_patch(np.zeros((38,38,3),dtype=np.uint8), prefer_ids=set(choices))['id'] is None
