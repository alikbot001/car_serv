"""Пакет Starvell Cardinal v3.1.0 с обратной совместимостью legacy-импортов starvell_*."""
from __future__ import annotations

import importlib
import importlib.abc
import importlib.machinery
import sys
from typing import Any

from cardinal.core.paths import APP_VERSION

__version__ = APP_VERSION

LEGACY_MODULE_MAP: dict[str, str] = {
    "starvell_api": "cardinal.api.seller_api",
    "starvell_web": "cardinal.api.web_client",
    "starvell_bindings": "cardinal.api.bindings",
    "starvell_commission": "cardinal.api.commission",
    "starvell_env": "cardinal.core.env",
    "starvell_errors": "cardinal.core.errors",
    "starvell_compat": "cardinal.core.compat",
    "starvell_features": "cardinal.core.features",
    "starvell_runtime": "cardinal.core.runtime",
    "starvell_updater": "cardinal.core.updater",
    "starvell_ui_kit": "cardinal.tg_ui.kit",
    "starvell_tg_ui": "cardinal.tg_ui.controller",
    "starvell_launcher_gui": "cardinal.launcher.gui",
}


class Cardinal:
    """Заглушка типа для FunPay Cardinal плагинов (``from cardinal import Cardinal``)."""


class _LegacyAliasLoader(importlib.abc.Loader):
    """Загрузчик, привязывающий legacy-имя в sys.modules к точному объекту канонического модуля."""

    def __init__(self, target_name: str) -> None:
        self.target_name = target_name

    def create_module(self, spec: importlib.machinery.ModuleSpec) -> Any:
        target = importlib.import_module(self.target_name)
        sys.modules[spec.name] = target
        return target

    def exec_module(self, module: Any) -> None:
        return None


class _LegacyStarvellFinder(importlib.abc.MetaPathFinder):
    """Ленивый MetaPathFinder для 100% совместимости плагинов и тестов с ``import starvell_*``."""

    _IS_STARVELL_LEGACY_FINDER = True

    def find_spec(self, fullname: str, path: Any = None, target: Any = None) -> importlib.machinery.ModuleSpec | None:
        canonical = LEGACY_MODULE_MAP.get(fullname)
        if canonical is None:
            return None
        return importlib.machinery.ModuleSpec(fullname, _LegacyAliasLoader(canonical))


def install_legacy_aliases() -> None:
    """Идемпотентно устанавливает ленивый MetaPathFinder для всех legacy-имён ``starvell_*``."""
    for finder in sys.meta_path:
        if getattr(finder, "_IS_STARVELL_LEGACY_FINDER", False):
            return
    sys.meta_path.insert(0, _LegacyStarvellFinder())


install_legacy_aliases()

__all__ = [
    "APP_VERSION",
    "Cardinal",
    "LEGACY_MODULE_MAP",
    "__version__",
    "install_legacy_aliases",
]
