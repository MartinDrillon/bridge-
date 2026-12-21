# Guide d'usage — `bridge/` (compagnon PC Windows)

Ce guide explique comment utiliser le compagnon PC `bridge/` avec le clavier
split **iteMX2** et le **Clavicore**, sans entrer dans le code. Tout ce qui
est décrit ici correspond à ce qui est réellement implémenté et validé
(protocole USB Raw HID v1, ADR-0033).

> **Règle de lecture** : ce guide ne fige **aucune note musicale ni aucun
> keycode par position** (invariant 6). Seuls les **numéros de position
> physiques** sont documentés : positions iteMX2 `0..45` et positions
> Clavicore `1..84`. La signification musicale d'une position Clavicore — et
> la position actuelle de chaque keycode — viennent uniquement de
> `clavicore/firmware/clavier/src/keymap.c`, lu à chaud par `bridge/` à chaque
> commande.

---

## 1. Le principe en 1 geste

Un **seul geste** sur l'iteMX2 suffit ; il n'existe **aucune sous-couche côté
PC** : les 45 touches de jeu jouent directement leur position Clavicore.

### Maintenir `ç` (pos 11, coin haut-droit) 350 ms = mode musique on/off

- `ç` est la **position 11** de l'iteMX2 (coin haut-droit, rangée du haut),
  seule touche au rôle `toggle_music_layer` dans `config/geometry.yaml`.
- **Maintenir `ç` au moins 350 ms** bascule l'iteMX2 de sa couche bureautique
  (`default_layer`) vers sa couche musicale (`music_layer`) et envoie une
  impulsion `F24` au PC ; `bridge/` détecte cette impulsion et **active la
  capture clavier** : les 45 touches de jeu (`0..10`, `12..45`) sont alors
  interceptées et transmises **directement** au Clavicore, chacune vers sa
  position de `config/geometry.yaml`.
- **Maintenir à nouveau `ç` 350 ms** renvoie l'iteMX2 en couche bureautique
  (impulsion `F23`) ; `bridge/` **coupe la capture** et envoie systématiquement
  `VIRT_RELEASE_ALL` au Clavicore (aucune touche ne reste « collée »).
- Un **appui bref** sur `ç` tape simplement `ç` en couche bureautique (et est
  ignoré en couche musicale) : la frappe normale n'est pas perdue.

**Les 45 touches de jeu jouent toutes directement, sans exception** — y
compris `pos 40` (→ Clavicore 66) et `pos 45` (→ Clavicore 71), qui sont des
touches de jeu ordinaires. Les autres positions Clavicore (`1..84` hors de ces
45) et les keycodes du Clavicore (transposition, modificateurs, etc.) se
commandent par CLI — section 4.

---

## 2. Démarrage pas à pas

### 2.1 Flasher l'iteMX2 (une seule fois, ou après un changement ZMK)

Le firmware se compile **via GitHub Actions** à chaque push sur le dépôt
`zmk-config-itemMXdeux/` (matrice `build.yaml` : `diteMX_left`,
`diteMX_right`, `settings_reset` pour `xiao_ble//zmk`). Télécharger les deux
fichiers `.uf2` (`diteMX_left.uf2`, `diteMX_right.uf2`) depuis l'onglet
*Actions* et les flasher sur chaque moitié (Seeed XIAO BLE en mode
bootloader, copier le `.uf2` sur le volume `XIAO-SENSE`).

> Modifier le keymap musical du Clavicore (`keymap.c`) ou la configuration PC
> `bridge/` (`config/geometry.yaml`) ne nécessite **jamais** de reflasher
> l'iteMX2.

### 2.2 Installer le compagnon PC (Windows, une seule fois)

Prérequis : **Python ≥ 3.11** (testé avec Python 3.13/3.14). Depuis la
racine du dépôt :

```powershell
cd bridge
python -m pip install hidapi pyyaml
```

(ou `python -m pip install -e .` pour disposer aussi de la commande
`clavicore-bridge` installée ; sinon on passe par `python -m` ci-dessous).

> **Sous Linux**, installer en plus le backend de capture clavier `evdev`
> (extra Linux, import toléré absent) :
> `python -m pip install -e '.[linux]'` (ou `python -m pip install evdev`).
> L'accès à `/dev/input/event*` demande le groupe `input` :
> `sudo usermod -aG input $USER` puis reconnexion (ou règle udev
> `TAG+="uaccess"`). Sans cette permission, `run` affiche un message clair et
> continue **sans capture**. Le pont Raw HID, lui, ouvre sous Linux le nœud
> **`/dev/hidraw*`** (accessible via la règle udev `99-clavicore.rules`),
> indépendamment du groupe `input`. Un **lanceur graphique** « Clavicore » démarre en
> un clic UVI Workstation (Wine), le pont `run` (console bridge dans la
> fenêtre) et la console PuTTY (port série auto-détecté VID
> `0xCAFE`/PID `0x4012`) : installation de l'icône
> (`python3 bridge/scripts/install_desktop.py`, sans sudo), fenêtre à 3
> lignes, options du bridge mémorisées et journaux — voir
> [`lanceur.md`](lanceur.md).

### 2.3 Lancer le pont (PowerShell, depuis `bridge/`)

```powershell
cd bridge
$env:PYTHONPATH = "src"
python -m clavicore_bridge run
```

Au démarrage, le pont ouvre le Clavicore en USB Raw HID
(`VID 0xCAFE`, `PID 0x4012`, usage page `0xFF60`, usage `0x0061`, rapports de
64 octets) et installe la capture clavier Windows. Si le Clavicore n'est pas
branché, le pont tourne quand même et **tente une reconnexion toutes les
1,0 s** (avec `GET_STATUS`) : branchez-le à chaud, aucune relance nécessaire.

Sous **Linux**, le wheel `hidapi` backend **libusb** ne renseigne ni
`usage_page` ni `usage` (`0`/`0`) et `open_path` échoue (`EACCES`) sur
`/dev/bus/usb` : `hid_transport.py` garde la correspondance exacte
(`VID 0xCAFE`, `PID 0x4012`, usage page `0xFF60`, usage `0x0061`) prioritaire,
puis bascule sur le nœud **`/dev/hidraw*`** identifié par VID/PID et l'usage
racine du descripteur HID (`0xFF60/0x0061`), sinon l'unique interface de ce
VID/PID ; ouverture hidraw directe, trames de **64 o sans Report ID** (sous
Windows, Report ID `0x00` en préfixe — inchangé).

Journal USB de `run` : `[USB] Clavicore connecté` à l'ouverture initiale, puis
`[USB] Clavicore reconnecté` / `[USB] Clavicore déconnecté, attente
reconnexion...` ; si le port est indisponible, `[USB] Clavicore Raw HID
indisponible: <raison>` n'est affiché qu'à la première occurrence ou quand la
raison change (sans spam), le détail restant en `[verbose]` avec `--verbose`.

Par défaut, `run` lit `config/geometry.yaml` dans `bridge/config/` et le
keymap musical dans `clavicore/firmware/clavier/src/keymap.c` : **aucune
option n'est nécessaire en usage normal**.

Options de `run` :

```powershell
python -m clavicore_bridge run --dry-run        # sans Clavicore : affiche ce qui serait envoyé
python -m clavicore_bridge run --start-active   # démarre directement en mode musique
python -m clavicore_bridge run --verbose        # journal détaillé préfixé [verbose]
python -m clavicore_bridge run --no-console     # désactive la console interactive
python -m clavicore_bridge run --config-dir .\config --keymap ..\clavicore\firmware\clavier\src\keymap.c   # chemins explicites (rarement utile)
```

**Console interactive** : dans un terminal interactif, `run` ouvre
automatiquement une console (message `[console] active (help pour la liste
des commandes)`) pour envoyer des keycodes/positions pendant que le pont
tourne (détails § 4.2). `--no-console` la désactive ; le lanceur graphique
place le bridge dans un PTY pour l'utiliser depuis sa fenêtre (panneau
« Console bridge »), tout en recopiant la sortie dans `bridge.log`.

**Capture clavier Linux** : `run` écoute les claviers `/dev/input/event*`
(backend `evdev`) et ne les grab qu'en mode musique (F24 → grab, F23 → sortie
et purge puis ungrab à la relâche de F23 ou timeout court). Sans permission
`/dev/input`, il affiche la commande `sudo usermod -aG input $USER` (puis
reconnexion) et continue sans capture. Sous Windows, `WH_KEYBOARD_LL` reste
inchangé et le tap court de `ç` (scan `0x2B`) est explicitement laissé passer
dans tous les états.

### 2.4 Jouer

1. Lancez `run` (fenêtre PowerShell ouverte, PC allumé).
2. Maintenez **`ç` (pos 11) 350 ms** → le pont affiche
   `[MODE] MUSIC ACTIVE (iteMX2 -> Clavicore)`.
3. Jouez sur les **45 touches de jeu** : chacune joue directement sa position
   Clavicore de `geometry.yaml`.
4. Maintenez à nouveau **`ç` 350 ms** pour sortir du mode musique : le pont
   envoie `VIRT_RELEASE_ALL` et rend la main au clavier BÉPO normal.
5. `Ctrl+C` dans la fenêtre arrête proprement le pont (hook retiré,
   `VIRT_RELEASE_ALL` envoyé, port HID fermé).

Pendant que `run` tourne, la console interactive permet d'envoyer des keycodes
et positions au Clavicore **sans repasser en mode musique** (§ 4.2) — utile
depuis un autre clavier.

---

## 3. Les 7 commandes CLI

Toutes se lancent depuis `bridge/` avec `$env:PYTHONPATH="src"` puis
`python -m clavicore_bridge <commande>` (exemples PowerShell) :

| Commande | Rôle | Exemples exacts |
|---|---|---|
| `run` | Boucle temps réel iteMX2 → Clavicore (capture clavier + envoi Raw HID) + console interactive | `python -m clavicore_bridge run` · `run --dry-run` · `run --start-active` · `run --verbose` · `run --no-console` · `run --config-dir <dossier> --keymap <fichier keymap.c>` |
| `send` | Envoi **one-shot** de keycodes / combos / positions au Clavicore (détails § 4.1) | `python -m clavicore_bridge send t_glob_up` · `send cle_d re` · `send 13` · `send --hold alt_b` · `send release-all` · `send host_kbd on` · `send t_glob_up --repeat 3 --dry-run` (options : `--repeat N`, `--hold`, `--release`, `--hold-ms MS`, `--keymap`, `--dry-run`) |
| `keycodes` | Keycodes assignés dans `keymap.c` (positions directes + combos + `host_kbd`) | `python -m clavicore_bridge keycodes` · `keycodes --all` (ajoute les keycodes de `keycode.h` non assignés) · `keycodes --keymap <fichier>` |
| `inspect-keymap` | Table `iteMX2 0..45 → Clavicore 1..84` croisée avec `keymap.c`, puis positions Clavicore hors iteMX2 accessibles par `send pos:N` | `python -m clavicore_bridge inspect-keymap` · `inspect-keymap --keymap <fichier> --config-dir <dossier>` |
| `monitor` | Écoute en direct des trames entrantes (`PHYS_KEY_EVENTS`, `STATUS`, `PROTOCOL_ERROR`) avec traduction en positions | `python -m clavicore_bridge monitor` · `monitor --keymap <fichier> --config-dir <dossier>` (Ctrl+C pour quitter) |
| `status` | Résumé `GET_STATUS` du Clavicore — **lecture seule** (n'envoie que `GET_STATUS`, ne laisse pas de notes actives) : flags, `host_kbd`, `maintenance`, `local_solenoids`, `usb_midi_out`, `keymap=84`, compteurs `virt`/`phys` | `python -m clavicore_bridge status` |
| `bench` | 5 vérifications du banc de test ADR-0033 contre le Clavicore branché (connexion/`GET_STATUS` avec `keymap=84`, appui/relâche virtuel, `VIRT_RELEASE_ALL`, réception `PHYS_KEY_EVENTS`, `HOST_KBD` + refus VIRT + mauvaise version) | `python -m clavicore_bridge bench` · `bench --pos 40 --non-interactive` · `bench --timeout 3 --keymap <fichier> --config-dir <dossier>` (`--pos` : position Clavicore `1..84` testée, défaut 40) |

Codes de sortie : `0` = OK, `2` = erreur de config/keymap/commande/transport/banc
(message sur stderr), `3` = erreur de protocole, `130` = `Ctrl+C`.

---

## 4. Keycodes et positions hors des 45 touches : `send`, la console de `run`, `keycodes`

### 4.1 Commande one-shot `send`

Syntaxe :

```
python -m clavicore_bridge send [options] <cible...>
```

`bridge/` lit automatiquement `keymap.c` pour trouver la **position actuelle**
de chaque keycode (invariant 6 : aucune position de keycode n'est figée dans
la doc ni dans le code du pont).

**Cibles possibles** (résolues à chaque appel depuis `keymap.c`) :

- **Keycode simple** (touche directe ou combo de `keymap.c`) :
  `send t_glob_up` · `send t_glob_down` · `send t_oct_l_up` · `send t_oct_r_down` · `send untranspose` · `send maint`
- **Répétition** : `send t_glob_up --repeat 3`
- **Modificateur + note en une commande** : `send cle_d re` (ou `send cle_d n_re4`),
  `send cle_b do`, `send alt_b mi` (ou `send alt_b n_mi3`) — le pont maintient
  le modificateur, tape la note, puis **relâche toujours** le modificateur
  (même en cas d'erreur). `re` seul désigne la première position `n_re*`
  trouvée dans `keymap.c` ; `n_re4` force l'octave.
- **Position physique directe `1..84`** (utile pour toute position hors des
  45 touches de l'iteMX2) : `send 13` ou `send pos:13`
- **Maintien / relâchement** : `send --hold alt_b` (la position **reste
  maintenue après la fermeture de la commande** : le port est fermé avec
  `release_on_close=False`), `send --release alt_b`, `send release-all`
  (`VIRT_RELEASE_ALL`)
- **Mode clavier PC (`HOST_KBD`)** : `send host_kbd on`, `send host_kbd off`,
  `send host_kbd` (bascule : `GET_STATUS` puis `SET_HOST_KBD` inverse si
  `host_kbd` n'est pas assigné dans `keymap.c` ; sinon appui sur sa
  position/combo)

**Options** : `--repeat N` (≥ 1) · `--hold` / `--release` (exclusifs) ·
`--hold-ms MS` (durée d'appui d'un tap, défaut 30, max 60000) ·
`--keymap <fichier>` · `--dry-run` (test **sans Clavicore** : affiche
`[dry-run] press pos NN ...` sans ouvrir le port HID).

Exemples vérifiés :

```powershell
python -m clavicore_bridge send t_glob_up
python -m clavicore_bridge send t_glob_up --repeat 3
python -m clavicore_bridge send t_oct_l_up
python -m clavicore_bridge send t_oct_r_down
python -m clavicore_bridge send untranspose
python -m clavicore_bridge send maint
python -m clavicore_bridge send cle_d re
python -m clavicore_bridge send cle_d n_re4
python -m clavicore_bridge send cle_b do
python -m clavicore_bridge send alt_b mi
python -m clavicore_bridge send alt_b n_mi3
python -m clavicore_bridge send 13
python -m clavicore_bridge send pos:13
python -m clavicore_bridge send --hold alt_b
python -m clavicore_bridge send --release alt_b
python -m clavicore_bridge send release-all
python -m clavicore_bridge send host_kbd on
python -m clavicore_bridge send host_kbd        # bascule
python -m clavicore_bridge send t_glob_up --dry-run
python -m clavicore_bridge send cle_d re --dry-run --hold-ms 50
```

### 4.2 Console interactive intégrée à `run`

Active automatiquement quand `run` tourne dans un **terminal interactif**
(désactivable via `--no-console`). Pendant que `run` tourne — après être sorti
en BÉPO via `ç` 350 ms, ou depuis un autre clavier — taper directement :

```
t_glob_up          t_glob_up x3        t_oct_l_up
cle_d re           alt_b mi            untranspose
pos 13             hold alt_b          release alt_b
release-all        host_kbd on         host_kbd off
status             list  |  keycodes [all]
music on           music off           help
```

(`x3` = répétition ; `pos 13` = position physique `1..84` ; `music on|off`
force le mode sans geste physique, `music off` purge et envoie
`VIRT_RELEASE_ALL` ; `help` affiche la liste complète des commandes.)

### 4.3 Découvrir les keycodes disponibles : `keycodes`

```powershell
python -m clavicore_bridge keycodes        # assignés dans keymap.c (directs + combos) + host_kbd
python -m clavicore_bridge keycodes --all  # + keycodes de keycode.h non assignés dans keymap.c
```

**Limite d'ADR-0033 v1** : le protocole Raw HID v1 transporte des **positions
`1..84`**. Tout keycode assigné dans `keymap.c` (touche directe ou combo) —
ainsi que `host_kbd` via `SET_HOST_KBD` — est donc **immédiatement utilisable
en CLI**. Un keycode défini dans `keycode.h` mais absent de `keymap.c` (ex.
`onoff_solenoid`, `temp_b`, `midi_send_*`) renvoie un **message d'erreur
explicite** tant qu'il n'est pas placé dans `keymap.c` (ou qu'une future
extension du protocole Raw HID ne l'ajoute pas).

---

## 5. Vérifier et ajuster la correspondance des positions (sans toucher au code ni reflasher)

Un seul fichier est ajustable à la main côté PC :

- **`config/geometry.yaml`** — table géométrique **fixe** : 46 entrées
  `itemx_pos 0..45 ↔ clavicore_pos 1..84`, les scan codes Windows des 45
  codes HID de `music_layer`, et les sentinelles de bascule (pos 11 :
  entrée `F24` / scan `0x76`, sortie `F23` / scan `0x6E`). **Il n'y a plus
  aucun autre fichier de couche dans `config/`.**

Le keymap musical (`clavicore/firmware/clavier/src/keymap.c`) est **lu à
chaud** par le pont à chaque commande : il n'est jamais dupliqué dans
`bridge/`.

### Procédure de vérification

1. Sans Clavicore, lancez : `python -m clavicore_bridge run --dry-run`
2. Maintenez `ç` (pos 11) 350 ms pour entrer en mode musique, puis appuyez sur
   chaque touche de l'iteMX2 : le pont affiche `[dry-run] press pos NN ...
   (iteMX2 MM <label>)` — la position Clavicore émise pour chaque touche.
3. Comparez avec `python -m clavicore_bridge inspect-keymap`, qui liste la
   couche unique `iteMX2 0..45 → Clavicore 1..84` croisée avec `keymap.c`,
   puis les positions Clavicore hors iteMX2 (accessibles par `send pos:N`).
4. Pour vérifier le côté Clavicore (touches physiques du clavecin), lancez
   `python -m clavicore_bridge monitor` et appuyez sur les touches du
   Clavicore : chaque événement `PHYS_KEY_EVENTS` s'affiche avec sa position
   `1..84` et la touche iteMX2 correspondante.

### Procédure d'ajustement

1. Éditez **à la main** `config/geometry.yaml` (champ `clavicore_pos`) avec un
   éditeur de texte : **aucun code à modifier, aucun reflash de l'iteMX2**.
2. Relancez la commande (`run`, `inspect-keymap` ou `monitor` relisent les
   fichiers au démarrage).
3. Revalidez toujours avec `python -m pytest -v` : le test de cohérence
   automatique vérifie la table contre `diteMX.keymap` (unicité des 45 codes
   HID, bornes `0..45` / `1..84`) et contre `keymap.c`. La table doit rester :
   46 entrées `0..45` complètes et sans doublon, `clavicore_pos` uniques dans
   `1..84`, pos 11 réservée à la bascule (aucun code HID), **45 touches
   `play`** (toutes les autres), scan codes cohérents.

---

## 6. Schéma des 46 positions iteMX2 `0..45`

Numérotation physique de l'iteMX2 (3 rangées de 6 par main + 5 pouces par
main). La colonne **Clavicore** donne la position `1..84` jouée directement en
mode musique. Aucune note n'est indiquée ici : la signification musicale d'une
position Clavicore est définie uniquement dans
`clavicore/firmware/clavier/src/keymap.c` (`inspect-keymap` affiche le symbole
courant lu dans `keymap.c`).

```
            main gauche 0..5                 main droite 6..11
rangée 0 :   0   1   2   3   4   5           6   7   8   9  10 [11]
rangée 1 :  12  13  14  15  16  17          18  19  20  21  22  23
rangée 2 :  24  25  26  27  28  29          30  31  32  33  34  35
pouces   :  36  37  38  39  40              41  42  43  44  45

[11] ç = bascule mode musique (maintien 350 ms, F24/F23) — seule touche spéciale
```

| itemx | label BÉPO | Clavicore |
|---|---|---|
| 0 | TAB | 25 |
| 1 | à | 26 |
| 2 | b | 27 |
| 3 | é | 28 |
| 4 | . | 29 |
| 5 | ? | 30 |
| 6 | k | 31 |
| 7 | v | 32 |
| 8 | l | 33 |
| 9 | m | 34 |
| 10 | x | 35 |
| **11** | **ç** | **— bascule mode musique** |
| 12 | , | 37 |
| 13 | o | 38 |
| 14 | u | 39 |
| 15 | a | 40 |
| 16 | i | 41 |
| 17 | j | 42 |
| 18 | g | 43 |
| 19 | t | 44 |
| 20 | s | 45 |
| 21 | n | 46 |
| 22 | r | 47 |
| 23 | f | 48 |
| 24 | w | 49 |
| 25 | q | 50 |
| 26 | y | 51 |
| 27 | è | 52 |
| 28 | p | 53 |
| 29 | ê | 54 |
| 30 | ' | 55 |
| 31 | d | 56 |
| 32 | h | 57 |
| 33 | c | 58 |
| 34 | z | 59 |
| 35 | w | 60 |
| 36 | LAlt | 62 |
| 37 | LCtrl | 63 |
| 38 | e | 64 |
| 39 | Lower | 65 |
| 40 | LShift | 66 |
| 41 | BspcG | 67 |
| 42 | BspcD | 68 |
| 43 | Espace | 69 |
| 44 | RShift | 70 |
| 45 | RAlt | 71 |

Plages : `0..10 → 25..35`, `12..23 → 37..48`, `24..35 → 49..60`,
`36..40 → 62..66`, `41..45 → 67..71` (la table complète des 46 positions
couvre `25..36, 37..48, 49..60, 62..71`, avec `[11]` seule touche
`toggle_music_layer`). En particulier **`pos 40 → 66`** et **`pos 45 → 71`**
sont des touches de jeu ordinaires. Les 45 touches de jeu couvrent les
positions `25..35, 37..48, 49..60, 62..71` ; toutes les autres positions
`1..84` se jouent par CLI (`send pos:N`, § 4.1).

---

## 7. Dépannage rapide

| Symptôme | Cause probable | Solution |
|---|---|---|
| `Clavicore Raw HID introuvable (VID=0xcafe, PID=0x4012, ...)` au lancement de `send`/`bench`/`status`/`monitor`, ou `[USB] Clavicore Raw HID indisponible: <raison>` pendant `run` | Clavicore éteint, câble débranché, mauvais port USB, ou sous Linux nœud `/dev/hidraw*` illisible | Vérifier l'alimentation et le câble du Clavicore, rebrancher (`run` démarre même débranché et tente une reconnexion toutes les 1,0 s) ; sous Linux, le transport bascule sur `/dev/hidraw*` (VID/PID + usage `0xFF60/0x0061` du descripteur, sinon unique interface VID/PID) — vérifier l'accès à ce nœud via la règle udev `99-clavicore.rules` ; détail de la raison avec `run --verbose` |
| Touche qui « reste enfoncée » au Clavicore | Sortie de mode interrompue | Sortir du mode musique avec `ç` 350 ms (envoi systématique de `VIRT_RELEASE_ALL`), ou `send release-all` / `release-all` en console, ou `Ctrl+C` proprement, ou débrancher/rebrancher l'USB |
| Erreur `... keycode connu du Clavicore (keycode.h) mais non assigné ... dans keymap.c` | Keycode défini dans `keycode.h` mais pas placé dans `keymap.c` (limite ADR-0033 v1 : positions `1..84` uniquement) | Placer le keycode dans `keymap.c` (scope `@clavicore`), ou attendre une extension du protocole Raw HID |
| Désynchronisation des positions (touche inattendue) | Mauvaise correspondance `0..45 ↔ 1..84` | Suivre la procédure de la section 5 (`run --dry-run` + `inspect-keymap` + `monitor`), corriger `geometry.yaml`, puis `python -m pytest -v` |
| `Alt+Tab`, `Win+L`, `Ctrl+...` ne passent pas en mode musique | — (comportement normal) | C'est la **soupape de sécurité** : tant que `Ctrl`, `Alt` ou `Win` est maintenu (testée via `GetAsyncKeyState`), le pont laisse passer toutes les touches. Ne maintenez pas de modificateur système en jouant |
| Le pont « mange » des frappes hors mode musique | Ne devrait pas arriver | Hors mode musique, aucune touche n'est consommée. Vérifiez que vous n'êtes pas resté en mode musique (`status` / message `[MODE]`) ; `Ctrl+C` puis relancer `run` |
| La console de `run` ne répond pas | `run` lancé sans terminal interactif, ou `--no-console` | Relancer `run` dans un terminal (PowerShell) interactif, sans `--no-console` ; sous le lanceur Linux, utiliser le panneau « Console bridge » |
| `capture clavier Linux indisponible : /dev/input illisible (permission refusée)` | L'utilisateur n'a pas accès aux périphériques d'entrée | `sudo usermod -aG input $USER` puis reconnexion (ou règle udev `TAG+="uaccess"`) ; le bridge reste actif sans capture. Le Raw HID, lui, passe par `/dev/hidraw*` (règle udev `99-clavicore.rules`), pas par `/dev/input` |
| Cohabitation avec PuTTY ou un autre terminal | — | Le hook filtre les événements injectés (`LLKHF_INJECTED`) et l'auto-répétition : aucune boucle de réinjection. Hors mode musique tout passe normalement ; en mode musique, les 45 touches de jeu sont destinées au Clavicore |
| `bench` bloqué à l'étape 4 | Attente d'une touche physique du Clavicore | Appuyez/relâchez une touche du Clavicore, ou relancez avec `--non-interactive` (étape 4 sautée) |

---

## 8. Validation locale (procédure validée, depuis `bridge/`)

```powershell
cd bridge
python -m pytest -v                  # 150 passed (test de cohérence : 8 passed)
python -m ruff check src tests       # erreurs préexistantes inchangées ; ruff OK sur les nouveaux fichiers
python -m mypy src                   # Success: no issues found in 14 source files
python -m compileall -q src tests    # OK
$env:PYTHONPATH = "src"
python -m clavicore_bridge inspect-keymap           # OK
python -m clavicore_bridge keycodes --all           # OK
python -m clavicore_bridge send t_glob_up --dry-run # OK
python -m clavicore_bridge send cle_d re --dry-run  # OK
```

Sous **Linux** (validé 2026-12-21), depuis `bridge/` :

```bash
python -m pytest -q                            # 150 passed (test de cohérence : 8 passed)
python -m mypy src                             # 0 erreur (14 fichiers)
PYTHONPATH=src python -m clavicore_bridge --help   # OK
python3 launcher/clavicore_launcher.py         # lanceur graphique (voir lanceur.md)
python3 scripts/install_desktop.py             # entrées .desktop, sans sudo (voir lanceur.md)
```

Sous Linux, la capture du mode musique passe par **evdev** (écoute passive,
grab seulement en mode musique, `evdev` installé via `pip install -e
'.[linux]'`, permission `input` requise) ; sans `evdev` ou sans permission,
`run` reste actif et affiche un message clair sans capture. Sous Windows,
`WH_KEYBOARD_LL` reste la capture de référence (`HOST_KBD` inclus) ; le tap
court de `ç` (scan `0x2B` / HID `BACKSLASH`) est explicitement laissé passer
dans tous les états.

Avec le Clavicore branché, compléter par :

```powershell
python -m clavicore_bridge status
python -m clavicore_bridge bench --non-interactive
python -m clavicore_bridge monitor
```
