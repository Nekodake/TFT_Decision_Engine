"""Build offline Taiwan names from matching Riot Data Dragon files on Windows."""
import ctypes
import json
from pathlib import Path
import sys
from urllib.request import urlopen

root = Path(__file__).resolve().parents[1]
pack = json.loads((root/'data'/json.loads((root/'data/current.json').read_text('utf8'))['path']).read_text('utf8'))
version = pack['version']
result = {'season': pack['season'], 'version': version, 'names': {}, 'source': {}, 'augment_text': {}}
for kind, filename in zip(('champions','items','traits','augments'), ('champion','item','trait','augments')):
    if len(sys.argv) > 1:
        payload = (Path(sys.argv[1])/f'{filename}.json').read_bytes()
    else:
        url = f'https://ddragon.leagueoflegends.com/cdn/{version}/data/zh_TW/tft-{filename}.json'
        with urlopen(url, timeout=30) as response:
            payload = response.read()
    table = json.loads(payload)
    if table['version'] != version:
        raise ValueError(filename)
    names = result['names'][kind] = {}
    source = result['source'][kind] = {}
    for key, row in table['data'].items():
        name = row['name'].strip()
        if key not in pack['entities'][kind] or not name:
            continue
        source[key] = pack['entities'][kind][key]['name']
        if kind == 'augments' and row.get('description'):
            result['augment_text'][key] = row['description']
        buf = ctypes.create_unicode_buffer(len(name)*3+1)
        if not ctypes.windll.kernel32.LCMapStringW(0x404, 0x02000000, name, -1, buf, len(buf)):
            raise ctypes.WinError()
        names[key] = list(dict.fromkeys([name, buf.value]))
    print(kind, len(names))
    if not names:
        raise ValueError(kind)
# These two emblems are supplemental entries in the original client catalog.
for key, cn, tw in [('DA_Manager19_Emblem', '经纪人纹章', '經紀人徽章'),
                    ('DA_GlitterBomb19_Emblem', '高能流行纹章', '超流行徽章')]:
    result['names']['items'].setdefault(key, [tw])
    result['source']['items'].setdefault(key, cn)
(root/'tft_assistant/assets/zh_TW.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf8')
