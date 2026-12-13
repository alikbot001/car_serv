@echo off
chcp 65001 >nul
setlocal EnableExtensions
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" goto :no_venv

if "%~1"=="" goto :run_apply
if /i "%~1"=="check" goto :run_args
if /i "%~1"=="apply" goto :run_args
if /i "%~1"=="--check" goto :run_args
if /i "%~1"=="--apply" goto :run_args
goto :run_apply_extra

:run_args
".venv\Scripts\python.exe" main.py update %*
goto :after_run

:run_apply_extra
".venv\Scripts\python.exe" main.py update apply %*
goto :after_run

:run_apply
".venv\Scripts\python.exe" main.py update apply

:after_run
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
