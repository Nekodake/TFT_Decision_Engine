"""Conservative client-area separation for the standard PC TFT HUD."""
import math


def unit_region_error(entry, field):
    box = entry.get("bbox") if isinstance(entry, dict) else None
    if not isinstance(box, list) or len(box) != 4 or any(type(x) not in (int, float) or not math.isfinite(x) or not 0 <= x <= 1000 for x in box):
        return "没有有效位置框"
    left, top, right, bottom = box
    if not left < right or not top < bottom:
        return "位置框无效"
    x, y = (left + right) / 2, (top + bottom) / 2
    if top >= 820 or y >= 835:
        return "位于底部商店／操作栏，不是已持有棋子"
    if x < 120 or x > 885:
        return "位于侧边信息面板，不是棋盘或备战席"
    if field == "bench" and y < 550:
        return "不在底部备战席区域"
    return None


def unit_labels_error(entry, catalog):
    labels = entry.get("items")
    if isinstance(labels, list):
        traits = [label for label in labels if isinstance(label, str) and catalog.resolve(label, "traits")
                  and not catalog.resolve(label, "items")]
        if traits:
            return "把羁绊文字当成携带装备：" + "、".join(traits[:3])
    return None
