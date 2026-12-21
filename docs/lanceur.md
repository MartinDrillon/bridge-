# Lanceur graphique « Clavicore » (Linux)

Le lanceur graphique pilote en **un clic** les trois entités du poste de jeu :
**UVI Workstation** (via Wine), le **pont `clavicore_bridge run`** et la
**console série PuTTY** vers le Clavicore. Il est implémenté et validé
(2026-12-21, niveau N1) ; aucun comportement décrit ici n'est spéculatif.

- Point d'entrée : `bridge/launcher/clavicore_launcher.py` (ajoute
  `bridge/src` au `sys.path`, requiert **Python ≥ 3.11 + `python3-tk`**).
- Logique système : `bridge/src/clavicore_bridge/launcher.py` (bibliothèque
  standard uniquement, testable sans Tkinter).
- Fenêtre Tkinter : `bridge/src/clavicore_bridge/launcher_gui.py` (titre
  « Clavicore »).
- Installation de l'icône : `bridge/scripts/install_desktop.py` + icône
  `bridge/assets/clavicore.svg`.

> Règle de lecture identique à [`usage.md`](usage.md) : aucune note musicale
> ni position de keycode n'est figée ici (invariant 6).

---

## 1. Installation de l'icône (sans sudo, réversible)

Depuis la racine du dépôt :

```bash
python3 bridge/scripts/install_desktop.py                  # installe
python3 bridge/scripts/install_desktop.py --uninstall      # retire les entrées .desktop
python3 bridge/scripts/install_desktop.py --uninstall --purge  # + config, session PuTTY, journaux
```

- **Sans sudo** : écrit uniquement dans le dossier personnel de
  l'utilisateur.
- Entrées `clavicore.desktop` créées dans :
  - `$XDG_DATA_HOME/applications` (défaut `~/.local/share/applications/`) —
    entrée de menu ;
  - le dossier Bureau : `XDG_DESKTOP_DIR` lu dans
    `~/.config/user-dirs.dirs`, sinon `~/Bureau` s'il existe, sinon
    `~/Desktop`.
- Contenu de l'entrée : `Exec="<python>" "<bridge>/launcher/clavicore_launcher.py"`,
  `Path=<bridge>/`, `Icon=<bridge>/assets/clavicore.svg`, `Terminal=false`,
  `Categories=AudioVideo;Audio;`, `StartupNotify=true`.
- Marquage « fiable » et base de données best-effort : `gio set <fichier>
  metadata::trusted true` et `update-desktop-database` (ignorés si absents).
- **Choix de l'interpréteur** pour le `.desktop` : `$CLAVICORE_PYTHON`, puis
  `<dépôt>/.venv/bin/python`, `<bridge>/.venv/bin/python`, l'interpréteur
  courant, `/usr/bin/python3` — le premier capable de `import tkinter, yaml,
  hid` (à défaut le premier capable de `import tkinter` ; si aucun, l'installation
  est refusée avec une erreur explicite, code 2). Le paquet système
  `python3-tk` est requis.
- `--uninstall --purge` efface en plus `~/.putty/sessions/Clavicore`,
  `~/.config/clavicore/launcher.json` et tout le dossier
  `~/.local/state/clavicore/` (journaux).

**Lancement manuel** (sans icône) :

```bash
python3 bridge/launcher/clavicore_launcher.py
```

---

## 2. La fenêtre « Clavicore »

Fenêtre Tkinter (taille minimale 620×240) avec **3 lignes**, chacune avec
pastille colorée, état en français, ligne de détail et bouton
**Démarrer / Arrêter** :

| Ligne | État « en attente » si… |
|---|---|
| UVI Workstation | `wine`, `wineserver` ou `pkill` introuvable |
| Bridge | module `bridge/src/clavicore_bridge` introuvable |
| Console Clavicore (PuTTY) | PuTTY introuvable, ou **Clavicore non branché** |

- **Démarrage automatique** : à l'ouverture, les entités absentes sont
  démarrées dans l'ordre **UVI → bridge → console PuTTY**.
- **Rafraîchissement toutes les 1 s** (états relus en direct).
- **Panneau « Options ▸ »** repliable : cases **Verbose (`--verbose`)**,
  **Sans console interactive (`--no-console`)**, **Dry-run sans Clavicore
  (`--dry-run`)** — appliquées au bridge et **mémorisées** dans la
  configuration utilisateur `~/.config/clavicore/launcher.json` (section 4).
  Quand une option change **alors que le bridge tourne**, le lanceur le
  **redémarre automatiquement** pour l'appliquer : lignes `[lanceur] options
  modifiées (...) — redémarrage du bridge` puis `[lanceur] bridge redémarré
  (options actives)` dans le panneau « Console bridge » (console/PTY
  reconnectés au nouveau processus ; si le bridge est inactif : `[lanceur]
  options enregistrées (...) — bridge inactif`).
  `--verbose` ajoute un journal détaillé préfixé `[verbose]` (événements
  clavier, transitions de mode, envois virtuels, rapports IN, commandes
  console, USB) sans bruit par défaut ; `--no-console` désactive la console
  interactive interne du bridge ; `--dry-run` reste inchangé.
- **Panneau « Console bridge ▸ »** repliable : affiche la **sortie vivante** du
  bridge (zone de texte défilante) et une **ligne de commande** qui transmet
  `help`, `status`, `list`, `music on|off`, `host_kbd`, `hold`, `release`,
  `pos`, `send`… à la console interactive du bridge. Le bridge est lancé dans
  un **pseudo-terminal (PTY)** côté lanceur pour que sa console soit active ;
  sa sortie continue d'être recopiée dans `bridge.log`. Si `--no-console` est
  coché, le lanceur signale que la console bridge est désactivée. Taper une
  option du lanceur (ligne commençant par `-`, ex. `--verbose`) dans cette
  console renvoie `[console] '--verbose' est une option du lanceur (panneau
  Options), pas une commande du bridge.`
- **Fermeture de la fenêtre** (croix ou bouton « Quitter") = **arrêt propre
  des trois entités** dans l'ordre console → bridge → UVI, **y compris
  celles déjà actives avant l'ouverture** (détection par `pgrep -f` et scan
  de `/proc`, pas seulement les processus lancés par la fenêtre). L'arrêt
  envoie `SIGTERM` puis `SIGKILL` après délai (3 s pour le bridge, 2 s pour
  PuTTY, 2 s + `SIGKILL` pour UVI).

---

## 3. Les trois entités

### 3.1 UVI Workstation (Wine)

- Si UVI est **déjà actif** (`pgrep -f "UVI Player.exe"`) : **rien n'est tué
  ni relancé**.
- Sinon, nettoyage puis lancement :
  1. `wineserver -k`
  2. `pkill -9 -f "UVI|iLok|wineserver"`
  3. pause de 1 s
  4. `WINEDEBUG=-all wine "C:\Program Files\UVI Player\UVI Player.exe"`
- Journal : `uvi.log` (section 4). La fenêtre UVI reste **utilisable
  normalement** pour charger/configurer le son.

### 3.2 Bridge (`clavicore_bridge run`)

- Lancé **depuis `bridge/`** (`cwd=<bridge>/`) avec `PYTHONPATH=<bridge>/src`
  (préfixé au `PYTHONPATH` existant) et `PYTHONUNBUFFERED=1`, commande :
  `<python> -m clavicore_bridge run [--verbose] [--no-console] [--dry-run]`
  selon les options cochées.
- **Choix du Python** : `$CLAVICORE_BRIDGE_PYTHON` si défini, sinon le premier
  candidat (`sys.executable`, `<dépôt>/.venv/bin/python`,
  `<bridge>/.venv/bin/python`, `python3`) capable de `import yaml, hid`.
- **Console bridge** : le processus est lancé sur un **PTY** (entrée/sortie)
  pour que `sys.stdin.isatty()` soit vrai et que la console interactive
  interne (`help`, `status`, `music on|off`, etc.) fonctionne depuis la fenêtre
  du lanceur (panneau « Console bridge ▸ »). La sortie du PTY est lue en continu
  et **recopiée dans `bridge.log`** (section 4), avec une ligne d'en-tête
  horodatée par lancement ; `--no-console` désactive uniquement la console
  interactive, pas le journal. L'état actif est aussi détecté pour un bridge
  préexistant (`pgrep -f "clavicore_bridge run"`).

### 3.3 Console Clavicore (PuTTY, port série auto-détecté)

- **Session PuTTY dédiée** `~/.putty/sessions/Clavicore`, créée/mise à jour à
  chaque lancement : `Protocol=serial`, `SerialSpeed=115200`,
  `SerialDataBits=8`, `SerialStopHalfbits=2` (8N1), `SerialParity=0`,
  `SerialFlowControl=0` (**sans flux de contrôle**), `LocalEcho=0` et
  `LocalEdit=0` (écho local et édition de ligne **forcés**, ADR-0015). PuTTY
  encode ces deux options avec `FORCE_ON=0`, `FORCE_OFF=1`, `AUTO=2` : la
  valeur `0` est donc bien « Force on » (l'ancienne valeur `2` « Auto » a été
  corrigée). Les autres clés existantes de la session sont préservées ; la
  session existante `~/.putty/sessions/Clavicore` est réécrite au lancement.
- **Auto-détection du port** : parcours des `ttyACM*` de `/sys/class/tty` dont
  le périphérique USB a **VID `0xCAFE` / PID `0x4012`** (via `idVendor` /
  `idProduct` ou `uevent` `PRODUCT=`), puis repli sur
  `/dev/serial/by-id/*clavicore*`.
- Commande lancée : `putty -load Clavicore -serial <port> -sercfg
  "115200,8,n,1,N"`.
- Journal : `putty.log` (section 4). Détection d'un PuTTY préexistant par
  lecture des `cmdline` de `/proc` (session `Clavicore`, `-serial`, ou port).

---

## 4. Chemins réels (XDG)

| Élément | Chemin |
|---|---|
| Configuration (options mémorisées) | `$XDG_CONFIG_HOME/clavicore/launcher.json` (défaut `~/.config/clavicore/launcher.json`) |
| Dossier d'état | `$XDG_STATE_HOME/clavicore/` (défaut `~/.local/state/clavicore/`) |
| Journal du bridge | `…/clavicore/bridge.log` |
| Journal d'UVI | `…/clavicore/uvi.log` |
| Journal de PuTTY | `…/clavicore/putty.log` |
| Session PuTTY | `~/.putty/sessions/Clavicore` |

---

## 5. Capture clavier : Linux (evdev) et Windows (WH_KEYBOARD_LL)

La **capture clavier temps réel** (mode musique iteMX2 → Clavicore) fonctionne
sur les deux plateformes ; `HOST_KBD` reste Windows uniquement.

### 5.1 Linux — backend evdev (grab seulement en mode musique)

- Le bridge écoute en **lecture seule** tous les claviers `/dev/input/event*`
  sans bloquer la frappe normale. Sur **F24** (appui unique, donc après le
  maintien 350 ms de `ç` géré par ZMK), il active le mode musique et effectue
  un **`EVIOCGRAB`** sur le périphérique émetteur pour supprimer les 45 codes
  HID musicaux. Sur **F23** (appui unique), il sort du mode musique, envoie la
  purge (`release_all` + `VIRT_RELEASE_ALL`), puis relâche le grab à la relâche
  de F23 (ou après un court timeout de sécurité). Le **tap court de `ç`**
  (`BACKSLASH`, HID `0x31`, Linux `KEY_BACKSLASH`) n'est jamais consommé ni
  mappé et n'active jamais le mode musique.
- Même sémantique que Windows : mapping exact des 45 codes HID de
  `music_layer` via `geometry.yaml`, anti-répétition / relâches inconnues
  ignorées, **soupape** Ctrl/Alt/Win (le grab est relâché et les touches
  repassent au système), hotplug/reconnexion Bluetooth par re-scan périodique
  des périphériques, déconnexion pendant le grab (fermeture du fd = libération
  automatique + purge), plusieurs claviers, arrêt propre (ungrab + fermeture).
- **Dépendance `evdev`** (extra Linux, import toléré absent comme `hidapi`) :

  ```bash
  cd bridge
  python -m pip install -e '.[linux]'   # ou : python -m pip install evdev
  ```

  Sans `evdev`, le bridge affiche un message explicite et **continue sans
  capture**.
- **Permission** : `/dev/input/event*` est réservé au groupe `input`. Si le
  message `capture clavier Linux indisponible : /dev/input illisible
  (permission refusée)` apparaît, ajouter l'utilisateur au groupe puis
  **reconnecter la session** (ou utiliser une règle udev `TAG+="uaccess"`) :

  ```bash
  sudo usermod -aG input $USER
  ```

  Le bridge continue de tourner sans capture tant que la permission manque ;
  aucun `/dev/uinput` n'est requis. Le pont USB Raw HID vers le Clavicore,
  lui, n'utilise pas `/dev/input` : sous Linux il ouvre le nœud
  **`/dev/hidraw*`** (accessible via la règle udev `99-clavicore.rules`) ;
  aucune permission supplémentaire n'est donc requise pour le Raw HID.

### 5.2 Windows — WH_KEYBOARD_LL

- `WinKeyboardHook` utilise `WH_KEYBOARD_LL` (`run` mode musique + `HOST_KBD`).
- Le **tap court de `ç`** (HID `0x31` / scan PS/2 `0x2B`) est explicitement
  laissé passer dans tous les états (hors mode et en mode musique) et aucune
  entrée de la touche de bascule (itemx 11) ne fuit dans le mapping musical ;
  F23/F24 sont reconnus par scan code ou VK, avec répétitions/relâches
  idempotentes.
- Hors Windows/Linux, `make_keyboard_hook` renvoie un hook inactif
  (`_NoopKeyboardHook`) et le bridge reste actif sans capture.

Le lanceur graphique, lui, fonctionne sous Linux : il démarre le bridge (PTY
pour la console) qui capture le clavier via `evdev` si la permission est
accordée.

---

## 6. Validation (2026-12-21, niveau N1)

Depuis `bridge/` :

```bash
python -m pytest -q        # 150 passed (lanceur, console PTY, filtre Linux evdev,
                            #   transport hidraw Linux, journal USB, options,
                            #   régression tap ç Windows, verbose, cohérence 8 passed)
python -m mypy src         # 0 erreur (14 fichiers)
python -m ruff check <nouveaux fichiers du lot>   # OK
                            # (fichiers historiques : erreurs de style préexistantes)
desktop-file-validate <clavicore.desktop généré>    # OK
PYTHONPATH=src python -m clavicore_bridge status     # OK — sonde réelle via /dev/hidraw0
```

**Tests manuels restants** (hors niveau N1, à faire par l'humain sur le poste
réel, Clavicore branché) : mode musique réel (maintien de `ç` 350 ms → les
touches de l'iteMX2 jouent, aucun caractère parasite), redémarrage
automatique du bridge au changement d'une option du panneau « Options ▸ », et
`status` (console du lanceur ou CLI) qui répond.

---

## 7. Dépannage USB rapide (Linux)

- Sous Linux, le wheel `hidapi` backend **libusb** renvoie `usage_page=0` /
  `usage=0` et `open_path` échoue (`EACCES`) sur `/dev/bus/usb` :
  `hid_transport.py` garde la correspondance exacte `(VID 0xCAFE, PID 0x4012,
  usage_page 0xFF60, usage 0x0061)` prioritaire, puis bascule sur le nœud
  **`/dev/hidraw*`** identifié par VID/PID + usage racine du descripteur HID
  (`0xFF60/0x0061`), sinon l'unique interface de ce VID/PID ; ouverture hidraw
  directe, trames de **64 o sans Report ID**. Windows inchangé. Le nœud
  `/dev/hidraw*` est accessible via la règle udev `99-clavicore.rules` ; sans
  accès, le journal affiche `[USB] Clavicore Raw HID indisponible: <raison>`.
- Journal USB de `run` : `[USB] Clavicore connecté` à l'ouverture initiale,
  puis `[USB] Clavicore reconnecté` / `[USB] Clavicore déconnecté, attente
  reconnexion...` ; `[USB] Clavicore Raw HID indisponible: <raison>` n'est
  affiché qu'à la première occurrence ou quand la raison change (sans spam),
  le détail restant réservé à `--verbose` (`[verbose] USB échec
  ouverture/reconnexion: <raison>`).
