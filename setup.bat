@echo off
chcp 65001 >nul
setlocal EnableExtensions
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" goto :no_venv

".venv\Scripts\python.exe" -m cardinal.launcher.gui --tab settings
set "EXIT_CODE=%errorlevel%"
if "%EXIT_CODE%"=="0" exit /b 0

echo.
echo [ВНИМАНИЕ] Графическое окно настроек завершилось с ошибкой (код: %EXIT_CODE%).
echo Запускаю консольный мастер настройки...
echo.
".venv\Scripts\python.exe" main.py --setup
set "EXIT_CODE=%errorlevel%"
echo.
pause
exit /b %EXIT_CODE%

:no_venv
echo [ОШИБКА] Виртуальное окружение .venv не найдено.
echo Сначала запустите install.bat для установки зависимостей.
echo.
pause
exit /b 1
