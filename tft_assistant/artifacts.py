"""S19 Artifact (Ornn / Artifact Anvil) statistics, champion/comp matching, and item replacement engine."""
from __future__ import annotations

from functools import lru_cache
import re

from .comp_library import CompLibrary
from .overlay_model import core_gear, secondary_gear
from .visual_attributes import base_item_id


def is_artifact_item(item_id: str | None) -> bool:
    """Return True if item_id is an S19 Artifact (DA_Artifact_* / DA_Item_Artifact_*)."""
    s = str(item_id or "")
    return "Artifact" in s and "Component_" not in s


# Rich domain profiles for all 32 S19 Artifacts:
# role: "carry_ap" | "carry_ad" | "carry_as" | "carry_melee" | "tank" | "flex"
# replaces: standard completed items this artifact directly substitutes for (first matched in comp gear is credited)
# champions: signature S19 champions that gain outsized value from this artifact
ARTIFACT_PROFILES: dict[str, dict] = {
    "DA_Artifact_BlightingJewel": {
        "role": "carry_ap",
        "tag": "高频法伤削魔抗回蓝",
        "replaces": ["DA_VoidStaff", "DA_JeweledGauntlet", "DA_ArchangelsStaff", "DA_SpearOfShojin"],
        "champions": ["DA_Malzahar19", "DA_Mel19", "DA_Teemo19", "DA_Taliyah19", "DA_19_Ahri", "DA_Syndra19"],
        "tip": "持续多段法伤英雄最强神器：快速把前排魔抗削至 0 后每次伤害狂回蓝，给玛尔扎哈/提莫/梅尔质变。",
    },
    "DA_Artifact_TitanicHydra": {
        "role": "carry_melee",
        "tag": "近战血量转溅射物理",
        "replaces": ["DA_SteraksGage", "DA_TitansResolve", "DA_Bloodthirster", "DA_InfinityEdge"],
        "champions": ["DA_Mordekaiser19", "DA_Wukong19", "DA_Yone19", "DA_Yasuo19", "DA_LeeSin19", "DA_Briar19"],
        "tip": "近战战士兼顾高坦度与顺劈清场，配饮血/泰坦或狂徒收益极高，莫德凯撒/永恩/悟空极适配。",
    },
    "DA_Artifact_GamblersBlade": {
        "role": "carry_as",
        "tag": "攻速打钱经济核",
        "replaces": ["DA_GuinsoosRageblade", "DA_RedBuff", "DA_NashorsTooth", "DA_GiantSlayer"],
        "champions": ["DA_Zeri19", "DA_Kayle19", "DA_Aphelios19", "DA_TwistedFate19", "DA_Jinx19", "DA_Draven19"],
        "tip": "前中期高攻速主C打工印钞神器，卡 30 金以上攻速拉满；后期可保留给高攻速射手/迅击鼓手。",
    },
    "DA_Artifact_ZhonyasParadox": {
        "role": "carry_ap",
        "tag": "法系保命免控不可选中",
        "replaces": ["DA_HandOfJustice", "DA_JeweledGauntlet", "DA_RabadonsDeathcap", "DA_NightHarvester"],
        "champions": ["DA_Gwen19", "DA_Vladimir19", "DA_AkaliKDA19", "DA_Mel19", "DA_Evelynn19", "DA_Swain19"],
        "tip": "前排法战与刺客防暴毙神装：残血金身清仇恨，格温/弗拉基米尔/阿卡丽/梅尔极其强势。",
    },
    "DA_Artifact_GoldCollector": {
        "role": "carry_ad",
        "tag": "物理暴击斩杀打钱",
        "replaces": ["DA_InfinityEdge", "DA_Deathblade", "DA_GiantSlayer", "DA_LastWhisper"],
        "champions": ["DA_Jhin19", "DA_MissFortune19", "DA_Xayah19", "DA_Draven19", "DA_Vayne19", "DA_Qiyana19"],
        "tip": "物理高爆发收割印钞机，烬/厄运小姐/霞/奇亚娜早拿到能滚起巨大经济雪球。",
    },
    "DA_Artifact_LichBane": {
        "role": "carry_ap",
        "tag": "低蓝耗放技能后强化普攻",
        "replaces": ["DA_JeweledGauntlet", "DA_RabadonsDeathcap", "DA_NashorsTooth", "DA_ArchangelsStaff"],
        "champions": ["DA_Gwen19", "DA_19_Ahri", "DA_TwistedFate19", "DA_Yuumi19", "DA_Aurora19", "DA_AkaliKDA19"],
        "tip": "高频施法英雄爆发翻倍，给低蓝条/快攻速法核（阿狸/格温/崔斯特/阿萝拉）收益拉满。",
    },
    "DA_Artifact_LightshieldCrest": {
        "role": "tank",
        "tag": "双抗转全队护盾主坦神装",
        "replaces": ["DA_GargoyleStoneplate", "DA_BrambleVest", "DA_DragonsClaw", "DA_Crownguard"],
        "champions": ["DA_Yorick19", "DA_Garen19", "DA_Leona19", "DA_Rell19", "DA_Thresh19", "DA_KSante19"],
        "tip": "双抗越高护盾越厚，直接给高双抗主坦（蕾欧娜/约里克/锤石/芮尔/盖伦），配石像鬼板甲绝配。",
    },
    "DA_Artifact_WitsEnd": {
        "role": "carry_as",
        "tag": "攻速附带魔伤与吸血",
        "replaces": ["DA_Bloodthirster", "DA_GuinsoosRageblade", "DA_HandOfJustice", "DA_NashorsTooth"],
        "champions": ["DA_Mordekaiser19", "DA_Kayle19", "DA_Zeri19", "DA_Yone19", "DA_TwistedFate19", "DA_Gwen19"],
        "tip": "兼顾高攻速、附带魔伤与全能吸血，高攻速近战或混伤主C（莫德凯撒/凯尔/泽丽/永恩）极好用。",
    },
    "DA_Artifact_EternalPact": {
        "role": "tank",
        "tag": "高血量坦度与持续续航",
        "replaces": ["DA_WarmogsArmor", "DA_SpiritVisage", "DA_SteadfastHeart", "DA_SunfireCape"],
        "champions": ["DA_DrMundo19", "DA_Zac19", "DA_Garen19", "DA_Yorick19", "DA_Rakan19", "DA_Braum19"],
        "tip": "适合高生命值前排主坦（蒙多/扎克/盖伦/约里克），大幅拉长前排抗伤时间。",
    },
    "DA_Artifact_InfinityForce": {
        "role": "flex",
        "tag": "全属性面板万金油",
        "replaces": ["DA_SteraksGage", "DA_HandOfJustice", "DA_TitansResolve", "DA_GiantSlayer"],
        "champions": ["DA_Mordekaiser19", "DA_Akali_TrueDamage19", "DA_Yone19", "DA_Vi19", "DA_Smeech19", "DA_LeeSin19"],
        "tip": "全能面板怪，物理/法系/战士都能直接戴，特别适合吃双攻双抗血量的近战核心。",
    },
    "DA_Artifact_StatikkShiv": {
        "role": "carry_as",
        "tag": "高频电弧群体法伤削魔抗",
        "replaces": ["DA_VoidStaff", "DA_GuinsoosRageblade", "DA_NashorsTooth", "DA_RedBuff"],
        "champions": ["DA_TwistedFate19", "DA_Kayle19", "DA_Zeri19", "DA_Bard19", "DA_Jinx19", "DA_Kaisa19"],
        "tip": "高攻速英雄高频触发电弧清后排，兼顾攻速与群体法伤，给崔斯特/凯尔/泽丽/巴德表现亮眼。",
    },
    "DA_Artifact_TheIndomitable": {
        "role": "tank",
        "tag": "高额免伤与受击回血主坦",
        "replaces": ["DA_SteadfastHeart", "DA_SpiritVisage", "DA_WarmogsArmor", "DA_GargoyleStoneplate"],
        "champions": ["DA_Yorick19", "DA_Garen19", "DA_Thresh19", "DA_DrMundo19", "DA_Zac19", "DA_Nunu19"],
        "tip": "顶级单顶主坦装，让主坦在集火下极难倒下，约里克/盖伦/锤石/蒙多拿到直接质变。",
    },
    "DA_Artifact_HellfireHatchet": {
        "role": "carry_melee",
        "tag": "高攻速百分比生命物理斩杀",
        "replaces": ["DA_GiantSlayer", "DA_GuinsoosRageblade", "DA_SteraksGage", "DA_TitansResolve"],
        "champions": ["DA_Mordekaiser19", "DA_Briar19", "DA_Yone19", "DA_Yasuo19", "DA_Olaf19", "DA_Vi19"],
        "tip": "血量越低攻速越快且附带最大生命伤害，配饮血/血手给近战战士（莫德凯撒/贝蕾亚/永恩）极猛。",
    },
    "DA_Item_Artifact_TalismanOfAscension": {
        "role": "tank",
        "tag": "22秒延迟飞升变身大魔王",
        "replaces": ["DA_WarmogsArmor", "DA_TitansResolve", "DA_SpiritVisage", "DA_SteraksGage"],
        "champions": ["DA_DrMundo19", "DA_Garen19", "DA_Yorick19", "DA_Vladimir19", "DA_Zac19", "DA_Nunu19"],
        "tip": "必须给能稳活过 22 秒的超肉前排/法坦（蒙多/盖伦/约里克/弗拉基米尔），飞升后毁天灭地。",
    },
    "DA_Artifact_HorizonFocus": {
        "role": "carry_ap",
        "tag": "眩晕控制触发雷击百分比真伤",
        "replaces": ["DA_Morellonomicon", "DA_JeweledGauntlet", "DA_ArchangelsStaff", "DA_ProtectorsVow"],
        "champions": ["DA_Thresh19", "DA_Alistar19", "DA_Amumu19", "DA_Zac19", "DA_Nautilus19", "DA_Rakan19"],
        "tip": "只给带稳定群体/高频眩晕控制的弈子（锤石/扎克/阿木木/洛/阿利斯塔），没控制千万别乱给。",
    },
    "DA_Artifact_Dawncore": {
        "role": "carry_ap",
        "tag": "叠法强与减蓝耗高频施法",
        "replaces": ["DA_SpearOfShojin", "DA_BlueBuff", "DA_ArchangelsStaff", "DA_RabadonsDeathcap"],
        "champions": ["DA_Mel19", "DA_Taliyah19", "DA_19_Ahri", "DA_Sona19", "DA_Janna19", "DA_Syndra19"],
        "tip": "每次施法永久降低最大法力值，越打放技能越快，梅尔/塔莉垭/阿狸/娑娜拿到直接化身机关枪。",
    },
    "DA_Artifact_NavoriFlickerblade": {
        "role": "carry_as",
        "tag": "普攻无限叠攻速与双攻",
        "replaces": ["DA_GuinsoosRageblade", "DA_RedBuff", "DA_GiantSlayer", "DA_KrakenSlayer"],
        "champions": ["DA_Zeri19", "DA_Kayle19", "DA_Aphelios19", "DA_Jinx19", "DA_Vayne19", "DA_Draven19"],
        "tip": "加强版羊刀，攻速叠加极快且额外加双攻，所有普攻流射手/迅击鼓手（泽丽/凯尔/金克丝/厄斐琉斯）毕业神装。",
    },
    "DA_Artifact_MogulsMail": {
        "role": "tank",
        "tag": "挨打叠双抗血量满层掉金币",
        "replaces": ["DA_WarmogsArmor", "DA_GargoyleStoneplate", "DA_SpiritVisage", "DA_SunfireCape"],
        "champions": ["DA_Leona19", "DA_Yorick19", "DA_KSante19", "DA_Garen19", "DA_Braum19", "DA_Zac19"],
        "tip": "前中期单顶主坦超级印钞机，每回合稳定产钱+高坦度，特别适合运营速8/速9阵容。",
    },
    "DA_Artifact_Mittens": {
        "role": "carry_melee",
        "tag": "高攻速免冰冷减伤与移速",
        "replaces": ["DA_Quicksilver", "DA_GuinsoosRageblade", "DA_TitansResolve", "DA_Bloodthirster"],
        "champions": ["DA_Mordekaiser19", "DA_Yone19", "DA_Yasuo19", "DA_Zeri19", "DA_Briar19", "DA_Viego19"],
        "tip": "自带超高攻速与 20% 减伤+免攻速削减，近战主C（莫德凯撒/永恩/亚索）戴上丝滑输出。",
    },
    "DA_Artifact_Fishbones": {
        "role": "carry_ad",
        "tag": "射程翻倍随机锁定切后排",
        "replaces": ["DA_GiantSlayer", "DA_Deathblade", "DA_RedBuff", "DA_GuinsoosRageblade"],
        "champions": ["DA_Jhin19", "DA_Draven19", "DA_Vayne19", "DA_Aphelios19", "DA_Xayah19", "DA_MissFortune19"],
        "tip": "直接越过前排抽奖秒杀敌方后排主C，高单发物理主C（德莱文/烬/霞/薇恩）拿了极具翻盘上限。",
    },
    "DA_Artifact_Hullcrusher": {
        "role": "tank",
        "tag": "孤立单顶巨额双抗与生命",
        "replaces": ["DA_GargoyleStoneplate", "DA_WarmogsArmor", "DA_BrambleVest", "DA_DragonsClaw"],
        "champions": ["DA_Yorick19", "DA_Garen19", "DA_Thresh19", "DA_Leona19", "DA_Vladimir19", "DA_KSante19"],
        "tip": "注意站位：周围 1 格不能站友军！适合单顶前排主坦或单排副坦，切记别把其他前排贴着放。",
    },
    "DA_Artifact_AegisOfDawn": {
        "role": "tank",
        "tag": "高护甲与团队护盾抗物理",
        "replaces": ["DA_BrambleVest", "DA_GargoyleStoneplate", "DA_ProtectorsVow", "DA_SunfireCape"],
        "champions": ["DA_Leona19", "DA_Yorick19", "DA_Garen19", "DA_Thresh19", "DA_Rell19", "DA_Braum19"],
        "tip": "扎实主坦抗物理装，直接给阵容主坦替代反甲/板甲即可。",
    },
    "DA_Artifact_CappaJuice": {
        "role": "carry_ap",
        "tag": "高法强爆发与功能增益",
        "replaces": ["DA_RabadonsDeathcap", "DA_JeweledGauntlet", "DA_ArchangelsStaff"],
        "champions": ["DA_Mel19", "DA_19_Ahri", "DA_Taliyah19", "DA_Gwen19", "DA_Vladimir19", "DA_MissFortune19"],
        "tip": "给纯法系技能主C替代帽子/法爆，梅尔/阿狸/塔莉垭/格温均可直接佩戴。",
    },
    "DA_Artifact_SeekersArmguard": {
        "role": "carry_ap",
        "tag": "击杀叠加双抗法强法战装",
        "replaces": ["DA_TitansResolve", "DA_ArchangelsStaff", "DA_Crownguard", "DA_RabadonsDeathcap"],
        "champions": ["DA_Gwen19", "DA_Vladimir19", "DA_Swain19", "DA_AkaliKDA19", "DA_Evelynn19", "DA_Rell19"],
        "tip": "前排法系战士核心神器：收割越猛越肉，格温/弗拉基米尔/斯维因/阿卡丽必抢。",
    },
    "DA_Artifact_DeathsDefiance": {
        "role": "carry_melee",
        "tag": "一半伤害转流血防被秒+吸血",
        "replaces": ["DA_Bloodthirster", "DA_SteraksGage", "DA_HandOfJustice", "DA_EdgeOfNight"],
        "champions": ["DA_Mordekaiser19", "DA_Yone19", "DA_Yasuo19", "DA_LeeSin19", "DA_Qiyana19", "DA_Briar19"],
        "tip": "近战主C防瞬间蒸发神装，相当于强化版饮血+免秒，莫德凯撒/永恩/奇亚娜/亚索极适配。",
    },
    "DA_Artifact_Manazane": {
        "role": "carry_ap",
        "tag": "首次施法后狂回120蓝连放技能",
        "replaces": ["DA_SpearOfShojin", "DA_BlueBuff", "DA_NashorsTooth", "DA_ArchangelsStaff"],
        "champions": ["DA_Mel19", "DA_Taliyah19", "DA_MissFortune19", "DA_Janna19", "DA_Sona19", "DA_Alune19"],
        "tip": "高蓝耗大招流主C核爆神器：开局连甩两三个大招直接清屏，梅尔/塔莉垭/厄运小姐/娑娜质变。",
    },
    "DA_Artifact_VoidGauntlet": {
        "role": "carry_ap",
        "tag": "法系暴击穿透输出装",
        "replaces": ["DA_JeweledGauntlet", "DA_VoidStaff", "DA_RabadonsDeathcap", "DA_HandOfJustice"],
        "champions": ["DA_Mel19", "DA_19_Ahri", "DA_Taliyah19", "DA_Gwen19", "DA_Syndra19", "DA_Aurora19"],
        "tip": "直接替代法爆/法穿给法系主C，解放暴击装备格。",
    },
    "DA_Artifact_SilvermereDawn": {
        "role": "carry_melee",
        "tag": "巨额攻击双抗免控+普攻眩晕",
        "replaces": ["DA_SteraksGage", "DA_Deathblade", "DA_Quicksilver", "DA_TitansResolve"],
        "champions": ["DA_Wukong19", "DA_LeeSin19", "DA_Mordekaiser19", "DA_Vi19", "DA_Graves19", "DA_Qiyana19"],
        "tip": "注意会锁定 0.5 攻速！千万别给吃攻速的射手，只给高技能倍率/近战一击必杀战士（悟空/李青/奇亚娜/蔚）。",
    },
    "DA_Artifact_AegisOfDusk": {
        "role": "tank",
        "tag": "高魔抗减双抗功能主坦装",
        "replaces": ["DA_DragonsClaw", "DA_Evenshroud", "DA_IonicSpark", "DA_GargoyleStoneplate"],
        "champions": ["DA_Yorick19", "DA_Leona19", "DA_Thresh19", "DA_Zac19", "DA_KSante19", "DA_Garen19"],
        "tip": "扎实前排魔抗功能坦装，面对多法系局直接给主坦替代龙牙/离子火花。",
    },
    "DA_Artifact_LudensTempest": {
        "role": "carry_ap",
        "tag": "溢伤溅射清场爆发",
        "replaces": ["DA_RabadonsDeathcap", "DA_JeweledGauntlet", "DA_GiantSlayer", "DA_Morellonomicon"],
        "champions": ["DA_19_Ahri", "DA_Jhin19", "DA_Aurora19", "DA_Taliyah19", "DA_Mel19", "DA_Syndra19"],
        "tip": "单点高溢伤核爆神器：溢出伤害全额溅射周围，给阿狸/烬/阿萝拉等高单发爆发主C能一枪炸死一片。",
    },
    "DA_Artifact_RapidFireCannon": {
        "role": "carry_melee",
        "tag": "加攻击距离+击杀继续增射程",
        "replaces": ["DA_GuinsoosRageblade", "DA_RedBuff", "DA_Quicksilver", "DA_GiantSlayer"],
        "champions": ["DA_Mordekaiser19", "DA_Yone19", "DA_Yasuo19", "DA_Qiyana19", "DA_Viego19", "DA_Briar19"],
        "tip": "近战战士变远程无伤输出神器：让莫德凯撒/永恩/亚索/奇亚娜站在二排安全输出，避免暴毙。",
    },
    "DA_Artifact_ForbiddenIdol": {
        "role": "tank",
        "tag": "护盾值50%永久转为最大生命",
        "replaces": ["DA_WarmogsArmor", "DA_SpiritVisage", "DA_GargoyleStoneplate", "DA_Crownguard"],
        "champions": ["DA_Garen19", "DA_Rell19", "DA_Thresh19", "DA_Amumu19", "DA_Rakan19", "DA_Yorick19"],
        "tip": "仅推荐给自带高频高额护盾的坦克（盖伦/芮尔/洛）或配护卫/护盾海克斯，普通坦戴收益一般。",
    },
}


def _strip_html(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", str(text or ""))).strip()


def artifact_stats_table(catalog) -> dict[str, dict]:
    """Compute real S19 placement stats (avg, top4, win, count, tier S/A/B/C) for all 32 artifacts."""
    items = (catalog.entities.get("items") or {}) if catalog else {}
    raw_results = ((catalog.pack.get("raw") or {}).get("items_stats") or {}).get("results") or [] if catalog else []
    places_by_id = {
        r["itemName"]: r.get("places")
        for r in raw_results
        if isinstance(r, dict) and r.get("itemName") and isinstance(r.get("places"), list)
    }

    table: dict[str, dict] = {}
    for iid, ent in items.items():
        if not is_artifact_item(iid):
            continue
        places = places_by_id.get(iid) or []
        cnt = sum(places) if len(places) == 8 else 0
        # Mild Bayesian smoothing toward 4.5 with prior=100 games so low-sample patches stay sane.
        if cnt > 0:
            avg = (sum((idx + 1) * c for idx, c in enumerate(places)) + 4.5 * 100) / (cnt + 100)
            top4 = sum(places[:4]) / cnt
            win = places[0] / cnt
        else:
            avg, top4, win = 4.35, 0.52, 0.13

        if avg <= 4.10:
            tier, base_score = "S", 4.0
        elif avg <= 4.26:
            tier, base_score = "A", 3.0
        elif avg <= 4.40:
            tier, base_score = "B", 2.0
        else:
            tier, base_score = "C", 1.0

        prof = ARTIFACT_PROFILES.get(iid) or {}
        table[iid] = {
            "id": iid,
            "name": ent.get("name") or catalog.name(iid),
            "description": _strip_html(ent.get("description") or ""),
            "count": int(cnt),
            "avg": round(avg, 2),
            "top4": round(top4, 4),
            "win": round(win, 4),
            "tier": tier,
            "base_score": base_score,
            "role": prof.get("role", "flex"),
            "tag": prof.get("tag", "奥恩神器"),
            "replaces": list(prof.get("replaces") or []),
            "champions": [u for u in (prof.get("champions") or []) if u in (catalog.entities.get("champions") or {})],
            "tip": prof.get("tip", ""),
        }
    return table


def _comp_role_slots(comp_details: dict, catalog) -> list[dict]:
    """Extract ordered (role, unit_id, unit_name, item_ids) slots for a comp (主C, 主坦, 副C, 副坦)."""
    gear = comp_details.get("gear") or []
    slots = []
    seen_uids = set()
    for role, group in list(core_gear(gear)) + list(secondary_gear(gear)):
        u = group.get("unit") or {}
        uid = u.get("id")
        if not uid or uid in seen_uids:
            continue
        seen_uids.add(uid)
        item_ids = [base_item_id(it.get("id")) for it in (group.get("summary") or [])[:3] if it.get("id")]
        slots.append({
            "role": role,
            "unit_id": uid,
            "unit_name": u.get("name") or (catalog.name(uid) if catalog else uid),
            "item_ids": item_ids,
        })
    return slots


def _best_comps_for_artifact(catalog, artifact_id: str, stats_row: dict, source: str = "metatft", limit: int = 3) -> list[dict]:
    """Find the top S19 comps that spike hardest with a given artifact."""
    if not catalog:
        return []
    lib = CompLibrary(catalog, source if source in ("metatft", "academy") else "metatft")
    sig_champs = set(stats_row.get("champions") or ())
    rep_set = set(stats_row.get("replaces") or ())
    role = stats_row.get("role", "flex")
    scored = []
    for cid in lib.comps:
        det = lib.details(cid)
        if not det:
            continue
        slots = _comp_role_slots(det, catalog)
        if not slots:
            continue
        best_match = None
        for idx, sl in enumerate(slots):
            uid = sl["unit_id"]
            is_primary = sl["role"] in ("主C", "主坦")
            is_carry = sl["role"] in ("主C", "副C")
            is_tank = sl["role"] in ("主坦", "副坦")
            role_ok = (
                role == "flex"
                or (role == "tank" and is_tank)
                or (role != "tank" and is_carry)
            )
            sig_hit = uid in sig_champs
            rep_hit = next((iid for iid in (stats_row.get("replaces") or ()) if iid in sl["item_ids"]), None)
            pts = 0.0
            if sig_hit:
                pts += 2.2 if is_primary else 1.1
            if role_ok and rep_hit:
                pts += 1.0 if is_primary else 0.45
            elif role_ok and is_primary:
                pts += 0.35
            if pts > 0 and (best_match is None or pts > best_match[0]):
                best_match = (pts, sl, rep_hit, sig_hit)
        if best_match and best_match[0] >= 1.5:
            st = det.get("stats") or {}
            c_avg = float(st["avg"]) if isinstance(st.get("avg"), (int, float)) else 4.6
            scored.append({
                "id": cid,
                "name": det["name"],
                "avg": round(c_avg, 2),
                "holder_id": best_match[1]["unit_id"],
                "holder_name": best_match[1]["unit_name"],
                "holder_role": best_match[1]["role"],
                "replaces_id": best_match[2],
                "replaces_name": catalog.name(best_match[2]) if best_match[2] else None,
                "sig_hit": best_match[3],
                "_score": best_match[0] + max(0.0, (4.8 - c_avg) * 0.45),
            })
    scored.sort(key=lambda r: (-r["_score"], r["avg"], r["name"]))
    return scored[:limit]


def recommend_artifact_for_comp(catalog, artifact_id: str, comp_details: dict | None = None, *, stats_table: dict | None = None) -> dict:
    """Evaluate how well an artifact fits a specific comp (or general meta when unlocked)."""
    table = stats_table if stats_table is not None else artifact_stats_table(catalog)
    info = table.get(artifact_id)
    if not info:
        return {
            "id": artifact_id,
            "name": catalog.name(artifact_id) if catalog else str(artifact_id),
            "tier": "B", "avg": 4.35, "top4": 0.52, "win": 0.13,
            "fit_delta": 0.0, "fit_tag": None, "fit_tone": None,
            "holder_id": None, "holder_name": None, "holder_role": None,
            "replaces_id": None, "replaces_name": None, "reason": "暂无该神器数据",
        }

    base_out = {
        "id": artifact_id,
        "name": info["name"],
        "tier": info["tier"],
        "avg": info["avg"],
        "top4": info["top4"],
        "win": info["win"],
        "count": info["count"],
        "tag": info["tag"],
        "tip": info["tip"],
        "champions": info["champions"],
        "fit_delta": 0.0,
        "fit_tag": None,
        "fit_tone": None,
        "holder_id": None,
        "holder_name": None,
        "holder_role": None,
        "replaces_id": None,
        "replaces_name": None,
        "reason": info["tip"] or info["tag"],
    }
    if not comp_details:
        return base_out

    slots = _comp_role_slots(comp_details, catalog)
    sig_champs = set(info["champions"])
    rep_set = set(info["replaces"])
    role = info["role"]

    best_slot = None
    best_delta = -1.0
    best_rep = None
    best_sig = False

    for sl in slots:
        uid = sl["unit_id"]
        is_primary = sl["role"] in ("主C", "主坦")
        is_carry = sl["role"] in ("主C", "副C")
        is_tank = sl["role"] in ("主坦", "副坦")
        role_match = (
            role == "flex"
            or (role == "tank" and is_tank)
            or (role != "tank" and is_carry)
        )
        sig_hit = uid in sig_champs
        rep_hit = next((iid for iid in info["replaces"] if iid in sl["item_ids"]), None)

        d = 0.0
        if sig_hit:
            d += 1.35 if is_primary else 0.70
            if rep_hit:
                d += 0.35
        elif role_match and rep_hit:
            d += 0.85 if is_primary else 0.40
        elif role_match and is_primary:
            d += 0.25 if role == "flex" else 0.15
        else:
            d -= 0.45

        if best_slot is None or d > best_delta:
            best_slot = sl
            best_delta = d
            best_rep = rep_hit
            best_sig = sig_hit

    if best_slot is None:
        return base_out

    rep_name = catalog.name(best_rep) if best_rep else None
    holder_txt = f"{best_slot['role']} {best_slot['unit_name']}"
    rep_txt = f"（替 {rep_name}）" if rep_name else ""

    if best_sig and best_slot["role"] in ("主C", "主坦"):
        fit_tag, fit_tone = "绝配神器", "gold"
        reason = f"极配 {holder_txt}{rep_txt} · {info['tag']}"
    elif best_delta >= 0.65:
        fit_tag, fit_tone = "适配阵容", "good"
        reason = f"推荐给 {holder_txt}{rep_txt} · {info['tag']}"
    elif best_delta >= 0.15:
        fit_tag, fit_tone = "可用过渡", None
        reason = f"可给 {holder_txt}{rep_txt}"
    else:
        fit_tag, fit_tone = "与阵偏离", "warn"
        reason = f"与当前核心定位不太契合（偏{info['tag']}）"

    return {
        **base_out,
        "fit_delta": round(best_delta, 2),
        "fit_tag": fit_tag,
        "fit_tone": fit_tone,
        "holder_id": best_slot["unit_id"],
        "holder_name": best_slot["unit_name"],
        "holder_role": best_slot["role"],
        "replaces_id": best_rep,
        "replaces_name": rep_name,
        "reason": reason,
    }


def compare_artifact_choices(catalog, choice_ids: list[str], target_comp: str | None = None, *, source: str = "metatft") -> dict:
    """Rank 2-4 Artifact Anvil choices for the live overlay."""
    table = artifact_stats_table(catalog)
    comp_details = None
    if target_comp and catalog:
        for src in (source, "metatft", "academy"):
            if src not in ("metatft", "academy"):
                continue
            lib = CompLibrary(catalog, src)
            comp_details = lib.details(target_comp)
            if comp_details:
                break

    ranked = []
    for slot_idx, aid in enumerate(choice_ids[:4]):
        if not aid:
            ranked.append({
                "slot": slot_idx, "id": "", "name": "未确认", "tier": "?", "avg": 9.0,
                "score": -9.0, "fit_tag": None, "fit_tone": None,
                "summary": "暂未识别该神器选项", "reasons": [],
            })
            continue
        ev = recommend_artifact_for_comp(catalog, aid, comp_details, stats_table=table)
        # Combine real MetaTFT average placement score with comp-specific fit delta
        meta_score = max(0.0, (4.75 - ev["avg"]) * 3.0) + table.get(aid, {}).get("base_score", 2.0) * 0.4
        total_score = round(meta_score + (ev["fit_delta"] if comp_details else 0.0), 3)
        pivot_comps = [] if comp_details else _best_comps_for_artifact(catalog, aid, table.get(aid, {}), source=source, limit=2)
        if comp_details:
            summary = ev["reason"]
        elif pivot_comps:
            comp_str = " / ".join(c["name"] for c in pivot_comps)
            summary = f"天胡直通：{comp_str}"
        else:
            champ_str = "、".join(catalog.name(u) for u in ev["champions"][:3])
            summary = f"强配：{champ_str}" if champ_str else ev["tag"]
        ranked.append({
            "slot": slot_idx,
            **ev,
            "score": total_score,
            "summary": summary,
            "pivot_comps": pivot_comps,
            "reasons": [ev["reason"], ev["tip"]] if ev["tip"] and ev["tip"] != ev["reason"] else [ev["reason"]],
        })

    ranked.sort(key=lambda r: (-r["score"], r["avg"]))
    best = next((r for r in ranked if r.get("id")), None)
    action = f"优先选「{best['name']}」" if best else "等待识别神器四选一"
    return {
        "target_name": comp_details["name"] if comp_details else None,
        "action": action,
        "best": best,
        "choices": ranked,
    }


def best_artifacts_for_comp(catalog, comp_details: dict, *, limit: int = 6) -> list[dict]:
    """Return the highest-value artifacts for a given comp (for the S19 Tools Artifact Lookup)."""
    if not catalog or not comp_details:
        return []
    table = artifact_stats_table(catalog)
    scored = []
    for aid, info in table.items():
        ev = recommend_artifact_for_comp(catalog, aid, comp_details, stats_table=table)
        if ev["fit_delta"] >= 0.45:
            meta_score = max(0.0, (4.75 - info["avg"]) * 2.5)
            scored.append({**ev, "total_score": round(ev["fit_delta"] * 1.4 + meta_score, 3)})
    scored.sort(key=lambda r: (-r["total_score"], r["avg"]))
    return scored[:limit]


def artifact_comp_bonus(catalog, held_artifacts: list[str], comp_details: dict, *, stats_table: dict | None = None) -> tuple[float, list[str]]:
    """Compute board-direction fit bonus & concise reasons for held artifacts."""
    if not held_artifacts or not comp_details:
        return 0.0, []
    table = stats_table if stats_table is not None else artifact_stats_table(catalog)
    total_bonus = 0.0
    reasons = []
    for aid in dict.fromkeys(held_artifacts):
        if not is_artifact_item(aid):
            continue
        ev = recommend_artifact_for_comp(catalog, aid, comp_details, stats_table=table)
        if ev["fit_tone"] == "gold":
            total_bonus += 0.16
            reasons.append(f"已持有绝配神器【{ev['name']}】· {ev['reason']}")
        elif ev["fit_tone"] == "good":
            total_bonus += 0.09
            reasons.append(f"已持有适配神器【{ev['name']}】· {ev['reason']}")
    return min(0.24, round(total_bonus, 3)), reasons[:2]
