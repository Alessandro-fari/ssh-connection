# Architettura — SSH Connection Manager

Documento di riferimento sull'architettura interna e sul funzionamento dell'applicazione.
Per funzionalità, installazione e configurazione utente vedere il [README](../README.md).
Per la cronologia delle modifiche vedere il [CHANGELOG](../CHANGELOG.md).

> **Regola**: ogni modifica al codice va registrata nel `CHANGELOG.md`; se cambia
> l'architettura (nuovi moduli, nuovi flussi, cambi di responsabilità), va aggiornato
> anche questo documento.

## Panoramica

Applicazione Python per Windows che vive nella system tray e gestisce connessioni SSH
verso ambienti TEST e PROD, con jump host (bastion), tunnel automatici, inserimento
mirato della password nel terminale e stato live delle connessioni.

```
                    ┌─────────────────────────┐
                    │        main.py          │  entry point, logging,
                    │    SshConnectionApp     │  CLI (--test-host, --list-hosts)
                    └───────────┬─────────────┘
                                │
                ┌───────────────┴────────────────┐
                │      gui/tray_icon_manager     │  icona tray + menu dinamico
                │  (pystray + refresh loop 2s)   │  hot-reload di ~/.ssh/config
                └──┬─────────┬──────────┬────────┘
                   │         │          │
     ┌─────────────┴──┐ ┌────┴────────┐ │  ┌──────────────────────┐
     │ gui/           │ │ gui/        │ │  │ ssh/ssh_launcher     │
     │ win32_menu_    │ │ hotkey_     │ │  │  (jump host auto,    │
     │ bitmaps        │ │ manager     │ │  │   attesa tunnel,     │
     │ (icone native  │ │ (Ctrl+Shift │ │  │   keepalive)         │
     │  HMENU)        │ │  +Space)    │ │  └───┬────────┬─────────┘
     └────────────────┘ └──────┬──────┘ │      │        │
                               │        │ ┌────┴────┐ ┌─┴──────────────┐
                               ▼        │ │ ssh/     │ │ config/        │
                    ┌──────────────────┐│ │ connec-  │ │ config_loader  │
                    │ gui/search_dialog││ │ tion_    │ │ (+ security/   │
                    │ (WinForms in PS  ││ │ tracker  │ │  crypto_util)  │
                    │  processo separ.)││ │ (psutil) │ └────────────────┘
                    └────────┬─────────┘│ └──────────┘
                             │          │
                             └──────────┼──→ SshLauncher.connect (riusa)
                                        │
                          ┌─────────────┴────────────┐
                          │ ssh/ssh_config_parser    │  parsing ~/.ssh/config
                          │                          │  sezioni TEST / PROD
                          └──────────────────────────┘
```

## Moduli

### `main.py` — entry point
- Classe `SshConnectionApp`: configura il logging su `~/ssh_connection_debug.log`,
  nasconde la console quando gira come exe (PyInstaller, `sys.frozen`), mostra
  notifiche/errori con `MessageBoxW`, carica la configurazione e avvia la tray.
- CLI: `--list-hosts` (elenca gli host per sezione), `--test-host <nome>` (test di
  connessione), default = daemon con system tray.

### `ssh/ssh_config_parser.py` — parsing di `~/.ssh/config`
- Legge il file e classifica gli host in sezioni **TEST** e **PROD** in base ai
  commenti di intestazione (`# ... TEST ...` / `# ... PROD ...`).
- Restituisce ogni sezione ordinata (`sort_hosts`): jump host `login*` in cima, poi
  gli altri in ordine alfabetico senza distinguere maiuscole e minuscole, senza
  doppioni. È l'ordine di menu, popup, Impostazioni e "Cerca file".
- Ignora gli host wildcard (`*`). Nessuna cache: viene ri-parsato a ogni richiesta,
  ed è questo che rende possibile l'hot-reload della configurazione.

### `ssh/ssh_config_editor.py` — modifica di `~/.ssh/config` dalle Impostazioni
`SshConfigDocument` tiene le **righe del file così come sono** e ogni operazione tocca solo
le righe necessarie (riga `Host`, direttive `HostName`/`Port`, un `LocalForward` del jump
host), copiando l'indentazione delle righe vicine: commenti, tab, CRLF, BOM, blocchi
wildcard e direttive commentate restano intatti. Il file non viene mai rigenerato.
- **Modello** (lo stesso che usa il launcher): sezioni TEST/PROD dai commenti, con la
  stessa regola di `SshConfigParser`; jump host = primo `login*` della sezione. Un host
  *tunnel* ha `HostName localhost` + `Port P`, e sul jump host c'è
  `LocalForward P destinazione:porta`. Gli host *diretti* hanno un HostName proprio. La
  descrizione è il blocco di commenti subito sopra `Host`.
- **Blocchi**: da `Host`/`Match` al successivo, escluse righe vuote finali e commenti non
  indentati (intestazioni di sezione, note tra blocchi).
- `hosts()` → `HostEntry` (kind `jump`/`tunnel`/`direct`, `duplicate` se il nome ha più
  blocchi: ssh usa il primo, quindi non è modificabile da qui).
- `add_host(env, …)`: prima porta libera dopo i tunnel del jump host
  (`next_free_port`, salta le porte locali usate ovunque nel file), blocco Host in fondo
  alla sezione, tunnel dopo l'ultimo `LocalForward` del jump host.
- **Porte inoltrate dell'host** (`LocalForward` nel *suo* blocco, oltre al tunnel):
  `forwards(name)` → `PortForward` (porta locale, destinazione, porta remota,
  descrizione = commenti subito sopra la riga, escluse le direttive commentate; `origin`
  = indice di provenienza). `check_forwards(name, env, list, current)` normalizza e
  restituisce gli avvisi: errore se la porta locale è un tunnel di un jump host, è doppia
  nell'host o è inoltrata da un blocco wildcard che si applica all'host (`fnmatch` sui
  pattern `Host`, con `!negazione`); avviso se la usa un altro host (le due sessioni non
  si aprono insieme). Le porte già nel file e non toccate non vengono ricontrollate.
  `set_forwards(name, list)` confronta per `origin`: le righe intatte restano, quelle
  cambiate sono riscritte sul posto, quelle eliminate escono con il loro commento, le
  nuove vanno in fondo al corpo del blocco.
- `update_host` / `delete_host` / `set_jump_hostname`. Validazioni con `ConfigError`
  (messaggio in italiano): nome unico e senza spazi o jolly, porte 1-65535 e libere, una
  descrizione non può nominare l'altro ambiente (il parser la leggerebbe come intestazione
  di sezione), il jump host non si rinomina né si elimina.
- `save()`: rifiuta se il file è cambiato su disco dopo `load()`, scrive `config.bak`
  e poi sostituisce il file in modo atomico (`.tmp` + `os.replace`).

### `ssh/ssh_launcher.py` — apertura delle connessioni
Flusso di `connect(name)` (eseguito in un thread in background per non bloccare il menu):
1. **Jump host automatico**: determina il jump host (`login_*`) della sezione a cui
   appartiene l'host; se non risulta attivo nel tracker (e il tunnel non è già aperto
   da un'altra istanza, verificato con un probe TCP sulla porta locale), lo lancia prima.
2. **Attesa tunnel**: se l'host passa per un tunnel `LocalForward` del jump host, fa
   polling sulla porta locale finché accetta connessioni (timeout 120 s, generoso per
   permettere l'inserimento manuale del token 2FA).
3. **Lancio**: apre un nuovo terminale con `powershell -NoExit -Command ssh user@host`
   (`CREATE_NEW_CONSOLE`), così il PID del processo che possiede la console è noto —
   requisito sia per l'iniezione mirata della password sia per il tracking dello stato.
   Usa preferibilmente l'OpenSSH di Windows (`C:\Windows\System32\OpenSSH\ssh.exe`)
   perché risolve `~/.ssh/config` via `%USERPROFILE%` (l'ssh di Git usa `HOME`, che in
   questo ambiente punta altrove).
   **Porte nuove a caldo**: se il jump host è attivo ma la porta di `name` non è aperta,
   `add_missing_forwards(jump)` aggiunge alla sessione i `LocalForward` mancanti scrivendo
   nella sua console `~C` + `-L` (`ConsoleInjector.add_local_forward`). I login sono lanciati
   con `-o EnableEscapeCommandline=yes`, necessario da OpenSSH 9.2.
4. **Password**: delega a `ConsoleInjector.inject_password(pid, password)`.
5. **Keepalive**: sui jump host, dopo il login (incluso il token 2FA) invia
   `watch -n 240 date` al prompt della shell per tenere vivi sessione e tunnel.

`_launch(name, ...)` è parametrico e riusato sia dai click normali sia dal flusso Init:
- `hidden=True` apre la console con finestra nascosta (`STARTUPINFO` con `SW_HIDE`, più
  `ConsoleInjector.hide_console_window` come rete di sicurezza quando il terminale
  predefinito è Windows Terminal, che ignora `wShowWindow`). Resta una console reale,
  quindi l'iniezione via `AttachConsole` continua a funzionare.
- `secrets` è la sequenza di segreti da iniettare (default `[password]`; i login di Init
  usano `[password, token]`); `register=False` salta il tracker (host invisibili nel
  menu); `keepalive` forza l'invio del comando keepalive.
- `launch_for_init(name, secrets, register)` è il wrapper usato dall'orchestratore Init.

### `ssh/init_orchestrator.py` — flusso "Init" (per ambiente)
Orchestrazione delle voci di menu **Init TEST** e **Init PROD**: ogni voce, dal proprio
token 2FA, apre un ambiente. Config in costante `INIT_ENVS = {TEST: {login, targets}, PROD: {...}}`
(login = jump host; targets = i due `stli*` settlement/DB dell'ambiente).
1. `start(env, notify)` avvia un thread worker con single-flight **per ambiente**
   (`_running` è un set di ambienti in corso).
2. Chiede il token con `InitOrchestrator.token_prompt`, installato dalla tray: è
   `TokenDialog.ask` (`gui/token_dialog.py`), una finestra Tk pre-caricata sul thread del
   popup, quindi istantanea e a tema. Senza tray (uso da riga di comando) resta il vecchio
   dialog **Windows Forms in un processo PowerShell separato**, che però impiega circa 3 s
   ad apparire.
3. Apre il jump host `login_*` iniettando `[password, token]` (`inject_secrets` con gating
   posizionale del cursore per distinguere prompt password → prompt token). Registrato nel
   tracker (menu lo mostra attivo, i click normali riusano i suoi tunnel).
4. Attende i tunnel e apre i due host `stli*` iniettando solo la password, con
   `register=False` → invisibili nel menu. Tutte le console sono **nascoste** e ricevono
   il keepalive. Notifica finale via balloon tray.
- **Porte nuove nel config**: il riuso del login vale solo se tutte le porte `LocalForward`
  correnti (`SessionMonitor.missing_forward_ports`) sono in ascolto; altrimenti login e
  target vengono chiusi e riaperti col nuovo token, così basta rilanciare Init.
- **Perché due bottoni**: un singolo token SecurID autentica un solo login (il server
  rifiuta il riuso: *"Invalid username or password"* in sequenza, *"Session not started
  or timedout"* in contemporanea). Serve un token fresco per ambiente.
- **Deadlock evitato**: `_lock` è un `RLock` — `start()` lo tiene e chiama `_live_procs()`
  che lo riacquisisce; con un `Lock` semplice si bloccava il thread principale della tray.
- `InitOrchestrator` tiene la lista dei PID spawnati per terminarli all'uscita dell'app
  (`shutdown()` da `quit_application`, con `kill_console` che uccide anche `ssh.exe`),
  dato che le console nascoste non hanno finestra.
- **Login fallito e retry**: la console è `powershell -NoExit` e sopravvive a ssh. Per
  questo:
  - il riuso del login usa `tracker.session_alive()`, che richiede un `ssh.exe` figlio
    vivo;
  - dopo l'iniezione `_await_login()` attende la conferma (porta tunnel aperta o prompt
    shell), fallendo su `ConsoleInjector.FAILURE_MARKERS`, sull'uscita di ssh o dopo 45 s;
  - in caso di fallimento la console viene uccisa e deregistrata (`SshLauncher.discard`)
    e la notifica invita a riprovare;
  - `_discard_stale()` ripulisce le console nascoste rimaste prima di un nuovo login;
  - `_alive_sessions()` fa sì che un retry riapra solo i target mancanti o morti.
  - `_launch(hidden=True)` scarta da sé la console quando l'iniezione fallisce.

### `ssh/console_themes.py` — console PROD riconoscibili
`SshLauncher._console_preamble(name)` antepone a `ssh` (solo console visibili) il titolo
`[TEST|PROD] host` e, per PROD, lo schema colori scelto in `prod_console_theme`
(default **Ubuntu-ColorScheme**) più un banner `PRODUZIONE - host`.
`console_themes.osc_sequences()` traduce uno schema in formato Windows Terminal in
OSC 4 (palette 0-15) e OSC 10/11/12 (testo, sfondo e cursore *predefiniti*). Così
`SGR 0` e `clear` remoti restano nel tema, in Windows Terminal come in conhost.
ESC/BEL viaggiano sulla riga di comando come `|`/`!` e PowerShell li ripristina. Gli
schemi offerti sono quelli integrati più quelli del `settings.json` di Windows Terminal.

### `ssh/remote_files.py` — ricerca e download file remoti
`RemoteSession(host)`: una connessione **paramiko** per host, pigra e riusata,
serializzata da un lock e usata solo da thread worker.
- `connect()`: `SshLauncher.ensure_route()` (jump host + attesa tunnel, lo stesso
  percorso dei terminali), poi `ssh -G` per HostName/Port, credenziali da
  `ConfigLoader`. `known_hosts` è caricato come "system host keys": in sola lettura,
  mai riscritto. Chiave diversa → rifiuto; host sconosciuto → accettato e loggato.
  `login_*` escluso perché richiede il token.
- `find()`: script POSIX `sh` (`find_command`) con `find -L -iname` (`-L`: le cartelle
  applicative sui server sono catene di link simbolici), `-maxdepth 1`
  opzionale e `-exec grep -qiF` per il contenuto. Con `-printf` GNU ottiene mtime e
  dimensione, con fallback `-print`; massimo 2000 risultati; cartella inesistente
  segnalata con un marker. `cancel()` chiude il canale in corso.
- `listdir()` / `resolve_folder()`: elenco SFTP (`listdir_attr`, `stat` solo per i link
  per distinguere cartelle e link rotti). Il percorso resta **logico** (`~`, relativi e
  `..` risolti testualmente, link non risolti); cartelle prima.
- `route_ready(host)`: probe TCP della porta del tunnel, senza aprire nulla.
- `close()` è definitivo (`_closed`): un `connect()` ancora in corso scarta la
  connessione; `_close_client()` è la pulizia interna.
- `download()`: SFTP su file `.part`, rinominato a fine trasferimento.
- Gli errori per l'utente sono `RemoteError`, con messaggio in italiano.

### `gui/file_search_dialog.py` — finestra "Cerca file" (navigazione + ricerca)
**Navigazione come WinSCP** (modalità `browse`): `_navigate(folder)` elenca via
`RemoteSession.listdir`, con la pila `_back` per ◀; ▲/Backspace salgono
(`parent_path`), ⌂ va a `~`, la barra del percorso è editabile (cronologia in
`file_search_paths`). Nome digitato → filtro locale (`name_matches`, stesse regole di
`glob_for`); Invio/Cerca → `find` dalla cartella corrente (modalità `search`, colonna
Cartella e banner visibili, "Vai alla cartella"). L'elenco automatico di un host appena
scelto parte dopo `AUTO_LIST_DELAY_MS` e solo se `route_ready(host)`; altrimenti serve
un'azione esplicita, che può aprire il login come un terminale. Lo stato occupato è per
sessione (`_busy_session`): cambiare host chiude la sessione, sblocca la UI e i
risultati tardivi della vecchia vengono scartati.

`Toplevel` dello stesso root Tk di `SearchPopup`, costruita e pilotata tramite
`run_on_ui`. Aperta dalla voce tray "Cerca file..." o da **Ctrl+F** nel popup host
(`on_file_search`). A sinistra il pannello host (superficie `nav`): campo filtro,
selettore segmentato Tutti/TEST/PROD e `ListView` con Preferiti, Recenti e ambienti e le
icone di stato (`SearchPopup.active_hosts()`). A destra: titolo con chip TEST/PROD, barra
percorso con pulsanti icona (con tooltip), filtri con placeholder, tabella, stato e azioni. Le righe vengono dalle stesse funzioni del popup
(`build_host_rows` / `fill_host_listbox` / `next_host_row` in `search_dialog.py`),
quindi i due elenchi si comportano allo stesso modo. La riga selezionata è l'host
attivo: filtrare sceglie la corrispondenza migliore; frecce e clic cambiano host; Ctrl+D
aggiorna i preferiti condivisi. Una ricerca riuscita aggiorna i Recenti. Ogni
operazione di rete gira su un thread worker (`_run_async`) e i risultati tornano via
`run_on_ui`; se l'host è cambiato nel frattempo vengono scartati. Una sola operazione
alla volta. "Apri" funziona come WinSCP: copia in `OPEN_DIR/<host>/<id>/`, apertura con
l'editor scelto (`gui/text_editor.py`; se l'utente annulla "Apri con" la copia viene tolta
subito), cancellazione alla chiusura del processo. Se il processo vive meno di 5 s
(`EDITOR_HANDOFF_SECONDS`) il file è passato a una finestra già aperta (Blocco note di
Windows 11 a schede, Notepad++, VS Code): la copia resta a `purge_open_dir()`, chiamata
all'uscita dalla tray e alla creazione del dialog. La cronologia delle cartelle è salvata
per host in `file_search_paths`.

### `ssh/console_injector.py` — iniezione mirata nella console (Win32)
Il componente più delicato. Scrive il testo **direttamente nel buffer di input della
console del PID target** (`AttachConsole` + `WriteConsoleInputW`), quindi la password
finisce solo in quel terminale, indipendentemente dal focus:
- Legge lo screen buffer (`ReadConsoleOutputCharacterW`) per attendere il vero prompt
  (`password/passphrase/passcode`) invece di dormire un tempo fisso; risponde `yes`
  automaticamente al prompt host-key (`yes/no`).
- `inject_secrets(pid, [s1, s2, ...])` risponde a una sequenza di prompt, un segreto per
  prompt (es. password poi token 2FA); `inject_password` ne è il caso a un solo segreto.
  I prompt successivi al primo sono riconosciuti richiedendo che il cursore sia avanzato
  a una **nuova riga** rispetto al prompt precedente (gate posizionale), così lo stesso
  prompt non viene mai risposto due volte anche se il testo del prompt 2FA è variabile.
- L'attach alla console è stato **process-wide**: un lock globale serializza le
  iniezioni; l'attesa del prompt shell per il keepalive attacca solo a brevi raffiche
  per non bloccare iniezioni concorrenti.
- Dopo ogni operazione ri-attacca la console originale (via PID di un processo fratello).

### `ssh/connection_tracker.py` — stato delle connessioni
- Registro `host -> [(pid, create_time)]` dei processi PowerShell che ospitano le
  sessioni ssh. Una connessione è attiva finché il processo è vivo (psutil).
- Il `create_time` protegge dal riuso dei PID. Istanza condivisa `tracker` usata da
  launcher e tray.
- `session_alive(host)`/`ssh_child_alive(pid)`: più stretti di `is_active`, perché
  richiedono il processo ssh vivo sotto la console. Il nome è in `SSH_PROCESS_NAMES`
  (i test lo puntano a un binario di sistema eseguito sul posto, mai copiato o
  rinominato).
- `kill_console(pid)` uccide console + ssh e li marca con `expect_exit`, così il
  monitor non li segnala come chiusure inattese.

### `ssh/session_monitor.py` — notifiche sulle sessioni
Thread `SessionMonitor` (tick 3 s) avviato/fermato dalla tray. Sorgenti: le console
del tracker e quelle nascoste di Init (`InitOrchestrator.hidden_entries`).
- **Connessione chiusa**: tiene un handle `OpenProcess(SYNCHRONIZE)` su ogni ssh per
  leggerne l'exit code. Visibile → notifica solo su 255 con console ancora aperta;
  nascosta → sempre, e uccide la console orfana; ignora le uscite attese e gli host
  di un Init in corso (`busy_hosts`).
- **Tunnel perso** (ogni 10 s): porte LocalForward da `ssh -G host` (cache per
  mtime del config) confrontate con le porte in LISTEN di qualsiasi ssh
  (`psutil.net_connections`). La tabella può essere incompleta su alcune build di
  Windows, quindi una porta che non elenca viene verificata con un bind di prova su
  127.0.0.1 (`_port_up`/`_port_in_use`): niente connessioni, nessun traffico verso
  l'host remoto. Notifica su perdita o su mancato bind dopo 30 s di grace; una sola
  volta finché non si ripristina.
- Il keepalive fallito è segnalato da `SshLauncher._run_keepalive` (evento puntuale).

### `notifications.py` — sink delle notifiche
`notify(kind, title, msg)` usabile da qualsiasi modulo senza dipendere da pystray;
la tray installa il balloon con `set_sink()`. Filtra per tipo secondo
`AppSettings` (`init`, `connection_lost`, `tunnel_lost`, `keepalive_failed`).

### `gui/tray_icon_manager.py` — interfaccia tray
- **Stato nel menu**: "Init TEST / PROD" prendono bitmap e suffisso da `InitOrchestrator.status`
  (off / running / partial / active, parte dello stato del refresh loop); TEST / PROD diventano
  verdi con sessioni attive; i gruppi con `group_styles[g].color` hanno il bitmap `group:#rrggbb`.
- Icona pystray: blu quando idle (**gialla** se l'app gira dai sorgenti o dall'exe DEBUG, `is_debug_run`), verde con badge contatore quando ci sono connessioni.
- **Menu dinamico**: a ogni rebuild ri-parsa `~/.ssh/config` e legge lo stato dal
  tracker → hot-reload della config senza riavvio. Ogni sottomenu TEST/PROD ha ora
  una voce **"Cerca..."** in cima (senza bitmap di stato) che apre il `SearchPopup`
  pre-filtrato a quell'ambiente. La voce di primo livello **"Cerca host..."**
  espone la scorciatoia: il testo contiene un `	` e Windows allinea a destra
  in grigio ciò che segue (hint acceleratore nativo). pystray passa `text`
  dritto a `MENUITEMINFO.dwTypeData`, quindi nessuna chiamata Win32 aggiuntiva;
  il label sta in `HotkeyManager.SHORTCUT_LABEL`, accanto alla `RegisterHotKey`,
  per non divergere dai tasti registrati.
- **Ricerca host**: il `SearchPopup` è costruito **una sola volta** in
  `init_tray` (`_ensure_search_popup`, finestra nascosta) e riusato per sempre;
  `_open_search(initial_env)` si limita a mettere una richiesta sulla coda del
  thread Tk e ritorna subito, quindi né la tray né l'hotkey si bloccano mai.
  `host_provider=_search_hosts` ri-parsa `~/.ssh/config` a ogni apertura
  (hot-reload). Alla conferma, `_on_search_selected` lancia
  `connect_to_host(host)` su un thread separato — bloccante, non deve girare
  sul thread Tk — riusando jump host automatico, attesa tunnel, iniezione
  password e keepalive: nessuna logica di lancio nuova.
- **Hotkey globale**: `HotkeyManager` avviato in `init_tray`, fermato in
  `quit_application`/`stop` (che chiudono anche il popup). Il callback
  `_on_global_hotkey` mostra il popup con l'ambiente salvato nelle preferenze.
- **Refresh loop** (2 s): ridisegna icona e menu solo quando cambia lo stato
  (mtime del config + set degli host attivi); non tocca mai il menu mentre è aperto
  (rilevato via `GetGUIThreadInfo`, per evitare flicker).
- Linguaggio visivo: TEST = cerchi (bianco freddo idle / verde connesso),
  PROD = quadrati (ambra idle / verde connesso).
- **Preferiti/Recenti** in cima: intestazione disabilitata "Preferiti" + host con
  bitmap di stato (voci di primo livello nel `_bitmap_plan` con `children=None`),
  poi il sottomenu "Recenti". `connect_to_host` registra il recente. Lo stato del
  refresh loop include l'mtime del file preferenze.
- **Impostazioni**: `_ensure_settings_dialog` crea il `SettingsDialog` sul thread Tk
  del popup (pre-warm in `init_tray`). `_apply_settings` applica rebind della
  hotkey, avvio automatico e salva in `AppSettings`, restituendo un messaggio
  d'errore al dialog se qualcosa fallisce.

### `gui/hotkey_manager.py` — hotkey globale (Win32)
Binding configurabile (default **Ctrl+Shift+Space**): `parse_binding` /
`format_binding` convertono stringhe tipo `"Ctrl+Alt+K"` (almeno un modificatore,
eccetto i tasti F). `start()` restituisce se la registrazione è riuscita;
`rebind()` ripristina il binding precedente se il nuovo è occupato.
Registra la hotkey globale e notifica la tray quando
viene premuto. pystray possiede il message loop della tray sul thread principale
e non espone hook, quindi l'hotkey gira su un **thread dedicato** con il suo
message loop Win32 (`GetMessage`):
- `RegisterHotKey(NULL, id, MOD_CONTROL|MOD_SHIFT|MOD_NOREPEAT, VK_SPACE)`:
  handle NULL = Windows instrada `WM_HOTKEY` al thread che ha registrato, anche
  in background. `MOD_NOREPEAT` evita la ripetizione se l'utente tiene premuto.
- Loop `GetMessage`: su `WM_HOTKEY` invoca il callback (sul thread hotkey);
  `PostThreadMessageW(WM_USER_STOP)` da `stop()` lo interrompe.
- `UnregisterHotKey` in uscita. Se la registrazione fallisce (es. altro app
  ha già quel binding, errore 1409) lo logga e non va in crash.

### `gui/search_dialog.py` — popup di ricerca host
- Lanciatore senza cornice (`overrideredirect`, angoli arrotondati DWM, 700×560, centrato). Si
  nasconde con Esc o quando il fuoco passa altrove (`_dismiss_if_left`, solo dopo averlo avuto).
Popup **tkinter pre-caricato su un thread dedicato** (`SearchPopup`).

*Perché non più WinForms/PowerShell*: la prima versione lanciava un processo
PowerShell STA con `Add-Type -AssemblyName System.Windows.Forms`. Avvio di
`powershell.exe` + caricamento degli assembly = **~1.5-3 s a ogni pressione
dell'hotkey**, inaccettabile per un popup "digita e salta all'host"; in più la
`ListBox` owner-drawn si rompeva perché PowerShell spacchettava le hashtable
delle righe diversamente dal previsto (il dialog di fatto non funzionava).

- **Pre-warm**: un unico `Tk()` nascosto viene creato all'avvio dell'app sul
  thread `SearchPopup` con il suo `mainloop`. Aprire = `deiconify()` +
  `SetForegroundWindow()`: **istantaneo**, nessun processo, nessun assembly,
  nessun widget da costruire. Chiudere fa solo `withdraw()`, così la seconda
  apertura è veloce quanto la prima.
- **Threading**: Tcl non è thread-safe, quindi solo il thread del popup tocca
  Tk. Gli altri thread (menu tray, thread hotkey Win32) mettono la richiesta in
  una `queue.Queue` drenata da un poll `after(50 ms)`. `show()`/`stop()` sono
  quindi chiamabili da qualsiasi thread e ritornano subito.
- **Foreground**: un processo non in foreground non può alzare una finestra.
  Sul percorso hotkey Windows concede il diritto a chi riceve `WM_HOTKEY`; per
  il percorso menu si usa comunque il trucco `AttachThreadInput` prima di
  `SetForegroundWindow` (helper `_force_foreground`).
- **UI** (stile Windows 11, `gui/widgets.py`): `SearchEntry` con lente e placeholder +
  selettore segmentato Tutti/TEST/PROD + `ListView` dei risultati. Ogni host ha l'icona di
  stato del menu tray (cerchio TEST, quadrato PROD, verde se connesso, da
  `status_provider` = `tracker.active_hosts`); i separatori sono titoli di sezione
  piccoli, saltati dalla navigazione. Nel piè di pagina: conteggio host e tasti.
- **Righe condivise**: `build_host_rows()` (sezioni Preferiti/Recenti/ambienti, filtro,
  rilevanza), `fill_host_listbox(listview, rows, favorites, active)` e `next_host_row()`
  sono funzioni di modulo, riusate dal pannello host di "Cerca file".
- **Filtro**: sottostringa case-insensitive, riapplicata a ogni keystroke
  (`trace_add("write")`) e a ogni cambio combo, con ordinamento per rilevanza
  (`_rank`: esatto < prefisso < confine di parola < sottostringa).
- **Tastiera**: ↑/↓ (e PagSu/PagGiù, 10 righe) saltano i separatori via
  `_next_host`, `Invio` connette, `Esc` chiude; i binding stanno su root,
  entry, listbox e combo, così funzionano senza mai lasciare il campo di
  ricerca. Doppio click sulla lista connette.
- **Persistenza**: `~/.ssh_connection_prefs.json` salva l'ultimo ambiente
  scelto **esplicitamente** dall'utente. Aprire "Cerca..." dal sottomenu TEST
  (env forzato) senza toccare la combo **non** sovrascrive il default: il flag
  `_env_touched` è alzato solo da un cambio del selettore (`_on_env_changed`).
- **Smoke test manuale**: `py -m ssh_connection.gui.search_dialog` apre il
  popup con una lista host fittizia.

### `gui/settings_dialog/` — dialog Impostazioni
**Struttura (pacchetto)**: `SettingsDialog` era un unico file di ~2500 righe; ora è un pacchetto
con una **classe coordinatrice** e **un mixin per pagina** (pattern standard per spezzare una
"god class" Tk senza cambiare come le parti si parlano: tutte condividono `self`, cioè le copie di
lavoro del dialog). `from ssh_connection.gui.settings_dialog import SettingsDialog` (e `HostForm`,
`ForwardForm`, `ImportForm`, `PAGES`, `binding_from_keys`, `LOG_FILE`) resta valido: li riesporta
`__init__.py`.

| Modulo | Contenuto |
|---|---|
| `dialog.py` | `SettingsDialog`: stato, costruzione finestra, `_load_values`, `collect`, `_save` e scrittura dei file |
| `views.py` | `SubView` e `ViewsMixin`: le schermate interne (al posto delle finestre popup) |
| `dialogs.py` | `PickersMixin`: schermate a una domanda (`_ask_text`, `_pick_names`, `_pick_hosts`) |
| `hotkey.py` | `binding_from_keys` e `HotkeyMixin` (cattura della scorciatoia) |
| `page_general.py`, `page_inventory.py` | Generale (con Notifiche e Terminali) e la sezione "File di configurazione" |
| `page_appearance.py`, `page_hosts.py`, `page_account.py` | Aspetto, Host, Utente e password |
| `page_favorites.py`, `page_groups.py`, `page_backup.py`, `page_info.py` | Preferiti, Gruppi, Backup, Info |
| `host_form.py`, `forward_form.py`, `import_form.py` | Le schermate con un form (`HostForm`, `ForwardForm`, `ImportForm`) |
| `constants.py` | `PAGES`, `LOG_FILE`, `HOTKEY_HINT`, `TERMINAL_LABELS` |

Regole per i nuovi pezzi: una nuova pagina è un mixin `page_<chiave>.py` con `_page_<chiave>(self,
page, w, tk)` aggiunto alle basi di `SettingsDialog` e a `PAGES` (`_build` la trova con `getattr`);
i form importano `SettingsDialog` solo sotto `TYPE_CHECKING` (niente import circolari).

**Schermate interne** (come le Impostazioni di Windows): le impostazioni non aprono popup.
`_new_view(titolo)` crea una `SubView` (testata con "← Indietro", `body` scorrevole, `foot`
fisso per errore e pulsanti) che prende il posto della pagina e del piè Salva / Annulla;
`_push_view` la mostra, `view.destroy()` torna a quella sotto (il form porta sta sopra il form
host, che conserva il suo stato). Esc torna indietro, Invio chiama `view.on_ok`; la barra laterale,
la chiusura della finestra e `_load_values` scartano tutte le schermate. `_wait_view` (usato
dalle schermate a una domanda) ritorna quando la schermata si chiude, così i chiamanti restano
sincroni. Restano finestre a parte solo le conferme (`messagebox`), i file dialog di Windows e
il chooser "Apri con".

`Toplevel` dello stesso root Tk del `SearchPopup`: tutte le chiamate passano da
`SearchPopup.run_on_ui(fn)`, che mette `fn` sulla coda del thread Tk. Stile Windows 11:
`Sidebar` a sinistra (comprimibile alle sole icone col pulsante ≡, `_toggle_nav`) e pagine fatte di card (`setting_row`) a destra, con Salva / Annulla in
basso. Pagine (costruite da `_page_<chiave>`): **Generale** (scorciatoia, avvio
automatico, editor dei file di testo, keepalive, timeout tunnel e, nelle sezioni in fondo, **Notifiche**
e **Terminali / Riconnessione automatica**: `_section_notifications` e `_section_sessions`; la pagina
è dentro un `widgets.ScrollFrame`, perché non entra nella finestra), **Aspetto** (tema scuro con anteprima immediata,
annullata da Annulla; schema console PROD), **Host**, **Utente e password**,
**Preferiti**, **Gruppi**, **Backup**, **Info**.
- La scorciatoia si cattura da un campo (`binding_from_keys` usa il VK di
  `event.keycode`, indipendente dal layout) e, mentre il campo ha il focus, l'hotkey
  globale è sospesa tramite il callback `hotkey_suspend`.
- **Host**: a ogni apertura carica una copia di lavoro `SshConfigDocument` del config. In
  alto gli indirizzi dei jump host; sotto la tabella degli host (jump esclusi) con
  Aggiungi / Modifica / Elimina (e la colonna "Porte inoltrate"). Aggiungi e Modifica
  aprono la schermata `HostForm`, che chiama `add_host`/`update_host` sulla copia e
  mostra i `ConfigError` nel form. Rinominare un host aggiorna anche i preferiti. In
  `HostForm` la sezione **Porte inoltrate** tiene una lista di lavoro di `PortForward`;
  ogni porta si aggiunge o modifica in `ForwardForm`, una seconda schermata che la valida
  subito con `check_forwards` e chiede conferma sugli avvisi. All'Applica host e porte
  (`set_forwards`) vanno nella copia insieme: se una delle due operazioni fallisce, le
  righe tornano allo snapshot preso prima.
  Le porte dei **blocchi condivisi** che valgono per l'host (`Host *it1pe*`, `rules[]` del JSON: i
  tunnel DB che Init TEST / PROD tiene aperti aprendo gli host settlement) sono in grigio nella
  stessa tabella e si modificano da lì: `matching_rules` + `rule_forwards` riempiono un buffer
  (`_rules`), `ForwardForm(..., rule=match)` lo modifica tramite `RuleView`
  (`check_rule_forwards`), Modifica/Elimina chiedono conferma indicando quanti host tocca, e solo
  Applica scrive con `set_rule_forwards` (nello stesso tutto-o-niente di host e porte). Una porta
  nuova può andare all'host o a un blocco condiviso (`scope_choices`). Queste API esistono sia su
  `SshConfigDocument` (righe `LocalForward` del blocco `Host <pattern>`, che deve esistere) sia su
  `InventoryDocument` (`rules[]`). Non c'è una sezione separata per i tunnel di Init: se l'host è
  in `INIT_ENVS[env]["targets"]` (`_init_targets`), il form lo dice.
- **Utente e password**: campi (password mascherata, con mostra/nascondi) letti con
  `ConfigLoader.read_maven_credentials_raw()`.
- **Salva**: `collect()` valida le preferenze; gli indirizzi dei jump host vanno nella
  copia; `on_save` (tray) può rifiutare le preferenze con un messaggio; poi
  `_write_files()` scrive il config solo se `dirty` (con backup) e le credenziali solo se
  cambiate (entrambi i campi obbligatori). Qualunque errore resta nel piè di pagina e il
  dialog resta aperto. A salvataggio riuscito il dialog **resta aperto** comunque: `_save` ricarica le copie
  di lavoro da disco (`_load_values`) e mostra "Impostazioni salvate." (ruolo `ok`, per 4 s;
  `_sync_footer_role` rende rossi gli errori). **Annulla** non scrive nulla: la copia viene ricaricata alla
  prossima apertura.
- I preferiti si modificano su una copia di lavoro (Aggiungi / Rimuovi / Su / Giù).
- **Preferito e gruppi dal form host**: `HostForm._build_membership` aggiunge la sezione "Preferiti e
  gruppi" (interruttore, una casella per gruppo, campo "Nuovo gruppo"). `_ok` convalida il nome del
  nuovo gruppo con `_group_name_error` *prima* di toccare il config; dopo l'esito, e dopo l'eventuale
  `_host_renamed`, `_apply_membership` aggiorna le copie di lavoro `_favorites` e `_groups` con il nome
  definitivo. Si scrive con Salva, come il resto.
- I pulsanti **Apri** (config, credenziali, preferenze, log) passano da
  `text_editor.open_text`. Se lì si sceglie "Sempre", la combo di Generale si aggiorna.

### `gui/text_editor.py` — con quale programma aprire i file di testo
Un unico editor per tutti i file di testo dell'app: gli "Apri" delle Impostazioni e i file
aperti da "Cerca file". È una scelta dell'app, non l'associazione di Windows: il config non
ha estensione, i file remoti ne hanno di ogni tipo (`.log`, `.out`, `.1`, `.xml`…), e serve
l'handle del processo per cancellare la copia temporanea.
- Preferenza `text_editor` (percorso dell'.exe; `""` = "Chiedi ogni volta", il default).
- `find_editors()`: Blocco note, i programmi che Windows associa a `.txt` e `.log`
  (`AssocQueryStringW`, che rispetta la scelta dell'utente: qui Notepad++ e klogg),
  Notepad++, VS Code, Sublime da App Paths o dai percorsi standard, senza doppioni e con
  l'indicazione "(predefinito di Windows per …)".
- `EditorChooser.ask()`: modale "Apri con" (thread Tk, `wait_window`) con l'elenco,
  "Sfoglia..." per un altro .exe, **Annulla / Solo questa volta / Sempre**. "Sempre" salva
  la preferenza; doppio clic e Invio valgono come "Solo questa volta".
- `resolve_editor()` (editor salvato, se esiste ancora, oppure la scelta) e `launch()`
  (`Popen [exe, file]`; se fallisce prova l'associazione di Windows e restituisce None).
  `open_text()` le combina.

### `gui/token_dialog.py` — token 2FA di Init TEST / Init PROD
Una `Toplevel` per ambiente sul root Tk del `SearchPopup`, costruita nascosta in
`init_tray` (`_install_token_prompt`, che imposta `InitOrchestrator.token_prompt`). Aprirla
è un `deiconify`, circa 0,1 s contro i circa 2,8 s del processo PowerShell + WinForms +
`Add-Type` C# di prima. Segue tema e DPI dell'app. `ask(env, timeout)` è chiamata dal
thread worker di Init e aspetta su un `threading.Event` la risposta, data sul thread Tk da
Connetti/Invio (token), Annulla/Esc/chiusura (None) o dal timeout. Una finestra per
ambiente, così TEST e PROD possono aspettare insieme. Chiamarla dal thread Tk è rifiutato
perché lo bloccherebbe. Il campo viene svuotato a ogni chiusura.

### `gui/widgets.py` — componenti in stile Windows 11
Mattoncini riusati da popup, "Cerca file" e Impostazioni, tutti registrati su `theme`:
`Button` (secondario con bordo da 1 px ottenuto con una cornice, perché `tk.Button` su
Windows non disegna l'highlight; `primary`; `danger`; `subtle`), `IconButton` (glifi Segoe
Fluent Icons / MDL2, con `Tooltip`), `Card` + `setting_row`, `Toggle` (interruttore
legato a una `BooleanVar`), `Segmented`, `SearchEntry`, `Sidebar`, `ScrollFrame` (area scorrevole: barra solo quando serve, rotella solo con il
puntatore sopra, contenuto in `.inner` alla larghezza dell'area) e `ListView`, una
`ttk.Treeview` con l'API della `tk.Listbox` usata dai dialog (`insert`, `delete(0, "end")`,
`curselection`, `selection_set`, `see`…). `<<ListboxSelect>>` parte solo per le selezioni
dell'utente, come in una Listbox, non per `selection_set()`. Le immagini (icone di stato,
cartella/file, interruttore) sono disegnate con PIL sovracampionato 4x e messe in cache per
tema e scala.

### `gui/theme.py` — tema e DPI delle finestre Tk
- Nelle Impostazioni barra laterale e contenuto sono posizionati con `place`; `_toggle_nav` passa
  il cambio a `gui/transition.py` (`slide_panes`). I widget veri non si muovono (tanti figli
  nativi, ognuno si ridisegna per conto suo): si fotografa la finestra, la si copre con una
  finestra senza bordi, sotto si applica il layout finale, lo si fotografa e si disegnano i
  fotogrammi intermedi, uno per refresh (`DwmFlush`, 0,25 s). Ogni riga di pixel è tagliata dove le
  due foto smettono di coincidere (`seams`): il contenuto a sinistra resta a sinistra, quello a
  destra a destra, le due colonne crescono ciascuna della sua parte; solo le righe senza taglio
  sfumano. Senza animazione (finestra nascosta, "Effetti di animazione" di Windows spenti, errore)
  il cambio è fatto in un colpo con il disegno sospeso.
- **Forma**: gli angoli arrotondati stanno solo in `gui/rounded.py` (`RADIUS`, `apply`, `refresh`).
  `_paint` chiama `rounded.apply` per i ruoli in `ROUNDED`; chi cambia un colore fuori da
  `theme.style` (hover della `Sidebar`, fuoco di `SearchEntry`) chiama `rounded.refresh`.
  `widgets.Segmented` si disegna da sé con lo stesso `RADIUS`.
- **Traslucenza**: `toplevel()` applica `translucent(win)` (opacità `WINDOW_ALPHA`, piena quando la
  finestra non è attiva) e la barra del titolo Mica; il popup di ricerca usa `POPUP_ALPHA`.
  `transparency_allowed()` segue le impostazioni di Windows (trasparenza, contrasto elevato,
  risparmio batteria). Il backdrop DWM dietro il contenuto non si usa: i widget Tk (GDI) vi si
  sommano e il testo diventa illeggibile.
Aspetto comune di popup host, "Cerca file" e Impostazioni (tutti sul thread Tk del
`SearchPopup`).
- **DPI**: `enable_dpi_awareness()` è chiamata da `main.py` prima di qualsiasi finestra
  (*system aware*: Tk 8.6 non gestisce `WM_DPICHANGED`). Senza, Windows ingrandisce le
  finestre come bitmap e il testo è sfocato. Tk scala i font in punti; le misure in pixel
  (geometrie, larghezze fisse, `wraplength`, righe Treeview) passano da `px()`, con
  fattore `winfo_fpixels("1i") / 96` calcolato in `init(root)`.
- **Temi**: `PALETTES["light"]` (Windows 11, accento `#005fb8`) e `PALETTES["dark"]`
  (One Half Dark di Windows Terminal); font Segoe UI in entrambi (`font()`, glifi con
  `icon_font()`). I widget sono registrati con un **ruolo** e una **superficie**
  (`style(widget, "label", "card")`: `ROLES[role](palette, colore superficie)` → opzioni
  Tk); i ruoli dei pulsanti hanno un colore di hover (`HOVER`). `use(dark)` riapplica la
  palette a tutti, ricolora le tendine delle combobox, la barra del titolo
  (`DwmSetWindowAttribute`) e chiama i listener `on_change` (immagini che dipendono dal
  tema). Stati dinamici via `set_role` (errore, Interrompi, chip TEST/PROD).
- **Finestre modali posizionate a mano**: `hide_until_placed(win)` (subito dopo `tk.Toplevel`) la tiene
  trasparente e `reveal(win)` la rende opaca dopo `geometry(...)`, così non compare alla posizione
  predefinita per poi saltare. Non si usa `withdraw()` perché `toplevel()` imposta la barra del titolo
  scura con `update_idletasks()` e su una finestra mai mostrata il frame non esiste ancora.
- **ttk**: `clam` ristilizzato in entrambi i temi (combobox piatte, scrollbar sottili senza
  frecce, Treeview senza bordi con righe da 28 px logici).
- La preferenza è `dark_theme` in `AppSettings`; `_apply_settings` della tray chiama
  `theme.use()` al salvataggio.

### `config/app_settings.py` e `config/autostart.py`
- `AppSettings`: preferenze utente in `~/.ssh_connection_prefs.json` (`search_env`,
  `hotkey`, `keepalive_interval`, `tunnel_timeout`, `notifications`, `favorites`,
  `recents`, `prod_console_theme`, `file_search_paths`, `dark_theme`, `text_editor`,
  `host_groups`, `search_group`, `terminal_mode`, `auto_reconnect`), con valori sanificati e limitati, lock e
  scrittura atomica. Helper per i gruppi: `groups_of`, `set_groups`, `rename_host`, `forget_host`.
  `SshLauncher.keepalive_command()`/`tunnel_wait_seconds()` le leggono al momento
  dell'uso.
- `autostart`: voce `HKCU\...\Run` con `--autostart`; considera anche il
  collegamento nella cartella Esecuzione automatica creato dagli script di build.
  `describe()` alimenta la riga informativa del dialog; `refresh_path()` (all'avvio)
  riallinea la voce `Run` se punta a un exe che non esiste più.

### `diagnostics.py` — evidenze quando il processo muore
`diagnostics.install()` (chiamata da `main.py` dopo il logging, idempotente, non solleva mai) lascia
tracce senza cambiare il comportamento: `faulthandler` su `~/ssh_connection_crash.log` (stack Python di
un crash nativo), `sys.excepthook` e `threading.excepthook` verso il log, un gestore
`SetConsoleCtrlHandler` che registra ogni evento di console (`CTRL_CLOSE_EVENT` quando una console a cui
`ConsoleInjector` è agganciato viene chiusa) e restituisce `False`, e una riga `atexit` all'uscita
pulita. Un log senza quella riga, senza evento e senza traceback indica un processo ucciso dall'esterno.

### Temi e stile dei gruppi
`ssh/console_themes.py` è il catalogo degli schemi colori nel formato di Windows Terminal. `catalog()` unisce,
in ordine di precedenza (il successivo sostituisce lo stesso nome), `BUILTIN_SCHEMES` (i 14 di
defaults.json 1.24 più Ubuntu-ColorScheme), i file di `source_files()` (defaults.json dei pacchetti Stable e
Preview, trovati dal registro `PackagedCom\Package`; i `settings.json`; i frammenti) e gli importati
(`color_schemes`). `parse_jsonc` gestisce commenti e virgole finali. `clean_scheme` (lettura permissiva) e
`check_scheme` / `parse_import` (import severo, con rinomina per i nomi in uso). `osc_sequences` e
`powershell_apply` producono ciò che il launcher scrive nella console. `AppSettings.resolved_style(host)`
risolve colore e schema dai gruppi (il primo gruppo che imposta ciascun campo);
`SshLauncher._console_preamble` e la scheda li applicano a tutti gli host, PROD compreso: il look del
gruppo vince, PROD mantiene titolo e banner e ripiega su `prod_console_theme` e scheda rossa se il gruppo
non imposta colore/schema. `terminal_tabs.build_wt_command(..., tab_color)` mette il colore del gruppo come `--tabColor`.
`gui/scheme_widgets.py` ha `SchemePreview`, `SchemePicker` e `ColorPicker`; la pagina Gruppi delle
Impostazioni li usa per lo stile del gruppo selezionato (copia di lavoro `_group_styles`, spostata da
`_rename_group_to` e tolta da `_remove_group`), la pagina Aspetto per il tema PROD e per
importare/rimuovere schemi (`_color_schemes`).

### `config/inventory.py`, `inventory_migrate.py`, `inventory_setup.py` — inventario JSON
- `inventory.py`: modello (`Inventory`), `InventoryDocument` (API di `SshConfigDocument` + `snapshot()`/`restore()`),
  generazione dell'ssh config interno usato con `ssh -F`, funzioni di modulo (`activate`, `endpoint`, `jump_of`...).
- `inventory_migrate.py`: `from_ssh_config`, `verify_equivalence` (confronto con `ssh -G`), `migrate`.
- `inventory_setup.py`: `startup()` sceglie il file (esplicito > `AppSettings.inventory_path()` >
  `$SSHCM_INVENTORY` > default) e lo attiva se valido; se manca lo crea con `migrate` (preferenze e gruppi
  correnti, verifica con `ssh -G`); se la migrazione è rifiutata o il JSON non è valido non attiva e spiega.
  Non solleva mai. `announce()` e `poll()` (a ogni ciclo della tray) usano `notifications`. `--migrate` = `migrate_command`.
- Ovunque ssh venga eseguito si parte da `SshLauncher.ssh_base_args()` (`-F` sul generato se attivo).
- `AppSettings`: con l'inventario attivo le chiavi condivise (tutte tranne `LOCAL_KEYS`) vivono in
  `preferences`/`groups` del JSON, lette da cache (`SHARED_CACHE_SECONDS`) e scritte con read-modify-write
  (`_update_shared`: carica fresco, `mutate(data)`, `save()`, 3 tentativi); le locali restano in
  `~/.ssh_connection_prefs.json` con il puntatore `inventory_path`.
- `SettingsDialog` con l'inventario attivo: la copia di lavoro degli host è un `InventoryDocument`;
  `_write_inventory` rilegge il JSON, rifiuta se le chiavi degli host sono cambiate su disco e sostituisce solo
  quelle (`preferences`/`groups` le scrive `on_save` via AppSettings). Il percorso è un puntatore locale scritto
  da Salva, valido al riavvio; "Migra" usa `inventory.migrate` su un thread (`_do_migrate`).

### `config/backup.py` — export / import di tutto
Con l'inventario attivo gli host viaggiano come `inventory` (JSON), altrimenti come `ssh_config` (testo): sono due
forme della stessa sezione e `plan_import` accetta l'una per l'altra (`convert_ssh_config` converte e verifica con
`ssh -G`; `compose_inventory` sostituisce/unisce lasciando `preferences`/`groups` del JSON). `write_plan`
ricompone sul JSON fresco, salva con `.bak` e lo ripristina se un passo successivo fallisce. `group_styles` e
`color_schemes` si uniscono per gruppo/nome.
Un file JSON (`format: "ssh-connection-manager-backup"`, `format_version`, `exported_at`,
`app_version`) con sezioni opzionali `preferences` (tutte le chiavi di `AppSettings.all()`),
`ssh_config` (testo del config così com'è) e `credentials`: utente e password di
`settings.xml`, **sempre cifrati** con una passphrase (scrypt + AES-256-GCM, intestazione
autenticata, costi scrypt limitati in lettura). `read_backup(path)` riconosce tre formati:
questo, il vecchio file delle preferenze (dict senza marcatore → solo preferenze) e un config
SSH grezzo. Una `format_version` futura è rifiutata; le precedenti passano da `_MIGRATIONS`.
L'import è in due passi: `plan_import` valida e sanifica tutto (`AppSettings._sanitize`, chiavi
sconosciute ignorate con avviso, modalità `replace` / `merge` per preferiti, recenti, gruppi e
cartelle) e non scrive; `write_plan` scrive (config con `config.bak`, credenziali, preferenze)
con rollback. Nel dialog l'`ImportForm` fa scegliere sezioni e modalità con anteprima e *carica
il piano nelle Impostazioni* (`_stage_import`): si scrive con Salva, Annulla lo scarta.
Pagine delle Impostazioni: **Gruppi** (copia di lavoro `_groups`, scritta con `host_groups`;
`_host_renamed` / `_host_forgotten` fanno seguire gli host a preferiti e gruppi, e `collect()`
ricalcola `recents`), **Backup**. Terminali (`terminal_mode`) e riconnessione (`auto_reconnect`) sono
nella pagina Generale.

### Gruppi di host
L'ambiente TEST/PROD resta dedotto da `~/.ssh/config` (sicurezza, colori, banner PROD); i gruppi
sono un asse libero salvato in `host_groups` (un host in 0, 1 o più gruppi). `build_host_rows(...,
groups, sel_group)` in `search_dialog.py` filtra per gruppo, fa corrispondere il testo anche ai
nomi di gruppo (rango sotto ai nomi host) ed espone `groups` in ogni riga; il popup mostra il
combo "Gruppo" solo se esistono gruppi (Ctrl+G lo cicla). L'ultima scelta esplicita si ricorda in
`search_group`, come `search_env`: il popup la salva solo se l'utente l'ha cambiata e conferma un host; il
pannello host di "Cerca file" ha lo stesso combo e la salva al cambio (`_sync_group_filter`); un gruppo
salvato che non esiste più, o che non contiene l'host richiesto, si ignora. Nel tray,
`group_entries` alimenta "Gruppi > gruppo": il piano delle bitmap ha figli annidati, applicati
ricorsivamente da `MenuBitmaps.apply_plan`. `open_group` avvia un thread per gruppo
(`_groups_opening` come single-flight) che, dopo la conferma se ci sono host PROD, chiama
`SshLauncher._connect_sync` host per host (così il login del jump host non si apre due volte).

**Riconnetti nel tray**: `dropped_hosts(active, tracker.session_alive)` elenca gli host con console aperta
ed ssh morto (jump host esclusi); se non è vuoto il menu ha "Riconnetti (N cadute)", il cui clic chiama
`TrayIconManager.reconnect_host` → `SessionMonitor.reconnect` (single-flight per host, notifica l'esito;
senza monitor, `SshLauncher.reconnect` su un thread). L'insieme degli host caduti fa parte di
`_current_state()`, così il menu si ridisegna quando una sessione cade.

### `ssh/terminal_tabs.py` — terminali in schede di Windows Terminal
`terminal_mode`: `separate` (default, una console per host), `tabs_env` (finestre wt `sshcm-test` /
`sshcm-prod`) o `tabs_all` (`sshcm-all`). `launch_tab()` esegue `wt -w <finestra> new-tab --title
"[ENV] host" --suppressApplicationTitle powershell -NoExit -Command <cmd>`. Poiché wt passa la
richiesta al WindowsTerminal.exe già in esecuzione ed esce, il PID restituito da Popen è inutile:
`<cmd>` inizia con `$env:SSHCM_TAG='sshcm-<uuid>'` e `find_shell_pid()` cerca il powershell la cui
riga di comando contiene il marker (polling 0,1 s, timeout 30 s). Quel PID è la console della
scheda: iniezione (`AttachConsole` + `WriteConsoleInputW`, verificata su ConPTY), tracker e monitor
funzionano come per le finestre; chiudere la scheda equivale a chiudere la finestra. `;` va scritto
`\;`. Se wt manca o il PID non compare, `_launch` apre una finestra normale e notifica una volta.
Le console nascoste di Init non usano mai le schede.

### `ssh/reconnect_policy.py` + riconnessione in `session_monitor.py`
`reconnect_decision()` (pura): riconnette solo su exit 255 inatteso, sessione visibile, console
aperta, host non `login*`, ambiente noto con `auto_reconnect` acceso. `ReconnectState` (orologio
iniettabile): backoff 5/15/45/120 s, un ciclo per host, contatore mantenuto tra i cicli e azzerato
da una sessione stabile (600 s) o da 900 s di silenzio. `_auto_reconnect` (thread): attende il
backoff, si ferma se la sessione è già tornata, se l'opzione è stata spenta o se è in corso un
Init; se il jump host non è attivo notifica una volta per ambiente "Rilancia Init" e termina
(mai riapre un jump host: serve il token). `SshLauncher.reconnect(host, auto)` digita
`Clear-Host; & ssh …` nella console ancora aperta (`_reuse_console`: attende il prompt `>`,
risponde al prompt della password), altrimenti lancia un nuovo terminale; `_established` richiede
ssh vivo e senza errori per 8 s. Con `auto=True` non si apre il jump host e non si attende il
tunnel. `SessionMonitor.reconnect(host)` è la versione manuale.

### Scrittura, tail e trasferimenti nel browser file
`ssh/remote_files.py` contiene anche la logica pura di queste funzioni.
- **Salvataggio**: `write_edit_marker`/`scan_edits`/`edit_pending` (marker `.sshcm-edit.json`
  accanto alla copia in OPEN_DIR), `review_edit`/`make_diff` (diff e avvisi),
  `RemoteSession.upload_file` (controllo `expect`, backup, `.part` + `posix_rename`, chmod).
  `gui/transfer_dialog.py`: `UploadReview` (diff + conferme, host digitato su PROD),
  `ConflictDialog`, `HostConfirm`, `EditsDialog`, `ProgressWindow`.
- **Tail**: `tail_command`, `LineBuffer`, `RemoteSession.follow`; `gui/tail_window.py` ha una
  `RemoteSession` propria, un thread worker che mette byte in una coda e il thread Tk che la svuota
  ogni 100 ms.
- **Nuova cartella / elimina**: `folder_name_error` e `delete_refusal` (pure), `RemoteSession.make_folder`
  (stat, poi `mkdir` 0755) e `RemoteSession.delete` (`lstat`: collegamento o file → `remove`, cartella →
  `rmdir`; mai ricorsivo; un errore non ferma gli altri, `DeleteResult` con `removed`/`failed`/`cancelled`;
  `_why_not_removed` distingue "cartella non vuota" dal generico "Failure" di SFTP). In
  `gui/transfer_dialog.py`: `NameDialog` (nome con convalida) e `DeleteConfirm` (elenco, avviso di
  definitività, host digitato su PROD). `FileSearchDialog._new_folder` / `_delete` orchestrano; dalla ricerca
  le righe eliminate escono dall'elenco, dalla cartella aperta si ricarica.
- **Trasferimenti**: `plan_downloads`/`plan_uploads`, `resolve_conflicts`, `TransferRunner`
  (progresso, errori per file, annulla). `gui/dropfiles.py` rende le finestre bersaglio di
  `WM_DROPFILES` con subclassing: il callback gira nel loop di Tk e non deve chiamare Tk, solo
  mettere in coda.
`FileSearchDialog` orchestra: ogni operazione di rete resta su un worker, le domande modali a metà
trasferimento passano da `_ask_ui`.

### `gui/win32_menu_bitmaps.py` — icone colorate nel menu
Windows disegna il testo dei menu (emoji incluse) in monocromia, quindi i pallini di
stato colorati non si possono rendere via testo. Questo modulo genera bitmap ARGB con
PIL e le applica agli item del HMENU nativo di pystray (`MENUITEMINFO.hbmpItem`).
Va ri-applicato a ogni tick perché `update_menu()` ricrea l'handle del menu.

### `config/config_loader.py` — configurazione applicativa
- Carica `resources/config.yml` (con fallback multipli per lo scenario exe/PyInstaller
  via `sys._MEIPASS`).
- **Credenziali**: preferisce `~/.m2/settings.xml` (primo `<server>`: username e
  password); in alternativa `encryptedUser` nel YAML, decifrato con `CryptoUtil`.
  Il prefisso dominio (`netsgroup\`) viene rimosso dallo username.
- `save_maven_credentials(user, password)`: scrive nel **primo** `<server>` cambiando
  solo il testo di `<username>`/`<password>` (con escaping XML; li aggiunge dopo `<id>` se
  mancano). Il resto del file, anche una vera configurazione Maven, resta com'è: i
  commenti vengono mascherati prima di cercare i tag. Il risultato viene validato con il
  parser XML prima della scrittura atomica. `read_maven_credentials_raw()` restituisce i
  valori grezzi (dominio incluso, segnaposto = vuoto) per il dialog.
- `maven_settings_path()` / `ensure_maven_settings()`: "Apri file" (pagine Utente e password
  e Info) apre il file con l'editor dei file di testo (non con il programma dei `.xml`,
  spesso un browser) e, se manca, lo crea da un modello. I segnaposto
  `INSERISCI_*` non compilati equivalgono a credenziali assenti. `_find()` cerca con e senza
  namespace Maven (confronto `is not None`: un `Element` senza figli è falsy).

### `security/crypto_util.py` — cifratura
AES-128 ECB con chiave derivata da `%COMPUTERNAME%` (primi 16 caratteri, padded),
compatibile con la preesistente implementazione Java. Output Base64.

## Build e distribuzione

- `build_release.py` / `build_debug.py`: script PyInstaller automatizzati; generano
  `dist/SSH-Connection-Manager.exe` (spec: `SSH-Connection-Manager.spec`) e
  configurano l'avvio automatico di Windows.
- Attenzione noto: `win32_menu_bitmaps` va incluso come hidden import nello spec,
  altrimenti le icone del menu spariscono nell'exe (fix nel commit `4cabd09`).

## Dipendenze principali

`pystray` (tray icon), `Pillow` (immagini icona/bitmap), `psutil` (tracking processi),
`paramiko` (ricerca/download file, solo "Cerca file"),
`PyYAML` (config), `cryptography` (AES). Le API Win32 sono usate via `ctypes`
(nessuna dipendenza pywin32).
