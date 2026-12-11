#!/bin/bash
# Installatore di Nova per Mac e Linux.
# Mette: Ollama (il motore), il modello giusto per la RAM, Nova (che parte da sola all'accensione)
# e l'app "Nova" con la sua icona.
set -e
SITO="https://occhionascosto1-bit.github.io/nova"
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
OS="$(uname)"
echo ""
echo "  ✦ Installo Nova — cervello $MODELLO (per ${RAM} GB di RAM)"
echo ""

# ---------------------------------------------------------------- 1) Ollama, il motore
ollama_su(){ curl -s --max-time 2 http://127.0.0.1:11434/api/tags >/dev/null 2>&1; }
if ! ollama_su; then
  if [ "$OS" = "Darwin" ]; then
    if [ ! -d /Applications/Ollama.app ] && [ ! -d "$HOME/Applications/Ollama.app" ]; then
      echo "→ Scarico Ollama (il motore di Nova)…"
      T="$(mktemp -d)"
      curl -fsSL -o "$T/o.zip" https://ollama.com/download/Ollama-darwin.zip
      ditto -x -k "$T/o.zip" "$T"
      DEST=/Applications; [ -w /Applications ] || { DEST="$HOME/Applications"; mkdir -p "$DEST"; }
      mv "$T/Ollama.app" "$DEST/" ; rm -rf "$T"
    fi
    open -g -a Ollama 2>/dev/null || open -g "$HOME/Applications/Ollama.app"
  else
    command -v ollama >/dev/null 2>&1 || { echo "→ Installo Ollama (ti chiede la password del PC)…"; curl -fsSL https://ollama.com/install.sh | sh; }
    (ollama serve >/dev/null 2>&1 &)
  fi
  echo -n "→ Aspetto che il motore parta"
  for i in $(seq 1 60); do ollama_su && break; echo -n "."; sleep 2; done; echo ""
fi
ollama_su || { echo "⚠️  Il motore (Ollama) non parte. Aprilo una volta a mano e rilancia questo comando."; exit 1; }

# ---------------------------------------------------------------- 2) il cervello
scarica(){ # scarico un modello mostrando a che punto sono
  curl -sN http://127.0.0.1:11434/api/pull -d "{\"name\":\"$1\"}" | while read -r riga; do
    p=$(echo "$riga" | sed -n 's/.*"completed":\([0-9]*\).*"total":\([0-9]*\).*/\1 \2/p; s/.*"total":\([0-9]*\).*"completed":\([0-9]*\).*/\2 \1/p' | head -1)
    [ -n "$p" ] && set -- $p && [ "$2" -gt 0 ] && printf "\r   %s: %3d%%  " "$MOD" $(( $1 * 100 / $2 ))
  done; echo ""
}
for MOD in "$MODELLO" llama3.2:3b; do echo "→ Scarico il cervello $MOD (può volerci un po')…"; scarica "$MOD"; done

# ---------------------------------------------------------------- 3) Python
PY="$(command -v python3 || true)"
if [ -z "$PY" ] || ! "$PY" -c 'import sys; sys.exit(0 if sys.version_info>=(3,8) else 1)' 2>/dev/null; then
  if [ "$OS" = "Darwin" ]; then echo "⚠️  Serve Python 3: si apre l'installazione degli strumenti Apple. Finita quella, rilancia il comando."; xcode-select --install 2>/dev/null || true
  else echo "⚠️  Serve Python 3:  sudo apt install -y python3   (poi rilancia il comando)"; fi
  exit 1
fi

# ---------------------------------------------------------------- 4) Nova
echo "→ Scarico Nova…"
for f in nova-chat.py nova-ui.html; do curl -fsSL "$SITO/$f" -o "$DIR/$f"; done
curl -fsSL "$SITO/nova-icon.png" -o "$DIR/data/nova-icon.png"
curl -fsSL "$SITO/nova-icon-192.png" -o "$DIR/data/nova-icon-192.png"
cat > "$DIR/nova-config.json" <<EOF
{"NOVA_MODO": "locale", "NOVA_BASE": "$DIR", "NOVA_MODELLO": "$MODELLO"}
EOF

# ---------------------------------------------------------------- 5) parte da sola all'accensione + app
if [ "$OS" = "Darwin" ]; then
  PL="$HOME/Library/LaunchAgents/com.nova.server.plist"
  mkdir -p "$(dirname "$PL")"
  cat > "$PL" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
 <key>Label</key><string>com.nova.server</string>
 <key>ProgramArguments</key><array><string>$PY</string><string>$DIR/nova-chat.py</string></array>
 <key>WorkingDirectory</key><string>$DIR</string>
 <key>RunAtLoad</key><true/><key>KeepAlive</key><true/>
 <key>StandardOutPath</key><string>$DIR/nova.log</string><key>StandardErrorPath</key><string>$DIR/nova.log</string>
</dict></plist>
EOF
  launchctl unload "$PL" 2>/dev/null || true
  launchctl load "$PL"
  echo "→ Installo l'app Nova…"
  T="$(mktemp -d)"; curl -fsSL -o "$T/n.zip" "$SITO/Nova-mac.zip"; ditto -x -k "$T/n.zip" "$T"
  mkdir -p "$HOME/Applications"; rm -rf "$HOME/Applications/Nova.app"; mv "$T/Nova.app" "$HOME/Applications/"; rm -rf "$T"
  sleep 2; open "$HOME/Applications/Nova.app"
  DOVE="nella cartella Applicazioni (e nel Launchpad). Premi ⌥ Spazio per aprirla da ovunque."
else
  # avvio automatico (systemd dell'utente, oppure "autostart" del desktop)
  if command -v systemctl >/dev/null 2>&1 && systemctl --user show-environment >/dev/null 2>&1; then
    mkdir -p "$HOME/.config/systemd/user"
    cat > "$HOME/.config/systemd/user/nova.service" <<EOF
[Unit]
Description=Nova
[Service]
ExecStart=$PY $DIR/nova-chat.py
WorkingDirectory=$DIR
Restart=always
[Install]
WantedBy=default.target
EOF
    systemctl --user daemon-reload; systemctl --user enable --now nova.service
  else
    mkdir -p "$HOME/.config/autostart"
    printf '[Desktop Entry]\nType=Application\nName=Nova (motore)\nExec=%s %s/nova-chat.py\nNoDisplay=true\n' "$PY" "$DIR" > "$HOME/.config/autostart/nova-server.desktop"
    (cd "$DIR" && nohup "$PY" nova-chat.py >"$DIR/nova.log" 2>&1 &)
  fi
  # app con la sua finestra (senza barre del browser)
  BR=""; for b in google-chrome chromium chromium-browser brave-browser microsoft-edge; do command -v $b >/dev/null 2>&1 && { BR=$b; break; }; done
  ESEGUI="xdg-open http://127.0.0.1:8091"; [ -n "$BR" ] && ESEGUI="$BR --app=http://127.0.0.1:8091 --class=Nova"
  mkdir -p "$HOME/.local/share/applications"
  cat > "$HOME/.local/share/applications/nova.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Nova
Comment=La tua AI personale
Exec=$ESEGUI
Icon=$DIR/data/nova-icon.png
Categories=Utility;Office;
StartupWMClass=Nova
EOF
  cp "$HOME/.local/share/applications/nova.desktop" "$HOME/Desktop/" 2>/dev/null && chmod +x "$HOME/Desktop/nova.desktop" 2>/dev/null || true
  sleep 2; (sh -c "$ESEGUI" >/dev/null 2>&1 &)
  DOVE="nel menu delle applicazioni (cerca \"Nova\")."
fi

echo ""
echo "  ✅ Nova è pronta! La trovi $DOVE"
echo "     La prima volta crei il tuo account: con il codice entri anche dal telefono."
echo ""
