#!/usr/bin/env python3
# Nova Chat - assistente locale (Ollama) con "mani" e permessi, protetto da password.
# Gira sul Mac. Esposto fuori casa via Tailscale Funnel (HTTPS).
import json, os, re, html, time, secrets, subprocess, urllib.request, urllib.error, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

OLLAMA = "http://localhost:11434/api/chat"
MODELLO = "qwen2.5:7b"
MODELLO_VISTA = "llava:7b"   # modello che "vede" le foto (supportato da questo Ollama)
# Modelli scelti dall'utente in chat. Ultra (70B distribuito) non e' ancora acceso: ripiega sul locale.
MODELLI = {
    "veloce":  "llama3.2:3b",                                   # piccolo e rapido
    "pensa":   os.environ.get("NOVA_MODELLO") or "qwen2.5:7b",  # equilibrato (scelto in base alla RAM)
    "ragiona": "deepseek-r1:7b",                                # ragiona passo passo, poi risponde
    "ultra":   "qwen2.5:7b",                                    # 72B via cluster llama.cpp RPC
}
MODO_DEFAULT = "pensa"
# --- Nova Ultra (72B distribuito sui PC degli amici, via cluster llama.cpp RPC) ---
ULTRA_URL = "http://127.0.0.1:11435"   # llama-server del cluster 72B
ULTRA_MAX_SECONDI = 3 * 3600           # massimo 3 ore di fila
ULTRA_PAUSA = 3600                     # poi 1 ora di pausa
ULTRA_MAX_TOKEN = 150000               # oppure dopo tanti token -> pausa
# Cartella base: sul Mac di Kevin e' ~/LinuxBox; su un PC dove Nova e' installata
# da sola (installatore) si passa NOVA_BASE (es. ~/.nova), cosi' Nova gira ovunque.
BASE = os.environ.get("NOVA_BASE") or os.path.expanduser("~/LinuxBox")
os.makedirs(os.path.join(BASE, "data"), exist_ok=True)
ULTRA_STATO = os.path.join(BASE, "data", "nova-ultra-stato.json")
PASS_FILE = os.path.join(BASE, "data", "nova-chat-pass.txt")
CHATS_FILE = os.path.join(BASE, "data", "nova-chat-chats.json")
ICON_FILE = os.path.join(BASE, "data", "nova-icon.png")
ICON192 = os.path.join(BASE, "data", "nova-icon-192.png")
PROFILO_FILE = os.path.join(BASE, "data", "nova-profilo.json")
MANIFEST = json.dumps({
    "id": "/", "name": "Nova", "short_name": "Nova", "description": "La tua AI personale",
    "start_url": "/", "scope": "/", "display": "standalone", "orientation": "portrait",
    "background_color": "#262624", "theme_color": "#262624",
    "icons": [
        {"src": "/icona192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
        {"src": "/icona.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
        {"src": "/icona.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
    ],
})
# service worker: serve per far installare Nova come app (Android/computer)
SW_JS = """
const CACHE='nova-v1';
self.addEventListener('install',e=>{self.skipWaiting();});
self.addEventListener('activate',e=>{e.waitUntil(self.clients.claim());});
self.addEventListener('fetch',e=>{
  if(e.request.method!=='GET') return;
  e.respondWith(fetch(e.request).catch(()=>new Response(
    '<meta name=viewport content=\"width=device-width\"><body style=\"background:#262624;color:#eee;font-family:sans-serif;text-align:center;padding-top:30vh\"><h2>✦ Nova</h2><p>Sei offline. Riprova quando torna internet.</p>',
    {headers:{'content-type':'text/html; charset=utf-8'}})));
});
"""


def leggi_chats():
    try:
        with open(CHATS_FILE) as f:
            d = json.load(f)
        return d if isinstance(d, list) else []
    except Exception:
        return []


def scrivi_chats(ch):
    tmp = CHATS_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(ch, f)
    os.replace(tmp, CHATS_FILE)

os.makedirs(os.path.dirname(PASS_FILE), exist_ok=True)


def leggi_profilo():
    try:
        with open(PROFILO_FILE) as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def scrivi_profilo(p):
    tmp = PROFILO_FILE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(p, f)
    os.replace(tmp, PROFILO_FILE)


if not os.path.exists(PASS_FILE):
    with open(PASS_FILE, "w") as f:
        f.write(secrets.token_urlsafe(24))
    os.chmod(PASS_FILE, 0o600)
with open(PASS_FILE) as f:
    PASSWORD = f.read().strip()

def _nome_utente():
    try:
        return leggi_profilo().get("nome") or "il tuo utente"
    except Exception:
        return "il tuo utente"


def sistema():
    # Prompt di sistema, col nome di chi usa Nova (così va bene anche per chi la installa).
    nome = _nome_utente()
    return {"role": "system", "content": (
        "Ti chiami Nova, assistente personale di " + nome + ". Giri sul suo computer. "
        "Rispondi sempre in italiano, frasi semplici.\n"
        "Se " + nome + " allega una FOTO, tu la vedi: descrivila o rispondi alla sua domanda sulla foto.\n"
        "Se non sai qualcosa con certezza (fatti recenti, notizie, dati, prezzi, persone), NON inventare: "
        "scrivi SOLO una riga che inizia con:\nCERCA> cosa cercare\n"
        "Riceverai i risultati dal web (un messaggio che inizia con [WEB]) e poi darai una risposta corretta basata su quelli.\n"
        "Hai le MANI: puoi eseguire comandi nel terminale del computer. "
        "Puoi anche leggere pagine web con comandi tipo: curl -s 'https://...'\n"
        "Quando serve eseguire un comando, rispondi SOLO con una riga che inizia con:\n"
        "ESEGUI> comando\n"
        "Niente altro testo su quella riga. " + nome + " vedrà il comando e deciderà se permetterlo. "
        "Dopo l'esecuzione riceverai l'output (come messaggio che inizia con [OUTPUT]) e potrai continuare. "
        "Un comando alla volta. Se non serve eseguire niente, rispondi a parole."
    )}


SISTEMA_VISTA = {
    "role": "system",
    "content": (
        "Ti chiami Nova. Ti arriva una foto. "
        "Guarda la foto e descrivi quello che vedi, oppure rispondi alla domanda sulla foto. "
        "Rispondi in italiano, con frasi semplici."
    ),
}

PAGINA = r"""<!doctype html><html lang="it"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=1, viewport-fit=cover">
<title>Nova</title>
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<meta name="apple-mobile-web-app-title" content="Nova">
<meta name="mobile-web-app-capable" content="yes">
<meta name="theme-color" content="#262624">
<link rel="apple-touch-icon" href="/icona.png">
<link rel="icon" href="/icona.png">
<link rel="manifest" href="/manifest.json">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700;800&display=swap" rel="stylesheet">
<style>
 *{box-sizing:border-box}
 :root{--bg:#262624;--side:#1b1a18;--panel:#302f2c;--panel2:#3b3936;--line:#3a3733;--text:#f3f0ea;--muted:#938d83;--accent:#d97757;--accent2:#c25c3c;--ubub:#36342f}
 html,body{height:100%}
 body{margin:0;font-family:'Inter',-apple-system,system-ui,"Segoe UI",Roboto,sans-serif;background:var(--bg);color:var(--text);font-size:15px;-webkit-font-smoothing:antialiased;letter-spacing:-.01em}
 header{padding:13px 18px;background:transparent;font-weight:600;font-size:15px;position:sticky;top:0;z-index:5;display:flex;align-items:center;gap:12px;border-bottom:1px solid var(--line)}
 header .sp{flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
 header button{background:var(--panel);color:var(--text);padding:6px 12px;font-size:16px;border-radius:10px;border:1px solid var(--line);font-weight:500;cursor:pointer}
 /* area chat */
 #chat{padding:24px 16px 150px;overflow-y:auto}
 .m{max-width:92%;margin:20px 0;white-space:pre-wrap;line-height:1.62;word-break:break-word}
 .u{background:var(--ubub);border:1px solid var(--line);color:var(--text);margin-left:auto;max-width:76%;padding:12px 16px;border-radius:19px;border-bottom-right-radius:6px}
 .n{background:transparent;padding-left:34px;position:relative}
 .n::before{content:"✦";position:absolute;left:4px;top:1px;color:var(--accent);font-size:16px;font-weight:700}
 .sys{background:#2a2b22;border:1px solid #42412f;font-size:13.5px;color:#d9e0c8;max-width:92%;padding:10px 14px;border-radius:12px}
 .pensa{opacity:.55;font-style:italic}
 .card{background:#2d2621;border:1px solid #5c472f;border-radius:16px;margin:16px 0;padding:16px;max-width:92%}
 .card b{display:block;margin-bottom:8px}
 .cmd{background:#15140f;color:#9fe39f;padding:11px 13px;border-radius:10px;font-family:ui-monospace,Menlo,monospace;font-size:13.5px;white-space:pre-wrap;word-break:break-word}
 .bott{display:flex;gap:8px;margin-top:12px}
 .bott button{flex:1}
 .m img{max-width:240px;border-radius:12px;margin-top:8px;display:block}
 /* riquadro di scrittura (composer) */
 .barra{position:fixed;bottom:0;left:0;right:0;padding:12px 16px 20px;background:linear-gradient(to top,var(--bg) 72%,transparent)}
 .composer{max-width:720px;margin:0 auto;background:var(--panel);border:1px solid var(--line);border-radius:24px;padding:8px 10px 8px;box-shadow:0 6px 28px rgba(0,0,0,.28)}
 .composer textarea{width:100%;resize:none;border:0;background:transparent;color:var(--text);padding:9px 10px 2px;font-size:15.5px;max-height:170px;font-family:inherit;line-height:1.5}
 .composer textarea:focus{outline:none}
 .riga{display:flex;align-items:center;gap:6px;padding:2px 2px 0}
 .riga .sep{flex:1}
 #anteprima{display:none;align-items:center;gap:10px;padding:8px 6px 6px}
 #anteprima img{height:58px;border-radius:10px;border:1px solid var(--line)}
 #graffa{background:transparent;color:var(--muted);padding:7px 10px;font-size:19px;border:0;border-radius:11px;cursor:pointer}
 #graffa:hover{background:var(--panel2);color:var(--text)}
 #modo{background:var(--panel2);color:var(--text);border:1px solid var(--line);border-radius:10px;padding:6px 8px;font-size:13px;font-family:inherit;cursor:pointer;outline:none}
 #b{background:var(--accent);color:#fff;border:0;border-radius:50%;width:38px;height:38px;font-size:19px;line-height:1;display:flex;align-items:center;justify-content:center;padding:0;cursor:pointer}
 #b:hover{background:var(--accent2)}
 #b:disabled{opacity:.4;cursor:default}
 /* bottoni generici (login, card) */
 button{background:var(--accent);color:#fff;border:0;border-radius:12px;padding:11px 18px;font-size:15px;font-weight:600;cursor:pointer;font-family:inherit}
 button:hover{background:var(--accent2)}
 button.no{background:#3a2a2a;color:#ffb4a8}
 button:disabled{opacity:.5;cursor:default}
 /* login */
 #login,#setup{position:fixed;inset:0;background:var(--bg);display:flex;flex-direction:column;justify-content:center;align-items:center;gap:14px;padding:24px;z-index:20}
 #setup{display:none}
 #login .logo,#setup .logo{font-size:30px;font-weight:800;letter-spacing:-.02em}
 #login .logo span,#setup .logo span{color:var(--accent)}
 #login input,#setup input{font-size:15px;padding:12px;border-radius:12px;border:1px solid var(--line);background:var(--panel);color:#fff;width:100%;max-width:320px}
 .err{color:#ffb4a8;font-size:14px;min-height:18px}
 #setupOut{font-size:15px;text-align:center;max-width:340px}
 #setupOut .codice{font-size:28px;font-weight:800;color:var(--accent);margin:10px 0;word-break:break-all}
 /* barra laterale delle chat */
 #vel{position:fixed;inset:0;background:rgba(0,0,0,.5);z-index:14;display:none}
 #menu{position:fixed;top:0;left:0;bottom:0;width:82%;max-width:320px;background:var(--side);z-index:15;transform:translateX(-100%);transition:.2s;display:flex;flex-direction:column}
 #menu.ap{transform:none} #vel.ap{display:block}
 #menu .brand{padding:20px 18px 12px;font-size:21px;font-weight:800;letter-spacing:-.02em;display:flex;align-items:center;gap:8px}
 #menu .brand span{color:var(--accent)}
 #menu h3{margin:0;padding:16px 18px 8px;font-size:11.5px;letter-spacing:.06em;text-transform:uppercase;color:var(--muted)}
 #lista{flex:1;overflow:auto;padding:4px 8px}
 .ch{display:flex;align-items:center;gap:8px;padding:9px 11px;border-radius:10px;cursor:pointer;margin:1px 0}
 .ch:hover{background:var(--panel)}
 .ch.on{background:var(--panel2)}
 .ch .tit{flex:1;font-size:14px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
 .ch .del{background:none;border:0;color:var(--muted);padding:4px 7px;font-size:14px;border-radius:7px}
 .ch .del:hover{color:var(--accent);background:none}
 #menu button{font-weight:600}
 #nuova{margin:4px 14px 8px;padding:11px;background:var(--accent);border-radius:12px}
 .azzera{margin:6px 14px 14px;padding:10px;background:var(--panel);border:1px solid var(--line);color:var(--muted);font-size:13.5px}
 .azzera:hover{background:var(--panel2)}
 /* rifiniture belle */
 @keyframes entra{from{opacity:0;transform:translateY(8px)}to{opacity:1;transform:none}}
 .composer{transition:border-color .2s,box-shadow .2s}
 .composer:focus-within{border-color:var(--accent);box-shadow:0 8px 30px rgba(0,0,0,.3),0 0 0 1px var(--accent)}
 #chat::-webkit-scrollbar{width:11px}
 #chat::-webkit-scrollbar-thumb{background:var(--line);border-radius:7px;border:3px solid var(--bg)}
 #chat::-webkit-scrollbar-thumb:hover{background:var(--muted)}
 .benvenuto{text-align:center;margin:16vh auto 0;max-width:420px;animation:entra .5s ease}
 .benvenuto .big{font-size:30px;font-weight:800;color:var(--text);letter-spacing:-.02em}
 .benvenuto .big span{color:var(--accent)}
 .benvenuto .pic{font-size:15px;color:var(--muted);margin-top:10px}
 header button{transition:background .15s}
 .ch{transition:background .12s}
 /* pulsante + per allegare */
 #piu{background:var(--panel2);color:var(--text);width:32px;height:32px;border-radius:50%;border:1px solid var(--line);font-size:21px;line-height:1;display:flex;align-items:center;justify-content:center;padding:0;cursor:pointer}
 #piu:hover{background:var(--line)}
 /* tre puntini che saltano + stima tempo */
 .scrivendo{display:flex;align-items:center;gap:12px;padding-left:34px}
 .punti{display:inline-flex;gap:5px}
 .punti i{width:7px;height:7px;border-radius:50%;background:var(--accent);animation:salta 1s infinite ease-in-out}
 .punti i:nth-child(2){animation-delay:.16s}
 .punti i:nth-child(3){animation-delay:.32s}
 @keyframes salta{0%,80%,100%{transform:translateY(0);opacity:.45}40%{transform:translateY(-7px);opacity:1}}
 .stima{color:var(--muted);font-size:13px}
 /* impostazioni */
 #imp{position:fixed;inset:0;background:rgba(0,0,0,.55);z-index:25;display:none;align-items:center;justify-content:center;padding:20px}
 #imp.ap{display:flex}
 #imp .box{background:var(--panel);border:1px solid var(--line);border-radius:18px;max-width:430px;width:100%;padding:22px;max-height:86vh;overflow:auto}
 #imp h2{margin:0 0 6px;font-size:19px}
 #imp .sub{color:var(--muted);font-size:13px;margin:16px 0 6px}
 #imp .riga2{display:flex;align-items:center;justify-content:space-between;gap:10px;margin:10px 0}
 .segmenti{display:flex;gap:6px}
 .segmenti button{background:var(--panel2);border:1px solid var(--line);color:var(--text);padding:8px 12px;font-size:13px;font-weight:600}
 .segmenti button.sel{background:var(--accent);color:#fff;border-color:var(--accent)}
 .sbarra{height:10px;background:var(--panel2);border-radius:6px;overflow:hidden;margin-top:6px}
 .sbarra>i{display:block;height:100%;background:var(--accent);width:0%;transition:.4s}
 .etich{font-size:12.5px;color:var(--muted);display:flex;justify-content:space-between;margin-top:10px}
 /* menu tasto destro / tieni premuto */
 #ctx{position:fixed;z-index:30;background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:5px;display:none;box-shadow:0 10px 30px rgba(0,0,0,.4)}
 #ctx button{display:block;width:100%;background:none;color:var(--text);text-align:left;padding:9px 16px;font-size:14px;font-weight:500;border-radius:7px}
 #ctx button:hover{background:var(--panel2)}
 /* tema chiaro */
 body.chiaro{--bg:#faf9f5;--side:#f1efe8;--panel:#ffffff;--panel2:#f0eee6;--line:#e4e1d8;--text:#2a2a27;--muted:#6f6b62;--ubub:#ece9e1}
 body.chiaro .cmd{background:#f3f1ea;color:#2f7d2f}
 body.chiaro #b,body.chiaro .segmenti button.sel{color:#fff}
 /* ---- stile COMPUTER: barra laterale sempre visibile (come Claude) ---- */
 @media(min-width:820px){
  body{display:grid;grid-template-columns:300px 1fr;grid-template-rows:auto 1fr auto;grid-template-areas:"side head" "side chat" "side barra";height:100vh}
  #menu{grid-area:side;position:static;transform:none;width:auto;max-width:none;border-right:1px solid var(--line)}
  header{grid-area:head}
  #chat{grid-area:chat;padding:28px calc((100% - 740px)/2) 28px}
  .barra{grid-area:barra;position:static;padding:10px 24px 22px;background:var(--bg)}
  #vel{display:none!important}
  .hamb{display:none!important}
 }
</style></head><body>
<div id="login">
 <div class="logo">✦ <span>Nova</span></div>
 <div style="opacity:.7">Inserisci il tuo codice</div>
 <input id="pw" type="password" placeholder="codice" autocomplete="off">
 <div style="display:flex;gap:8px;width:100%;max-width:320px">
  <button onclick="incollaPw()" style="flex:1;background:var(--panel);border:1px solid var(--line)">📋 Incolla</button>
  <button onclick="entra()" style="flex:1">Entra</button>
 </div>
 <div class="err" id="loginErr"></div>
</div>

<div id="setup">
 <div class="logo">✦ <span>Nova</span></div>
 <div style="opacity:.85">Ciao! Come ti chiami?</div>
 <input id="nome" placeholder="il tuo nome" autocomplete="off">
 <button onclick="creaCodice()" style="width:100%;max-width:320px">Crea il mio codice</button>
 <div id="setupOut"></div>
 <div class="err" id="setupErr"></div>
</div>

<div id="vel" onclick="menu(false)"></div>
<div id="menu">
 <div class="brand">✦ <span>Nova</span></div>
 <button id="nuova" onclick="nuovaChat()">+ Nuova chat</button>
 <h3>Le tue chat</h3>
 <div id="lista"></div>
 <button class="azzera" onclick="azzeraLocale()">🧹 Azzera e ricarica dal Mac</button>
</div>

<header>
 <button class="hamb" onclick="menu(true)">☰</button>
 <div class="sp" id="titolo">Nova</div>
 <button onclick="schermoIntero()" title="Schermo intero">⛶</button>
 <button onclick="apriImp()" title="Impostazioni">⚙️</button>
 <button onclick="nuovaChat()" title="Nuova chat">+</button>
</header>
<div id="chat"></div>
<div class="barra">
 <div class="composer">
  <div id="anteprima"></div>
  <textarea id="t" rows="1" placeholder="Scrivi a Nova…" enterkeyhint="send"></textarea>
  <div class="riga">
   <input id="file" type="file" accept="image/*" style="display:none">
   <button id="piu" onclick="document.getElementById('file').click()" title="Allega una foto">+</button>
   <select id="modo" title="Scegli come pensa Nova">
    <option value="veloce">⚡ Veloce</option>
    <option value="pensa" selected>💬 Pensa</option>
    <option value="ragiona">🧠 Ragiona</option>
    <option value="ultra">🌐 Ultra</option>
   </select>
   <div class="sep"></div>
   <button id="b" onclick="invia()" title="Invia">↑</button>
  </div>
 </div>
</div>

<div id="imp" onclick="if(event.target===this)chiudiImp()">
 <div class="box">
  <h2>Impostazioni</h2>
  <div class="sub">TEMA</div>
  <div class="riga2"><span>Aspetto</span>
   <div class="segmenti" id="segTema">
    <button data-t="scuro">Scuro</button>
    <button data-t="chiaro">Chiaro</button>
    <button data-t="auto">Auto</button>
   </div>
  </div>
  <div class="sub">APP</div>
  <div class="riga2"><span>Nova sul telefono / computer</span>
   <button id="btnInstalla" onclick="installaApp()" style="background:var(--accent);color:#fff;border:0;border-radius:10px;padding:9px 14px;font:600 14px inherit;cursor:pointer">📲 Installa app</button>
  </div>
  <div id="istrIOS" style="display:none;font-size:13.5px;color:var(--muted);margin:8px 0 4px;line-height:1.5">
   Su iPhone: tocca <b>Condividi</b> <span style="font-size:16px">⎋</span> in basso in Safari, poi <b>“Aggiungi alla schermata Home”</b>. Nova apparirà come un'app.
  </div>
  <div class="sub">NOVA ULTRA — LIMITI</div>
  <div id="ultraBox">
   <div class="etich"><span>Token usati</span><span id="utTok">—</span></div>
   <div class="sbarra"><i id="barTok"></i></div>
   <div class="etich"><span>Tempo di fila</span><span id="utTempo">—</span></div>
   <div class="sbarra"><i id="barTempo"></i></div>
   <div id="utMsg" style="font-size:13px;color:var(--muted);margin-top:12px"></div>
  </div>
  <div class="riga2" style="margin-top:22px"><span></span>
   <button onclick="chiudiImp()" style="background:var(--panel2);border:1px solid var(--line)">Chiudi</button></div>
 </div>
</div>
<div id="ctx"></div>

<script>
let pass=localStorage.getItem('novapass')||'';
if(location.search.indexOf('reset')>=0){ localStorage.removeItem('novachats'); localStorage.removeItem('novacur'); }
let chats=[]; try{ chats=JSON.parse(localStorage.getItem('novachats')||'[]'); if(!Array.isArray(chats)) chats=[]; }catch(e){ chats=[]; }
chats=chats.filter(c=>c&&c.id&&Array.isArray(c.storia));
let curId=localStorage.getItem('novacur')||'';
const chat=document.getElementById('chat'), t=document.getElementById('t'), b=document.getElementById('b');
const login=document.getElementById('login');

function salvaLocale(){ localStorage.setItem('novachats',JSON.stringify(chats)); localStorage.setItem('novacur',curId); }
function salva(){ salvaLocale(); if(pass) fetch('/chats/salva',{method:'POST',headers:{'content-type':'application/json','x-pass':pass},body:JSON.stringify({chats})}).catch(()=>{}); }
function fondi(locali, remote){
 const m={};
 for(const c of remote) m[c.id]=c;
 for(const c of locali){ const r=m[c.id]; if(!r || (c.storia||[]).length > (r.storia||[]).length) m[c.id]=c; }
 return Object.values(m);
}
async function caricaServer(){
 if(!pass || b.disabled) return;           // non mentre Nova sta rispondendo
 try{
  const r=await fetch('/chats/leggi',{method:'POST',headers:{'content-type':'application/json','x-pass':pass},body:'{}'});
  if(r.status===401){ login.style.display='flex'; document.getElementById('loginErr').textContent='password sbagliata'; return; }
  const j=await r.json();
  if(!Array.isArray(j.chats)) return;
  const fuso=fondi(chats, j.chats), sFuso=JSON.stringify(fuso);
  // se il server non ha tutto quello che ho io, glielo mando
  if(sFuso!==JSON.stringify(j.chats)) fetch('/chats/salva',{method:'POST',headers:{'content-type':'application/json','x-pass':pass},body:JSON.stringify({chats:fuso})}).catch(()=>{});
  // se è cambiato qualcosa rispetto a quello che vedo, aggiorno lo schermo
  if(sFuso!==JSON.stringify(chats)){
   chats=fuso;
   if(!chats.find(c=>c.id===curId)) curId=chats[0]?chats[0].id:'';
   // se guardo una chat vuota ma ce n'è una con contenuto, mostro quella
   const att=chats.find(c=>c.id===curId);
   if((!att || att.storia.length===0)){ const piena=chats.find(c=>c.storia.length>0); if(piena) curId=piena.id; }
   salvaLocale(); rendi(); rendiLista();
  }
 }catch(e){}
}
setInterval(caricaServer, 4000);           // sincronizza da sola ogni 4 secondi
function attiva(){ return chats.find(c=>c.id===curId); }
function nuovoId(){ return Date.now().toString(36)+Math.random().toString(36).slice(2,6); }
function assicuraChat(){ if(!attiva()){ const c={id:nuovoId(),titolo:'Nuova chat',storia:[]}; chats.unshift(c); curId=c.id; salva(); } }

async function incollaPw(){
 try{ const t=await navigator.clipboard.readText(); if(t){ document.getElementById('pw').value=t.trim(); entra(); } }
 catch(e){ document.getElementById('loginErr').textContent='tieni premuto sul campo e tocca Incolla'; }
}
function entra(){
 pass=document.getElementById('pw').value.trim();
 localStorage.setItem('novapass',pass);
 document.getElementById('loginErr').textContent='';
 login.style.display='none';
 caricaServer();
}
async function init(){
 try{
  const s=await (await fetch('/stato')).json();
  if(!s.configurato){ document.getElementById('setup').style.display='flex'; login.style.display='none'; return; }
 }catch(e){}
 document.getElementById('setup').style.display='none';
 login.style.display = pass ? 'none' : 'flex';
}
async function creaCodice(){
 const nome=document.getElementById('nome').value.trim();
 if(!nome){ document.getElementById('setupErr').textContent='scrivi il tuo nome'; return; }
 document.getElementById('setupErr').textContent='';
 try{
  const r=await fetch('/setup',{method:'POST',headers:{'content-type':'application/json'},body:JSON.stringify({nome})});
  const j=await r.json();
  if(j.code){
   pass=j.code; localStorage.setItem('novapass',pass);
   const out=document.getElementById('setupOut');
   out.innerHTML='Ciao '+(j.nome||'')+'! Questo è il tuo codice per entrare, anche dal telefono. Scrivilo da qualche parte:<div class="codice">'+j.code+'</div>';
   document.querySelector('#setup > button').style.display='none';
   document.getElementById('nome').style.display='none';
   const b2=document.createElement('button'); b2.textContent='Ho scritto il codice → Entra'; b2.style.width='100%'; b2.style.maxWidth='320px';
   b2.onclick=()=>{ document.getElementById('setup').style.display='none'; login.style.display='none'; caricaServer(); };
   out.appendChild(b2);
  } else {
   document.getElementById('setupErr').textContent = (j.errore==='gia_configurato') ? 'Nova è già configurata' : 'errore';
  }
 }catch(e){ document.getElementById('setupErr').textContent='errore di collegamento'; }
}
init();

function menu(ap){ document.getElementById('menu').classList.toggle('ap',ap); document.getElementById('vel').classList.toggle('ap',ap); if(ap) rendiLista(); }
function rendiLista(){
 const L=document.getElementById('lista');
 L.innerHTML = chats.length? '' : '<div style="padding:14px;opacity:.6">nessuna chat</div>';
 chats.forEach(c=>{
  const d=document.createElement('div'); d.className='ch'+(c.id===curId?' on':'');
  d.innerHTML='<div class="tit"></div><button class="del">🗑</button>';
  d.querySelector('.tit').textContent=c.titolo||'Nuova chat';
  d.querySelector('.tit').onclick=()=>{ curId=c.id; salva(); rendi(); menu(false); };
  d.querySelector('.del').onclick=(e)=>{ e.stopPropagation(); eliminaChat(c.id); };
  d.oncontextmenu=(e)=>{ e.preventDefault(); menuChat(e.clientX,e.clientY,c.id); };
  let tp=null;
  d.addEventListener('touchstart',(e)=>{ const to=e.touches[0]; tp=setTimeout(()=>menuChat(to.clientX,to.clientY,c.id),500); },{passive:true});
  d.addEventListener('touchend',()=>clearTimeout(tp));
  d.addEventListener('touchmove',()=>clearTimeout(tp));
  L.appendChild(d);
 });
}
function eliminaChat(id){
 if(!confirm('Eliminare questa chat?')) return;
 chats=chats.filter(c=>c.id!==id);
 if(curId===id) curId = chats[0] ? chats[0].id : '';
 salva(); assicuraChat(); rendi(); rendiLista();
}
function nuovaChat(){ const c={id:nuovoId(),titolo:'Nuova chat',storia:[]}; chats.unshift(c); curId=c.id; salva(); rendi(); menu(false); t.focus(); }
async function azzeraLocale(){
 localStorage.removeItem('novachats'); localStorage.removeItem('novacur');
 chats=[]; curId='';
 await caricaServer();      // riprende tutto dal Mac
 rendi(); rendiLista(); menu(false);
}

function bolla(testo,chi){const d=document.createElement('div');d.className='m '+chi;d.textContent=testo;chat.appendChild(d);window.scrollTo(0,9e9);return d;}
function rendi(){
 assicuraChat();
 const c=attiva();
 document.getElementById('titolo').textContent=c.titolo||'Nova';
 chat.innerHTML='';
 if(!c.storia.length){
  chat.innerHTML='<div class="benvenuto"><div class="big">Ciao, sono <span>Nova</span></div><div class="pic">Chiedimi quello che vuoi ✦</div></div>';
  rendiLista(); return;
 }
 for(const m of c.storia){
  if(m.role==='user'){ if(m.content.startsWith('[OUTPUT]')) bolla(m.content,'sys'); else if(m.content.startsWith('[')) bolla(m.content,'sys'); else { const d=bolla(m.content,'u'); if(m.img) aggImg(d,m.img); } }
  else { if(m.content.startsWith('ESEGUI>')) bolla('⚙️ comando: '+m.content.slice(7).trim(),'sys'); else bolla(m.content,'n'); }
 }
 rendiLista();   // tiene aggiornata la barra laterale (sempre visibile su computer)
 window.scrollTo(0,9e9);
}

t.addEventListener('keydown',e=>{if(e.key==='Enter'&&!e.shiftKey){e.preventDefault();invia();}});

// ---- foto da allegare ----
let pendImg=null;
document.getElementById('file').addEventListener('change',async e=>{
 const f=e.target.files[0]; e.target.value=''; if(!f) return;
 try{ pendImg=await ridimensiona(f); }catch(err){ pendImg=null; alert('Foto non leggibile'); }
 mostraAnteprima();
});
function ridimensiona(file){ return new Promise((ris,rej)=>{
 const fr=new FileReader(); fr.onerror=rej;
 fr.onload=()=>{ const img=new Image(); img.onerror=rej; img.onload=()=>{
  let w=img.width,h=img.height; const max=1024;
  if(w>max||h>max){ const s=max/Math.max(w,h); w=Math.round(w*s); h=Math.round(h*s); }
  const cv=document.createElement('canvas'); cv.width=w; cv.height=h;
  cv.getContext('2d').drawImage(img,0,0,w,h);
  ris(cv.toDataURL('image/jpeg',0.85));
 }; img.src=fr.result; };
 fr.readAsDataURL(file);
});}
function mostraAnteprima(){ const a=document.getElementById('anteprima');
 if(!pendImg){ a.style.display='none'; a.innerHTML=''; return; }
 a.style.display='flex';
 a.innerHTML='<img src="'+pendImg+'"><button class="no" style="padding:5px 11px">✕ togli</button>';
 a.querySelector('button').onclick=()=>{ pendImg=null; mostraAnteprima(); };
}
function aggImg(bolla,src){ const im=document.createElement('img'); im.src=src; bolla.appendChild(im); }

async function api(url,corpo){
 const r=await fetch(url,{method:'POST',headers:{'content-type':'application/json','x-pass':pass},body:JSON.stringify(corpo)});
 if(r.status===401){ login.style.display='flex'; document.getElementById('loginErr').textContent='password sbagliata'; throw new Error('401'); }
 return r.json();
}
async function invia(){
 const msg=t.value.trim(); if(!msg && !pendImg) return;
 const c=attiva(); t.value='';
 const img=pendImg; pendImg=null; mostraAnteprima();
 const d=bolla(msg||'📷 foto','u'); if(img) aggImg(d,img);
 const nota={role:'user',content: msg || 'Guarda questa foto e descrivila in italiano.'};
 if(img) nota.img=img;
 c.storia.push(nota);
 if(c.titolo==='Nuova chat'){ c.titolo=(msg||'Foto').slice(0,40); document.getElementById('titolo').textContent=c.titolo; }
 salva(); await giro();
}
const TEMPI_DEF={veloce:5,pensa:12,ragiona:40,ultra:60};
function stimaTempo(modo){
 try{ const s=JSON.parse(localStorage.getItem('novatempi')||'{}'); if(s[modo]&&s[modo].n) return Math.max(2,Math.round(s[modo].somma/s[modo].n)); }catch(e){}
 return TEMPI_DEF[modo]||12;
}
function registraTempo(modo,sec){
 try{ const s=JSON.parse(localStorage.getItem('novatempi')||'{}'); const o=s[modo]||{somma:0,n:0};
  o.somma+=sec; o.n++; if(o.n>8){ o.somma=o.somma*8/o.n; o.n=8; } s[modo]=o; localStorage.setItem('novatempi',JSON.stringify(s)); }catch(e){}
}
async function giro(){
 const c=attiva(); b.disabled=true;
 const modo=(document.getElementById('modo')||{}).value||'pensa';
 const d=bolla('','n');
 d.innerHTML='<div class="scrivendo"><span class="punti"><i></i><i></i><i></i></span><span class="stima"></span></div>';
 let resta=stimaTempo(modo); const se=d.querySelector('.stima'); const t0=Date.now();
 const agg=()=>{ se.textContent = resta>0 ? ('~'+resta+' s') : 'quasi pronto…'; }; agg();
 const tic=setInterval(()=>{ resta--; agg(); },1000);
 try{
  const j=await api('/chat',{storia:c.storia, modo});
  clearInterval(tic); d.remove(); registraTempo(modo,(Date.now()-t0)/1000);
  if(j.comando){ c.storia.push({role:'assistant',content:'ESEGUI> '+j.comando}); salva(); mostraPermesso(j.comando); }
  else { bolla(j.risposta||('errore: '+(j.errore||'?')),'n'); if(j.risposta) c.storia.push({role:'assistant',content:j.risposta}); salva(); b.disabled=false; }
 }catch(e){ clearInterval(tic); d.remove(); if(e.message!=='401') bolla('errore di collegamento','n'); b.disabled=false; }
 window.scrollTo(0,9e9);
}
function mostraPermesso(cmd){
 const c=attiva();
 const card=document.createElement('div'); card.className='card';
 card.innerHTML='<b>⚠️ Nova vuole eseguire un comando sul Mac</b><div class="cmd"></div>'+
  '<div class="bott"><button>Permetti</button><button class="no">Nega</button></div>';
 card.querySelector('.cmd').textContent=cmd;
 const [si,no]=card.querySelectorAll('button');
 si.onclick=async()=>{ card.remove(); bolla('✓ Hai permesso: '+cmd,'sys');
   b.disabled=true; const d=bolla('eseguo…','n'); d.classList.add('pensa');
   try{ const j=await api('/esegui',{comando:cmd}); d.remove(); bolla('[OUTPUT]\n'+(j.output||'(vuoto)'),'sys');
     c.storia.push({role:'user',content:'[OUTPUT]\n'+(j.output||'(vuoto)')}); salva(); await giro();
   }catch(e){ d.remove(); b.disabled=false; } };
 no.onclick=async()=>{ card.remove(); bolla('✗ Hai negato il comando','sys');
   c.storia.push({role:'user',content:'[Kevin ha negato il comando. Non eseguirlo.]'}); salva(); await giro(); };
 chat.appendChild(card); window.scrollTo(0,9e9);
}
const selModo=document.getElementById('modo');
if(selModo){ selModo.value=localStorage.getItem('novamodo')||'pensa'; selModo.onchange=()=>localStorage.setItem('novamodo',selModo.value); }

// ---- tema (scuro / chiaro / auto) ----
function applicaTema(){
 const t=localStorage.getItem('novatema')||'scuro';
 const chiaro = t==='chiaro' || (t==='auto' && window.matchMedia && matchMedia('(prefers-color-scheme: light)').matches);
 document.body.classList.toggle('chiaro', chiaro);
 document.querySelectorAll('#segTema button').forEach(x=>x.classList.toggle('sel', x.dataset.t===t));
}
document.querySelectorAll('#segTema button').forEach(x=> x.onclick=()=>{ localStorage.setItem('novatema',x.dataset.t); applicaTema(); });
try{ matchMedia('(prefers-color-scheme: light)').addEventListener('change',applicaTema); }catch(e){}
applicaTema();

// ---- schermo intero ----
function schermoIntero(){
 if(!document.fullscreenElement){ const el=document.documentElement; (el.requestFullscreen||el.webkitRequestFullscreen||function(){}).call(el); }
 else { (document.exitFullscreen||document.webkitExitFullscreen||function(){}).call(document); }
}

// ---- impostazioni + barre Ultra ----
// ---- installa come app ----
let promptInst=null;
if('serviceWorker' in navigator){ navigator.serviceWorker.register('/sw.js').catch(()=>{}); }
window.addEventListener('beforeinstallprompt',e=>{ e.preventDefault(); promptInst=e; });
const giaApp = window.matchMedia('(display-mode: standalone)').matches || navigator.standalone;
const suIOS = /iPhone|iPad|iPod/i.test(navigator.userAgent);
async function installaApp(){
 if(giaApp){ alert('Nova è già installata come app ✓'); return; }
 if(promptInst){ promptInst.prompt(); const r=await promptInst.userChoice; promptInst=null;
   if(r.outcome==='accepted') document.getElementById('btnInstalla').textContent='Installata ✓'; return; }
 if(suIOS){ document.getElementById('istrIOS').style.display='block'; return; }
 alert('Dal menu del browser (⋮) scegli "Installa app" oppure "Aggiungi a schermata Home".');
}
function apriImp(){ document.getElementById('imp').classList.add('ap'); caricaUltra(); }
function chiudiImp(){ document.getElementById('imp').classList.remove('ap'); }
async function caricaUltra(){
 try{
  const r=await fetch('/ultra-stato',{headers:{'x-pass':pass}}); const s=await r.json();
  document.getElementById('utTok').textContent=(s.token||0).toLocaleString('it-IT')+' / '+(s.maxToken||0).toLocaleString('it-IT');
  document.getElementById('barTok').style.width=Math.min(100,100*(s.token||0)/(s.maxToken||1))+'%';
  const usati=Math.round((s.secondiUsati||0)/60), max=Math.round((s.maxSecondi||0)/60);
  document.getElementById('utTempo').textContent=usati+' / '+max+' min';
  document.getElementById('barTempo').style.width=Math.min(100,100*(s.secondiUsati||0)/(s.maxSecondi||1))+'%';
  document.getElementById('utMsg').textContent = s.inPausa ? ('🌙 In pausa: Ultra torna tra circa '+s.pausaMin+' minuti') : '🌐 Ultra pronto (max 3 ore di fila, poi 1 ora di pausa)';
 }catch(e){ document.getElementById('utMsg').textContent='—'; }
}

// ---- menu tasto destro / tieni premuto: elimina chat ----
function menuChat(x,y,id){
 const m=document.getElementById('ctx');
 m.innerHTML='<button>🗑 Elimina</button>';
 m.querySelector('button').onclick=()=>{ m.style.display='none'; eliminaChat(id); };
 m.style.left=Math.min(x,innerWidth-150)+'px'; m.style.top=Math.min(y,innerHeight-54)+'px'; m.style.display='block';
}
document.addEventListener('click',()=>{ const m=document.getElementById('ctx'); if(m&&m.style.display==='block') m.style.display='none'; });
document.addEventListener('scroll',()=>{ const m=document.getElementById('ctx'); if(m) m.style.display='none'; },true);

rendi();
caricaServer();
</script></body></html>"""


def _messaggi(storia):
    # Normalizza la storia per Ollama: sposta "img" (data URL) in "images" (base64).
    # Le foto vecchie non le rimando (solo le ultime 6 mosse), per non rallentare.
    n = len(storia)
    inizio = max(0, n - 200)
    out = []
    for i in range(inizio, n):
        m = storia[i]
        mm = {"role": m.get("role", "user"), "content": m.get("content", "")}
        img = m.get("img")
        if img and i >= n - 6:
            mm["images"] = [img.split(",", 1)[1] if isinstance(img, str) and img.startswith("data:") else img]
        out.append(mm)
    return out


def _chiama(modello, sistema, messaggi):
    req = urllib.request.Request(
        OLLAMA,
        data=json.dumps({"model": modello, "messages": [sistema] + messaggi, "stream": False}).encode(),
        headers={"content-type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=300) as r:
        out = json.load(r)
    return (out.get("message") or {}).get("content", "").strip()


def _in_italiano(testo):
    # llava spesso risponde in inglese: lo riscrivo in italiano semplice col modello di testo.
    if not testo:
        return testo
    try:
        return _chiama(
            MODELLO,
            {"role": "system", "content": "Riscrivi il testo in italiano, con frasi semplici. "
                                          "Se è già in italiano, puliscilo soltanto. "
                                          "Rispondi SOLO con il testo finale, senza premesse."},
            [{"role": "user", "content": testo}],
        ) or testo
    except Exception:
        return testo


def ultra_attivo():
    # Il cluster 72B risponde? (llama-server OpenAI-compatibile)
    try:
        with urllib.request.urlopen(ULTRA_URL + "/v1/models", timeout=2) as r:
            return r.status == 200
    except Exception:
        return False


def _ultra_stato():
    try:
        with open(ULTRA_STATO) as f:
            return json.load(f)
    except Exception:
        return {"inizio": 0, "token": 0, "pausa_fino": 0}


def _scrivi_ultra(s):
    try:
        with open(ULTRA_STATO, "w") as f:
            json.dump(s, f)
    except Exception:
        pass


def ultra_permesso():
    # Regole: max 3 ore di fila, poi 1 ora di pausa; pausa anche dopo tanti token.
    now = time.time()
    s = _ultra_stato()
    if s.get("pausa_fino", 0) > now:
        m = int((s["pausa_fino"] - now) / 60) + 1
        return False, ("🌙 Ultra è in pausa (riposo dopo un uso intenso). Torna tra circa %d minuti. "
                       "Intanto scegli un altro modello (Veloce, Pensa, Ragiona).") % m
    if s.get("pausa_fino", 0) and s["pausa_fino"] <= now:
        s = {"inizio": now, "token": 0, "pausa_fino": 0}   # pausa finita: riparte pulito
    if not s.get("inizio"):
        s["inizio"] = now
    if now - s["inizio"] > ULTRA_MAX_SECONDI:
        s["pausa_fino"] = now + ULTRA_PAUSA
        _scrivi_ultra(s)
        return False, ("🌙 Hai usato Ultra per 3 ore di fila: ora si riposa 1 ora. "
                       "Intanto scegli un altro modello (Veloce, Pensa, Ragiona).")
    _scrivi_ultra(s)
    return True, ""


def ultra_conta(tok):
    now = time.time()
    s = _ultra_stato()
    s["token"] = s.get("token", 0) + int(tok)
    if s["token"] > ULTRA_MAX_TOKEN:
        s["pausa_fino"] = now + ULTRA_PAUSA
    _scrivi_ultra(s)


def chiama_ultra(storia):
    # Chiama il server 72B del cluster (formato OpenAI).
    msgs = [sistema()] + _messaggi(storia)
    body = json.dumps({"model": "ultra", "messages": msgs, "temperature": 0.6, "max_tokens": 1024}).encode()
    req = urllib.request.Request(ULTRA_URL + "/v1/chat/completions", data=body,
                                 headers={"content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=300) as r:
        d = json.loads(r.read().decode())
    testo = d["choices"][0]["message"]["content"]
    tok = d.get("usage", {}).get("total_tokens", max(1, len(testo) // 3))
    ultra_conta(tok)
    return testo


def togli_think(t):
    # deepseek-r1 mette il ragionamento tra <think>...</think>: tengo solo la risposta.
    if "</think>" in t:
        t = t.split("</think>", 1)[1]
    return t.strip()


def cerca_web(q):
    # Ricerca su DuckDuckGo (HTML), senza chiave. Ritorna qualche frammento di testo.
    try:
        url = "https://lite.duckduckgo.com/lite/?q=" + urllib.parse.quote(q)
        req = urllib.request.Request(url, headers={"user-agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15)"})
        with urllib.request.urlopen(req, timeout=20) as r:
            doc = r.read().decode("utf-8", "ignore")
        pulisci = lambda s: html.unescape(re.sub(r"<[^>]+>", "", s)).strip()
        titoli = [pulisci(t) for t in re.findall(r"class=['\"]result-link['\"][^>]*>(.*?)</a>", doc, re.DOTALL)]
        frammenti = [pulisci(f) for f in re.findall(r'result-snippet[^>]*>(.*?)</td>', doc, re.DOTALL)]
        out = []
        for i, f in enumerate(frammenti[:6]):
            if not f:
                continue
            tit = titoli[i] if i < len(titoli) else ""
            out.append("• " + (tit + ": " if tit else "") + f)
        return "\n".join(out) if out else "(nessun risultato trovato)"
    except Exception:
        return "(ricerca non riuscita)"


def _sembra_italiano(t):
    t = " " + t.lower() + " "
    return sum(t.count(w) for w in (" il ", " la ", " che ", " di ", " è ", " per ", " non ", " sono ")) >= 3


def ragiona(storia):
    # "Ragiona": 1) decide se cercare su internet, 2) cerca, 3) ragiona passo passo, 4) risponde in italiano.
    domanda = ""
    for m in reversed(storia):
        if m.get("role") == "user" and not str(m.get("content", "")).startswith("["):
            domanda = str(m.get("content", ""))
            break
    query, risultati = None, ""
    try:
        dec = _chiama(MODELLO, {"role": "system", "content":
            "Decidi se, per rispondere in modo corretto, serve cercare su internet "
            "(fatti, notizie, date, numeri, persone, prezzi, cose recenti o che potresti non sapere bene). "
            "Rispondi SOLO con: NO   oppure   CERCA: parole chiave da cercare"},
            [{"role": "user", "content": domanda}])
        if dec.upper().startswith("CERCA"):
            query = dec.split(":", 1)[1].strip() if ":" in dec else domanda
    except Exception:
        pass
    if query:
        risultati = cerca_web(query)
    sis = {"role": "system", "content":
        "Sei Nova. Pensa con calma, passo passo: capisci la domanda, controlla i fatti, "
        "considera i possibili errori, poi scrivi una risposta eccellente, chiara e CORRETTA, in italiano semplice. "
        "Se ci sono risultati dal web, basati su quelli e non inventare nulla; se non bastano, dillo."}
    msgs = _messaggi(storia[-12:])
    if risultati and msgs:
        msgs[-1] = dict(msgs[-1])
        msgs[-1]["content"] = (msgs[-1]["content"] + "\n\n[Risultati dal web per \"" + query + "\"]\n" + risultati)
    try:
        testo = togli_think(_chiama(MODELLI["ragiona"], sis, msgs))
    except Exception:
        testo = ""
    if not testo:   # modello che ragiona non pronto: uso quello base con lo stesso metodo
        testo = togli_think(_chiama(MODELLO, sis, msgs))
    if testo and risultati and "nessun risultato" not in risultati and "non riuscita" not in risultati:
        # Controllo finale: tengo solo quello che i risultati confermano (niente dettagli inventati).
        try:
            controllata = _chiama(MODELLO, {"role": "system", "content":
                "Sei un controllore di fatti. Ti do una DOMANDA, dei RISULTATI DAL WEB e una RISPOSTA. "
                "Riscrivi la risposta in italiano semplice tenendo SOLO le informazioni confermate dai risultati. "
                "Se un dettaglio (numero, punteggio, data, nome) non c'è nei risultati o è diverso, correggilo con quello dei risultati "
                "oppure toglilo. Non aggiungere niente di nuovo. Rispondi SOLO con la risposta finale."},
                [{"role": "user", "content": "DOMANDA:\n" + domanda + "\n\nRISULTATI DAL WEB:\n" + risultati +
                  "\n\nRISPOSTA DA CONTROLLARE:\n" + testo}])
            if controllata and len(controllata) > 20:
                testo = controllata
        except Exception:
            pass
    if testo and not _sembra_italiano(testo):
        testo = _in_italiano(testo)
    if query:
        testo = "🔎 Ho cercato su internet: «" + query + "»\n\n" + testo
    return testo


def chiama_modello(storia, modo=MODO_DEFAULT):
    # Se nelle ultime mosse c'è una foto, uso il modello che VEDE.
    usa_vista = any(m.get("img") for m in storia[-6:])
    if usa_vista:
        try:
            desc = _chiama(MODELLO_VISTA, SISTEMA_VISTA, _messaggi(storia))
        except urllib.error.HTTPError as e:
            corpo = ""
            try:
                corpo = e.read().decode()
            except Exception:
                pass
            if "not found" in corpo.lower():
                return ("⏳ Sto ancora scaricando i miei \"occhi\" (il modello che vede le foto). "
                        "Riprova tra un po'. Intanto posso rispondere a parole.")
            raise
        return _in_italiano(desc)
    if modo == "ultra":
        if not ultra_attivo():
            base = _chiama(MODELLO, sistema(), _messaggi(storia))
            return ("🌐 (Ultra non è ancora acceso: non tutti i PC degli amici sono collegati. "
                    "Rispondo col modello locale.)\n\n" + base)
        ok, msg = ultra_permesso()
        if not ok:
            return msg
        return chiama_ultra(storia)
    modello = MODELLI.get(modo, MODELLO)
    try:
        testo = _chiama(modello, sistema(), _messaggi(storia))
    except urllib.error.HTTPError as e:
        corpo = ""
        try:
            corpo = e.read().decode()
        except Exception:
            pass
        if "not found" in corpo.lower() and modello != MODELLO:
            # modello non ancora scaricato: ripiego sul modello base
            return _chiama(MODELLO, sistema(), _messaggi(storia))
        raise
    if modo == "ragiona":
        testo = togli_think(testo)
        if testo:
            testo = _in_italiano(testo)
    return testo


def chiama_con_ricerca(storia, modo=MODO_DEFAULT):
    # Se il modello scrive CERCA>, faccio la ricerca web e gli ridò i risultati (max 2 giri).
    storia = list(storia)
    if modo == "ragiona" and not any(m.get("img") for m in storia[-6:]):
        return ragiona(storia)
    for _ in range(2):
        testo = chiama_modello(storia, modo)
        query = None
        for riga in testo.splitlines():
            r = riga.strip()
            if r.upper().startswith("CERCA>"):
                query = r[6:].strip().lstrip(">").strip()
                break
        if not query:
            return testo
        risultati = cerca_web(query)
        storia = storia + [
            {"role": "assistant", "content": testo},
            {"role": "user", "content": "[WEB] Risultati per \"%s\":\n%s\n\nUsa queste informazioni per rispondere, in italiano, senza inventare." % (query, risultati)},
        ]
    return chiama_modello(storia, modo)


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _ok_pass(self):
        return self.headers.get("x-pass", "") == PASSWORD

    def _log(self):
        ua = self.headers.get("user-agent", "")
        disp = "iPhone" if ("iPhone" in ua or "iPad" in ua) else ("Mac" if "Macintosh" in ua else "?")
        print("%s %s <- %s  [%s]" % (self.command, self.path, disp, ua[:50]), flush=True)

    def do_GET(self):
        self._log()
        if self.path.split("?")[0] == "/stato":
            prof = leggi_profilo()
            self._json({"configurato": bool(prof.get("code")), "nome": prof.get("nome", "")})
            return
        if self.path.split("?")[0] == "/ultra-stato":
            if not self._ok_pass():
                self._json({"errore": "no"}, 401)
                return
            s = _ultra_stato()
            now = time.time()
            in_pausa = s.get("pausa_fino", 0) > now
            sec = max(0, int(now - s["inizio"])) if (not in_pausa and s.get("inizio")) else 0
            self._json({
                "token": s.get("token", 0), "maxToken": ULTRA_MAX_TOKEN,
                "secondiUsati": sec, "maxSecondi": ULTRA_MAX_SECONDI,
                "inPausa": in_pausa,
                "pausaMin": (int((s["pausa_fino"] - now) / 60) + 1) if in_pausa else 0,
            })
            return
        if self.path.split("?")[0] == "/sw.js":
            data = SW_JS.encode()
            self.send_response(200); self.send_header("content-type", "application/javascript")
            self.send_header("cache-control", "no-cache")
            self.send_header("content-length", str(len(data))); self.end_headers()
            self.wfile.write(data); return
        if self.path.split("?")[0] in ("/icona.png", "/icona192.png"):
            try:
                f_ico = ICON192 if "192" in self.path and os.path.exists(ICON192) else ICON_FILE
                with open(f_ico, "rb") as f:
                    data = f.read()
            except Exception:
                data = b""
            self.send_response(200); self.send_header("content-type", "image/png")
            self.send_header("content-length", str(len(data))); self.end_headers()
            self.wfile.write(data); return
        if self.path.split("?")[0] == "/manifest.json":
            data = MANIFEST.encode()
            self.send_response(200); self.send_header("content-type", "application/manifest+json")
            self.send_header("content-length", str(len(data))); self.end_headers()
            self.wfile.write(data); return
        body = PAGINA.encode("utf-8")
        self.send_response(200)
        self.send_header("content-type", "text/html; charset=utf-8")
        self.send_header("content-length", str(len(body)))
        self.send_header("cache-control", "no-store, no-cache, must-revalidate")
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        self._log()
        if self.path not in ("/chat", "/esegui", "/chats/leggi", "/chats/salva", "/setup"):
            self._json({"errore": "no"}, 404)
            return
        try:
            n = int(self.headers.get("content-length", 0))
            body = json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            self._json({"errore": "dati"}, 400)
            return

        if self.path == "/setup":
            # Prima volta: Kevin scrive il nome e Nova crea un codice facile che SOSTITUISCE la password.
            prof = leggi_profilo()
            if prof.get("code"):
                self._json({"errore": "gia_configurato"}, 403)
                return
            nome = (str(body.get("nome", "")).strip() or "utente")[:30]
            base = "".join(c for c in nome.lower() if c.isalnum()) or "nova"
            code = base + "-" + "".join(secrets.choice("0123456789") for _ in range(4))
            with open(PASS_FILE, "w") as f:
                f.write(code)
            os.chmod(PASS_FILE, 0o600)
            scrivi_profilo({"nome": nome, "code": code})
            global PASSWORD
            PASSWORD = code
            self._json({"code": code, "nome": nome})
            return

        if not self._ok_pass():
            self._json({"errore": "password"}, 401)
            return

        if self.path == "/chats/leggi":
            self._json({"chats": leggi_chats()})
            return
        if self.path == "/chats/salva":
            ch = body.get("chats", [])
            if isinstance(ch, list):
                try:
                    scrivi_chats(ch)
                except Exception as e:
                    self._json({"errore": str(e)[:150]})
                    return
            self._json({"ok": True})
            return

        if self.path == "/chat":
            modo = body.get("modo", MODO_DEFAULT)
            if modo not in MODELLI:
                modo = MODO_DEFAULT
            try:
                testo = chiama_con_ricerca(body.get("storia", []), modo)
            except Exception as e:
                self._json({"errore": str(e)[:200]})
                return
            cmd = None
            for riga in testo.splitlines():
                r = riga.strip()
                if r.upper().startswith("ESEGUI>"):
                    cmd = r[7:].strip().lstrip(">").strip()
                    break
            if cmd:
                self._json({"comando": cmd})
            else:
                self._json({"risposta": testo})
            return

        cmd = str(body.get("comando", "")).strip()
        if not cmd:
            self._json({"output": "(nessun comando)"})
            return
        try:
            p = subprocess.run(["/bin/zsh", "-lc", cmd], capture_output=True, text=True,
                               timeout=90, cwd=BASE)
            out = (p.stdout or "") + (("\n[errori]\n" + p.stderr) if p.stderr else "")
            out = out.strip() or f"(nessun output, codice {p.returncode})"
        except subprocess.TimeoutExpired:
            out = "(il comando ci ha messo troppo, interrotto dopo 90s)"
        except Exception as e:
            out = "errore: " + str(e)[:300]
        self._json({"output": out[:4000]})


if __name__ == "__main__":
    print("Nova Chat su http://0.0.0.0:8091  (password in %s)" % PASS_FILE)
    ThreadingHTTPServer(("0.0.0.0", 8091), H).serve_forever()
