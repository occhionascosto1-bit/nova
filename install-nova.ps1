# Installatore di Nova per Windows.
# Mette: Ollama (il motore), il modello giusto per la RAM, Nova (che parte da sola all'accensione)
# e l'app "Nova" con la sua icona (Start e Desktop), che si apre in una finestra sua.
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"
$sito = "https://occhionascosto1-bit.github.io/nova"
$ramGB = [math]::Round((Get-CimInstance Win32_ComputerSystem).TotalPhysicalMemory/1GB)
if     ($ramGB -ge 120){ $modello = "qwen2.5:72b" }
elseif ($ramGB -ge 60) { $modello = "qwen2.5:32b" }
elseif ($ramGB -ge 30) { $modello = "qwen2.5:14b" }
elseif ($ramGB -ge 12) { $modello = "qwen2.5:7b" }
else                   { $modello = "llama3.2:3b" }
$dir = "$env:LOCALAPPDATA\Nova"
New-Item -ItemType Directory -Force -Path "$dir\data" | Out-Null
Write-Host ""
Write-Host "  * Installo Nova - cervello $modello (per $ramGB GB di RAM)" -ForegroundColor Yellow
Write-Host ""

function Aggiorna-Path { $env:Path = [Environment]::GetEnvironmentVariable("Path","Machine") + ";" + [Environment]::GetEnvironmentVariable("Path","User") }
function Ollama-Su { try { Invoke-RestMethod -TimeoutSec 2 http://127.0.0.1:11434/api/tags | Out-Null; $true } catch { $false } }

# ------------------------------------------------------------ 1) Ollama, il motore
if (-not (Ollama-Su)) {
  if (-not (Get-Command ollama -ErrorAction SilentlyContinue)) {
    Write-Host "-> Installo Ollama (il motore di Nova)..."
    try { winget install --id Ollama.Ollama -e --silent --accept-source-agreements --accept-package-agreements | Out-Null }
    catch { Write-Host "Scarica Ollama da https://ollama.com/download , installalo e rilancia."; return }
    Aggiorna-Path
  }
  $o = Get-Command ollama -ErrorAction SilentlyContinue
  if ($o) { Start-Process -WindowStyle Hidden $o.Source -ArgumentList "serve" }
  Write-Host -NoNewline "-> Aspetto che il motore parta"
  for ($i=0; $i -lt 60 -and -not (Ollama-Su); $i++) { Write-Host -NoNewline "."; Start-Sleep 2 }
  Write-Host ""
}
if (-not (Ollama-Su)) { Write-Host "Il motore (Ollama) non parte: aprilo una volta dal menu Start e rilancia."; return }

# ------------------------------------------------------------ 2) il cervello
foreach ($m in @($modello, "llama3.2:3b")) {
  Write-Host "-> Scarico il cervello $m (puo' volerci un po')..."
  & (Get-Command ollama).Source pull $m
}

# ------------------------------------------------------------ 3) Python
$py = Get-Command python -ErrorAction SilentlyContinue
if ($py -and $py.Source -like "*WindowsApps*") { $py = $null }   # quello finto del Microsoft Store
if (-not $py) {
  Write-Host "-> Installo Python..."
  try { winget install --id Python.Python.3.12 -e --silent --accept-source-agreements --accept-package-agreements | Out-Null } catch {}
  Aggiorna-Path
  $py = Get-Command python -ErrorAction SilentlyContinue
}
if (-not $py) { Write-Host "Serve Python 3: installalo da https://www.python.org/downloads/ (spunta 'Add to PATH') e rilancia."; return }
$pyw = Join-Path (Split-Path $py.Source) "pythonw.exe"
if (-not (Test-Path $pyw)) { $pyw = $py.Source }

# ------------------------------------------------------------ 4) Nova
Write-Host "-> Scarico Nova..."
foreach ($f in @("nova-chat.py", "nova-ui.html", "nova.ico")) { Invoke-WebRequest "$sito/$f" -OutFile "$dir\$f" }
Invoke-WebRequest "$sito/nova-icon.png" -OutFile "$dir\data\nova-icon.png"
Invoke-WebRequest "$sito/nova-icon-192.png" -OutFile "$dir\data\nova-icon-192.png"
@{ NOVA_MODO = "locale"; NOVA_BASE = $dir; NOVA_MODELLO = $modello } | ConvertTo-Json | Set-Content -Encoding UTF8 "$dir\nova-config.json"

# ------------------------------------------------------------ 5) parte da sola + app con icona
$sh = New-Object -ComObject WScript.Shell
function Collegamento($dove, $prog, $arg, $icona) {
  $l = $sh.CreateShortcut($dove); $l.TargetPath = $prog; $l.Arguments = $arg; $l.WorkingDirectory = $dir
  if ($icona) { $l.IconLocation = $icona }; $l.Save()
}
$avvio = [Environment]::GetFolderPath("Startup")
Collegamento "$avvio\Nova (motore).lnk" $pyw "`"$dir\nova-chat.py`"" $null
Get-Process pythonw, python -ErrorAction SilentlyContinue | Where-Object { $_.Path -and (Get-CimInstance Win32_Process -Filter "ProcessId=$($_.Id)").CommandLine -like "*nova-chat.py*" } | Stop-Process -Force -ErrorAction SilentlyContinue
Start-Process -WindowStyle Hidden $pyw -ArgumentList "`"$dir\nova-chat.py`"" -WorkingDirectory $dir

$edge = @("${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe", "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe",
          "$env:ProgramFiles\Google\Chrome\Application\chrome.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
$menu = [Environment]::GetFolderPath("Programs"); $desk = [Environment]::GetFolderPath("Desktop")
if ($edge) {
  foreach ($d in @("$menu\Nova.lnk", "$desk\Nova.lnk")) { Collegamento $d $edge "--app=http://127.0.0.1:8091" "$dir\nova.ico" }
} else {
  foreach ($d in @("$menu\Nova.url", "$desk\Nova.url")) { "[InternetShortcut]`r`nURL=http://127.0.0.1:8091`r`nIconFile=$dir\nova.ico`r`nIconIndex=0" | Set-Content $d }
}
Start-Sleep 3
if ($edge) { Start-Process $edge -ArgumentList "--app=http://127.0.0.1:8091" } else { Start-Process "http://127.0.0.1:8091" }

Write-Host ""
Write-Host "  Nova e' pronta! La trovi sul Desktop e nel menu Start (icona Nova)." -ForegroundColor Green
Write-Host "  La prima volta crei il tuo account: con il codice entri anche dal telefono."
Write-Host ""
