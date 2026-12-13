#!/usr/bin/env python3
"""Нативный графический лаунчер и диагностический центр Starvell Cardinal v3.1.0.

Возможности:
- Работает на стандартной библиотеке Python (tkinter + ttk), без лишних зависимостей.
- Корректная работа горячих клавиш Ctrl+V / Ctrl+C / Ctrl+X / Ctrl+A на Windows
  при ЛЮБОЙ раскладке клавиатуры (русской и английской) + контекстное меню ПКМ.
- Умная очистка вставленных ключей и автоматический парсинг кук (Cookie: / Netscape).
- Вкладка «Запуск и ошибки»: живой цветной лог, автоперезапуск по коду 42,
  кнопка «Скопировать ошибки» со строгим скрытием всех секретов и сохранением отчёта.
- Вкладка «Настройки»: заполнение .env, проверка подключения в фоне без зависания UI.
"""
from __future__ import annotations

import argparse
import atexit
import os
import queue
import subprocess
import sys
import threading
import time
from typing import Any

from cardinal.core.env import (
    load_env,
    parse_netscape_cookies,
    update_env_file,
)
from cardinal.core.paths import (
    ENV_PATH,
    MAIN_ENTRY,
    PROJECT_ROOT as ROOT,
    STORAGE_DIR,
)
from cardinal.launcher.diagnostics import (
    APP_TITLE,
    APP_VERSION,
    MAX_LOG_LINES,
    RESTART_EXIT_CODE,
    _CTRL_MULTILINE_RE,
    _CTRL_SINGLE_LINE_RE,
    _INVISIBLE_CHARS_RE,
    build_diagnostic_report,
    classify_log_line,
    looks_like_cookie_bundle,
    redact_secrets,
    run_connection_checks,
    sanitize_all_fields,
    sanitize_field_value,
)

try:
    from cardinal.core import updater as starvell_updater
except Exception:
    starvell_updater = None  # type: ignore[assignment]

__all__ = [
    "APP_TITLE",
    "APP_VERSION",
    "MAX_LOG_LINES",
    "RESTART_EXIT_CODE",
    "ROOT",
    "StarvellLauncherApp",
    "build_diagnostic_report",
    "classify_log_line",
    "looks_like_cookie_bundle",
    "main",
    "redact_secrets",
    "run_connection_checks",
    "sanitize_all_fields",
    "sanitize_field_value",
]


def _install_universal_hotkeys(widget: Any, *, readonly: bool = False, on_paste_cb: Any = None) -> None:
    """Привязывает Ctrl+V / Ctrl+C / Ctrl+X / Ctrl+A по аппаратному keycode (Windows RU+EN)
    и по keysym (Linux/macOS RU+EN), исключая двойную вставку через return 'break'.
    """
    is_entry = widget.winfo_class() in ("Entry", "TEntry")

    def _do_copy() -> str:
        try:
            if is_entry:
                if widget.selection_present():
                    sel = widget.selection_get()
                    widget.clipboard_clear()
                    widget.clipboard_append(sel)
            else:
                if widget.tag_ranges("sel"):
                    sel = widget.get("sel.first", "sel.last")
                    widget.clipboard_clear()
                    widget.clipboard_append(sel)
        except Exception:
            pass
        return "break"

    def _do_select_all() -> str:
        try:
            if is_entry:
                widget.select_range(0, "end")
                widget.icursor("end")
            else:
                widget.tag_add("sel", "1.0", "end-1c")
                widget.mark_set("insert", "1.0")
        except Exception:
            pass
        return "break"

    def _do_paste() -> str:
        if readonly:
            return "break"
        try:
            clip = widget.clipboard_get()
        except Exception:
            return "break"
        if not isinstance(clip, str):
            return "break"

        if callable(on_paste_cb):
            handled = on_paste_cb(clip)
            if handled:
                return "break"

        clean_clip = _INVISIBLE_CHARS_RE.sub("", clip)
        if is_entry:
            clean_clip = _CTRL_SINGLE_LINE_RE.sub("", clean_clip)
            try:
                if widget.selection_present():
                    widget.delete("sel.first", "sel.last")
            except Exception:
                pass
            widget.insert("insert", clean_clip)
        else:
            try:
                if widget.tag_ranges("sel"):
                    widget.delete("sel.first", "sel.last")
            except Exception:
                pass
            widget.insert("insert", clean_clip)
        return "break"

    def _do_cut() -> str:
        if readonly:
            return "break"
        _do_copy()
        try:
            if is_entry:
                if widget.selection_present():
                    widget.delete("sel.first", "sel.last")
            else:
                if widget.tag_ranges("sel"):
                    widget.delete("sel.first", "sel.last")
        except Exception:
            pass
        return "break"

    def _on_ctrl_key(event: Any) -> str | None:
        if (getattr(event, "state", 0) & 0x20000) != 0:
            return None

        kc = getattr(event, "keycode", None)
        ks = (getattr(event, "keysym", "") or "").lower()

        if sys.platform == "win32":
            if kc == 86:  # V / М
                return _do_paste()
            if kc == 67:  # C / С
                return _do_copy()
            if kc == 88:  # X / Ч
                return _do_cut()
            if kc == 65:  # A / Ф
                return _do_select_all()

        if ks in ("v", "cyrillic_em"):
            return _do_paste()
        if ks in ("c", "cyrillic_es"):
            return _do_copy()
        if ks in ("x", "cyrillic_che"):
            return _do_cut()
        if ks in ("a", "cyrillic_ef"):
            return _do_select_all()
        return None

    widget.bind("<Control-KeyPress>", _on_ctrl_key)
    widget.bind("<<Paste>>", lambda _e: _do_paste())
    widget.bind("<<Copy>>", lambda _e: _do_copy())
    widget.bind("<<Cut>>", lambda _e: _do_cut())

    if readonly:
        allowed_nav = {
            "Up", "Down", "Left", "Right", "Home", "End", "Prior", "Next",
            "Shift_L", "Shift_R", "Control_L", "Control_R", "Alt_L", "Alt_R",
        }

        def _block_edit(event: Any) -> str | None:
            if (getattr(event, "state", 0) & 0x4) != 0:
                return _on_ctrl_key(event) or "break"
            if getattr(event, "keysym", "") in allowed_nav:
                return None
            return "break"

        widget.bind("<KeyPress>", _block_edit)
        widget.bind("<Button-2>", lambda _e: "break")

    widget._sv_copy = _do_copy
    widget._sv_paste = _do_paste
    widget._sv_cut = _do_cut
    widget._sv_select_all = _do_select_all


def _attach_context_menu(
    tk_mod: Any,
    widget: Any,
    *,
    readonly: bool = False,
    extra_items: list[tuple[str, Any]] | None = None,
) -> None:
    """Привязывает русское контекстное меню ПКМ к полю ввода или окну лога."""
    menu = tk_mod.Menu(widget, tearoff=0)
    if not readonly:
        menu.add_command(label="Вставить", command=lambda: widget._sv_paste())
    menu.add_command(label="Копировать", command=lambda: widget._sv_copy())
    if not readonly:
        menu.add_command(label="Вырезать", command=lambda: widget._sv_cut())
    menu.add_separator()
    menu.add_command(label="Выделить всё", command=lambda: widget._sv_select_all())
    if extra_items:
        menu.add_separator()
        for label, cmd in extra_items:
            menu.add_command(label=label, command=cmd)

    def _popup(event: Any) -> str:
        try:
            widget.focus_set()
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            try:
                menu.grab_release()
            except Exception:
                pass
        return "break"

    widget.bind("<Button-3>", _popup)


class StarvellLauncherApp:
    """Главное окно лаунчера Starvell Cardinal v3.1.0."""

    def __init__(self, initial_tab: str = "auto", autostart: bool = True) -> None:
        import tkinter as tk
        from tkinter import messagebox, ttk

        self.tk = tk
        self.ttk = ttk
        self.messagebox = messagebox
        self.env_path = ENV_PATH

        self.root = tk.Tk()
        self.root.title(APP_TITLE)
        self.root.geometry("780x640")
        self.root.minsize(680, 520)

        self._proc: subprocess.Popen[str] | None = None
        self._proc_lock = threading.Lock()
        self._stop_requested = False
        self._restart_after_stop = False
        self._closing = False
        self._log_queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._log_lines: list[str] = []
        self._error_count = 0
        self._warn_count = 0
        self._last_exit_code: int | None = None
        self._status_text = "🔴 Остановлен"
        self._check_running = False
        self._update_running = False
        self._update_available_ver = ""

        self._configure_styles()
        self._build_ui()

        env_data = self._reload_env_into_fields()
        has_api_key = bool((env_data.get("STARVELL_API_KEY") or "").strip())

        if initial_tab == "settings":
            self.notebook.select(self.tab_settings)
        elif initial_tab == "run":
            self.notebook.select(self.tab_run)
        else:
            if has_api_key:
                self.notebook.select(self.tab_run)
            else:
                self.notebook.select(self.tab_settings)

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        atexit.register(self._cleanup_process_sync)

        self.root.after(100, self._poll_queue)
        self.root.after(3000, self._start_silent_update_check)

        if autostart and has_api_key and initial_tab != "settings":
            self.root.after(250, self.start_bot)
        elif not has_api_key:
            self._append_log(
                "[Launcher] Файл .env ещё не настроен. Заполните STARVELL_API_KEY во вкладке «Настройки» и нажмите «Сохранить и запустить»."
            )

    def _configure_styles(self) -> None:
        style = self.ttk.Style(self.root)
        try:
            if "vista" in style.theme_names():
                style.theme_use("vista")
            elif "clam" in style.theme_names():
                style.theme_use("clam")
        except Exception:
            pass
        style.configure("TNotebook.Tab", padding=(14, 7), font=("Segoe UI", 10, "bold"))
        style.configure("Header.TLabel", font=("Segoe UI", 12, "bold"))
        style.configure("Hint.TLabel", font=("Segoe UI", 8), foreground="#555555")

    def _build_ui(self) -> None:
        ttk = self.ttk

        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill="both", expand=True, padx=8, pady=8)

        self.tab_run = ttk.Frame(self.notebook, padding=10)
        self.tab_settings = ttk.Frame(self.notebook, padding=12)

        self.notebook.add(self.tab_run, text="🖥 Запуск и ошибки")
        self.notebook.add(self.tab_settings, text="⚙️ Настройки")

        self._build_run_tab()
        self._build_settings_tab()

    # ------------------------------------------------------------------
    # Вкладка 1: Запуск и ошибки
    # ------------------------------------------------------------------
    def _build_run_tab(self) -> None:
        tk = self.tk
        ttk = self.ttk

        top_bar = tk.Frame(self.tab_run, bg="#f3f4f6", bd=1, relief="solid", padx=12, pady=8)
        top_bar.pack(fill="x", pady=(0, 8))

        self.status_label = tk.Label(
            top_bar,
            text="🔴 Остановлен",
            font=("Segoe UI", 11, "bold"),
            bg="#f3f4f6",
            fg="#b91c1c",
            anchor="w",
        )
        self.status_label.pack(side="left")

        self.counters_label = tk.Label(
            top_bar,
            text="Ошибок: 0  |  Предупреждений: 0",
            font=("Segoe UI", 9),
            bg="#f3f4f6",
            fg="#4b5563",
            anchor="e",
        )
        self.counters_label.pack(side="right")

        btn_bar = tk.Frame(self.tab_run)
        btn_bar.pack(fill="x", pady=(0, 6))

        self.btn_start = tk.Button(
            btn_bar,
            text="▶️ Запустить",
            command=self.start_bot,
            font=("Segoe UI", 9, "bold"),
            bg="#16a34a",
            fg="white",
            activebackground="#15803d",
            activeforeground="white",
            padx=10,
            pady=5,
            cursor="hand2",
        )
        self.btn_start.pack(side="left", padx=(0, 5))

        self.btn_stop = tk.Button(
            btn_bar,
            text="⏹ Остановить",
            command=self.stop_bot,
            font=("Segoe UI", 9),
            bg="#dc2626",
            fg="white",
            activebackground="#b91c1c",
            activeforeground="white",
            padx=10,
            pady=5,
            state="disabled",
            cursor="hand2",
        )
        self.btn_stop.pack(side="left", padx=(0, 5))

        self.btn_restart = tk.Button(
            btn_bar,
            text="🔄 Перезапустить",
            command=self.restart_bot,
            font=("Segoe UI", 9),
            padx=9,
            pady=5,
            cursor="hand2",
        )
        self.btn_restart.pack(side="left", padx=(0, 5))

        self.btn_update = tk.Button(
            btn_bar,
            text="⬆️ Обновить",
            command=self.check_and_apply_update,
            font=("Segoe UI", 9),
            padx=9,
            pady=5,
            cursor="hand2",
        )
        self.btn_update.pack(side="left", padx=(0, 12))

        self.btn_copy_errors = tk.Button(
            btn_bar,
            text="📋 Скопировать ошибки",
            command=self.copy_error_report,
            font=("Segoe UI", 9, "bold"),
            bg="#2563eb",
            fg="white",
            activebackground="#1d4ed8",
            activeforeground="white",
            padx=12,
            pady=5,
            cursor="hand2",
        )
        self.btn_copy_errors.pack(side="left", padx=(0, 5))

        self.btn_save_log = tk.Button(
            btn_bar,
            text="💾 Сохранить лог",
            command=self.save_error_report,
            font=("Segoe UI", 9),
            padx=8,
            pady=5,
            cursor="hand2",
        )
        self.btn_save_log.pack(side="right")

        self.btn_clear_log = tk.Button(
            btn_bar,
            text="🧹 Очистить лог",
            command=self.clear_log,
            font=("Segoe UI", 9),
            padx=8,
            pady=5,
            cursor="hand2",
        )
        self.btn_clear_log.pack(side="right", padx=(0, 5))

        self.feedback_label = tk.Label(
            self.tab_run,
            text="Подсказка: любые ошибки отображаются ниже. Кнопка «📋 Скопировать ошибки» автоматически скрывает ключи и куки.",
            font=("Segoe UI", 9),
            fg="#4b5563",
            anchor="w",
        )
        self.feedback_label.pack(fill="x", pady=(0, 6))

        log_frame = ttk.Frame(self.tab_run)
        log_frame.pack(fill="both", expand=True)

        self.log_text = tk.Text(
            log_frame,
            wrap="word",
            font=("Consolas", 9),
            bg="#111827",
            fg="#e5e7eb",
            insertbackground="#e5e7eb",
            selectbackground="#2563eb",
            selectforeground="#ffffff",
            padx=8,
            pady=8,
            undo=False,
        )
        log_scroll = ttk.Scrollbar(log_frame, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=log_scroll.set)

        log_scroll.pack(side="right", fill="y")
        self.log_text.pack(side="left", fill="both", expand=True)

        self.log_text.tag_configure("error", foreground="#fca5a5", background="#3f1515")
        self.log_text.tag_configure("warning", foreground="#fcd34d")
        self.log_text.tag_configure("success", foreground="#4ade80")
        self.log_text.tag_configure("meta", foreground="#93c5fd")
        self.log_text.tag_configure("normal", foreground="#e5e7eb")

        _install_universal_hotkeys(self.log_text, readonly=True)
        _attach_context_menu(
            tk,
            self.log_text,
            readonly=True,
            extra_items=[("📋 Скопировать отчёт об ошибках", self.copy_error_report)],
        )

    # ------------------------------------------------------------------
    # Вкладка 2: Настройки
    # ------------------------------------------------------------------
    def _build_settings_tab(self) -> None:
        tk = self.tk
        ttk = self.ttk

        ttk.Label(
            self.tab_settings,
            text="Настройки Starvell Cardinal (.env)",
            style="Header.TLabel",
        ).pack(anchor="w", pady=(0, 2))
        ttk.Label(
            self.tab_settings,
            text="Вставка Ctrl+V работает на русской и английской раскладках. Также доступно меню правой кнопкой мыши.",
            style="Hint.TLabel",
        ).pack(anchor="w", pady=(0, 10))

        form_frame = ttk.Frame(self.tab_settings)
        form_frame.pack(fill="x")

        self.field_vars: dict[str, Any] = {}
        self.field_entries: dict[str, Any] = {}

        field_specs = [
            (
                "STARVELL_API_KEY",
                "1. API-ключ Starvell (обязательно)",
                "Личный кабинет Starvell → API (формат stv_...)",
            ),
            (
                "TG_BOT_TOKEN",
                "2. Токен Telegram-бота (рекомендуется)",
                "Получите у @BotFather командой /newbot",
            ),
            (
                "TG_ADMIN_ID",
                "3. Ваш Telegram ID (если указан бот)",
                "Узнайте свой числовой ID у @userinfobot (только цифры)",
            ),
            (
                "STARVELL_SESSION",
                "4. Кука session со starvell.com (опционально)",
                "Можно вставить целиком «Cookie: session=...; sid=...» или cookies.txt — оба поля заполнятся сами",
            ),
            (
                "STARVELL_SID",
                "5. Кука sid со starvell.com (опционально)",
                "Находится рядом с session (DevTools → Application → Cookies → starvell.com)",
            ),
            (
                "STARVELL_POLL_INTERVAL",
                "6. Интервал проверки заказов в секундах",
                "Целое число не меньше 5 (рекомендуется 10)",
            ),
        ]

        for key, label_text, hint_text in field_specs:
            lbl_row = ttk.Frame(form_frame)
            lbl_row.pack(fill="x", pady=(4, 1))
            tk.Label(lbl_row, text=label_text, font=("Segoe UI", 9, "bold"), anchor="w").pack(side="left")
            tk.Label(lbl_row, text=f"  — {hint_text}", font=("Segoe UI", 8), fg="#6b7280", anchor="w").pack(
                side="left"
            )

            var = tk.StringVar()
            self.field_vars[key] = var
            ent = tk.Entry(form_frame, textvariable=var, font=("Consolas", 10), relief="solid", bd=1)
            ent.pack(fill="x", ipady=4, pady=(0, 3))
            self.field_entries[key] = ent

            on_paste = self._make_cookie_paste_handler(key) if key in ("STARVELL_SESSION", "STARVELL_SID") else None
            _install_universal_hotkeys(ent, readonly=False, on_paste_cb=on_paste)
            _attach_context_menu(tk, ent, readonly=False)

        opt_row = ttk.Frame(self.tab_settings)
        opt_row.pack(fill="x", pady=(4, 8))
        self.hide_secrets_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            opt_row,
            text="Скрывать символы ключей и кук (•)",
            variable=self.hide_secrets_var,
            command=self._toggle_secret_mask,
        ).pack(side="left")

        act_row = tk.Frame(self.tab_settings)
        act_row.pack(fill="x", pady=(4, 8))

        self.btn_save_start = tk.Button(
            act_row,
            text="💾 Сохранить и запустить",
            command=self.save_and_start,
            font=("Segoe UI", 10, "bold"),
            bg="#16a34a",
            fg="white",
            activebackground="#15803d",
            activeforeground="white",
            padx=14,
            pady=6,
            cursor="hand2",
        )
        self.btn_save_start.pack(side="left", padx=(0, 8))

        self.btn_test_conn = tk.Button(
            act_row,
            text="🔍 Проверить подключение",
            command=self.test_connection,
            font=("Segoe UI", 10),
            bg="#2563eb",
            fg="white",
            activebackground="#1d4ed8",
            activeforeground="white",
            padx=12,
            pady=6,
            cursor="hand2",
        )
        self.btn_test_conn.pack(side="left")

        self.check_box = tk.Text(
            self.tab_settings,
            height=6,
            wrap="word",
            font=("Segoe UI", 9),
            bg="#f9fafb",
            fg="#111827",
            relief="solid",
            bd=1,
            padx=8,
            pady=6,
        )
        self.check_box.pack(fill="both", expand=True, pady=(4, 0))
        self.check_box.tag_configure("ok", foreground="#15803d")
        self.check_box.tag_configure("err", foreground="#b91c1c")
        self.check_box.tag_configure("info", foreground="#374151")
        _install_universal_hotkeys(self.check_box, readonly=True)
        _attach_context_menu(tk, self.check_box, readonly=True)
        self._set_check_lines([(True, "Нажмите «🔍 Проверить подключение», чтобы протестировать ключи перед запуском.")])

    def _make_cookie_paste_handler(self, field_key: str) -> Any:
        def _handle(clip: str) -> bool:
            if not looks_like_cookie_bundle(clip):
                return False
            parsed = parse_netscape_cookies(clip)
            if not parsed:
                return False
            if parsed.get("session"):
                self.field_vars["STARVELL_SESSION"].set(parsed["session"])
            if parsed.get("sid"):
                self.field_vars["STARVELL_SID"].set(parsed["sid"])
            extracted = ", ".join(sorted(parsed.keys()))
            self._set_check_lines([(True, f"✅ Куки распознаны автоматически ({extracted}) и заполнены в полях.")])
            return True

        return _handle

    def _toggle_secret_mask(self) -> None:
        ch = "•" if self.hide_secrets_var.get() else ""
        for k in ("STARVELL_API_KEY", "TG_BOT_TOKEN", "STARVELL_SESSION", "STARVELL_SID"):
            self.field_entries[k].configure(show=ch)

    def _reload_env_into_fields(self) -> dict[str, str]:
        data: dict[str, str] = {}
        if self.env_path.exists():
            try:
                data = load_env(self.env_path, override=False)
            except Exception as exc:
                self._append_log(f"[Launcher] Ошибка чтения .env: {exc}")
        defaults = {
            "STARVELL_API_KEY": "",
            "TG_BOT_TOKEN": "",
            "TG_ADMIN_ID": "",
            "STARVELL_SESSION": "",
            "STARVELL_SID": "",
            "STARVELL_POLL_INTERVAL": "10",
        }
        for k, default_v in defaults.items():
            val = (data.get(k) or os.environ.get(k) or default_v).strip()
            self.field_vars[k].set(val)
        return data

    def _collect_field_values(self) -> dict[str, str]:
        return {k: v.get() for k, v in self.field_vars.items()}

    def _set_check_lines(self, items: list[tuple[bool, str]]) -> None:
        self.check_box.delete("1.0", "end")
        for ok, msg in items:
            if msg.startswith("❌"):
                tag = "err"
            elif msg.startswith("✅"):
                tag = "ok"
            else:
                tag = "info" if ok else "err"
            self.check_box.insert("end", msg + "\n", tag)
        self.check_box.see("end")

    # ------------------------------------------------------------------
    # Проверка подключения (фоновый поток)
    # ------------------------------------------------------------------
    def test_connection(self) -> None:
        if self._check_running:
            return
        self._check_running = True
        self.btn_test_conn.configure(state="disabled", text="⏳ Проверяю...")
        raw_vals = self._collect_field_values()
        cleaned, notes = sanitize_all_fields(raw_vals)
        for k, v in cleaned.items():
            if k in self.field_vars:
                self.field_vars[k].set(v)

        self._set_check_lines([(True, "⏳ Проверяю Starvell API, веб-куки и Telegram-бота...")])

        def _worker() -> None:
            try:
                res = run_connection_checks(cleaned)
            except Exception as exc:
                res = [(False, f"❌ Ошибка проверки: {exc}")]
            self._log_queue.put(("check_done", res))

        threading.Thread(target=_worker, daemon=True, name="sv-conn-check").start()

    # ------------------------------------------------------------------
    # Сохранение настроек и запуск
    # ------------------------------------------------------------------
    def save_and_start(self) -> None:
        raw_vals = self._collect_field_values()
        cleaned, notes = sanitize_all_fields(raw_vals)
        for k, v in cleaned.items():
            if k in self.field_vars:
                self.field_vars[k].set(v)

        api_key = cleaned.get("STARVELL_API_KEY", "")
        tg_token = cleaned.get("TG_BOT_TOKEN", "")
        tg_admin = cleaned.get("TG_ADMIN_ID", "")
        sess = cleaned.get("STARVELL_SESSION", "")
        sid = cleaned.get("STARVELL_SID", "")
        poll_raw = cleaned.get("STARVELL_POLL_INTERVAL", "") or "10"

        if not api_key:
            self.messagebox.showerror("Ошибка", "Укажите API-ключ Starvell (STARVELL_API_KEY).")
            self.field_entries["STARVELL_API_KEY"].focus_set()
            return

        if not api_key.startswith("stv_"):
            if not self.messagebox.askyesno(
                "Проверка ключа",
                "Ключ Starvell обычно начинается с 'stv_'. Всё равно сохранить этот ключ?",
            ):
                return

        if tg_token and (not tg_admin.isdigit() or int(tg_admin) <= 0):
            self.messagebox.showerror(
                "Ошибка",
                "Если указан токен Telegram-бота, укажите корректный числовой Telegram ID (только цифры).",
            )
            self.field_entries["TG_ADMIN_ID"].focus_set()
            return

        if (sess and not sid) or (sid and not sess):
            if not self.messagebox.askyesno(
                "Веб-куки Starvell",
                "Указана только одна из двух кук (session / sid). Для работы веб-функций нужны обе. Сохранить как есть?",
            ):
                return

        try:
            poll_int = int(float(poll_raw))
            if poll_int < 5:
                raise ValueError("min 5")
        except ValueError:
            self.messagebox.showerror(
                "Ошибка",
                "Интервал проверки заказов должен быть целым числом не меньше 5.",
            )
            self.field_entries["STARVELL_POLL_INTERVAL"].focus_set()
            return

        updates = {
            "STARVELL_API_KEY": api_key,
            "STARVELL_SESSION": sess,
            "STARVELL_SID": sid,
            "TG_BOT_TOKEN": tg_token,
            "TG_ADMIN_ID": tg_admin if tg_token else "",
            "STARVELL_POLL_INTERVAL": str(poll_int),
        }

        try:
            update_env_file(self.env_path, updates)
            load_env(self.env_path, override=True)
        except Exception as exc:
            self.messagebox.showerror("Ошибка сохранения .env", str(exc))
            self._append_log(f"[Launcher] ОШИБКА сохранения .env: {exc}")
            return

        for note in notes:
            self._append_log(f"[Launcher] {note}")
        self._append_log(f"[Launcher] ✅ Настройки сохранены в {self.env_path.name}.")
        self.notebook.select(self.tab_run)
        self.restart_bot()

    # ------------------------------------------------------------------
    # Управление дочерним процессом main.py poll
    # ------------------------------------------------------------------
    def _is_running(self) -> bool:
        with self._proc_lock:
            return self._proc is not None and self._proc.poll() is None

    def _set_status(self, text: str, color: str) -> None:
        self._status_text = text
        self.status_label.configure(text=text, fg=color)

    def _update_counters(self) -> None:
        self.counters_label.configure(
            text=f"Ошибок: {self._error_count}  |  Предупреждений: {self._warn_count}"
        )

    def _update_buttons(self, running: bool) -> None:
        self.btn_start.configure(state="disabled" if running else "normal")
        self.btn_stop.configure(state="normal" if running else "disabled")

    def start_bot(self) -> None:
        if self._is_running():
            return

        env_data: dict[str, str] = {}
        if self.env_path.exists():
            try:
                env_data = load_env(self.env_path, override=True)
            except Exception as exc:
                self._append_log(f"[Launcher] ОШИБКА чтения .env: {exc}")

        api_key = (env_data.get("STARVELL_API_KEY") or os.environ.get("STARVELL_API_KEY") or "").strip()
        if not api_key:
            self._set_status("❌ Ошибка запуска", "#b91c1c")
            self._append_log("[Launcher] ОШИБКА: STARVELL_API_KEY не задан. Перейдите во вкладку «⚙️ Настройки».")
            self.notebook.select(self.tab_settings)
            return

        self._stop_requested = False
        self._restart_after_stop = False
        self._last_exit_code = None

        child_env = os.environ.copy()
        for k, v in env_data.items():
            child_env[k] = v
        child_env["PYTHONUTF8"] = "1"
        child_env["PYTHONUNBUFFERED"] = "1"
        child_env["PYTHONIOENCODING"] = "utf-8"
        child_env["STARVELL_LAUNCHER"] = "1"
        child_env["STARVELL_NO_GUI"] = "1"

        cmd = [sys.executable, str(MAIN_ENTRY), "poll"]
        popen_kwargs: dict[str, Any] = {
            "cwd": str(ROOT),
            "env": child_env,
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.STDOUT,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "bufsize": 1,
        }
        if sys.platform == "win32":
            popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

        try:
            proc = subprocess.Popen(cmd, **popen_kwargs)
        except Exception as exc:
            self._set_status("❌ Ошибка запуска", "#b91c1c")
            self._append_log(f"[Launcher] ОШИБКА запуска процесса: {type(exc).__name__}: {exc}")
            self._update_buttons(False)
            return

        with self._proc_lock:
            self._proc = proc

        self._set_status("🟢 Работает", "#15803d")
        self._update_buttons(True)
        self._append_log(f"[Launcher] Запущен Starvell Cardinal (PID {proc.pid})...")

        threading.Thread(
            target=self._reader_thread,
            args=(proc,),
            daemon=True,
            name=f"sv-reader-{proc.pid}",
        ).start()

    def _reader_thread(self, proc: subprocess.Popen[str]) -> None:
        try:
            if proc.stdout is not None:
                for raw_line in iter(proc.stdout.readline, ""):
                    if not raw_line:
                        break
                    self._log_queue.put(("line", raw_line.rstrip("\r\n")))
        except Exception as exc:
            self._log_queue.put(("line", f"[Launcher] ОШИБКА чтения вывода: {exc}"))
        finally:
            try:
                if proc.stdout is not None:
                    proc.stdout.close()
            except Exception:
                pass
            rc = proc.wait()
            self._log_queue.put(("exit", (proc, rc)))

    def stop_bot(self, *, restart_after: bool = False) -> None:
        with self._proc_lock:
            proc = self._proc
        if proc is None or proc.poll() is not None:
            if restart_after:
                self.start_bot()
            return

        self._stop_requested = True
        self._restart_after_stop = restart_after
        self._append_log("[Launcher] Останавливаю Starvell Cardinal...")
        self.btn_stop.configure(state="disabled")

        def _killer() -> None:
            try:
                proc.terminate()
                try:
                    proc.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=2.0)
            except Exception:
                pass

        threading.Thread(target=_killer, daemon=True, name="sv-stopper").start()

    def restart_bot(self) -> None:
        if self._is_running():
            self.stop_bot(restart_after=True)
        else:
            self.start_bot()

    def _cleanup_process_sync(self) -> None:
        with self._proc_lock:
            proc = self._proc
            self._proc = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2.5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def _on_close(self) -> None:
        self._closing = True
        self._stop_requested = True
        self._restart_after_stop = False
        self._cleanup_process_sync()
        try:
            self.root.destroy()
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Обработка очереди событий UI
    # ------------------------------------------------------------------
    def _poll_queue(self) -> None:
        if self._closing:
            return
        processed = 0
        while processed < 200:
            try:
                kind, payload = self._log_queue.get_nowait()
            except queue.Empty:
                break
            processed += 1

            if kind == "line":
                self._append_log(str(payload))
            elif kind == "check_done":
                self._check_running = False
                self.btn_test_conn.configure(state="normal", text="🔍 Проверить подключение")
                self._set_check_lines(payload)
                self._append_log("[Launcher] --- Результат проверки подключения ---")
                for _, msg in payload:
                    self._append_log(msg)
            elif kind == "update_check_done":
                res, silent = payload
                self._handle_update_check_done(res, silent=silent)
            elif kind == "update_apply_done":
                self._handle_update_apply_done(payload)
            elif kind == "exit":
                proc, rc = payload
                with self._proc_lock:
                    if self._proc is proc:
                        self._proc = None
                self._last_exit_code = rc
                self._update_buttons(False)

                if self._restart_after_stop:
                    self._restart_after_stop = False
                    self._stop_requested = False
                    self._append_log("[Launcher] Перезапускаю Starvell Cardinal...")
                    self.root.after(300, self.start_bot)
                elif rc == RESTART_EXIT_CODE and not self._stop_requested:
                    self._append_log(
                        f"[Launcher] Получен сигнал перезапуска (код {RESTART_EXIT_CODE}) — перезапускаю автоматически..."
                    )
                    self.root.after(500, self.start_bot)
                elif self._stop_requested or rc == 0:
                    self._stop_requested = False
                    self._set_status("🔴 Остановлен", "#b91c1c")
                    self._append_log(f"[Launcher] Процесс остановлен (код выхода: {rc}).")
                else:
                    self._set_status("❌ Ошибка запуска", "#b91c1c")
                    self._append_log(
                        f"[Launcher] ОШИБКА: процесс завершился аварийно (код выхода: {rc}). "
                        "Нажмите «📋 Скопировать ошибки» и отправьте отчёт разработчику."
                    )

        if not self._closing:
            self.root.after(100, self._poll_queue)

    # ------------------------------------------------------------------
    # Логи, копирование и сохранение отчёта
    # ------------------------------------------------------------------
    def _append_log(self, line: str) -> None:
        line = redact_secrets(line)
        tag = classify_log_line(line)
        self._log_lines.append(line)
        if len(self._log_lines) > MAX_LOG_LINES:
            self._log_lines = self._log_lines[-MAX_LOG_LINES:]

        if tag == "error":
            self._error_count += 1
            self._update_counters()
            if self._is_running():
                self._set_status("⚠️ Работает (есть ошибки)", "#b45309")
        elif tag == "warning":
            self._warn_count += 1
            self._update_counters()

        at_bottom = self.log_text.yview()[1] >= 0.98
        self.log_text.insert("end", line + "\n", tag)

        line_count = int(self.log_text.index("end-1c").split(".")[0])
        if line_count > MAX_LOG_LINES:
            self.log_text.delete("1.0", f"{line_count - MAX_LOG_LINES}.0")

        if at_bottom:
            self.log_text.see("end")

    # ------------------------------------------------------------------
    # Автообновление (фоновые потоки)
    # ------------------------------------------------------------------
    def _start_silent_update_check(self) -> None:
        if self._closing or self._update_running or starvell_updater is None:
            return

        def _worker() -> None:
            try:
                res = starvell_updater.check_for_updates(ROOT)
            except Exception as exc:
                res = {"ok": False, "update_available": False, "error": str(exc)}
            self._log_queue.put(("update_check_done", (res, True)))

        threading.Thread(target=_worker, daemon=True, name="sv-update-silent").start()

    def check_and_apply_update(self) -> None:
        if self._update_running:
            return
        if starvell_updater is None:
            self.messagebox.showerror("Обновление", "Модуль обновления недоступен.")
            return
        self._update_running = True
        self.btn_update.configure(state="disabled", text="⏳ Проверка...")
        self._append_log("[Launcher] Проверяю наличие обновлений...")

        def _worker() -> None:
            try:
                res = starvell_updater.check_for_updates(ROOT)
            except Exception as exc:
                res = {"ok": False, "update_available": False, "error": str(exc)}
            self._log_queue.put(("update_check_done", (res, False)))

        threading.Thread(target=_worker, daemon=True, name="sv-update-check").start()

    def _handle_update_check_done(self, res: dict[str, Any], *, silent: bool) -> None:
        if silent:
            if res.get("ok") and res.get("update_available"):
                rver = str(res.get("remote_version") or "").strip()
                self._update_available_ver = rver
                if not self._update_running:
                    self.btn_update.configure(text=f"⬆️ Обновить (v{rver})" if rver else "⬆️ Обновить")
                self._append_log(
                    f"[Launcher] Доступно обновление Starvell Cardinal v{rver}. Нажмите «⬆️ Обновить» для установки."
                )
            return

        if not res.get("ok"):
            self._update_running = False
            lbl = f"⬆️ Обновить (v{self._update_available_ver})" if self._update_available_ver else "⬆️ Обновить"
            self.btn_update.configure(state="normal", text=lbl)
            err = str(res.get("error") or "Не удалось проверить обновления.")
            self._append_log(f"[Launcher] ❌ Ошибка проверки обновлений: {err}")
            self.messagebox.showerror("Обновление", err)
            return

        if not res.get("update_available"):
            self._update_running = False
            self._update_available_ver = ""
            self.btn_update.configure(state="normal", text="⬆️ Обновить")
            lver = str(res.get("local_version") or "")
            msg = f"У вас уже установлена последняя версия (v{lver})." if lver else "У вас уже установлена последняя версия."
            self._append_log(f"[Launcher] ✅ {msg}")
            self.messagebox.showinfo("Обновление", msg)
            return

        rver = str(res.get("remote_version") or "?")
        changelog = str(res.get("changelog") or "").strip() or "Исправления и улучшения."
        self._update_available_ver = rver
        confirm = self.messagebox.askyesno(
            "Доступно обновление",
            f"Доступна новая версия Starvell Cardinal v{rver}.\n\n"
            f"Изменения:\n{changelog}\n\n"
            "Остановить бота, установить обновление и запустить заново?",
        )
        if not confirm:
            self._update_running = False
            self.btn_update.configure(state="normal", text=f"⬆️ Обновить (v{rver})")
            return

        self._start_apply_update()

    def _start_apply_update(self) -> None:
        self.btn_update.configure(state="disabled", text="⏳ Обновление...")
        if self._is_running():
            self.stop_bot(restart_after=False)

        def _apply_worker() -> None:
            for _ in range(25):
                if not self._is_running():
                    break
                time.sleep(0.2)
            try:
                res = starvell_updater.apply_update(
                    ROOT,
                    on_progress=lambda msg: self._log_queue.put(("line", f"[Updater] {msg}")),
                )
            except Exception as exc:
                res = {"ok": False, "error": str(exc)}
            self._log_queue.put(("update_apply_done", res))

        threading.Thread(target=_apply_worker, daemon=True, name="sv-update-apply").start()

    def _handle_update_apply_done(self, res: dict[str, Any]) -> None:
        self._update_running = False
        if res.get("ok"):
            self._update_available_ver = ""
            self.btn_update.configure(state="normal", text="⬆️ Обновить")
            rver = str(res.get("remote_version") or "")
            cnt = int(res.get("updated_files") or 0)
            self._append_log(
                f"[Launcher] ✅ Обновление до v{rver} установлено (файлов: {cnt}). Запускаю бота..."
            )
            self.root.after(300, self.start_bot)
        else:
            lbl = f"⬆️ Обновить (v{self._update_available_ver})" if self._update_available_ver else "⬆️ Обновить"
            self.btn_update.configure(state="normal", text=lbl)
            err = str(res.get("error") or "Неизвестная ошибка при установке обновления.")
            self._append_log(f"[Launcher] ❌ Ошибка обновления: {err}")
            self.messagebox.showerror("Ошибка обновления", err)

    def clear_log(self) -> None:
        self._log_lines.clear()
        self._error_count = 0
        self._warn_count = 0
        self._update_counters()
        self.log_text.delete("1.0", "end")
        if self._is_running():
            self._set_status("🟢 Работает", "#15803d")
        self.feedback_label.configure(text="Лог очищен.", fg="#4b5563")

    def _build_current_report(self) -> str:
        env_vals = self._collect_field_values()
        return build_diagnostic_report(
            self._log_lines,
            env_values=env_vals,
            status_text=self._status_text,
            last_exit_code=self._last_exit_code,
        )

    def copy_error_report(self) -> None:
        report = self._build_current_report()
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(report)
            self.root.update()
            self.feedback_label.configure(
                text="✅ Отчёт скопирован — можно отправлять в чат! (все ключи и куки скрыты)",
                fg="#15803d",
            )
        except Exception as exc:
            self.feedback_label.configure(
                text=f"❌ Не удалось скопировать в буфер: {exc}. Используйте «💾 Сохранить лог».",
                fg="#b91c1c",
            )

    def save_error_report(self) -> None:
        report = self._build_current_report()
        target = STORAGE_DIR / "error_report.txt"
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(report, encoding="utf-8")
            self.feedback_label.configure(
                text=f"✅ Отчёт сохранён: {target} (все ключи и куки скрыты)",
                fg="#15803d",
            )
        except Exception as exc:
            self.feedback_label.configure(
                text=f"❌ Не удалось сохранить отчёт: {exc}",
                fg="#b91c1c",
            )

    def run(self) -> int:
        self.root.mainloop()
        return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=f"{APP_TITLE} — графический лаунчер")
    parser.add_argument(
        "--tab",
        choices=("auto", "run", "settings"),
        default="auto",
        help="какую вкладку открыть при запуске",
    )
    parser.add_argument(
        "--no-autostart",
        action="store_true",
        help="не запускать бота автоматически при открытии окна",
    )
    args = parser.parse_args(argv)

    try:
        import tkinter  # noqa: F401
    except Exception as exc:
        print(f"[ОШИБКА] Tkinter недоступен ({exc}). Используйте консольный запуск: python main.py", file=sys.stderr)
        return 2

    try:
        app = StarvellLauncherApp(initial_tab=args.tab, autostart=not args.no_autostart)
        return app.run()
    except Exception as exc:
        import traceback

        print(f"[ОШИБКА] Не удалось открыть графический лаунчер: {exc}", file=sys.stderr)
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
