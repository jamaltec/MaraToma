#!/bin/sh
# Maratoma: liga o servidor no macOS ou Linux.
# Uso: sh iniciar.sh   (opções extras vão para o servidor, ex.: sh iniciar.sh --port 9000)
cd "$(dirname "$0")" || exit 1

if [ ! -f server/app.py ]; then
  echo "Não achei server/app.py. Extraia o .zip inteiro e rode este arquivo de dentro da pasta."
  exit 1
fi

for cmd in python3 python; do
  if command -v "$cmd" >/dev/null 2>&1 && "$cmd" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' 2>/dev/null; then
    exec "$cmd" server/app.py "$@"
  fi
done

echo "O Maratoma precisa do Python 3.8 ou mais novo. Instale em https://www.python.org/downloads/"
exit 1
