@echo off
chcp 65001 >nul
setlocal EnableExtensions
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

cd /d "%~dp0"

echo ============================================================
echo   Starvell Cardinal v3.0.0 - Установка окружения Windows
echo ============================================================
echo.

set "PY_CMD="

where py >nul 2>&1
if errorlevel 1 goto :check_python
py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if errorlevel 1 goto :check_python
set "PY_CMD=py -3"
goto :found_python

:check_python
where python >nul 2>&1
if errorlevel 1 goto :no_python
where python 2>nul | findstr /I "WindowsApps" >nul 2>&1
if not errorlevel 1 goto :check_python_exec
goto :check_python_exec

:check_python_exec
python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if errorlevel 1 goto :check_store_stub
set "PY_CMD=python"
goto :found_python

:check_store_stub
where python 2>nul | findstr /I "WindowsApps" >nul 2>&1
if errorlevel 1 goto :no_python
echo [ОШИБКА] Обнаружена заглушка Python из Microsoft Store (WindowsApps).
echo Это не настоящий Python. Установите Python 3.10+ с https://www.python.org/downloads/
echo Обязательно отметьте галочку "Add python.exe to PATH" и "tcl/tk and IDLE".
echo После установки повторите запуск install.bat.
echo.
pause
exit /b 1

:no_python
echo [ОШИБКА] Не найден Python 3.10 или выше.
echo Установите Python 3.10+ с https://www.python.org/downloads/
echo Обязательно отметьте галочку "Add python.exe to PATH" и повторите запуск.
echo.
pause
exit /b 1

:found_python
echo Найден интерпретатор: %PY_CMD%
%PY_CMD% --version
echo.

if exist ".venv\Scripts\python.exe" goto :venv_exists
echo Создаю виртуальное окружение .venv...
%PY_CMD% -m venv ".venv"
if errorlevel 1 goto :venv_fail
goto :install_deps

:venv_exists
echo Виртуальное окружение .venv уже существует.
goto :install_deps

:venv_fail
echo [ОШИБКА] Не удалось создать виртуальное окружение .venv.
echo Проверьте права доступа к папке и наличие модуля venv в Python.
echo.
pause
exit /b 1

:install_deps
echo.
echo Устанавливаю зависимости из requirements.txt...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto :pip_fail

echo.
echo Проверяю графический модуль tkinter и pythonw.exe...
".venv\Scripts\python.exe" -c "import tkinter" >nul 2>&1
if errorlevel 1 goto :warn_no_tk
echo [OK] Графический лаунчер (tkinter) готов к работе.
goto :check_pythonw

:warn_no_tk
echo [ВНИМАНИЕ] Модуль tkinter не найден в Python.
echo Графическое окно лаунчера не откроется, но консольный режим будет работать.
echo Для включения GUI переустановите Python с галочкой "tcl/tk and IDLE".

:check_pythonw
if exist ".venv\Scripts\pythonw.exe" echo [OK] Найден .venv\Scripts\pythonw.exe

echo.
echo ============================================================
echo   Установка успешно завершена!
echo   Запустите start.bat - откроется окно Starvell Cardinal
echo   с настройками, запуском бота и копированием ошибок.
echo   Для повторной настройки используйте setup.bat.
echo ============================================================
echo.
pause
exit /b 0

:pip_fail
echo.
echo [ОШИБКА] Не удалось установить зависимости. Проверьте подключение к интернету.
echo.
pause
exit /b 1
