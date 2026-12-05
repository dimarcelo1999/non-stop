#!/bin/bash
# Iniciador do Padel Manager para macOS

cd "$(dirname "$0")"

echo "A iniciar o Padel Manager..."

if [ ! -d ".venv" ]; then
    echo "Ambiente Python não encontrado. A criar..."
    python3 -m venv .venv || {
        echo "Não foi possível criar o ambiente Python."
        read -p "Carrega Enter para fechar..."
        exit 1
    }
fi

source .venv/bin/activate

if [ -f "requirements.txt" ]; then
    python -m pip install -r requirements.txt
fi

# Abre o navegador após alguns segundos
(sleep 2; open "http://127.0.0.1:8000") &

python -m uvicorn app.main:app --host 0.0.0.0 --port 8000

echo ""
echo "O Padel Manager foi encerrado."
read -p "Carrega Enter para fechar esta janela..."
