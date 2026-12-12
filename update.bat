@echo off
chcp 65001 >nul
setlocal EnableExtensions
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" goto :no_venv

".venv\Scripts\python.exe" -m cardinal.core.updater --apply
set "EXIT_CODE=%errorlevel%"
echo.
if "%EXIT_CODE%"=="0" goto :ok
echo [ОШИБКА] Обновление завершилось с кодом %EXIT_CODE%.
pause
exit /b %EXIT_CODE%

:ok
echo [ГОТОВО] Проверка/установка обновления завершена.
pause
exit /b 0

:no_venv
echo [ОШИБКА] Виртуальное окружение .venv не найдено.
echo Сначала запустите install.bat для установки зависимостей.
echo.
pause
exit /b 1
