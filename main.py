#!/usr/bin/env python3
"""CLI рантайма Starvell Cardinal v3.1.0.

    python main.py                               # запуск (с мастером настройки при первом запуске)
    python main.py --gui                         # графический лаунчер и просмотр ошибок (Windows/Desktop)
    python main.py --setup                       # интерактивный мастер настройки .env
    python main.py status                        # аккаунт и баланс
    python main.py offers                        # привязанные лоты (локальное зеркало)
    python main.py web-offers                    # синхронизировать и показать живые лоты со Starvell
    python main.py create-offer --category ...   # создать новый лот через веб-сессию
    python main.py delete-offer <offerId>        # удалить лот на Starvell
    python main.py categories [game_slug]        # показать категории Starvell
    python main.py bind <offerId> --title ... --price 149.90 --stock 10
    python main.py unbind <offerId>
    python main.py sync [offerId]
    python main.py check <plugin.py>             # совместимость файла плагина
    python main.py update [check|apply]          # проверка и установка обновлений (--check / --apply)
    python main.py poll [--once] [--interval 10]
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import logging
import os
import signal
import sys
from pathlib import Path

_SCRIPT_ROOT = Path(__file__).resolve().parent
if str(_SCRIPT_ROOT) not in sys.path:
    sys.path.insert(0, str(_SCRIPT_ROOT))

import cardinal  # noqa: E402, F401 — регистрирует legacy-алиасы starvell_*
from cardinal.core.env import load_env as _load_env_file, mask_secret, update_env_file  # noqa: E402
from cardinal.core.paths import (  # noqa: E402
    APP_VERSION,
    ENV_PATH,
    PLUGINS_DIR,
    PROJECT_ROOT,
    RUNTIME_DB_PATH,
)

ROOT = PROJECT_ROOT


def load_env(*, override: bool = False) -> dict[str, str]:
    return _load_env_file(ENV_PATH, override=override)


load_env()

for _stream in (sys.stdin, sys.stdout, sys.stderr):
    if _stream is not None and hasattr(_stream, "reconfigure"):
        try:
            _stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

from cardinal.api.seller_api import SellerAPI, SellerApiError, kopeks_to_rub, rub_str, rub_to_kopeks  # noqa: E402
from cardinal.core.compat import install_stubs  # noqa: E402
from cardinal.core.runtime import StarvellCardinal  # noqa: E402


def _default_poll_interval() -> float:
    raw = os.environ.get("STARVELL_POLL_INTERVAL", "").strip()
    if not raw:
        return 10.0
    try:
        return max(1.0, float(raw.replace(",", ".")))
    except ValueError:
        return 10.0


def _is_interactive() -> bool:
    try:
        return bool(sys.stdin and sys.stdin.isatty())
    except Exception:
        return False


def _print_api_key_setup_guide() -> None:
    print(
        "Ошибка: не задан STARVELL_API_KEY (файл .env отсутствует или ключ пуст).\n"
        "Первоначальная настройка:\n"
        "  • Интерактивно: запустите python main.py --setup\n"
        "  • Вручную: скопируйте .env.example -> .env и укажите STARVELL_API_KEY=<ваш ключ продавца Starvell>\n"
        "  • (Опционально) Укажите TG_BOT_TOKEN и TG_ADMIN_ID для управления через Telegram\n"
        "  • Повторите запуск: python main.py poll",
        file=sys.stderr,
    )


def _clean_console_input(prompt: str) -> str:
    raw = input(prompt)
    # Убираем управляющие символы (например ^V / \x16 при вставке в cmd.exe)
    cleaned = "".join(ch for ch in raw if ord(ch) >= 32 or ch == "\t")
    return cleaned.strip()


def _run_gui_setup_wizard(target_env: Path, existing: dict[str, str]) -> bool | None:
    """Открывает нативное окно настройки на Windows (Ctrl+V работает как в обычных программах).
    Возвращает True (сохранено), False (отменено пользователем) или None (GUI недоступен -> консольный режим).
    """
    if (
        sys.platform != "win32"
        or os.environ.get("STARVELL_NO_GUI", "").strip() == "1"
        or os.environ.get("STARVELL_LAUNCHER", "").strip() == "1"
    ):
        return None
    try:
        import tkinter as tk
        from tkinter import messagebox
    except Exception:
        return None

    result: dict[str, bool] = {"saved": False}

    try:
        root = tk.Tk()
    except Exception:
        return None

    root.title(f"Starvell Cardinal v{APP_VERSION} — Настройка")
    root.geometry("580x560")
    root.resizable(False, False)

    cur_api = (existing.get("STARVELL_API_KEY") or os.environ.get("STARVELL_API_KEY") or "").strip()
    cur_tg = (existing.get("TG_BOT_TOKEN") or os.environ.get("TG_BOT_TOKEN") or "").strip()
    cur_admin = (existing.get("TG_ADMIN_ID") or os.environ.get("TG_ADMIN_ID") or "").strip()
    cur_sess = (existing.get("STARVELL_SESSION") or os.environ.get("STARVELL_SESSION") or "").strip()
    cur_sid = (existing.get("STARVELL_SID") or os.environ.get("STARVELL_SID") or "").strip()
    cur_poll = (existing.get("STARVELL_POLL_INTERVAL") or os.environ.get("STARVELL_POLL_INTERVAL") or "10").strip()

    frame = tk.Frame(root, padx=18, pady=14)
    frame.pack(fill="both", expand=True)

    tk.Label(
        frame,
        text=f"Starvell Cardinal v{APP_VERSION} — Первичная настройка",
        font=("Segoe UI", 13, "bold"),
        anchor="w",
    ).pack(fill="x", pady=(0, 4))
    tk.Label(
        frame,
        text="Вставляйте данные обычным Ctrl+V или правой кнопкой мыши -> Вставить.",
        font=("Segoe UI", 9),
        fg="#555555",
        anchor="w",
    ).pack(fill="x", pady=(0, 12))

    vars_map: dict[str, tk.StringVar] = {}
    fields = [
        ("STARVELL_API_KEY", "1. API-ключ Starvell (обязательно, начинается с stv_...)", cur_api),
        ("TG_BOT_TOKEN", "2. Токен Telegram-бота (от @BotFather)", cur_tg),
        ("TG_ADMIN_ID", "3. Ваш Telegram ID (узнать у @userinfobot, только цифры)", cur_admin),
        ("STARVELL_SESSION", "4. Кука session со starvell.com (для лотов и автоподнятия)", cur_sess),
        ("STARVELL_SID", "5. Кука sid со starvell.com (для лотов и автоподнятия)", cur_sid),
        ("STARVELL_POLL_INTERVAL", "6. Интервал проверки заказов в секундах (обычно 10)", cur_poll or "10"),
    ]

    def _add_context_menu(entry: tk.Entry) -> None:
        menu = tk.Menu(entry, tearoff=0)
        menu.add_command(label="Вставить", command=lambda: entry.event_generate("<<Paste>>"))
        menu.add_command(label="Копировать", command=lambda: entry.event_generate("<<Copy>>"))
        menu.add_command(label="Вырезать", command=lambda: entry.event_generate("<<Cut>>"))
        menu.add_command(label="Выделить всё", command=lambda: (entry.select_range(0, "end"), entry.icursor("end")))

        def _show(event):
            entry.focus_set()
            menu.tk_popup(event.x_root, event.y_root)

        entry.bind("<Button-3>", _show)

    for key, label_text, initial in fields:
        tk.Label(frame, text=label_text, font=("Segoe UI", 9, "bold"), anchor="w").pack(fill="x", pady=(4, 2))
        var = tk.StringVar(value=initial)
        vars_map[key] = var
        ent = tk.Entry(frame, textvariable=var, font=("Consolas", 10))
        ent.pack(fill="x", ipady=4, pady=(0, 4))
        try:
            from cardinal.launcher.gui import _install_universal_hotkeys
            _install_universal_hotkeys(ent, readonly=False)
        except Exception:
            pass
        _add_context_menu(ent)

    def _on_save() -> None:
        api_key = vars_map["STARVELL_API_KEY"].get().strip()
        tg_token = vars_map["TG_BOT_TOKEN"].get().strip()
        tg_admin = vars_map["TG_ADMIN_ID"].get().strip()
        sess = vars_map["STARVELL_SESSION"].get().strip()
        sid = vars_map["STARVELL_SID"].get().strip()
        poll_raw = vars_map["STARVELL_POLL_INTERVAL"].get().strip() or "10"

        if not api_key:
            messagebox.showerror("Ошибка", "Укажите API-ключ Starvell (STARVELL_API_KEY).")
            return
        if not api_key.startswith("stv_"):
            if not messagebox.askyesno(
                "Проверка ключа",
                "Ключ Starvell обычно начинается с 'stv_'. Всё равно сохранить этот ключ?",
            ):
                return
        if tg_token and (not tg_admin.isdigit() or int(tg_admin) <= 0):
            messagebox.showerror("Ошибка", "Если указан токен бота, укажите корректный числовой Telegram ID.")
            return
        if not poll_raw.isdigit() or int(poll_raw) < 5:
            messagebox.showerror("Ошибка", "Интервал проверки должен быть целым числом не меньше 5.")
            return

        updates = {
            "STARVELL_API_KEY": api_key,
            "STARVELL_SESSION": sess,
            "STARVELL_SID": sid,
            "TG_BOT_TOKEN": tg_token,
            "TG_ADMIN_ID": tg_admin if tg_token else "",
            "STARVELL_POLL_INTERVAL": str(int(poll_raw)),
        }
        try:
            update_env_file(target_env, updates)
            _load_env_file(target_env, override=True)
        except Exception as exc:
            messagebox.showerror("Ошибка сохранения .env", str(exc))
            return

        result["saved"] = True
        root.destroy()

    def _on_cancel() -> None:
        result["saved"] = False
        root.destroy()

    btn_row = tk.Frame(frame)
    btn_row.pack(fill="x", pady=(14, 0))
    tk.Button(
        btn_row,
        text="Сохранить и запустить",
        command=_on_save,
        font=("Segoe UI", 10, "bold"),
        bg="#16a34a",
        fg="white",
        padx=14,
        pady=6,
    ).pack(side="left")
    tk.Button(
        btn_row,
        text="Отмена",
        command=_on_cancel,
        font=("Segoe UI", 10),
        padx=14,
        pady=6,
    ).pack(side="right")

    root.protocol("WM_DELETE_WINDOW", _on_cancel)
    root.lift()
    root.attributes("-topmost", True)
    root.after(200, lambda: root.attributes("-topmost", False))
    root.mainloop()

    if result["saved"]:
        print(f"Готово! Настройки сохранены в {target_env}.")
        print("Запускаю Starvell Cardinal...\n")
        return True
    print("Настройка отменена.", file=sys.stderr)
    return False


def run_setup_wizard(env_path: Path | None = None) -> bool:
    """Интерактивный мастер первоначальной настройки .env для Starvell Cardinal."""
    target_env = env_path or ENV_PATH
    existing: dict[str, str] = {}
    if target_env.exists():
        existing = _load_env_file(target_env, override=False)

    gui_res = _run_gui_setup_wizard(target_env, existing)
    if gui_res is not None:
        return gui_res

    print("\n" + "=" * 60)
    print(f"  Starvell Cardinal v{APP_VERSION} — Мастер первоначальной настройки")
    print("=" * 60)
    print("Файл конфигурации:", target_env)
    print("Нажмите Ctrl+C в любой момент, чтобы отменить настройку.\n")

    try:
        # 1. STARVELL_API_KEY (обязательно)
        cur_api = (existing.get("STARVELL_API_KEY") or os.environ.get("STARVELL_API_KEY") or "").strip()
        print("1. API-ключ продавца Starvell (STARVELL_API_KEY) [обязательно]")
        print("   Где взять: личный кабинет Starvell -> раздел API (формат stv_...).")
        while True:
            prompt = (
                f"   STARVELL_API_KEY [Enter = оставить {mask_secret(cur_api)}]: "
                if cur_api
                else "   STARVELL_API_KEY: "
            )
            raw_api = _clean_console_input(prompt).strip()
            api_key = raw_api or cur_api
            if not api_key:
                print("   ! STARVELL_API_KEY обязателен для работы. Введите ключ.")
                continue
            if not api_key.startswith("stv_"):
                confirm = _clean_console_input(
                    "   ! Внимание: ключ Starvell обычно начинается с 'stv_'. Всё равно использовать? [y/N]: "
                ).strip().lower()
                if confirm not in ("y", "yes", "д", "да"):
                    continue
            break

        # 2. TG_BOT_TOKEN (опционально, рекомендуется)
        cur_tg_token = (existing.get("TG_BOT_TOKEN") or os.environ.get("TG_BOT_TOKEN") or "").strip()
        print("\n2. Токен Telegram-бота (TG_BOT_TOKEN) [опционально, рекомендуется]")
        print("   Создайте бота у @BotFather и вставьте токен для панели управления в Telegram.")
        if cur_tg_token:
            print("   Enter — оставить текущий, '-' — очистить.")
            raw_token = _clean_console_input(f"   TG_BOT_TOKEN [{mask_secret(cur_tg_token)}]: ").strip()
            tg_token = "" if raw_token == "-" else (raw_token or cur_tg_token)
        else:
            tg_token = _clean_console_input("   TG_BOT_TOKEN (Enter — пропустить): ").strip()

        # 3. TG_ADMIN_ID (если задан токен)
        cur_admin = (existing.get("TG_ADMIN_ID") or os.environ.get("TG_ADMIN_ID") or "").strip()
        tg_admin_id = cur_admin
        if tg_token:
            print("\n3. Telegram ID администратора (TG_ADMIN_ID) [обязательно при включённом боте]")
            print("   Узнать свой числовой ID можно у @userinfobot.")
            while True:
                prompt = (
                    f"   TG_ADMIN_ID [Enter = оставить {cur_admin}]: "
                    if cur_admin and cur_admin.isdigit()
                    else "   TG_ADMIN_ID: "
                )
                raw_admin = _clean_console_input(prompt).strip()
                candidate = raw_admin or (cur_admin if cur_admin.isdigit() else "")
                if candidate.isdigit() and int(candidate) > 0:
                    tg_admin_id = candidate
                    break
                print("   ! Введите корректный положительный числовой Telegram User ID (только цифры).")
        else:
            tg_admin_id = ""

        # 4. STARVELL_SESSION и STARVELL_SID (опционально)
        cur_session = (existing.get("STARVELL_SESSION") or os.environ.get("STARVELL_SESSION") or "").strip()
        cur_sid = (existing.get("STARVELL_SID") or os.environ.get("STARVELL_SID") or "").strip()
        print("\n4. Веб-куки Starvell (STARVELL_SESSION и STARVELL_SID) [опционально]")
        print("   Открывают управление лотами на сайте, автоподнятие и синхронизацию комиссий.")
        print("   Можно пропустить сейчас и задать позже прямо в Telegram-панели.")
        if cur_session:
            raw_session = _clean_console_input(
                f"   STARVELL_SESSION [Enter = оставить {mask_secret(cur_session)}, '-' = очистить]: "
            ).strip()
            starvell_session = "" if raw_session == "-" else (raw_session or cur_session)
        else:
            starvell_session = _clean_console_input("   STARVELL_SESSION (Enter — пропустить): ").strip()

        if cur_sid:
            raw_sid = _clean_console_input(
                f"   STARVELL_SID [Enter = оставить {mask_secret(cur_sid)}, '-' = очистить]: "
            ).strip()
            starvell_sid = "" if raw_sid == "-" else (raw_sid or cur_sid)
        else:
            starvell_sid = _clean_console_input("   STARVELL_SID (Enter — пропустить): ").strip()

        # 5. STARVELL_POLL_INTERVAL (по умолчанию 10, целое >= 5)
        cur_poll_raw = (existing.get("STARVELL_POLL_INTERVAL") or os.environ.get("STARVELL_POLL_INTERVAL") or "10").strip()
        try:
            default_poll = max(5, int(float(cur_poll_raw)))
        except ValueError:
            default_poll = 10
        print("\n5. Интервал опроса заказов и чатов (STARVELL_POLL_INTERVAL) [в секундах]")
        while True:
            raw_poll = _clean_console_input(f"   STARVELL_POLL_INTERVAL [{default_poll}]: ").strip()
            if not raw_poll:
                poll_interval = str(default_poll)
                break
            if raw_poll.isdigit() and int(raw_poll) >= 5:
                poll_interval = str(int(raw_poll))
                break
            print("   ! Введите целое положительное число не меньше 5 (рекомендуется 10).")

    except (KeyboardInterrupt, EOFError, UnicodeDecodeError):
        print("\nНастройка отменена.", file=sys.stderr)
        return False

    updates = {
        "STARVELL_API_KEY": api_key,
        "STARVELL_SESSION": starvell_session,
        "STARVELL_SID": starvell_sid,
        "TG_BOT_TOKEN": tg_token,
        "TG_ADMIN_ID": tg_admin_id,
        "STARVELL_POLL_INTERVAL": poll_interval,
    }
    update_env_file(target_env, updates)
    _load_env_file(target_env, override=True)
    print(f"\nГотово! Настройки сохранены в {target_env}.")
    print("Запускаю Starvell Cardinal...\n")
    return True


def build(plugins_dir: str | Path = PLUGINS_DIR) -> StarvellCardinal:
    p = Path(plugins_dir)
    resolved_plugins = p if p.is_absolute() else (PROJECT_ROOT / p)
    return StarvellCardinal(
        api_key=os.environ.get("STARVELL_API_KEY"),
        db_path=RUNTIME_DB_PATH,
        plugins_dir=resolved_plugins,
    )


def cmd_status(_: argparse.Namespace) -> int:
    if not (os.environ.get("STARVELL_API_KEY") or "").strip():
        _print_api_key_setup_guide()
        return 1
    try:
        api = SellerAPI()
        me = api.me()
        balance = api.balance()
        rate = api.exchange_rate("usdt-rub-payout")
        orders = api.orders_list(limit=5)
    except (SellerApiError, RuntimeError, Exception) as exc:
        print(f"ошибка получения статуса Starvell: {exc}", file=sys.stderr)
        return 1
    finally:
        if "api" in locals() and hasattr(api, "close"):
            try:
                api.close()
            except Exception:
                pass
    print(f"аккаунт: {me['username']} ({me['publicId']})")
    print(
        f"баланс: {kopeks_to_rub(balance['rubBalance'])} ₽"
        f" | в холде: {kopeks_to_rub(balance['heldRubBalance'])} ₽"
        f" | к выводу: {kopeks_to_rub(balance['withdrawableRubBalance'])} ₽"
    )
    rate_val = None
    if isinstance(rate, dict):
        for rk in ("course", "rate", "value", "price", "buyRate", "sellRate", "usdtRub"):
            if rate.get(rk) is not None:
                rate_val = rate[rk]
                break
    print(f"USDT/RUB для вывода: {rate_val}")
    print(f"последних заказов: {len(orders.get('data') or [])}, есть ещё: {orders.get('hasMore')}")
    return 0


def cmd_offers(_: argparse.Namespace) -> int:
    cardinal_app = build()
    try:
        rows = cardinal_app.store.offers()
        if not rows:
            print("привязок нет. Создайте лот на сайте и выполните: python main.py bind <offerId>")
            return 0
        for row in rows:
            print(
                f"{row['offer_id']}  {kopeks_to_rub(row['price_kopeks']):>10} ₽  "
                f"наличие={row['availability']}  активен={row['is_active']}  {row['title']}"
            )
        return 0
    finally:
        cardinal_app.stop()


def cmd_bind(args: argparse.Namespace) -> int:
    extra_data: dict = {}
    if args.extra:
        try:
            extra_data = json.loads(args.extra)
            if not isinstance(extra_data, dict):
                print("ошибка: --extra должен быть JSON-объектом (например '{\"k\": 1}')", file=sys.stderr)
                return 1
        except json.JSONDecodeError as exc:
            print(f"ошибка разбора --extra JSON: {exc}", file=sys.stderr)
            return 1

    cardinal_app = build()
    try:
        price_k = rub_to_kopeks(args.price) if args.price is not None else 0
        if not args.no_push:
            payload = {}
            if args.price is not None:
                payload["price"] = rub_str(args.price)
            if args.stock is not None:
                payload["availability"] = args.stock
            if args.inactive:
                payload["isActive"] = False
            if payload:
                cardinal_app.api.offer_partial_update(args.offer_id, **payload)
                print(f"на сайте обновлено: {payload}")
        cardinal_app.store.bind_offer(
            args.offer_id,
            title=args.title or "",
            node=args.node or "",
            price_kopeks=price_k,
            availability=args.stock,
            is_active=not args.inactive,
            extra=extra_data,
        )
        print(f"привязано: {args.offer_id}")
        return 0
    finally:
        cardinal_app.stop()


def cmd_unbind(args: argparse.Namespace) -> int:
    cardinal_app = build()
    try:
        cardinal_app.store.unbind_offer(args.offer_id)
        print(f"отвязано: {args.offer_id}")
        return 0
    finally:
        cardinal_app.stop()


def cmd_sync(args: argparse.Namespace) -> int:
    cardinal_app = build()
    try:
        ids = [args.offer_id] if args.offer_id else [row["offer_id"] for row in cardinal_app.store.offers()]
        if not ids:
            print("нечего синхронизировать")
            return 0
        for offer_id in ids:
            try:
                cardinal_app.sync_offer(offer_id)
                print(f"ok: {offer_id}")
            except Exception as exc:
                print(f"ошибка {offer_id}: {exc}")
        return 0
    finally:
        cardinal_app.stop()


def cmd_check(args: argparse.Namespace) -> int:
    install_stubs()
    path = Path(args.plugin).resolve()
    if not path.is_file():
        print(f"ошибка: файл плагина не найден: {path}", file=sys.stderr)
        return 1
    mod_name = f"check_{path.stem}"
    spec = importlib.util.spec_from_file_location(mod_name, path)
    if spec is None or spec.loader is None:
        print(f"ошибка: не удалось загрузить спецификацию файла: {path}", file=sys.stderr)
        return 1
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        sys.modules.pop(mod_name, None)
        print(f"импорт не прошёл: {type(exc).__name__}: {exc}")
        return 1
    for attr in ("NAME", "VERSION", "UUID", "DESCRIPTION"):
        if hasattr(module, attr):
            print(f"{attr}: {getattr(module, attr)}")
    hooks = [name for name in dir(module) if name.startswith("BIND_TO_")]
    for hook in hooks:
        value = getattr(module, hook)
        funcs = [f for f in (value or []) if callable(f)] if isinstance(value, list) else []
        print(f"{hook}: {[getattr(f, '__name__', f) for f in funcs] or value}")
    if hasattr(module, "COMMANDS"):
        print(f"COMMANDS: {module.COMMANDS}")
    print("импорт ок")
    return 0


def cmd_update(args: argparse.Namespace) -> int:
    from cardinal.core.updater import main as updater_main

    action = getattr(args, "action", None)
    if action == "check" and args.apply:
        print("ошибка: нельзя одновременно указать 'check' и '--apply'", file=sys.stderr)
        return 2
    if action == "apply" and args.check:
        print("ошибка: нельзя одновременно указать 'apply' и '--check'", file=sys.stderr)
        return 2

    upd_argv: list[str] = []
    if args.apply or action == "apply":
        upd_argv.append("--apply")
    else:
        upd_argv.append("--check")
    if args.no_reqs:
        upd_argv.append("--no-reqs")
    return updater_main(upd_argv)


def cmd_poll(args: argparse.Namespace) -> int:
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    env_file = ENV_PATH
    api_missing = not (os.environ.get("STARVELL_API_KEY") or "").strip()
    env_missing = not env_file.exists()

    if getattr(args, "setup", False):
        if not run_setup_wizard(env_file):
            return 1
    elif (env_missing or api_missing) and _is_interactive():
        if not run_setup_wizard(env_file):
            return 1

    if not (os.environ.get("STARVELL_API_KEY") or "").strip():
        _print_api_key_setup_guide()
        return 1

    raw_interval = args.interval if args.interval is not None else _default_poll_interval()
    interval = max(1.0, float(raw_interval))
    try:
        cardinal_app = build(args.plugins)
    except (ValueError, RuntimeError, SellerApiError) as exc:
        print(f"ошибка запуска Starvell Cardinal: {exc}", file=sys.stderr)
        return 1

    received_signal: list[int] = []

    def _handle_signal(signum, _frame) -> None:
        if not received_signal:
            received_signal.append(signum)
        cardinal_app._stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, _handle_signal)
        except (ValueError, OSError):
            pass

    print(f"аккаунт: {cardinal_app.username} ({cardinal_app.public_id})")
    try:
        cardinal_app.start(interval=interval, once=args.once)
    except KeyboardInterrupt:
        cardinal_app.stop()
    if received_signal:
        logging.getLogger("starvell.run").info("получен сигнал %s — работа завершена.", received_signal[0])
    return 0


def cmd_web_offers(_: argparse.Namespace) -> int:
    cardinal_app = build()
    try:
        offers = cardinal_app.account.sync_from_web()
        if not offers:
            print("лотов на Starvell не найдено")
            return 0
        for o in offers:
            st = "ACTIVE" if o["isActive"] else "INACTIVE"
            title = o["briefDescription"] or o["description"][:60].replace(chr(10), " ")
            print(
                f"{o['publicId']} [{st:8}] cat={o['categoryId']} {o['price']:>8.2f} ₽ "
                f"stock={o['availability']} | {title}"
            )
        return 0
    finally:
        cardinal_app.stop()


def cmd_create_offer(args: argparse.Namespace) -> int:
    cardinal_app = build()
    try:
        if not cardinal_app.web:
            print("ошибка: STARVELL_SESSION / STARVELL_SID не заданы в .env")
            return 1
        res = cardinal_app.web.create_offer(
            category_id=args.category,
            sub_category_id=args.subcategory,
            price=args.price,
            brief_description=args.title,
            description=args.desc or args.title,
            availability=args.stock,
            is_active=not args.inactive,
        )
        pub_id = res.get("publicId")
        if pub_id:
            cardinal_app.store.bind_offer(
                pub_id,
                title=args.title,
                node=str(args.category),
                price_kopeks=rub_to_kopeks(args.price),
                availability=args.stock,
                is_active=not args.inactive,
            )
        print(json.dumps(res, ensure_ascii=False))
        return 0
    finally:
        cardinal_app.stop()


def cmd_delete_offer(args: argparse.Namespace) -> int:
    cardinal_app = build()
    try:
        cardinal_app.account.delete_lot(args.offer_id)
        print(f"удалено: {args.offer_id}")
        return 0
    finally:
        cardinal_app.stop()


def cmd_categories(args: argparse.Namespace) -> int:
    cardinal_app = build()
    try:
        if not cardinal_app.web:
            print("ошибка: STARVELL_SESSION / STARVELL_SID не заданы в .env")
            return 1
        slugs = [args.game] if args.game else ["telegram", "chatgpt", "discord", "tiktok", "spotify", "youtube"]
        for sl in slugs:
            cats = cardinal_app.web.list_game_categories(sl)
            print(f"{sl}:", [(c["id"], c["name"]) for c in cats])
        return 0
    finally:
        cardinal_app.stop()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=f"Starvell Cardinal v{APP_VERSION} — seller API runtime")
    parser.add_argument("--gui", action="store_true", help="запустить графический лаунчер и окно ошибок")
    parser.add_argument("--setup", action="store_true", help="запустить интерактивный мастер настройки .env")
    sub = parser.add_subparsers(dest="cmd", required=False)

    sub.add_parser("status", help="аккаунт и баланс").set_defaults(func=cmd_status)
    sub.add_parser("offers", help="привязанные лоты").set_defaults(func=cmd_offers)

    bind = sub.add_parser("bind", help="привязать лот по offerId")
    bind.add_argument("offer_id")
    bind.add_argument("--title", default="")
    bind.add_argument("--node", default="")
    bind.add_argument("--price", type=float)
    bind.add_argument("--stock", type=int)
    bind.add_argument("--inactive", action="store_true")
    bind.add_argument("--no-push", action="store_true", help="только локально, без запроса к API")
    bind.add_argument("--extra", default="")
    bind.set_defaults(func=cmd_bind)

    unbind = sub.add_parser("unbind", help="убрать привязку")
    unbind.add_argument("offer_id")
    unbind.set_defaults(func=cmd_unbind)

    sync = sub.add_parser("sync", help="протолкнуть цену/наличие из зеркала в API")
    sync.add_argument("offer_id", nargs="?")
    sync.set_defaults(func=cmd_sync)

    check = sub.add_parser("check", help="проверить совместимость плагина")
    check.add_argument("plugin")
    check.set_defaults(func=cmd_check)

    upd = sub.add_parser("update", help="проверить или установить обновление Starvell Cardinal")
    upd.add_argument(
        "action",
        nargs="?",
        choices=("check", "apply"),
        default=None,
        help="действие: check (проверить, по умолчанию) или apply (установить обновление)",
    )
    upd_mode = upd.add_mutually_exclusive_group(required=False)
    upd_mode.add_argument("--check", action="store_true", help="проверить наличие обновлений (по умолчанию)")
    upd_mode.add_argument("--apply", action="store_true", help="скачать и установить обновление")
    upd.add_argument("--no-reqs", action="store_true", help="не запускать pip install при изменении requirements.txt")
    upd.set_defaults(func=cmd_update)

    poll = sub.add_parser("poll", help="опрос заказов и сообщений")
    poll.add_argument("--once", action="store_true")
    poll.add_argument("--interval", type=float, default=None)
    poll.add_argument("--plugins", default=str(PLUGINS_DIR))
    poll.add_argument("-v", "--verbose", action="store_true")
    poll.add_argument("--setup", action="store_true", help="запустить интерактивный мастер настройки .env")
    poll.set_defaults(func=cmd_poll)

    sub.add_parser("web-offers", help="синхронизировать и показать живые лоты со Starvell").set_defaults(
        func=cmd_web_offers
    )

    co = sub.add_parser("create-offer", help="создать новый лот на Starvell через веб-сессию")
    co.add_argument("--category", type=int, required=True)
    co.add_argument("--subcategory", type=int, default=None)
    co.add_argument("--price", type=float, required=True)
    co.add_argument("--stock", type=int, default=10)
    co.add_argument("--title", required=True)
    co.add_argument("--desc", default="")
    co.add_argument("--inactive", action="store_true")
    co.set_defaults(func=cmd_create_offer)

    do = sub.add_parser("delete-offer", help="удалить лот на Starvell")
    do.add_argument("offer_id")
    do.set_defaults(func=cmd_delete_offer)

    ct = sub.add_parser("categories", help="показать категории Starvell")
    ct.add_argument("game", nargs="?", default="")
    ct.set_defaults(func=cmd_categories)

    args = parser.parse_args(argv)
    if getattr(args, "gui", False):
        from cardinal.launcher.gui import main as gui_main

        gui_argv = ["--tab", "settings"] if getattr(args, "setup", False) else []
        return gui_main(gui_argv)
    if args.cmd is None:
        args.once = False
        args.interval = None
        args.plugins = PLUGINS_DIR
        args.verbose = False
        args.func = cmd_poll
    return args.func(args)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except KeyboardInterrupt:
        print("\nStarvell Cardinal остановлен пользователем.")
        raise SystemExit(0)
    except Exception as _exc:
        import traceback

        print(f"\n[ОШИБКА] Непредвиденный сбой Starvell Cardinal: {_exc}", file=sys.stderr)
        traceback.print_exc()
        raise SystemExit(1)
