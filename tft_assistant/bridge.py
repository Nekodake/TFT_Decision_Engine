"""Optional loopback-only receiver for an Overwolf Game Events adapter."""
import json
import queue
import re
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .models import GameState, Unit, now
from . import diagnostics as debug


def decode(value):
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def local_items(inventory, player: str | None, catalog, warnings: list[str]) -> list[str] | None:
    if not isinstance(inventory, list):
        return None
    if any(isinstance(entry, dict) and "bench_items" in entry for entry in inventory):
        name, _, tag = (player or "").partition("#")
        matches = [entry for entry in inventory if isinstance(entry, dict)
                   and name and entry.get("summoner", "").casefold() == name.casefold()
                   and (not tag or str(entry.get("tag_line", "")).casefold() == tag.casefold())]
        if len(matches) != 1:
            warnings.append("多人装备库尚未匹配到唯一的本机玩家，保留原装备库")
            return None
        inventory = matches[0]["bench_items"]
    if not isinstance(inventory, list):
        warnings.append("本机装备库格式未知，保留原装备库")
        return None
    items = []
    for entry in inventory:
        if isinstance(entry, str):
            name, count = entry, 1
        elif isinstance(entry, dict) and isinstance(entry.get("name"), str):
            name, count = entry["name"], entry.get("count", 1)
        else:
            warnings.append("装备库记录缺少物品名，保留原装备库")
            return None
        identifier = catalog.resolve(name, "items")
        if identifier is None:
            warnings.append("未识别装备库物品：" + name)
            return None
        if type(count) is not int or not 0 <= count <= 99 or len(items) + count > 200:
            warnings.append("装备库数量异常，保留原装备库")
            return None
        items.extend([identifier] * count)
    return items


def apply_info(state: GameState, info: dict, catalog) -> tuple[GameState, list[str]]:
    result = GameState.from_dict(state.to_dict())
    warnings = []
    me = info.get("me", {})
    if isinstance(me.get("summoner_name"), str) and me["summoner_name"].strip():
        result.local_player = me["summoner_name"].strip()
    for key, field in [("gold", "gold"), ("health", "hp")]:
        if key in me:
            try:
                setattr(result, field, int(me[key]))
            except (ValueError, TypeError):
                setattr(result, field, None)
                warnings.append(f"{field} 无法解析")
    if "xp" in me:
        xp = decode(me["xp"])
        if isinstance(xp, dict):
            for name, field in [("level", "level"), ("current_xp", "xp")]:
                if name in xp:
                    setattr(result, field, int(xp[name]))
    stage = decode(info.get("match_info", {}).get("round_type"))
    if isinstance(stage, dict) and re.fullmatch(r"[1-9]-[1-7]", str(stage.get("stage", ""))):
        result.stage = str(stage["stage"])
    for category, key, target in [("board", "board_pieces", "board"), ("bench", "bench_pieces", "bench")]:
        if key not in info.get(category, {}):
            continue
        pieces = decode(info[category][key])
        if not isinstance(pieces, dict):
            warnings.append(f"{target} 数据格式未知，保留原状态")
            continue
        units = []
        valid = True
        for piece in pieces.values():
            if not piece or not piece.get("name"):
                continue
            identifier = catalog.resolve(piece["name"], "champions")
            if identifier is None:
                warnings.append("未识别弈子：" + piece["name"])
                valid = False
                continue
            items = []
            for slot in ("item_1", "item_2", "item_3"):
                if piece.get(slot):
                    item = catalog.resolve(piece[slot], "items")
                    if item:
                        items.append(item)
                    else:
                        valid = False
                        warnings.append("未识别装备：" + str(piece[slot]))
            units.append(Unit(identifier, int(piece.get("level", 1)), items))
        if valid:
            setattr(result, target, units)
    if "shop_pieces" in info.get("store", {}):
        store = decode(info["store"]["shop_pieces"])
        if isinstance(store, dict):
            result.shop = [catalog.resolve(store.get(f"slot_{i}", {}).get("name", ""), "champions") for i in range(1, 6)]
    inventory = decode(info.get("bench", {}).get("item_bench"))
    if inventory is not None:
        items = local_items(inventory, result.local_player, catalog, warnings)
        if items is not None:
            result.items = items
    choices = decode(info.get("augments", {}).get("me", me.get("me")))
    if isinstance(choices, dict):
        result.choices = [catalog.resolve(piece.get("name", ""), "augments") for piece in choices.values() if isinstance(piece, dict) and piece.get("name")]
        result.choices = [value for value in result.choices if value]
    if "picked_augment" in me:
        chosen = decode(me["picked_augment"])
        if isinstance(chosen, dict):
            result.augments = [catalog.resolve(piece.get("name", ""), "augments") for piece in chosen.values() if isinstance(piece, dict) and piece.get("name")]
            result.augments = [value for value in result.augments if value]
            result.choices = []
    result.observed_at = now()
    result.source = "Overwolf 游戏事件"
    result.confirmed = False
    result.validate()
    catalog.validate_state(result)
    return result, warnings


class EventBridge:
    def __init__(self):
        self.token = secrets.token_urlsafe(24)
        debug.protect(self.token)
        self.events = queue.Queue(maxsize=30)
        bridge = self

        class Handler(BaseHTTPRequestHandler):
            def do_OPTIONS(self):
                self.send_response(204)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.send_header("Access-Control-Allow-Headers", "Content-Type, X-TFT-Token")
                self.send_header("Access-Control-Allow-Methods", "POST, OPTIONS")
                self.end_headers()

            def do_POST(self):
                if self.path != "/events" or not secrets.compare_digest(self.headers.get("X-TFT-Token", ""), bridge.token):
                    debug.record("bridge.rejected", reason="path_or_authentication")
                    self.send_error(403)
                    return
                try:
                    size = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    debug.record("bridge.rejected", reason="invalid_length")
                    self.send_error(400)
                    return
                if size <= 0 or size > 1_000_000:
                    debug.record("bridge.rejected", reason="size_limit", bytes=size)
                    self.send_error(413)
                    return
                try:
                    payload = json.loads(self.rfile.read(size))
                    if not isinstance(payload, dict) or not isinstance(payload.get("info", {}), dict):
                        raise ValueError("invalid event")
                    payload["_diagnostic_id"] = debug.record("bridge.received", payload=payload, bytes=size)
                    bridge.events.put_nowait(payload)
                except queue.Full:
                    debug.record("bridge.rejected", reason="queue_full")
                    self.send_error(503, "event queue full")
                    return
                except (ValueError, UnicodeError):
                    debug.record("bridge.rejected", reason="invalid_json")
                    self.send_error(400)
                    return
                self.send_response(200)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(b'{"ok":true}')

            def log_message(self, *_):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/#{self.token}"
        debug.record("bridge.listening", port=self.server.server_port, host="127.0.0.1")
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        debug.record("bridge.closed")
