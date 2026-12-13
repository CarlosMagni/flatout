# Pin finder : quelle broche fait quoi, sans multimètre

Un petit firmware de diagnostic pour la Control Unit hardware 8 (STM32G031C6T7, LQFP48), fait pour
être **le tout premier programme flashé** sur la carte. Il ne pilote rien : il écoute toutes les
broches et note ce qui change. Un script sur le Mac lit ces notes par le câble SWD pendant que la
carte tourne. Tu appuies sur une touche, tu bouges une manette : la broche qui réagit s'affiche.

> **Jamais essayé sur une carte.** Compilé et testé sur le PC seulement (`make pinfinder-test`).

## Ce qu'il fait

- Toutes les 2 ms, il lit le niveau de toutes les broches des ports A, B, C, D, F et mesure à l'ADC
  les broches de la liste analogique. Chaque changement (temps, broche, nouveau niveau) va dans un
  anneau de 128 entrées en RAM ; les dernières valeurs ADC et un compteur de battement aussi.
- Tout est rangé dans une structure à une adresse fixe, **0x20000000** (début de la RAM).
  `tools/pinfinder.py` la lit par SWD pendant que le processeur tourne et affiche par exemple :
  ```
  PB4 -> 0 (12.345 s)
  PB4 -> 1 (12.890 s)
  ADC PB12 = 2210 (~1.78 V)
  ```
- Au démarrage : la lampe de **PB13** s'allume 300 ms, puis celle de **PB9** (et d'abord un bip de 300 ms avec
  `-DPF_BEEP`, coupé par défaut pour ne pas biper à chaque flash).
  Ça prouve qu'il tourne, et ça dit quelle LED est sur quelle broche.

## Ce qu'il ne fait jamais

- **Sorties : PB0, PB9, PB13, plus PB14 tenue à l'état haut** (alimentation du panneau avant via T2, comme le
  8339 : sans elle, ni feux ni haut-parleur, testé le 13 décembre)., les trois broches suivies sur le cuivre jusqu'à la
  résistance de base d'un transistor (R16 3,3 kΩ haut-parleur, R5 et R4 3,3 kΩ lampes). Elles
  restent au niveau bas (transistor bloqué) en dehors du bip et du clignotement de départ.
- **Toutes les autres broches restent des entrées**, sans tirage : c'est l'état électrique de la
  carte pendant un reset. Pas de rail (PA8, PB1), pas de salve sur PF0, pas de TX série (sauf
  l'option `PF_UART`). PA13/PA14 (SWD) et PF2 (NRST) ne sont pas touchées.
- Horloge interne HSI16. Le quartz n'est jamais allumé (il est sur PC14/PC15, et PF0 est un signal).
- Aucune écriture en flash ni dans les option bytes. Pas de watchdog, pas de mise en veille.
- `make pinfinder-test` vérifie sur des registres simulés que la configuration des broches est
  exactement celle-là (sorties, SWD, NRST, broches analogiques, tirages).

## Avant de flasher : la protection RDP 1 (à lire)

- La puce est aujourd'hui en **RDP niveau 1** (`FLASH_OPTR = 0xFFFFFFBB`, lu par
  `~/Desktop/cu-hw8/read_cu.sh` le 5 décembre). Le firmware Carrera **8339** n'a pas pu être lu :
  **il n'en existe aucune copie.**
- Flasher quoi que ce soit oblige à repasser la puce en niveau 0, et ce passage **efface toute la
  flash : le 8339 de cette carte disparaît pour toujours**, sans retour possible.
- **Cette décision t'appartient.** Rien ici ne la prend pour toi, et ce dossier ne donne pas de
  commande pour enlever la protection. L'autre voie (`firmware_maison.md`) : une deuxième CU
  hardware 8 d'occasion pour les essais, et garder celle-ci intacte.
- Si tu lances la commande de flash ci-dessous sur la puce encore protégée, elle **échoue** :
  c'est la protection qui fait son travail. Arrête-toi là, n'essaie pas de « réparer ».

## Compiler

```bash
cd ~/Desktop/flatout/firmware/hw8
make pinfinder          # build/pinfinder.elf, .bin (~1,5 Ko, pour 0x08000000), .map
make pinfinder-test     # configuration des broches + anneau sur le PC, et auto-test du script
```

Options, toujours avec `make pinfinder PINFINDER_FLAGS='...'` (puis reflasher) :

| Option | Effet | Quand |
|---|---|---|
| `-DPF_PANEL_PULLUPS` | tirage interne (~40 kΩ vers 3,3 V) sur PA12 PA15 PD2 PD3 PB3 PB4 PB5 PB6, les 8 lignes vers les touches | si une touche ne réagit pas (étape 2) |
| `-DPF_SENSOR_PULLUPS` | tirage interne sur PD0 PD1 (sorties du LM339 supposées) | **seulement** si l'étape 2 de la feuille de bips (`docs/hw8-pins.md` §5) montre qu'il n'y a pas de tirage externe vers 5 V : un tirage interne est interdit sur une broche qui voit plus de 4 V |
| `-DPF_UART` | PA2 devient la TX de l'USART2, 19200 bauds 8N1 : une ligne par changement, `PB4 0 12345` (broche, niveau, ms) | seulement si tu veux un second canal sans SWD. PA2 devient alors une sortie, sur la foi d'un tracé « contrainte seulement » |
| `-DPF_ANALOG_A=0x0010` | broches du port A lues à l'ADC (masque, bit n = PAn : PA0 0x0001, PA1 0x0002, PA4 0x0010, PA5 0x0020, PA7 0x0080) | défaut 0 : aucune. Une fois la gâchette d'une prise du bas trouvée (étape 4), mets sa broche ici pour voir ses valeurs |
| `-DPF_ANALOG_B=0x1C04` | broches du port B lues à l'ADC (PB1 0x0002, PB2 0x0004, PB10 0x0400, PB11 0x0800, PB12 0x1000) | défaut : PB2 PB10 PB11 PB12, les déductions les plus fermes de `docs/hw8-pins.md` (gâchettes des prises du haut, mesures du pilote des rails). `0x0000` pour tout passer en numérique |

Pourquoi une liste fixe : le manuel du G0 demande le mode analogique pour mesurer à l'ADC, et une
broche analogique se lit toujours 0 en numérique. PA0, PA1, PA4, PA5 et PA7 restent numériques par
défaut : chacun de ces groupes ne porte qu'une gâchette, les autres lignes peuvent monter vers
l'alimentation des manettes (~4,4 V), et une broche `FT_a` ne supporte que 4 V pendant que l'ADC la
mesure (DS12992, tableau 18, note 3), alors qu'en entrée numérique elle tient le 5 V. Une gâchette
se voit aussi en numérique : la broche bascule vers le milieu de la course.

## Flasher (puce vierge, RDP 0 seulement)

Câblage : celui de `~/Desktop/cu-hw8/README.md` (JP1 : haut SWDIO, milieu GND, bas SWCLK). Les
journaux du 5 décembre lisent une tension cible de 0,66 V puis 0,002 V (VTref pas branché) et la
lecture des registres a quand même marché : garde le même câblage. Si OpenOCD se plaint de la
tension, branche VTref sur le 3,3 V de la carte (même README). CU sur son alimentation, rien sur
les rails.

```bash
cd ~/Desktop/flatout/firmware/hw8
openocd -f interface/stlink.cfg -f target/stm32g0x.cfg -c "adapter speed 1000" \
    -c "program build/pinfinder.bin verify reset exit 0x08000000"
```

Avec le Pico debugprobe : remplacer `interface/stlink.cfg` par `interface/cmsis-dap.cfg`.
Attendu : `** Verified OK **`, puis le bip et les deux lampes. **Pas de bip ?** Coupe l'alimentation
de la CU quelques secondes puis remets-la : sur un G0 qui vient d'être effacé, un simple reset peut
encore démarrer le chargeur de démarrage d'ST ; seule une vraie remise sous tension relit l'état
« flash pleine » (non vérifié sur cette carte).

## Lancer le script

```bash
cd ~/Desktop/flatout/firmware/hw8
python3 tools/pinfinder.py | tee pinfinder-$(date +%H%M).log     # ST-Link
python3 tools/pinfinder.py --probe pico                          # Pico debugprobe
```

Il démarre OpenOCD, vérifie que la carte fait bien tourner le pin finder (sinon il s'arrête sans
rien faire), puis affiche un résumé : broches surveillées, broches ADC, **broches à 1 et à 0 au
repos**, valeurs ADC de départ. Ensuite une ligne par changement. Ctrl-C pour arrêter.

**À lancer seulement une fois le pin finder flashé.** Sur la CU d'origine (8339, RDP 1), brancher
la sonde peut figer la carte jusqu'à une coupure d'alimentation (voir `~/Desktop/cu-hw8/README.md`) ;
le script refuse de continuer, mais seulement après s'être connecté. Si ça arrive : débranche la
sonde, coupe l'alimentation quelques secondes.

Il ne fait que **lire** : aucune écriture en mémoire ni dans un périphérique, aucun reset, aucune
commande de flash. La connexion de la sonde active seulement le mode debug du cœur (comme
`read_cu.sh`), et les deux écritures que le script de cible d'OpenOCD fait d'habitude à la connexion
(registres DBGMCU) sont désactivées. Options utiles :

- `--ignore PB15,PA11` : taire des broches qui bougent toutes seules ;
- `--adc-step 50` : écart ADC à partir duquel une nouvelle valeur s'affiche (sur 4095) ;
- `--burst 20` : au-delà de 20 changements par seconde sur une broche, une ligne de résumé
  (« signal rapide ou broche en l'air ») au lieu de chaque changement ;
- `--reset` : redémarre la carte une fois au début (seul cas où le script agit sur la cible).

Messages : `!! N changements perdus` (plus de 128 changements entre deux lectures, sans gravité),
`!! battement figé` (le firmware ne tourne plus), `-- la carte a redémarré --`.

## Pas à pas (environ 30 min)

**Préparation.** CU sur son bloc d'alimentation, **aucune voiture, aucune autre section de piste,
rien sur les rails** : le pin finder ne commande pas les rails (leur état est celui d'une puce en
reset, inconnu) et rien ne couperait un court-circuit. Manettes débranchées. Lance le script avec
`| tee` pour garder une trace. Entre deux gestes, attends 3 s : les lignes se séparent mieux.

| # | Geste | À noter |
|---|---|---|
| 0 | Mise sous tension | Bip entendu ? Quelle LED s'allume en premier (PB13, LED3 attendue, près du grand trou) puis en second (PB9, LED2 attendue) ? |
| 1 | Rien, 30 s | Les listes « au repos à 1 / à 0 » et les ADC de départ. Les broches qui bougent toutes seules : en l'air ou signal ; relance avec `--ignore` |
| 2 | Touches une par une, appui 2 s puis relâche : SW1, SW2, SW5, SW6, SW7, SW8 (numéros de la sérigraphie) | Pour chaque touche : la broche, le niveau appuyé, le niveau relâché. Une touche muette, ou qui change une fois puis plus rien : normal sans tirage → `PF_PANEL_PULLUPS` |
| 3 | Inverseur essence, chaque position, puis l'autre inverseur | Les broches qui changent à chaque position (deux contacts attendus) |
| 4 | Manettes, une prise à la fois (T-A, T-B, B-A, B-B) : brancher, gâchette lentement à fond puis relâcher, bouton de voie, débrancher | Broches qui changent au branchement ; la gâchette : valeurs ADC repos / fond (PB11, PB12 attendues en haut) ou la broche numérique qui bascule (en bas : une de PA4 PA5 PA7, une de PA0 PA1) ; broche du bouton et son niveau appuyé |
| 5 | Capteur de tour : une télécommande TV pointée sur le capteur, touche maintenue ; d'abord une voie, l'autre cachée à la main, puis l'autre | La broche de chaque voie (PD0 / PD1 attendues), sans doute en rafale. Rien ? Sorties du LM339 sans tirage → étape 2 de la feuille de bips, puis `PF_SENSOR_PULLUPS` |
| 6 | Prise PC UNIT : brancher le câble PC, envoyer des caractères en boucle depuis un terminal série à 19200 bauds | La broche de réception (PA3 attendue) : des changements tant que ça envoie. Un compte-tours ou une tour de position branché, si tu en as un |
| 7 | Rien | Les ADC PB10 et PB2 au repos : mesure de tension des rails ou du shunt |

**À remplir**

| Élément | Broche | Repos | Actif | ADC repos / max |
|---|---|---|---|---|
| Bip / LED en 1er / LED en 2e | PB0 / PB13 / PB9 | | | |
| Touches SW1, SW2, SW5, SW6, SW7, SW8 | | | | |
| Inverseur essence (2 contacts), autre inverseur | | | | |
| Gâchettes T-A, T-B, B-A, B-B | | | | |
| Boutons de voie T-A, T-B, B-A, B-B | | | | |
| Lignes qui changent au branchement d'une manette | | | | |
| Capteur voie A / voie B | | | | |
| PC UNIT réception, compte-tours | | | | |
| Broches qui bougent seules | | | | |

## Ce que cet outil ne trouvera pas

Les **sorties** de la puce : les lampes LED1, LED4, LED5 (PC13, PB14, PA10 supposées), la commande
des rails (PA8, PB1), la salve 38 kHz (PF0), l'impulsion de départ, la TX série. Le pin finder ne
les pilote pas, exprès : elles restent pour la feuille de bips (`docs/hw8-pins.md` §5) ou
l'analyseur logique.

## Ce qui n'a pas été vérifié

- Le firmware n'a jamais tourné : l'init ADC (reprise de `drivers/track.c`, jamais essayé non plus),
  le bip à 2 kHz, la lecture des niveaux, les 19200 bauds de l'option UART.
- La lecture de la RAM par OpenOCD pendant que le processeur tourne (`read_memory` sur ST-Link),
  le remplacement de `examine-end` et le port Tcl RPC : syntaxe tirée de la doc d'OpenOCD 0.12, pas
  essayée contre une sonde.
- Le comportement d'un G0 juste effacé après `program ... reset` (le bip peut demander une remise
  sous tension), et les option bytes laissés par Carrera (mode de démarrage) après le passage en
  niveau 0.
- Les attributions de broches de ce document (lampes, touches, capteur, UART) : ce sont les
  hypothèses de `docs/hw8-pins.md`, que le pin finder sert justement à confirmer.
