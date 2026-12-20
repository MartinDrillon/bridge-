# bridge — compagnon PC Windows (iteMX2 ↔ Clavicore)

`bridge/` est le **compagnon PC** (Windows, résident sur le PC toujours
allumé) qui fait le lien entre le clavier split **iteMX2** (`zmk-config-itemMXdeux/`,
firmware ZMK) et le clavecin automatique **Clavicore** (`clavicore/`), via le
protocole **USB Raw HID v1** défini par l'ADR-0033 (`VID 0xCAFE`, `PID 0x4012`,
usage page `0xFF60`, usage `0x0061`, rapports 64 octets, positions `1..84`).

Le cœur du paquet (CLI, protocole, parsing de `keymap.c`, tests) est validé
également sous **Linux** (2026-12-20) ; seule la capture clavier temps réel
(`WH_KEYBOARD_LL` : `run` en mode musique, `HOST_KBD`) reste **Windows
uniquement** et échoue proprement (`RuntimeError`) hors Windows.

👉 **Guide d'usage complet (en 1 geste, commandes CLI, dépannage) :
[`docs/usage.md`](docs/usage.md).**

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
│   └── usage.md              # guide utilisateur (1 geste, CLI, dépannage)
├── pyproject.toml             # paquet `clavicore-bridge` (Python >= 3.11, hidapi, PyYAML)
├── config/
│   └── geometry.yaml         # table fixe 0..45 ↔ 1..84 + sentinelles F24/F23 (pos 11)
├── src/clavicore_bridge/
│   ├── __main__.py            # `python -m clavicore_bridge`
│   ├── cli.py                 # run / send / keycodes / inspect-keymap / monitor / status / bench
│   ├── geometry.py            # chargement/validation de geometry.yaml
│   ├── hid_transport.py       # transport Raw HID (hidapi, reconnexion auto)
│   ├── protocol.py            # encodage/décodage trames 64 o (ADR-0033)
│   ├── key_mapper.py          # traduction directe 0..45 -> 1..84 + refcounts (hold/release CLI)
│   ├── keycode_commands.py    # résolution des cibles CLI/console depuis keymap.c + envoi one-shot
│   ├── keymap_parser.py       # lecture de clavicore/.../keymap.c + keycode.h
│   ├── runtime.py             # boucle temps réel hook -> KeyMapper -> HID + console interactive
│   └── win_keyboard_hook.py   # WH_KEYBOARD_LL + filtre (soupape Ctrl/Alt/Win) — Windows uniquement, RuntimeError ailleurs
└── tests/                     # 91 tests (protocole, cohérence, mapper, runtime, CLI)
```

## Démarrage rapide (Windows, PowerShell)

```powershell
cd bridge
python -m pip install hidapi pyyaml
$env:PYTHONPATH = "src"
python -m clavicore_bridge run                 # pont temps réel + console interactive (Clavicore branché ou non)
python -m clavicore_bridge run --dry-run       # test sans Clavicore : affiche les envois
python -m clavicore_bridge inspect-keymap      # table iteMX2 -> Clavicore croisée avec keymap.c + positions hors iteMX2
python -m clavicore_bridge keycodes            # keycodes assignés dans keymap.c
python -m clavicore_bridge send t_glob_up --dry-run   # envoi one-shot sans Clavicore
```

### Sous Linux (validé 2026-12-20)

```bash
cd bridge
python -m pytest -q                            # 91 passed
python -m mypy src                             # 0 erreur
PYTHONPATH=src python -m clavicore_bridge --help   # OK
```

La capture temps réel (`run` en mode musique, `HOST_KBD`) exige Windows :
`WinKeyboardHook` lève un `RuntimeError` explicite hors Windows.

Voir [`docs/usage.md`](docs/usage.md) pour le démarrage pas à pas (flash de
l'iteMX2 via GitHub Actions, unique geste `ç` 350 ms), les 7 commandes CLI
(`run`, `send`, `keycodes`, `inspect-keymap`, `monitor`, `status`, `bench`),
l'ajustement de `geometry.yaml` et le dépannage.

## Commandes de test validées (depuis `bridge/`)

```powershell
python -m pytest -v                 # 91 passed
python -m ruff check src tests       # 152 erreurs préexistantes (code 1), non corrigées au 2026-12-20
python -m mypy src                  # Success: no issues found in 11 source files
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
