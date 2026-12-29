"""Local, bounded diagnostic history. No network or game-client dependency."""
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import faulthandler
import hashlib
import importlib.metadata
import json
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import platform
import re
import sys
import threading
import time
import traceback
import uuid
import zipfile


_current = None
_operation = ContextVar("diagnostic_operation", default=None)
_PRIVATE_KEYS = {"token", "x-tft-token", "authorization", "password", "connection",
                 "local_player", "summoner", "summoner_name", "tag_line", "puuid", "riotid"}


class DiagnosticLog:
    def __init__(self, directory: Path, max_bytes=2_000_000, backup_count=5):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.session = uuid.uuid4().hex[:12]
        self.match = uuid.uuid4().hex[:12]
        self.sequence = 0
        self.lock = threading.RLock()
        self.secrets = set()
        self.last_error = None
        self.save_images = False
        self.handler = RotatingFileHandler(self.directory / "global.jsonl", maxBytes=max_bytes,
                                          backupCount=backup_count, encoding="utf-8")
        self.handler.setFormatter(logging.Formatter("%(message)s"))
        # Diagnostics must never interrupt the game assistant on a full disk or transient Windows file lock,
        # and must recover its stream instead of going permanently silent after a failed rollover.
        self.handler.handleError = self._handle_log_error

    def _handle_log_error(self, record):
        self.last_error = "日志写入失败，请检查磁盘空间及目录权限"
        try:
            if self.handler.stream is None or getattr(self.handler.stream, "closed", False):
                self.handler.stream = self.handler._open()
        except OSError:
            pass

    def sanitize(self, value):
        if isinstance(value, dict):
            return {str(key): "[redacted]" if str(key).casefold() in _PRIVATE_KEYS else self.sanitize(item)
                    for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.sanitize(item) for item in value]
        if isinstance(value, str):
            # GEP frequently encodes a second JSON object inside a string.
            if value[:1] in ("{", "["):
                try:
                    return self.sanitize(json.loads(value))
                except (ValueError, RecursionError):
                    pass
            value = self.redact_text(value)
            return value[:64_000] + ("…[truncated]" if len(value) > 64_000 else "")
        if value is None or isinstance(value, (int, float, bool)):
            return value
        return self.sanitize(str(value))

    def redact_text(self, value):
        for secret in tuple(self.secrets):
            value = value.replace(secret, "[redacted]")
        return re.sub(r"(http://127\.0\.0\.1:\d+/)#[A-Za-z0-9_-]+", r"\1#[redacted]", value)

    def emit(self, event, **details):
        with self.lock:
            self.sequence += 1
            identifier = f"{self.session}-{self.sequence:06d}"
            row = {"schema": 1, "time": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                   "id": identifier, "session": self.session, "match": self.match,
                   "operation": _operation.get(), "thread": threading.current_thread().name,
                   "event": event, "details": self.sanitize(details)}
            try:
                if self.handler.stream is None or getattr(self.handler.stream, "closed", False):
                    self.handler.stream = self.handler._open()
                message = json.dumps(row, ensure_ascii=False, allow_nan=False)
                self.handler.handle(logging.LogRecord("tft.events", logging.INFO, "", 0, message, (), None))
            except (OSError, ValueError, TypeError, RecursionError) as error:
                self.last_error = str(error)
            return identifier

    @property
    def match_id(self):
        """Identifier written to the match field of each diagnostic event."""
        return self.match

    def new_match(self, reason):
        self.match = uuid.uuid4().hex[:12]
        self.emit("match.started", reason=reason)

    def save_frame(self, image, identifier, *, explicit=False):
        if not self.save_images and not explicit:
            return None
        folder = self.directory / "frames"
        safe_identifier = re.sub(r"[^A-Za-z0-9_-]", "_", str(identifier))[:100]
        path = folder / f"{self.session}_{safe_identifier}.jpg"
        try:
            folder.mkdir(exist_ok=True)
            image.convert("RGB").save(path, quality=88)
            files = sorted(folder.glob("*.jpg"), key=lambda item: item.stat().st_mtime_ns)
            total = sum(item.stat().st_size for item in files)
            while files and (len(files) > 30 or total > 60_000_000):
                oldest = files.pop(0)
                total -= oldest.stat().st_size
                oldest.unlink()
            return f"frames/{path.name}" if path.exists() else None
        except OSError as error:
            self.emit("frame.save_failed", error=str(error))
            return None

    def export(self, destination: Path, context: dict, include_images=False):
        destination = Path(destination)
        temporary = destination.with_name(destination.name + "." + uuid.uuid4().hex + ".tmp")
        self.emit("diagnostics.export_started", include_images=include_images)
        try:
            with self.lock, zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as bundle:
                self.handler.flush()
                bundle.writestr("context.json", json.dumps(self.sanitize(context), ensure_ascii=False, indent=2))
                bundle.writestr("environment.json", json.dumps(environment(), ensure_ascii=False, indent=2))
                # Only known diagnostic files, never an arbitrary directory archive.
                for pattern in ("global.jsonl*", "app.log*"):
                    for path in self.directory.glob(pattern):
                        if path.is_file():
                            content = self.redact_text(path.read_text(encoding="utf-8", errors="replace"))
                            bundle.writestr("logs/" + path.name, content)
                if include_images:
                    for path in (self.directory / "frames").glob("*.jpg"):
                        bundle.write(path, "frames/" + path.name)
                bundle.writestr("README.txt", "context.json contains current state, model observations, identity review, advice and the catalog needed to reproduce advice.\n"
                                "global.jsonl is chronological JSON Lines (UTC); filter by session, match, operation or capture_id.\n"
                                "Images are included only when requested; older records/images are bounded and may have expired.\n")
            os.replace(temporary, destination)
        finally:
            if temporary.exists():
                temporary.unlink()
        self.emit("diagnostics.exported", bytes=destination.stat().st_size)
        return destination

    def close(self):
        self.handler.close()


def environment():
    packages = {}
    for name in ("Pillow", "numpy", "onnxruntime", "rapidocr"):
        try:
            packages[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            packages[name] = "missing"
    sources = {path.name: hashlib.sha256(path.read_bytes()).hexdigest()
               for path in Path(__file__).parent.glob("*.py")}
    return {"python": sys.version, "platform": platform.platform(), "packages": packages,
            "source_sha256": sources, "diagnostics_schema": 1}


def get_log():
    return _current


def record(event, **details):
    if _current:
        return _current.emit(event, **details)


def protect(value):
    if _current and value:
        _current.secrets.add(str(value))


@contextmanager
def operation(name, **details):
    parent = _operation.get()
    identifier = uuid.uuid4().hex[:12]
    token = _operation.set(identifier)
    started = time.perf_counter()
    record("operation.started", name=name, parent=parent, **details)
    try:
        yield identifier
    except Exception:
        record("operation.failed", name=name, elapsed_ms=round((time.perf_counter() - started) * 1000, 1),
               traceback=traceback.format_exc())
        raise
    else:
        record("operation.finished", name=name, elapsed_ms=round((time.perf_counter() - started) * 1000, 1))
    finally:
        _operation.reset(token)


class _RedactedFormatter(logging.Formatter):
    def format(self, record):
        text = super().format(record)
        return _current.redact_text(text) if _current else text


class _LogStream:
    encoding = "utf-8"

    def __init__(self):
        self.local = threading.local()

    def write(self, text):
        pending = getattr(self.local, "pending", "") + text
        lines = pending.split("\n")
        self.local.pending = lines.pop()
        for line in lines:
            if line.strip():
                logging.getLogger("console").warning(line)
        return len(text)

    def flush(self):
        pending = getattr(self.local, "pending", "")
        if pending:
            self.local.pending = ""
            logging.getLogger("console").warning(pending)

    def isatty(self):
        return False


def configure(directory: Path):
    global _current
    _current = DiagnosticLog(directory)
    try:
        crash_fh = open(Path(directory) / "crash.log", "a", encoding="utf-8")
        faulthandler.enable(file=crash_fh, all_threads=True)
        _current._crash_fh = crash_fh
    except OSError:
        pass
    handler = RotatingFileHandler(Path(directory) / "app.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    handler.setFormatter(_RedactedFormatter("%(asctime)s %(levelname)s [%(threadName)s] %(name)s: %(message)s"))
    handler.handleError = lambda row: setattr(_current, "last_error", "运行日志写入失败")
    logging.basicConfig(handlers=[handler], level=logging.INFO, force=True)
    if sys.stderr is None:
        sys.stderr = _LogStream()
    if sys.stdout is None:
        sys.stdout = _LogStream()

    def uncaught(kind, error, tb):
        logging.critical("Uncaught exception", exc_info=(kind, error, tb))
        record("exception.uncaught", traceback="".join(traceback.format_exception(kind, error, tb)))

    sys.excepthook = uncaught
    threading.excepthook = lambda args: uncaught(args.exc_type, args.exc_value, args.exc_traceback)
    _current.emit("app.started", environment=environment())
    return _current
