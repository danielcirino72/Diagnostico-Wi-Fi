@echo off
REM ---------------------------------------------------------------------
REM  Diagnostico Wi-Fi - atalho para Windows
REM
REM  As mensagens deste arquivo sao escritas SEM acento de proposito: o
REM  prompt do Windows usa pagina de codigo antiga (cp850) e acento aqui
REM  sairia como caractere quebrado na tela de quem roda.
REM ---------------------------------------------------------------------
cd /d "%~dp0"

REM "py -3" vem com o instalador oficial e e o caminho mais confiavel.
py -3 -c "import sys" >nul 2>&1 && goto :com_py
python -c "import sys; sys.exit(0)" >nul 2>&1 && goto :com_python
goto :sem_python

:com_py
py -3 "wifidoc.py" %*
goto :fim

:com_python
python "wifidoc.py" %*
goto :fim

:sem_python
echo.
echo   ===============================================================
echo    O Python nao foi encontrado neste computador.
echo   ===============================================================
echo.
echo    Este app e um programa Python. Ele nao instala nada e nao
echo    precisa de internet para funcionar, mas precisa do Python.
echo.
echo    Como resolver, em dois minutos:
echo.
echo      1. Abra  https://www.python.org/downloads/
echo      2. Baixe a versao mais recente para Windows
echo      3. Na PRIMEIRA tela do instalador, marque a caixa
echo         "Add python.exe to PATH" antes de clicar em Install
echo      4. Feche esta janela e abra o app de novo
echo.
echo    Se preferir, da para instalar pela Microsoft Store:
echo    procure por "Python 3" na loja.
echo.
pause

:fim
