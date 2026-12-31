import concurrent.futures
from copy import deepcopy
from datetime import datetime, timezone
from contextvars import copy_context
import gzip
import json
import re
import sys
import threading
import urllib.request
import uuid
from urllib.parse import urlparse
from pathlib import Path

from . import GITHUB_REPO
from .models import now
from . import diagnostics as debug


if getattr(sys, "frozen", False):
    ROOT = Path(sys.executable).resolve().parent
    BUNDLE_ROOT = Path(getattr(sys, "_MEIPASS", ROOT))
else:
    ROOT = Path(__file__).resolve().parent.parent
    BUNDLE_ROOT = ROOT
DATA = ROOT / "data"
ASSETS = BUNDLE_ROOT / "tft_assistant" / "assets"
if not ASSETS.exists():
    ASSETS = Path(__file__).resolve().parent / "assets"
HTTP_HEADERS = {"User-Agent": "TFTDecisionEngine/0.1 (local desktop)", "Accept": "application/json"}
DDRAGON_VERSIONS_URL = "https://ddragon.leagueoflegends.com/api/versions.json"
SOURCES = {
    "comps": "https://api-hc.metatft.com/tft-comps-api/comps_data",
    "stats": "https://api-hc.metatft.com/tft-comps-api/comps_stats",
    "items_stats": "https://api-hc.metatft.com/tft-stat-api/items",
    "unit_items": "https://api-hc.metatft.com/tft-comps-api/unit_items_processed",
    "tiers": "https://api-hc.metatft.com/tft-stat-api/augments_tiers",
}

METATFT_RANK_ORDER: tuple[str, ...] = ("all", "emerald", "diamond", "master", "gm")
METATFT_RANK_TIERS: dict[str, dict] = {
    "all": {
        "label": "全分段",
        "api_rank": None,
        "min_samples": 1000,
        "prior_samples": 1000,
    },
    "emerald": {
        "label": "翡翠+",
        "api_rank": "EMERALD,DIAMOND,MASTER,GRANDMASTER,CHALLENGER",
        "min_samples": 500,
        "prior_samples": 600,
    },
    "diamond": {
        "label": "钻石+",
        "api_rank": "DIAMOND,MASTER,GRANDMASTER,CHALLENGER",
        "min_samples": 200,
        "prior_samples": 300,
    },
    "master": {
        "label": "大师+",
        "api_rank": "MASTER,GRANDMASTER,CHALLENGER",
        "min_samples": 80,
        "prior_samples": 150,
    },
    "gm": {
        "label": "宗师+",
        "api_rank": "GRANDMASTER,CHALLENGER",
        "min_samples": 30,
        "prior_samples": 80,
    },
}


def normalize_metatft_rank(rank_key: str | None) -> str:
    key = str(rank_key or "all").strip().lower()
    return key if key in METATFT_RANK_TIERS else "all"


def metatft_rank_label(rank_key: str | None) -> str:
    return str(METATFT_RANK_TIERS[normalize_metatft_rank(rank_key)]["label"])


def metatft_stats_url(rank_key: str | None) -> str:
    norm = normalize_metatft_rank(rank_key)
    api_rank = METATFT_RANK_TIERS[norm].get("api_rank")
    if not api_rank:
        return SOURCES["stats"]
    return f"{SOURCES['stats']}?queue=1100&rank={api_rank}"


def fetch_metatft_rank_stats(
    ranks: tuple[str, ...] = ("emerald", "diamond", "master", "gm"),
    *,
    expected_cluster_id=None,
    expected_set: str | None = None,
    expected_queue=None,
) -> dict[str, dict]:
    """Concurrently fetch rank-filtered MetaTFT comps_stats payloads, degrading gracefully per rank."""
    target_ranks = [r for r in ranks if r in METATFT_RANK_TIERS and r != "all"]
    if not target_ranks:
        return {}
    out: dict[str, dict] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(target_ranks))) as executor:
        futs = {
            executor.submit(copy_context().run, get_json, metatft_stats_url(rk)): rk
            for rk in target_ranks
        }
        for fut in concurrent.futures.as_completed(futs):
            rk = futs[fut]
            try:
                payload = fut.result()
            except Exception as error:
                debug.record("data.rank_stats_failed", rank=rk, error=str(error))
                continue
            if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
                continue
            if expected_set and payload.get("tft_set") != expected_set:
                continue
            if expected_queue is not None and payload.get("queue_id") != expected_queue:
                continue
            if expected_cluster_id is not None and str(payload.get("cluster_id")) != str(expected_cluster_id):
                continue
            out[rk] = payload
    return out


def apply_metatft_rank(base_catalog: "Catalog", rank_key: str | None) -> "Catalog":
    """Return a Catalog view using rank-filtered MetaTFT comps_stats when available (non-destructive)."""
    if base_catalog is None or base_catalog.pack.get("client_mode") == "jcc":
        return base_catalog
    norm = normalize_metatft_rank(rank_key)
    tier_cfg = METATFT_RANK_TIERS[norm]
    raw = base_catalog.pack.get("raw") or {}
    if norm == "all":
        if base_catalog.pack.get("metatft_rank", "all") == "all":
            return base_catalog
        pack = deepcopy(base_catalog.pack)
        pack["metatft_rank"] = "all"
        pack.pop("metatft_rank_fallback", None)
        meta = dict(pack.get("statistics_metadata") or {})
        meta["rank_key"] = "all"
        meta["rank_filter"] = tier_cfg["label"]
        meta["min_samples"] = tier_cfg["min_samples"]
        meta["prior_samples"] = tier_cfg["prior_samples"]
        pack["statistics_metadata"] = meta
        return Catalog(pack)

    stats_by_rank = raw.get("stats_by_rank") if isinstance(raw.get("stats_by_rank"), dict) else {}
    rank_stats = stats_by_rank.get(norm)
    base_cluster = ((raw.get("comps") or {}).get("cluster_id"))
    valid_rank = (
        isinstance(rank_stats, dict)
        and isinstance(rank_stats.get("results"), list)
        and len(rank_stats["results"]) > 1
        and (base_cluster is None or rank_stats.get("cluster_id") is None or str(rank_stats.get("cluster_id")) == str(base_cluster))
    )
    if not valid_rank:
        pack = deepcopy(base_catalog.pack)
        pack["_rank_overlay"] = True
        pack["metatft_rank"] = norm
        pack["metatft_rank_fallback"] = True
        meta = dict(pack.get("statistics_metadata") or {})
        meta["rank_key"] = "all"
        meta["rank_filter"] = f"{tier_cfg['label']}（未缓存，暂显全分段）"
        pack["statistics_metadata"] = meta
        return Catalog(pack)

    pack = deepcopy(base_catalog.pack)
    pack["_rank_overlay"] = True
    pack["metatft_rank"] = norm
    pack.pop("metatft_rank_fallback", None)
    pack.setdefault("raw", {})["stats"] = deepcopy(rank_stats)
    pack["statistics_metadata"] = statistics_metadata(rank_stats, rank_key=norm)
    min_s = int(tier_cfg["min_samples"])
    prior_s = int(tier_cfg["prior_samples"])
    pack["comps"] = normalize_comps(Catalog(pack), min_samples=min_s, prior_samples=prior_s)
    return Catalog(pack)


def rankings_mirror_urls(season: int) -> tuple[str, ...]:
    """Return China-accessible multi-CDN mirror URLs for daily gzipped rankings snapshots."""
    tag = f"rankings-s{int(season)}"
    fname = f"rankings_s{int(season)}.json.gz"
    raw_url = f"https://raw.githubusercontent.com/{GITHUB_REPO}/{tag}/{fname}"
    return (
        f"https://edgeone.gh-proxy.com/{raw_url}",
        f"https://gh-proxy.org/{raw_url}",
        f"https://gh-proxy.com/{raw_url}",
        f"https://fastly.jsdelivr.net/gh/{GITHUB_REPO}@{tag}/{fname}",
        f"https://gcore.jsdelivr.net/gh/{GITHUB_REPO}@{tag}/{fname}",
        f"https://testingcf.jsdelivr.net/gh/{GITHUB_REPO}@{tag}/{fname}",
        raw_url,
    )


def fetch_rankings_mirror(season: int, timeout: float = 6.0) -> dict | None:
    """Concurrently race China CDN mirrors for the daily S19 rankings snapshot."""
    urls = rankings_mirror_urls(season)

    def _get(url: str) -> dict | None:
        try:
            req = urllib.request.Request(url, headers={**HTTP_HEADERS, "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if getattr(resp, "status", 200) >= 400:
                    return None
                raw = resp.read(16 * 1024 * 1024)
            if not raw:
                return None
            if raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
            data = json.loads(raw.decode("utf-8"))
            if isinstance(data, dict) and int(data.get("season") or 0) == int(season) and isinstance(data.get("academy"), dict):
                data["_mirror_url"] = url
                return data
        except Exception:
            return None
        return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(7, len(urls))) as pool:
        futs = [pool.submit(_get, u) for u in urls]
        for fut in concurrent.futures.as_completed(futs):
            res = fut.result()
            if res is not None:
                return res
    return None


def atomic_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid.uuid4().hex + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def get_json(url: str) -> dict:
    request = urllib.request.Request(url, headers=HTTP_HEADERS)
    with debug.operation("data.fetch", url=url):
        with urllib.request.urlopen(request, timeout=25) as response:
            result = json.load(response)
            debug.record("data.response", url=url, status=response.status,
                         content_length=response.headers.get("Content-Length"))
            return result


def get_recipes(season: int) -> list[list[str]]:
    request = urllib.request.Request(f"https://tactics.tools/info/items/{season}", headers={"User-Agent": HTTP_HEADERS["User-Agent"]})
    with urllib.request.urlopen(request, timeout=25) as response:
        html = response.read().decode("utf-8")
    cards = re.split(r'<div class="[^"]*p-4 rounded text-white1[^"]*">', html)[1:]
    recipes = []
    for card in cards:
        images = re.findall(r'<img[^>]+src="(https://ap\.tft\.tools/img/items_[^"]+)"', card)
        identifiers = [Path(urlparse(url).path).stem for url in images]
        if len(identifiers) == 3 and all("Component_" in value for value in identifiers[1:]):
            recipes.append(identifiers)
    if len(recipes) < 10:
        raise ValueError("公开配方表结构变化，暂不生成合成建议")
    return recipes


def normalized(text: str) -> str:
    return re.sub(r"[\s·•．.。、「」()（）【】\[\]：:，,\-_]", "", text).casefold()


def api_alias(identifier: str, season: int) -> str:
    value = re.sub(r"^(?:DA_|TFT\d+_)", "", identifier)
    value = re.sub(rf"(^|_){season}(_|$)", "_", value)
    value = re.sub(rf"{season}(?=_|$)", "", value)
    return normalized(value)


# Non-craftable S19 trait emblems omitted by Riot DataDragon tft-item.json (live in MetaTFT/in-game via Spreading Roots etc.)
_S19_SUPPLEMENTAL_EMBLEMS: dict[str, dict] = {
    "DA_Manager19_Emblem": {
        "id": "DA_Manager19_Emblem",
        "name": "经纪人纹章",
        "image": {"full": "da_manager19_emblem.png", "group": "tft-item"},
        "cdn_url": "https://cdn.metatft.com/file/metatft/items/da_manager19_emblem.png",
        "_supplemental": True,
    },
    "DA_GlitterBomb19_Emblem": {
        "id": "DA_GlitterBomb19_Emblem",
        "name": "高能流行纹章",
        "image": {"full": "da_glitterbomb19_emblem.png", "group": "tft-item"},
        "cdn_url": "https://cdn.metatft.com/file/metatft/items/da_glitterbomb19_emblem.png",
        "_supplemental": True,
    },
}


class Catalog:
    def __init__(self, pack: dict):
        self.pack = pack
        self.season = pack["season"]
        self.patch = pack["patch"]
        self.version = pack["version"]
        self.updated_at = pack["fetched_at"]
        self.snapshot = pack.get("snapshot")
        self.entities = pack["entities"]
        if self.season == 19 and isinstance(self.entities.get("items"), dict):
            items_map = self.entities["items"]
            for eid, einfo in _S19_SUPPLEMENTAL_EMBLEMS.items():
                if eid not in items_map:
                    items_map[eid] = dict(einfo)
        self._aliases = {}
        self._augment_stems: dict[str, set[str]] = {}
        from .i18n import to_simplified, tw_entity_aliases
        _roman_trans = str.maketrans({"Ⅰ": "I", "Ⅱ": "II", "Ⅲ": "III"})
        for kind, entries in self.entities.items():
            index = {}
            tw_map = tw_entity_aliases(kind)
            for identifier, entry in entries.items():
                variants = [identifier, api_alias(identifier, self.season), entry["name"]]
                variants.extend(tw_map.get(identifier) or ())
                for text in variants:
                    index.setdefault(normalized(text), set()).add(identifier)
                if kind == "champions" and entry["name"] == "卡蜜尔":
                    index.setdefault(normalized("卡密尔"), set()).add(identifier)
                if kind == "augments":
                    stem_sources = [entry["name"], *(tw_map.get(identifier) or ())]
                    for raw_name in stem_sources:
                        if not raw_name:
                            continue
                        norm_aug = normalized(str(raw_name).translate(_roman_trans))
                        stem = re.sub(r"(?:iii|ii|i|\+\+|\+|！|!)$", "", norm_aug)
                        if len(stem) >= 2:
                            self._augment_stems.setdefault(stem, set()).add(identifier)
            self._aliases[kind] = index
        if str(self.pack.get("client_mode") or "").lower() == "jcc" and "augments" in self._aliases:
            from .jcc_data import _JCC_AUGMENT_ALIASES
            aug_index = self._aliases["augments"]
            for jcc_alias, tft_name in _JCC_AUGMENT_ALIASES.items():
                target_id = self.resolve(tft_name, "augments")
                if not target_id:
                    continue
                # In Golden Spatula (JCC) mode, official JCC CN renames (e.g. '爆点' -> DA_TheDrop)
                # take precedence over conflicting zh_MY translations (e.g. '爆点' -> DA_Sett19_HeroAugment).
                norm_alias = normalized(jcc_alias.translate(_roman_trans))
                if norm_alias:
                    aug_index[norm_alias] = {target_id}
                stem_alias = re.sub(r"(?:iii|ii|i|\+\+|\+|！|!)$", "", norm_alias)
                if len(stem_alias) >= 2:
                    self._augment_stems.setdefault(stem_alias, set()).add(target_id)

    @staticmethod
    def _augment_tier1_base(text: str) -> str | None:
        raw = str(text or "").strip().translate(str.maketrans({"Ⅰ": "I", "Ⅱ": "II", "Ⅲ": "III"}))
        if not raw:
            return None
        # Strip an explicit trailing Tier-I Roman numeral ('拥抱Ⅰ', '拥抱 I', 'DropI') without touching II/III or all-caps English words.
        stripped = re.sub(r"(?<![IA-Z])\s*I\s*$", "", raw)
        if stripped != raw and len(stripped.strip()) >= 2:
            return stripped.strip()
        return None

    def resolve(self, text: str, kind: str) -> str | None:
        if kind == "augments" and isinstance(text, str):
            raw_t = text.strip()
            m_sid = re.fullmatch(r"SYNTH_GOLD_(\d{1,3})", raw_t)
            if m_sid:
                return f"SYNTH_GOLD_{int(m_sid.group(1))}"
            m_cn = re.fullmatch(r"(?:立刻|立即)?[获獲]得\s*(\d{1,3})\s*金[币幣]", raw_t)
            if m_cn:
                amt = int(m_cn.group(1))
                if 5 <= amt <= 200:
                    return f"SYNTH_GOLD_{amt}"
        if text in self.entities[kind]:
            return text
        legacy_season = re.match(r"TFT(\d+)_", text)
        if kind == "champions" and legacy_season and int(legacy_season[1]) != self.season:
            return None
        found = self._aliases[kind].get(normalized(text), set())
        if not found:
            from .i18n import to_simplified
            simp = to_simplified(text)
            if simp != text:
                found = self._aliases[kind].get(normalized(simp), set())
        if not found:
            found = self._aliases[kind].get(api_alias(text, self.season), set())
        if not found and kind == "augments" and isinstance(text, str):
            t1_base = self._augment_tier1_base(text)
            if t1_base:
                found = self._aliases[kind].get(normalized(t1_base), set())
                if not found:
                    from .i18n import to_simplified
                    simp_b = to_simplified(t1_base)
                    if simp_b != t1_base:
                        found = self._aliases[kind].get(normalized(simp_b), set())
            if not found:
                raw_roman = text.strip().translate(str.maketrans({"Ⅰ": "I", "Ⅱ": "II", "Ⅲ": "III"}))
                # Only use unique stem fallback when input has no explicit II/III tier suffix (e.g. '蘑菇大礼包' -> '蘑菇大礼包 II').
                if not re.search(r"(?:II|III)\s*$", raw_roman, re.IGNORECASE):
                    norm_key = normalized(raw_roman)
                    found = self._augment_stems.get(norm_key, set())
                    if not found:
                        from .i18n import to_simplified
                        simp_r = to_simplified(raw_roman)
                        if simp_r != raw_roman:
                            found = self._augment_stems.get(normalized(simp_r), set())
        return next(iter(found)) if len(found) == 1 else None

    def resolve_candidates(self, text: str, kind: str) -> list[str]:
        """Return all exact/alias catalog IDs matching text (preserves homonym groups for disambiguation)."""
        exact = self.resolve(text, kind)
        if exact:
            return [exact]
        if not text or kind not in self._aliases:
            return []
        found = self._aliases[kind].get(normalized(text), set())
        if not found:
            from .i18n import to_simplified
            simp = to_simplified(text)
            if simp != text:
                found = self._aliases[kind].get(normalized(simp), set())
        if not found:
            found = self._aliases[kind].get(api_alias(text, self.season), set())
        if not found and kind == "augments" and isinstance(text, str):
            t1_base = self._augment_tier1_base(text)
            if t1_base:
                found = self._aliases[kind].get(normalized(t1_base), set())
                if not found:
                    from .i18n import to_simplified
                    simp_b = to_simplified(t1_base)
                    if simp_b != t1_base:
                        found = self._aliases[kind].get(normalized(simp_b), set())
        return sorted(found)

    def name(self, identifier: str) -> str:
        if isinstance(identifier, str) and identifier.startswith("SYNTH_GOLD_"):
            amt = identifier[len("SYNTH_GOLD_"):]
            if amt.isdigit():
                return f"获得{amt}金币"
        for entries in self.entities.values():
            if identifier in entries:
                return entries[identifier]["name"]
        return identifier

    def match_ocr(self, text: str, kind: str) -> str | None:
        exact = self.resolve(text, kind)
        if exact:
            return exact
        # OCR guesses are deliberately conservative. Unrecognized names remain unknown.
        from .i18n import to_simplified
        clean = normalized(text)
        clean_simp = normalized(to_simplified(text))
        matches = set()
        for key, identifiers in self._aliases[kind].items():
            if len(key) >= 3 and not key.isascii() and (key in clean or (clean_simp != clean and key in clean_simp)):
                matches.update(identifiers)
        return next(iter(matches)) if len(matches) == 1 else None

    def validate_state(self, state) -> None:
        if state.season != self.season or state.patch != self.patch:
            raise ValueError("局势与数据包的赛季／补丁不一致")
        identifiers = [(u.id, "champions") for u in state.board + state.bench]
        identifiers += [(s, "champions") for s in state.shop if s]
        identifiers += [(s, "items") for s in state.items]
        identifiers += [(s, "items") for u in state.board + state.bench for s in u.items]
        identifiers += [(s, "items") for slot in state.equipment_slots for s in slot.get("items", [])]
        identifiers += [(s, "augments") for s in state.augments + state.choices]
        identifiers += [(option["item"], "items") for option in state.carousel]
        identifiers += [(option["unit"], "champions") for option in state.carousel if option.get("unit")]
        for identifier, kind in identifiers:
            if identifier not in self.entities[kind]:
                raise ValueError(f"当前版本中找不到 {identifier}")


def latest_ddragon_version(fallback: str) -> str:
    try:
        versions = get_json(DDRAGON_VERSIONS_URL)
        if isinstance(versions, list):
            for entry in versions:
                if isinstance(entry, str) and re.fullmatch(r"\d+\.\d+\.\d+", entry):
                    return entry
    except Exception as error:
        debug.record("data.ddragon_version_fallback", fallback=fallback, error=str(error))
    return fallback


class DataStore:
    def __init__(self, directory: Path = DATA):
        self.directory = directory
        self._sync_lock = threading.Lock()

    def available(self) -> list[Path]:
        return sorted(self.directory.glob("packs/*/catalog.json"))

    def load(self, path: Path | None = None) -> Catalog:
        if path is None:
            pointer = self.directory / "current.json"
            if not pointer.exists():
                raise ValueError("尚无版本数据，请点击“更新数据”")
            path = self.directory / json.loads(pointer.read_text(encoding="utf-8"))["path"]
        pack = json.loads(path.read_text(encoding="utf-8"))
        pack.setdefault("snapshot", path.parent.name)
        return Catalog(pack)

    def sync(self, season: int = 19, patch: str = "19.1", version: str = "16.23.1", *, auto_latest: bool = False) -> Catalog:
        with self._sync_lock:
            target_version = latest_ddragon_version(version) if auto_latest else version
            try:
                return self._sync(season, patch, target_version, auto_patch=auto_latest)
            except Exception:
                if auto_latest and target_version != version:
                    return self._sync(season, patch, version, auto_patch=True)
                raise

    def refresh_comps(self, catalog: Catalog, *, allow_mirror: bool = True) -> Catalog:
        """Refresh public rankings (live TFT Academy/MetaTFT with automatic China CDN mirror fallback)."""
        from .academy import PatchMismatchError, fetch as fetch_academy, newer_same_season_patch
        with self._sync_lock:
            keys = ("comps", "stats", "unit_items")
            direct_error: Exception | None = None
            academy = None
            refreshed, errors = {}, {}
            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as executor:
                futures = {key: executor.submit(copy_context().run, get_json, SOURCES[key]) for key in keys}
                academy_future = executor.submit(copy_context().run, fetch_academy, catalog)
                try:
                    academy = academy_future.result()
                except PatchMismatchError as error:
                    target_patch = newer_same_season_patch(error.source_patch, catalog.patch, catalog.season)
                    if target_patch:
                        debug.record("data.patch_upgrading", season=catalog.season,
                                     old_patch=catalog.patch, new_patch=target_patch, source_patch=error.source_patch)
                        target_version = latest_ddragon_version(catalog.version)
                        try:
                            return self._sync(catalog.season, target_patch, target_version)
                        except Exception:
                            if target_version != catalog.version:
                                return self._sync(catalog.season, target_patch, catalog.version)
                            direct_error = error
                    else:
                        direct_error = error
                except Exception as error:
                    direct_error = error

                if direct_error is None:
                    for key, future in futures.items():
                        try:
                            refreshed[key] = future.result()
                        except Exception as error:
                            errors[key] = error

            # Automatic Mainland China CDN snapshot fallback whenever direct TFT Academy fails!
            if direct_error is not None:
                if allow_mirror:
                    mirror = fetch_rankings_mirror(catalog.season)
                    if mirror and isinstance(mirror.get("academy"), dict):
                        pack = deepcopy(catalog.pack)
                        pack["academy"] = deepcopy(mirror["academy"])
                        if mirror.get("patch"):
                            pack["patch"] = str(mirror["patch"])
                        if mirror.get("recipes"):
                            pack["recipes"] = deepcopy(mirror["recipes"])
                            pack["recipe_source"] = mirror.get("recipe_source") or "TFT Academy"
                        if isinstance(mirror.get("comps"), list) and len(mirror["comps"]) >= 3:
                            pack["comps"] = deepcopy(mirror["comps"])
                        if isinstance(mirror.get("statistics_metadata"), dict):
                            pack["statistics_metadata"] = deepcopy(mirror["statistics_metadata"])
                        if isinstance(mirror.get("raw"), dict):
                            pack.setdefault("raw", {}).update(deepcopy(mirror["raw"]))
                        pack["rankings_sync_source"] = "mirror"
                        pack.setdefault("warnings", {}).pop("academy", None)
                        pack.setdefault("warnings", {}).pop("statistics", None)
                        pack["fetched_at"] = now()
                        debug.record("data.rankings_mirror_fallback_ok", season=catalog.season,
                                     mirror_url=mirror.get("_mirror_url"), direct_error=str(direct_error))
                        return self._publish(pack)
                raise direct_error

            pack = deepcopy(catalog.pack)
            try:
                if errors:
                    raise next(iter(errors.values()))
                self._validate_statistics(catalog, refreshed)
                pack.setdefault("raw", {}).update(refreshed)
                rank_stats = fetch_metatft_rank_stats(
                    expected_cluster_id=refreshed["stats"].get("cluster_id"),
                    expected_set=refreshed["stats"].get("tft_set"),
                    expected_queue=refreshed["stats"].get("queue_id"),
                )
                if rank_stats:
                    pack["raw"]["stats_by_rank"] = rank_stats
                elif isinstance(pack["raw"].get("stats_by_rank"), dict):
                    # Discard stale rank stats if cluster_id rolled over.
                    cur_cid = str(refreshed["stats"].get("cluster_id"))
                    pack["raw"]["stats_by_rank"] = {
                        rk: rv for rk, rv in pack["raw"]["stats_by_rank"].items()
                        if isinstance(rv, dict) and str(rv.get("cluster_id")) == cur_cid
                    }
                pack.setdefault("sources", {}).update({key: SOURCES[key] for key in keys})
                pack["statistics_metadata"] = statistics_metadata(refreshed["stats"], rank_key="all")
                pack["comps"] = normalize_comps(Catalog(pack))
                if len(pack["comps"]) < 3:
                    raise ValueError("有效阵容统计不足")
                for key in keys:
                    pack.setdefault("warnings", {}).pop(key, None)
                pack.setdefault("warnings", {}).pop("statistics", None)
            except Exception as error:
                if not academy:
                    raise
                for key in ("raw", "comps", "statistics_metadata"):
                    if key in catalog.pack:
                        pack[key] = deepcopy(catalog.pack[key])
                pack.setdefault("warnings", {})["statistics"] = "MetaTFT 补充统计未更新：" + str(error)
                debug.record("data.statistics_retained", error=str(error))
            if academy:
                previous = catalog.pack.get("academy", {}).get("updated_at")
                if previous and academy.get("updated_at") and academy["updated_at"] < previous:
                    raise ValueError("TFT Academy 源更新时间倒退，保留原参考")
                pack["academy"] = academy
                if academy.get("recipes"):
                    pack["recipes"] = deepcopy(academy["recipes"])
                    pack["recipe_source"] = "TFT Academy"
                    pack.setdefault("sources", {})["recipes"] = academy.get("sources", {}).get("item_assets", "https://tftacademy.com/tierlist/items")
                pack.setdefault("sources", {})["academy"] = academy["sources"]
                pack.setdefault("warnings", {}).pop("academy", None)
                pack["statistics_scope"] = "阵容、配装及评级以 TFT Academy 为基准；MetaTFT 终局统计单独保留，不混作指南胜率"
                pack["rankings_sync_source"] = "direct"
            pack["fetched_at"] = now()
            return self._publish(pack)

    @staticmethod
    def _validate_statistics(catalog, refreshed):
        expected_queue = catalog.pack.get("raw", {}).get("stats", {}).get("queue_id")
        if expected_queue is None:
            expected_queue = refreshed["stats"].get("queue_id")
        if expected_queue is None:
            raise ValueError("统计缺少对局模式，保留原榜单")
        for key, content in refreshed.items():
            if content.get("tft_set") != f"TFTSet{catalog.season}":
                raise ValueError(f"{key} 赛季不匹配，保留原榜单")
            if content.get("queue_id") != expected_queue:
                raise ValueError(f"{key} 对局模式不匹配，保留原榜单")
        cluster = refreshed["stats"].get("cluster_id")
        if cluster is None or str(cluster) != str(refreshed["comps"].get("cluster_id")):
            raise ValueError("阵容与统计分组不一致，保留原榜单")
        previous_update = catalog.pack.get("raw", {}).get("stats", {}).get("updated")
        source_update = refreshed["stats"].get("updated")
        if type(source_update) not in (int, float) or (type(previous_update) in (int, float) and source_update < previous_update):
            raise ValueError("源更新时间缺失或倒退，保留原榜单")

    def _publish(self, pack):
        snapshot = now().replace(":", "-") + "_" + uuid.uuid4().hex[:6]
        relative = Path("packs") / f"s{pack['season']}_{snapshot}" / "catalog.json"
        pack["snapshot"] = relative.parent.name
        atomic_json(self.directory / relative, pack)
        atomic_json(self.directory / "current.json", {"path": relative.as_posix()})
        return Catalog(pack)

    def _sync(self, season: int, patch: str, version: str, *, auto_patch: bool = False) -> Catalog:
        urls = dict(SOURCES)
        for key, filename in [("champions", "champion"), ("items", "item"), ("augments", "augments"), ("traits", "trait")]:
            urls[key] = f"https://ddragon.leagueoflegends.com/cdn/{version}/data/zh_CN/tft-{filename}.json"
        raw = {}
        errors = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as executor:
            futures = {executor.submit(copy_context().run, get_json, url): key for key, url in urls.items()}
            for future in concurrent.futures.as_completed(futures):
                key = futures[future]
                try:
                    raw[key] = future.result()
                except Exception as error:
                    errors[key] = str(error)
                    debug.record("data.source_failed", source=key, url=urls[key], error=str(error))
        essential = {"champions", "items", "augments", "traits"}
        if essential.intersection(errors):
            raise ValueError("数据更新失败，保留原数据。" + "；".join(f"{key}: {errors[key]}" for key in essential.intersection(errors)))
        for key in SOURCES:
            if key in raw and raw[key].get("tft_set") != f"TFTSet{season}":
                errors[key] = f"返回的赛季与 S{season} 不符"
                raw.pop(key)
        if "comps" in raw and "stats" in raw and str(raw["comps"].get("cluster_id")) != str(raw["stats"].get("cluster_id")):
            errors["stats"] = "阵容定义与统计分组版本不一致"
            raw.pop("stats")
        if "comps" in raw and "stats" in raw:
            rank_stats = fetch_metatft_rank_stats(
                expected_cluster_id=raw["stats"].get("cluster_id"),
                expected_set=raw["stats"].get("tft_set"),
                expected_queue=raw["stats"].get("queue_id"),
            )
            if rank_stats:
                raw["stats_by_rank"] = rank_stats
        entities = {key: raw[key]["data"] for key in ("champions", "items", "augments", "traits")}
        if not all(entities.values()):
            raise ValueError("官方实体数据为空，取消更新")
        pack = {"schema": 1, "season": season, "patch": patch, "version": version,
                "fetched_at": now(), "entities": entities, "sources": urls,
                "raw": raw, "warnings": errors,
                "statistics_scope": "MetaTFT 默认样本范围；未限定国服或大师分段"}
        pack["statistics_metadata"] = statistics_metadata(raw.get("stats", {}))
        catalog = Catalog(pack)
        pack["comps"] = normalize_comps(catalog) if "comps" in raw and "stats" in raw else []
        from .academy import PatchMismatchError, fetch as fetch_academy, newer_same_season_patch
        try:
            pack["academy"] = fetch_academy(catalog)
            pack["sources"]["academy"] = pack["academy"]["sources"]
            pack["statistics_scope"] = "阵容、配装及评级以 TFT Academy 为基准；MetaTFT 终局统计单独保留，不混作指南胜率"
        except PatchMismatchError as error:
            target_patch = newer_same_season_patch(error.source_patch, patch, season) if auto_patch else None
            if target_patch:
                pack["patch"] = target_patch
                catalog = Catalog(pack)
                pack["academy"] = fetch_academy(catalog)
                pack["sources"]["academy"] = pack["academy"]["sources"]
                pack["statistics_scope"] = "阵容、配装及评级以 TFT Academy 为基准；MetaTFT 终局统计单独保留，不混作指南胜率"
            else:
                pack["warnings"]["academy"] = str(error)
                if len(pack["comps"]) < 3:
                    raise ValueError("TFT Academy 与补充统计均未就绪，保留原数据：" + str(error)) from error
        except Exception as error:
            pack["warnings"]["academy"] = str(error)
            if len(pack["comps"]) < 3:
                raise ValueError("TFT Academy 与补充统计均未就绪，保留原数据：" + str(error)) from error
        # Portrait availability is useful but must not make valid statistics unusable.
        from .unit_identity import fetch_portraits
        try:
            count = fetch_portraits(catalog, self.directory / "assets" / "champions")
            if count < len(entities["champions"]):
                pack["warnings"]["portraits"] = f"头像参照仅就绪 {count}/{len(entities['champions'])}"
        except (OSError, ValueError) as error:
            pack["warnings"]["portraits"] = str(error)
        from .visual_attributes import fetch_items
        try:
            count = fetch_items(catalog, self.directory / "assets/items")
            if count < len(entities["items"]):
                pack["warnings"]["item_icons"] = f"装备参照仅就绪 {count}/{len(entities['items'])}"
        except (OSError, ValueError) as error:
            pack["warnings"]["item_icons"] = str(error)
        pack["tiers"] = {}
        content = raw.get("tiers", {}).get("content", {}).get("content", {})
        for tier in content.get("tierList", []):
            label = tier.get("label")
            if not label:
                continue
            for entry in tier.get("content", []):
                raw_id = entry.get("id") if isinstance(entry, dict) else None
                if not raw_id:
                    continue
                identifier = catalog.resolve(raw_id, "augments") or str(raw_id)
                pack["tiers"][identifier] = label
        if pack.get("academy", {}).get("recipes"):
            pack["recipes"] = deepcopy(pack["academy"]["recipes"])
            pack["recipe_source"] = "TFT Academy"
            pack["sources"]["recipes"] = pack["academy"]["sources"]["item_assets"]
            return self._publish(pack)
        pack["recipes"] = {}
        try:
            for recipe in get_recipes(season):
                identifiers = [catalog.resolve(identifier, "items") for identifier in recipe]
                if all(identifiers):
                    pack["recipes"][identifiers[0]] = identifiers[1:]
            pack["sources"]["recipes"] = f"https://tactics.tools/info/items/{season}"
        except Exception as error:
            pack["warnings"]["recipes"] = str(error)
            debug.record("data.source_failed", source="recipes", error=str(error))
        return self._publish(pack)


def statistics_metadata(stats, *, rank_key: str = "all"):
    norm = normalize_metatft_rank(rank_key)
    tier_cfg = METATFT_RANK_TIERS[norm]
    return {"provider": "MetaTFT", "cluster_id": stats.get("cluster_id"),
            "queue_id": stats.get("queue_id"), "tft_set": stats.get("tft_set"),
            "updated_at": datetime.fromtimestamp(stats["updated"] / 1000, timezone.utc).isoformat(timespec="seconds")
            if type(stats.get("updated")) in (int, float) else None,
            "rank_key": norm,
            "rank_filter": tier_cfg["label"],
            "min_samples": tier_cfg["min_samples"],
            "prior_samples": tier_cfg["prior_samples"],
            "region_filter": "unverified"}


def normalize_comps(catalog, *, min_samples: int | None = None, prior_samples: int | None = None):
    raw = catalog.pack["raw"]
    details = raw["comps"]["results"]["data"]["cluster_details"]
    stats = {str(row["cluster"]): row for row in raw["stats"]["results"] if row.get("cluster")}
    comps = []
    for key, detail in details.items():
        units = [catalog.resolve(text.strip(), "champions") for text in detail.get("units_string", "").split(",")]
        units = [unit for unit in units if unit]
        places = stats.get(str(key), {}).get("places", [])[:8]
        if not units or len(places) != 8 or any(type(n) is not int or n < 0 for n in places) or not sum(places):
            continue
        count = sum(places)
        builds = []
        for build in detail.get("builds", []):
            unit = catalog.resolve(build["unit"], "champions")
            items = [catalog.resolve(item, "items") for item in build.get("buildName", [])]
            if unit:
                builds.append({"unit": unit, "items": [item for item in items if item], "count": build.get("count", 0)})
        labels = [catalog.resolve(entry.get("name", ""), "traits" if entry.get("type") == "trait" else "champions") for entry in detail.get("name", [])]
        row = {"id": str(key), "name": " · ".join(catalog.name(label) for label in labels if label) or " / ".join(catalog.name(u) for u in units[:2]),
               "units": units, "builds": builds, "count": count,
               "avg": sum((i + 1) * n for i, n in enumerate(places)) / count,
               "top4": sum(places[:4]) / count, "win": places[0] / count}
        if type(min_samples) is int and min_samples > 0:
            row["min_samples"] = min_samples
        if type(prior_samples) is int and prior_samples > 0:
            row["prior_samples"] = prior_samples
        comps.append(row)
    return comps
