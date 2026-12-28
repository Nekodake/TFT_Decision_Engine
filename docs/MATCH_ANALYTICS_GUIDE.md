# 对局历史归档与复盘诊断指南（Match Analytics Guide）

本文档说明 TDE 的**纯本地对局历史归档、复盘诊断看板与离线分析脚本**的设计依据、数据结构与使用方式。

本功能**不改动线上定阵与海克斯打分公式**，不读取内存、不联网上传任何数据、不引入重型第三方依赖，旨在用极简、透明、可复现的统计数据为玩家复盘与后续算法迭代提供真实依据。

---

## 一、设计原则与依据分层

### 1. 顶级棋手复盘原则（游戏内策略依据）
| 原则 | 来源参考 | 在本功能中的落点 |
| --- | --- | --- |
| **锚定四大决策拐点** | Dishsoap & Frodan（[TFTAcademy](https://tftacademy.com/)）、国服王者复盘共识 | 不录制每回合琐碎商店，仅在 `2-1 / 3-2 / 4-1 / 4-2` 四拐点（**备战末帧 / 进入战斗前**，即选完海克斯或搜完牌后的盘面）与锁阵/换阵瞬间采样。 |
| **关注装备消化节奏** | Dishsoap / Robinsongz（[TFTHandbook](https://tfthandbook.com)） | 拐点同步记录成装数 `eq` 与库存散件数 `parts`，辅助复盘是否因囤积散件导致中期失血。 |
| **过程优先于单局结果** | Robinsongz、Mismatched Socks（*Process over Results*） | 单局标记名次（1–8）外，同时展示最大掉血波次与当时等级/金币/散件状态；**不对心之钢（`DA_Heartsteel19`）/ 合奏（`DA_Collab19`）故意卖血期误报为失误**。 |
| **4.5 均名基准与上下文** | [MetaTFT](https://www.metatft.com/)、[Tactics.tools](https://tactics.tools/) | 重点记录分阶段海克斯三选一（含单格刷新合并为 1 轮）与定阵 Top-5（若实锁阵容排第 6 名以后则额外从 `by_id` 补录），同时记录 `excluded_comps` 以区分“同行竞争主动避让”。 |

### 2. 工程与统计护栏（非棋手理论，纯质量控制）
- **OCR 独立计数**：所有 OCR 命中率均在 `BoardScanStabilizer` 补帧**前**的 `raw_scan` 上统计。`shop_ok` 仅在备战期统计；`recap_ok` 仅作诊断提示，**不作为有效局过滤门槛**（兼容习惯长期打开血量排行榜的玩家）。有效局仅要求 `frames >= 5` 且 `stage_ok_rate >= 70%`。
- **空局/测试图过滤**：忽略 `trigger == "image"` 的本地图片测试；仅当 `frames >= 5` 且（达到 `2-3+` 或至少完成 1 轮海克斯或已锁阵）时才落盘归档。
- **单局失血误报防护**：仅在 `hp_ok_rate >= 55%` 时计算阶段间最大掉血波次（`2-1 → 3-2`、`3-2 → 4-2`、`4-2 → 终局`），避免单帧血量误识造成假暴毙提醒。
- **胶着局陷阱过滤**：统计“采纳首选海克斯却掉分”的改进线索时，仅计入 `score_1 - score_2 <= 1.2` 的胶着三选一，避免把明显强制选择遇上后期脸黑误判为算法陷阱。
- **隐私与双端隔离**：纯本地保存，导出采用**字段白名单**（不含召唤师名、PUUID、原始 OCR 文本、窗口标题或截图路径）；`tft` 与 `jcc` 数据严格隔离。

---

## 二、数据结构说明（`data/history/matches.jsonl`）

每行一局 JSON（`schema: 1`），按 `match_id` 去重更新，默认上限保留最近 **200 局**（单局约 2–3 KB）。该目录已加入 `.gitignore` 与自动更新保护名单 `PRESERVED_DATA_DIRS`。

```json
{
  "schema": 1,
  "match_id": "a1b2c3d4e5f6",
  "client_mode": "tft",
  "season": 19,
  "patch": "19.2",
  "source": "metatft",
  "goal": "placement",
  "ended_at": "2026-12-28T16:00:00Z",
  "end_reason": "auto_new_match",
  "status": "completed",
  "placement": 2,
  "excluded_from_tuning": false,
  "summary": {
    "peak_stage": "6-2",
    "peak_level": 9,
    "final_hp": 18,
    "hp_3_2": 72, "gold_3_2": 36, "level_3_2": 6, "eq_3_2": 2, "part_3_2": 3,
    "hp_4_2": 48, "gold_4_2": 24, "level_4_2": 8,
    "stage2_3_econ_traits": [],
    "final_comp": "431005",
    "final_comp_name": "护卫 · 贾克斯",
    "locked_at_stage": "3-2",
    "lock_rank": 1,
    "top1_flips": 3,
    "pivot_count": 1,
    "worst_bleed": {"from_stage": "3-2", "to_stage": "4-2", "drop": 24, "hp_from": 72, "hp_to": 48, "econ_trait_active": false, "lv": 6, "gold": 36, "parts": 3}
  },
  "ocr": {"frames": 48, "prep_frames": 30, "stage_ok": 46, "level_ok": 45, "gold_ok": 44, "hp_ok": 39, "recap_ok": 31, "shop_ok": 27},
  "direction_events": [],
  "augment_rounds": []
}
```

> 所有实体字段（`final_comp`、`choices[].id`、`recommended`、`picked`）均保存**规范 ID**（附带国服基础名作回退），界面渲染时自动按 `国服简中 / 台服简中 / 台服繁中` 实时转换。

---

## 三、使用方式

### 1. 软件内查看与标记
- 点击主窗口顶部 **`复盘`** 按钮（若上一局尚未标记名次，按钮会显示 **`复盘·待标`** 提示）。
- **Tab 1「本局复盘」**：保留原有金币/等级曲线与阶段列表；若本局已产生有效数据，顶部提供可选 **`1–8`** 名次快捷标记。
- **Tab 2「历史战绩与诊断」**：
  - 默认跟随主界面当前端（云顶之弈 / 金铲铲之战），可手动切换视角查看两端的战绩与 KPI。
  - 若 Tab 1 为空（例如刚自动重置开启新局），打开弹窗时会自动切到 Tab 2。
  - 已标名次的卡片折叠为单个彩色名次药丸（点击可修改）；右上角支持 **`不计入统计`** 与二次确认删除 **`×`**。
  - 底部 **`展开算法改进线索 ▸`** 查看透明计数汇总（吃分局否决海克斯、掉分局胶着踩坑、吃分局锁榜外阵容）。
  - 右下角 **`导出统计 (CSV/JSON)`** 一键导出白名单脱敏分析文件。

### 2. 离线命令行分析（开发者 / 高阶玩家）
```powershell
python scripts/analyze_matches.py --client tft
python scripts/analyze_matches.py --client jcc --export analysis_jcc.csv
python scripts/analyze_matches.py --client all --json
```
