"""Beijing-day public-stat updates with persisted retries and a process lock."""
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import json

from . import diagnostics as debug
from .data import atomic_json


BEIJING = timezone(timedelta(hours=8), "北京时间")


def scope_key(catalog):
    return f"S{catalog.season}|{catalog.patch}|{catalog.version}|academy-v2"


def parse_time(value):
    try:
        result = datetime.fromisoformat(value)
        return result if result.tzinfo else None
    except (ValueError, TypeError):
        return None


@contextmanager
def update_lock(path):
    """A crashed/closed process automatically releases its lock."""
    import msvcrt
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        if stream.tell() == 0:
            stream.write(b"0")
            stream.flush()
        stream.seek(0)
        acquired = False
        try:
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                acquired = True
            except OSError:
                pass
            yield acquired
        finally:
            if acquired:
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


@dataclass
class UpdateResult:
    status: str
    catalog: object = None


class DailyCompUpdater:
    def __init__(self, store, clock=None):
        self.store = store
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.path = store.directory / "config" / "comp-update.json"
        self.lock_path = store.directory / "config" / "comp-update.lock"

    def state(self):
        try:
            result = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(result, dict) and isinstance(result.get("scopes"), dict):
                result["scopes"] = {key: value for key, value in result["scopes"].items() if isinstance(value, dict)}
                for record in result["scopes"].values():
                    try:
                        date.fromisoformat(record.get("success_day", ""))
                    except (ValueError, TypeError):
                        record.pop("success_day", None)
                    if type(record.get("failures")) is not int or record["failures"] < 0:
                        record["failures"] = 0
                return result
        except (OSError, ValueError):
            pass
        return {"scopes": {}}

    def due(self, catalog):
        record = self.state()["scopes"].get(scope_key(catalog), {})
        instant = self.clock()
        retry_at = parse_time(record.get("retry_at"))
        if record.get("error"):
            return retry_at is None or instant >= retry_at
        if record.get("success_day", "") >= instant.astimezone(BEIJING).date().isoformat():
            return False
        return retry_at is None or instant >= retry_at

    def describe(self, catalog):
        record = self.state()["scopes"].get(scope_key(catalog), {})
        label = "每天北京时间00:00后更新 · 未运行时下次启动补更新"
        if record.get("success_at"):
            stamp = parse_time(record["success_at"])
            if stamp:
                label += f" · 上次成功 {stamp.astimezone(BEIJING):%m-%d %H:%M}（北京）"
        retry = parse_time(record.get("retry_at"))
        if record.get("error") and retry and retry > self.clock():
            label += f" · 更新失败，{retry.astimezone(BEIJING):%H:%M}重试，保留旧榜单"
        return label

    def run(self, catalog, force=False):
        key = scope_key(catalog)
        with update_lock(self.lock_path) as acquired:
            if not acquired:
                return UpdateResult("locked")
            if not force and not self.due(catalog):
                return UpdateResult("not_due")
            state = self.state()
            record = state["scopes"].setdefault(key, {})
            instant = self.clock()
            record.update(attempt_at=instant.isoformat(), retry_at=(instant + timedelta(minutes=10)).isoformat())
            atomic_json(self.path, state)
            debug.record("library.update_started", scope=key, manual=force, beijing_day=instant.astimezone(BEIJING).date().isoformat())
            try:
                catalog = self.store.refresh_comps(catalog)
            except Exception as error:
                failures = record.get("failures", 0) + 1
                delay = min(60, 5 * 2 ** min(failures - 1, 4))
                record.update(failures=failures, error=str(error), retry_at=(self.clock() + timedelta(minutes=delay)).isoformat())
                atomic_json(self.path, state)
                debug.record("library.update_failed", scope=key, error=str(error), retry_at=record["retry_at"])
                raise
            instant = self.clock()
            new_key = scope_key(catalog)
            if new_key != key:
                record.update(failures=0, error=None, retry_at=None)
                record = state["scopes"].setdefault(new_key, {})
            record.update(attempt_at=record.get("attempt_at", instant.isoformat()),
                          success_at=instant.isoformat(), success_day=instant.astimezone(BEIJING).date().isoformat(),
                          snapshot=catalog.snapshot, failures=0, error=None, retry_at=None)
            atomic_json(self.path, state)
            debug.record("library.update_succeeded", scope=new_key, snapshot=catalog.snapshot,
                         reference_provider="TFT Academy" if catalog.pack.get("academy") else "MetaTFT",
                         reference_updated=catalog.pack.get("academy", {}).get("updated_at"),
                         source_updated=catalog.pack.get("statistics_metadata", {}).get("updated_at"))
            return UpdateResult("updated", catalog)
