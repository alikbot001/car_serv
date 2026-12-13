#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")"

echo "============================================================"
echo "  Starvell Cardinal v3.3.5 — Установка окружения (Linux)"
echo "============================================================"
echo

if ! command -v python3 >/dev/null 2>&1; then
    echo "[ОШИБКА] python3 не найден. Установите Python 3.10+ (например: sudo apt install python3 python3-venv)." >&2
    exit 1
fi

if ! python3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)"; then
    echo "[ОШИБКА] Требуется Python 3.10 или выше. Обнаружено: $(python3 --version)" >&2
    exit 1
fi

echo "Найден интерпретатор: $(python3 --version)"

if [ ! -x ".venv/bin/python" ]; then
    echo "Создаю виртуальное окружение .venv..."
    python3 -m venv .venv
else
    echo "Виртуальное окружение .venv уже существует."
fi

echo "Устанавливаю зависимости из requirements.txt..."
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt

chmod +x start.sh update.sh

echo
echo "============================================================"
echo "  Установка успешно завершена!"
echo "  Дальнейшие шаги:"
echo "    1. Запустите ./start.sh — при первом запуске откроется"
echo "       интерактивный мастер настройки .env."
echo "    2. Для повторной настройки: ./start.sh --setup"
echo "    3. Для работы 24/7 на VPS см. starvell-cardinal.service.example"
echo "============================================================"
