"""Offline CLI analyzer for local TDE match history archives (stdlib-only)."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tft_assistant.data import DataStore
from tft_assistant.match_history import MatchHistoryStore, summarize_history


def _load_local_catalog():
    try:
        return DataStore().load()
    except Exception:
        return None


def _fmt_clue_items(items, catalog) -> str:
    if not items:
        return "暂无"
    parts = []
    for aid, count in items:
        name = str(aid)
        if catalog is not None:
            try:
                resolved = catalog.name(aid)
                if resolved:
                    name = str(resolved)
            except Exception:
                pass
        parts.append(f"{name}×{count}")
    return "、".join(parts)


def _fmt_pct(val: float | None) -> str:
    return f"{val * 100:.1f}%" if val is not None else "—"


def _print_report(client_label: str, s: dict) -> None:
    avg_p = f"{s['avg_placement']:.2f}" if s["avg_placement"] is not None else "—"
    ocr, clues = s["ocr_health"], s["clues"]
    print(f"=== TDE 对局统计分析 [{client_label}] ===")
    print(f"总记录: {s['total_matches']} | 参与统计: {s['included_matches']} | 有效识别: {s['valid_ocr_matches']} | 已标名次: {s['tagged_matches']}")
    print(f"平均名次: {avg_p} | 前四率: {_fmt_pct(s['top4_rate'])} | 近5局前四: {_fmt_pct(s['recent5_top4_rate'])}")
    print(
        f"首选阵容采纳: {_fmt_pct(s['dir_top1_rate'])} | 前三采纳: {_fmt_pct(s['dir_top3_rate'])} | "
        f"平均锁阵顺位: {s['avg_lock_rank'] or '—'} | 同行避让换阵: {s['contested_pivots']}"
    )
    print(f"首选海克斯采纳: {_fmt_pct(s['aug_top1_rate'])} (共 {s['aug_rounds_total']} 轮)")
    print(
        f"OCR 健康度: 综合 {_fmt_pct(ocr['overall_rate'])} | 阶段 {_fmt_pct(ocr['stage_rate'])} | "
        f"等级 {_fmt_pct(ocr['level_rate'])} | 金币 {_fmt_pct(ocr['gold_rate'])} | "
        f"血量 {_fmt_pct(ocr['hp_rate'])} | 商店(备战) {_fmt_pct(ocr['shop_rate'])} | 输出统计(可选) {_fmt_pct(ocr['recap_rate'])}"
    )
    if s["top_comps"]:
        print("常用阵容: " + " / ".join(
            f"{c['name']}({c['count']}局" + (f", 均{c['avg_placement']:.2f}" if c["avg_placement"] is not None else "") + ")"
            for c in s["top_comps"]
        ))
    if s["worst_bleed_stage"]:
        print(f"高频大掉血波次(已排除真实伤害/合奏): {s['worst_bleed_stage']}")
    clues = s["clues"]
    catalog = _load_local_catalog()
    print("\n--- 算法改进线索（透明计数） ---")
    print("吃分局否决首选海克斯:", _fmt_clue_items(clues["aug_override_top4"], catalog))
    print("掉分局胶着首选踩坑(<=1.2分差):", _fmt_clue_items(clues["aug_trap_bot4"], catalog))
    print("吃分局锁榜外阵容(排除同行避让):", clues["dir_override_top4"] or "暂无")


def main() -> int:
    parser = argparse.ArgumentParser(description="Analyze local TDE match history JSONL.")
    parser.add_argument("--client", default="tft", choices=("tft", "jcc", "all"))
    parser.add_argument("--history", type=Path, default=None, help="Optional custom matches.jsonl path.")
    parser.add_argument("--export", type=Path, default=None, help="Optional sanitized .json or .csv export path.")
    parser.add_argument("--json", action="store_true", help="Print JSON summary instead of text.")
    args = parser.parse_args()

    store = MatchHistoryStore(args.history) if args.history else MatchHistoryStore()
    cm = None if args.client == "all" else args.client
    summary = summarize_history(store.list_matches(client_mode=cm, limit=200), client_mode=cm)
    if args.export:
        out_path = store.export_sanitized(args.export, client_mode=cm)
        if not args.json:
            print(f"Exported sanitized archive to {out_path}")
    if args.json:
        print(json.dumps({"client_mode": args.client, "summary": summary}, ensure_ascii=False, indent=2))
    else:
        _print_report(args.client, summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
