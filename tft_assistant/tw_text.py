"""Traditional Chinese presentation only. Never translate game IDs or stored fields."""
from functools import lru_cache
import os
import re

from .data import _tw_dictionary


@lru_cache(maxsize=1)
def _rules():
    from opencc import OpenCC
    converter = OpenCC('s2tw')
    table = _tw_dictionary()
    words = {}
    # Trait names take precedence in untyped composition titles, e.g. 心之钢.
    for kind in ('augments', 'items', 'traits', 'champions'):
        for key, name in table['source'][kind].items():
            dest = table['names'][kind][key][0]
            words[name] = dest
            # Protect existing game labels, including names containing shorter ones.
            words.setdefault(dest, dest)
    words.update({
        '云顶之弈': '聯盟戰棋', '云顶': '聯盟戰棋', '海克斯': '增幅裝置',
        '羁绊': '特性', '棋子': '英雄', '弈子': '英雄', '阵容': '陣容',
        '纹章': '徽章', '转职': '轉職', '散件': '基礎裝備', '成装': '完整裝備',
        '琴女': '索娜', '女枪': '好運姐', '卡牌大师': '逆命', '真伤': 'True Damage',
        '设置': '設定', '热键': '快捷鍵', '刷新商店': '重抽商店', '自定义': '自訂',
        '数据源': '資料來源', '日志': '記錄', '透明度': '透明度', '快捷键': '快捷鍵',
        '鼠标': '滑鼠', '点击': '點選', '屏幕': '螢幕', '加载': '載入', '视频': '影片',
        '默认': '預設', '文件夹': '資料夾', '文件': '檔案', '数据': '資料',
        '保存': '儲存', '粘贴': '貼上', '复制': '複製', '窗口': '視窗', '信息': '資訊',
        '软件': '軟體', '解锁': '解鎖', '合成器': '合成器', '菜单': '選單',
        '真实伤害值': '真實傷害值', '造成真实伤害': '造成真實傷害',
        '点真实伤害': '點真實傷害', '的真实伤害': '的真實傷害',
    })
    # One pass avoids recursively translating official names. Preserve markup,
    # file locations and URLs, including their query parameters.
    pattern = re.compile(r'<[a-zA-Z/][^>]*>|https?://[^\s<>]+|[a-zA-Z]:[\\/][^\r\n<>]+|'
                         + '|'.join(map(re.escape, sorted(words, key=len, reverse=True))))
    return converter, pattern, words


@lru_cache(maxsize=4096)
def _translate(text):
    converter, pattern, words = _rules()
    parts = []
    start = 0
    for match in pattern.finditer(text):
        word = match[0]
        # Short names like 洛 and 蔚 also occur in ordinary prose.
        if len(word) == 1 and (re.search(r'[\u3400-\u9fff]$', text[:match.start()]) or
                               re.match(r'[\u3400-\u9fff]', text[match.end():])):
            continue
        parts.append(converter.convert(text[start:match.start()]))
        parts.append(words.get(word, word))
        start = match.end()
    parts.append(converter.convert(text[start:]))
    return ''.join(parts)


def ui_text(value):
    if not isinstance(value, str) or not value or os.getenv('TDE_TW') != '1':
        return value
    return _translate(value)
