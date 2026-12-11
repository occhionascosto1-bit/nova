#!/bin/bash
# Installatore di Nova per Mac e Linux. Installa Ollama, il modello giusto per la RAM, e Nova.
set -e
RAM="${NOVA_RAM:-16}"
case "$RAM" in
  8)   MODELLO="llama3.2:3b" ;;
  16)  MODELLO="qwen2.5:7b" ;;
  32)  MODELLO="qwen2.5:14b" ;;
  64)  MODELLO="qwen2.5:32b" ;;
  128) MODELLO="qwen2.5:72b" ;;
  *)   MODELLO="qwen2.5:7b" ;;
esac
DIR="$HOME/.nova"
mkdir -p "$DIR/data"
echo "✦ Installo Nova — modello $MODELLO (per ${RAM} GB di RAM)"

# 1) Ollama
if ! command -v ollama >/dev/null 2>&1; then
  echo "→ Installo Ollama (il motore di Nova)..."
  if [ "$(uname)" = "Darwin" ]; then
    if command -v brew >/dev/null 2>&1; then brew install ollama || true
    else echo "⚠️  Scarica Ollama da https://ollama.com/download , aprilo una volta, poi rilancia questo comando."; exit 1; fi
  else
    curl -fsSL https://ollama.com/install.sh | sh
  fi
fi
# avvia Ollama in sottofondo se non gira
if ! curl -s http://127.0.0.1:11434/api/tags >/dev/null 2>&1; then
  (ollama serve >/dev/null 2>&1 &) ; sleep 3
fi

# 2) Modelli (quello scelto + uno piccolo per le risposte veloci)
echo "→ Scarico il modello $MODELLO (può metterci un po', è grande)..."
ollama pull "$MODELLO"
ollama pull llama3.2:3b || true

# 3) Python
PY="$(command -v python3 || true)"
if [ -z "$PY" ]; then
  echo "⚠️  Serve Python 3. Su Mac: installa i 'Command Line Tools' con  xcode-select --install"
  echo "    Su Linux:  sudo apt install -y python3"
  exit 1
fi

# 4) Nova
echo "→ Scarico Nova..."
curl -fsSL "https://occhionascosto1-bit.github.io/nova/nova-chat.py" -o "$DIR/nova-chat.py"

# 5) Avvio
echo "✦ Avvio Nova..."
cd "$DIR"
NOVA_BASE="$DIR" NOVA_MODELLO="$MODELLO" nohup "$PY" nova-chat.py >"$DIR/nova.log" 2>&1 &
sleep 2
URL="http://127.0.0.1:8091"
( command -v open >/dev/null 2>&1 && open "$URL" ) || ( command -v xdg-open >/dev/null 2>&1 && xdg-open "$URL" ) || true
echo ""
echo "✅ Nova è pronta! Aprila qui:  $URL"
echo "   (La prima volta ti chiede il nome e ti crea un codice per entrare.)"
