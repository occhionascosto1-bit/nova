# Installatore di Nova per Windows. Riconosce la RAM, installa Ollama + il modello + Nova.
$ErrorActionPreference = "Stop"
$ramGB = [math]::Round((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory/1GB)
if     ($ramGB -ge 128){ $modello = "qwen2.5:72b" }
elseif ($ramGB -ge 64) { $modello = "qwen2.5:32b" }
elseif ($ramGB -ge 32) { $modello = "qwen2.5:14b" }
elseif ($ramGB -ge 12) { $modello = "qwen2.5:7b" }
else                   { $modello = "llama3.2:3b" }
$dir = "$env:USERPROFILE\.nova"
New-Item -ItemType Directory -Force -Path "$dir\data" | Out-Null
Write-Host "Nova - installo il modello $modello (per $ramGB GB di RAM)"

# 1) Ollama
if (-not (Get-Command ollama -ErrorAction SilentlyContinue)) {
  Write-Host "-> Installo Ollama..."
  try { winget install --id Ollama.Ollama -e --accept-source-agreements --accept-package-agreements }
  catch { Write-Host "Scarica Ollama da https://ollama.com/download , installalo e rilancia."; exit 1 }
}
Start-Process -WindowStyle Hidden ollama -ArgumentList "serve" -ErrorAction SilentlyContinue
Start-Sleep -Seconds 3

# 2) Modelli
Write-Host "-> Scarico il modello $modello (puo' metterci un po')..."
ollama pull $modello
ollama pull llama3.2:3b

# 3) Python
$py = (Get-Command python -ErrorAction SilentlyContinue)
if (-not $py) { $py = (Get-Command python3 -ErrorAction SilentlyContinue) }
if (-not $py) { Write-Host "Serve Python 3: installalo da https://www.python.org/downloads/ (spunta 'Add to PATH') e rilancia."; exit 1 }

# 4) Nova
Write-Host "-> Scarico Nova..."
Invoke-WebRequest "https://occhionascosto1-bit.github.io/nova/nova-chat.py" -OutFile "$dir\nova-chat.py"

# 5) Avvio
Write-Host "Nova - avvio..."
$env:NOVA_BASE = $dir
$env:NOVA_MODELLO = $modello
Start-Process -WindowStyle Hidden $py.Source -ArgumentList "$dir\nova-chat.py"
Start-Sleep -Seconds 2
Start-Process "http://127.0.0.1:8091"
Write-Host "Nova e' pronta! Si apre su http://127.0.0.1:8091 (la prima volta ti chiede il nome e crea un codice)."
