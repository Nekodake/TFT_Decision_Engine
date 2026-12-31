"""Self-update check, multi-source resilient download, verification, and safe in-place upgrade for TDE."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid
import zipfile
import zlib

from . import APP_VERSION, GITHUB_REPO, LATEST_RELEASE_API, RELEASES_URL, is_newer_version

PORTABLE_ASSET_NAME = "TDE_Win64_Portable.zip"
PATCH_ASSET_NAME = "TDE_Patch.zip"
RELEASE_MANIFEST_ASSET_NAME = "release_manifest.json"
RUNTIME_HASH_BODY_RE = re.compile(r"tde-runtime-hash\s*[:=]\s*([0-9a-fA-F]{16})", re.IGNORECASE)
PATCH_FILENAME_HASH_RE = re.compile(r"tde_patch_([0-9a-fA-F]{16})\.zip$", re.IGNORECASE)

RAW_MANIFEST_URL = f"https://raw.githubusercontent.com/{GITHUB_REPO}/main/latest_release.json"

# Mainland China accessible manifest mirrors:
# Prioritize zero-cache raw proxies first so newly published tags never inherit
# jsDelivr @main's 12h stale cache, then fall back to jsDelivr CDN and direct raw.
MANIFEST_URLS = (
    f"https://edgeone.gh-proxy.com/{RAW_MANIFEST_URL}",
    f"https://gh-proxy.org/{RAW_MANIFEST_URL}",
    f"https://gh-proxy.com/{RAW_MANIFEST_URL}",
    f"https://fastly.jsdelivr.net/gh/{GITHUB_REPO}@main/latest_release.json",
    f"https://testingcf.jsdelivr.net/gh/{GITHUB_REPO}@main/latest_release.json",
    f"https://gcore.jsdelivr.net/gh/{GITHUB_REPO}@main/latest_release.json",
    f"https://cdn.jsdelivr.net/gh/{GITHUB_REPO}@main/latest_release.json",
    RAW_MANIFEST_URL,
)

# Acceleration proxies for github.com release assets (ALWAYS verified via SHA-256 + zip integrity!)
GITHUB_PROXY_PREFIXES = (
    ("国内加速节点 1 (EdgeOne)", "https://edgeone.gh-proxy.com/"),
    ("国内加速节点 2", "https://gh-proxy.org/"),
    ("国内加速节点 3", "https://gh-proxy.com/"),
    ("国内加速节点 4 (香港)", "https://hk.gh-proxy.com/"),
)

# Subdirectories inside <install_dir>/data that hold user-authored state and must NEVER be overwritten.
PRESERVED_DATA_DIRS = ("config", "history", "logs", "recaps")

CHUNK_SIZE = 64 * 1024
PARALLEL_WORKERS = 4
PARALLEL_MIN_BYTES = 2 * 1024 * 1024      # Enable 4-thread Range chunks for files >= 2 MB
DEFAULT_MIN_ZIP_BYTES = 10 * 1024 * 1024  # 10 MB guard against HTML error pages for full portable zip
DEFAULT_MIN_PATCH_BYTES = 512 * 1024      # 512 KB guard for incremental patch zip
DEFAULT_MIN_SPEED_BPS = 200 * 1024        # 200 KB/s low-speed failover threshold when backup mirrors remain
DEFAULT_PROBE_BYTES = 256 * 1024          # 256 KB probe window to expose proxy throttling beyond TCP IW10
DEFAULT_PROBE_TIMEOUT = 3.5               # Enough for GitHub 302+TLS handshake while failing fast if unreachable
RUNTIME_BINARY_EXTS = frozenset({".dll", ".pyd", ".onnx", ".so"})


class UpdateError(RuntimeError):
    """Raised when downloading, validating, or staging a release update fails."""


class UpdateCancelledError(UpdateError):
    """Raised when the user cancels an active update download."""


class _SlowMirrorError(UpdateError):
    """Internal signal that a mirror is throttled and should fail over directly to the next node."""


def is_frozen_portable() -> bool:
    """Return True when running from a PyInstaller-packaged portable executable."""
    return bool(getattr(sys, "frozen", False))


def current_install_dir() -> Path:
    """Return the root directory of the current installation."""
    if is_frozen_portable():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def compute_runtime_fingerprint(install_dir: Path) -> str:
    """Compute a fast ABI fingerprint of `_internal` compiled runtimes (.dll/.pyd/.onnx).

    Changes whenever Python / PySide6 / OpenCV / ONNX Runtime binaries change, while remaining
    100% invariant across pure-Python / asset updates so eligible users can download a ~8 MB
    incremental patch instead of the 152 MB full portable bundle.
    """
    internal = Path(install_dir) / "_internal"
    if not internal.is_dir():
        return ""
    entries: list[str] = []
    for path in internal.rglob("*"):
        if not path.is_file():
            continue
        if path.suffix.lower() not in RUNTIME_BINARY_EXTS:
            continue
        try:
            rel = path.relative_to(internal).as_posix().lower()
            if rel.startswith("tft_assistant/"):
                continue
            entries.append(f"{rel}:{path.stat().st_size}")
        except OSError:
            continue
    if not entries:
        return ""
    entries.sort()
    return hashlib.sha256("\n".join(entries).encode("utf-8")).hexdigest()[:16]


def _http_get_json(url: str, timeout: float = 4.0) -> dict | None:
    try:
        req = urllib.request.Request(
            url,
            headers={
                "Accept": "application/vnd.github+json, application/json",
                "User-Agent": f"TDE/{APP_VERSION}",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="ignore")
        data = json.loads(raw)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _extract_runtime_hash_from_text(text: str) -> str:
    m = RUNTIME_HASH_BODY_RE.search(str(text or ""))
    return m.group(1).lower() if m else ""


def _parse_github_release(payload: dict) -> dict | None:
    tag = str(payload.get("tag_name") or "").strip()
    if not tag:
        return None
    body_text = str(payload.get("body") or "")
    body_rhash = _extract_runtime_hash_from_text(body_text)
    assets = payload.get("assets") if isinstance(payload.get("assets"), list) else []
    target_asset = None
    patch_asset = None
    manifest_asset_url = ""
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        aname = str(asset.get("name") or "")
        low = aname.lower()
        if low == RELEASE_MANIFEST_ASSET_NAME.lower():
            manifest_asset_url = str(asset.get("browser_download_url") or "").strip()
            continue
        if low == PATCH_ASSET_NAME.lower() or ("patch" in low and low.endswith(".zip")):
            patch_asset = asset
            continue
        if low == PORTABLE_ASSET_NAME.lower() or low.endswith(".zip"):
            target_asset = asset
            if low == PORTABLE_ASSET_NAME.lower():
                continue

    def _extract_asset(asset_obj):
        if not asset_obj:
            return [], 0, ""
        urls, sz, sha = [], 0, ""
        dl = str(asset_obj.get("browser_download_url") or "").strip()
        if dl:
            urls.append(dl)
        try:
            sz = int(asset_obj.get("size") or 0)
        except (TypeError, ValueError):
            sz = 0
        dig = str(asset_obj.get("digest") or "").strip()
        if dig.lower().startswith("sha256:"):
            sha = dig.split(":", 1)[1].strip().lower()
        elif re.fullmatch(r"[0-9a-fA-F]{64}", dig):
            sha = dig.lower()
        return urls, sz, sha

    download_urls, size, sha256 = _extract_asset(target_asset)
    patch_urls, patch_size, patch_sha = _extract_asset(patch_asset)
    patch_fname = str((patch_asset or {}).get("name") or PATCH_ASSET_NAME)
    fname_m = PATCH_FILENAME_HASH_RE.search(patch_fname)
    patch_rhash = body_rhash or (fname_m.group(1).lower() if fname_m else "")
    patch_info = (
        {
            "filename": patch_fname,
            "runtime_hash": patch_rhash,
            "size": patch_size,
            "sha256": patch_sha,
            "download_urls": patch_urls,
        }
        if patch_urls else None
    )

    clean_notes = re.sub(r"\s*<!--\s*tde-runtime-hash\s*[:=]\s*[0-9a-fA-F]{16}\s*-->\s*", "\n", body_text).strip()
    return {
        "tag": tag,
        "version": tag.lstrip("vV"),
        "name": str(payload.get("name") or tag).strip(),
        "notes": clean_notes,
        "url": str(payload.get("html_url") or RELEASES_URL).strip(),
        "pan_url": "",
        "baidu_url": "",
        "download_urls": download_urls,
        "size": size,
        "sha256": sha256,
        "patch": patch_info,
        "release_manifest_url": manifest_asset_url,
        "source": "github",
    }


def _parse_patch_dict(raw_patch) -> dict | None:
    if not isinstance(raw_patch, dict):
        return None
    urls_raw = raw_patch.get("download_urls")
    urls = [str(u).strip() for u in urls_raw if isinstance(u, str) and u.strip()] if isinstance(urls_raw, list) else []
    single = str(raw_patch.get("download_url") or "").strip()
    if single and single not in urls:
        urls.insert(0, single)
    if not urls:
        return None
    try:
        sz = int(raw_patch.get("size") or 0)
    except (TypeError, ValueError):
        sz = 0
    sha = str(raw_patch.get("sha256") or "").strip().lower()
    if sha and not re.fullmatch(r"[0-9a-f]{64}", sha):
        sha = ""
    rhash = str(raw_patch.get("runtime_hash") or "").strip().lower()
    return {
        "filename": str(raw_patch.get("filename") or PATCH_ASSET_NAME).strip(),
        "runtime_hash": rhash,
        "size": sz,
        "sha256": sha,
        "download_urls": urls,
    }


def _parse_manifest_payload(payload: dict) -> dict | None:
    tag = str(payload.get("tag") or payload.get("version") or "").strip()
    if not tag:
        return None
    if not tag.lower().startswith("v") and tag[0].isdigit():
        tag = f"v{tag}"
    urls_raw = payload.get("download_urls")
    download_urls: list[str] = []
    if isinstance(urls_raw, list):
        download_urls = [str(u).strip() for u in urls_raw if isinstance(u, str) and u.strip()]
    single_url = str(payload.get("download_url") or "").strip()
    if single_url and single_url not in download_urls:
        download_urls.insert(0, single_url)
    try:
        size = int(payload.get("size") or 0)
    except (TypeError, ValueError):
        size = 0
    sha = str(payload.get("sha256") or "").strip().lower()
    if sha and not re.fullmatch(r"[0-9a-f]{64}", sha):
        sha = ""
    return {
        "tag": tag,
        "version": tag.lstrip("vV"),
        "name": str(payload.get("name") or f"TDE {tag}").strip(),
        "notes": str(payload.get("notes") or "").strip(),
        "url": str(payload.get("release_url") or RELEASES_URL).strip(),
        "pan_url": str(payload.get("pan_url") or "").strip(),
        "baidu_url": str(payload.get("baidu_url") or "").strip(),
        "download_urls": download_urls,
        "size": size,
        "sha256": sha,
        "patch": _parse_patch_dict(payload.get("patch")),
        "source": "manifest",
    }


def fetch_latest_release_info(
    timeout: float = 4.0,
    *,
    current_version: str = APP_VERSION,
    api_url: str = LATEST_RELEASE_API,
    manifest_urls: tuple[str, ...] = MANIFEST_URLS,
    allow_same: bool = False,
) -> dict | None:
    """Query GitHub Releases API + China-friendly CDN manifest fallback.

    Returns a normalized release info dict if a newer release exists (or any valid
    release when ``allow_same=True``), otherwise ``None``.
    """
    gh_info = None
    if api_url:
        gh_raw = _http_get_json(api_url, timeout=timeout)
        if gh_raw:
            gh_info = _parse_github_release(gh_raw)

    man_info = None
    # Always query immutable release_manifest.json asset or CDN manifests when GitHub API fails
    # OR to enrich sha256/pan_url/patch runtime_hash/mirrors.
    gh_patch = (gh_info or {}).get("patch") if isinstance(gh_info, dict) else None
    need_manifest = (
        gh_info is None
        or not gh_info.get("sha256")
        or not gh_info.get("pan_url")
        or not (isinstance(gh_patch, dict) and gh_patch.get("runtime_hash"))
    )
    if need_manifest:
        query_urls: list[str] = []
        rel_man = str((gh_info or {}).get("release_manifest_url") or "").strip()
        if rel_man:
            # Immutable asset attached directly to this GitHub Release: zero CDN staleness!
            query_urls.append(rel_man)
            for _, prefix in GITHUB_PROXY_PREFIXES[:2]:
                query_urls.append(f"{prefix}{rel_man}")
        for murl in (manifest_urls or ()):
            if murl not in query_urls:
                query_urls.append(murl)

        best_man = None
        for murl in query_urls:
            mraw = _http_get_json(murl, timeout=min(timeout, 3.5))
            if not mraw:
                continue
            cand = _parse_manifest_payload(mraw)
            if not cand:
                continue
            if best_man is None or is_newer_version(cand["tag"], best_man["tag"]):
                best_man = cand
            # Stop as soon as a manifest matches or exceeds GitHub API's latest tag (avoid stopping on stale CDN cache!).
            if gh_info is None or not is_newer_version(gh_info["tag"], cand["tag"]):
                break
        man_info = best_man

    chosen = None
    if gh_info and man_info:
        if is_newer_version(man_info["tag"], gh_info["tag"]):
            chosen = man_info
        else:
            chosen = dict(gh_info)
            # Merge extra fields from manifest when tags match (same release)
            if not is_newer_version(gh_info["tag"], man_info["tag"]):
                if not chosen.get("sha256") and man_info.get("sha256"):
                    chosen["sha256"] = man_info["sha256"]
                if not chosen.get("pan_url") and man_info.get("pan_url"):
                    chosen["pan_url"] = man_info["pan_url"]
                if not chosen.get("baidu_url") and man_info.get("baidu_url"):
                    chosen["baidu_url"] = man_info["baidu_url"]
                if (
                    not chosen.get("notes")
                    or chosen["notes"].lstrip().startswith("## What's Changed")
                ) and man_info.get("notes"):
                    chosen["notes"] = man_info["notes"]
                for extra_u in man_info.get("download_urls") or []:
                    if extra_u not in chosen["download_urls"]:
                        chosen["download_urls"].append(extra_u)
                mpatch = man_info.get("patch")
                if isinstance(mpatch, dict):
                    gpatch = chosen.get("patch")
                    if not isinstance(gpatch, dict):
                        chosen["patch"] = dict(mpatch)
                    else:
                        merged_p = dict(gpatch)
                        if not merged_p.get("runtime_hash") and mpatch.get("runtime_hash"):
                            merged_p["runtime_hash"] = mpatch["runtime_hash"]
                        if not merged_p.get("sha256") and mpatch.get("sha256"):
                            merged_p["sha256"] = mpatch["sha256"]
                        if not merged_p.get("size") and mpatch.get("size"):
                            merged_p["size"] = mpatch["size"]
                        for pu in mpatch.get("download_urls") or []:
                            if pu not in merged_p["download_urls"]:
                                merged_p["download_urls"].append(pu)
                        chosen["patch"] = merged_p
    elif gh_info:
        chosen = gh_info
    elif man_info:
        chosen = man_info

    if not chosen:
        return None

    newer = is_newer_version(chosen["tag"], current_version)
    chosen["is_newer"] = newer
    chosen["current_version"] = current_version
    if not newer and not allow_same:
        return None
    return chosen


def _direct_source_label(url: str) -> str:
    low = url.lower()
    if "fastly.jsdelivr.net/" in low:
        return "高速 CDN (Fastly)"
    if "testingcf.jsdelivr.net/" in low:
        return "高速 CDN (Cloudflare)"
    if "gcore.jsdelivr.net/" in low:
        return "高速 CDN (Gcore)"
    if "cdn.jsdelivr.net/" in low:
        return "高速 CDN (jsDelivr)"
    return "直连高速源"


def build_download_candidates(info: dict) -> list[tuple[str, str]]:
    """Build ordered (source_label, url) candidates including China mirror fallbacks."""
    raw_urls = [str(u).strip() for u in (info.get("download_urls") or []) if isinstance(u, str) and u.strip()]
    direct_non_gh: list[tuple[str, str]] = []
    direct_gh: list[tuple[str, str]] = []
    proxied_gh: list[tuple[str, str]] = []
    seen: set[str] = set()

    def _add(bucket: list[tuple[str, str]], label: str, url: str) -> None:
        if url and url not in seen:
            seen.add(url)
            bucket.append((label, url))

    for u in raw_urls:
        if u.startswith("https://github.com/"):
            _add(direct_gh, "GitHub 官方源", u)
            for plabel, prefix in GITHUB_PROXY_PREFIXES:
                _add(proxied_gh, plabel, f"{prefix}{u}")
        elif u.startswith(("http://", "https://")):
            _add(direct_non_gh, _direct_source_label(u), u)

    return direct_non_gh + direct_gh + proxied_gh


def select_download_plan(info: dict, install_dir: Path | None = None) -> dict:
    """Choose fast incremental patch (~8 MB) when local `_internal` ABI matches, else full portable zip."""
    patch = info.get("patch") if isinstance(info, dict) else None
    if (
        isinstance(patch, dict)
        and patch.get("download_urls")
        and patch.get("runtime_hash")
        and patch.get("sha256")
        and install_dir is not None
    ):
        local_hash = compute_runtime_fingerprint(Path(install_dir))
        if local_hash and local_hash == str(patch["runtime_hash"]).strip().lower():
            patch_dl_info = {
                "tag": info.get("tag"),
                "version": info.get("version"),
                "size": int(patch.get("size") or 0),
                "sha256": str(patch["sha256"]).strip().lower(),
                "download_urls": list(patch["download_urls"]),
            }
            return {
                "kind": "patch",
                "patch_mode": True,
                "info": patch_dl_info,
                "size": patch_dl_info["size"],
                "min_bytes": DEFAULT_MIN_PATCH_BYTES,
            }
    return {
        "kind": "full",
        "patch_mode": False,
        "info": dict(info) if isinstance(info, dict) else {},
        "size": int((info or {}).get("size") or 0),
        "min_bytes": DEFAULT_MIN_ZIP_BYTES,
    }


def _probe_download_candidate(
    label: str,
    url: str,
    *,
    timeout: float = DEFAULT_PROBE_TIMEOUT,
    probe_bytes: int = DEFAULT_PROBE_BYTES,
    reference_bytes: int = 16 * 1024 * 1024,
) -> tuple[bool, float, str, str, bool, int]:
    """Probe a candidate URL with a ranged GET (default 256 KB) and score effective transfer throughput.

    Measures body transfer speed separately from connection/302-redirect TTFB so high-bandwidth
    direct sources (e.g. GitHub Releases with a ~1s 302 redirect) are not outranked by heavily
    throttled proxies that respond faster on the first byte.
    """
    t_start = time.monotonic()
    try:
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": f"TDE/{APP_VERSION}",
                "Range": f"bytes=0-{probe_bytes - 1}",
            },
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            t_headers = time.monotonic()
            status = getattr(resp, "status", 200) or 200
            if status >= 400:
                return False, 0.0, label, url, False, 0
            ctype = str(resp.headers.get("Content-Type") or "").lower()
            if "text/html" in ctype:
                return False, 0.0, label, url, False, 0
            chunks: list[bytes] = []
            got = 0
            while got < probe_bytes:
                part = resp.read(min(65536, probe_bytes - got))
                if not part:
                    break
                chunks.append(part)
                got += len(part)
            data = b"".join(chunks)
            if not data or data[:2] != b"PK":
                return False, 0.0, label, url, False, 0
            supports_range = (status == 206)
            total_size = 0
            crange = str(resp.headers.get("Content-Range") or "")
            if "/" in crange:
                tail = crange.rsplit("/", 1)[-1].strip()
                if tail.isdigit():
                    total_size = int(tail)
            ttfb = max(0.0, t_headers - t_start)
            body_elapsed = max(0.015, time.monotonic() - t_headers)
            body_bps = len(data) / body_elapsed
            ref_size = max(4 * 1024 * 1024, min(int(reference_bytes or 16 * 1024 * 1024), 32 * 1024 * 1024))
            effective_bps = ref_size / (ttfb + (ref_size / max(1.0, body_bps)))
            return True, effective_bps, label, url, supports_range, total_size
    except Exception:
        return False, 0.0, label, url, False, 0


def rank_download_candidates(
    candidates: list[tuple[str, str]],
    *,
    probe_timeout: float = DEFAULT_PROBE_TIMEOUT,
    probe_bytes: int = DEFAULT_PROBE_BYTES,
    reference_bytes: int = 16 * 1024 * 1024,
) -> list[tuple[str, str]]:
    """Concurrently race all download nodes and sort fastest reachable mirrors first."""
    if len(candidates) <= 1:
        return list(candidates)
    fast: list[tuple[float, int, str, str]] = []
    rest: list[tuple[int, str, str]] = []
    with ThreadPoolExecutor(max_workers=min(10, len(candidates))) as pool:
        fut_map = {
            pool.submit(
                _probe_download_candidate,
                lbl,
                u,
                timeout=probe_timeout,
                probe_bytes=probe_bytes,
                reference_bytes=reference_bytes,
            ): (idx, lbl, u)
            for idx, (lbl, u) in enumerate(candidates)
        }
        for fut in as_completed(fut_map):
            idx, lbl, u = fut_map[fut]
            try:
                ok, bps, _, _, _, _ = fut.result()
            except Exception:
                ok, bps = False, 0.0
            if ok:
                fast.append((bps, idx, lbl, u))
            else:
                rest.append((idx, lbl, u))
    fast.sort(key=lambda row: (-row[0], row[1]))
    rest.sort(key=lambda row: row[0])
    return [(lbl, u) for _, _, lbl, u in fast] + [(lbl, u) for _, lbl, u in rest]


def _download_parallel_chunks(
    label: str,
    url: str,
    part_path: Path,
    total_size: int,
    *,
    workers: int = PARALLEL_WORKERS,
    timeout: float = 7.0,
    progress_cb=None,
    cancel_event=None,
    min_speed_bps: float = 0.0,
    slow_check_after: float = 4.0,
    has_fallback: bool = False,
) -> tuple[int, str]:
    """Download a 206-capable URL in parallel HTTP Range chunks, then assemble & compute SHA-256."""
    import threading as _threading

    workers = max(2, min(workers, 6))
    part_size = (total_size + workers - 1) // workers
    ranges = []
    for i in range(workers):
        start = i * part_size
        if start >= total_size:
            break
        end = min(total_size - 1, start + part_size - 1)
        ranges.append((i, start, end))

    chunk_files = [part_path.with_name(f"{part_path.name}.c{i}") for i, _, _ in ranges]
    lock = _threading.Lock()
    abort_event = _threading.Event()
    state = {"downloaded": 0, "last_emit": 0.0, "slow_msg": ""}
    t0 = time.monotonic()

    def _fetch_range(idx: int, start: int, end: int) -> None:
        expected_len = end - start + 1
        cpath = chunk_files[idx]
        got = 0
        for attempt in range(2):
            if cancel_event is not None and cancel_event.is_set():
                raise UpdateCancelledError("已取消下载")
            if abort_event.is_set():
                raise _SlowMirrorError(state["slow_msg"] or "并发下载过慢")
            cur_start = start + got
            req = urllib.request.Request(
                url,
                headers={
                    "User-Agent": f"TDE/{APP_VERSION}",
                    "Range": f"bytes={cur_start}-{end}",
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    status = int(getattr(resp, "status", 200) or 200)
                    if status != 206:
                        raise UpdateError("镜像不支持并发分片 (非 206)")
                    mode = "ab" if got > 0 else "wb"
                    with cpath.open(mode) as out:
                        while True:
                            if cancel_event is not None and cancel_event.is_set():
                                raise UpdateCancelledError("已取消下载")
                            if abort_event.is_set():
                                raise _SlowMirrorError(state["slow_msg"] or "并发下载过慢")
                            buf = resp.read(CHUNK_SIZE)
                            if not buf:
                                break
                            remaining = expected_len - got
                            if len(buf) > remaining:
                                buf = buf[:remaining]
                            out.write(buf)
                            got += len(buf)
                            with lock:
                                state["downloaded"] += len(buf)
                                now_t = time.monotonic()
                                elapsed = max(0.05, now_t - t0)
                                spd = state["downloaded"] / elapsed
                                if (
                                    has_fallback
                                    and min_speed_bps > 0
                                    and elapsed >= slow_check_after
                                    and spd < min_speed_bps
                                    and state["downloaded"] < total_size * 0.75
                                ):
                                    kb_s = spd / 1024.0
                                    if not state["slow_msg"]:
                                        state["slow_msg"] = f"并发下载过慢（{kb_s:.0f} KB/s）"
                                        if progress_cb:
                                            progress_cb(0, total_size, 0.0, f"{label} 较慢（{kb_s:.0f} KB/s），自动切换下一个节点...")
                                    abort_event.set()
                                    raise _SlowMirrorError(state["slow_msg"])
                                if progress_cb and (now_t - state["last_emit"] >= 0.12 or state["downloaded"] >= total_size):
                                    progress_cb(state["downloaded"], total_size, spd, f"正在并发加速从 {label} 下载...")
                                    state["last_emit"] = now_t
                            if got >= expected_len:
                                break
                if got >= expected_len:
                    return
            except (UpdateCancelledError, _SlowMirrorError):
                raise
            except Exception:
                if abort_event.is_set():
                    raise _SlowMirrorError(state["slow_msg"] or "并发下载过慢")
                if attempt >= 1 or got == 0:
                    raise
                time.sleep(0.35)
        if got < expected_len:
            raise UpdateError(f"分片 {idx} 不完整 ({got}/{expected_len})")

    try:
        with ThreadPoolExecutor(max_workers=len(ranges)) as pool:
            futs = [pool.submit(_fetch_range, i, s, e) for i, s, e in ranges]
            for fut in futs:
                fut.result()

        # Assemble chunks sequentially into part_path while hashing SHA-256
        hasher = hashlib.sha256()
        written = 0
        with part_path.open("wb") as out:
            for cpath in chunk_files:
                with cpath.open("rb") as src:
                    while True:
                        buf = src.read(CHUNK_SIZE)
                        if not buf:
                            break
                        out.write(buf)
                        hasher.update(buf)
                        written += len(buf)
        return written, hasher.hexdigest().lower()
    finally:
        for cpath in chunk_files:
            try:
                if cpath.exists():
                    cpath.unlink()
            except OSError:
                pass


def _check_zip_common(zip_path: Path, *, verify_crc: bool = True) -> set[str]:
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            if verify_crc:
                bad = zf.testzip()
                if bad is not None:
                    raise UpdateError(f"压缩包校验损坏：{bad}")
            names = zf.namelist()
    except zipfile.BadZipFile as exc:
        raise UpdateError("下载的文件不是有效的 ZIP 压缩包") from exc
    except OSError as exc:
        raise UpdateError(f"无法读取压缩包：{exc}") from exc

    if not names:
        raise UpdateError("更新包为空")

    norm_names: set[str] = set()
    for raw_name in names:
        clean = raw_name.replace("\\", "/")
        if clean.startswith("/") or re.match(r"^[A-Za-z]:", clean):
            raise UpdateError(f"更新包包含非法绝对路径：{raw_name}")
        parts = [p for p in clean.split("/") if p]
        if any(p == ".." for p in parts):
            raise UpdateError(f"更新包包含非法路径跳转：{raw_name}")
        norm_names.add("/".join(parts))
    return norm_names


def validate_portable_zip(zip_path: Path, *, verify_crc: bool = True) -> str:
    """Validate full portable zip integrity, reject path traversal, and verify TDE.exe + _internal layout."""
    norm_names = _check_zip_common(zip_path, verify_crc=verify_crc)
    if "TDE/TDE.exe" in norm_names and any(n.startswith("TDE/_internal/") for n in norm_names):
        return "TDE"
    if "TDE.exe" in norm_names and any(n.startswith("_internal/") for n in norm_names):
        return ""
    raise UpdateError("更新包结构不完整（缺少 TDE.exe 或 _internal 运行库）")


def validate_patch_zip(zip_path: Path, *, verify_crc: bool = True) -> str:
    """Validate incremental patch zip integrity, reject path traversal, and verify TDE.exe is present."""
    norm_names = _check_zip_common(zip_path, verify_crc=verify_crc)
    if "TDE/TDE.exe" in norm_names:
        return "TDE"
    if "TDE.exe" in norm_names:
        return ""
    raise UpdateError("增量补丁包结构不完整（缺少 TDE.exe）")


def compute_file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        while True:
            buf = stream.read(CHUNK_SIZE)
            if not buf:
                break
            h.update(buf)
    return h.hexdigest().lower()


def download_release_zip(
    info: dict,
    dest_zip: Path,
    *,
    progress_cb=None,
    cancel_event=None,
    timeout: float = 7.0,
    min_bytes: int = DEFAULT_MIN_ZIP_BYTES,
    patch_mode: bool = False,
    race: bool = True,
    min_speed_bps: float = DEFAULT_MIN_SPEED_BPS,
    slow_check_after: float = 4.0,
    max_resume_retries: int = 2,
    parallel_chunks: bool = True,
) -> dict:
    """Download & verify portable or patch zip with concurrent node racing, 4-thread Range chunks & fast failover."""
    candidates = build_download_candidates(info)
    if not candidates:
        raise UpdateError("该版本未提供可直接下载的更新包地址")

    expected_sha = str(info.get("sha256") or "").strip().lower()
    expected_size = int(info.get("size") or 0)
    range_sizes: dict[str, int] = {}
    if race and len(candidates) >= 2:
        if progress_cb:
            progress_cb(0, expected_size, 0.0, "正在并发测速选择最快下载节点...")
        probed_fast: list[tuple[float, int, str, str]] = []
        probed_rest: list[tuple[int, str, str]] = []
        with ThreadPoolExecutor(max_workers=min(10, len(candidates))) as pool:
            fut_map = {
                pool.submit(
                    _probe_download_candidate,
                    lbl,
                    u,
                    timeout=DEFAULT_PROBE_TIMEOUT,
                    probe_bytes=DEFAULT_PROBE_BYTES,
                    reference_bytes=expected_size or 16 * 1024 * 1024,
                ): (idx, lbl, u)
                for idx, (lbl, u) in enumerate(candidates)
            }
            for fut in as_completed(fut_map):
                idx, lbl, u = fut_map[fut]
                try:
                    ok, bps, _, _, sup_range, tot_sz = fut.result()
                except Exception:
                    ok, bps, sup_range, tot_sz = False, 0.0, False, 0
                if ok:
                    probed_fast.append((bps, idx, lbl, u))
                    if sup_range and (tot_sz > 0 or expected_size > 0):
                        range_sizes[u] = tot_sz or expected_size
                else:
                    probed_rest.append((idx, lbl, u))
        probed_fast.sort(key=lambda row: (-row[0], row[1]))
        probed_rest.sort(key=lambda row: row[0])
        candidates = [(lbl, u) for _, _, lbl, u in probed_fast] + [(lbl, u) for _, lbl, u in probed_rest]

    dest_zip.parent.mkdir(parents=True, exist_ok=True)
    part_path = dest_zip.with_name(dest_zip.name + ".part")

    errors: list[str] = []
    total_cands = len(candidates)
    for cand_idx, (label, url) in enumerate(candidates):
        if cancel_event is not None and cancel_event.is_set():
            raise UpdateCancelledError("已取消下载")
        has_fallback = (cand_idx < total_cands - 1)
        if progress_cb:
            progress_cb(0, expected_size, 0.0, f"正在连接 {label}...")
        try:
            downloaded = 0
            total = expected_size
            actual_sha = ""
            if part_path.exists():
                try:
                    part_path.unlink()
                except OSError:
                    pass

            # Fast path: 4-thread parallel HTTP Range download on verified 206-capable mirrors!
            known_range_total = range_sizes.get(url, 0)
            used_parallel = False
            if parallel_chunks and known_range_total >= PARALLEL_MIN_BYTES:
                try:
                    downloaded, actual_sha = _download_parallel_chunks(
                        label, url, part_path, known_range_total,
                        workers=PARALLEL_WORKERS, timeout=timeout,
                        progress_cb=progress_cb, cancel_event=cancel_event,
                        min_speed_bps=min_speed_bps, slow_check_after=slow_check_after,
                        has_fallback=has_fallback,
                    )
                    total = known_range_total
                    used_parallel = True
                except (UpdateCancelledError, _SlowMirrorError):
                    raise
                except Exception:
                    used_parallel = False
                    downloaded = 0
                    actual_sha = ""
                    if part_path.exists():
                        try:
                            part_path.unlink()
                        except OSError:
                            pass

            if not used_parallel:
                hasher = hashlib.sha256()
                t0 = time.monotonic()
                last_emit = 0.0
                resume_tries = 0
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise UpdateCancelledError("已取消下载")
                    headers = {"User-Agent": f"TDE/{APP_VERSION}"}
                    if downloaded > 0:
                        headers["Range"] = f"bytes={downloaded}-"
                    req = urllib.request.Request(url, headers=headers)
                    try:
                        with urllib.request.urlopen(req, timeout=timeout) as resp:
                            status = int(getattr(resp, "status", 200) or 200)
                            ctype = str(resp.headers.get("Content-Type") or "").lower()
                            if "text/html" in ctype:
                                raise UpdateError("节点返回了网页而非压缩包")
                            hdr_len = resp.headers.get("Content-Length")
                            if downloaded > 0 and status == 206:
                                mode = "ab"
                                if hdr_len and hdr_len.isdigit():
                                    total = downloaded + int(hdr_len)
                            else:
                                mode = "wb"
                                downloaded = 0
                                hasher = hashlib.sha256()
                                if hdr_len and hdr_len.isdigit():
                                    total = int(hdr_len)

                            with part_path.open(mode) as out:
                                while True:
                                    if cancel_event is not None and cancel_event.is_set():
                                        raise UpdateCancelledError("已取消下载")
                                    chunk = resp.read(CHUNK_SIZE)
                                    if not chunk:
                                        break
                                    out.write(chunk)
                                    hasher.update(chunk)
                                    downloaded += len(chunk)
                                    now_t = time.monotonic()
                                    elapsed = max(0.05, now_t - t0)
                                    avg_spd = downloaded / elapsed
                                    if (
                                        has_fallback
                                        and min_speed_bps > 0
                                        and elapsed >= slow_check_after
                                        and avg_spd < min_speed_bps
                                        and (not total or downloaded < total * 0.75)
                                    ):
                                        kb_s = avg_spd / 1024.0
                                        if progress_cb:
                                            progress_cb(0, expected_size, 0.0, f"{label} 较慢（{kb_s:.0f} KB/s），自动切换下一个节点...")
                                        raise UpdateError(f"下载过慢（{kb_s:.0f} KB/s）")
                                    if progress_cb and (now_t - last_emit >= 0.12 or (total and downloaded >= total)):
                                        progress_cb(downloaded, total, avg_spd, f"正在从 {label} 下载...")
                                        last_emit = now_t

                        if total > 0 and downloaded < total:
                            if resume_tries < max_resume_retries and downloaded > 0:
                                resume_tries += 1
                                if progress_cb:
                                    progress_cb(downloaded, total, 0.0, f"{label} 中断，正在断点续传（第 {resume_tries} 次）...")
                                time.sleep(0.4)
                                continue
                            raise UpdateError(f"下载未完整（{downloaded}/{total} 字节）")
                        break
                    except (UpdateCancelledError, UpdateError):
                        raise
                    except Exception as stream_exc:
                        if downloaded > 0 and resume_tries < max_resume_retries:
                            resume_tries += 1
                            if progress_cb:
                                progress_cb(downloaded, total, 0.0, f"{label} 连接波动，断点续传中（第 {resume_tries} 次）...")
                            time.sleep(0.5)
                            continue
                        raise stream_exc
                actual_sha = hasher.hexdigest().lower()

            if downloaded < min_bytes:
                raise UpdateError(f"下载体积过小（{downloaded} 字节），疑似无效响应")

            if expected_sha and actual_sha != expected_sha:
                raise UpdateError("SHA-256 校验不一致，已拒绝该镜像包")

            if progress_cb:
                progress_cb(downloaded, max(total, downloaded), 0.0, "正在校验压缩包完整性...")
            root_prefix = validate_patch_zip(part_path) if patch_mode else validate_portable_zip(part_path)

            if dest_zip.exists():
                dest_zip.unlink()
            part_path.replace(dest_zip)
            return {
                "path": dest_zip,
                "sha256": actual_sha,
                "size": downloaded,
                "source": label,
                "root_prefix": root_prefix,
                "patch_mode": patch_mode,
            }
        except UpdateCancelledError:
            if part_path.exists():
                try:
                    part_path.unlink()
                except OSError:
                    pass
            raise
        except Exception as exc:
            errors.append(f"{label}: {exc}")
            if part_path.exists():
                try:
                    part_path.unlink()
                except OSError:
                    pass

    detail = "；".join(errors[-2:]) if errors else "未知网络错误"
    raise UpdateError(f"所有下载源均失败（{detail}）")


def _check_dir_writable(target_dir: Path) -> None:
    probe = target_dir / f".tde_update_probe_{uuid.uuid4().hex[:8]}"
    try:
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
    except OSError as exc:
        raise UpdateError(
            f"当前程序目录无写入权限（{target_dir}）。请将 TDE 移至非系统保护目录，或手动解压新版覆盖。"
        ) from exc


def _cmd_escape(value: str) -> str:
    return str(value).replace("%", "%%")


def stage_and_build_updater_script(
    zip_path: Path,
    install_dir: Path,
    *,
    pid: int | None = None,
    staging_root: Path | None = None,
    launch_exe: bool = True,
    patch_mode: bool = False,
    already_verified: bool = False,
    max_extract_attempts: int = 2,
) -> dict:
    """Safely extract full or incremental patch zip to staging and generate an AV-friendly native UTF-8 .cmd updater."""
    install_dir = Path(install_dir).resolve()
    if not install_dir.is_dir():
        raise UpdateError(f"目标安装目录不存在：{install_dir}")
    _check_dir_writable(install_dir)

    verify_crc = not already_verified
    root_prefix = (
        validate_patch_zip(zip_path, verify_crc=verify_crc)
        if patch_mode
        else validate_portable_zip(zip_path, verify_crc=verify_crc)
    )
    base_tmp = Path(staging_root) if staging_root is not None else (Path(tempfile.gettempdir()) / "tde_update")
    run_id = uuid.uuid4().hex[:10]
    staging_dir = base_tmp / f"staging_{run_id}"

    attempts = max(1, int(max_extract_attempts or 1))
    last_exc: Exception | None = None
    for attempt in range(attempts):
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)
        staging_dir.mkdir(parents=True, exist_ok=True)
        try:
            with zipfile.ZipFile(zip_path, "r") as zf:
                zf.extractall(staging_dir)
            last_exc = None
            break
        except (zipfile.BadZipFile, zlib.error, OSError) as exc:
            last_exc = exc
            if attempt + 1 < attempts:
                time.sleep(0.25)
    if last_exc is not None:
        shutil.rmtree(staging_dir, ignore_errors=True)
        raise UpdateError(
            f"解压更新包失败（{last_exc}）。可能是杀软拦截临时目录或本机磁盘/内存偶发波动，请重试一次或改用网盘手动覆盖。"
        ) from last_exc

    payload_dir = (staging_dir / root_prefix) if root_prefix else staging_dir
    if not (payload_dir / "TDE.exe").is_file():
        raise UpdateError("解压后未找到 TDE.exe，已中止更新")

    wait_pid = int(pid if pid is not None else os.getpid())
    script_path = base_tmp / f"apply_update_{run_id}.cmd"
    log_dir = install_dir / "data" / "logs"
    log_path = log_dir / "updater.log"
    preserved_xd = " ".join(f'"{d}"' for d in PRESERVED_DATA_DIRS)
    mode_lbl = "patch" if patch_mode else "full"

    if patch_mode:
        internal_block = (
            'if exist "%SRC%\\_internal\\tft_assistant\\assets" (\r\n'
            '  robocopy "%SRC%\\_internal\\tft_assistant\\assets" "%DST%\\_internal\\tft_assistant\\assets" /MIR /R:10 /W:1 /NFL /NDL /NJH /NJS /NC /NS >nul\r\n'
            '  if errorlevel 8 (\r\n'
            '    echo ERROR: Failed to mirror assets >> "%LOGFILE%"\r\n'
            '    set "EXIT_CODE=1"\r\n'
            '    goto cleanup\r\n'
            '  )\r\n'
            '  echo Patched _internal\\tft_assistant\\assets OK >> "%LOGFILE%"\r\n'
            ')\r\n'
        )
    else:
        internal_block = (
            'if exist "%SRC%\\_internal" (\r\n'
            '  robocopy "%SRC%\\_internal" "%DST%\\_internal" /MIR /R:15 /W:1 /NFL /NDL /NJH /NJS /NC /NS >nul\r\n'
            '  if errorlevel 8 (\r\n'
            '    echo ERROR: Failed to sync _internal >> "%LOGFILE%"\r\n'
            '    set "EXIT_CODE=1"\r\n'
            '    goto cleanup\r\n'
            '  )\r\n'
            '  echo Replaced _internal OK >> "%LOGFILE%"\r\n'
            ')\r\n'
        )

    launch_block = (
        'echo Relaunching TDE.exe >> "%LOGFILE%"\r\n'
        'start "" /D "%DST%" "%DST%\\TDE.exe"\r\n'
        if launch_exe
        else ""
    )

    # Native UTF-8 (no-BOM) .cmd batch script: avoids PowerShell -ExecutionPolicy Bypass AV false positives
    # on Chinese Windows PCs (360/Huorong/Defender) while handling Chinese paths cleanly via chcp 65001.
    script_body = (
        "@echo off\r\n"
        "chcp 65001 >nul\r\n"
        "setlocal EnableExtensions\r\n"
        f'set "SRC={_cmd_escape(str(payload_dir))}"\r\n'
        f'set "DST={_cmd_escape(str(install_dir))}"\r\n'
        f'set "STAGE={_cmd_escape(str(staging_dir))}"\r\n'
        f'set "ZIPFILE={_cmd_escape(str(zip_path))}"\r\n'
        f'set "LOGDIR={_cmd_escape(str(log_dir))}"\r\n'
        f'set "LOGFILE={_cmd_escape(str(log_path))}"\r\n'
        f'set "RUNID={run_id}"\r\n'
        f'set "WAITPID={wait_pid}"\r\n'
        'set "EXIT_CODE=0"\r\n'
        'if not exist "%LOGDIR%" mkdir "%LOGDIR%" >nul 2>&1\r\n'
        f'echo %DATE% %TIME% Updater started mode={mode_lbl} wait_pid=%WAITPID% dst=%DST% >> "%LOGFILE%"\r\n'
        "\r\n"
        ":wait_loop\r\n"
        "set /a WAIT_COUNT=0\r\n"
        ":wait_step\r\n"
        'tasklist /FI "PID eq %WAITPID%" /NH 2>nul | findstr /R /C:" %WAITPID% " >nul\r\n'
        "if errorlevel 1 goto wait_done\r\n"
        "set /a WAIT_COUNT+=1\r\n"
        "if %WAIT_COUNT% GEQ 45 goto wait_done\r\n"
        "ping -n 2 127.0.0.1 >nul\r\n"
        "goto wait_step\r\n"
        ":wait_done\r\n"
        "ping -n 2 127.0.0.1 >nul\r\n"
        "\r\n"
        f"{internal_block}"
        "\r\n"
        'if exist "%SRC%\\data" (\r\n'
        f'  robocopy "%SRC%\\data" "%DST%\\data" /E /XD {preserved_xd} /R:10 /W:1 /NFL /NDL /NJH /NJS /NC /NS >nul\r\n'
        '  if errorlevel 8 (\r\n'
        '    echo ERROR: Failed to merge data >> "%LOGFILE%"\r\n'
        '    set "EXIT_CODE=1"\r\n'
        '    goto cleanup\r\n'
        '  )\r\n'
        '  echo Merged data OK >> "%LOGFILE%"\r\n'
        ')\r\n'
        "\r\n"
        "set /a EXE_TRY=0\r\n"
        ":copy_exe\r\n"
        'copy /y "%SRC%\\TDE.exe" "%DST%\\TDE.exe" >nul 2>&1\r\n'
        "if not errorlevel 1 goto exe_ok\r\n"
        'if exist "%DST%\\TDE.exe" move /y "%DST%\\TDE.exe" "%DST%\\TDE.exe.old_%RUNID%" >nul 2>&1\r\n'
        'copy /y "%SRC%\\TDE.exe" "%DST%\\TDE.exe" >nul 2>&1\r\n'
        "if not errorlevel 1 goto exe_ok\r\n"
        "set /a EXE_TRY+=1\r\n"
        "if %EXE_TRY% GEQ 20 (\r\n"
        '  echo ERROR: Failed to replace TDE.exe after 20 retries >> "%LOGFILE%"\r\n'
        '  set "EXIT_CODE=1"\r\n'
        "  goto cleanup\r\n"
        ")\r\n"
        "ping -n 2 127.0.0.1 >nul\r\n"
        "goto copy_exe\r\n"
        ":exe_ok\r\n"
        'if exist "%DST%\\TDE.exe.old_%RUNID%" del /f /q "%DST%\\TDE.exe.old_%RUNID%" >nul 2>&1\r\n'
        'for %%F in (README.md USER_GUIDE.md LICENSE) do (\r\n'
        '  if exist "%SRC%\\%%F" copy /y "%SRC%\\%%F" "%DST%\\%%F" >nul 2>&1\r\n'
        ")\r\n"
        'echo Replaced TDE.exe OK >> "%LOGFILE%"\r\n'
        f"{launch_block}"
        "\r\n"
        ":cleanup\r\n"
        'if exist "%STAGE%" rmdir /s /q "%STAGE%" >nul 2>&1\r\n'
        'if exist "%ZIPFILE%" del /f /q "%ZIPFILE%" >nul 2>&1\r\n'
        'set "SELF=%~f0"\r\n'
        'endlocal & set "EC=%EXIT_CODE%" & set "SELF_DEL=%SELF%"\r\n'
        'if exist "%SELF_DEL%" start "" /b cmd /c "ping -n 2 127.0.0.1 >nul & del /f /q ""%SELF_DEL%"" >nul 2>&1"\r\n'
        "exit /b %EC%\r\n"
    )
    # UTF-8 WITHOUT BOM so cmd.exe parses @echo off + chcp 65001 cleanly with Chinese paths!
    script_path.write_text(script_body, encoding="utf-8")
    return {
        "script_path": script_path,
        "payload_dir": payload_dir,
        "staging_dir": staging_dir,
        "patch_mode": patch_mode,
    }


def launch_updater_script(script_path: Path) -> subprocess.Popen:
    """Spawn the generated Windows update script detached from the current process.

    Uses native cmd.exe for .cmd batch updaters (avoids PowerShell ExecutionPolicy Bypass
    antivirus false positives on Chinese Windows PCs) and falls back to powershell.exe for .ps1.
    """
    flags = 0
    for attr in ("CREATE_NEW_PROCESS_GROUP", "CREATE_NO_WINDOW"):
        flags |= getattr(subprocess, attr, 0)
    sp = Path(script_path)
    if sp.suffix.lower() == ".ps1":
        cmd = [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-WindowStyle",
            "Hidden",
            "-File",
            str(sp),
        ]
    else:
        cmd = ["cmd.exe", "/d", "/c", str(sp)]
    return subprocess.Popen(
        cmd,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
        close_fds=True,
    )
