# Changelog — SSH Connection Manager

Tutte le modifiche rilevanti al progetto vanno registrate in questo file.

**Regola**: ogni modifica (funzionalità, fix, refactoring, build, documentazione) deve
aggiungere una voce sotto `[Non rilasciato]`, con data e una breve descrizione del
*perché* oltre che del *cosa*. Eventuali note, problemi noti o decisioni prese vanno
annotati nella voce stessa. Formato ispirato a [Keep a Changelog](https://keepachangelog.com/it/1.1.0/).

## [Non rilasciato]

- **2026-12-22** — **Barra laterale delle Impostazioni: animazione fluida, senza scie.** La vecchia
  spostava i widget veri: ognuno si ridisegna per conto suo e restavano pixel vecchi (testi,
  pulsanti doppi; 700-870 ms per tornare pulita). Nuovo `gui/transition.py`: si anima un'immagine
  della finestra, un fotogramma per refresh (misurati ~16 ms) per 0,25 s, con schede che si
  allargano e pulsanti che restano a destra, come in un vero ridimensionamento. Segue
  "Effetti di animazione" di Windows. Nuovo test `tests/test_transition.py`.
  *Nota*: prima del movimento passano circa 0,2-0,3 s (serve impaginare e fotografare lo stato
  finale); durante i 0,25 s la finestra non risponde.
- **2026-12-22** — **"Preferiti" nel menu della tray è cliccabile.** Prima era un'intestazione
  disattivata; ora apre Impostazioni direttamente sulla pagina Preferiti, per gestirli senza
  cercarla. Compare, come prima, solo se c'è almeno un preferito.
- **2026-12-22** — **Icone nel menu della tray.** Cerca, Cerca host (lente), Cerca file, Preferiti,
  Recenti, Gruppi e i gruppi senza colore (cartella), Apri tutti, Riconnetti, Impostazioni, Exit:
  stessi simboli Windows delle finestre (`widgets.GLYPHS`), in grigio. Stato degli host, Init e
  colori dei gruppi restano come prima. Test aggiornati ma **non eseguiti** su richiesta.
- **2026-12-22** — **Barra laterale animata e senza nome dell'app; popup di ricerca senza piè di
  pagina.** Comprimere/espandere il menu ora scorre in 180 ms invece di saltare: le icone restano
  ferme, il contenuto viene disposto una volta sola e poi soltanto spostato. Tolta la scritta
  "SSH Connection Manager" sopra "Impostazioni", che faceva spostare le voci. Nel popup tolta la riga
  delle scorciatoie (le scorciatoie restano); in basso compare solo "Nessun host trovato" quando
  serve. Test aggiornati ma **non eseguiti** su richiesta.
- **2026-12-22** — **Angoli arrotondati uniformi in tutta l'interfaccia, decisi in un punto solo.**
  Nuovo `gui/rounded.py`: `RADIUS` (10) e il disegno degli angoli. `theme` lo applica ai ruoli in
  `theme.ROUNDED` (card, campi, caselle di testo, pulsanti, voci della barra laterale, riquadri di
  elenchi e tabelle): le pagine non fanno nulla. Ogni widget riceve quattro angoli antialiasati,
  ritagliati fuori dall'arco (window region), così non coprono il contenuto. Per cambiare la
  curvatura basta `RADIUS`.
- **2026-12-22** — **Ricerca host: barra e selettore ridisegnati.**
  Tolto il conteggio "N host" in basso (resta "Nessun host trovato"); il filtro dei gruppi è dentro
  la barra di ricerca. Il selettore Tutti / TEST / PROD (`widgets.Segmented`, usato anche in Cerca
  file, form host e import) ha traccia e pillola arrotondate. Barra di ricerca, selettore ed elenco
  dei risultati hanno lo stesso raggio (vedi la voce sopra).

- **2026-12-22** — **Menu del tray: stato di Init e colore dei gruppi.**
  "Init TEST / PROD" hanno un'icona di stato e un suffisso: spunta verde "(attivo)" (jump host e
  tutti i target), "!" ambra "(parziale)", anello ambra "(in corso...)", anello grigio se spento
  (`InitOrchestrator.status`). L'icona di TEST / PROD diventa verde con connessioni attive. I
  gruppi con un colore (Impostazioni → Gruppi) hanno un riquadro di quel colore nel menu. Il testo
  non si colora (i menu nativi non lo permettono): così resta leggibile con qualunque colore.
- **2026-12-22** — **Ricerca host in stile lanciatore (come Ueli).**
  Senza barra del titolo, angoli arrotondati, campo di ricerca più grande, larga 700 px (i tasti
  rapidi in basso ora si leggono tutti), non trascinabile. Si chiude con Esc o cliccando altrove.
  Tolti i pulsanti Connetti / Annulla: Invio o doppio clic connettono.
- **2026-12-22** — **Traslucenza secondo i materiali di Windows 11.**
  Popup di ricerca (superficie transitoria, come l'Acrylic) opacità 97%; finestre stabili 98% e
  barra del titolo Mica (22H2+), piene quando non attive. Tutto pieno se "Effetti di trasparenza" è
  spento, con contrasto elevato o risparmio batteria (`theme.transparency_allowed`).
  *Limite*: niente sfocatura vera dietro il contenuto. Provata (DWM system backdrop con il frame
  esteso): con i widget Tk il testo del tema chiaro spariva e nello scuro i campi si confondevano.
  *Test*: tutti i file con `--gui` passano tranne un controllo di `test_remote_transfer`
  ("declining the review writes nothing"), che fallisce allo stesso modo sull'ultimo commit: il
  controllo periodico del file modificato riscrive la barra di stato dopo "annullato". Da sistemare.
- **2026-12-22** — **Impostazioni: menu laterale comprimibile.**
  Pulsante ≡ accanto a "Impostazioni": la barra di sinistra si riduce alle sole icone (il nome della
  voce compare passandoci sopra) e torna estesa con lo stesso pulsante. La scelta resta fino alla
  chiusura dell'app, non è salvata. `widgets.Sidebar.set_compact`, `SettingsDialog._toggle_nav`.
  *Test*: `test_config_editor --gui` 115.
- **2026-12-22** — **Icona del tray gialla nelle esecuzioni di debug.**
  *Perché*: distinguere a colpo d'occhio l'app avviata per prove da quella installata.
  Con `run.py` o con l'exe DEBUG (`is_debug_run` in `tray_icon_manager.py`) l'icona a riposo è gialla
  con scritta scura, invece che blu. Con connessioni aperte resta verde con il contatore. L'exe di
  release non cambia.
- **2026-12-22** — **Impostazioni senza popup: modifica/aggiunta si aprono come schermate interne.**
  *Perché*: richiesta d'uso, come nelle Impostazioni di Windows. Sostituisce le finestre modali di
  host, porta inoltrata, import backup, import schemi colori, nuovo/rinomina gruppo e scelta host.
  Nuovo `settings_dialog/views.py` (`SubView`, `ViewsMixin`): testata "← Indietro", contenuto
  scorrevole, pulsanti fissi in basso al posto di Salva / Annulla; Esc torna indietro, la barra
  laterale scarta la schermata. Restano finestre a parte le conferme Sì/No, i file dialog di
  Windows e "Apri con". Come prima, le modifiche agli host si scrivono con **Salva**.
- **2026-12-22** — **Tunnel DB nel form dell'host; tolta la sezione "Tunnel DB aperti da Init".**
  *Perché*: la sezione separata aveva un secondo "Modifica..." che confondeva, e schiacciava la
  tabella degli host fino a nasconderne le righe. Le porte dei blocchi condivisi (in grigio nel form
  host) ora si modificano ed eliminano da lì, con un avviso che dice per quanti host valgono; una
  porta nuova può andare "solo a questo host" o al blocco condiviso. Si scrivono con Applica (poi
  Salva); Annulla le scarta. Se l'host è tra quelli di Init il form lo indica.
  *Test*: tutti i 16 file con `--gui` passano (`test_config_editor` 114). `test_groups` è fallito
  in due giri e passato nei tre successivi (popup di ricerca, probabile dipendenza dal focus).
  *Non provato*: build dell'exe.

- **2026-12-22** — *(superata dalle voci sopra: il form non è più una finestra)*
  **Form host (Impostazioni → Host → Modifica/Nuovo) ridimensionabile e scorrevole: i
  pulsanti Applica/Annulla non finiscono più fuori schermo.**
  *Sintomo*: con le sezioni "Preferiti e gruppi" e "Porte inoltrate" il form era più alto dello schermo e,
  non essendo ridimensionabile, Applica/Annulla (in fondo) restavano irraggiungibili.
  *Fix* (`gui/settings_dialog/host_form.py`): il contenuto sta in un `ScrollFrame` (scrollbar solo quando
  serve, rotellina del mouse), mentre errore e pulsanti sono in un piede fisso sotto. La finestra parte
  alla sua altezza naturale, limitata all'altezza dello schermo (barra del titolo e taskbar escluse), ed è
  ora ridimensionabile (altezza minima 360 px circa). Il centraggio non la fa più uscire dal bordo basso.
  *Anche*: `widgets.ScrollFrame._on_wheel` ignora l'errore Tcl se il widget è già distrutto (il form è un
  modale che si chiude spesso e il binding della rotellina è globale).
  *Test*: `test_config_editor --gui` (108, nuovo controllo: il piede resta dentro la finestra).
  *Note*: la rotellina sopra la tabella "Porte inoltrate" scorre anche il form (la tabella ha già la sua
  scrollbar). `ForwardForm` e `ImportForm` non toccati: sono corti e non hanno il problema.

- **2026-12-01** — **Fix test: `test_inventory_settings` sovrascriveva il config ssh generato REALE.**
  *Sintomo*: dopo un giro di test le sessioni dell'app davano `ssh: Could not resolve hostname sellade1pf02`.
  `~/.ssh_connection/ssh_config` (rigenerato dal JSON e letto da ssh) era stato riscritto con gli host
  dell'esempio dei test. JSON e `~/.ssh/config` erano intatti. *Causa*: in `test_status` il test
  riattivava l'inventario con `inventory.activate(active)` senza il secondo argomento, quindi il file generato
  tornava al default `default_ssh_config_path()`, cioè quello reale dell'utente. *Fix*: il test riattiva con il
  percorso generato di prova (`inventory._state["ssh"]` salvato prima del `deactivate`). *Ripristino*: il file
  reale è stato rigenerato dal JSON reale (8412 byte, 55 `Host`; `ssh -G sellade1pf02` → localhost:3326).
  Verificato che `test_inventory_settings`, `test_config_editor`, `test_inventory`, `test_inventory_wiring`
  e `test_backup` con `--gui` lasciano il file reale identico.
  *Nota*: resta il rischio di fondo che `activate()` senza `ssh_config` scriva sempre sul percorso reale;
  qualunque test futuro deve passarlo esplicitamente.
- **2026-12-01** — **Le porte ereditate dai blocchi/regole wildcard (DB 1523, 31523…) ora si vedono nelle
  Impostazioni → Host.**
  *Sintomo*: per gli host settlement (e tutti gli altri) le porte dei tunnel DB definite una volta sola in
  `Host *it1te*` / `Host *it1pe*` (1523, 31523, 31525, 31526…) non comparivano né nella colonna "Porte
  inoltrate" della tabella né nel form dell'host, che mostravano solo i `LocalForward` del blocco *proprio*
  dell'host: sembrava che quelle porte non esistessero. *Causa*: `forwards(name)` guarda solo il blocco
  dell'host; le regole che valgono per il nome (`_blocks_applying_to` / `_rules_for`) erano usate solo per i
  controlli di conflitto e da `forwards_of`.
  - Nuovo `inherited_forwards(name)` (`SshConfigDocument` e `InventoryDocument`) → `InheritedForward`
    (pattern di origine, descrizione del blocco/regola, `PortForward`). Sola lettura.
  - *Tabella host*: la colonna "Porte inoltrate" resta con le sole porte proprie dell'host (le DB
    ereditate ripetute su ogni host `*it1pe*` sarebbero solo rumore: hanno una sezione apposta, vedi sotto).
    La ricerca trova l'host anche per numero di porta (`31523`).
  - *Sezione "Tunnel DB aperti da Init"* (Impostazioni → Host, sotto la tabella host; **modificabile**:
    Aggiungi porta… / Modifica… / Elimina, richiesta d'uso: chi ha solo il JSON non ha un config da
    toccare a mano). Funziona sui due formati: con l'inventario JSON agisce su `rules[]`
    (`set_rule_forwards`, una regola nuova si crea da sola se il pattern non esiste), con `~/.ssh/config`
    sulle righe `LocalForward` del blocco `Host <pattern>` (che deve già esistere: i blocchi wildcard nuovi
    non si creano da qui). Il form è lo stesso delle porte dell'host (`ForwardForm`, via l'adattatore
    `RuleForwards`) con in più la scelta della **regola** quando si aggiunge. Controlli: porta doppia nella
    stessa regola e porta di un tunnel del jump host → errore; porta già usata da un'altra regola → avviso
    con conferma. Come ogni modifica agli host si applica nella copia di lavoro e si scrive con **Salva**
    (prima `.bak`); le descrizioni dei blocchi e le righe non toccate restano identiche. Valgono dal
    prossimo Init (i tunnel già aperti non cambiano).
  - Descrizione della sezione:
    Le porte DB non sono porte dell'host: le tiene aperte **Init TEST / Init PROD**, che aprono nascosti gli
    host settlement (`INIT_ENVS[...]["targets"]`) e, passando dai blocchi wildcard `Host *it1te*` ecc.,
    ottengono i tunnel verso i DB. Per ogni ambiente la tabella elenca porta locale, destinazione, host
    Init che la apre, regola di origine e descrizione (quella della porta, se c'è, altrimenti quella della
    regola). Sul config reale: TEST 1524, 1523; PROD 31524, 41524, 31523, 31525, 31526. Si aggiorna con la
    tabella host.
  - *Form host*: nella tabella "Porte inoltrate" le porte ereditate sono in grigio, con destinazione e
    origine (`Host *it1pe* (DB - Prod - Enterprise)`). Modifica/Elimina su di esse mostrano un messaggio:
    la porta vive nel blocco condiviso, non nell'host; non entrano mai in `set_forwards`.
  - *Backup / JSON*: nessuna modifica necessaria. Le porte erano già salvate una sola volta in
    `rules[]` del JSON (e nel testo del `ssh_config` del backup); non si duplicano sugli host per non avere
    due fonti da tenere allineate. Ora però sono visibili dalla UI per ogni host che le eredita.
  - *Limite noto*: le regole wildcard restano modificabili solo a mano (config o `rules` del JSON); non c'è
    ancora una pagina dedicata nelle Impostazioni.
  - Test: `test_config_editor --gui` (105: form e tabella con porta ereditata, modifica rifiutata),
    `test_inventory` (176: `inherited_forwards` = porte delle regole che valgono per l'host).
- **2026-11-05** — **Fix: due `SearchPopup` nello stesso processo non si contaminano più (test `--gui` di
  `test_config_editor` di nuovo verde).**
  *Sintomo*: `py tests/test_config_editor.py --gui` falliva nella sezione [5] con `KeyError: 'rows'`. *Cause*
  (due, entrambe stato globale rimasto del popup precedente, visibili solo creando più popup in un processo,
  come fanno i test; nell'app c'è un solo popup per tutta la vita del processo):
  1. `SearchPopup.stop()` faceva solo `root.quit()`: il root restava come *root predefinito* di tkinter e il
     `tk.StringVar()` (senza master) del popup successivo lo usava ("main thread is not in main loop").
     *Fix*: `search_dialog._run` fa `root.destroy()` sul proprio thread quando il mainloop finisce.
  2. La cache delle immagini `widgets._images` aveva per chiave tema e dimensione, non l'interprete Tk:
     il secondo root riceveva `image "pyimage1" doesn't exist`. *Fix*: `theme.epoch()` (contatore dei root
     visti da `theme.init`) entra nella chiave di `widgets._photo`.
  *Verifica*: `test_config_editor --gui` 104 passati (il test [5] apre il vero `SettingsDialog` spezzato:
  Salva, Annulla, `HostForm`, `ForwardForm`, preferiti e gruppi); tutti i 14 file di test con `--gui`
  passano (backup 148, groups 67, inventory_settings 49, group_styles 116, settings_monitor 92,
  token_dialog 9, theme_file_search 103, remote_transfer 235, terminal_tabs 29, reconnect 39,
  inventory_wiring 82, inventory 175, features 44, diagnostics 13).
  *Nota*: restano altri registri globali per-root in `theme` (`_widgets`, `_toplevels`, `_listeners`) non
  ripuliti da `init`: non danno problemi nei test, ma un terzo popup nello stesso processo accumulerebbe voci.

- **2026-11-05** — **`gui/settings_dialog.py` (2488 righe) spezzato nel pacchetto `gui/settings_dialog/`.**
  *Perché*: era un solo file con 8 pagine, 3 form modali e tutta la logica di salvataggio (157 funzioni):
  difficile da leggere e da modificare senza regressioni. *Come*: pattern standard "classe coordinatrice +
  mixin per pagina + facade di pacchetto": `dialog.py` (stato, build, load, save), un `page_*.py` per
  pagina (`GeneralPage`, `HostsPage`, `GroupsPage`, `BackupPage`...), `hotkey.py`, `dialogs.py` (modali
  condivise), `host_form.py` / `forward_form.py` / `import_form.py`, `constants.py`. Il file più grande è
  ora `dialog.py` (427 righe). `__init__.py` riesporta `SettingsDialog`, `HostForm`, `ForwardForm`,
  `ImportForm`, `PAGES`, `binding_from_keys`, `LOG_FILE`: tray, test, build e hidden import non cambiano.
  *Solo spostamento*: i metodi sono stati spostati con uno script basato su `ast`, senza riscriverli. Cambiano
  solo gli import (un livello in più), `_TERMINAL_LABELS` → `TERMINAL_LABELS` e `_HOTKEY_HINT` → `HOTKEY_HINT`
  (ora condivise tra moduli) e le annotazioni dei form (`from __future__ import annotations` + `TYPE_CHECKING`).
  *Verifica*: confronto dell'AST di tutti i 148 membri (metodi, funzioni, costanti) prima/dopo = 0 differenze;
  test_backup (116, e 148 con `--gui`), test_config_editor (78), test_group_styles (116, anche `--gui`),
  test_groups (54), test_inventory_settings (49, anche `--gui`), test_settings_monitor (69),
  test_inventory_wiring (82), test_inventory (175), test_features (41), test_basic: tutti come prima.
  *Problema preesistente, ora risolto (voce sopra)*: `py tests/test_config_editor.py --gui` falliva con
  `KeyError: 'rows'` nella sezione [5], **identico sul codice originale** (provato su un worktree di `HEAD`).
  `test_basic.py` richiede `PYTHONIOENCODING=utf-8` (stampa `✗` su console cp1252).
  *Non provato*: build dell'exe (`py build_release.py`): PyInstaller dovrebbe seguire gli import statici di
  `__init__.py`, ma conviene controllare che le Impostazioni si aprano dall'exe.

- **2026-11-05** — **`dist/SSH-Connection-Manager.zip` aggiunto a `.gitignore`.**
  *Perché*: è un artefatto di build che cambia a ogni release e sporca lo stato git.
  *Nota*: il file è già tracciato, quindi l'ignore non ha effetto finché non lo si toglie
  dall'indice (`git rm --cached dist/SSH-Connection-Manager.zip`).

- **2026-11-05** — **Colore e schema del gruppo ora validi anche per gli host PROD.**
  *Perché*: un gruppo di soli host PROD (es. Backup) non colorava né la scheda né il terminale,
  perché PROD ignorava il look del gruppo. *Cosa*: `_console_preamble` usa lo schema del gruppo
  anche su PROD (se non c'è, resta `prod_console_theme`); `build_wt_command` usa il colore del
  gruppo e solo senza colore ricade sul rosso PROD. Titolo `[PROD]` e banner rosso restano sempre.
  Aggiornati testi delle Impostazioni, docstring, `ARCHITECTURE.md` e test. *Nota*: un host PROD
  in un gruppo colorato non ha più la scheda rossa: lo riconoscono titolo e banner.

- **2026-11-02** — **Aperto da un gruppo, la scheda prende colore e schema di quel gruppo.**
  *Perché*: un host in più gruppi prendeva sempre lo stile del primo gruppo che lo imposta, anche
  se lo si apriva da un altro. *Cosa*: `AppSettings.resolved_style(host, prefer)` mette prima il
  gruppo indicato; `SshLauncher._connect_sync(name, group)` lo passa (per thread) a colore della
  linguetta e schema; "Apri tutti" del gruppo lo usa. Aperture da popup/menu host restano com'erano.
  *Nota*: un gruppo senza colore (es. Test senza stile) non colora nulla: il colore va impostato sul gruppo.

- **2026-11-02** — **Inventario JSON al posto di `~/.ssh/config` (Fasi 1, 2a, 2b).**
  *Perché*: un solo file leggibile e modificabile da più persone (anche su cartella di rete) con host,
  jump host, tunnel, porte inoltrate, descrizioni, regole wildcard, gruppi e preferenze; `~/.ssh/config`
  non viene mai toccato né cancellato.
  - *Fase 1 — modello e migrazione* (`config/inventory.py`, `inventory_migrate.py`): schema v1 (chiavi
    sconosciute preservate), `InventoryDocument` con la stessa API di `SshConfigDocument` più
    `snapshot()`/`restore()`; l'app genera un proprio ssh config (`~/.ssh_connection/ssh_config`) usato con
    `ssh -F`; migrazione da `~/.ssh/config` rifiutata se `ssh -G` mostra anche una sola differenza.
  - *Fase 2a — collegamento* (`config/inventory_setup.py`, launcher, monitor, `remote_files`, `AppSettings`,
    tray, `main.py`): all'avvio si attiva il JSON scelto (`--inventory`, puntatore locale `inventory_path`,
    `$SSHCM_INVENTORY`, `~/.ssh_connection/ssh-connection.json`) o, se manca, lo si crea migrando
    (`--migrate` fa solo questo). Un JSON non valido non viene attivato né toccato. `SshLauncher.ssh_base_args()`
    aggiunge `-F` in tutti i punti che lanciano ssh. Le preferenze condivise stanno nel JSON, quelle personali
    (`recents`, `file_search_paths`, `search_env`, `search_group`, `text_editor`) restano locali; scrittura
    read-modify-write con 3 tentativi, errori in `AppSettings.last_error`. La tray avvisa se il JSON diventa
    invalido/valido a runtime. Fix: il contatore dell'icona contava le sessioni cadute invece delle attive.
  - *Fase 2b — Impostazioni e backup*: in Generale la sezione "File di configurazione" (percorso, Cambia,
    Apri, "Migra"; il cambio vale al riavvio); pagina Host/HostForm su `InventoryDocument` (rifiuta il
    salvataggio se un altro ha cambiato gli host nel frattempo); Info apre il JSON. Backup: sezione `inventory`
    (`ssh_config` e `inventory` intercambiabili in import, vecchi backup convertiti con verifica `ssh -G`,
    sostituisci/unisci, ripristino dal `.bak` se un passo fallisce) e merge di `group_styles` / `color_schemes`.
  *Verifica*: `ssh.exe` vero (anche sul tuo `~/.ssh/config`, in sola lettura: 54 host, 0 differenze);
  test_inventory (175), test_inventory_wiring (82), test_inventory_settings (49), test_backup (116).
  *Non provato*: avvio reale con `run.py`, aspetto a schermo delle nuove sezioni, file dialog/conferme, riavvio
  con percorso cambiato, terminale lanciato davvero con `-F`, cartelle di rete.
  *Limiti*: nessun lock su rete (conflitto = confronto di hash); JSON invalido all'avvio non si riattiva da solo.
  *Nota*: il primo avvio col nuovo codice crea il JSON e migra; Init TEST/PROD va rifatto; l'exe non è
  ricostruito (`py build_release.py`).

- **2026-11-02** — **Colore e schema terminale per i gruppi; tutti i temi di Windows Terminal.**
  *Perché*: riconoscere a colpo d'occhio un gruppo di host e usare gli stessi schemi di Windows
  Terminal invece di uno solo.
  - *Catalogo* (`console_themes.py`): integrati (i 14 schemi del `defaults.json` di Windows Terminal
    1.24, copiati dal file vero, più Ubuntu-ColorScheme) < Windows Terminal (`defaults.json` del
    pacchetto installato, trovato dal registro `PackagedCom\Package` perché la cartella WindowsApps non
    si elenca ma i file si leggono, poi i `settings.json` pacchettizzato e non) < Preview <
    Frammenti (`Fragments\**\*.json`) < Importati: a parità di nome vince l'ultimo. I file sono JSONC
    (commenti, virgole finali): parser che rispetta le stringhe. Lettura permissiva (un colore non
    valido si salta), import severo.
  - *Import* (Impostazioni → Aspetto → Importa...): file o testo incollato; accetta uno schema, una
    lista, `{"schemes": [...]}` o un `settings.json`; richiede nome, sfondo, primo piano e i 16 colori
    (#RGB o #RRGGBB). Un nome già in uso non si sovrascrive: colori uguali = già presente, diversi =
    suffisso "(importato)". Gli importati stanno in `color_schemes`.
  - *Stile del gruppo* (`group_styles`): colore e schema. Vale per gli host TEST (non PROD); su PROD
    restano lo schema di produzione, il banner e la scheda rossa. In più gruppi vince, campo per
    campo, il primo che lo imposta. Il colore è la `--tabColor` delle schede di Windows Terminal e il
    pallino nella lista dei gruppi. Uno schema sconosciuto su un PC vale "nessuno schema".
  - *Impostazioni*: tavolozza + esadecimale + "Altro..." e selettore schema con anteprima in Gruppi; il
    tema PROD usa il catalogo; "Importa..." / "Rimuovi..." in Aspetto. Tutto sulle copie di lavoro,
    scritto con Salva; rinominare/eliminare un gruppo sposta/toglie il suo stile.
  - *Fonti su questa macchina*: 15 schemi (i 14 di `defaults.json` + Ubuntu-ColorScheme dal
    `settings.json`); Preview non installato; i frammenti presenti non hanno schemi.
  - *Note*: il colore del gruppo non si applica alle finestre separate (solo alle schede); a 920 px
    di larghezza la pagina Aspetto è larga circa 43 px più dell'area utile (a 1040 sta; la pagina
    non scorre). Non provato a schermo né con una scheda vera di Windows Terminal. Il backup in
    modalità "unisci" sostituisce ancora stili e schemi per intero (da correggere insieme al resto del
    backup). *Test*: `test_group_styles.py` (113).

- **2026-11-02** — **Impostazioni: Notifiche e Sessioni dentro Generale (con scorrimento).**
  *Perché*: richiesta dell'utente, meno pagine nella barra laterale e tutte le impostazioni
  di uso comune in un posto solo.
  *Come*: le pagine "Notifiche" e "Sessioni" non esistono più; `_page_general` ora contiene, in
  quest'ordine, le impostazioni di prima, **Connessioni**, **Notifiche** (`_section_notifications`) e
  **Terminali / Riconnessione automatica** (`_section_sessions`). I widget e le variabili hanno
  gli stessi nomi (`_notif_vars`, `_var_terminal`, `_reconnect_vars`), quindi caricamento, salvataggio,
  import e test non cambiano. Le pagine non scorrevano e Generale non entrava più nella finestra:
  nuovo componente `widgets.ScrollFrame` (Canvas + barra, che compare solo quando serve, rotella del
  mouse solo con il puntatore sopra l'area, l'area interna ha sempre la larghezza della finestra;
  colori seguono il tema).
  *Test*: nel test del dialog costruito nascosto (Generale scorre e contiene le sezioni, i widget
  esistono, le due pagine non ci sono più); `test_backup` aggiornato (le pagine attese).

- **2026-11-02** — **Finestre modali: non compaiono più a sinistra per poi saltare al centro.**
  *Sintomo*: confermando "Elimina..." o "Nuova cartella..." la finestra nasceva a sinistra e si
  spostava al centro.
  *Causa*: le finestre del browser file nascevano visibili alla posizione predefinita e `_place`
  le centrava dopo. `theme.toplevel` (barra del titolo scura) chiama `update_idletasks()`, che mostra
  la finestra già alla creazione; nasconderla con `withdraw()` rischiava di far perdere il tema alla
  barra del titolo.
  *Fix*: `theme.hide_until_placed(win)` la crea **trasparente** (`-alpha 0`) e `theme.reveal(win)` la
  rende opaca dopo `geometry(...)`. Applicato a tutte le finestre di `transfer_dialog.py` (`_window` /
  `_place`: conferma eliminazione, nuova cartella, revisione upload, conflitti, host su PROD, modifiche,
  avanzamento) e al selettore "Apri con" (`text_editor.py`).
  Applicato anche alle tre modali di `settings_dialog.py` (form host, form porta, import).
  *Test*: la finestra è trasparente prima di `_place` e opaca dopo (provato su una finestra tenuta
  nascosta, quindi senza mostrare nulla). Non verificato a occhio che il salto sia sparito.

- **2026-11-02** — **Browser file: "Nuova cartella..." ed "Elimina...".**
  - *Nuova cartella* (pulsante, menu contestuale): chiede il nome in una finestra a tema che
    convalida mentre scrivi (`folder_name_error`: non vuoto, niente `/`, `.` o `..`, niente
    caratteri di controllo, massimo 255 byte) e crea la cartella nella cartella aperta con
    permessi 0755 (`RemoteSession.make_folder`). Rifiuta un nome già occupato anche da un file.
    Non si crea dai risultati di una ricerca. Su PROD serve digitare il nome host, come per ogni
    scrittura.
  - *Elimina* (pulsante, menu contestuale, tasto Canc): lavora su tutta la selezione. Prima mostra
    una conferma con l'elenco di ciò che va via e l'avviso che è **definitivo** (sul server non c'è
    cestino); su PROD serve anche digitare l'host; il focus parte su Annulla.
    `RemoteSession.delete` elimina file, collegamenti e cartelle **vuote**, uno alla volta: un
    errore non ferma gli altri e finisce nel riepilogo (finestra con i motivi).
  - *Sicurezza* (decisioni): mai ricorsivo (una cartella con dentro qualcosa è rifiutata con
    "la cartella non è vuota"); un collegamento si elimina da solo e **mai** la sua destinazione,
    anche quando l'elenco lo mostra come cartella (`lstat`, non `stat`); `delete_refusal` rifiuta la
    radice in qualsiasi scrittura (`/`, `//`, `///`: POSIX non normalizza `//` e il primo test lo
    lasciava passare), i percorsi relativi e quelli con `.` o `..`.
  - Dai risultati di una ricerca si può eliminare: le righe tolte spariscono dall'elenco senza
    rifare la ricerca. Dalla cartella aperta l'elenco si ricarica.
  - *Test*: `test_remote_transfer.py` +36 (logica con finto SFTP: nomi, rifiuti, collegamenti,
    cartelle piene, annullamento, permessi; finestra costruita **nascosta** con conferme
    simulate, mai mostrata). Il finto server ora elenca anche le sottocartelle come il vero SFTP.
    Le due finestre nuove (`NameDialog`, `DeleteConfirm`) non sono state viste a schermo.

- **2026-11-02** — **Impostazioni: la pagina Gruppi non tronca più "Giù"; finestra più larga.**
  *Sintomo* (da screenshot): nella pagina Gruppi la fila "Aggiungi · Rinomina · Elimina · Su · Giù"
  perdeva l'ultimo pulsante alla dimensione di apertura (960 px).
  *Causa* (misurata, scala 100%): le due colonne erano uguali (`uniform`), circa 337 px ciascuna, ma la
  fila di sinistra ne chiede 387 (quella di destra 216).
  *Fix* (`settings_dialog.py`): le colonne non sono più uniformi; ognuna ha come larghezza minima
  quella *misurata* della propria fila di pulsanti (`winfo_reqwidth`), quindi vale a qualsiasi scala
  DPI. Dimensioni in `SettingsDialog.DEFAULT_SIZE = (1040, 680)` (era 960×680) e
  `MIN_SIZE = (920, 600)` (era 860×600): a 920 le due colonne (615 px) entrano ancora affiancate.
  *Test*: 4 controlli nel test nascosto del dialog (nessuna finestra mostrata): le due file hanno la
  larghezza che serve, a finestra minima entrano affiancate, il default non è sotto il minimo.
  *Nota*: le altre pagine non sono state riviste a questa larghezza.

- **2026-11-02** — **Impostazioni: "Salva" non chiude più la finestra.**
  *Perché*: ogni salvataggio richiudeva il dialog e obbligava a riaprirlo per fare la modifica
  successiva (o per ricontrollare). Ora resta aperto finché non si preme Annulla o la X.
  *Come* (`settings_dialog.py`): dopo un salvataggio riuscito `_save` richiama `_load_values()`,
  cioè ricarica le copie di lavoro da ciò che è ora su disco (copia del config pulita, campi
  credenziali come scritti, nessuna modifica pendente né import in sospeso, quindi una modifica
  successiva viene tracciata di nuovo e non si salva due volte), e mostra nel piè di pagina
  "Impostazioni salvate." in verde (nuovo ruolo `ok` in `theme.py`), che sparisce da solo dopo 4 s.
  Un errore resta rosso e il dialog aperto come prima (`_sync_footer_role` sceglie il colore).
  *Nota*: il pulsante resta "Annulla"; dopo un salvataggio chiude semplicemente la finestra.
  *Test*: nuovo `test_save_keeps_dialog_open` in `test_config_editor.py` (9 controlli), costruisce il
  dialog nascosto e non mostra nulla, quindi gira anche senza `--gui`. Aggiornati i due test GUI
  che assumevano la chiusura (`test_config_editor`, `test_settings_monitor`): non rieseguiti con
  `--gui` in questa sessione, per non rubare il focus.

- **2026-11-02** — **Test: quelli che aprono finestre girano solo con `--gui`.**
  *Perché*: i test dei dialog creavano popup Tk e console vere (`test_console_injection`), rubando
  il focus a chi lavora sulla stessa macchina; in più, con qualcuno che usa tastiera e mouse nel
  frattempo, diventavano instabili (un controllo sul dialog di revisione dell'upload è fallito
  una volta e `test_features` un'altra, per poi passare al giro dopo senza cambiare codice).
  *Come*: `tests/_gui.py` espone `gui.run(test)`, che esegue il test solo con `--gui` o con
  `SSHCM_GUI_TESTS=1` e altrimenti stampa "skipped". Saltati di default: `test_dialog_groups_backup_import`,
  `test_dialog_save_and_cancel`, `test_popup` (gruppi), `test_dialogs` / `test_file_window` /
  `test_tail_window`, `test_popup_and_settings_dialog`, `test_file_search_dialog`,
  `test_console_injection` e tutto `test_token_dialog.py`. `test_terminal_tabs.py --real` era già opzionale.
  *Nota*: nessun test è stato cancellato (molti file sono nuovi e non ancora in git); la copertura delle
  finestre c'è ancora, ma va chiesta. Prima di una release conviene un giro con `--gui` a macchina libera:
  l'ultimo giro completo (tutti verdi) è stato fatto prima di questa modifica.

- **2026-11-02** — **Preferito e gruppi dal form dell'host; diagnostica dei crash.**
  - *Form host* (Impostazioni → Host → Aggiungi / Modifica): nuova sezione **Preferiti e gruppi** con
    l'interruttore "Nei preferiti", una casella per ogni gruppo esistente (un host può stare in più
    gruppi) e il campo "Nuovo gruppo" che crea il gruppo e ci mette l'host. Come il resto del dialog
    lavora sulle copie di lavoro e si scrive con Salva. Un nome di gruppo già esistente (senza
    distinguere maiuscole) è rifiutato *prima* di toccare il config, quindi il form resta aperto
    e non cambia nulla. Se l'host viene rinominato, preferito e gruppi lo seguono.
  - *Perché la diagnostica* (`diagnostics.py`, attivata da `main.py`): durante la prova con `run.py`
    il processo è sparito alle 13:57:52, subito dopo l'apertura della scheda di un host aggiunto a
    mano, **senza traceback**, senza evento di crash in Windows e senza riga di uscita nel log.
    *Causa non accertata.* Ipotesi principale: l'iniezione della password fa `AttachConsole`
    sulla console altrui e, se quella console viene chiusa mentre siamo agganciati, Windows manda
    `CTRL_CLOSE_EVENT` anche a noi e il processo termina in silenzio (nessun
    `SetConsoleCtrlHandler` nel codice; il rischio esisteva già, ma schede e "Apri tutti" lo
    espongono di più). Un esperimento per riprodurlo non è stato conclusivo (la chiusura della
    finestra di Windows Terminal da `WM_CLOSE` non ha avuto effetto).
    *Cosa lascia ora l'app*: `~/ssh_connection_crash.log` con lo stack Python di un crash nativo
    (`faulthandler`), le eccezioni non gestite (anche nei thread) nel log normale, ogni evento di
    console ricevuto (`Console control event received: CTRL_CLOSE_EVENT ...`) e la riga
    `Process exiting normally (atexit)` all'uscita pulita. Nessun cambio di comportamento (il
    gestore restituisce False). Se la riga `atexit` manca e non c'è né un evento di console né un
    traceback, il processo è stato ucciso dall'esterno.
  - *Possibile rimedio strutturale, non fatto*: eseguire l'iniezione in un sottoprocesso breve, così
    che un'eventuale morte per console chiusa non porti giù l'app.
  - *Nota operativa*: quando l'app muore, le console nascoste dei login di Init restano vive e
    orfane (tunnel ancora aperti ma invisibili all'app). I click normali funzionano (la porta è già
    aperta), un nuovo Init invece si scontra con le porte occupate.
  - *Test*: `test_config_editor.py` 87 (+6), `test_diagnostics.py` 13.

- **2026-11-02** — **Gruppi anche in "Cerca file", gruppo ricordato, voce "Riconnetti" nel tray.**
  Chiude tre punti rimasti aperti dalla funzione Gruppi / Riconnessione.
  - *"Cerca file"*: il pannello host ha lo stesso combo "Tutti i gruppi" del popup (visibile solo
    se esistono gruppi). Se l'host richiesto non è nel gruppo salvato il filtro torna a "Tutti i
    gruppi", come già avviene per l'ambiente, così l'host selezionato resta visibile.
  - *Gruppo ricordato*: nuova preferenza `search_group` (stringa, `""` = tutti), condivisa da
    popup e "Cerca file". Nel popup si salva solo con un cambio esplicito *e* un host confermato
    (stesso criterio di `search_env`); in "Cerca file" si salva al cambio, perché lì non c'è un
    passo di conferma. Un gruppo salvato che non esiste più si ignora (torna "Tutti i gruppi").
    Sostituisce il comportamento precedente (gruppo azzerato a ogni apertura).
  - *"Riconnetti (N cadute)"*: sottomenu del tray, dopo "Cerca file...", che compare solo se c'è
    una sessione caduta (ssh morto, finestra ancora aperta: `tracker.is_active` ma non
    `session_alive`). Jump host esclusi (serve il token: si usa Init). Il clic passa da
    `SessionMonitor.reconnect(host)` (un solo tentativo alla volta per host, notifica l'esito) e
    riapre la sessione nella stessa finestra. La lista entra nello stato del refresh loop, altrimenti
    il menu non si ridisegnerebbe quando una sessione cade.
  - *Nota*: per ~1 s dopo l'avvio di un terminale l'host può comparire tra le cadute (la console
    c'è, ssh non ancora); la riconnessione non scrive mai in una sessione viva
    (`SshLauncher.reconnect` esce subito se `session_alive`).
  - *Test*: `test_groups.py` 67 (+13), `test_theme_file_search.py` 103 (+5).

- **2026-11-02** — **Browser file: salva sul server, "Segui file" (tail -f) e trasferimenti in blocco.**
  *Perché*: "Apri" dava solo una copia in sola lettura e i log si leggevano a scatti.
  - **Salva modifiche...**: accanto a ogni copia aperta resta un marker (host, percorso, size/mtime
    e hash scaricati). Una copia modificata non viene più cancellata alla chiusura dell'editor né
    da `purge_open_dir` (7 giorni). Il caricamento non è mai automatico: diff col file attuale del
    server, avvisi (server cambiato dopo il download, terminazioni di riga cambiate), host digitato
    su PROD. Scrittura: backup `.bak.<data>`, `.part` + rinomina atomica, permessi originali, byte
    intatti; un server cambiato tra revisione e invio fa rifiutare la scrittura.
  - **Segui** (`gui/tail_window.py`): `tail -F` in una sessione dedicata, buffer 20000 righe, filtro
    live, evidenziazione ERROR/WARN/Exception, Pausa, auto-scroll che si spegne scorrendo.
  - **Trasferimenti in blocco**: selezione multipla, download/upload ricorsivi con avanzamento,
    Annulla, riepilogo errori, scelta sovrascrivi/salta/rinomina, drop da Esplora risorse (ctypes,
    `gui/dropfiles.py`). Conferma esplicita; su PROD si digita l'host.
  - *Note*: drag-out verso Esplora risorse non supportato (serve OLE), c'è "Scarica...". Le cartelle
    collegate con link simbolici non si attraversano. Il callback del drop non deve chiamare Tk
    (corrompe lo stato di tkinter e abortisce il processo): mette solo in coda.
  - *Non provato a mano*: drop con file veri da Esplora risorse (testato con `WM_DROPFILES`
    sintetico), layout a schermo, server reali (SFTP finto; `tail -F` manca su alcuni Unix, es. AIX).
  - *Test*: `tests/test_remote_transfer.py` (178).

- **2026-11-02** — **Riconnessione automatica e terminali in schede di Windows Terminal.**
  *Riconnessione* (`session_monitor.py`, `reconnect_policy.py`, `ssh_launcher.py`): una sessione
  visibile di un host non-jump caduta con exit 255, con la finestra ancora aperta, viene riaperta
  da sola se `auto_reconnect` è acceso per il suo ambiente (TEST sì, PROD no di default).
  Backoff 5/15/45/120 s, al massimo 4 tentativi, un solo ciclo per host; il contatore si azzera
  dopo 10 minuti di sessione stabile o 15 di silenzio, così un host instabile non viene riaperto
  all'infinito. Il jump host non si riapre mai da solo (serve il token 2FA): un'unica notifica per
  ambiente dice di rilanciare Init. La nuova sessione è digitata nella stessa console (`Clear-Host;
  & ssh …` al prompt), quindi finestra o scheda e scrollback restano. API manuale:
  `SessionMonitor.reconnect(host)` / `SshLauncher.reconnect(host)`.
  *Schede* (`terminal_tabs.py`): con `terminal_mode` = `tabs_env` (una finestra wt per TEST e una
  per PROD) o `tabs_all` (una sola) i terminali si aprono con `wt -w <finestra> new-tab`; titolo
  `[ENV] host`, schede PROD rosse. Il PID del PowerShell si ritrova da un marker univoco nella riga
  di comando (`$env:SSHCM_TAG`). Se wt manca o non risponde si apre una finestra normale con una
  notifica. Default invariato (`separate`).
  *Verificato su questa macchina* (processo di prova, nessun host o password reali):
  `AttachConsole`/`WriteConsoleInputW` funzionano su un PowerShell in una scheda wt (ConPTY);
  la riconnessione nella stessa console funziona.
  *Decisione*: il titolo contiene anche `[TEST]/[PROD]` e non solo il nome host, perché in una
  finestra unica dice subito dove punta la scheda. Basta cambiare `terminal_tabs.py` per averne solo il nome.
  *Note*: in wt il `;` separa i sottocomandi, nei comandi va scritto `\;`. Gli esperimenti possono
  aver lasciato aperte finestre wt `sshcm-exp`, `sshcm-test`, `sshcm-prod`.
  *Limiti*: `tunnel_lost` su una sessione viva resta solo una notifica; i balloon della tray non
  hanno pulsanti, quindi niente "Riconnetti" nella notifica. Mai provato con un host SSH vero.

- **2026-11-02** — **Gruppi di host: filtro nella ricerca e sottomenu "Gruppi" nel tray.**
  *Perché*: TEST/PROD è un asse posizionale nel file ssh; serviva un raggruppamento libero (es.
  "Settlement", "Finance") senza toccare sicurezza, colori e banner PROD.
  *Come*: l'ambiente resta dedotto dal config; i gruppi sono preferenze (`host_groups`), un host
  può stare in più gruppi o in nessuno. Popup di ricerca: combo "Gruppo" (visibile solo se esistono
  gruppi), Ctrl+G, il testo digitato trova anche i nomi di gruppo (priorità sotto ai nomi host),
  etichetta del gruppo nella lista. Tray: "Gruppi > gruppo > Apri tutti + host", con la bitmap del
  loro ambiente. "Apri tutti" connette in sequenza gli host non attivi (un solo thread per gruppo,
  così il login del jump host non si apre due volte) e chiede conferma se il gruppo contiene host
  PROD. `MenuBitmaps.apply_plan` accetta sottomenu annidati.
  *Note*: il gruppo scelto nel popup non è salvato (si azzera a ogni apertura); il pannello host di
  "Cerca file" non mostra ancora il filtro gruppo. Test in `tests/test_groups.py` (54).

- **2026-11-02** — **Export / import completo, pagine Gruppi, Sessioni e Backup nelle Impostazioni.**
  *Perché*: spostare o ripristinare una postazione richiedeva di copiare a mano tre file
  (preferenze, `~/.ssh/config`, `settings.xml`).
  *Backup* (`config/backup.py`): un solo file JSON con `format_version`, sezioni opzionali
  preferenze / config SSH / credenziali. Le credenziali sono incluse solo su richiesta e **cifrate
  con una passphrase** (scrypt + AES-256-GCM): mai in chiaro nel file e non recuperabili senza.
  L'import accetta anche il vecchio `~/.ssh_connection_prefs.json` e un config SSH grezzo; un
  `format_version` più recente è rifiutato, i più vecchi passano da `_MIGRATIONS`.
  *Scelta del formato*: JSON (stdlib, stesso formato delle preferenze, liste e dizionari annidati);
  `.properties` è piatto, TOML non si scrive senza dipendenze, YAML è più fragile.
  *Sicurezza dell'import*: `plan_import` valida tutto prima di scrivere; `write_plan` torna
  indietro se un passo fallisce; il config sostituito viene copiato in `config.bak`. Nel dialog
  l'import è **caricato nelle Impostazioni** e si applica con Salva; Annulla lo scarta.
  *Gruppi*: pagina con gruppi liberi, nomi unici, host aggiunti da un selettore multiplo.
  Rinominare o eliminare un host aggiorna preferiti, gruppi e recenti, applicato a Salva.
  *Sessioni*: modalità terminale e riconnessione automatica per TEST e PROD (pagina separata da
  Generale, che non ha più spazio). Chiavi nuove in `app_settings.py`: `host_groups`,
  `terminal_mode`, `auto_reconnect`, con gli helper `groups_of`, `rename_host`, `forget_host`.
  *Note*: l'export legge lo stato salvato, non le modifiche non ancora salvate. Test in
  `tests/test_backup.py` (110). Le pagine nuove non sono state viste a schermo.
  *Serve rigenerare l'exe* (`py build_release.py`) perché tutto questo sia attivo.

- **2026-10-30** — **Fix falsi "Tunnel perso" a raffica (centinaia in pochi minuti).**
  *Sintomo*: dopo Init TEST, notifiche continue "La porta locale N (host) non è più in
  ascolto" su porte a rotazione (2222/2227/…, poi 2223/2228/…), mentre i tunnel
  funzionavano. Nei mesi precedenti il log ne conteneva solo 3 (tutte "porta occupata").
  *Causa*: `psutil.net_connections()` su questa macchina restituisce una tabella TCP
  **incompleta**: dei listener reali ne mostra solo una manciata, e il sottoinsieme
  cambia da una lettura all'altra (verificato: 20 socket aperti dal test, psutil ne
  vede 3-4; sparivano e riapparivano anche 135/445/3389). `_check_tunnels` considerava
  "perso" ogni porta assente dalla tabella.
  *Fix* (`session_monitor.py`): `_listening_ssh_ports` diventa `_listening_ports`
  (porte di ssh + porte di altri programmi) e una porta non elencata viene verificata
  con un **bind di prova su 127.0.0.1** (`_port_in_use`, nessuna connessione, quindi
  nessun traffico verso l'host remoto): se il bind fallisce la porta è in uso e il
  tunnel è considerato attivo. La tabella resta autorevole quando elenca la porta
  (di ssh → ok; di un altro programma → "occupata"). Stessa logica in
  `missing_forward_ports`, che altrimenti avrebbe tentato `~C -L` su forward già vivi.
  *Test*: `tests/test_settings_monitor.py` [6] aggiornato; casi nuovi per tabella
  parziale, porta di altro programma e bind di prova reale (92/92 ok).
  *Nota*: serve rigenerare l'exe (`py build_release.py`) perché il fix sia attivo.
  Non è chiaro cosa abbia reso la tabella TCP incompleta proprio oggi (build Windows
  10.0.26300 o un filtro di rete/EDR): il fix non dipende dalla causa.

- **2026-09-21** — **Scorciatoia visibile nel menu tray**: la voce
  **"Cerca host..."** mostra ora `Ctrl+Shift+Space` allineato a destra, come
  fanno le voci native di Windows (Explorer, Blocco note).
  *Perché*: l'hotkey globale era scoperto solo leggendo il README; averlo sotto
  gli occhi al passaggio del mouse lo rende scopribile.
  *Come*: un **tab** nella stringa dell'item — Windows allinea a destra e
  disegna in grigio ciò che segue `	`. pystray passa `MenuItem.text` dritto a
  `MENUITEMINFO.dwTypeData`, quindi non serve nessuna chiamata Win32 in più né
  toccare `win32_menu_bitmaps.py` (che usa solo `MIIM_BITMAP`, il testo resta
  intatto). Verificato il round-trip `AppendMenuW`/`GetMenuStringW`: il tab
  sopravvive.
  - Il label vive in `HotkeyManager.SHORTCUT_LABEL`, accanto alla
    `RegisterHotKey`, così non può divergere dai tasti realmente registrati.
  - Le voci **"Cerca..."** dei sottomenu TEST/PROD restano senza hint: aprono
    la ricerca pre-filtrata, che l'hotkey globale non fa.

### Modificato
- **2026-10-07** — **Token di Init visibile di default.** Il campo della finestra del token
  mostra le cifre mentre le scrivi (prima erano `•`): un token SecurID dura pochi secondi e
  un errore di battitura costa un login fallito. L'occhio accanto al campo lo nasconde.
- **2026-10-07** — **Host nuovo fuori da Init: la porta si aggiunge al login già aperto.**
  Cliccando una macchina la cui porta non è ancora inoltrata, `ensure_route` scrive nella
  console del login il comando di escape di ssh (`Invio`, `~C`, `-L porta:dest:porta`,
  `ConsoleInjector.add_local_forward`) e attende la porta: nessun nuovo login né token.
  I login partono con `-o EnableEscapeCommandline=yes` (OpenSSH 9.2+ lo disattiva di
  default). Se la porta non compare entro 5 s (sessione avviata prima di questa modifica)
  parte una notifica che chiede di rilanciare Init.
  - *Provato dal vivo* con login_test reale: porta 2299 aggiunta con keepalive `watch`
    in esecuzione; poi 2298 aggiunta tramite una voce temporanea nel config (ripristinato
    byte per byte), via `add_missing_forwards`.
  - *Nota*: i login già aperti prima di questa versione non hanno l'opzione: serve un
    ultimo Init per riaprirli.
- **2026-10-07** — **Porte aggiunte al config attive riaprendo Init, senza chiudere l'app.**
  Il login (`login_test`/`login_prod`) tiene solo i `LocalForward` letti all'avvio di ssh,
  ma Init lo riusava se ancora vivo: le porte nuove restavano non inoltrate finché non si
  chiudeva l'app (che uccide le console nascoste). Ora Init confronta i `LocalForward` di
  `ssh -G login` con le porte in LISTEN (`SessionMonitor.missing_forward_ports`); se ne
  manca qualcuna chiude login (anche se visibile, altrimenti il vecchio ssh terrebbe le
  porte occupate) e target, e li riapre col token appena inserito.
  - *Nota*: serve un nuovo login, quindi un token fresco: è già quello chiesto da Init.
    Il click su un singolo host non riapre il login (non ha un token).
  - `SessionMonitor._forward_ports` usa ora `resolve_forward_ports` (stessa logica, senza cache).
- **2026-09-30** — **Finestra del token di Init TEST / Init PROD istantanea e a tema.**
  Era un dialog WinForms lanciato come processo PowerShell: circa **2,8 s** misurati
  prima ancora che esistesse la finestra (avvio di powershell.exe, caricamento degli
  assembly, compilazione C# dell'`Add-Type` per il primo piano). In più ignorava il tema
  ed era sfocato, perché non era DPI aware. Ora è una finestra Tk pre-caricata sul thread
  del popup (`gui/token_dialog.py`) e appare in circa **0,1 s**.
  - Stesso stile delle altre finestre: chip TEST/PROD, host che verranno aperti, token
    mascherato con mostra/nascondi, Invio = Connetti, Esc = Annulla. Il token vuoto è
    rifiutato nella finestra.
  - L'orchestratore la usa tramite `InitOrchestrator.token_prompt`, installato dalla
    tray; senza tray (CLI) resta il dialog PowerShell. Il vecchio motivo per non usare Tk
    (un root Tk su un thread worker disturbava la tray) non vale più: il thread Tk del
    popup esiste già ed è stabile.
  - Una finestra per ambiente (TEST e PROD possono aspettare insieme), timeout 300 s,
    campo svuotato a ogni chiusura. Test: `tests/test_token_dialog.py`.
- **2026-09-30** — **Nuovo aspetto in stile Windows 11** per Cerca host, Cerca file e
  Impostazioni (la UI precedente era poco curata: bande blu, bordi neri, liste fitte).
  - *Impostazioni*: barra di navigazione a sinistra (Generale, Aspetto, Host, Utente e
    password, Preferiti, Notifiche, Info) e pagine fatte di card con titolo, descrizione e
    controllo a destra. Interruttori on/off al posto delle caselle. Il **tema scuro** ha
    l'anteprima immediata e Annulla la toglie.
  - *Cerca host*: campo di ricerca con lente e placeholder, selettore segmentato
    Tutti/TEST/PROD, righe più alte con l'**icona di stato** del menu tray (cerchio TEST /
    quadrato PROD, verde se connesso), sezioni come piccoli titoli.
  - *Cerca file*: pannello host come barra laterale, pulsanti icona con tooltip per
    indietro/su/home/aggiorna, filtri con placeholder, chip TEST/PROD, icone cartella/file
    disegnate, tabella senza bordi pesanti.
  - Nuovo `gui/widgets.py` (Button, IconButton, Tooltip, Card, setting_row, Toggle,
    Segmented, SearchEntry, Sidebar, ListView). `ListView` è una Treeview con l'API della
    Listbox, così la logica di popup, pannello host e preferiti non è cambiata.
    `gui/theme.py` ha ora palette Windows 11 / One Half Dark con superfici (bg, card, nav),
    colori di hover e ttk `clam` ristilizzato in entrambi i temi.
  - I pulsanti secondari hanno un bordo da 1 px ottenuto con una cornice: `tk.Button` su
    Windows ignora `highlightthickness`.
- **2026-09-30** — Scheda **Notifiche** spostata dopo **Preferiti** (ordine: Generale,
  Preferiti, Notifiche, Info): i preferiti si usano più spesso delle notifiche.
- **2026-09-28** — **"Apri utente e password" nella scheda Info** delle Impostazioni.
  Apre in Blocco note `~/.m2/settings.xml`, da cui l'app legge nome utente e password
  (primo `<server>`). Se il file non esiste lo crea da un modello con i segnaposto
  `INSERISCI_UTENTE` / `INSERISCI_PASSWORD` e spiega cosa compilare. Un file esistente
  non viene mai toccato, perché può essere anche la vera configurazione Maven. Le
  modifiche valgono dalla prossima connessione: `ConfigLoader.load()` rilegge il file
  a ogni lancio.
  - I segnaposto non compilati sono trattati come "credenziali assenti", così non
    vengono mai digitati come password in un login.
  - **Fix** in `ConfigLoader._load_maven_credentials`: `a.find(x) or a.find(ns_x)`
    scartava gli elementi trovati, perché un `Element` senza figli è *falsy*. Un
    `settings.xml` **senza namespace** Maven quindi non forniva credenziali. Ora c'è
    `_find()` con `is not None`. Il file reale con namespace funzionava già e
    continua a funzionare (verificato).
- **2026-09-28** — **Rimossi dal repository i file `__pycache__`/`*.pyc`** (17 file
  tracciati per errore) e aggiunti al `.gitignore`. Sono bytecode rigenerato a ogni
  esecuzione: comparivano sempre come modifiche non committate. I file restano su disco.
- **2026-09-28** — **Dialog Impostazioni: preferiti e scorciatoia più chiari** (feedback
  d'uso).
  - *Preferiti*: la lista a selezione multipla non si capiva. Ora in alto ci sono tutti
    gli host, con un filtro; si seleziona una riga e si preme **"Aggiungi ai
    preferiti"** (o doppio clic). Sotto c'è la lista dei preferiti già aggiunti, con
    **Rimuovi** e **Su/Giù** per l'ordine, che è quello di menu e popup. I preferiti
    non più presenti nel config restano visibili come "(non più nel config)" invece
    di sparire in silenzio.
  - *Scorciatoia*: le checkbox dei modificatori + combo del tasto sono sostituite da
    un **campo di cattura**. Clicchi e premi la combinazione (anteprima dei
    modificatori premuti, Esc annulla), con il pulsante **"Predefinita"**
    (Ctrl+Shift+Space). Il tasto finale si legge dal codice virtuale di Windows
    (`event.keycode`), non dal keysym, che dipende dal layout: con la tastiera
    italiana Shift+1 dà "exclam". Mentre il campo ha il focus l'hotkey globale è
    **sospesa** (`TrayIconManager._suspend_hotkey`); altrimenti `RegisterHotKey`
    intercetterebbe la combinazione attuale e aprirebbe la ricerca.
  - *Avvio automatico*: sotto la checkbox c'è una riga che dice cosa parte al login:
    il collegamento in *Esecuzione automatica* oppure l'exe registrato in `Run`, con
    un avviso se quel file non esiste più. All'avvio `autostart.refresh_path()`
    aggiorna la voce `Run` se punta a un exe spostato o rinominato, e ogni
    salvataggio con la checkbox attiva riscrive il percorso corrente.
  - Test: `binding_from_keys`, cattura con sospensione/ripristino dell'hotkey,
    aggiungi/rimuovi/riordina preferiti. `tests/test_features.py` ora usa un file
    prefs temporaneo: leggeva quello reale e falliva con una scorciatoia
    personalizzata.
  - *Nota*: `tests/test_settings_monitor.py` era stato rimosso dal "Cleanup" di
    Sophos (evento sulla versione con i binari rinominati) ed è stato ricreato
    nella versione pulita.

### Corretto
- **2026-10-01** — **Le Impostazioni non restano più sempre in primo piano.** La finestra
  era aperta con `-topmost` e tutte le altre applicazioni finivano sotto di lei; lo stesso
  valeva per i form modali *Host* e *Porta*. Ora si porta davanti una volta sola
  all'apertura (`_force_foreground`, come "Cerca file"), poi si comporta come una finestra
  normale: le app aperte dopo le vanno sopra e si ritrova dalla barra delle applicazioni,
  da Alt+Tab o riaprendola dalla tray. I due form, `transient`, restano sopra le
  Impostazioni ma non sopra le altre app.
  - *Verifica*: stili Win32 della finestra (niente `WS_EX_TOPMOST`, nessun owner, niente
    tool window, quindi pulsante sulla taskbar) e z-order con Blocco note aperto dopo:
    Blocco note, poi il form Host, poi le Impostazioni.
  - Restano `-topmost` il popup di ricerca e la finestra del token di Init, che sono
    finestre "volanti" aperte da hotkey o tray e chiuse subito dopo l'uso.
- **2026-09-30** — **"Cerca file" non trovava nulla nelle cartelle applicative**:
  0 risultati in 0,1 s su `/app/nets/batchcommon` di `stlit1te01`, dove i file c'erano.
  *Causa*: la cartella è una catena di link simbolici. `batchcommon` punta a
  `BATCHCOMMON_3.2.0.3`, `files` a `/files/nets/batchcommon_3.0.0/`, `clear` a
  `/files/nets/batchcommon/clear`. Senza opzioni `find` non segue i link, nemmeno quello
  di partenza, mentre il controllo `[ -d ]` iniziale li segue: nessun errore e nessun
  risultato.
  *Fix*: `find -L` in tutte le invocazioni dello script. Con `-L` anche `-type f`,
  dimensione e data si riferiscono al file puntato. GNU find riconosce i cicli di link e
  li salta; valgono i limiti già presenti (2000 risultati, timeout).
  - Verificato dal vivo: la stessa ricerca ora trova 2 file (quello in `files/clear` e la
    copia `.pgp` in `files/cache/outgoing/completed`) in 1,4 s.
  - Test di regressione sulla presenza di `-L`. Il test locale con `sh` non può creare
    link simbolici veri su Windows senza privilegi.
- **2026-09-30** — **Finestre sfocate** su schermi con ridimensionamento (es. 125%). Il
  processo non dichiarava la *DPI awareness*: Windows disegnava le finestre Tk a 96 DPI e
  le ingrandiva come bitmap, con testo impastato. Ora `main.py` chiama
  `theme.enable_dpi_awareness()` prima di creare qualsiasi finestra (anche il messaggio di
  avvio e la tray): `SetProcessDpiAwarenessContext(SYSTEM_AWARE)`, con fallback
  `SetProcessDpiAwareness(1)` / `SetProcessDPIAware()`.
  - *System aware* e non per-monitor: Tk 8.6 non gestisce `WM_DPICHANGED`, così su un
    monitor con DPI diverso ci pensa ancora Windows.
  - Tk scala da sé i font (in punti), non le misure in pixel: geometrie, larghezze fisse,
    `wraplength`, altezza della banda e righe del Treeview passano da `theme.px()`
    (fattore = DPI / 96). Impostazioni un po' più alta (640 px logici) per la nuova voce.
  - Anche il menu tray e le sue icone di stato (`SM_CXMENUCHECK`) sono ora nitidi.

### Aggiunto
- **2026-10-01** — **Scelta dell'editor per i file di testo, "Apri con" con Solo questa
  volta / Sempre.** Prima "Apri" del config usava `os.startfile`: il config non ha
  estensione, quindi Windows chiedeva il programma ogni volta, senza poterlo ricordare. I
  file di "Cerca file" e le credenziali andavano sempre in Blocco note, senza scelta.
  - Nuovo `gui/text_editor.py`. Finché non c'è un editor salvato, una finestra "Apri con"
    elenca gli editor trovati sul PC e permette di sceglierne un altro con
    **Sfoglia...**; poi **Solo questa volta** o **Sempre**. Su questo PC trova Blocco note,
    Notepad++ (predefinito per .txt), klogg (predefinito per .log) e VS Code.
  - Vale per tutti gli "Apri" delle Impostazioni (config SSH, utente e password,
    preferenze, log) e per il doppio clic / Invio su un file in "Cerca file". Gli archivi
    e i documenti (`.gz`, `.zip`, `.pdf`, `.xlsx`…) continuano ad aprirsi con il loro
    programma.
  - *Impostazioni → Generale → Editor dei file di testo*: combo con "Chiedi ogni volta"
    (il default) e gli editor trovati, più Sfoglia...; nuova preferenza `text_editor`.
  - "Cerca file": annullare "Apri con" non apre nulla e cancella subito la copia
    temporanea. La pulizia alla chiusura dell'editor resta (`NOTEPAD_HANDOFF_SECONDS` →
    `EDITOR_HANDOFF_SECONDS`): un editor che passa il file a una finestra già aperta ed
    esce subito (Notepad++, VS Code, Blocco note a schede) lascia la copia a
    `purge_open_dir()`.
  - *Scelta*: una preferenza dell'app invece dell'associazione di Windows. Il config non
    ha estensione e i file remoti ne hanno di ogni tipo (`.log`, `.out`, `.1`…), quindi un
    solo editor per tutti è più prevedibile, e l'app ha bisogno dell'handle del processo
    per cancellare la copia.
  - Build: aggiunto l'hidden import `ssh_connection.gui.text_editor` (build_release,
    build_debug, spec).
- **2026-10-01** — **Più porte inoltrate per host dalla GUI** (*Impostazioni → Host →
  Modifica*, sezione **Porte inoltrate**). Prima la GUI gestiva solo il tunnel SSH
  sul jump host: le altre righe `LocalForward` nel blocco dell'host (DB, HSM, mbean JMX…)
  si potevano aggiungere solo a mano nel config. Così la GUI non copriva tutto quello che
  si fa nel file.
  - Tabella con porta locale, destinazione e descrizione (il commento subito sopra la
    riga, es. `# mbean di GWEPS`), con **Aggiungi porta… / Modifica… / Elimina**. Il form
    della porta chiede porta locale, destinazione (vuoto = `localhost`, cioè l'host
    stesso), porta remota (vuoto = uguale alla locale) e descrizione. Disponibile anche
    per un host nuovo e per gli host diretti. La tabella degli host ha la nuova colonna
    "Porte inoltrate".
  - `SshConfigDocument.forwards()` / `check_forwards()` / `set_forwards()`. Le righe non
    toccate restano identiche; quelle modificate sono riscritte sul posto; quelle
    eliminate spariscono con il loro commento; le nuove vanno in fondo al blocco con
    l'indentazione delle righe vicine. I commenti che sono direttive commentate
    (`#LocalForward …`) non sono presi come descrizione.
  - *Conflitti*. Errore se la porta locale è già quella di un tunnel di un jump host
    (sempre aperta con lui), se è doppia nello stesso host o se è già inoltrata da un
    blocco wildcard che vale anche per quell'host (es. `Host *it1te*` → 1523): ssh non
    riuscirebbe ad aprirla. **Solo un avviso** (con conferma) se un *altro* host usa la
    stessa porta locale. Il config reale lo fa apposta (3050, 9978, 25000… su più host):
    vuol dire solo che le due sessioni non si aprono insieme.
  - Le porte già presenti nel file e non modificate non vengono ricontrollate, così un
    conflitto preesistente non blocca le altre modifiche. Modifica dell'host e porte si
    applicano insieme: se una delle due fallisce, la copia di lavoro torna com'era.
  - Come per ogni modifica al config: valgono dalla prossima apertura della sessione
    dell'host, senza riavviare l'app.
- **2026-09-30** — **Host, jump host e credenziali modificabili dalle Impostazioni**, senza
  aprire i file a mano (richiesta d'uso: ogni nuovo server voleva due modifiche coordinate
  nel config, tunnel sul jump host e voce Host, fatte in Blocco note).
  - *Impostazioni → Host*: indirizzi di `login_test` / `login_prod` e tabella degli host
    con ricerca. **Aggiungi host** chiede ambiente, nome, descrizione, server di
    destinazione (vuoto = uguale al nome), porta SSH e porta locale (vuoto = la prima
    libera). Crea `LocalForward <porta> <server>:22` sul jump host e il blocco
    `Host … HostName localhost / Port <porta>` in fondo alla sezione. **Modifica**
    (anche rinomina, che aggiorna i preferiti) ed **Elimina** agiscono su entrambi.
  - Nuovo `ssh/ssh_config_editor.py` (`SshConfigDocument`). Modifica solo le righe
    coinvolte copiandone l'indentazione: commenti, tab, CRLF/BOM, blocchi `Host *it1tf*`
    dei DB e note restano identici (verificato sul config reale: il diff contiene solo le
    righe attese e `ssh -G` legge i nuovi tunnel). Validazioni: nome unico, porte libere
    anche rispetto ai tunnel DB wildcard, descrizione che non nomina l'altro ambiente
    (altrimenti il parser cambierebbe sezione).
  - *Sicurezza del file*: si scrive solo con **Salva**; prima `config.bak`, poi la
    sostituzione atomica. Se il config è cambiato su disco dopo l'apertura delle
    Impostazioni il salvataggio si rifiuta invece di sovrascrivere.
  - *Impostazioni → Utente e password*: nome utente e password (mascherata, con
    mostra/nascondi) al posto di Blocco note. `ConfigLoader.save_maven_credentials` cambia
    solo il testo di `<username>`/`<password>` del primo `<server>` di `~/.m2/settings.xml`
    (con escaping XML) e lascia intatto il resto, anche una vera configurazione Maven.
  - **Trovato nel config reale**: `travelit1pe05` è definito **due volte** in PROD
    (porta 3229 e porta 3238, verso `travelit1te05`). ssh usa solo il primo blocco. La
    tabella lo segnala ("definito due volte!") e non lo modifica: va corretto a mano.
  - Test: nuovo `tests/test_config_editor.py` (55 controlli: modello, aggiunta, modifica,
    eliminazione, validazioni, CRLF/BOM, backup, modifica concorrente, credenziali,
    Salva/Annulla del dialog), tutto su file temporanei.
- **2026-09-30** — **Tema scuro One Half Dark** per le finestre dell'app (Cerca host,
  Cerca file, Impostazioni), attivabile in *Impostazioni → Generale → "Tema scuro (One
  Half Dark)"* (preferenza `dark_theme`, default spento). Palette dello schema One Half
  Dark di Windows Terminal (sfondo `#282c34`, testo `#dcdfe4`, accento blu `#61afef`,
  verde/giallo/rosso per TEST/PROD/errori). Il font resta Segoe UI in entrambi i temi.
  - Si applica al salvataggio, senza riavvio: tutte le finestre aperte vengono ridipinte,
    barra del titolo compresa (`DwmSetWindowAttribute`, dark mode immersiva).
  - *Come*: nuovo modulo `gui/theme.py`. I widget non ricevono più colori fissi ma un
    **ruolo** (`theme.style(w, "button")`); `theme.use(dark)` riapplica la palette a tutti.
    I colori che dipendono dallo stato (stato in errore, pulsante Interrompi, etichetta
    TEST/PROD) cambiano ruolo con `set_role`. Le costanti `_C_*` di `search_dialog.py` e
    `file_search_dialog.py` sono state rimosse.
  - I widget ttk usano il tema nativo `vista` in chiaro (aspetto invariato) e `clam` in
    scuro, l'unico che accetta colori. Le `tk.Scrollbar` (native, non colorabili) sono
    diventate `ttk.Scrollbar`; il bordo di campi e liste è ora un `highlight` di 1 px
    (grigio, blu sul campo col focus) al posto del `relief="solid"` nero.
  - La lista a tendina delle combobox è creata una volta sola da ttk: viene ricolorata
    esplicitamente (`ttk::combobox::PopdownWindow`).
  - Non toccati: menu tray (nativo Windows), dialog di sistema (Salva con nome, conferme),
    dialog del token Init (WinForms) e schema colori delle console PROD.
  - Test: in `test_theme_file_search.py` il cambio tema a finestra aperta ridipinge sfondo,
    stato in errore e righe separatore, in entrambe le direzioni. `ssh_connection.gui.theme`
    aggiunto agli hidden import di `build_release.py` / `build_debug.py` e degli spec.
- **2026-09-30** — **"Cerca file": navigazione delle cartelle come WinSCP** (richiesta
  d'uso: con la sola ricerca non si vedevano cartelle e percorsi). La lista mostra la
  cartella corrente: prima le cartelle, poi i file, con `..` in cima; i link simbolici
  sono segnati con `→`.
  - *Muoversi*: doppio clic o Invio su una cartella per entrarci; `..`, Backspace o ▲
    per salire; ◀ (o Alt+←) per tornare alla cartella precedente; ⌂ per la home; ⟳ per
    aggiornare. Il percorso si può scrivere nella barra (Invio). La tendina propone le
    ultime cartelle visitate o cercate su quell'host.
  - *Link simbolici*: vengono seguiti per capire se puntano a una cartella, e il percorso
    resta quello **logico** (`/app/nets/batchcommon/files/clear`), come in WinSCP, non
    quello fisico a cui risolvono. Un link rotto compare come file da 0 byte.
  - *Filtro*: scrivendo nel campo **Nome** si filtra la cartella corrente in locale,
    senza richieste al server. **Invio** o **Cerca** lanciano la ricerca remota
    (`find -L`) *a partire dalla cartella corrente*. I risultati mostrano la colonna
    Cartella e una barra "Risultati della ricerca in …" con "✕ Torna alla cartella".
    **"Vai alla cartella"** apre la cartella del risultato con il file selezionato.
  - *File*: doppio clic apre in Blocco note dalla copia temporanea, come prima. Scarica e
    Copia percorso funzionano anche sulle cartelle (solo copia percorso).
  - *Apertura*: scelto un host, la sua ultima cartella (o `~`) viene elencata da sola
    **solo se il tunnel è già attivo** (`route_ready`, probe TCP sulla porta locale).
    Scorrere la lista degli host non deve mai aprire un login con token. Se il tunnel è
    giù, la riga di stato lo dice e un'azione esplicita (Invio sull'host, ⟳, un percorso)
    si connette come un terminale, aprendo il login se serve. L'elenco automatico parte
    400 ms dopo la scelta, così digitare nel filtro host non connette a ogni tasto.
  - *Cambio host durante un'operazione lenta*: ora è permesso. La sessione vecchia viene
    chiusa e il suo risultato tardivo scartato. Lo stato "occupato" è legato alla sessione
    (`_busy_session`). `RemoteSession.close()` marca la sessione come chiusa e un
    `connect()` ancora in corso su un worker non tiene la connessione (niente
    connessioni orfane).
  - *Come*: `RemoteSession.listdir()` / `resolve_folder()` via SFTP (`listdir_attr`, più
    `stat` solo per i link), sulla stessa connessione paramiko. `RemoteFile` ha
    `is_dir` / `is_link`. Icone cartella/file disegnate con `PhotoImage`, perché Tk 8.6
    non disegna emoji fuori dal piano BMP.
  - *Incidente durante lo sviluppo*: una prova dal vivo, lanciata mentre l'app era chiusa
    per la build e quindi con i tunnel giù, ha aperto una console di login `login_test`
    (`ensure_route`). L'ho chiusa subito. Da qui la regola: l'elenco automatico e le prove
    sul server si fanno solo se `route_ready`. Nella stessa prova è emerso il bug di
    `connect()`, che chiamando `close()` per ripulire si marcava come chiuso: ora usa
    `_close_client()`.
  - Test: filesystem finto per navigazione, filtro locale, ricerca e "Vai alla cartella",
    errori, tunnel giù, cambio host durante un elenco lento; `listdir` con SFTP finto
    (link a cartella, link rotto, permessi, percorsi logici). 94 controlli, stabili su 3
    esecuzioni. Il crash dump del grep di Git generato dal test ora finisce nella
    cartella temporanea e non più nel repository.
- **2026-09-30** — **"Cerca file": pannello host come il popup "Cerca host"** (feedback
  d'uso: mancavano il filtro Tutti/TEST/PROD e i preferiti/recenti, e la combo scrivibile
  non si capiva). A sinistra ora c'è un campo di ricerca, la combo Tutti/TEST/PROD e la
  lista con le sezioni **★ Preferiti**, **Recenti**, **TEST** e **PROD**.
  - Digitando, la lista si filtra e l'host più pertinente diventa quello attivo.
  - ↑/↓ e PagSu/PagGiù saltano i separatori; il clic sceglie l'host; Invio passa al nome
    file; **Ctrl+D** aggiunge o toglie dai preferiti, gli stessi del menu e del popup.
  - Il filtro d'ambiente parte da quello salvato dal popup (`search_env`). Se l'host
    richiesto con Ctrl+F non vi rientra, si allarga a "Tutti".
  - Una ricerca riuscita aggiunge l'host ai Recenti, gli stessi di menu e popup.
  - Il focus va sul nome file se l'host arriva da Ctrl+F, altrimenti sul campo host.
  - Mentre un'operazione è in corso l'host non si può cambiare.
  - *Come*: la costruzione delle righe (sezioni, filtro, ordinamento per rilevanza), il
    disegno nella `Listbox` e la navigazione che salta i separatori sono stati estratti da
    `SearchPopup` in funzioni condivise di `search_dialog.py`: `build_host_rows`,
    `fill_host_listbox` e `next_host_row`. Popup e "Cerca file" si comportano in modo
    identico. La vecchia combo host scrivibile (`matching_hosts` / `_commit_host`) è
    rimossa.
  - Ritocchi: riga di aiuto del nome file accorciata (era tagliata) e colonne dei
    risultati ristrette (la colonna "Modificato" usciva dal bordo). Finestra larga 1000 px.
- **2026-09-30** — **Host in ordine alfabetico** in ogni sezione TEST/PROD: menu tray,
  popup "Cerca host", Impostazioni (preferiti) e "Cerca file". Prima seguivano l'ordine
  di `~/.ssh/config`, scomodo con quasi 30 host PROD.
  - Il jump host (`login_*`) resta in cima alla sezione: è il punto d'ingresso
    dell'ambiente. Gli altri sono ordinati senza distinguere maiuscole e minuscole.
  - Un host ripetuto nel config compare una volta sola: `travelit1pe05`, definito due
    volte in PROD, appariva doppio nel menu.
  - L'ordine è applicato in un solo punto, `SshConfigParser.sort_hosts()`, chiamato a fine
    `parse_ssh_config()`. Nessun altro uso del parser dipende dall'ordine (jump host,
    tunnel, monitor). Preferiti e Recenti mantengono il loro ordine.
- **2026-09-28** — **Console PROD riconoscibili a colpo d'occhio.** Ogni terminale ha
  il titolo `[TEST] host` / `[PROD] host`. Le console PROD usano lo schema colori
  **Ubuntu-ColorScheme** di Windows Terminal (sfondo melanzana `#300A24`) e si aprono
  con un banner `PRODUZIONE - host`.
  *Perché*: serve a non scambiare una sessione PROD per una TEST prima di lanciare un
  comando.
  - *Come*: il launcher antepone a `ssh` qualche istruzione PowerShell
    (`_console_preamble`) che imposta il titolo e manda le sequenze OSC 4 (palette a 16
    colori) e OSC 10/11/12 (colori *predefiniti* di testo, sfondo e cursore). Poi pulisce
    lo schermo. Si cambiano i colori predefiniti, non l'attributo corrente, così anche
    `SGR 0` e `clear` del server remoto restano nel tema. Funziona in Windows Terminal e
    in conhost. Il terminale si lancia sempre allo stesso modo: il PID della console
    resta noto, quindi iniezione e tracking non cambiano.
  - ESC e BEL non possono viaggiare sulla riga di comando: vengono scritti come `|` e
    `!` e ripristinati da PowerShell con `.Replace()`.
  - *Impostazioni → Generale → "Tema delle console PROD"*: "Nessuno", gli schemi
    integrati e quelli definiti in `settings.json` di Windows Terminal. Il valore è
    salvato nella preferenza `prod_console_theme`. Le console nascoste di Init non
    ricevono il preambolo.
  - *Scelte*: il primo tentativo (sfondo rosso pieno) è stato scartato perché troppo
    aggressivo. Tra i temi di prova (ambra, blu, bordeaux, ardesia) è stato preferito lo
    schema Ubuntu di Windows Terminal. Le TEST hanno solo il titolo, per massimo
    contrasto con PROD.
  - *Limite noto*: una shell remota il cui `PS1` imposta il titolo lo sovrascrive. I
    colori invece restano.
- **2026-09-28** — **Finestra "Cerca file"** (voce di menu **"Cerca file..."**, oppure
  **Ctrl+F** sull'host selezionato nel popup "Cerca host"). Cerca file per nome, ed
  eventualmente per contenuto, in una cartella di un host. Il testo digitato si cerca
  come "contiene", altrimenti vale con caratteri jolly (`*.log`); c'è l'opzione
  sottocartelle. I risultati mostrano nome, cartella, dimensione e data, dal più recente.
  - *Host*: campo scrivibile con filtro mentre si digita, come nel popup host (feedback
    d'uso: la sola tendina era scomoda). Invio sceglie la corrispondenza migliore;
    freccia giù apre la lista filtrata. Aprire la tendina non conferma l'host.
  - *Apri* (doppio clic o Invio) funziona come in WinSCP: scarica il file in una
    cartella temporanea univoca (`%TEMP%/SSH-Connection-Manager/<host>/<id>/`), lo apre
    in Blocco note e **cancella la copia quando Blocco note si chiude**. È una copia in
    sola lettura: le modifiche non vengono mai ricaricate sul server, per sicurezza in
    PROD. Gli archivi e i documenti (`.gz`, `.zip`, `.pdf`...) si aprono col programma
    associato. Oltre 50 MB viene chiesta conferma.
  - Se Blocco note passa il file a una finestra già aperta (schede di Windows 11), il
    processo termina subito e la copia non si può cancellare in quel momento: la pulisce
    `purge_open_dir()` all'uscita dall'app e al successivo avvio.
  - *Scarica...* salva dove si vuole (default Download). *Copia percorso* (anche Ctrl+C).
    *Interrompi* chiude il comando remoto in corso.
  - Le cartelle cercate sono ricordate per host (preferenza `file_search_paths`, le
    ultime 10) e proposte nella combo.
  - *Come*: nuovo modulo `ssh/remote_files.py` basato su **paramiko** (nuova
    dipendenza). I terminali sono interattivi, mentre qui serve l'*output* di `find` più
    un trasferimento SFTP. OpenSSH per Windows non ha ControlMaster, e SSH_ASKPASS
    richiederebbe di passare la password a un processo esterno. Il percorso di rete è
    quello dei terminali: `SshLauncher.ensure_route()` (estratto da `_connect_sync`)
    apre il jump host se serve e attende il tunnel. `ssh -G` risolve HostName e Port
    (es. `localhost:2222`). Le credenziali vengono da `ConfigLoader`. `known_hosts` si
    legge in sola lettura: una chiave diversa è rifiutata, un host sconosciuto è
    accettato come fa il launcher.
  - I jump host (`login_*`) sono esclusi: il loro login chiede il token 2FA.
  - Testato su `stlit1tf01` (TEST): connessione in 1,7 s, `/var/log` elencato in
    1,6 s, download SFTP, copia temporanea rimossa alla chiusura di Blocco note.
  - Un'anteprima delle ultime righe è stata provata e poi tolta su richiesta: basta aprire
    il file.
  - Test: `tests/test_theme_file_search.py` (63 controlli), con lo script `find` eseguito
    davvero con `sh`. *Nota (2026-09-29)*: il GNU grep 3.0 di Git per Windows va in
    abort con `-i -F` insieme. Il controllo sul filtro per contenuto viene quindi saltato
    se il grep locale è difettoso. Sul server (grep 2.20) il filtro è verificato dal vivo.
- **2026-09-28** — Build: `paramiko` aggiunto a `requirements.txt`, `setup.py` e alle
  dipendenze degli script di build. Nuovi hidden import PyInstaller:
  `file_search_dialog`, `remote_files`, `console_themes`, `paramiko`.
- **2026-10-01** — Build release (`dist/SSH-Connection-Manager.exe` e `.zip`) con porte
  inoltrate per host nella GUI, "Apri con" / scelta dell'editor e Impostazioni non più
  sempre in primo piano. Verificato nel `PYZ` che `gui.text_editor`,
  `gui.settings_dialog`, `gui.file_search_dialog`, `ssh.ssh_config_editor` e
  `config.app_settings` siano inclusi. Lo zip contiene solo l'exe, come prima.
  - L'app era in esecuzione dalla tray. Invece di chiuderla (avrebbe perso il monitor
    delle sessioni aperte), l'exe in uso è stato **rinominato** in
    `SSH-Connection-Manager.exe.old`: Windows lo permette per un exe in esecuzione, che
    continua a girare, e PyInstaller scrive il nuovo exe al suo posto. Il `.old` va
    cancellato dopo il riavvio dell'app; non è versionato.
  - `-DEBUG.exe` non rigenerato. Prova di avvio non fatta: una seconda istanza
    avrebbe aperto una seconda icona tray e conteso la hotkey all'app in uso.
- **2026-09-30** — Build **release e debug** con navigazione cartelle, fix link simbolici,
  pannello host e ordinamento alfabetico (`dist/SSH-Connection-Manager.exe`, `.zip`,
  `-DEBUG.exe`). Moduli nuovi e `paramiko` verificati in entrambi i `PYZ`.
- **2026-09-30** — Build release con console PROD a tema e "Cerca file"
  (`dist/SSH-Connection-Manager.exe` e `.zip`). Verificato nel `PYZ` che i nuovi
  moduli e `paramiko` siano inclusi. Il primo tentativo era fallito perché l'exe in
  esecuzione nella tray era bloccato ("Accesso negato"): prima del build va chiusa
  l'app.
- **2026-09-30** — Build release (`dist/SSH-Connection-Manager.exe`) con UI in stile
  Windows 11, tema scuro, finestre nitide (DPI), editor di host / jump host / credenziali
  nelle Impostazioni e finestra del token di Init istantanea. Verificato nel `PYZ` che
  `gui.theme`, `gui.widgets`, `gui.token_dialog`, `ssh.ssh_config_editor` e `PIL.ImageTk`
  siano inclusi. Prova di avvio con `--autostart`: tray avviata senza errori di import.
  L'unico errore nel log, `RegisterHotKey` 1409, veniva dall'istanza avviata da
  sorgente (`py run.py`) che teneva già la scorciatoia. `.zip` e `-DEBUG.exe` non
  rigenerati.

- **2026-09-28** — **Dialog Impostazioni** (voce di menu **"Impostazioni..."**, ex
  "Settings"). Prima la voce apriva solo `~/.ssh/config` in Notepad; ora apre un
  dialog tkinter a schede:
  - *Generale*: scorciatoia di ricerca (modificatori Ctrl/Shift/Alt/Win + tasto),
    intervallo keepalive, timeout di attesa del tunnel, avvio automatico con Windows;
  - *Notifiche*: un interruttore per ciascun tipo di notifica;
  - *Preferiti*: selezione degli host preferiti, pulsante "Svuota recenti";
  - *Info*: versione, percorsi di config/preferenze/log, pulsanti "Apri config SSH"
    e "Apri log".
  *Pre-warm*: è un `Toplevel` dello **stesso** interprete Tk del popup di ricerca,
  pilotato con `SearchPopup.run_on_ui()`. Si costruisce nascosto all'avvio e si apre
  all'istante. Un secondo `Tk()` su un altro thread sarebbe stato un secondo
  interprete Tcl, che non è thread-safe.
  Il salvataggio è validato: una scorciatoia senza modificatori o già usata da un
  altro programma (`RegisterHotKey` errore 1409) mostra l'errore, il dialog resta
  aperto e la scorciatoia precedente torna attiva (`HotkeyManager.rebind`).
  Keepalive e timeout valgono dalla prossima connessione, senza riavvio.
  Se il dialog non si può creare, la voce ricade sul vecchio comportamento (apre
  `~/.ssh/config`).
  - Nuovo `config/app_settings.py` (`AppSettings`): unico punto di accesso a
    `~/.ssh_connection_prefs.json`, con lock, read-modify-write e scrittura atomica.
    **Fix collegato**: il vecchio `save_prefs_env` riscriveva il file con la sola
    chiave `search_env`, e avrebbe cancellato tutte le altre preferenze.
  - Nuovo `config/autostart.py`: chiave `HKCU\...\CurrentVersion\Run`, senza
    privilegi admin. Conta come "attivo" anche il collegamento nella cartella
    *Esecuzione automatica* creato da `build_release.py`. L'attivazione non aggiunge
    la voce di registro se il collegamento c'è già, la disattivazione li rimuove
    entrambi: l'app non parte mai due volte.
  - `main.py --autostart` (passato dalla voce di registro): all'avvio con Windows
    niente message box "starting...".
- **2026-09-28** — **Preferiti e Recenti**.
  - *Menu tray*: in cima c'è l'intestazione "Preferiti" con gli host preferiti,
    cliccabili direttamente e con la bitmap di stato colorata. Sotto, il sottomenu
    "Recenti" con gli ultimi 5 host connessi. Gli host non più presenti in
    `~/.ssh/config` vengono ignorati.
  - *Popup di ricerca*: senza filtro la lista parte con le sezioni "★ Preferiti" e
    "Recenti" (preferiti esclusi); il primo preferito è preselezionato, quindi
    hotkey + Invio apre subito l'host preferito. Mentre si filtra, i preferiti
    vengono ordinati per primi in ogni ambiente e marcati con ★. `Ctrl+D` aggiunge
    o toglie dai preferiti l'host selezionato.
  - I recenti sono registrati in `TrayIconManager.connect_to_host`, quindi valgono
    per menu, preferiti e popup; gli Init non li alimentano.
  - Il refresh loop della tray include ora l'mtime del file preferenze nello
    stato, così il menu si aggiorna subito dopo una modifica.
- **2026-09-28** — **Notifiche di problemi sulle sessioni** (nuovo
  `ssh/session_monitor.py`, thread con tick di 3 s, e `notifications.py`, un sink
  centrale filtrato per tipo dalle impostazioni):
  - *Connessione chiusa inaspettatamente*. Il monitor tiene un handle Win32 su ogni
    `ssh.exe`, per leggerne l'exit code dopo la chiusura (la console
    `-NoExit` sopravvive a ssh):
    - console visibili: notifica solo con codice **255** (errore di ssh: rete, VPN,
      ServerAlive timeout); logout normale e finestra chiusa dall'utente restano
      silenziosi;
    - console nascoste di Init: qualsiasi uscita viene notificata, con l'invito a
      rilanciare Init; la console orfana viene uccisa;
    - uscite causate da noi (`kill_console`) vengono ignorate
      (`expect_exit`/`exit_was_expected`), come i fallimenti durante un Init in
      corso, che segnala già l'Init (`InitOrchestrator.busy_hosts`).
  - *Tunnel perso*. Per ogni sessione viva, le porte LocalForward risolte da
    `ssh -G <host>` (gestisce i blocchi `Host *it1tf*` come ssh) devono risultare
    in LISTEN da un `ssh.exe` nella tabella TCP (`psutil.net_connections`), quindi
    **nessun traffico** verso DB o sshd remoti. La notifica parte se una porta
    smette di essere in ascolto, o se una sessione nuova non l'ha aperta entro
    30 s (tipicamente la porta è già occupata). Una sola notifica finché la porta
    non torna attiva.
  - *Keepalive non avviato*. `SshLauncher._run_keepalive` verifica 5 s dopo l'invio
    che `watch` sia partito (niente "command not found", niente prompt tornato
    subito) e notifica se il prompt shell non compare mai. Non notifica se la
    sessione è già morta: in quel caso lo segnala il monitor.
  - Anche l'esito di Init passa ora dal sink (tipo `init`), quindi è disattivabile.
  - Test: nuova suite `tests/test_settings_monitor.py`: preferenze,
    parsing/rebind della hotkey, menu con preferiti/recenti, popup e dialog
    Impostazioni reali, monitor (exit 255/0/kill nostro/console nascosta), tunnel
    (salute, perdita, ri-armo, grace), keepalive.
  - Build: aggiunti gli hidden import `session_monitor`, `settings_dialog`,
    `app_settings`, `autostart`, `notifications`, `tkinter.ttk` in
    `build_release.py`/`build_debug.py`.
  *Nota sui test*: la prima versione simulava ssh copiando `cmd.exe`/`PING.EXE`
  come `%TEMP%\sshcm-test-*\ssh.exe`. Sophos l'ha correttamente bloccata come
  *masquerading* (Evade_13a, T1036.003), uccidendo il processo di test. Ora
  `connection_tracker.SSH_PROCESS_NAMES` è configurabile: i test eseguono i binari
  di sistema **dal loro percorso originale** e li riconoscono per nome. Mai copiare
  o rinominare un eseguibile di sistema.
  *Problemi noti*: una sessione visibile con ssh chiuso resta "attiva" nel menu
  finché la finestra è aperta, perché la semantica di `is_active` non è cambiata.
  Non è stata fatta una prova end-to-end sul server reale (VPN/token): il flusso è
  coperto dai test con processi simulati.

### Corretto
- **2026-09-28** — **Init ripetibile dopo un login fallito** (token sbagliato o VPN
  non attiva). Prima un Init fallito era irrecuperabile: bisognava chiudere e
  rilanciare l'applicazione.
  *Causa*: la console è `powershell -NoExit`. Quando ssh termina (VPN giù →
  *Connection timed out*; token rifiutato → *Access denied* / *Invalid username or
  password*), PowerShell resta vivo, nascosto e non chiudibile. Il tracker lo
  considerava quindi `login_*` **attivo**, e ogni Init successivo "riusava" una
  sessione morta invece di rifare il login. Anche le console nascoste dei target
  falliti restavano orfane.
  *Fix*:
  - `ConsoleInjector.FAILURE_MARKERS` / `failure_in()`: l'iniezione si interrompe
    subito quando ssh stampa un errore di connessione o autenticazione. Prima
    aspettava inutilmente il timeout di 60 s.
  - `InitOrchestrator._await_login()`: dopo l'invio del token attende la *prova* che
    il login sia riuscito (porta del tunnel aperta, o prompt shell), fino a 45 s.
    Aver scritto il token non basta: un token errato viene rifiutato dopo.
  - Ogni login fallito viene **ucciso e deregistrato** (`SshLauncher.discard`,
    `kill_console` che termina anche `ssh.exe`, `tracker.unregister`). Lo stesso
    vale per qualsiasi console nascosta la cui iniezione fallisce. La notifica
    indica il motivo e invita a riprovare da *Init TEST/PROD*.
  - Il riuso del login usa `tracker.session_alive()`, che richiede un `ssh.exe`
    vivo sotto la console, invece di `is_active()`. Prima di un nuovo login,
    `_discard_stale()` elimina le console nascoste rimaste; le finestre
    **visibili** vengono solo deregistrate, così il loro output d'errore resta
    leggibile.
  - Un Init *parziale* si può rilanciare: i target con ssh ancora vivo vengono
    tenuti, quelli morti vengono uccisi e riaperti.
  - `shutdown()` ora uccide anche i processi `ssh.exe` figli, non solo PowerShell.
  - Test `[3b]` in `tests/test_features.py`: marker di errore, rilevamento del
    figlio ssh (con un finto `ssh.exe`), `kill_console`, retry di `_run` dopo un
    login fallito.
  *Nota*: la semantica di `is_active()` non cambia (menu e altri flussi invariati).
  Una sessione visibile con ssh chiuso resta quindi "attiva" nel menu finché la
  finestra è aperta.

### Modificato
- **2026-09-21** — **Ricerca host riscritta in tkinter, apertura istantanea**.
  Il dialog PowerShell/WinForms introdotto il 2026-09-17 aveva due difetti
  bloccanti: (1) *lentezza* — ogni apertura lanciava `powershell.exe` e faceva
  `Add-Type -AssemblyName System.Windows.Forms`, ~1.5-3 s prima che la finestra
  comparisse, inaccettabile per un popup pensato per "digita e salta all'host";
  (2) *non funzionava* — la `ListBox` `OwnerDrawFixed` andava in errore perché
  PowerShell spacchetta i valori delle hashtable in modo diverso da quanto
  assunto nell'handler `DrawItem`, quindi la lista risultati restava
  inutilizzabile.
  *Decisione*: abbandonare il processo esterno e passare a **tkinter**
  (già nella stdlib e già negli hidden import PyInstaller, quindi zero nuove
  dipendenze e nessun peso aggiuntivo sull'exe) con un'istanza **pre-caricata**.
  - `gui/search_dialog.py` riscritto: `SearchDialog` (usa e getta, subprocess)
    sostituito da `SearchPopup`, un singolo `Tk()` nascosto creato **una volta
    sola** all'avvio su un thread dedicato con il suo `mainloop`. Aprire il
    popup è `deiconify()` + `SetForegroundWindow()`; chiuderlo è `withdraw()`.
    Misurato: `show()` ritorna in ~0 ms e la finestra compare entro il poll da
    50 ms, contro i ~2 s di prima. Il pre-warm (~1 s) è pagato una volta
    all'avvio dell'applicazione, non dall'utente.
  - Thread-safety: Tcl non è thread-safe, quindi solo il thread del popup tocca
    Tk; tray e thread hotkey comunicano via `queue.Queue` drenata da un
    `after(50)`. `show()` è così chiamabile da qualsiasi thread senza bloccare.
  - Foreground: helper `_force_foreground` con trucco `AttachThreadInput` +
    `SetForegroundWindow`, necessario perché un processo non in foreground non
    può alzare una finestra (sul percorso hotkey Windows concede già il diritto
    a chi riceve `WM_HOTKEY`, sul percorso menu tray no).
  - Funzionalità mantenute: filtro sottostringa live, separatori TEST/PROD non
    selezionabili e saltati da ↑/↓, `Invio` connette, `Esc` chiude, ComboBox
    ambiente con persistenza in `~/.ssh_connection_prefs.json` solo se l'utente
    la cambia davvero (flag `_env_touched`, sostituisce l'echo di
    `$script:saveEnv`). Aggiunti: ordinamento risultati per rilevanza
    (esatto > prefisso > confine di parola > sottostringa), PagSu/PagGiù,
    doppio click per connettere, riga di stato con il conteggio host.
  - `gui/tray_icon_manager.py`: nuovo `_ensure_search_popup()` chiamato in
    `init_tray` (pre-warm prima del blocco su `icon.run()`); `_open_search`
    ora posta solo la richiesta e ritorna, niente più thread per apertura.
    Alla conferma, `_on_search_selected` lancia `connect_to_host` su un thread
    separato: è bloccante (spawn ssh + iniezione console) e non deve girare sul
    thread Tk, altrimenti il popup resterebbe congelato a video. `stop()` e
    `quit_application()` chiudono anche il popup.
  - `SSH-Connection-Manager*.spec`: aggiunto hidden import `tkinter.ttk`
    (usato per la ComboBox; `tkinter` c'era già).
  - *Nota / problema noto*: il popup resta a video se si clicca altrove — la
    chiusura su perdita di fuoco è stata rimossa perché in Tk il `FocusOut`
    arriva anche per i widget figli (combo aperta inclusa) e chiudeva il popup
    a sproposito. Si chiude con `Esc`, `Annulla` o la X.
  - *Smoke test*: `py -m ssh_connection.gui.search_dialog` apre il popup con
    una lista host fittizia, senza tray né SSH.

### Aggiunto
- **2026-09-17** — **Ricerca host da tastiera**: nuovo hotkey globale
  **Ctrl+Shift+Space** che apre un dialog "Cerca host" (Windows Forms in
  processo PowerShell STA separato, stesso pattern del dialog token 2FA).
  L'utente digita per filtrare (sottostringa case-insensitive), scorre con
  le frecce ↑/↓ (saltando i separatori TEST/PROD), `Invio` connette,
  `Esc` annulla. A destra una ComboBox **Tutti/TEST/PROD** restringe la
  ricerca; l'ultima scelta è persistita in `~/.ssh_connection_prefs.json`
  e diventa il default al prossimo avvio via hotkey.
  *Perché*: con molti host, navigare i sottomenu tray diventa lento; la
  ricerca keystroke-driven apre il terminale in due secondi senza toggere
  il mouse.
  - Nuovo modulo `gui/hotkey_manager.py`: thread dedicato con message loop
    Win32 (`GetMessage`) e `RegisterHotKey`/`UnregisterHotKey` via ctypes;
    riceve `WM_HOTKEY` e invoca il callback. Thread separato perché pystray
    possiede il message loop della tray sul thread principale e non espone
    hook. `MOD_NOREPEAT` evita la ripetizione del tasto tenuto premuto.
  - Nuovo modulo `gui/search_dialog.py`: dialog Windows Forms eseguito
    come processo PowerShell STA separato (message loop proprio, niente
    interferenza con la tray, foreground forzato via `SetForegroundWindow`).
    Lista host passata come JSON su stdin (PIPE, non ereditata: evita il
    bug dello STD_INPUT_HANDLE stale visto nel dialog token); l'host scelto
    è stampato su stdout. I separatori TEST/PROD sono voci non selezionabili
    disegnate con `OwnerDrawFixed`. La ComboBox ambiente aggiorna il filtro
    live e aggiorna `$script:saveEnv` (persistito solo se l'utente cambia
    esplicitamente, non se forzato dal sottomenu di partenza).
  - `gui/tray_icon_manager.py`: ogni sottomenu TEST/PROD ha ora una voce
    **"Cerca..."** in cima (bitmap `None`, niente pallino) che apre il dialog
    pre-filtrato a quell'ambiente; `_open_search` gira in thread background
    (il dialog è bloccante). `HotkeyManager` avviato in `init_tray`,
    fermato in `quit_application`/`stop`.
  - **Note/decisioni**: il payload host transita su stdin come JSON per
    non dover escapizzare nomi di host nello script PS; l'output è due
    righe (host + env finale) per gestire la persistenza. `save_prefs_env`
    scrive solo se `new_env != initial`, così aprire "Cerca..." dal
    sottomenu TEST (forzato) senza toccare la combo non sovrascrive il
    default "Tutti" usato dall'hotkey.
  - Hidden import `hotkey_manager` e `search_dialog` aggiunti a spec
    PyInstaller, `build_release.py` e `build_debug.py` (l'import di
    `search_dialog` è lazy dentro il worker, non visibile all'analisi
    statica di PyInstaller).
- **2026-09-18** — **Voce top-level "Cerca host..." nel menu tray**: prima
  delle voci Init/Settings/Exit, separata da separatori, per rendere la
  ricerca immediatamente visibile senza aprire il sottomenu TEST/PROD.
  Richiama `_open_search_top` (stesso del hotkey globale, usa la preferenza
  salvata, nessun ambiente forzato).
  *Perché*: la voce "Cerca..." dentro ogni sottomenu non era evidente;
  l'utente non la notava finché non espandeva il sottomenu.

### Corretto
- **2026-09-18** — **Testo sovrapposto nel ListBox del dialog di ricerca**:
  le voci del ListBox owner-drawn apparivano "compenetrate" (text overlap)
  specialmente su display ad alto DPI. *Causa*: il `DrawItem` usava
  `Graphics.DrawString` con coordinate Y calcolate a mano (`Y + 2`/`Y + 3`),
  che su DPI scaling non rispetta l'altezza della cella. *Fix*: riscritto con
  `TextRenderer.DrawText` + flag `VerticalCenter` (API corretta per
  owner-drawn ListBox: centra il testo nel rettangolo `e.Bounds`).
  Aggiornato anche `ItemHeight = 22` esplicito per coerenza. Il background
  è ora fillato con `FillRectangle` prima del testo (cancella residui).
- **2026-07-17** — Dialog del token 2FA che non compariva su ogni Init **successivo al
  primo** (es. Init TEST completato, poi Init PROD: nessun popup, flusso interpretato
  come "annullato"). Dal log: `Token dialog failed: [WinError 6] Handle non valido` /
  `[WinError 50] Richiesta non supportata`, istantaneo allo spawn di powershell.
  *Causa*: le iniezioni console (`FreeConsole`/`AttachConsole` in `console_injector`)
  lasciano lo `STD_INPUT_HANDLE` ereditato del processo tray puntare a una console
  ormai liberata; `subprocess.run(capture_output=True)` ridireziona stdout/stderr ma
  eredita stdin, quindi Python fa `GetStdHandle`+`DuplicateHandle` sull'handle stale
  e fallisce. Il primo Init funziona perché nessuna iniezione è ancora avvenuta.
  *Fix*: `stdin=subprocess.DEVNULL` nello spawn del dialog (`init_orchestrator._ask_token`),
  così lo std handle ereditato non viene mai toccato.

### Aggiunto
- **2026-07-14** — Nuova voce di menu **Init**: con un solo click chiede un TOKEN 2FA
  in una dialog e apre l'intero set di tunnel — i due jump host `login_test` e
  `login_prod` (password + token iniettati) e i quattro host settlement/DB
  `stlit1tf01`, `stlit1te01`, `stlit1pf01`, `stlit1pe01` — tutti con il keepalive
  `watch -n 240 date`. *Perché*: evitare di aprire e autenticare manualmente sei
  connessioni ogni volta solo per tenere su i tunnel DB.
  - Tutte e sei le console vengono aperte **nascoste** (`STARTUPINFO` con
    `SW_HIDE` + `ShowWindow` difensivo per Windows Terminal): restano console reali
    (l'iniezione via `AttachConsole` continua a funzionare) ma senza finestra né
    voce in taskbar/Alt-Tab, perché servono solo a mantenere sessioni e tunnel.
  - I quattro host `stli*` **non** vengono registrati nel tracker → invisibili anche
    nel menu; i due login sì (il menu li mostra attivi e i click normali riusano i
    loro tunnel). All'uscita dell'app le console nascoste di Init vengono terminate
    (l'utente non ha una finestra da chiudere).
  - Nuovo modulo `ssh/init_orchestrator.py`; `console_injector` generalizzato a una
    sequenza di segreti (`inject_secrets`, con `inject_password` come caso a un solo
    segreto) per rispondere a prompt password→token distinguendoli per avanzamento
    del cursore; `ssh_launcher._launch` esteso con `hidden`/`secrets`/`register`/
    `keepalive` e nuovo `launch_for_init`. Aggiornati hidden import build/spec
    (`init_orchestrator`).
  - **Note/decisioni**: gli host di Init sono elencati come costanti in
    `init_orchestrator.py` (`INIT_LOGINS`, `INIT_TARGETS`); il token è richiesto solo
    dai due login (gli `stli*` chiedono solo la password, già iniettata). Init è
    single-flight: un secondo click mentre è in corso (o con console ancora vive)
    mostra "Init già attivo".
- **2026-07-15** — Dialog del token 2FA: il popup non compariva e bloccava la tray.
  Due cause distinte, entrambe risolte:
  1. **Deadlock** in `InitOrchestrator.start()`: teneva `cls._lock` (un `threading.Lock`)
     e chiamava `_live_procs()` che tentava di riacquisirlo → il thread principale della
     tray (i callback pystray girano lì) si bloccava per sempre, congelando il menu e
     non aprendo mai il dialog. Risolto usando un `threading.RLock` rientrante.
  2. **Dialog invisibile**: un dialog tkinter creato in un thread secondario dello stesso
     processo della tray destabilizza il message loop Win32. Sostituito con un dialog
     **Windows Forms eseguito come processo PowerShell separato** (STA), che ha un proprio
     message loop, non tocca la tray e si forza in primo piano via `SetForegroundWindow` /
     `BringWindowToTop` (un processo lanciato dal click sulla tray non possiede il
     foreground, quindi altrimenti si apriva dietro le altre finestre). Grafica curata:
     header blu coerente con l'icona, font Segoe UI, campo mascherato, pulsanti OK/Annulla.
  - Aggiunto logging su tutto il percorso Init (click → start → dialog → lancio host).
- **2026-07-15** — **Init suddiviso per ambiente**: la singola voce "Init" è stata
  sostituita da due voci — **Init TEST** e **Init PROD** — ognuna con il proprio token.
  *Perché*: verificato end-to-end che un singolo token SecurID autentica **un solo**
  login. Con lo stesso token: in sequenza il secondo login dà *"Invalid username or
  password"*, in contemporanea (iniezione dei due token a ~5ms) dà *"Session not started
  or timedout"* — in entrambi i casi passa un solo ambiente (è una corsa su quale vince).
  Quindi TEST e PROD richiedono ciascuno un token fresco.
  - `InitOrchestrator` ora è parametrico per ambiente (`INIT_ENVS = {TEST:…, PROD:…}`),
    `start(env, notify)` con single-flight **per ambiente** (`_running` è un set), il
    dialog mostra titolo/host dell'ambiente. Ogni bottone apre il suo jump host
    (`login_*`, password+token) e i suoi 2 host `stli*` nascosti, con keepalive.
  - Rimossi i metodi `submit_password_await_token`/`type_secret` dall'injector (servivano
    al tentativo "token simultaneo", ora abbandonato): il flusso a login singolo usa
    di nuovo `inject_secrets([password, token])` con il gating posizionale del cursore.
- **2026-07-15** — Corretta una **race** nell'iniezione del token in `console_injector`:
  dopo l'Invio sulla password il cursore scende su una riga vuota mentre il server non ha
  ancora stampato il prompt del token, ma la vecchia riga `Password:` (che finisce con `:`)
  restava l'ultima non vuota → il token veniva iniettato **nel vuoto** e il login restava
  bloccato al prompt token (visto in `login_test`: prompt token vuoto, nessun errore).
  Ora `_prompt_ready` per i prompt successivi al primo richiede una riga di prompt
  **nuova e diversa** dalla precedente (non solo il cursore avanzato). Verificato con test
  che simula il ritardo del server prima del prompt token. Con questo fix Init TEST e
  Init PROD aprono correttamente tutti e 4 i tunnel `stli*` (2222/2224 + 3222/3223),
  nascosti.

### Documentazione
- **2026-07-14** — Creati `docs/ARCHITECTURE.md` (architettura e funzionamento interno),
  questo `CHANGELOG.md` e `CLAUDE.md` con la regola di aggiornamento della cronologia
  a ogni modifica.

## [1.0.0] — Cronologia precedente (ricostruita da git)

### Aggiunto
- Password mirata al terminale (iniezione Win32 nel buffer della console del PID
  target, indipendente dal focus), stato connessioni colorato nel menu tray
  (TEST=cerchi, PROD=quadrati), avvio automatico del jump host, keepalive della
  sessione (`watch -n 240 date`) e hot-reload di `~/.ssh/config`. (`bf4985b`)
- Voce Settings nel menu tray e gestione riavvio. (`d8d1825`)
- Esempio di configurazione in `example_config/`. (`7584201`)

### Corretto
- Build release: flag `--clean` e hidden import `win32_menu_bitmaps` nello spec
  PyInstaller — senza, le icone colorate del menu mancavano nell'exe. (`4cabd09`)

### Note
- Chiave di cifratura derivata da `%COMPUTERNAME%` per compatibilità con la
  precedente implementazione Java: le stringhe cifrate non sono portabili tra macchine.
- Preferire l'OpenSSH di Windows a quello di Git: risolve `~/.ssh/config` via
  `%USERPROFILE%`, mentre l'ssh di Git usa `HOME` (che in questo ambiente punta altrove).
