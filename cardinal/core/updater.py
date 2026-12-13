#!/usr/bin/env python3
"""Модуль проверки и безопасной установки обновлений Starvell Cardinal."""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any, Callable

import requests
from requests.adapters import HTTPAdapter

from cardinal.core.paths import DEFAULT_VERSION, PROJECT_ROOT

log = logging.getLogger("starvell.updater")

DEFAULT_UPDATE_REPO = "alikbot001/car_serv"
USER_AGENT = "StarvellCardinal-Updater/3.1"

_PROTECTED_TOP_DIRS = frozenset({
    "storage",
    "plugins",
    "plugins_disabled",
    "backups",
    ".venv",
    ".git",
    "__pycache__",
})
_PROTECTED_TOP_DIRS_LOWER = frozenset(d.lower() for d in _PROTECTED_TOP_DIRS)

MAX_ARCHIVE_BYTES = 50 * 1024 * 1024
MAX_TOTAL_UNCOMPRESSED_BYTES = 150 * 1024 * 1024
MAX_SINGLE_FILE_BYTES = 25 * 1024 * 1024
_STREAM_CHUNK_SIZE = 64 * 1024

OBSOLETE_V30_ROOT_FILES: frozenset[str] = frozenset({
    "run.py",
    "starvell_api.py",
    "starvell_bindings.py",
    "starvell_commission.py",
    "starvell_compat.py",
    "starvell_env.py",
    "starvell_errors.py",
    "starvell_features.py",
    "starvell_launcher_gui.py",
    "starvell_runtime.py",
    "starvell_tg_ui.py",
    "starvell_ui_kit.py",
    "starvell_updater.py",
    "starvell_web.py",
    "README.md",
})

_DRIVE_LETTER_RE = re.compile(r"^[A-Za-z]:")


_ORIG_REQUESTS_GET = requests.get
_HTTP_SESSION: requests.Session | None = None


def _get_http_session() -> requests.Session:
    global _HTTP_SESSION
    if _HTTP_SESSION is None:
        sess = requests.Session()
        adapter = HTTPAdapter(pool_connections=4, pool_maxsize=8)
        sess.mount("https://", adapter)
        sess.mount("http://", adapter)
        _HTTP_SESSION = sess
    return _HTTP_SESSION


def _http_get(url: str, **kwargs: Any) -> requests.Response:
    if requests.get is not _ORIG_REQUESTS_GET:
        return requests.get(url, **kwargs)
    return _get_http_session().get(url, **kwargs)


def get_update_repo() -> str:
    """Возвращает репозиторий обновлений (owner/repo) с учётом STARVELL_UPDATE_REPO."""
    raw = (os.getenv("STARVELL_UPDATE_REPO", DEFAULT_UPDATE_REPO) or "").strip().strip("/")
    return raw or DEFAULT_UPDATE_REPO


def _parse_version_tuple(version: Any) -> tuple[int, ...]:
    nums = re.findall(r"\d+", str(version or ""))
    if not nums:
        return (0,)
    return tuple(int(n) for n in nums)


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def read_local_version(root: Path) -> dict[str, Any]:
    """Читает локальный version.json (UTF-8 с поддержкой BOM), при ошибке возвращает fallback."""
    fallback = {"version": DEFAULT_VERSION, "build": 0, "changelog": ""}
    vpath = Path(root) / "version.json"
    if not vpath.is_file():
        return dict(fallback)
    try:
        raw = json.loads(vpath.read_text(encoding="utf-8-sig"))
        if not isinstance(raw, dict):
            return dict(fallback)
        return {
            "version": str(raw.get("version") or fallback["version"]).strip(),
            "build": _safe_int(raw.get("build"), 0),
            "changelog": str(raw.get("changelog") or "").strip(),
        }
    except Exception:
        return dict(fallback)


def is_protected_path(rel_path: str) -> bool:
    """Проверяет, относится ли относительный путь к защищённым файлам/папкам пользователя."""
    norm = rel_path.replace("\\", "/").strip("/")
    if not norm:
        return True
    parts = [p for p in norm.split("/") if p]
    if not parts:
        return True

    parts_lower = [p.lower() for p in parts]
    top_lower = parts_lower[0]
    if top_lower in _PROTECTED_TOP_DIRS_LOWER:
        return True
    if "__pycache__" in parts_lower or ".git" in parts_lower:
        return True
    if top_lower == ".env" or (top_lower.startswith(".env.") and top_lower != ".env.example"):
        return True
    return False


def _validate_zip_entry_name(raw_name: str) -> list[str]:
    """Проверяет путь элемента архива на Zip-Slip (.., абсолютные пути, буквы дисков).

    Возвращает список безопасных сегментов пути или выбрасывает ValueError.
    """
    if not raw_name or "\x00" in raw_name:
        raise ValueError(f"Некорректное имя файла в архиве: {raw_name!r}")
    if raw_name.startswith(("/", "\\")):
        raise ValueError(f"Абсолютный путь в архиве запрещён: {raw_name!r}")
    if _DRIVE_LETTER_RE.match(raw_name):
        raise ValueError(f"Путь с буквой диска в архиве запрещён: {raw_name!r}")

    norm = raw_name.replace("\\", "/")
    parts = [p for p in norm.split("/") if p and p != "."]
    for part in parts:
        if part == ".." or _DRIVE_LETTER_RE.match(part):
            raise ValueError(f"Обнаружена попытка выхода за пределы каталога (Zip-Slip): {raw_name!r}")
    return parts


def _detect_single_root_prefix(all_parts: list[list[str]]) -> str | None:
    """Определяет общую корневую папку GitHub-архива (например, car_serv-main/)."""
    non_empty = [p for p in all_parts if p]
    if not non_empty:
        return None
    first = non_empty[0][0]
    if all(p[0] == first for p in non_empty) and any(len(p) >= 2 for p in non_empty):
        return first
    return None


def _atomic_write_bytes(dest: Path, data: bytes, *, preserve_sh_exec: bool = True) -> None:
    """Атомарно записывает файл через временный файл + os.replace с ретраями при PermissionError."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_fd, tmp_name = tempfile.mkstemp(prefix=f".{dest.name}.", suffix=".tmp", dir=str(dest.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(tmp_fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass

        if preserve_sh_exec and os.name == "posix" and dest.suffix == ".sh":
            os.chmod(tmp_path, 0o755)

        last_exc: PermissionError | None = None
        for attempt in range(1, 5):
            try:
                os.replace(tmp_path, dest)
                last_exc = None
                break
            except PermissionError as exc:
                last_exc = exc
                if attempt < 4:
                    time.sleep(0.25 * attempt)
        if last_exc is not None:
            raise last_exc

        if preserve_sh_exec and os.name == "posix" and dest.suffix == ".sh":
            try:
                os.chmod(dest, 0o755)
            except OSError:
                pass
    except Exception:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        raise


def _atomic_replace_file(src_path: Path, dest: Path, *, preserve_sh_exec: bool = True) -> None:
    """Атомарно переносит подготовленный файл src_path в dest с ретраями при PermissionError."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if preserve_sh_exec and os.name == "posix" and dest.suffix == ".sh":
        try:
            os.chmod(src_path, 0o755)
        except OSError:
            pass

    last_exc: PermissionError | None = None
    for attempt in range(1, 5):
        try:
            os.replace(src_path, dest)
            last_exc = None
            break
        except PermissionError as exc:
            last_exc = exc
            if attempt < 4:
                time.sleep(0.25 * attempt)
    if last_exc is not None:
        raise last_exc

    if preserve_sh_exec and os.name == "posix" and dest.suffix == ".sh":
        try:
            os.chmod(dest, 0o755)
        except OSError:
            pass


def _cleanup_obsolete_root_files(
    root_path: Path,
    written_rel_paths: set[str],
    *,
    emit: Callable[[str], None] | None = None,
) -> int:
    """Безопасно удаляет устаревшие плоские файлы v3.0.x из корня после перехода на cardinal/ + main.py."""
    resolved_root = Path(root_path).resolve()
    if not ((resolved_root / "main.py").is_file() and (resolved_root / "cardinal" / "__init__.py").is_file()):
        return 0

    written_norm = {p.replace("\\", "/").strip("/") for p in (written_rel_paths or set())}
    cleaned_count = 0

    for name in sorted(OBSOLETE_V30_ROOT_FILES):
        if name in written_norm or is_protected_path(name):
            continue
        direct = resolved_root / name
        if not (direct.exists() or direct.is_symlink()):
            continue
        try:
            candidate = direct.resolve()
        except OSError:
            continue
        if candidate.parent != resolved_root:
            continue
        if not (direct.is_file() or direct.is_symlink()):
            continue
        try:
            direct.unlink()
            cleaned_count += 1
        except OSError as exc:
            log.warning("Не удалось удалить устаревший файл %s: %s", name, exc)
            if callable(emit):
                emit(f"Предупреждение: не удалось удалить устаревший файл {name} ({exc}).")

    if cleaned_count > 0 and callable(emit):
        emit(f"Удалено устаревших корневых файлов v3.0.x: {cleaned_count}.")
    return cleaned_count


def check_for_updates(root: Path, timeout: float = 10.0) -> dict[str, Any]:
    """Проверяет наличие новой версии Starvell Cardinal на GitHub."""
    root_path = Path(root)
    local = read_local_version(root_path)
    repo = get_update_repo()
    url = f"https://raw.githubusercontent.com/{repo}/main/version.json?t={int(time.time())}"

    try:
        resp = _http_get(
            url,
            timeout=timeout,
            headers={"User-Agent": USER_AGENT},
        )
        if resp.status_code != 200:
            return {
                "ok": False,
                "update_available": False,
                "local_version": local["version"],
                "local_build": local["build"],
                "remote_version": "",
                "remote_build": 0,
                "changelog": "",
                "error": f"Сервер обновлений вернул HTTP {resp.status_code}.",
            }
        data = resp.json()
        if not isinstance(data, dict):
            raise ValueError("Некорректный формат version.json")
    except requests.Timeout:
        return {
            "ok": False,
            "update_available": False,
            "local_version": local["version"],
            "local_build": local["build"],
            "remote_version": "",
            "remote_build": 0,
            "changelog": "",
            "error": "Превышено время ожидания при подключении к серверу обновлений.",
        }
    except requests.RequestException as exc:
        return {
            "ok": False,
            "update_available": False,
            "local_version": local["version"],
            "local_build": local["build"],
            "remote_version": "",
            "remote_build": 0,
            "changelog": "",
            "error": f"Ошибка сети при проверке обновлений: {exc}",
        }
    except Exception as exc:
        return {
            "ok": False,
            "update_available": False,
            "local_version": local["version"],
            "local_build": local["build"],
            "remote_version": "",
            "remote_build": 0,
            "changelog": "",
            "error": f"Не удалось разобрать ответ сервера обновлений: {exc}",
        }

    remote_version = str(data.get("version") or "").strip()
    remote_build = _safe_int(data.get("build"), 0)
    changelog = str(data.get("changelog") or "").strip()

    update_available = (remote_build > local["build"]) or (
        _parse_version_tuple(remote_version) > _parse_version_tuple(local["version"])
    )

    return {
        "ok": True,
        "update_available": bool(update_available),
        "local_version": local["version"],
        "local_build": local["build"],
        "remote_version": remote_version,
        "remote_build": remote_build,
        "changelog": changelog,
        "error": "",
    }


def apply_update(
    root: Path,
    *,
    on_progress: Callable[[str], None] | None = None,
    install_reqs: bool = True,
    timeout: float = 30.0,
) -> dict[str, Any]:
    """Скачивает архив обновления и безопасно обновляет файлы ядра без перезаписи данных пользователя."""
    def _emit(msg: str) -> None:
        if callable(on_progress):
            try:
                on_progress(msg)
            except Exception:
                pass

    def _err(msg: str) -> dict[str, Any]:
        return {
            "ok": False,
            "updated_files": 0,
            "cleaned_files": 0,
            "remote_version": "",
            "remote_build": 0,
            "changelog": "",
            "needs_restart": False,
            "error": msg,
        }

    root_path = Path(root).resolve()
    repo = get_update_repo()
    zip_url = f"https://github.com/{repo}/archive/refs/heads/main.zip"

    req_file = root_path / "requirements.txt"
    old_req_bytes = req_file.read_bytes() if req_file.is_file() else None

    _emit("Скачиваю архив обновления...")

    written_rel_paths: set[str] = set()
    updated_count = 0

    with tempfile.TemporaryDirectory(prefix="starvell_upd_") as tmp_dir:
        zip_path = Path(tmp_dir) / "update.zip"
        resp = None
        try:
            resp = _http_get(
                zip_url,
                timeout=timeout,
                headers={"User-Agent": USER_AGENT},
                stream=True,
            )
            if resp.status_code != 200:
                return _err(f"Не удалось скачать архив обновления (HTTP {resp.status_code}).")

            headers = getattr(resp, "headers", None)
            if isinstance(headers, dict) or hasattr(headers, "get"):
                raw_cl = headers.get("Content-Length") if headers is not None else None
                if isinstance(raw_cl, (int, str)) and str(raw_cl).strip().isdigit():
                    if int(str(raw_cl).strip()) > MAX_ARCHIVE_BYTES:
                        return _err(
                            f"Размер архива обновления превышает допустимый лимит ({MAX_ARCHIVE_BYTES // (1024 * 1024)} МБ)."
                        )

            downloaded = 0
            iter_fn = getattr(resp, "iter_content", None)
            with open(zip_path, "wb") as zout:
                if callable(iter_fn):
                    for chunk in iter_fn(chunk_size=_STREAM_CHUNK_SIZE):
                        if not isinstance(chunk, (bytes, bytearray)) or not chunk:
                            continue
                        downloaded += len(chunk)
                        if downloaded > MAX_ARCHIVE_BYTES:
                            return _err(
                                f"Размер архива обновления превышает допустимый лимит ({MAX_ARCHIVE_BYTES // (1024 * 1024)} МБ)."
                            )
                        zout.write(chunk)
                if downloaded == 0:
                    raw_content = getattr(resp, "content", None)
                    if isinstance(raw_content, (bytes, bytearray)) and raw_content:
                        if len(raw_content) > MAX_ARCHIVE_BYTES:
                            return _err(
                                f"Размер архива обновления превышает допустимый лимит ({MAX_ARCHIVE_BYTES // (1024 * 1024)} МБ)."
                            )
                        zout.write(raw_content)
        except requests.Timeout:
            return _err("Превышено время ожидания при скачивании архива обновления.")
        except requests.RequestException as exc:
            return _err(f"Ошибка сети при скачивании обновления: {exc}")
        finally:
            if resp is not None and callable(getattr(resp, "close", None)):
                try:
                    resp.close()
                except Exception:
                    pass

        stage_dir = Path(tempfile.mkdtemp(prefix=".starvell_upd_stage_", dir=str(root_path)))
        backup_dir = Path(tempfile.mkdtemp(prefix=".starvell_upd_bak_", dir=str(root_path)))
        try:
            with zipfile.ZipFile(zip_path, "r") as zf:
                infos = zf.infolist()
                if not infos:
                    return _err("Архив обновления пуст.")

                # Шаг 1: строгая проверка всех элементов архива на Zip-Slip ДО извлечения
                parsed_entries: list[tuple[zipfile.ZipInfo, list[str]]] = []
                for info in infos:
                    parts = _validate_zip_entry_name(info.filename)
                    parsed_entries.append((info, parts))

                # Определяем общий корневой каталог GitHub (например, car_serv-main/)
                root_prefix = _detect_single_root_prefix([p for _, p in parsed_entries])

                # Шаг 2: собираем список файлов к распаковке и проверяем лимиты
                files_to_write: list[tuple[zipfile.ZipInfo, str, Path, Path]] = []
                for info, parts in parsed_entries:
                    if info.is_dir():
                        continue
                    rel_parts = parts[1:] if (root_prefix and parts and parts[0] == root_prefix) else parts
                    if not rel_parts:
                        continue
                    rel_str = "/".join(rel_parts)
                    if is_protected_path(rel_str):
                        continue
                    dest = (root_path / Path(*rel_parts)).resolve()
                    try:
                        dest.relative_to(root_path)
                    except ValueError as exc:
                        raise ValueError(f"Выход за пределы каталога проекта (Zip-Slip): {info.filename!r}") from exc
                    if info.file_size > MAX_SINGLE_FILE_BYTES:
                        raise ValueError(
                            f"Файл {rel_str} превышает максимальный размер ({MAX_SINGLE_FILE_BYTES // (1024 * 1024)} МБ)."
                        )
                    staged = stage_dir / Path(*rel_parts)
                    files_to_write.append((info, rel_str, dest, staged))

                _emit(f"Распаковываю и обновляю файлы ({len(files_to_write)})...")

                # Шаг 2.1: потоковая распаковка во временный staging-каталог с контролем реального размера
                total_uncompressed = 0
                for info, rel_str, _dest, staged in files_to_write:
                    staged.parent.mkdir(parents=True, exist_ok=True)
                    file_written = 0
                    with zf.open(info, "r") as src_fh, open(staged, "wb") as dst_fh:
                        while True:
                            chunk = src_fh.read(_STREAM_CHUNK_SIZE)
                            if not chunk:
                                break
                            file_written += len(chunk)
                            total_uncompressed += len(chunk)
                            if file_written > MAX_SINGLE_FILE_BYTES:
                                raise ValueError(
                                    f"Файл {rel_str} превышает максимальный размер ({MAX_SINGLE_FILE_BYTES // (1024 * 1024)} МБ)."
                                )
                            if total_uncompressed > MAX_TOTAL_UNCOMPRESSED_BYTES:
                                raise ValueError(
                                    f"Суммарный размер распакованных файлов превышает лимит ({MAX_TOTAL_UNCOMPRESSED_BYTES // (1024 * 1024)} МБ)."
                                )
                            dst_fh.write(chunk)
                        dst_fh.flush()
                        try:
                            os.fsync(dst_fh.fileno())
                        except OSError:
                            pass

            # Шаг 2.2: атомарное применение с резервным копированием и откатом при сбое ввода-вывода
            applied: list[tuple[Path, Path | None]] = []
            try:
                for _info, rel_str, dest, staged in files_to_write:
                    bak_path: Path | None = None
                    if dest.exists() and dest.is_file():
                        bak_path = backup_dir / Path(*rel_str.split("/"))
                        bak_path.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy2(dest, bak_path)
                    _atomic_replace_file(staged, dest, preserve_sh_exec=True)
                    applied.append((dest, bak_path))
                    written_rel_paths.add(rel_str)
                    updated_count += 1
            except Exception:
                for dest, bak_path in reversed(applied):
                    try:
                        if bak_path is not None and bak_path.exists():
                            _atomic_replace_file(bak_path, dest, preserve_sh_exec=True)
                        elif dest.exists():
                            dest.unlink()
                    except Exception as rb_exc:
                        log.warning("Не удалось откатить файл %s: %s", dest, rb_exc)
                raise
        except zipfile.BadZipFile:
            return _err("Скачанный архив обновления повреждён (некорректный ZIP).")
        except ValueError as exc:
            return _err(f"Обновление заблокировано системой безопасности: {exc}")
        except Exception as exc:
            return _err(f"Ошибка при распаковке обновления: {exc}")
        finally:
            shutil.rmtree(stage_dir, ignore_errors=True)
            shutil.rmtree(backup_dir, ignore_errors=True)

    # Шаг 2.5: безопасная очистка устаревших корневых файлов v3.0.x при переходе на cardinal/ + main.py
    cleaned_count = _cleanup_obsolete_root_files(root_path, written_rel_paths, emit=_emit)

    # Шаг 3: обновляем Python-зависимости, если requirements.txt изменился
    new_req_bytes = req_file.read_bytes() if req_file.is_file() else None
    if install_reqs and new_req_bytes is not None and new_req_bytes != old_req_bytes:
        _emit("Файл requirements.txt изменился — обновляю зависимости...")
        try:
            proc = subprocess.run(
                [sys.executable, "-m", "pip", "install", "-r", str(req_file)],
                cwd=str(root_path),
                capture_output=True,
                text=True,
                check=False,
                timeout=180,
            )
            if proc.returncode != 0:
                _emit(f"Предупреждение: pip install завершился с кодом {proc.returncode}.")
        except subprocess.TimeoutExpired:
            _emit("Предупреждение: pip install превысил таймаут (180 с) и был прерван.")
        except Exception as exc:
            _emit(f"Предупреждение: не удалось запустить pip install ({exc}).")

    new_ver = read_local_version(root_path)
    _emit(f"Обновление завершено: v{new_ver['version']} (обновлено файлов: {updated_count}).")
    return {
        "ok": True,
        "updated_files": updated_count,
        "cleaned_files": cleaned_count,
        "remote_version": new_ver["version"],
        "remote_build": new_ver["build"],
        "changelog": new_ver["changelog"],
        "needs_restart": True,
        "error": "",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Автообновление Starvell Cardinal")
    parser.add_argument(
        "action",
        nargs="?",
        choices=("check", "apply"),
        default=None,
        help="действие: check (проверить) или apply (установить обновление)",
    )
    mode = parser.add_mutually_exclusive_group(required=False)
    mode.add_argument("--check", action="store_true", help="проверить наличие обновлений")
    mode.add_argument("--apply", action="store_true", help="скачать и установить обновление")
    parser.add_argument(
        "--no-reqs",
        action="store_true",
        help="не запускать pip install при изменении requirements.txt",
    )
    args = parser.parse_args(argv)
    if args.action == "check" and args.apply:
        parser.error("нельзя одновременно указать 'check' и '--apply'")
    if args.action == "apply" and args.check:
        parser.error("нельзя одновременно указать 'apply' и '--check'")
    if args.action is None and not args.check and not args.apply:
        parser.error("укажите действие: check/apply или --check/--apply")
    is_check = bool(args.check or args.action == "check")
    root = PROJECT_ROOT

    if is_check:
        res = check_for_updates(root)
        if not res["ok"]:
            print(f"[ОШИБКА] {res['error']}", file=sys.stderr)
            return 1
        print(f"Текущая версия: v{res['local_version']} (build {res['local_build']})")
        print(f"Последняя версия: v{res['remote_version']} (build {res['remote_build']})")
        if res["update_available"]:
            print("Статус: доступно обновление!")
            if res["changelog"]:
                print(f"Изменения: {res['changelog']}")
        else:
            print("Статус: у вас уже установлена последняя версия.")
        return 0

    check_res = check_for_updates(root)
    if check_res["ok"] and not check_res["update_available"]:
        print(f"У вас уже установлена последняя версия v{check_res['local_version']} (build {check_res['local_build']}).")
        return 0

    res = apply_update(
        root,
        on_progress=lambda msg: print(f"[Updater] {msg}"),
        install_reqs=not args.no_reqs,
    )
    if not res["ok"]:
        print(f"[ОШИБКА] {res['error']}", file=sys.stderr)
        return 1
    print(f"[OK] Обновление до v{res['remote_version']} успешно установлено (файлов: {res['updated_files']}).")
    if res["changelog"]:
        print(f"Изменения: {res['changelog']}")
    print("Перезапустите Starvell Cardinal для применения изменений.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
