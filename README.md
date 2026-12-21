# bridge — compagnon PC Windows (iteMX2 ↔ Clavicore)

`bridge/` est le **compagnon PC** (Windows, résident sur le PC toujours
allumé) qui fait le lien entre le clavier split **iteMX2** (`zmk-config-itemMXdeux/`,
firmware ZMK) et le clavecin automatique **Clavicore** (`clavicore/`), via le
protocole **USB Raw HID v1** défini par l'ADR-0033 (`VID 0xCAFE`, `PID 0x4012`,
usage page `0xFF60`, usage `0x0061`, rapports 64 octets, positions `1..84`).

Le cœur du paquet (CLI, protocole, parsing de `keymap.c`, tests) est validé
également sous **Linux** (2026-12-21), ainsi que le **lanceur graphique**
(`launcher/` — UVI + pont + console PuTTY en un clic, console bridge intégrée,
voir [`docs/lanceur.md`](docs/lanceur.md)). La capture clavier du mode musique
fonctionne sous **Windows** (`WH_KEYBOARD_LL`, `HOST_KBD` inclus) et sous
**Linux** (backend `evdev`, grab seulement en mode musique, extra
`pip install -e '.[linux]'`, accès `/dev/input` via groupe `input`) ; sous
Linux, le pont Raw HID ouvre en repli le nœud **`/dev/hidraw*`** (VID/PID +
usage `0xFF60/0x0061` du descripteur HID, accessible via la règle udev
`99-clavicore.rules`) quand le wheel `hidapi` backend libusb renvoie
`usage_page=0`/`usage=0` et échoue en `EACCES` sur `/dev/bus/usb` ; si
`evdev` ou la permission manque, `run` reste actif sans capture avec un
message explicite.

👉 **Guide d'usage complet (en 1 geste, commandes CLI, dépannage) :
[`docs/usage.md`](docs/usage.md).**
👉 **Lanceur graphique Linux (installation de l'icône, fenêtre, options,
journaux, session PuTTY) : [`docs/lanceur.md`](docs/lanceur.md).**

## Séparation des sources de vérité (règle fondatrice)

1. **Géométrie fixe** (`config/geometry.yaml`) : table maintenue à la main,
   `position iteMX2 0..45 ↔ position Clavicore 1..84` + scan codes Windows des
   45 codes HID de la `music_layer`. **Aucune note musicale** ici. Une seule
   touche spéciale : pos 11 (`ç`) = bascule mode musique. **Aucune sous-couche**
   : les 45 autres touches (`role: play`) jouent directement leur position.
2. **Musical unique** (`clavicore/firmware/clavier/src/keymap.c`) : lu à chaud
   par le pont (jamais dupliqué à la main) pour traduire positions ↔ keycodes ;
   **zéro note dans ZMK** et **zéro BÉPO en C** dans le Clavicore. La position
   actuelle de chaque keycode n'est jamais figée dans `bridge/` (invariant 6).
3. **Positions hors iteMX2 et keycodes du Clavicore** : accessibles par CLI
   (`send`, console interactive de `run`, `keycodes`) via les positions
   `1..84` du protocole Raw HID v1 — aucun fichier de sous-couche.

En mode musique (bascule par maintien de `ç` — pos 11 — 350 ms, impulsion
`F24`/`F23`), le pont capture le clavier Windows (`WH_KEYBOARD_LL`, scan codes
matériels indépendants du layout BÉPO, filtrage auto-répétition et
événements injectés, soupape `Ctrl`/`Alt`/`Win`), traduit chaque touche de jeu
directement via la géométrie (45 touches `play`, sans sous-couche), et injecte
des événements virtuels (`0x01 VIRT_KEY_EVENTS`, `0x02 VIRT_RELEASE_ALL`
systématique à la sortie du mode musique, à la déconnexion et à `Ctrl+C`)
vers le Clavicore. Reconnexion USB automatique toutes les 1,0 s avec
`GET_STATUS`. Une **console interactive** (active dans un terminal, désactivable
via `--no-console`) permet en parallèle d'envoyer keycodes/positions en
one-shot : `send <cibles>`, `keycodes`, `host_kbd on|off`, `hold`/`release`,
`pos <N>`, `music on|off`, `release-all` (voir `docs/usage.md` § 4).

## Arborescence

```
bridge/
├── README.md                  # ce fichier
├── docs/
│   ├── usage.md              # guide utilisateur (1 geste, CLI, dépannage)
│   └── lanceur.md            # lanceur graphique Linux (icône, fenêtre, options, journaux)
├── launcher/
│   └── clavicore_launcher.py # point d'entrée exécutable du lanceur graphique
├── scripts/
│   └── install_desktop.py    # installe/désinstalle les entrées .desktop « Clavicore » (sans sudo)
├── assets/
│   └── clavicore.svg         # icône du lanceur
├── pyproject.toml             # paquet `clavicore-bridge` (Python >= 3.11, hidapi, PyYAML ; extra `linux` : evdev>=1.6)
├── config/
│   └── geometry.yaml         # table fixe 0..45 ↔ 1..84 + sentinelles F24/F23 (pos 11)
├── src/clavicore_bridge/
│   ├── __main__.py            # `python -m clavicore_bridge`
│   ├── cli.py                 # run / send / keycodes / inspect-keymap / monitor / status / bench
│   ├── geometry.py            # chargement/validation de geometry.yaml
│   ├── hid_transport.py       # transport Raw HID (hidapi + repli Linux /dev/hidraw*, reconnexion auto)
│   ├── protocol.py            # encodage/décodage trames 64 o (ADR-0033)
│   ├── key_mapper.py          # traduction directe 0..45 -> 1..84 + refcounts (hold/release CLI)
│   ├── keycode_commands.py    # résolution des cibles CLI/console depuis keymap.c + envoi one-shot
│   ├── keymap_parser.py       # lecture de clavicore/.../keymap.c + keycode.h
│   ├── runtime.py             # boucle temps réel hook -> KeyMapper -> HID + console interactive
│   ├── launcher.py            # logique du lanceur graphique (config XDG, port série sysfs, session PuTTY, UVI/Wine, bridge PTY)
│   ├── launcher_gui.py        # fenêtre Tkinter « Clavicore » (3 entités, options, console bridge, arrêt groupé)
│   ├── linux_keyboard_hook.py # evdev Linux : écoute passive, grab F24/F23 en mode musique, Ç pass-through
│   └── win_keyboard_hook.py   # WH_KEYBOARD_LL + filtre (soupape Ctrl/Alt/Win, garde tap ç 0x2B)
└── tests/                     # 150 tests (protocole, cohérence, mapper, runtime, CLI, lanceur, hooks clavier)
```

## Démarrage rapide (Windows, PowerShell)

```powershell
cd bridge
python -m pip install hidapi pyyaml
$env:PYTHONPATH = "src"
python -m clavicore_bridge run                 # pont temps réel + console interactive (Clavicore branché ou non)
python -m clavicore_bridge run --dry-run       # test sans Clavicore : affiche les envois
python -m clavicore_bridge run --verbose       # journal détaillé préfixé [verbose] (clavier, mode, envois, rapports IN)
python -m clavicore_bridge run --no-console    # désactive la console interactive
python -m clavicore_bridge inspect-keymap      # table iteMX2 -> Clavicore croisée avec keymap.c + positions hors iteMX2
python -m clavicore_bridge keycodes            # keycodes assignés dans keymap.c
python -m clavicore_bridge send t_glob_up --dry-run   # envoi one-shot sans Clavicore
```

### Sous Linux (validé 2026-12-21)

```bash
cd bridge
python -m pytest -q                            # 150 passed
python -m mypy src                             # 0 erreur (14 fichiers)
PYTHONPATH=src python -m clavicore_bridge --help   # OK
python3 launcher/clavicore_launcher.py         # lanceur graphique (python3-tk requis)
python3 scripts/install_desktop.py             # icône bureau + menu, sans sudo (voir docs/lanceur.md)
```

La capture temps réel du mode musique utilise **evdev** sous Linux (extra
`linux` : `python -m pip install -e '.[linux]'`, permission `/dev/input` via
le groupe `input` : `sudo usermod -aG input $USER` + reconnexion, ou règle
udev) ; sans `evdev` ou sans permission, `run` reste actif et affiche un
message clair sans capture. Le pont Raw HID ouvre de son côté le nœud
`/dev/hidraw*` (règle udev `99-clavicore.rules`), indépendamment du groupe
`input`. `HOST_KBD` reste Windows uniquement.

Voir [`docs/usage.md`](docs/usage.md) pour le démarrage pas à pas (flash de
l'iteMX2 via GitHub Actions, unique geste `ç` 350 ms), les 7 commandes CLI
(`run`, `send`, `keycodes`, `inspect-keymap`, `monitor`, `status`, `bench`),
l'ajustement de `geometry.yaml` et le dépannage ; voir
[`docs/lanceur.md`](docs/lanceur.md) pour le lanceur graphique Linux.

## Commandes de test validées (depuis `bridge/`)

```powershell
python -m pytest -v                 # 150 passed
python -m ruff check src tests       # erreurs préexistantes inchangées ; ruff OK sur les nouveaux fichiers
python -m mypy src                  # Success: no issues found in 14 source files
python -m compileall -q src tests   # OK
$env:PYTHONPATH = "src"
python -m clavicore_bridge inspect-keymap
python -m clavicore_bridge keycodes --all
python -m clavicore_bridge send t_glob_up --dry-run
python -m clavicore_bridge send cle_d re --dry-run
# avec le Clavicore branché :
python -m clavicore_bridge status
python -m clavicore_bridge bench --non-interactive
```
