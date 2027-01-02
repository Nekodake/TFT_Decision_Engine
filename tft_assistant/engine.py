from collections import Counter
import re

from .data import Catalog
from .models import Advice, GameState
from .composition import strength_table
from .academy import augment_rating, reference, stats_text


def rank_comps(state: GameState, catalog: Catalog) -> list[Advice]:
    units = state.board + state.bench
    if not units and not state.items:
        return []
    # Until the stage is read, do not assume that one unupgraded unit is enough.
    limited_context = not state.stage or int(state.stage[0]) <= 2
    owned = {unit.id for unit in units}
    held = Counter(item for item in state.items + [item for unit in units for item in unit.items]
                   if not any(tag in item.casefold() for tag in ("consumable", "reforger", "itemremover", "duplicator")))
    ranked = []
    for strength_row in strength_table(catalog, state.comp_goal):
        # A strong existing lineup must not disappear behind a global top-half
        # cutoff. Keep the statistical quality floor, then compare resource fit.
        if not strength_row["qualified"]:
            continue
        comp = strength_row["comp"]
        if comp.get("provider") == "TFT Academy":
            if comp.get("requirements_unknown") or not set(comp.get("required_augments", [])) <= set(state.augments):
                continue
            is_x_tier = str(comp.get("tier") or "").upper() == "X"
            req_items = Counter(
                k for k in comp.get("required_items", [])
                if "changeme" not in str(k).casefold()
                and (is_x_tier or "emblem" not in str(k).casefold())
            )
            if not req_items <= held:
                continue
        matching = owned.intersection(comp["units"])
        core = {build["unit"] for build in comp["builds"]}
        primary = comp["builds"][0]["unit"] if comp.get("builds") else None
        primary_matched = bool(primary and primary in matching)
        best_stars = {identifier: max(u.stars if u.stars_known else 1 for u in units if u.id == identifier) for identifier in owned}
        def unit_weight(identifier):
            return (4 if identifier == primary else 2 if identifier in core else 1) * (1 + .8 * (best_stars[identifier] - 1))
        match_score = sum(unit_weight(unit) for unit in matching)
        wanted = Counter(item for build in comp["builds"] for item in build["items"])
        item_matches = sum((wanted & held).values())
        remaining = Counter(state.items)
        craftable = []
        for item in wanted - held:
            recipe = catalog.pack.get("recipes", {}).get(item)
            if recipe and Counter(recipe) <= remaining:
                remaining.subtract(recipe)
                craftable.append(item)
        item_matches += len(craftable)
        labels = comp["name"].split(" · ")
        augment_matches = []
        for augment in state.augments:
            description = catalog.entities["augments"][augment].get("description", "")
            if any(len(label) >= 2 and label in description for label in labels):
                augment_matches.append(augment)
        transition = sum(max(0, best_stars[unit] - 1) for unit in owned - set(comp["units"]))
        # One secondary gear holder is not an anchor for a whole new direction.
        if not primary_matched and len(matching) < 2 and not item_matches and not augment_matches:
            continue
        upgraded_primary = primary_matched and any(unit.id == primary and unit.stars_known and unit.stars >= 2 for unit in units)
        if limited_context and len(matching) < 2 and not upgraded_primary and not item_matches and not augment_matches:
            # Two unrelated observed units are still just one matched opening
            # anchor. Count evidence for this direction, not total team size.
            continue
        held_weight = sum(unit_weight(unit) for unit in owned)
        roster_coverage = len(matching) / max(1, len(set(comp["units"])))
        unit_fit = .25 * primary_matched + .50 * match_score / max(1, held_weight) + .25 * roster_coverage
        item_fit = min(1, item_matches / max(1, sum(held.values()))) if held else 0
        fit = .65 * unit_fit + .35 * item_fit if held else unit_fit
        switch_cost = min(2.0, transition * .4)
        score = 6 * fit + 3 * strength_row["strength"] - switch_cost
        if state.target_comp == comp["id"]:
            score += .3
        item_note = f"已读装备匹配 {item_matches} 件" if held or "items" in state.known_fields else "装备未读取"
        matched_names = "、".join(catalog.name(unit) for unit in sorted(matching, key=lambda unit: (unit != primary, unit not in core, catalog.name(unit))))
        primary_note = (f"主轴「{catalog.name(primary)}」" + ("已匹配" if primary_matched else "未确认")) if primary else "来源未标明主轴"
        reasons = [f"{primary_note}；名单重合 {len(matching)}/{len(set(comp['units']))} 名" + (f"（{matched_names}）" if matched_names else "") + f"；{item_note}。",
                   stats_text(comp)]
        missing = [catalog.name(unit) for unit in comp["units"] if unit not in owned]
        reasons.append("缺少弈子：" + "、".join(missing))
        if craftable:
            reasons.append("现有散件可合成：" + "、".join(catalog.name(item) for item in craftable) + "。")
        if augment_matches:
            reasons.append("已选强化与该方向有关联：" + "、".join(catalog.name(augment) for augment in augment_matches) + "。")
        shop = [catalog.name(unit) for unit in state.shop if unit in comp["units"]]
        if shop:
            reasons.append("本轮商店中的阵容牌：" + "、".join(shop) + "。购买前核对当前星级与装备方向。")
        if not units:
            reasons.append("当前只按装备筛选方向，尚未确认来牌，不要直接锁阵。")
        if state.stage and int(state.stage[0]) <= 3:
            reasons.append("开局优先对子、二星和现有装备的承接能力；这是后续方向，不要求现在凑齐终局阵容。")
        if len(owned - set(comp["units"])) >= 4:
            reasons.append("已有多张阵外棋子，转阵前需评估卖卡、星级和当前战力的损失。")
        ranked.append(Advice(comp["name"], " / ".join(catalog.name(unit) for unit in comp["units"]), reasons,
                             {"comp": comp, "matched": sorted(matching), "strength": strength_row["strength"],
                              "fit": fit, "primary": primary, "primary_matched": primary_matched,
                              "roster_coverage": roster_coverage,
                              "switch_cost": switch_cost if all(u.stars_known for u in units) else None,
                              "score_type": "来源质量筛选后的局面适配分，不等于胜率"}, score))
    return sorted(ranked, key=lambda advice: advice.score, reverse=True)


def augment_advice(state: GameState, catalog: Catalog, comp: dict | None) -> list[Advice]:
    results = []
    stage = int(state.stage.split("-")[0]) if state.stage else None
    for identifier in state.choices:
        entry = catalog.entities["augments"][identifier]
        description = re.sub(r"<[^>]+>", "", entry.get("description", ""))
        rating = augment_rating(catalog, identifier, state.stage)
        tier = rating.get("tier")
        score = {"S": 3, "A": 2, "B": 1, "C": 0, "D": -1}.get(tier, 0)
        reasons = [f"{rating['provider']} 专家评级 {tier}（{rating.get('stage') or '通用'}）。" if tier else "当前数据源没有适用于本阶段的该强化评级。", description]
        if re.search("金币|经验|免费.*刷新|刷新.*免费", description):
            reasons.append("包含经济资源，需按效果中的到账回合规划花费。")
            if stage and stage <= 3:
                score += 0.4
            if state.hp is not None and state.hp <= 30:
                score -= 0.6
                reasons.append("当前血量较低，延迟收益需要与立即补强的选项比较。")
        if comp:
            labels = comp["name"].split(" · ")
            synergies = [name for name in labels if len(name) >= 2 and name in description]
            if synergies:
                score += 0.8
                reasons.append("与候选方向「" + "、".join(synergies) + "」有文字效果上的关联。")
        reasons.append("当前排序由专家评级与少量局势规则生成，尚无条件化胜率。")
        results.append(Advice(entry["name"], "候选强化比较", reasons, {"source_type": "专家评级＋效果规则", "id": identifier}, score))
    return sorted(results, key=lambda advice: advice.score, reverse=True)


def item_advice(state: GameState, catalog: Catalog, comps: list[Advice]) -> list[Advice]:
    results = []
    owned = {unit.id: unit for unit in state.board + state.bench}
    if not state.items:
        return [Advice("录入当前装备与散件", "装备库中的物品用于判断现在合成或留件。", ["在左侧装备列表中逐个添加，重复散件按实际数量添加。"])]
    desired = {}
    for rank, advice in enumerate(comps[:3]):
        for build in advice.evidence["comp"]["builds"]:
            for item in build["items"]:
                desired.setdefault(item, []).append((build["unit"], advice.title, rank))
    recipes = catalog.pack.get("recipes", {})
    supply = Counter(state.items)
    choices = [(item, None) for item in supply]
    for item, recipe in recipes.items():
        if Counter(recipe) <= supply:
            choices.append((item, recipe))
    for identifier, recipe in choices:
        if identifier not in desired:
            continue
        targets = desired[identifier]
        targets = sorted(targets, key=lambda entry: (entry[0] not in owned, entry[2]))
        target, comp_name, rank = targets[0]
        if target in owned and len(owned[target].items) >= 3:
            continue
        action = "可以合成" if recipe else "已有成装"
        reasons = [f"候选阵容「{comp_name}」的常见出装包含这件装备。"]
        rating = reference(catalog).get("item_tiers", {}).get(identifier, {})
        if rating:
            reasons.append(f"TFT Academy 通用装备评级 {rating['tier']}；具体价值仍取决于携带者与当前装备组合。")
        if recipe:
            reasons.append("消耗散件：" + " ＋ ".join(catalog.name(item) for item in recipe) + "。各方案分别比较，散件不可重复使用。")
        if target not in owned:
            reasons.append("目标弈子尚未持有，先保留或交给合适过渡棋子时，应考虑之后卖卡转装。")
        if state.hp is not None and state.hp <= 40:
            reasons.append("当前血量偏低，能立即给在场弈子带来收益的合成值得优先比较。")
        results.append(Advice(catalog.name(identifier), f"{action} · 目标 {catalog.name(target)}", reasons,
                              {"item": identifier, "target": target, "recipe": recipe, "source_type": "阵容常见出装"}, 3 - rank + (target in owned)))
    if not results:
        results.append(Advice("保留散件并核对目标出装", "当前物品未匹配到前三候选阵容的已知合成。", ["可查看阵容页的常见出装，并核对装备配方数据。", "尚未建立完整即时战力模型，无法精确估计现在合装增加多少胜率。 "]))
    return sorted(results, key=lambda advice: advice.score, reverse=True)


def economy_advice(state: GameState, catalog: Catalog, comp: dict | None) -> list[Advice]:
    if state.gold is None or state.level is None:
        return [Advice("先确认金币与等级", "这两项决定可用预算。", ["识别未读出的数值保留为空，请先校准或手动填写。"])]
    gold, level = state.gold, state.level
    own = {}
    for unit in state.board + state.bench:
        if unit.id not in own or unit.stars > own[unit.id].stars:
            own[unit.id] = unit
    missing = [build["unit"] for build in (comp or {}).get("builds", []) if build["unit"] not in own or own[build["unit"]].stars < 2]
    targets = "、".join(catalog.name(unit) for unit in missing[:3]) or "尚未指定核心升级目标"
    reserve = min(gold, sum(catalog.entities["champions"][unit].get("cost", 0) for unit in missing[:2]))
    excess = max(0, gold - 50 - reserve)
    budget = max(0, gold - 20 - reserve)
    stage = int(state.stage.split("-")[0]) if state.stage else None
    urgent = (state.hp is not None and state.hp <= 30) or state.strength == "weak" or (state.streak is not None and state.streak <= -3)
    can_level = False
    rules = catalog.pack.get("level_xp", {})
    required_xp = state.xp_max if state.xp_max is not None else rules.get(str(level))
    xp_cost = None
    if required_xp is not None and state.xp is not None:
        xp_cost = max(0, ((required_xp - state.xp + 3) // 4) * 4)
        can_level = xp_cost <= gold - reserve
    if stage is not None and stage <= 2 and not urgent and state.plan != "reroll":
        return [Advice("开局先用自然来牌补质量", "暂不为指定单卡大量D牌；优先二星、合理前后排和装备承接。",
                       [f"当前 {state.stage}，{level} 级，{gold} 金币。", "保留能组成对子和已有羁绊的来牌；是否升人口取决于连胜价值与棋盘质量。",
                        "战力或血量承压时应转为小搜补强；这条建议不表示当前棋盘一定安全。"], {"conditional": True}, 2)]
    if not state.board or state.hp is None or any(not unit.stars_known for unit in state.board):
        if stage is not None and stage >= 4:
            return [Advice("先判断本回合补强需求", "核心未二星或正在大掉血：先D到关键提升；棋盘已稳定：再考虑升级和留经济。",
                           [f"当前 {state.stage}，{level} 级，{gold} 金币。", "尚未确认棋盘或血量，不能把未知局势当作安全存钱。",
                            "没有明确提升目标时停止无目的刷新；保留买卡预算。"], {"conditional": True, "missing": [x for x, v in [("棋盘", state.board), ("血量", state.hp is not None), ("星级", all(unit.stars_known for unit in state.board))] if not v]}, 0)]
        return [Advice("按质量决定小搜或留经济", "若前后排未成型或连续大败，先小搜补二星；能稳住则为升级留钱。",
                       ["当前缺少足够棋盘或血量信息，无法给出确定的D牌额度。", "不要仅因为金币接近50就忽略本回合掉血风险。"], {"conditional": True}, 0)]
    results = [
        Advice("现在搜牌", f"预留买卡 {reserve} 金币，示例保留 20 金币，可刷新 {budget // 2} 次。",
               [f"观察的升级目标：{targets}。", "低血量或核心星级不足时可优先考虑，停止线需要按本轮结果调整。", "这是预算计算；共享卡池、解锁状态等未确认时，暂不输出命中概率。"], score=3 if urgent else 1),
        Advice("存钱／只搜利息以上", f"预留买卡后，50 金币以上可刷新 {excess // 2} 次。",
               ["仅在现有棋盘能稳住、已有合适质量时等待；大掉血或核心未成型时改为补强。", "这是血量与质量规则，尚无精确战斗预测。"], score=0 if urgent else (0.5 if stage and stage >= 5 and state.strength != "strong" else 2)),
        Advice("先升级再搜", f"升级预计花 {xp_cost} 金币。" if xp_cost is not None else "需要确认当前经验和本版本升级经验表。",
               [f"目标：从 {level} 人口向下一人口推进。", f"扣除升级与买卡后可刷新 {max(0, gold - (xp_cost or 0) - reserve) // 2} 次。" if can_level else "当前缺少可验证的升级预算，先核对数据后执行。"], score=1.5 if can_level and not urgent else -1),
    ]
    return sorted(results, key=lambda advice: advice.score, reverse=True)


def recommend(state: GameState, catalog: Catalog) -> dict[str, list[Advice]]:
    state.validate()
    catalog.validate_state(state)
    comps = rank_comps(state, catalog)
    primary = comps[0].evidence["comp"] if comps else None
    return {"阵容": comps[:5], "海克斯": augment_advice(state, catalog, primary),
            "装备": item_advice(state, catalog, comps), "搜牌与经济": economy_advice(state, catalog, primary)}
