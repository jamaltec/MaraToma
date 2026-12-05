@echo off
setlocal
cd /d "%~dp0"
title Maratona

if not exist "server\app.py" goto nozip

rem Procura o Python 3.8+. O teste com -c descarta o atalho falso da Microsoft Store.
set "PY="
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)" >nul 2>&1
if not errorlevel 1 set "PY=py -3"
if defined PY goto run

python -c "import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)" >nul 2>&1
if not errorlevel 1 set "PY=python"
if defined PY goto run

python3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)" >nul 2>&1
if not errorlevel 1 set "PY=python3"
if defined PY goto run

goto nopython

:run
echo Ligando o Maratona...
echo.
%PY% server\app.py %*
if errorlevel 1 goto failed
goto end

:failed
echo.
echo O Maratona parou com um erro. Leia a mensagem acima.
echo Dica: veja a parte "Problemas comuns" no arquivo LEIA-ME.md.
pause
goto end

:nozip
echo.
echo Nao achei a pasta "server" ao lado deste arquivo.
echo Se voce abriu direto de dentro do arquivo .zip, extraia tudo primeiro:
echo   clique com o botao direito no .zip e escolha "Extrair tudo".
echo Depois rode o "Iniciar Maratona.bat" da pasta extraida.
echo.
pause
goto end

:nopython
echo.
echo O Maratona precisa do Python 3.8 ou mais novo, e ele nao foi encontrado.
echo.
echo Vou abrir a pagina de download do Python.
echo Na instalacao, marque a caixa "Add python.exe to PATH".
echo Depois de instalar, rode este arquivo de novo.
echo.
start "" "https://www.python.org/downloads/windows/"
pause
goto end

:end
endlocal
