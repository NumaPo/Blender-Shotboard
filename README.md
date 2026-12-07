# Shotboard

Addon Blender pour le storyboard « un shot = une scène » dans le Video Sequencer.

Chaque shot est une scène Blender avec sa caméra ; le montage (la scène d'édition)
est composé de strips scène. Shotboard relie les deux mondes : le séquenceur affiche
le shot en cours, les images/vidéos de référence deviennent des strips *et* des plans
3D devant la caméra, et tout reste synchronisé dans les deux sens.

Compatibilité : **Blender 5.x** (API `strips`, `sequencer_scene` du workspace).
Licence : GPL-3.0 (voir [LICENSE](LICENSE)).

---

## Installation

1. Téléchargez le dépôt et créez un zip du dossier `shotboard/`
   (le zip doit contenir `blender_manifest.toml` et `__init__.py` à sa racine).
2. Dans Blender : `Edit > Preferences > Get Extensions` → flèche en haut à
   droite → **Install from Disk…** → sélectionnez le zip.

Alternativement (mode hérité) : `Edit > Preferences > Add-ons > Install…` et
sélectionnez le zip, puis activez « Shotboard ».

Le panneau apparaît dans le séquenceur, sidebar (N) > onglet **Shotboard** ;
les boutons **Enter** / **Back** sont aussi dans l'en-tête du séquenceur.

---

## Principe général

- **Enter** (ou double-clic sur un strip scène) : le séquenceur affiche les strips
  du shot lui-même et la scène active (viewport) bascule sur le shot. La tête de
  lecture est convertie au repère du shot.
- **Back** : retour au montage, tête de lecture reconvertie.
- **Fit Shot Length** : ajuste la durée du shot (et la durée de son strip dans le
  montage) à la fin de sa dernière image/vidéo, sans décaler le reste du montage.

---

## Images et vidéos de référence

- **Import Images into Shot** : chaque image devient un strip `IMG_xx` (durée
  réglable, placement à la tête de lecture ou après la dernière image) et un
  **plan de référence** `REF_<shot>_xx`, collé devant la caméra et cadré sur la
  résolution du rendu.
- **Import Videos into Shot** : chaque vidéo devient un strip `VID_xx` (durée =
  celle de la vidéo) et son plan avec **texture animée** (la texture suit la
  frame courante).
- **Strip from Selection** : un plan ou un empty-image déjà présent dans la scène
  (avec une image) devient un plan de référence géré : strip créé, objet renommé,
  parenté à la caméra, transformation conservée.
- **Sync Image Planes / Sync Shot** : crée les plans manquants, répare les plans
  dont les drivers visent une autre scène (copie de scène), supprime les plans
  orphelins *intacts*. Un plan que vous avez déplacé/scaled n'est jamais détruit :
  il est conservé et masqué. La synchronisation est aussi automatique quand les
  strips changent (glisser-déposer, Add > Image, etc.).
- Les plans ne sont visibles **au rendu** que lorsque la frame courante est dans
  leur strip (driver sur `hide_render`).

## Sélection bidirectionnelle (séquenceur <-> viewport/outliner)

- **Survolez un strip** dans le timeline : dès que le survol se stabilise (~0,3 s),
  il devient sélectionné et actif, et son plan devient l'objet actif — ses
  clés/drivers apparaissent aussitôt dans le dope sheet. Le survol ne désélectionne
  jamais rien : il ne fait qu'ajouter.
- Sélectionner un strip (image/vidéo) **sélectionne son plan**, le déverrouille
  (les autres plans sont reverrouillés, on ne les attrape pas en dessinant) et en
  fait **l'objet actif**.
- Inversement, sélectionner un plan dans le viewport ou l'outliner **sélectionne
  son strip** et en fait le strip actif du séquenceur.

Blender distingue deux niveaux : la **sélection** (surlignage du strip, texte
surligné dans l'outliner) et l'**objet/strip actif** (carré gris clair sur
l'icône dans l'outliner, contour plus clair dans le séquenceur). Le dope sheet
ne montre les clés que de l'actif et des sélectionnés : la synchro maintient les
deux niveaux cohérents.

La synchronisation est **événementielle** (msgbus + depsgraph) : rien ne tourne
en permanence ; une boucle très légère (0,15 s) gère le survol et sert de filet
de sécurité.

## Masquage élément par élément (icône œil, viewport uniquement)

- **Muter un strip (H)** masque le plan de **ce strip uniquement** via l'icône
  **œil** (mute in the viewport) ; **Alt+H** le démasque. Élément par élément.
- **Masquer/montrer le plan à la main** (œil dans l'outliner ou le viewport) est
  mémorisé sur le plan lui-même (`sb_hide_viewport`) : un plan que vous cachez
  reste caché même en déplaçant la tête de lecture, et le remontrer l'affiche à
  nouveau.
- La synchro **n'écrit jamais le mute** des strips : la logique de montage/rendu
  (les « appareil photo ») reste entièrement celle de Blender. Le moniteur
  (« Disable in Viewports ») n'est pas utilisé non plus.
- Le **rendu** du plan n'est pas affecté par le masquage viewport : `hide_render`
  reste piloté par la seule frame courante (visible = frame dans le strip).
- La visibilité (œil) suit aussi la tête de lecture : hors de son strip, un plan
  est masqué automatiquement — sauf si vous l'avez masqué à la main.
- Pendant la **lecture** (playback), l'addon n'écrit aucune donnée (hors visibilité
  des plans) : la lecture n'est pas ralentie par la synchronisation.

> Astuce : un plan masqué à la main alors que la tête de lecture est hors de son
> strip reste visible jusqu'au prochain déplacement de la tête de lecture.

## Grease Pencil

- Chaque calque GP du shot apparaît dans le séquenceur comme une piste de strips
  couleur (un strip par dessin, **Refresh GP Strips** pour reconstruire).
- **Apply GP Strip Timing** : déplacez/étirez les strips GP à la souris, puis ce
  bouton déplace les clés correspondantes (début du strip = clé, bord droit = clé
  suivante).
- **Sync Shot** applique d'abord le timing GP, puis resynchronise tout
  (plans + strips GP + suppression des strips fantômes).

---

## Boutons du panneau

| Bouton | Rôle |
| --- | --- |
| Import Images into Shot | strips `IMG_xx` + plans de référence |
| Import Videos into Shot | strips `VID_xx` + plans à texture animée |
| Strip from Selection | transforme les objets sélectionnés en plans gérés |
| Sync Shot | synchronisation complète (plans + GP + strips fantômes) |
| Fit Shot Length | ajuste la durée du shot à sa dernière image |

Dans l'en-tête du séquenceur : **Enter** / **Back**.

## Réglages (en tête de `shotboard/__init__.py`)

| Constante | Défaut | Rôle |
| --- | --- | --- |
| `AUTO_SELECT_PLANES` | `True` | sélection bidirectionnelle strip <-> plan |
| `SYNC_MUTE` | `True` | mute du strip <-> masquage viewport du plan |
| `AUTO_SYNC_IMAGE_PLANES` | `True` | création/suppression automatique des plans |
| `SHOW_EMPTY_DRAWINGS` | `True` | montre aussi les clés GP vides (strips atténués) |
| `FIT_RIPPLE` | `False` | Fit Shot Length décale aussi la suite du montage |
| `SET_VIEWPORT_FLAT_TEXTURE` | `False` | viewport Solid + Flat + Texture après import |
| `FRAME_ALL_ON_SWITCH` | `True` | « Frame All » + centrage à l'entrée/sortie d'un shot |
| `DISTANCE` | `20.0` | distance des plans devant la caméra |

## Prérequis

Le shot doit déjà avoir une caméra (créée par vos scripts ou à la main) : c'est
elle qui sert de repère aux plans de référence.
