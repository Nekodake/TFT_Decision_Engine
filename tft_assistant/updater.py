"""Self-update check, multi-source resilient download, verification, and safe in-place upgrade for TDE."""
from __future__ import annotations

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

from . import APP_VERSION, GITHUB_REPO, LATEST_RELEASE_API, RELEASES_URL, is_newer_version

PORTABLE_ASSET_NAME = "TDE_Win64_Portable.zip"

# Mainland China accessible manifest mirrors (jsDelivr fastly/cdn + GitHub raw fallback)
MANIFEST_URLS = (
    f"https://fastly.jsdelivr.net/gh/{GITHUB_REPO}@main/latest_release.json",
    f"https://cdn.jsdelivr.net/gh/{GITHUB_REPO}@main/latest_release.json",
    f"https://raw.githubusercontent.com/{GITHUB_REPO}/main/latest_release.json",
)

# Fallback acceleration proxies for github.com release assets (ALWAYS verified via SHA-256 + zip integrity!)
GITHUB_PROXY_PREFIXES = (
    ("国内加速节点 1", "https://gh-proxy.com/"),
    ("国内加速节点 2", "https://ghfast.top/"),
)

# Subdirectories inside <install_dir>/data that hold user-authored state and must NEVER be overwritten.
PRESERVED_DATA_DIRS = ("config", "logs", "recaps")

CHUNK_SIZE = 64 * 1024
DEFAULT_MIN_ZIP_BYTES = 10 * 1024 * 1024  # 10 MB guard against HTML error pages


class UpdateError(RuntimeError):
    """Raised when downloading, validating, or staging a release update fails."""


class UpdateCancelledError(UpdateError):
    """Raised when the user cancels an active update download."""


def is_frozen_portable() -> bool:
    """Return True when running from a PyInstaller-packaged portable executable."""
    return bool(getattr(sys, "frozen", False))


def current_install_dir() -> Path:
    """Return the root directory of the current installation."""
    if is_frozen_portable():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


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


def _parse_github_release(payload: dict) -> dict | None:
    tag = str(payload.get("tag_name") or "").strip()
    if not tag:
        return None
    assets = payload.get("assets") if isinstance(payload.get("assets"), list) else []
    target_asset = None
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        aname = str(asset.get("name") or "")
        if aname.lower() == PORTABLE_ASSET_NAME.lower() or aname.lower().endswith(".zip"):
            target_asset = asset
            if aname.lower() == PORTABLE_ASSET_NAME.lower():
                break

    download_urls: list[str] = []
    size = 0
    sha256 = ""
    if target_asset:
        dl = str(target_asset.get("browser_download_url") or "").strip()
        if dl:
            download_urls.append(dl)
        try:
            size = int(target_asset.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        digest = str(target_asset.get("digest") or "").strip()
        if digest.lower().startswith("sha256:"):
            sha256 = digest.split(":", 1)[1].strip().lower()
        elif re.fullmatch(r"[0-9a-fA-F]{64}", digest):
            sha256 = digest.lower()

    return {
        "tag": tag,
        "version": tag.lstrip("vV"),
        "name": str(payload.get("name") or tag).strip(),
        "notes": str(payload.get("body") or "").strip(),
        "url": str(payload.get("html_url") or RELEASES_URL).strip(),
        "pan_url": "",
        "download_urls": download_urls,
        "size": size,
        "sha256": sha256,
        "source": "github",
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
        "download_urls": download_urls,
        "size": size,
        "sha256": sha,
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
    # Query CDN manifest either when GitHub API is unreachable OR to enrich sha256/pan_url/mirrors
    if (gh_info is None or not gh_info.get("sha256") or not gh_info.get("pan_url")) and manifest_urls:
        for murl in manifest_urls:
            mraw = _http_get_json(murl, timeout=min(timeout, 3.5))
            if mraw:
                man_info = _parse_manifest_payload(mraw)
                if man_info:
                    break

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
                if not chosen.get("notes") and man_info.get("notes"):
                    chosen["notes"] = man_info["notes"]
                for extra_u in man_info.get("download_urls") or []:
                    if extra_u not in chosen["download_urls"]:
                        chosen["download_urls"].append(extra_u)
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
            _add(direct_non_gh, "直连高速源", u)

    return direct_non_gh + direct_gh + proxied_gh


def validate_portable_zip(zip_path: Path) -> str:
    """Validate zip integrity, reject path traversal, and verify TDE.exe + _internal layout.

    Returns the top-level prefix inside the archive (``'TDE'`` or ``''``).
    """
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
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

    if "TDE/TDE.exe" in norm_names and any(n.startswith("TDE/_internal/") for n in norm_names):
        return "TDE"
    if "TDE.exe" in norm_names and any(n.startswith("_internal/") for n in norm_names):
        return ""
    raise UpdateError("更新包结构不完整（缺少 TDE.exe 或 _internal 运行库）")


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
    timeout: float = 18.0,
    min_bytes: int = DEFAULT_MIN_ZIP_BYTES,
) -> dict:
    """Download & verify portable zip across candidate mirrors with progress callbacks.

    ``progress_cb(downloaded_bytes, total_bytes, speed_bps, status_text)`` is called periodically.
    """
    candidates = build_download_candidates(info)
    if not candidates:
        raise UpdateError("该版本未提供可直接下载的便携版压缩包地址")

    expected_sha = str(info.get("sha256") or "").strip().lower()
    expected_size = int(info.get("size") or 0)
    dest_zip.parent.mkdir(parents=True, exist_ok=True)
    part_path = dest_zip.with_name(dest_zip.name + ".part")

    errors: list[str] = []
    for label, url in candidates:
        if cancel_event is not None and cancel_event.is_set():
            raise UpdateCancelledError("已取消下载")
        if progress_cb:
            progress_cb(0, expected_size, 0.0, f"正在连接 {label}...")
        try:
            req = urllib.request.Request(url, headers={"User-Agent": f"TDE/{APP_VERSION}"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                hdr_len = resp.headers.get("Content-Length")
                total = int(hdr_len) if (hdr_len and hdr_len.isdigit()) else expected_size
                hasher = hashlib.sha256()
                downloaded = 0
                t0 = time.monotonic()
                last_emit = 0.0

                with part_path.open("wb") as out:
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
                        if progress_cb and (now_t - last_emit >= 0.12 or (total and downloaded >= total)):
                            elapsed = max(0.05, now_t - t0)
                            progress_cb(downloaded, total, downloaded / elapsed, f"正在从 {label} 下载...")
                            last_emit = now_t

            if downloaded < min_bytes:
                raise UpdateError(f"下载体积过小（{downloaded} 字节），疑似无效响应")

            actual_sha = hasher.hexdigest().lower()
            if expected_sha and actual_sha != expected_sha:
                raise UpdateError("SHA-256 校验不一致，已拒绝该镜像包")

            if progress_cb:
                progress_cb(downloaded, max(total, downloaded), 0.0, "正在校验压缩包完整性...")
            root_prefix = validate_portable_zip(part_path)

            if dest_zip.exists():
                dest_zip.unlink()
            part_path.replace(dest_zip)
            return {
                "path": dest_zip,
                "sha256": actual_sha,
                "size": downloaded,
                "source": label,
                "root_prefix": root_prefix,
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


def _ps_single_quote(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def stage_and_build_updater_script(
    zip_path: Path,
    install_dir: Path,
    *,
    pid: int | None = None,
    staging_root: Path | None = None,
    launch_exe: bool = True,
) -> dict:
    """Safely extract zip to staging and generate a UTF-8 Windows PowerShell self-update script.

    The script waits for ``pid`` to exit, updates ``TDE.exe``, mirrors ``_internal``,
    merges ``data`` while excluding ``data/config``, ``data/logs``, and ``data/recaps``,
    and relaunches ``TDE.exe``. Handles Chinese and space-containing paths cleanly.
    """
    install_dir = Path(install_dir).resolve()
    if not install_dir.is_dir():
        raise UpdateError(f"目标安装目录不存在：{install_dir}")
    _check_dir_writable(install_dir)

    root_prefix = validate_portable_zip(zip_path)
    base_tmp = Path(staging_root) if staging_root is not None else (Path(tempfile.gettempdir()) / "tde_update")
    run_id = uuid.uuid4().hex[:10]
    staging_dir = base_tmp / f"staging_{run_id}"
    staging_dir.mkdir(parents=True, exist_ok=True)

    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(staging_dir)

    payload_dir = (staging_dir / root_prefix) if root_prefix else staging_dir
    if not (payload_dir / "TDE.exe").is_file():
        raise UpdateError("解压后未找到 TDE.exe，已中止更新")

    wait_pid = int(pid if pid is not None else os.getpid())
    script_path = base_tmp / f"apply_update_{run_id}.ps1"
    log_path = install_dir / "data" / "logs" / "updater.log"
    preserved_arr = ", ".join(_ps_single_quote(d) for d in PRESERVED_DATA_DIRS)
    launch_block = (
        'Log "Relaunching TDE.exe"\r\n'
        'Start-Process -FilePath (Join-Path $Dst "TDE.exe") -WorkingDirectory $Dst\r\n'
        if launch_exe
        else ""
    )

    script_body = (
        "$ErrorActionPreference = 'Stop'\r\n"
        f"$Src = {_ps_single_quote(str(payload_dir))}\r\n"
        f"$Dst = {_ps_single_quote(str(install_dir))}\r\n"
        f"$Stage = {_ps_single_quote(str(staging_dir))}\r\n"
        f"$ZipFile = {_ps_single_quote(str(zip_path))}\r\n"
        f"$LogFile = {_ps_single_quote(str(log_path))}\r\n"
        f"$RunId = {_ps_single_quote(run_id)}\r\n"
        f"$WaitPid = {wait_pid}\r\n"
        f"$Preserved = @({preserved_arr})\r\n"
        "function Log($msg) {\r\n"
        "    try {\r\n"
        "        $dir = Split-Path -Parent $LogFile\r\n"
        "        if (-not (Test-Path $dir)) { New-Item -ItemType Directory -Path $dir -Force | Out-Null }\r\n"
        "        Add-Content -LiteralPath $LogFile -Value ((Get-Date -Format 's') + ' ' + $msg) -Encoding UTF8\r\n"
        "    } catch {}\r\n"
        "}\r\n"
        "try {\r\n"
        "    Log \"Updater started wait_pid=$WaitPid dst=$Dst\"\r\n"
        "    for ($i = 0; $i -lt 50; $i++) {\r\n"
        "        if (-not (Get-Process -Id $WaitPid -ErrorAction SilentlyContinue)) { break }\r\n"
        "        Start-Sleep -Milliseconds 300\r\n"
        "    }\r\n"
        "    Start-Sleep -Milliseconds 350\r\n"
        "    # 1. Replace _internal safely via atomic rename-aside + copy (never nests _internal\\_internal)\r\n"
        "    $SrcInt = Join-Path $Src '_internal'\r\n"
        "    $DstInt = Join-Path $Dst '_internal'\r\n"
        "    $OldInt = Join-Path $Dst (\"_internal.old_\" + $RunId)\r\n"
        "    if (Test-Path $SrcInt) {\r\n"
        "        if (Test-Path $DstInt) {\r\n"
        "            $moved = $false\r\n"
        "            for ($r = 0; $r -lt 12; $r++) {\r\n"
        "                try { Move-Item -LiteralPath $DstInt -Destination $OldInt -Force; $moved = $true; break }\r\n"
        "                catch { Start-Sleep -Milliseconds 400 }\r\n"
        "            }\r\n"
        "            if (-not $moved) {\r\n"
        "                for ($r = 0; $r -lt 8; $r++) {\r\n"
        "                    try { Remove-Item -LiteralPath $DstInt -Recurse -Force; break }\r\n"
        "                    catch { Start-Sleep -Milliseconds 400 }\r\n"
        "                }\r\n"
        "            }\r\n"
        "        }\r\n"
        "        Copy-Item -LiteralPath $SrcInt -Destination $DstInt -Recurse -Force\r\n"
        "        if (Test-Path $OldInt) { Remove-Item -LiteralPath $OldInt -Recurse -Force -ErrorAction SilentlyContinue }\r\n"
        "        Log 'Replaced _internal OK'\r\n"
        "    }\r\n"
        "    # 2. Merge data directory while strictly preserving user config/logs/recaps\r\n"
        "    $SrcData = Join-Path $Src 'data'\r\n"
        "    $DstData = Join-Path $Dst 'data'\r\n"
        "    if (Test-Path $SrcData) {\r\n"
        "        if (-not (Test-Path $DstData)) { New-Item -ItemType Directory -Path $DstData -Force | Out-Null }\r\n"
        "        Get-ChildItem -LiteralPath $SrcData -Force | ForEach-Object {\r\n"
        "            if ($Preserved -contains $_.Name) { return }\r\n"
        "            $target = Join-Path $DstData $_.Name\r\n"
        "            if ($_.PSIsContainer) {\r\n"
        "                if (Test-Path $target) { Remove-Item -LiteralPath $target -Recurse -Force }\r\n"
        "                Copy-Item -LiteralPath $_.FullName -Destination $target -Recurse -Force\r\n"
        "            } else {\r\n"
        "                Copy-Item -LiteralPath $_.FullName -Destination $target -Force\r\n"
        "            }\r\n"
        "        }\r\n"
        "        Log 'Merged data OK'\r\n"
        "    }\r\n"
        "    # 3. Replace TDE.exe and top-level docs with retry\r\n"
        "    foreach ($fname in @('TDE.exe', 'README.md', 'USER_GUIDE.md', 'LICENSE')) {\r\n"
        "        $sf = Join-Path $Src $fname\r\n"
        "        if (Test-Path $sf) {\r\n"
        "            $df = Join-Path $Dst $fname\r\n"
        "            for ($r = 0; $r -lt 12; $r++) {\r\n"
        "                try { Copy-Item -LiteralPath $sf -Destination $df -Force; break }\r\n"
        "                catch { Start-Sleep -Milliseconds 400 }\r\n"
        "            }\r\n"
        "        }\r\n"
        "    }\r\n"
        "    Log 'Replaced TDE.exe OK'\r\n"
        f"    {launch_block}"
        "} catch {\r\n"
        "    Log ('ERROR: ' + $_.Exception.Message)\r\n"
        "    throw\r\n"
        "} finally {\r\n"
        "    Remove-Item -LiteralPath $Stage -Recurse -Force -ErrorAction SilentlyContinue\r\n"
        "    Remove-Item -LiteralPath $ZipFile -Force -ErrorAction SilentlyContinue\r\n"
        "    Remove-Item -LiteralPath $MyInvocation.MyCommand.Path -Force -ErrorAction SilentlyContinue\r\n"
        "}\r\n"
    )
    # UTF-8 with BOM ensures Windows PowerShell 5.1 reads Chinese paths without garbling!
    script_path.write_text(script_body, encoding="utf-8-sig")
    return {
        "script_path": script_path,
        "payload_dir": payload_dir,
        "staging_dir": staging_dir,
    }


def launch_updater_script(script_path: Path) -> subprocess.Popen:
    """Spawn the generated Windows PowerShell update script detached from the current process.

    IMPORTANT: On Windows 11, combining DETACHED_PROCESS with CREATE_NO_WINDOW causes
    powershell.exe to exit immediately (rc=0) without executing -File. Use ONLY
    CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW with DEVNULL stdio handles.
    """
    flags = 0
    for attr in ("CREATE_NEW_PROCESS_GROUP", "CREATE_NO_WINDOW"):
        flags |= getattr(subprocess, attr, 0)
    return subprocess.Popen(
        [
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-WindowStyle",
            "Hidden",
            "-File",
            str(script_path),
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=flags,
        close_fds=True,
    )
