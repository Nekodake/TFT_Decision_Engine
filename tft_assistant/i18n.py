"""Zero-dependency Simplified <-> Traditional Chinese (Taiwan TFT) engine.

- Uses Riot Data Dragon's official zh_TW terminology (tft_assistant/assets/zh_TW.json)
  for exact Taiwan champion / item / trait / augment names.
- Uses Windows native kernel32.LCMapStringW for zero-dependency general CJK conversion
  (preserving PyInstaller runtime ABI so lightweight ~9 MB incremental patches stay intact).
- Never mutates internal game IDs, persisted state, or user text inputs.
"""
from __future__ import annotations

import ctypes
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import sys

_LANGUAGE_CACHE: str | None = None

_LCMAP_SIMPLIFIED_CHINESE = 0x02000000
_LCMAP_TRADITIONAL_CHINESE = 0x04000000


def _overlay_prefs_path() -> Path:
    from .data import DATA
    return DATA / "config" / "overlay.json"


def _normalize_lang(value: str | None) -> str:
    raw = str(value or "").strip().lower().replace("-", "_")
    if raw in ("zh_tw", "tw", "hant", "zh_hant", "traditional", "1", "true", "yes"):
        return "zh_TW"
    return "zh_CN"


def get_language() -> str:
    """Return active UI language ('zh_CN' or 'zh_TW')."""
    global _LANGUAGE_CACHE
    env_tw = os.environ.get("TDE_TW")
    if env_tw is not None and env_tw.strip() != "":
        return "zh_TW" if _normalize_lang(env_tw) == "zh_TW" else "zh_CN"
    env_lang = os.environ.get("TDE_LANG")
    if env_lang:
        return _normalize_lang(env_lang)
    if _LANGUAGE_CACHE is None:
        lang = "zh_CN"
        try:
            p = _overlay_prefs_path()
            if p.is_file():
                data = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(data, dict) and data.get("language"):
                    lang = _normalize_lang(data.get("language"))
        except Exception:
            pass
        _LANGUAGE_CACHE = lang
    return _LANGUAGE_CACHE


def is_traditional() -> bool:
    return get_language() == "zh_TW"


def set_language(lang: str, *, persist: bool = True) -> str:
    """Set active UI language ('zh_CN' or 'zh_TW') and optionally persist to overlay.json."""
    global _LANGUAGE_CACHE
    norm = _normalize_lang(lang)
    _LANGUAGE_CACHE = norm
    if persist:
        try:
            from .data import atomic_json
            p = _overlay_prefs_path()
            cur = {}
            if p.is_file():
                try:
                    loaded = json.loads(p.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        cur = loaded
                except Exception:
                    cur = {}
            cur["language"] = norm
            atomic_json(p, cur)
        except Exception:
            pass
    return norm


def _zh_tw_asset_path() -> Path:
    base = Path(__file__).resolve().parent / "assets" / "zh_TW.json"
    if base.is_file():
        return base
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        alt = Path(meipass) / "tft_assistant" / "assets" / "zh_TW.json"
        if alt.is_file():
            return alt
    return base


@lru_cache(maxsize=1)
def load_tw_dictionary() -> dict:
    """Load bundled official Taiwan zh_TW terminology table if present."""
    p = _zh_tw_asset_path()
    if not p.is_file():
        return {"names": {}, "source": {}, "augment_text": {}}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {"names": {}, "source": {}, "augment_text": {}}
    except Exception:
        return {"names": {}, "source": {}, "augment_text": {}}


def _win_lcmap(text: str, locale: int, flags: int) -> str:
    if not text or sys.platform != "win32":
        return text
    try:
        buf = ctypes.create_unicode_buffer(len(text) * 2 + 4)
        n = ctypes.windll.kernel32.LCMapStringW(locale, flags, text, -1, buf, len(buf))
        if n:
            return buf.value
    except Exception:
        pass
    return text


@lru_cache(maxsize=8192)
def to_simplified(text: str) -> str:
    """Convert Traditional Chinese text to Simplified Chinese using Windows native LCMapStringW."""
    if not text or text.isascii():
        return text
    return _win_lcmap(text, 0x0404, _LCMAP_SIMPLIFIED_CHINESE)


# Curated Taiwan TFT & software UI terminology + LCMapStringW disambiguation rules.
_UI_TW_TERMS: dict[str, str] = {
    # Game / TFT core terminology
    "云顶决策助手": "聯盟戰棋決策助手",
    "云顶之弈": "聯盟戰棋",
    "云顶": "戰棋",
    "海克斯": "增幅裝置",
    "羁绊": "特性",
    "弈子": "英雄",
    "棋子": "英雄",
    "散件": "基礎裝備",
    "成装": "完整裝備",
    "纹章": "徽章",
    "转职": "轉職",
    "选秀": "聯合徵召",
    "备战席": "備戰區",
    "备战区": "備戰區",
    "锻造器": "鐵砧",
    "光明装": "聖光裝備",
    "光明版": "聖光版",
    "奥恩神器": "鄂爾神器",
    "重铸器": "重鑄器",
    "拆卸器": "移除器",
    "复制器": "複製器",
    "打捞术": "拆解器",
    "打捞桶": "拆解桶",
    "吃鸡": "吃雞",
    "赌狗": "賭狗",
    "速8": "速8",
    "速9": "速9",
    # UI & software terminology (Taiwan standard)
    "界面": "介面",
    "热键": "快捷鍵",
    "快捷键": "快捷鍵",
    "鼠标": "滑鼠",
    "点击": "點擊",
    "悬停": "懸停",
    "屏幕": "螢幕",
    "窗口": "視窗",
    "悬浮窗": "懸浮窗",
    "软件": "軟體",
    "文件": "檔案",
    "文件夹": "資料夾",
    "默认": "預設",
    "自定义": "自訂",
    "自建": "自訂",
    "数据": "資料",
    "数据源": "資料來源",
    "日志": "紀錄",
    "保存": "儲存",
    "复制": "複製",
    "粘贴": "貼上",
    "菜单": "選單",
    "信息": "資訊",
    "视频": "影片",
    "加载": "載入",
    "刷新商店": "重抽商店",
    "设置": "設定",
    "配置": "設定",
    "校准": "校準",
    "云端": "雲端",
    "增量补丁": "增量修補程式",
    "网络": "網路",
    "链接": "連結",
    "支持": "支援",
    # LCMapStringW ambiguous-character disambiguation (后/里/发/复/余/准/干/系/制/云)
    "后排": "後排",
    "后期": "後期",
    "后续": "後續",
    "之后": "之後",
    "随后": "隨後",
    "最后": "最後",
    "然后": "然後",
    "身后": "身後",
    "以后": "以後",
    "背后": "背後",
    "落后": "落後",
    "稍后": "稍後",
    "锁阵后": "鎖陣後",
    "解锁后": "解鎖後",
    "更新后": "更新後",
    "启动后": "啟動後",
    "结束后": "結束後",
    "满装后": "滿裝後",
    "合成后": "合成後",
    "成型后": "成型後",
    "里面": "裡面",
    "这里": "這裡",
    "那里": "那裡",
    "哪里": "哪裡",
    "池里": "池裡",
    "阵里": "陣裡",
    "卡里": "卡裡",
    "D干": "D乾",
    "D 干": "D 乾",
    "发现": "發現",
    "发布": "發布",
    "触发": "觸發",
    "爆发": "爆發",
    "偶发": "偶發",
    "恢复": "恢復",
    "重复": "重複",
    "体系": "體系",
    "联系": "聯繫",
    "制作": "製作",
    "富余": "富餘",
    "多余": "多餘",
    "剩余": "剩餘",
    "其余": "其餘",
    "精准": "精準",
    "准备": "準備",
    "标准": "標準",
    "基准": "基準",
    "瞄准": "瞄準",
    "真实伤害值": "真實傷害值",
    "造成真实伤害": "造成真實傷害",
    "点真实伤害": "點真實傷害",
    "的真实伤害": "的真實傷害",
}


@lru_cache(maxsize=1)
def _tw_converter_rules() -> tuple[re.Pattern | None, dict[str, str]]:
    table = load_tw_dictionary()
    words: dict[str, str] = {}
    # Load official Riot zh_TW names: augments -> items -> traits -> champions
    # so shorter champion/trait names do not overwrite longer composite names.
    src_map = table.get("source") or {}
    names_map = table.get("names") or {}
    for kind in ("augments", "items", "traits", "champions"):
        kind_src = src_map.get(kind) or {}
        kind_names = names_map.get(kind) or {}
        for key, cn_name in kind_src.items():
            tw_list = kind_names.get(key) or []
            if not cn_name or not tw_list:
                continue
            dest = str(tw_list[0]).strip()
            if not dest:
                continue
            words[str(cn_name)] = dest
            words.setdefault(dest, dest)
    words.update(_UI_TW_TERMS)
    if not words:
        return None, {}
    # Longest match first prevents partial prefix collisions (e.g. '云顶决策助手' before '云顶').
    ordered = sorted(words.keys(), key=len, reverse=True)
    pattern = re.compile("|".join(re.escape(k) for k in ordered))
    return pattern, words


@lru_cache(maxsize=8192)
def to_traditional(text: str) -> str:
    """Convert Simplified Chinese text to Taiwan Traditional Chinese with official TFT terminology."""
    if not text or text.isascii():
        return text
    pattern, words = _tw_converter_rules()
    if pattern is None:
        return _win_lcmap(text, 0x0804, _LCMAP_TRADITIONAL_CHINESE)
    out: list[str] = []
    pos = 0
    for m in pattern.finditer(text):
        if m.start() > pos:
            out.append(_win_lcmap(text[pos:m.start()], 0x0804, _LCMAP_TRADITIONAL_CHINESE))
        out.append(words[m.group(0)])
        pos = m.end()
    if pos < len(text):
        out.append(_win_lcmap(text[pos:], 0x0804, _LCMAP_TRADITIONAL_CHINESE))
    return "".join(out)


def ui_text(text: str) -> str:
    """Localize presentation text for the active UI language; returns text unchanged in zh_CN."""
    if not isinstance(text, str) or not text or not is_traditional():
        return text
    return to_traditional(text)


def tw_entity_aliases(kind: str) -> dict[str, list[str]]:
    """Return {entity_id: [tw_name, simplified_tw_name, ...]} for OCR and search indexing."""
    table = load_tw_dictionary()
    raw = (table.get("names") or {}).get(kind) or {}
    return {k: list(v) for k, v in raw.items() if isinstance(v, list) and v}
