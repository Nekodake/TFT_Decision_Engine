import pytest
from tft_assistant.data import DataStore
from tft_assistant.capture import Window, resolve_target
from tft_assistant.board_scanner import FastBoardScanner, _resolve_shop_champion, _resolve_augment_ocr_detailed

@pytest.fixture
def catalog(monkeypatch):
    monkeypatch.setenv('TDE_TW', '1')
    return DataStore().load()


def test_tw(catalog):
    assert catalog.resolve('阿璃', 'champions') == 'DA_19_Ahri'
    assert catalog.resolve('亚历斯塔', 'champions') == catalog.resolve('亞歷斯塔', 'champions') is not None
    assert _resolve_shop_champion('阿卡莉', catalog) == 'DA_AkaliKDA19'
    assert catalog.resolve('適性神盔', 'items')
    assert catalog.resolve('鄉村音樂', 'traits')
    assert _resolve_augment_ocr_detailed('衡量價值', .99, catalog)[0] == catalog.resolve('衡量價值', 'augments') is not None
    assert _resolve_augment_ocr_detailed('盲盒', .99, catalog)[0] is None


def test_window():
    old = Window(1, 'TFT', 3840, 2160, True)
    other = Window(2, 'TFT', 3840, 2160)
    new = Window(3, '聯盟戰棋', 3840, 2160, True)
    assert resolve_target(old, [other, new], 2) == new
    assert resolve_target(old, [other], 2) is None


def test_4k_shop(catalog):
    from PIL import Image, ImageDraw, ImageFont
    from pathlib import Path
    path = Path('C:/Windows/Fonts/msjhbd.ttc')
    if not path.exists():
        pytest.skip('Windows Chinese font unavailable')
    frame = Image.new('RGB', (3840, 2160), '#142335')
    draw = ImageDraw.Draw(frame)
    font = ImageFont.truetype(str(path), 38)
    names = ['阿璃', '亞歷斯塔', '亞盧妮', '阿姆姆', '阿卡莉']
    for i, name in enumerate(names):
        draw.text((970 + 402*i, 2113), name, fill='white', font=font, anchor='lm')
    scan = FastBoardScanner(catalog).scan_shop_only(frame, {'shop_dx':0, 'shop_dy':0, 'shop_w_scale':1})
    print(scan)
    assert scan['shop_units'] == [_resolve_shop_champion(n, catalog) for n in names]
    assert all(scan['shop_units'])
