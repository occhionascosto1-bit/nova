#!/usr/bin/env python3
# Nova - assistente AI personale (Ollama) con account, chat sincronizzate e "mani".
#
# Due modi di funzionare:
#  - CENTRO (hub): gira sul Mac di Kevin. Tiene gli account di tutti e le loro chat.
#    Dal telefono (senza PC) ci si crea un account qui e Nova risponde col Mac.
#  - LOCALE (NOVA_MODO=locale): Nova installata sul PC di qualcuno. Risponde col PC,
#    e copia le chat sul centro, così con lo stesso codice si vedono anche dal telefono.
import json, os, re, sys, html, time, hmac, hashlib, secrets, threading, subprocess
import urllib.request, urllib.error, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# Impostazioni accanto al programma (nova-config.json), messe dall'installatore:
# es. {"NOVA_MODO": "locale", "NOVA_BASE": "...", "NOVA_MODELLO": "qwen2.5:7b"}
try:
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "nova-config.json")) as _f:
        for _k, _v in json.load(_f).items():
            os.environ.setdefault(_k, str(_v))
except Exception:
    pass

VERSIONE = 2
SITO = "https://occhionascosto1-bit.github.io/nova"           # sito pubblico (link fisso + aggiornamenti)
LINK_TELEFONO = SITO + "/"                                    # link da aprire sul telefono
MODO_LOCALE = os.environ.get("NOVA_MODO") == "locale"
PORTA = int(os.environ.get("NOVA_PORTA") or 8091)

OLLAMA = "http://localhost:11434/api/chat"
MODELLO = os.environ.get("NOVA_MODELLO") or "qwen2.5:7b"     # modello base (scelto in base alla RAM)
MODELLO_VISTA = "llava:7b"   # modello che "vede" le foto
MODELLI = {
    "veloce":  "llama3.2:3b",      # piccolo e rapido
    "pensa":   MODELLO,            # equilibrato
    "ragiona": "deepseek-r1:7b",   # ragiona passo passo, poi risponde
    "ultra":   MODELLO,            # cervellone distribuito sui PC degli amici
}
MODO_DEFAULT = "pensa"
# --- Nova Ultra (72B/120B distribuito sui PC degli amici, via cluster llama.cpp RPC) ---
ULTRA_URL = "http://127.0.0.1:11435"
ULTRA_MAX_SECONDI = 3 * 3600           # massimo 3 ore di fila
ULTRA_PAUSA = 3600                     # poi 1 ora di pausa
ULTRA_MAX_TOKEN = 150000               # oppure dopo tanti token -> pausa

BASE = os.environ.get("NOVA_BASE") or os.path.expanduser("~/LinuxBox")
DATI = os.path.join(BASE, "data")
os.makedirs(DATI, exist_ok=True)
QUI = os.path.dirname(os.path.abspath(__file__))
UI_FILE = os.path.join(QUI, "nova-ui.html")
ULTRA_STATO = os.path.join(DATI, "nova-ultra-stato.json")
ICON_FILE = os.path.join(DATI, "nova-icon.png")
ICON192 = os.path.join(DATI, "nova-icon-192.png")
UTENTI_FILE = os.path.join(DATI, "nova-utenti.json")          # centro: account
PEPE_FILE = os.path.join(DATI, "nova-pepe.txt")               # centro: segreto per le impronte dei codici
CHATS_DIR = os.path.join(DATI, "nova-chats")                  # una cartella di chat per account
ACCOUNT_FILE = os.path.join(DATI, "nova-account.json")        # locale: il mio account
# file della versione 1 (solo per spostarli la prima volta)
VECCHIO_PASS = os.path.join(DATI, "nova-chat-pass.txt")
VECCHIE_CHATS = os.path.join(DATI, "nova-chat-chats.json")
VECCHIO_PROFILO = os.path.join(DATI, "nova-profilo.json")
os.makedirs(CHATS_DIR, exist_ok=True)

MAX_CORPO = 25 * 1024 * 1024     # al massimo 25 MB per richiesta (le foto stanno nelle chat)
MAX_ACCOUNT = 200                # quanti account al massimo sul centro
LUCCHETTO = threading.RLock()

MANIFEST = json.dumps({
    "id": "/", "name": "Nova", "short_name": "Nova", "description": "La tua AI personale",
    "start_url": "/", "scope": "/", "display": "standalone",
    "background_color": "#1f1e1c", "theme_color": "#1f1e1c",
    "icons": [
        {"src": "/icona192.png", "sizes": "192x192", "type": "image/png", "purpose": "any"},
        {"src": "/icona.png", "sizes": "512x512", "type": "image/png", "purpose": "any"},
        {"src": "/icona.png", "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
    ],
})
# service worker: serve per far installare Nova come app (Android/computer)
SW_JS = """
self.addEventListener('install',e=>{self.skipWaiting();});
self.addEventListener('activate',e=>{e.waitUntil(self.clients.claim());});
self.addEventListener('fetch',e=>{
  if(e.request.method!=='GET') return;
  e.respondWith(fetch(e.request).catch(()=>new Response(
    '<meta name=viewport content=\"width=device-width\"><body style=\"background:#1f1e1c;color:#eee;font-family:sans-serif;text-align:center;padding-top:30vh\"><h2>✦ Nova</h2><p>Sei offline. Riprova quando torna internet.</p>',
    {headers:{'content-type':'text/html; charset=utf-8'}})));
});
"""


# ============================================================ file JSON
def _leggi_json(p, vuoto):
    try:
        with open(p) as f:
            return json.load(f)
    except Exception:
        return vuoto


def _scrivi_json(p, d, privato=False):
    tmp = p + ".tmp"
    with open(tmp, "w") as f:
        json.dump(d, f)
    if privato:
        os.chmod(tmp, 0o600)
    os.replace(tmp, p)


# ============================================================ account (centro)
def _pepe():
    if not os.path.exists(PEPE_FILE):
        with open(PEPE_FILE, "w") as f:
            f.write(secrets.token_hex(32))
        os.chmod(PEPE_FILE, 0o600)
    with open(PEPE_FILE) as f:
        return f.read().strip().encode()


def impronta(code):
    return hmac.new(_pepe(), code.strip().lower().encode(), hashlib.sha256).hexdigest()


def utenti():
    return _leggi_json(UTENTI_FILE, {})


def nuovo_codice(nome):
    # Facile da scrivere, difficile da indovinare: nome-xxxx-xxxx (lettere senza quelle che si confondono).
    alf = "abcdefghjkmnpqrstuvwxyz23456789"
    base = "".join(c for c in nome.lower() if c.isalnum())[:12] or "nova"
    return base + "-" + "".join(secrets.choice(alf) for _ in range(4)) + "-" + "".join(secrets.choice(alf) for _ in range(4))


def crea_utente(nome, capo=False, code=None):
    with LUCCHETTO:
        u = utenti()
        code = code or nuovo_codice(nome)
        uid = "u" + secrets.token_hex(6)
        u[uid] = {"nome": nome, "h": impronta(code), "creato": int(time.time()), "capo": bool(capo)}
        _scrivi_json(UTENTI_FILE, u, privato=True)
    return uid, code


def utente_da_codice(code):
    if not code:
        return None, None
    h = impronta(code)
    for uid, info in utenti().items():
        if hmac.compare_digest(info.get("h", ""), h):
            return uid, info
    return None, None


def migra_versione1():
    # La prima volta col nuovo sistema: il vecchio codice e le vecchie chat diventano l'account del proprietario.
    if os.path.exists(UTENTI_FILE) or MODO_LOCALE:
        return
    prof = _leggi_json(VECCHIO_PROFILO, {})
    code = prof.get("code")
    if not code and os.path.exists(VECCHIO_PASS):
        code = open(VECCHIO_PASS).read().strip()
    if not code:
        return
    uid, _ = crea_utente(prof.get("nome") or "Kevin", capo=True, code=code)
    vecchie = _leggi_json(VECCHIE_CHATS, [])
    if isinstance(vecchie, list) and vecchie:
        ora = int(time.time() * 1000)
        for i, c in enumerate(vecchie):
            c.setdefault("agg", ora - i)
        accetta_chats(uid, vecchie)
    print("migrato account del proprietario:", uid, flush=True)


# ============================================================ account (locale)
def account_locale():
    return _leggi_json(ACCOUNT_FILE, {})


# ============================================================ chat sincronizzate
# Ogni chat ha "agg" (quando è cambiata, millisecondi) e sul server un numero "rev".
# Chi ha la chat più nuova vince. Le chat eliminate restano come "eliminata" (così non tornano indietro).
def _file_chats(uid):
    return os.path.join(CHATS_DIR, re.sub(r"[^a-zA-Z0-9_-]", "", uid) + ".json")


def _deposito(uid):
    d = _leggi_json(_file_chats(uid), {})
    if not isinstance(d, dict):
        d = {}
    d.setdefault("rev", 0)
    d.setdefault("chats", {})
    return d


def _piu_nuova(c, v):
    ac, av = c.get("agg") or 0, v.get("agg") or 0
    if ac != av:
        return ac > av
    return len(c.get("storia") or []) > len(v.get("storia") or [])


def accetta_chats(uid, arrivate):
    # Unisce le chat arrivate a quelle salvate. Ritorna quante ne ha prese.
    prese = 0
    with LUCCHETTO:
        d = _deposito(uid)
        for c in arrivate or []:
            if not isinstance(c, dict) or not c.get("id") or not isinstance(c.get("storia", []), list):
                continue
            cid = str(c["id"])[:40]
            v = d["chats"].get(cid)
            if v is None or _piu_nuova(c, v):
                d["rev"] += 1
                c = dict(c)
                c["id"] = cid
                c["rev"] = d["rev"]
                if c.get("eliminata"):
                    c["storia"] = []
                d["chats"][cid] = c
                prese += 1
        # tolgo le chat eliminate da più di 60 giorni
        limite = (time.time() - 60 * 86400) * 1000
        for cid in [k for k, v in d["chats"].items() if v.get("eliminata") and (v.get("agg") or 0) < limite]:
            del d["chats"][cid]
        if prese:
            _scrivi_json(_file_chats(uid), d, privato=True)
    return prese


def chats_dopo(uid, rev):
    d = _deposito(uid)
    return [c for c in d["chats"].values() if (c.get("rev") or 0) > rev], d["rev"]


def sincronizza(uid, body):
    arrivate = body.get("chats") or []
    try:
        da = int(body.get("rev") or 0)
    except Exception:
        da = 0
    accetta_chats(uid, arrivate)
    cambiate, rev = chats_dopo(uid, da)
    return {"chats": cambiate, "rev": rev}


# ---- locale: copio le chat sul centro, in sottofondo ----
_stato_sync = {"ok": None, "quando": 0, "errore": ""}


def indirizzo_centro():
    # L'indirizzo del centro sta scritto sul sito (hub.txt): se cambia, lo ritrovo da solo.
    if os.environ.get("NOVA_HUB"):
        return os.environ["NOVA_HUB"].rstrip("/")
    try:
        with urllib.request.urlopen(SITO + "/hub.txt?t=" + str(int(time.time())), timeout=10) as r:
            u = r.read().decode().strip()
        if u.startswith("https://"):
            return u.rstrip("/")
    except Exception:
        pass
    return account_locale().get("hub") or ""


def chiedi_centro(percorso, corpo, code=None, timeout=30):
    hub = indirizzo_centro()
    if not hub:
        raise RuntimeError("centro non raggiungibile")
    req = urllib.request.Request(hub + percorso, data=json.dumps(corpo).encode(),
                                 headers={"content-type": "application/json", "x-pass": code or ""})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def ciclo_sync_locale():
    while True:
        try:
            acc = account_locale()
            if acc.get("code") and acc.get("sync"):
                d = _deposito("io")
                fino = d["rev"]   # fotografia: mando tutto quello cambiato fin qui
                da_mandare = [c for c in d["chats"].values() if acc.get("inviatoRev", 0) < (c.get("rev") or 0) <= fino]
                risp = chiedi_centro("/chats/sync", {"chats": da_mandare, "rev": acc.get("hubRev", 0)}, acc["code"])
                accetta_chats("io", risp.get("chats") or [])
                with LUCCHETTO:
                    acc = account_locale()
                    acc["inviatoRev"] = fino
                    acc["hubRev"] = risp.get("rev", acc.get("hubRev", 0))
                    _scrivi_json(ACCOUNT_FILE, acc, privato=True)
                _stato_sync.update(ok=True, quando=time.time(), errore="")
        except Exception as e:
            _stato_sync.update(ok=False, quando=time.time(), errore=str(e)[:120])
        time.sleep(5)


# ---- locale: aggiornamento automatico dal sito ----
def ciclo_aggiorna():
    time.sleep(60)
    while True:
        try:
            with urllib.request.urlopen(SITO + "/versione.txt?t=" + str(int(time.time())), timeout=20) as r:
                v = int(r.read().decode().strip() or 0)
            if v > VERSIONE:
                nuovi = {}
                for nome in ("nova-chat.py", "nova-ui.html"):
                    with urllib.request.urlopen(SITO + "/" + nome + "?v=" + str(v), timeout=60) as r:
                        nuovi[nome] = r.read()
                compile(nuovi["nova-chat.py"], "nova-chat.py", "exec")   # se è rotto non lo installo
                for nome, dati in nuovi.items():
                    with open(os.path.join(QUI, nome + ".nuovo"), "wb") as f:
                        f.write(dati)
                    os.replace(os.path.join(QUI, nome + ".nuovo"), os.path.join(QUI, nome))
                print("aggiornato alla versione", v, flush=True)
                os.execv(sys.executable, [sys.executable] + sys.argv)
        except Exception:
            pass
        time.sleep(6 * 3600)


# ============================================================ protezione dai tentativi
_tentativi = {}


def troppi(chiave, max_n, secondi):
    ora = time.time()
    with LUCCHETTO:
        l = [t for t in _tentativi.get(chiave, []) if ora - t < secondi]
        _tentativi[chiave] = l
        return len(l) >= max_n


def segna(chiave):
    with LUCCHETTO:
        _tentativi.setdefault(chiave, []).append(time.time())


# ============================================================ cervello
def sistema(nome, mani):
    # Prompt di sistema, col nome di chi usa Nova.
    nome = nome or "il tuo utente"
    t = ("Ti chiami Nova, assistente personale di " + nome + ". "
         "Rispondi sempre in italiano, frasi semplici. Usa il markdown (titoli, elenchi, **grassetto**, blocchi di codice) quando aiuta.\n"
         "Se " + nome + " allega una FOTO, tu la vedi: descrivila o rispondi alla sua domanda sulla foto.\n"
         "Se non sai qualcosa con certezza (fatti recenti, notizie, dati, prezzi, persone), NON inventare: "
         "scrivi SOLO una riga che inizia con:\nCERCA> cosa cercare\n"
         "Riceverai i risultati dal web (un messaggio che inizia con [WEB]) e poi darai una risposta corretta basata su quelli.\n")
    if mani:
        t += ("Hai le MANI: puoi eseguire comandi nel terminale del computer. "
              "Puoi anche leggere pagine web con comandi tipo: curl -s 'https://...'\n"
              "Quando serve eseguire un comando, rispondi SOLO con una riga che inizia con:\n"
              "ESEGUI> comando\n"
              "Niente altro testo su quella riga. " + nome + " vedrà il comando e deciderà se permetterlo. "
              "Dopo l'esecuzione riceverai l'output (come messaggio che inizia con [OUTPUT]) e potrai continuare. "
              "Un comando alla volta. Se non serve eseguire niente, rispondi a parole.")
    else:
        t += "Non puoi eseguire comandi su nessun computer: rispondi solo a parole."
    return {"role": "system", "content": t}


SISTEMA_VISTA = {
    "role": "system",
    "content": (
        "Ti chiami Nova. Ti arriva una foto. "
        "Guarda la foto e descrivi quello che vedi, oppure rispondi alla domanda sulla foto. "
        "Rispondi in italiano, con frasi semplici."
    ),
}

_in_download = set()


def scarica_in_fondo(modello):
    # Se un modello manca, lo scarico in sottofondo (Ollama) e intanto rispondo con quello base.
    if modello in _in_download:
        return
    _in_download.add(modello)

    def via():
        try:
            req = urllib.request.Request("http://localhost:11434/api/pull",
                                         data=json.dumps({"name": modello, "stream": False}).encode(),
                                         headers={"content-type": "application/json"})
            urllib.request.urlopen(req, timeout=6 * 3600).read()
        except Exception:
            pass
        _in_download.discard(modello)
    threading.Thread(target=via, daemon=True).start()


def _manca(e):
    try:
        return "not found" in e.read().decode().lower()
    except Exception:
        return False


def _messaggi(storia):
    # Normalizza la storia per Ollama: sposta "img" (data URL) in "images" (base64).
    # Le foto vecchie non le rimando (solo le ultime 6 mosse), per non rallentare.
    n = len(storia)
    out = []
    for i in range(max(0, n - 200), n):
        m = storia[i]
        mm = {"role": m.get("role", "user"), "content": m.get("content", "")}
        img = m.get("img")
        if img and i >= n - 6:
            mm["images"] = [img.split(",", 1)[1] if isinstance(img, str) and img.startswith("data:") else img]
        out.append(mm)
    return out


def _chiama(modello, sis, messaggi):
    req = urllib.request.Request(
        OLLAMA,
        data=json.dumps({"model": modello, "messages": [sis] + messaggi, "stream": False}).encode(),
        headers={"content-type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=300) as r:
        out = json.load(r)
    return (out.get("message") or {}).get("content", "").strip()


def _in_italiano(testo):
    # llava/deepseek spesso rispondono in inglese: lo riscrivo in italiano semplice.
    if not testo:
        return testo
    try:
        return _chiama(
            MODELLO,
            {"role": "system", "content": "Riscrivi il testo in italiano, con frasi semplici. "
                                          "Se è già in italiano, puliscilo soltanto. Mantieni il markdown. "
                                          "Rispondi SOLO con il testo finale, senza premesse."},
            [{"role": "user", "content": testo}],
        ) or testo
    except Exception:
        return testo


def ultra_attivo():
    try:
        with urllib.request.urlopen(ULTRA_URL + "/v1/models", timeout=2) as r:
            return r.status == 200
    except Exception:
        return False


def ultra_nome():
    try:
        return open(os.path.join(DATI, "nova-ultra-modello.txt")).read().strip() or "Nova Ultra"
    except Exception:
        return "Nova Ultra"


def _ultra_stato():
    return _leggi_json(ULTRA_STATO, {"inizio": 0, "token": 0, "pausa_fino": 0})


def ultra_permesso():
    # Regole: max 3 ore di fila, poi 1 ora di pausa; pausa anche dopo tanti token.
    now = time.time()
    s = _ultra_stato()
    if s.get("pausa_fino", 0) > now:
        m = int((s["pausa_fino"] - now) / 60) + 1
        return False, ("🌙 Ultra è in pausa (riposo dopo un uso intenso). Torna tra circa %d minuti. "
                       "Intanto scegli un altro modello (Veloce, Pensa, Ragiona).") % m
    if s.get("pausa_fino", 0) and s["pausa_fino"] <= now:
        s = {"inizio": now, "token": 0, "pausa_fino": 0}
    if not s.get("inizio"):
        s["inizio"] = now
    if now - s["inizio"] > ULTRA_MAX_SECONDI:
        s["pausa_fino"] = now + ULTRA_PAUSA
        _scrivi_json(ULTRA_STATO, s)
        return False, ("🌙 Ultra è stato usato per 3 ore di fila: ora si riposa 1 ora. "
                       "Intanto scegli un altro modello (Veloce, Pensa, Ragiona).")
    _scrivi_json(ULTRA_STATO, s)
    return True, ""


def ultra_conta(tok):
    s = _ultra_stato()
    s["token"] = s.get("token", 0) + int(tok)
    if s["token"] > ULTRA_MAX_TOKEN:
        s["pausa_fino"] = time.time() + ULTRA_PAUSA
    _scrivi_json(ULTRA_STATO, s)


def chiama_ultra(storia, nome):
    msgs = [sistema(nome, False)] + [{"role": m["role"], "content": m["content"]} for m in _messaggi(storia)]
    body = json.dumps({"model": "nova-ultra", "messages": msgs, "temperature": 0.6, "max_tokens": 1500}).encode()
    req = urllib.request.Request(ULTRA_URL + "/v1/chat/completions", data=body,
                                 headers={"content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=600) as r:
        d = json.loads(r.read().decode())
    testo = togli_think(d["choices"][0]["message"]["content"] or "")
    ultra_conta(d.get("usage", {}).get("total_tokens", max(1, len(testo) // 3)))
    return testo


def togli_think(t):
    # deepseek-r1 mette il ragionamento tra <think>...</think>: tengo solo la risposta.
    if "</think>" in t:
        t = t.split("</think>", 1)[1]
    return t.strip()


def cerca_web(q):
    # Ricerca su DuckDuckGo (versione leggera), senza chiave. Ritorna qualche frammento di testo.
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
    except urllib.error.HTTPError as e:
        if _manca(e):
            scarica_in_fondo(MODELLI["ragiona"])
        testo = ""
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


def chiama_modello(storia, modo, nome, mani):
    # Se nelle ultime mosse c'è una foto, uso il modello che VEDE.
    if any(m.get("img") for m in storia[-6:]):
        try:
            desc = _chiama(MODELLO_VISTA, SISTEMA_VISTA, _messaggi(storia))
        except urllib.error.HTTPError as e:
            if _manca(e):
                scarica_in_fondo(MODELLO_VISTA)
                return ("⏳ Sto scaricando i miei \"occhi\" (il modello che vede le foto). "
                        "Riprova tra qualche minuto. Intanto posso rispondere a parole.")
            raise
        return _in_italiano(desc)
    if modo == "ultra":
        if not ultra_attivo():
            base = _chiama(MODELLO, sistema(nome, mani), _messaggi(storia))
            return ("🌐 *Ultra adesso è spento: non ci sono abbastanza PC di amici collegati. "
                    "Ti rispondo col modello normale.*\n\n" + base)
        ok, msg = ultra_permesso()
        if not ok:
            return msg
        return chiama_ultra(storia, nome)
    modello = MODELLI.get(modo, MODELLO)
    try:
        testo = _chiama(modello, sistema(nome, mani), _messaggi(storia))
    except urllib.error.HTTPError as e:
        if _manca(e) and modello != MODELLO:
            scarica_in_fondo(modello)   # lo scarico per la prossima volta
            return _chiama(MODELLO, sistema(nome, mani), _messaggi(storia))
        raise
    if modo == "ragiona":
        testo = togli_think(testo)
        if testo:
            testo = _in_italiano(testo)
    return testo


def chiama_con_ricerca(storia, modo, nome, mani):
    # Se il modello scrive CERCA>, faccio la ricerca web e gli ridò i risultati (max 2 giri).
    storia = list(storia)
    if modo == "ragiona" and not any(m.get("img") for m in storia[-6:]):
        return ragiona(storia)
    for _ in range(2):
        testo = chiama_modello(storia, modo, nome, mani)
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
    return chiama_modello(storia, modo, nome, mani)


def titolo_per(testo):
    # Un titolo corto per la chat (col modello veloce).
    try:
        t = _chiama(MODELLI["veloce"], {"role": "system", "content":
            "Dai un titolo cortissimo (massimo 5 parole, in italiano, senza virgolette e senza punto) a questa domanda."},
            [{"role": "user", "content": testo[:500]}])
        t = t.strip().strip('"«»').split("\n")[0][:48]
        return t or None
    except Exception:
        return None


# ============================================================ server web
def pagina():
    try:
        with open(UI_FILE, "rb") as f:
            return f.read()
    except Exception:
        pass
    try:  # manca il file della grafica: lo riprendo dal sito
        with urllib.request.urlopen(SITO + "/nova-ui.html", timeout=30) as r:
            dati = r.read()
        with open(UI_FILE, "wb") as f:
            f.write(dati)
        return dati
    except Exception:
        return "<h1>Manca nova-ui.html</h1><p>Controlla internet e ricarica.</p>".encode()


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _ip(self):
        return (self.headers.get("cf-connecting-ip") or self.headers.get("x-forwarded-for", "").split(",")[0].strip()
                or self.client_address[0])

    def _manda(self, code, dati, tipo, extra=None):
        self.send_response(code)
        self.send_header("content-type", tipo)
        self.send_header("content-length", str(len(dati)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(dati)

    def _json(self, obj, code=200):
        self._manda(code, json.dumps(obj).encode(), "application/json", {"cache-control": "no-store"})

    def _chi(self):
        # Chi sta usando Nova? -> (uid, nome, capo)  oppure None
        code = self.headers.get("x-pass", "").strip()
        ip = self._ip()
        if not code or troppi("err:" + ip, 20, 600) or troppi("err:tutti", 300, 600):
            return None
        if MODO_LOCALE:
            acc = account_locale()
            if acc.get("code") and hmac.compare_digest(acc["code"].lower(), code.lower()):
                return "io", acc.get("nome", ""), True
        else:
            uid, info = utente_da_codice(code)
            if uid:
                return uid, info.get("nome", ""), bool(info.get("capo"))
        segna("err:" + ip)
        segna("err:tutti")
        return None

    def do_GET(self):
        p = self.path.split("?")[0]
        if p == "/stato":
            if MODO_LOCALE:
                acc = account_locale()
                return self._json({"configurato": bool(acc.get("code")), "centro": False, "versione": VERSIONE})
            return self._json({"configurato": bool(utenti()), "centro": True, "versione": VERSIONE})
        if p == "/ultra-stato":
            if not self._chi():
                return self._json({"errore": "no"}, 401)
            s = _ultra_stato()
            now = time.time()
            in_pausa = s.get("pausa_fino", 0) > now
            sec = max(0, int(now - s["inizio"])) if (not in_pausa and s.get("inizio")) else 0
            return self._json({
                "acceso": ultra_attivo() if not MODO_LOCALE else None, "nome": ultra_nome(),
                "token": s.get("token", 0), "maxToken": ULTRA_MAX_TOKEN,
                "secondiUsati": sec, "maxSecondi": ULTRA_MAX_SECONDI,
                "inPausa": in_pausa, "pausaMin": (int((s["pausa_fino"] - now) / 60) + 1) if in_pausa else 0,
            })
        if p == "/sw.js":
            return self._manda(200, SW_JS.encode(), "application/javascript", {"cache-control": "no-cache"})
        if p in ("/icona.png", "/icona192.png"):
            f_ico = ICON192 if "192" in p and os.path.exists(ICON192) else ICON_FILE
            try:
                data = open(f_ico, "rb").read()
            except Exception:
                data = b""
            return self._manda(200, data, "image/png", {"cache-control": "max-age=86400"})
        if p == "/manifest.json":
            return self._manda(200, MANIFEST.encode(), "application/manifest+json")
        if p in ("/", "/index.html"):
            return self._manda(200, pagina(), "text/html; charset=utf-8",
                               {"cache-control": "no-store, no-cache, must-revalidate"})
        self._json({"errore": "non trovato"}, 404)

    def do_POST(self):
        try:
            n = int(self.headers.get("content-length", 0))
        except Exception:
            n = 0
        if n > MAX_CORPO:
            return self._json({"errore": "troppo grande"}, 413)
        try:
            body = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(body, dict):
                raise ValueError
        except Exception:
            return self._json({"errore": "dati"}, 400)
        p = self.path.split("?")[0]
        ip = self._ip()

        # ---------- senza codice: creare l'account ----------
        if p in ("/setup", "/registra"):
            nome = re.sub(r"\s+", " ", str(body.get("nome", ""))).strip()[:30]
            if not nome:
                return self._json({"errore": "Scrivi il tuo nome"}, 400)
            if MODO_LOCALE:
                if account_locale().get("code"):
                    return self._json({"errore": "Nova è già configurata"}, 403)
                acc = {"nome": nome, "sync": True}
                try:
                    r = chiedi_centro("/registra", {"nome": nome})
                    if not r.get("code"):
                        raise RuntimeError(r.get("errore") or "?")
                    acc["code"], acc["hub"] = r["code"], indirizzo_centro()
                except Exception:
                    # centro spento: account solo su questo PC (si potrà collegare dopo)
                    acc["code"], acc["sync"] = nuovo_codice(nome), False
                _scrivi_json(ACCOUNT_FILE, acc, privato=True)
                return self._json({"code": acc["code"], "nome": nome, "sync": acc["sync"]})
            primo = not utenti()
            if p == "/setup" and not primo:
                return self._json({"errore": "Nova è già configurata"}, 403)
            if not primo:
                if len(utenti()) >= MAX_ACCOUNT:
                    return self._json({"errore": "Nova è piena: non si possono creare altri account"}, 403)
                if troppi("reg:" + ip, 3, 3600) or troppi("reg:tutti", 15, 3600):
                    return self._json({"errore": "Troppi account creati, riprova tra un'ora"}, 429)
                segna("reg:" + ip)
                segna("reg:tutti")
            uid, code = crea_utente(nome, capo=(primo and p == "/setup"))
            print("nuovo account:", uid, nome, flush=True)
            return self._json({"code": code, "nome": nome})

        if p == "/collega" and MODO_LOCALE:
            # Ho già un codice (fatto dal telefono o da un altro PC): collego questo PC al mio account.
            code = str(body.get("code", "")).strip().lower()
            if troppi("err:" + ip, 20, 600):
                return self._json({"errore": "Troppi tentativi, aspetta 10 minuti"}, 429)
            try:
                r = chiedi_centro("/io", {}, code)
            except urllib.error.HTTPError:
                segna("err:" + ip)
                return self._json({"errore": "Codice sbagliato"}, 401)
            except Exception:
                return self._json({"errore": "Il centro di Nova non risponde, riprova più tardi"}, 503)
            acc = account_locale()
            vecchio = acc.get("code")
            acc.update({"code": code, "nome": r.get("nome", ""), "sync": True, "hub": indirizzo_centro(),
                        "hubRev": 0, "inviatoRev": 0})
            _scrivi_json(ACCOUNT_FILE, acc, privato=True)
            return self._json({"ok": True, "nome": acc["nome"], "cambiato": bool(vecchio and vecchio != code)})

        # ---------- da qui serve il codice ----------
        chi = self._chi()
        if not chi:
            return self._json({"errore": "codice"}, 401)
        uid, nome, capo = chi

        if p == "/io":
            out = {"nome": nome, "capo": capo, "centro": not MODO_LOCALE, "link": LINK_TELEFONO, "versione": VERSIONE}
            if MODO_LOCALE:
                acc = account_locale()
                out.update({"sync": bool(acc.get("sync")), "syncOk": _stato_sync["ok"],
                            "syncErrore": _stato_sync["errore"]})
            return self._json(out)

        if p == "/chats/sync":
            return self._json(sincronizza(uid, body))

        if p == "/titolo":
            return self._json({"titolo": titolo_per(str(body.get("testo", "")))})

        if p == "/chat":
            modo = body.get("modo", MODO_DEFAULT)
            if modo not in MODELLI:
                modo = MODO_DEFAULT
            storia = body.get("storia") or []
            if not isinstance(storia, list):
                return self._json({"errore": "dati"}, 400)
            mani = capo   # sul centro solo il proprietario può far eseguire comandi sul Mac
            try:
                if modo == "ultra" and MODO_LOCALE:
                    # Ultra gira sul centro: gli passo la domanda col mio codice
                    r = chiedi_centro("/chat", {"storia": storia, "modo": "ultra"}, account_locale().get("code"), timeout=600)
                    testo = r.get("risposta") or ("errore: " + str(r.get("errore")))
                else:
                    if not capo and troppi("chat:" + uid, 60, 3600):
                        return self._json({"errore": "Hai scritto tanto! Aspetta un po' e riprova."}, 429)
                    segna("chat:" + uid)
                    testo = chiama_con_ricerca(storia, modo, nome, mani)
            except Exception as e:
                return self._json({"errore": str(e)[:200]})
            cmd = None
            if mani:
                for riga in testo.splitlines():
                    r = riga.strip()
                    if r.upper().startswith("ESEGUI>"):
                        cmd = r[7:].strip().lstrip(">").strip()
                        break
            if cmd:
                return self._json({"comando": cmd})
            return self._json({"risposta": testo})

        if p == "/esegui":
            if not capo:
                return self._json({"errore": "Solo il proprietario può eseguire comandi"}, 403)
            cmd = str(body.get("comando", "")).strip()
            if not cmd:
                return self._json({"output": "(nessun comando)"})
            shell = ["/bin/zsh", "-lc", cmd] if os.path.exists("/bin/zsh") else (
                ["powershell", "-NoProfile", "-Command", cmd] if os.name == "nt" else ["/bin/bash", "-lc", cmd])
            try:
                pr = subprocess.run(shell, capture_output=True, text=True, timeout=90, cwd=BASE)
                out = (pr.stdout or "") + (("\n[errori]\n" + pr.stderr) if pr.stderr else "")
                out = out.strip() or f"(nessun output, codice {pr.returncode})"
            except subprocess.TimeoutExpired:
                out = "(il comando ci ha messo troppo, interrotto dopo 90s)"
            except Exception as e:
                out = "errore: " + str(e)[:300]
            return self._json({"output": out[:4000]})

        self._json({"errore": "non trovato"}, 404)


if __name__ == "__main__":
    migra_versione1()
    if MODO_LOCALE:
        threading.Thread(target=ciclo_sync_locale, daemon=True).start()
        threading.Thread(target=ciclo_aggiorna, daemon=True).start()
        ascolta = "127.0.0.1"      # sul PC di qualcuno: solo da quel PC
    else:
        ascolta = "127.0.0.1"      # sul Mac: da fuori si entra solo dal Funnel/tunnel
    print("Nova %s su http://%s:%d  (versione %d)" % ("LOCALE" if MODO_LOCALE else "CENTRO", ascolta, PORTA, VERSIONE), flush=True)
    ThreadingHTTPServer((ascolta, PORTA), H).serve_forever()
