@echo off
chcp 65001 >nul
setlocal EnableExtensions
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" goto :no_venv

if "%~1"=="--setup" goto :open_settings
if not "%~1"=="" goto :run_cli

".venv\Scripts\python.exe" -m cardinal.launcher.gui
set "EXIT_CODE=%errorlevel%"
if "%EXIT_CODE%"=="0" exit /b 0

echo.
echo [ВНИМАНИЕ] Графический лаунчер завершился с ошибкой (код: %EXIT_CODE%).
echo Переключаюсь на консольный запуск main.py...
echo.
".venv\Scripts\python.exe" main.py
set "EXIT_CODE=%errorlevel%"
echo.
echo [Starvell Cardinal завершил работу, код выхода: %EXIT_CODE%]
pause
exit /b %EXIT_CODE%

:open_settings
".venv\Scripts\python.exe" -m cardinal.launcher.gui --tab settings
set "EXIT_CODE=%errorlevel%"
if "%EXIT_CODE%"=="0" exit /b 0
echo.
echo [ВНИМАНИЕ] Не удалось открыть окно настроек (код: %EXIT_CODE%). Запускаю консольный мастер...
".venv\Scripts\python.exe" main.py --setup
set "EXIT_CODE=%errorlevel%"
echo.
pause
exit /b %EXIT_CODE%

:run_cli
".venv\Scripts\python.exe" main.py %*
set "EXIT_CODE=%errorlevel%"
echo.
echo [Starvell Cardinal завершил работу, код выхода: %EXIT_CODE%]
pause
exit /b %EXIT_CODE%

:no_venv
echo [ОШИБКА] Виртуальное окружение .venv не найдено.
echo Сначала запустите install.bat для установки зависимостей.
echo.
pause
exit /b 1
