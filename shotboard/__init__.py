"""
Shotboard 0.1 : storyboard "un shot = une scène" dans le Video Sequencer.

- Entrer dans un shot : double-clic sur un strip scène (ou bouton "Enter") : le séquenceur
  affiche alors les strips du shot lui-même (Blender 5 : "Sequencer Scene") et la scène
  active (viewport) passe sur le shot. "Back" remet le séquenceur sur la scène de montage.
- Importer des images dans le shot : chaque image devient un strip IMG_xx dans le
  séquenceur du shot (durée réglable à la souris) et un plan collé à la caméra dont
  la visibilité est pilotée par ce strip (driver).
- Sélection bidirectionnelle : sélectionner un strip sélectionne son plan (objet actif, donc
  clés/drivers visibles dans le dope sheet) et sélectionner un plan sélectionne son strip ;
  Mute du strip <-> masquage du plan dans le viewport (dans les deux sens, le rendu n'est pas
  touché) ; Fit Shot Length ne décale plus le montage ; Sync Shot supprime les strips fantômes
  (strip scène sans scène, durée nulle).
- Importer des vidéos : chaque vidéo devient un strip VID_xx (durée de la vidéo) et un plan
  de référence avec texture animée.
- Create Strip from Selection : un plan ou un empty-image sélectionné devient un plan géré :
  strip IMG_xx créé, objet renommé, parenté à la caméra, visibilité pilotée (transformation conservée).
- Sync Shot : un seul bouton pour plans <-> strips image et clés GP <-> strips GP.
- Plans d'images synchronisés automatiquement : tout strip image ajouté (glisser-déposer, Add > Image)
  reçoit son plan ; un plan dont le strip a été supprimé est supprimé. Le bouton Sync Image Planes
  force la synchronisation (Shift+clic : reconstruit tous les plans).
- Strips couleur symboliques : chaque calque Grease Pencil du shot apparaît dans le
  séquenceur du shot comme une piste de strips couleur (un strip par dessin).
- Apply GP Strip Timing : on déplace / étire les strips GP à la souris, puis ce bouton déplace
  les clés Grease Pencil correspondantes (début du strip = clé ; bord droit = clé suivante).
  Dans l'autre sens, "Refresh GP Strips" reconstruit les strips d'après les clés (Dope Sheet).
- Fit Shot Length : ajuste la durée du shot (et son strip dans le montage) aux images.

Le shot doit déjà avoir une caméra (créé par les scripts create_shots_from_strips.py ...).
"""

import bpy
import os
import re
from bpy.app.handlers import persistent
from bpy.props import BoolProperty, CollectionProperty, FloatProperty, IntProperty, StringProperty
from bpy.types import Operator, OperatorFileListElement, Panel
from bpy_extras.io_utils import ImportHelper

# ------------------------------- Constantes ----------------------------

IMG_PREFIX = "IMG_"           # strips image du shot
VID_PREFIX = "VID_"           # strips vidéo du shot
VIDEO_EXTS = {".mp4", ".m4v", ".mov", ".avi", ".mkv", ".webm", ".mpg", ".mpeg", ".mts", ".m2ts", ".wmv"}
GP_STRIP_PREFIX = "GP|"       # strips couleur symboliques (recréés à chaque rafraîchissement)
SHOW_EMPTY_DRAWINGS = True    # montre aussi les clés GP vides (strips atténués) ; False : seulement les dessins
SET_VIEWPORT_FLAT_TEXTURE = False # True : après création de plans, viewport Solid + Flat + Texture (sinon on ne touche pas au viewport)
AUTO_SELECT_PLANES = True      # sélection bidirectionnelle : strip <-> plan (et strips actifs dans le dope sheet)
SYNC_MUTE = True               # mute du strip <-> masquage viewport du plan (dans les deux sens ; le rendu n'est pas touché)
FIT_RIPPLE = False            # Fit Shot Length : True décale aussi les strips suivants du montage
AUTO_SYNC_IMAGE_PLANES = True  # crée / supprime les plans automatiquement quand les strips image du shot changent
FRAME_ALL_ON_SWITCH = True    # à l'entrée / sortie : "Frame All" (cale aussi la vue sur les channels) puis centrage sur le curseur
DISTANCE = 20.0               # distance des plans de référence devant la caméra
ORIGIN_SCENE_KEY = "shotboard_edit_scene"
ORIGIN_STRIP_KEY = "shotboard_edit_strip"

GP_LAYER_COLORS = {"sketch": "#40D2FF", "line": "#404040", "color": "#A2A2A2"}
GP_DEFAULT_COLOR = "#B07CD8"


# ------------------------------ Fonctions pures ------------------------

def clamp(v, lo, hi):
    return max(lo, min(hi, v))


def edit_to_shot_frame(edit_frame, strip_frame_start, shot_start, shot_end):
    """Frame du shot correspondant à la frame du montage."""
    return int(round(clamp(shot_start + (edit_frame - strip_frame_start), shot_start, shot_end)))


def shot_to_edit_frame(shot_frame, shot_start, strip_frame_start, strip_final_start, strip_final_end):
    """Frame du montage correspondant à la frame du shot."""
    return int(round(clamp(strip_frame_start + (shot_frame - shot_start), strip_final_start, strip_final_end - 1)))


def gp_segments(frames, end_frame):
    """frames : [(numéro_de_frame, non_vide)]. Retourne [(début, fin_exclusive, non_vide)] :
    un dessin dure jusqu'à la clé suivante, le dernier jusqu'à end_frame."""
    frames = sorted(frames)
    out = []
    for i, (f, filled) in enumerate(frames):
        nxt = frames[i + 1][0] if i + 1 < len(frames) else max(end_frame, f + 1)
        if nxt > f:
            out.append((f, nxt, filled))
    return out


def plan_key_moves(keys, strips):
    """Planifie le déplacement des clés d'un calque d'après les strips édités.
    keys   : numéros des clés existantes du calque.
    strips : [(ancienne_clé, nouveau_début, nouvelle_fin)] (une entrée par strip du calque).
    Règles : début du strip modifié -> la clé suit ; bord droit seul modifié -> la clé suivante
    se place sur la nouvelle fin. Retourne ({ancienne: nouvelle}, conflits)."""
    keys = sorted(keys)
    info = {old: (ns, ne) for old, ns, ne in strips if old in keys}
    moves = {}
    for old, (ns, ne) in info.items():
        if ns != old:
            moves[old] = ns
    for old, (ns, ne) in info.items():
        i = keys.index(old)
        if ns == old and i + 1 < len(keys):
            nxt = keys[i + 1]
            if nxt not in moves and ne != nxt and ne > old:
                moves[nxt] = ne
    final, conflicts = {}, []
    for k in keys:
        t = moves.get(k, k)
        if t in final:
            conflicts.append(t)
        final[t] = k
    if conflicts:
        return {}, sorted(set(conflicts))
    return {k: t for k, t in moves.items() if k != t}, []


def hex_to_linear(hex_str):
    h = hex_str.lstrip("#")
    out = []
    for i in (0, 2, 4):
        c = int(h[i:i + 2], 16) / 255.0
        out.append(c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4)
    return tuple(out)


def frame_size(cam, distance, res_x, res_y):
    """Largeur, hauteur du cadre de la caméra à `distance` (perspective ou orthographique)."""
    if cam.type == 'ORTHO':
        base = cam.ortho_scale
    else:
        sensor = cam.sensor_height if cam.sensor_fit == 'VERTICAL' else cam.sensor_width
        base = sensor * distance / cam.lens
    horizontal = cam.sensor_fit == 'HORIZONTAL' or (cam.sensor_fit == 'AUTO' and res_x >= res_y)
    if horizontal:
        return base, base * res_y / res_x
    return base * res_x / res_y, base


def fit_image(frame_w, frame_h, img_w, img_h):
    if img_w <= 0 or img_h <= 0:
        return frame_w, frame_h
    if img_w / img_h > frame_w / frame_h:
        return frame_w, frame_w * img_h / img_w
    return frame_h * img_w / img_h, frame_h


# ------------------------------ Utilitaires Blender --------------------

def all_strips(scene):
    se = scene.sequence_editor
    if se is None:
        return []
    coll = getattr(se, "strips_all", None)   # 5.x
    if coll is None:
        coll = se.sequences_all
    return list(coll)


def strip_collection(se):
    return se.strips if hasattr(se, "strips") else se.sequences


def sequencer_scene(context):
    """Scène affichée par le séquenceur (Blender 5 : distincte de la scène active de la fenêtre)."""
    return getattr(context, "sequencer_scene", None) or context.scene


def set_sequencer_scene(context, scene):
    ws = context.workspace
    if ws is not None and hasattr(ws, "sequencer_scene"):
        ws.sequencer_scene = scene
        return True
    return False


def center_sequencer_view(context):
    """Centre la vue des séquenceurs ouverts sur le curseur (frame courante de la scène du séquenceur)."""
    areas = []
    if context.area is not None and context.area.type == 'SEQUENCE_EDITOR':
        areas = [context.area]
    elif context.window is not None:
        areas = [a for a in context.window.screen.areas if a.type == 'SEQUENCE_EDITOR']
    for area in areas:
        region = next((r for r in area.regions if r.type == 'WINDOW'), None)
        if region is None:
            continue
        try:
            with context.temp_override(window=context.window, area=area, region=region):
                if FRAME_ALL_ON_SWITCH:
                    bpy.ops.sequencer.view_all()     # cale la vue sur les strips (channels compris)
                bpy.ops.sequencer.view_frame()       # puis centre sur le curseur
        except Exception:
            pass


def current_shot(context):
    """Shot où l'on travaille : la scène du séquenceur si elle a une caméra, sinon la scène active."""
    seq = sequencer_scene(context)
    return seq if seq.camera is not None else context.scene


def redraw_all(context):
    """Force le rafraîchissement de l'interface (l'outliner ne se met pas toujours à jour tout
    seul). Sans view_layer.update() : c'est une réévaluation complète du depsgraph, trop chère
    (et redondante pendant la lecture)."""
    try:
        for win in context.window_manager.windows:
            for area in win.screen.areas:
                area.tag_redraw()
    except Exception:
        pass


def _is_playing():
    """Une animation est-elle en lecture ? (pendant la lecture : pas de modification de données
    par la synchro, sinon on double l'évaluation du depsgraph à chaque frame)."""
    try:
        return any(w.screen.is_animation_playing for w in bpy.context.window_manager.windows)
    except Exception:
        return False


def set_viewports_flat_texture(context):
    """Les plans d'image sont visibles en mode Solid avec éclairage Flat et couleur Texture."""
    if not SET_VIEWPORT_FLAT_TEXTURE or context.window is None:
        return
    for area in context.window.screen.areas:
        if area.type == 'VIEW_3D':
            for space in area.spaces:
                if space.type == 'VIEW_3D':
                    try:
                        space.shading.type = 'SOLID'
                        space.shading.light = 'FLAT'
                        space.shading.color_type = 'TEXTURE'
                    except Exception:
                        pass


def target_shot(context):
    """Shot visé par les boutons : la scène du séquenceur si elle contient du Grease Pencil,
    sinon la scène active."""
    seq = sequencer_scene(context)
    if any(o.type == 'GREASEPENCIL' for o in seq.objects):
        return seq
    return context.scene


def find_edit_for(shot):
    """(scène de montage, strip scène) qui contient ce shot, ou (None, None)."""
    name = shot.get(ORIGIN_SCENE_KEY)
    edit = bpy.data.scenes.get(name) if name else None
    candidates = [edit] if edit else list(bpy.data.scenes)
    for sc in candidates:
        if sc is None or sc == shot:
            continue
        strips = [s for s in all_strips(sc) if s.type == 'SCENE' and s.scene == shot]
        if strips:
            wanted = shot.get(ORIGIN_STRIP_KEY)
            for s in strips:
                if s.name == wanted:
                    return sc, s
            return sc, strips[0]
    return None, None


def scene_strips_of(edit):
    return [s for s in all_strips(edit) if s.type == 'SCENE' and s.scene and s.scene != edit]


def pick_scene_strip(edit, strict):
    """Strip scène à ouvrir : le strip actif sélectionné ; sinon (si pas strict) un strip scène
    sélectionné (de préférence sous la tête de lecture), puis celui sous la tête de lecture."""
    se = edit.sequence_editor
    if se is None:
        return None
    strips = scene_strips_of(edit)
    active = se.active_strip
    if active is not None and active.select and any(s == active for s in strips):
        return active
    if strict:
        return None

    def under_playhead(s):
        return s.frame_final_start <= edit.frame_current < s.frame_final_end

    selected = [s for s in strips if s.select]
    if selected:
        here = [s for s in selected if under_playhead(s)]
        return (here or selected)[0]
    here = [s for s in strips if under_playhead(s)]
    return max(here, key=lambda s: s.channel) if here else None


# ------------------------- Plans d'images de référence -----------------

def plane_coords(w, h):
    return [(-w / 2, -h / 2, 0), (w / 2, -h / 2, 0), (w / 2, h / 2, 0), (-w / 2, h / 2, 0)]


def make_plane_mesh(name, w, h):
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(plane_coords(w, h), [], [(0, 1, 2, 3)])
    mesh.update()
    uv = mesh.uv_layers.new(name="UVMap")
    for loop, co in zip(mesh.loops, [(0, 0), (1, 0), (1, 1), (0, 1)]):
        uv.data[loop.index].uv = co
    return mesh


def make_alpha_material(name, image, opacity, strip=None):
    """Image Texture -> Emission, mélangé à un Transparent BSDF ; Render Method : Blended.
    Pour une vidéo : la texture suit la frame courante (auto-refresh)."""
    mat = bpy.data.materials.new(name)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    tex = nt.nodes.new("ShaderNodeTexImage")
    tex.image = image
    emit = nt.nodes.new("ShaderNodeEmission")
    transp = nt.nodes.new("ShaderNodeBsdfTransparent")
    mult = nt.nodes.new("ShaderNodeMath")
    mult.operation = 'MULTIPLY'
    opa = nt.nodes.new("ShaderNodeValue")
    opa.label = "Opacity"
    opa.name = "Opacity"
    opa.outputs[0].default_value = opacity
    mix = nt.nodes.new("ShaderNodeMixShader")
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    if strip is not None and strip.type == 'MOVIE':
        try:
            iu = tex.image_user
            iu.frame_start = int(strip.frame_start)
            iu.frame_duration = max(1, len(strip.elements))
            iu.use_auto_refresh = True
        except Exception:
            pass
    tex.location, opa.location = (-800, 100), (-800, -200)
    mult.location, emit.location = (-550, -50), (-400, 150)
    transp.location, mix.location, out.location = (-400, -150), (-150, 0), (100, 0)
    nt.links.new(tex.outputs["Color"], emit.inputs["Color"])
    nt.links.new(tex.outputs["Alpha"], mult.inputs[0])
    nt.links.new(opa.outputs[0], mult.inputs[1])
    nt.links.new(mult.outputs[0], mix.inputs[0])
    nt.links.new(transp.outputs[0], mix.inputs[1])
    nt.links.new(emit.outputs[0], mix.inputs[2])
    nt.links.new(mix.outputs[0], out.inputs["Surface"])
    try:
        mat.surface_render_method = 'BLENDED'
    except Exception:
        pass
    return mat


_STRIP_NAME_RE = re.compile(r'\["([^"]+)"\]')
_DRIVER_EXPR = "1 - (frame >= s) * (frame < e)"   # rendu : visible quand la frame est dans le strip (le mute ne touche que le viewport)


def _strips_path_base(shot, strip_name):
    coll_name = "strips_all" if hasattr(shot.sequence_editor, "strips_all") else "sequences_all"
    return f'sequence_editor.{coll_name}["{strip_name}"]'


def _add_strip_var(drv, shot, vname, base, attr):
    var = drv.variables.new()
    var.name = vname
    var.type = 'SINGLE_PROP'
    tgt = var.targets[0]
    tgt.id_type = 'SCENE'
    tgt.id = shot
    tgt.data_path = f"{base}.{attr}"


def drive_visibility(ob, shot, strip_name):
    """Rendu : le plan n'est visible que quand la frame courante est dans son strip.
    Le masquage viewport (mute du strip + frame courante) est géré par la synchronisation
    (sync_ui) pour rester bidirectionnel ; le mute n'affecte pas le rendu."""
    base = _strips_path_base(shot, strip_name)
    fc = ob.driver_add("hide_render")
    drv = fc.driver
    drv.type = 'SCRIPTED'
    for vname, attr in (("s", "frame_final_start"), ("e", "frame_final_end")):
        _add_strip_var(drv, shot, vname, base, attr)
    drv.expression = _DRIVER_EXPR


def upgrade_drivers(ob, shot):
    """Met à jour les drivers d'une version précédente : hide_viewport n'est plus piloté ni
    utilisé (la synchro ne gère que l'œil, et il repart de zéro), et le rendu ne dépend plus
    du mute. Retourne le nombre de drivers de rendu mis à jour."""
    n = 0
    ad = ob.animation_data
    if ad is None:
        return 0
    for fc in list(ad.drivers):
        if fc.data_path == "hide_viewport":       # ancien driver : l'œil gère tout désormais
            try:
                ob.driver_remove("hide_viewport")
                ob.hide_viewport = False
            except Exception:
                pass
            continue
        if fc.data_path != "hide_render":
            continue
        drv = fc.driver
        if not {"s", "e"} <= {v.name for v in drv.variables}:
            continue
        if not any(v.name == "m" for v in drv.variables):
            continue
        for v in list(drv.variables):
            if v.name == "m":
                drv.variables.remove(v)
        drv.expression = _DRIVER_EXPR
        n += 1
    return n


def next_image_index(shot):
    nums = []
    for s in all_strips(shot):
        m = re.match(rf"^{IMG_PREFIX}(\d+)$", s.name)
        if m:
            nums.append(int(m.group(1)))
    return (max(nums) + 1) if nums else 1


def next_video_index(shot):
    nums = []
    for s in all_strips(shot):
        m = re.match(rf"^{VID_PREFIX}(\d+)$", s.name)
        if m:
            nums.append(int(m.group(1)))
    return (max(nums) + 1) if nums else 1


def managed_strips(shot):
    """Strips gérés par Shotboard : images et vidéos (hors strips GP symboliques)."""
    return [s for s in all_strips(shot)
            if s.type in {'IMAGE', 'MOVIE'} and not s.name.startswith(GP_STRIP_PREFIX)]


def image_for_strip(strip, path=None):
    """Image d'un strip : fichier image, ou vidéo (texture animée pour un strip movie)."""
    if path is None:
        if not len(strip.elements):
            raise RuntimeError("strip has no elements yet")
        elem = strip.elements[0]
        path = bpy.path.abspath(os.path.join(strip.directory, elem.filename))
    image = bpy.data.images.load(path, check_existing=True)
    if strip.type == 'MOVIE':
        image.source = 'MOVIE'
    return image


def add_plane_for_strip(shot, strip, index, opacity=1.0, path=None):
    """Crée le plan de référence (parenté à la caméra) d'un strip image/vidéo et pilote son
    rendu. Si les dimensions d'une vidéo ne sont pas encore lisibles, repli sur un plan
    plein cadre : le plan existe toujours."""
    cam_obj = shot.camera
    cam = cam_obj.data
    elem = strip.elements[0] if len(strip.elements) else None
    image = image_for_strip(strip, path)
    img_w, img_h = int(image.size[0]), int(image.size[1])
    if strip.type == 'MOVIE' and elem is not None:
        w0 = int(getattr(elem, "orig_width", 0) or 0)
        h0 = int(getattr(elem, "orig_height", 0) or 0)
        if w0 > 0 and h0 > 0:
            img_w, img_h = w0, h0

    fw, fh = frame_size(cam, DISTANCE, shot.render.resolution_x, shot.render.resolution_y)
    w, h = fit_image(fw, fh, img_w, img_h)   # dimensions inconnues -> plein cadre

    ref_name = f"REF_{shot.name}_{index:02d}"
    mesh = make_plane_mesh(ref_name, w, h)
    mesh.materials.append(make_alpha_material(ref_name, image, opacity))
    plane = bpy.data.objects.new(ref_name, mesh)
    plane.parent = cam_obj
    plane.matrix_parent_inverse.identity()
    plane.location = (0.0, 0.0, -DISTANCE)
    plane.hide_select = True
    plane.visible_shadow = False

    # même collection que la caméra : le plan apparaît sous la caméra dans l'outliner
    if cam_obj.name in shot.collection.objects:
        target = shot.collection
    else:
        target = next((c for c in cam_obj.users_collection), shot.collection)
    target.objects.link(plane)
    if shot.objects.get(plane.name) is None:
        raise RuntimeError(f"plane {plane.name} was created but is not in scene {shot.name}")
    try:
        plane.hide_set(bool(strip.mute or not
                            (strip.frame_final_start <= shot.frame_current < strip.frame_final_end)))
    except Exception:
        pass

    drive_visibility(plane, shot, strip.name)
    return plane


def free_channel_above(shot):
    """Premier canal vide au-dessus de tous les strips du shot (strips GP compris)."""
    channels = [s.channel for s in all_strips(shot)]
    return (max(channels) + 1) if channels else 1


def add_image_to_shot(shot, path, index, start, duration, opacity, channel):
    """Ajoute un strip IMG_xx et son plan de référence piloté. Retourne la fin (exclusive)."""
    se = shot.sequence_editor_create()
    shot.render.use_sequencer = False   # le rendu du shot reste la vue caméra 3D
    name = f"{IMG_PREFIX}{index:02d}"
    strip = strip_collection(se).new_image(name, path, channel, start)
    strip.frame_final_duration = duration
    add_plane_for_strip(shot, strip, index, opacity)
    return int(strip.frame_final_end)


def plane_driver_targets(ob):
    """[(scène cible, nom du strip)] lus dans les drivers de visibilité d'un plan."""
    out = []
    ad = ob.animation_data
    if ad is None:
        return out
    for fc in ad.drivers:
        if fc.data_path not in ("hide_render", "hide_viewport"):
            continue
        for var in fc.driver.variables:
            for tgt in var.targets:
                m = _STRIP_NAME_RE.search(tgt.data_path or "")
                if m:
                    out.append((tgt.id, m.group(1)))
    return out


def reference_planes(shot):
    """Plans de référence du shot : meshes REF_* parentés à la caméra."""
    cam = shot.camera
    return [o for o in shot.objects
            if o.type == 'MESH' and o.parent == cam and o.name.startswith("REF_")]


def remove_plane(ob):
    mesh = ob.data
    bpy.data.objects.remove(ob, do_unlink=True)
    if mesh is not None and mesh.users == 0:
        mats = list(mesh.materials)
        bpy.data.meshes.remove(mesh)
        for m in mats:
            if m is not None and m.users == 0:
                bpy.data.materials.remove(m)


def next_plane_index(shot):
    nums = [0]
    for o in bpy.data.objects:
        m = re.match(rf"^REF_{re.escape(shot.name)}_(\d+)", o.name)
        if m:
            nums.append(int(m.group(1)))
    for st in all_strips(shot):
        for prefix in (IMG_PREFIX, VID_PREFIX):
            m = re.match(rf"^{re.escape(prefix)}(\d+)$", st.name)
            if m:
                nums.append(int(m.group(1)))
    return max(nums) + 1


def ghost_strips(scene):
    """Strips inutilisables mais sélectionnables : strip scène sans scène, ou durée nulle."""
    out = []
    for st in all_strips(scene):
        try:
            if (st.type == 'SCENE' and st.scene is None) or st.frame_final_duration < 1:
                out.append(st)
        except Exception:
            pass
    return out


def clean_ghost_strips(scene):
    """Supprime les strips fantômes ; retourne leurs noms."""
    se = scene.sequence_editor
    if se is None:
        return []
    coll = strip_collection(se)
    names = []
    for st in ghost_strips(scene):
        name = st.name
        try:
            coll.remove(st)
            names.append(name)
        except Exception:
            pass
    return names


def plane_is_pristine(pl):
    """Le plan n'a pas été déplacé / tourné / mis à l'échelle depuis sa création."""
    loc, rot, sc = pl.location, pl.rotation_euler, pl.scale
    return (abs(loc.x) < 1e-4 and abs(loc.y) < 1e-4 and abs(loc.z + DISTANCE) < 1e-3
            and all(abs(a) < 1e-4 for a in rot) and all(abs(v - 1.0) < 1e-4 for v in sc))


def retarget_drivers(ob, shot):
    """Fait pointer les drivers de visibilité d'un plan vers la scène `shot` (copie de scène)."""
    for fc in ob.animation_data.drivers:
        if fc.data_path not in ("hide_render", "hide_viewport"):
            continue
        for var in fc.driver.variables:
            for tgt in var.targets:
                if tgt.id != shot:
                    tgt.id = shot


def sync_image_planes(shot, opacity=1.0):
    """Synchronise les plans de référence avec les strips image du shot, SANS JAMAIS détruire
    un plan modifié :
    - crée un plan piloté pour chaque strip image qui n'en a pas
    - répare (au lieu de supprimer) les plans dont les drivers visent une autre scène
    - supprime un plan sans strip seulement s'il est intact ; sinon il est conservé et masqué
    - ne touche pas aux plans sans driver (faits à la main)"""
    stats = {"images": 0, "ok": 0, "created": 0, "retargeted": 0, "orphans": 0, "kept": 0,
             "names": [], "in_scene": 0}
    if shot.camera is None or shot.camera.type != 'CAMERA' or shot.sequence_editor is None:
        return stats

    images = managed_strips(shot)
    image_names = {st.name for st in images}

    driven = set()
    for pl in reference_planes(shot):
        targets = plane_driver_targets(pl)
        if not targets:
            continue
        names = {n for _, n in targets}
        if not (names & image_names):                  # le strip n'existe plus
            if plane_is_pristine(pl):
                remove_plane(pl)
                stats["orphans"] += 1
            else:                                      # plan modifié : on le garde, masqué
                try:
                    pl.hide_set(True)                  # masqué via l'œil, comme la synchro
                except Exception:
                    pass
                pl.hide_render = True
                stats["kept"] += 1
            continue
        if any(t_id != shot for t_id, _ in targets):   # copie de scène : réparation
            retarget_drivers(pl, shot)
            stats["retargeted"] += 1
        upgrade_drivers(pl, shot)                      # anciens drivers : ajoute le Mute du strip
        driven.update(names)

    todo = [st for st in images if st.name not in driven]
    todo.sort(key=lambda st: (st.frame_final_start, st.channel))
    stats["images"] = len(images)
    stats["ok"] = len(images) - len(todo)

    index = next_plane_index(shot)
    for st in todo:
        try:
            pl = add_plane_for_strip(shot, st, index, opacity)
        except Exception as e:
            _debug_exc(f"sync_image_planes({st.name})", e)
            stats.setdefault("errors", []).append(f"{st.name}: {e}")
            continue
        stats["names"].append(f"{pl.name} in {', '.join(c.name for c in pl.users_collection)}")
        index += 1
        stats["created"] += 1
    if todo:
        end = max(int(st.frame_final_end) for st in todo) - 1
        shot.frame_end = max(shot.frame_end, end)
    stats["in_scene"] = len(reference_planes(shot))
    return stats


def image_of_object(ob):
    """Image affichée par un objet : empty image, ou plan dont le matériau a une texture image."""
    if ob.type == 'EMPTY' and ob.empty_display_type == 'IMAGE' and ob.data is not None:
        return ob.data
    if ob.type == 'MESH':
        for slot in ob.material_slots:
            mat = slot.material
            if mat is not None and mat.node_tree is not None:
                for node in mat.node_tree.nodes:
                    if node.type == 'TEX_IMAGE' and node.image is not None:
                        return node.image
    return None


def adopt_object_as_plane(shot, ob, index, strip):
    """L'objet devient un plan de référence géré : nom REF_xxx_NN, parenté à la caméra
    (transformation conservée), visibilité pilotée par son strip."""
    cam_obj = shot.camera
    ob.name = f"REF_{shot.name}_{index:02d}"
    if ob.parent is None:
        ob.parent = cam_obj
        ob.matrix_parent_inverse = cam_obj.matrix_world.inverted()
    drive_visibility(ob, shot, strip.name)


# ------------------------ Strips couleur symboliques (GP) --------------

def frame_has_strokes(fr):
    try:
        d = fr.drawing
        if d is None:
            return False
        return len(d.strokes) > 0
    except Exception:
        return True


def refresh_gp_strips(shot):
    """Recrée, dans le séquenceur du shot, une piste de strips couleur par calque GP.
    Une piste déjà présente garde son canal (rien ne bouge quand on importe des images) ;
    seules les nouvelles pistes prennent des canaux vides au-dessus de tout le reste.
    Retourne des statistiques (pour le diagnostic)."""
    se = shot.sequence_editor_create()
    coll = strip_collection(se)

    old = [st for st in all_strips(shot) if st.name.startswith(GP_STRIP_PREFIX)]
    prev = {}
    for st in old:
        parts = st.name[len(GP_STRIP_PREFIX):].rsplit('|', 2)
        if len(parts) == 3:
            prev.setdefault((parts[0], parts[1]), st.channel)
    for st in old:
        coll.remove(st)

    used = [st.channel for st in all_strips(shot)] + list(prev.values())
    top = (max(used) if used else 0)
    alloc = {"next": None}

    def new_channel():
        alloc["next"] = (top + 2) if alloc["next"] is None else alloc["next"] + 1
        return alloc["next"]

    end_frame = shot.frame_end + 1
    stats = {"objs": 0, "layers": 0, "keys": 0, "filled": 0, "strips": 0}

    for ob in sorted((o for o in shot.objects if o.type == 'GREASEPENCIL'), key=lambda o: o.name):
        stats["objs"] += 1
        layers = list(ob.data.layers)
        stats["layers"] += len(layers)
        if alloc["next"] is not None:
            alloc["next"] += 1                 # une ligne vide entre deux objets
        for layer in layers:
            channel = prev.get((ob.name, layer.name))
            if channel is None:
                channel = new_channel()
            frames = []
            for fr in layer.frames:
                filled = frame_has_strokes(fr)
                frames.append((fr.frame_number, filled))
                stats["keys"] += 1
                stats["filled"] += 1 if filled else 0
            color = hex_to_linear(GP_LAYER_COLORS.get(layer.name, GP_DEFAULT_COLOR))
            for start, end, filled in gp_segments(frames, end_frame):
                if not filled and not SHOW_EMPTY_DRAWINGS:
                    continue
                strip = coll.new_effect(f"{GP_STRIP_PREFIX}{ob.name}|{layer.name}|{start}",
                                        'COLOR', channel, start, length=end - start)
                strip.color = color
                strip.lock = False           # éditable : voir "Apply GP Strip Timing"
                strip.mute = not filled      # clé vide : strip atténué
                stats["strips"] += 1
    return stats


# --------------------------------- Opérateurs --------------------------

class SHOTBOARD_OT_enter_shot(Operator):
    bl_idname = "shotboard.enter_shot"
    bl_label = "Enter Shot"
    bl_description = ("Open the shot of the selected scene strip: the sequencer shows the shot's own "
                      "strips and the active scene switches to it (also: double-click on the strip)")

    from_keymap: BoolProperty(default=False, options={'HIDDEN', 'SKIP_SAVE'})

    @classmethod
    def poll(cls, context):
        return sequencer_scene(context).sequence_editor is not None

    def execute(self, context):
        edit = sequencer_scene(context)
        strip = pick_scene_strip(edit, strict=self.from_keymap)
        if strip is None:
            if self.from_keymap:
                return {'PASS_THROUGH'}
            n = len(scene_strips_of(edit))
            hint = ("the sequencer already shows a shot: use Back" if n == 0
                    else "select one or put the playhead over it")
            self.report({'WARNING'}, f"No scene strip to open in '{edit.name}' ({n} found): {hint}")
            return {'CANCELLED'}
        shot = strip.scene
        if shot == edit:
            return {'CANCELLED'}

        shot[ORIGIN_SCENE_KEY] = edit.name
        shot[ORIGIN_STRIP_KEY] = strip.name
        frame = edit_to_shot_frame(edit.frame_current, strip.frame_start, shot.frame_start, shot.frame_end)

        try:
            sync_image_planes(shot)      # plans pour les images ajoutées avec les outils natifs
        except Exception as e:
            self.report({'WARNING'}, f"Image planes: {e}")
        try:
            apply_gp_timing(shot)        # d'abord, les modifications faites sur les strips GP
            refresh_gp_strips(shot)      # puis reconstruction (crée aussi le séquenceur du shot)
        except Exception as e:
            self.report({'WARNING'}, f"GP strips: {e}")
        context.window.scene = shot      # le viewport affiche le shot
        shot.frame_current = frame
        if not set_sequencer_scene(context, shot):   # le séquenceur affiche le shot
            self.report({'INFO'}, "This Blender version has no separate sequencer scene")
        center_sequencer_view(context)               # vue centrée sur le curseur du shot
        return {'FINISHED'}


class SHOTBOARD_OT_back_to_edit(Operator):
    bl_idname = "shotboard.back_to_edit"
    bl_label = "Back to Edit"
    bl_description = "Make the sequencer show the editing scene again (playhead on this shot)"

    def execute(self, context):
        shot = sequencer_scene(context)
        edit, strip = find_edit_for(shot)
        if edit is None:
            self.report({'INFO'}, f"The sequencer already shows '{shot.name}' (no scene strip uses it)")
            return {'CANCELLED'}
        try:
            sync_image_planes(shot)      # avant de quitter : plans pour les images ajoutées nativement
        except Exception as e:
            self.report({'WARNING'}, f"Image planes: {e}")
        frame = shot_to_edit_frame(shot.frame_current, shot.frame_start, strip.frame_start,
                                   strip.frame_final_start, strip.frame_final_end)
        set_sequencer_scene(context, edit)
        edit.frame_current = frame
        center_sequencer_view(context)               # vue centrée sur le curseur du montage
        return {'FINISHED'}


class SHOTBOARD_OT_import_images(Operator, ImportHelper):
    bl_idname = "shotboard.import_images"
    bl_label = "Import Images into Shot"
    bl_description = "Add images as timed strips (IMG_xx) and reference planes in this shot"

    files: CollectionProperty(type=OperatorFileListElement, options={'HIDDEN', 'SKIP_SAVE'})
    directory: StringProperty(subtype='DIR_PATH')
    filter_image: BoolProperty(default=True, options={'HIDDEN', 'SKIP_SAVE'})
    filter_folder: BoolProperty(default=True, options={'HIDDEN', 'SKIP_SAVE'})
    duration: IntProperty(name="Duration", description="Frames per image", default=24, min=1)
    opacity: FloatProperty(name="Opacity", default=1.0, min=0.0, max=1.0)
    at_playhead: BoolProperty(name="Start at Playhead",
                              description="Otherwise: after the last image of the shot", default=False)

    @classmethod
    def poll(cls, context):
        return context.scene is not None and context.scene.camera is not None

    def execute(self, context):
        shot = context.scene
        if shot.camera is None or shot.camera.type != 'CAMERA':
            self.report({'ERROR'}, "The shot needs a camera")
            return {'CANCELLED'}
        names = sorted(f.name for f in self.files) if self.files else []
        paths = [os.path.join(self.directory, n) for n in names] or \
                ([self.filepath] if os.path.isfile(self.filepath) else [])
        if not paths:
            self.report({'WARNING'}, "No image selected")
            return {'CANCELLED'}

        imgs = [s for s in all_strips(shot) if s.type == 'IMAGE' and not s.name.startswith(GP_STRIP_PREFIX)]
        start = shot.frame_current if self.at_playhead else \
            (max(int(s.frame_final_end) for s in imgs) if imgs else shot.frame_start)
        index = next_image_index(shot)
        channel = free_channel_above(shot)   # canal vide au-dessus : aucun strip n'est déplacé

        added = 0
        for path in paths:
            try:
                start = add_image_to_shot(shot, path, index, start, self.duration, self.opacity, channel)
                index += 1
                added += 1
            except Exception as e:
                self.report({'ERROR'}, f"{os.path.basename(path)}: {e}")
        if added:
            shot.frame_end = max(shot.frame_end, start - 1)
            if not any(st.name.startswith(GP_STRIP_PREFIX) for st in all_strips(shot)):
                try:                          # première fois seulement : sinon les strips GP restent intacts
                    refresh_gp_strips(shot)
                except Exception as e:
                    self.report({'WARNING'}, f"GP strips: {e}")
            seq = sequencer_scene(context)
            if seq != shot:                   # on "entre" dans le shot pour voir les strips IMG
                if ORIGIN_SCENE_KEY not in shot:
                    edit, strip = find_edit_for(shot)
                    if edit is None:
                        edit = seq
                    shot[ORIGIN_SCENE_KEY] = edit.name
                    if strip is not None:
                        shot[ORIGIN_STRIP_KEY] = strip.name
                set_sequencer_scene(context, shot)
        if added:
            set_viewports_flat_texture(context)
            redraw_all(context)
        self.report({'INFO'}, f"{added} image(s) added")
        return {'FINISHED'}


class SHOTBOARD_OT_import_videos(Operator, ImportHelper):
    bl_idname = "shotboard.import_videos"
    bl_label = "Import Videos into Shot"
    bl_description = "Add videos as movie strips (VID_xx) with a matching animated reference plane"

    files: CollectionProperty(type=OperatorFileListElement, options={'HIDDEN', 'SKIP_SAVE'})
    directory: StringProperty(subtype='DIR_PATH')
    filter_movie: BoolProperty(default=True, options={'HIDDEN', 'SKIP_SAVE'})
    filter_folder: BoolProperty(default=True, options={'HIDDEN', 'SKIP_SAVE'})
    opacity: FloatProperty(name="Opacity", default=1.0, min=0.0, max=1.0)
    at_playhead: BoolProperty(name="Start at Playhead",
                              description="Otherwise: after the last image/video of the shot", default=False)

    @classmethod
    def poll(cls, context):
        return context.scene is not None and context.scene.camera is not None

    def execute(self, context):
        shot = context.scene
        if shot.camera is None or shot.camera.type != 'CAMERA':
            self.report({'ERROR'}, "The shot needs a camera")
            return {'CANCELLED'}
        names = sorted(f.name for f in self.files) if self.files else []
        paths = [os.path.join(self.directory, n) for n in names] or \
                ([self.filepath] if os.path.isfile(self.filepath) else [])
        videos = [p for p in paths if os.path.splitext(p)[1].lower() in VIDEO_EXTS]
        if not videos:
            self.report({'WARNING'}, "No video selected")
            return {'CANCELLED'}

        se = shot.sequence_editor_create()
        shot.render.use_sequencer = False
        vids = [s for s in managed_strips(shot) if s.type == 'MOVIE']
        start = shot.frame_current if self.at_playhead else \
            (max(int(s.frame_final_end) for s in vids) if vids else shot.frame_start)
        index = next_video_index(shot)
        channel = free_channel_above(shot)

        added, skipped = 0, []
        for path in videos:
            name = f"{VID_PREFIX}{index:02d}"
            try:
                strip = strip_collection(se).new_movie(name, path, channel, start)
                start = int(strip.frame_final_end)
                index += 1
                added += 1
            except Exception as e:
                skipped.append(f"{os.path.basename(path)} ({e})")
        if added:
            try:
                st = sync_image_planes(shot)          # plans de référence (texture animée)
            except Exception as e:
                st = None
                self.report({'WARNING'}, f"Plane sync will retry: {e}")
            if st is None or st["created"] < added:   # métadonnées vidéo parfois différées
                bpy.app.timers.register(lambda n=shot.name: _retry_planes(n, 4), first_interval=0.5)
            shot.frame_end = max(shot.frame_end, start - 1)
            seq = sequencer_scene(context)
            if seq != shot:
                if ORIGIN_SCENE_KEY not in shot:
                    edit, strip = find_edit_for(shot)
                    if edit is None:
                        edit = seq
                    shot[ORIGIN_SCENE_KEY] = edit.name
                    if strip is not None:
                        shot[ORIGIN_STRIP_KEY] = strip.name
                set_sequencer_scene(context, shot)
            set_viewports_flat_texture(context)
        redraw_all(context)
        msg = f"{added} video(s) added"
        if st is not None:
            msg += f", {st['created']} plane(s) created"
        if skipped:
            msg += " - skipped: " + "; ".join(skipped[:3])
        self.report({'INFO'} if added and st is not None else {'WARNING'}, msg)
        return {'FINISHED'} if added else {'CANCELLED'}


def sync_planes_message(shot, st):
    msg = (f"'{shot.name}': {st['images']} image/video strip(s), {st['ok']} already had a plane, "
           f"{st['created']} plane(s) created")
    if st['retargeted']:
        msg += f", {st['retargeted']} plane(s) repaired (scene copy)"
    if st['orphans']:
        msg += f", {st['orphans']} unused plane(s) removed"
    if st['kept']:
        msg += f", {st['kept']} modified plane(s) kept and hidden (their strip is gone)"
    if st.get('errors'):
        msg += " - errors: " + "; ".join(st['errors'][:3])
    if st['names']:
        msg += f" ({'; '.join(st['names'])})"
    return msg + f" - {st['in_scene']} reference plane(s) in the scene"


class SHOTBOARD_OT_sync_image_planes(Operator):
    bl_idname = "shotboard.sync_image_planes"
    bl_label = "Sync Image Planes"
    bl_description = ("Create a plane for every image strip that has none; never destroys a plane "
                      "you moved or scaled (done automatically when the strips change)")

    def execute(self, context):
        shot = current_shot(context)
        if shot.camera is None:
            self.report({'WARNING'}, f"'{shot.name}' has no camera: not a shot?")
            return {'CANCELLED'}
        try:
            st = sync_image_planes(shot)
        except Exception as e:
            self.report({'ERROR'}, f"{shot.name}: {e}")
            return {'CANCELLED'}
        redraw_all(context)
        self.report({'INFO'}, sync_planes_message(shot, st))
        return {'FINISHED'}


class SHOTBOARD_OT_refresh_gp_strips(Operator):
    bl_idname = "shotboard.refresh_gp_strips"
    bl_label = "Refresh GP Strips"
    bl_description = "Rebuild the symbolic color strips showing Grease Pencil drawings"

    def execute(self, context):
        shot = target_shot(context)
        st = refresh_gp_strips(shot)
        msg = (f"{st['strips']} GP strip(s) in '{shot.name}' ({st['objs']} GP object(s), "
               f"{st['layers']} layer(s), {st['keys']} key(s), {st['filled']} with strokes)")
        if st['objs'] == 0:
            msg += " - no Grease Pencil object in this scene"
        if sequencer_scene(context) != shot:
            msg += " - the sequencer shows another scene: use Enter to see them"
        self.report({'INFO'} if st['strips'] else {'WARNING'}, msg)
        return {'FINISHED'}


def apply_gp_timing(shot):
    """Déplace les clés GP d'après les strips GP édités. Retourne (nb_clés_déplacées, problèmes)."""
    groups = {}
    for st in all_strips(shot):
        if not st.name.startswith(GP_STRIP_PREFIX):
            continue
        parts = st.name[len(GP_STRIP_PREFIX):].rsplit('|', 2)
        if len(parts) != 3:
            continue
        try:
            old = int(parts[2])
        except ValueError:
            continue
        groups.setdefault((parts[0], parts[1]), []).append(
            (old, int(round(st.frame_final_start)), int(round(st.frame_final_end))))

    moved, problems = 0, []
    OFFSET = 500000      # déplacement en deux temps pour éviter les collisions
    for (obn, ln), strips in groups.items():
        ob = shot.objects.get(obn)
        layer = ob.data.layers.get(ln) if ob is not None and ob.type == 'GREASEPENCIL' else None
        if layer is None:
            continue
        keys = [f.frame_number for f in layer.frames]
        moves, conflicts = plan_key_moves(keys, strips)
        if conflicts:
            problems.append(f"{ob.name}/{ln}: two keys on frame {conflicts[0]}")
            continue
        try:
            for old in moves:
                layer.frames.move(old, old + OFFSET)
            for old, new in moves.items():
                layer.frames.move(old + OFFSET, new)
            moved += len(moves)
        except Exception as e:
            problems.append(f"{ob.name}/{ln}: {e}")
    return moved, problems


class SHOTBOARD_OT_apply_gp_timing(Operator):
    bl_idname = "shotboard.apply_gp_timing"
    bl_label = "Apply GP Strip Timing"
    bl_description = ("Move the Grease Pencil keys to match the GP strips you moved or resized "
                      "(strip start = key, right edge = next key)")

    def execute(self, context):
        shot = target_shot(context)
        moved, problems = apply_gp_timing(shot)
        refresh_gp_strips(shot)
        msg = f"{moved} GP key(s) moved"
        if problems:
            msg += " - " + "; ".join(problems[:3])
        self.report({'WARNING'} if problems else {'INFO'}, msg)
        return {'FINISHED'}


class SHOTBOARD_OT_sync_shot(Operator):
    bl_idname = "shotboard.sync_shot"
    bl_label = "Sync Shot"
    bl_description = ("Sync the whole shot: reference planes with image strips (never destroys a plane "
                      "you moved), and Grease Pencil keys with GP strips (strip edits are applied first)")

    def execute(self, context):
        shot = current_shot(context)
        if shot.camera is None:
            self.report({'WARNING'}, f"'{shot.name}' has no camera: not a shot?")
            return {'CANCELLED'}
        lines, problems = [], []
        try:
            lines.append(sync_planes_message(shot, sync_image_planes(shot)))
        except Exception as e:
            self.report({'ERROR'}, f"Image planes: {e}")
            return {'CANCELLED'}
        if any(o.type == 'GREASEPENCIL' for o in shot.objects):
            try:
                moved, problems = apply_gp_timing(shot)
                st = refresh_gp_strips(shot)
                lines.append(f"GP: {moved} key(s) moved, {st['strips']} strip(s)")
            except Exception as e:
                problems.append(str(e))
        ghosts = clean_ghost_strips(sequencer_scene(context))
        if shot != sequencer_scene(context):
            ghosts += clean_ghost_strips(shot)
        if ghosts:
            lines.append(f"{len(ghosts)} ghost strip(s) removed: {', '.join(ghosts[:5])}")
        redraw_all(context)
        msg = " | ".join(lines + problems[:3])
        self.report({'WARNING'} if problems else {'INFO'}, msg)
        return {'FINISHED'}


class SHOTBOARD_OT_strip_from_selection(Operator):
    bl_idname = "shotboard.strip_from_selection"
    bl_label = "Strip from Selection"
    bl_description = ("Create an image strip for each selected object that shows an image (a plane or "
                      "an image empty). The object becomes a reference plane driven by its strip")

    duration: IntProperty(name="Duration", description="Frames per image", default=24, min=1)

    @classmethod
    def poll(cls, context):
        return current_shot(context).camera is not None

    def execute(self, context):
        shot = current_shot(context)
        cam_obj = shot.camera
        selected = [o for o in context.view_layer.objects
                    if o.select_get() and o != cam_obj and o.type in {'MESH', 'EMPTY'}]
        if not selected:
            self.report({'WARNING'}, "Select a plane or an image empty in the outliner or the viewport")
            return {'CANCELLED'}

        imgs = managed_strips(shot)
        start = max(int(s.frame_final_end) for s in imgs) if imgs else shot.frame_start
        channel = free_channel_above(shot)
        index = next_plane_index(shot)
        se = shot.sequence_editor_create()
        shot.render.use_sequencer = False

        done, skipped = [], []
        for ob in sorted(selected, key=lambda o: o.name):
            if plane_driver_targets(ob):
                skipped.append(f"{ob.name} (already driven)")
                continue
            image = image_of_object(ob)
            if image is None:
                skipped.append(f"{ob.name} (no image)")
                continue
            path = bpy.path.abspath(image.filepath)
            if not os.path.isfile(path):
                skipped.append(f"{ob.name} (image file not found / packed)")
                continue
            try:
                strip = strip_collection(se).new_image(f"{IMG_PREFIX}{index:02d}", path, channel, start)
                strip.frame_final_duration = self.duration
                old_name = ob.name
                adopt_object_as_plane(shot, ob, index, strip)
                done.append(f"{old_name} -> {ob.name}")
                start = int(strip.frame_final_end)
                index += 1
            except Exception as e:
                skipped.append(f"{ob.name} ({e})")
        if done:
            shot.frame_end = max(shot.frame_end, start - 1)
            seq = sequencer_scene(context)
            if seq != shot:
                set_sequencer_scene(context, shot)
        redraw_all(context)
        msg = f"{len(done)} strip(s) created"
        if done:
            msg += ": " + "; ".join(done)
        if skipped:
            msg += " - skipped: " + "; ".join(skipped)
        self.report({'INFO'} if done else {'WARNING'}, msg)
        return {'FINISHED'} if done else {'CANCELLED'}


class SHOTBOARD_OT_fit_length(Operator):
    bl_idname = "shotboard.fit_length"
    bl_label = "Fit Shot Length"
    bl_description = ("Set the shot length to the end of its last image and update the duration of its "
                      "strip in the edit. The rest of the edit is not moved")

    def execute(self, context):
        shot = current_shot(context)
        imgs = managed_strips(shot)
        if not imgs:
            self.report({'WARNING'}, "No image or video strip in this shot")
            return {'CANCELLED'}
        shot.frame_end = max(int(s.frame_final_end) for s in imgs) - 1
        new_dur = shot.frame_end - shot.frame_start + 1

        note = ""
        edit, strip = find_edit_for(shot)
        if strip is not None and int(strip.frame_final_duration) != new_dur:
            old_end = int(strip.frame_final_end)
            delta = new_dur - int(strip.frame_final_duration)
            channel = strip.channel
            if FIT_RIPPLE and delta:                   # option : décaler la suite du montage
                others = [s for s in all_strips(edit) if s != strip and s.frame_final_start >= old_end]
                others.sort(key=lambda s: s.frame_final_start, reverse=delta > 0)
                if delta < 0:
                    strip.frame_final_duration = new_dur
                for s in others:
                    s.frame_start = s.frame_start + delta
                if delta > 0:
                    strip.frame_final_duration = new_dur
            else:
                strip.frame_final_duration = new_dur   # seule la durée du strip change
            if strip.channel != channel:
                note = f" - the strip moved to channel {strip.channel} (overlap with another strip)"
        try:
            refresh_gp_strips(shot)
        except Exception:
            pass
        self.report({'INFO'}, f"Shot length: {new_dur} frames{note}")
        return {'FINISHED'}


# ------------------------------------ UI -------------------------------

class SHOTBOARD_PT_panel(Panel):
    bl_label = "Shotboard"
    bl_space_type = 'SEQUENCE_EDITOR'
    bl_region_type = 'UI'
    bl_category = "Shotboard"

    def draw(self, context):
        layout = self.layout
        scene = context.scene
        layout.label(text=f"Viewport: {scene.name}", icon='SCENE_DATA')
        layout.label(text=f"Sequencer: {sequencer_scene(context).name}", icon='SEQUENCE')
        layout.label(text="Enter / Back: header buttons or double-click")

        col = layout.column(align=True)
        col.operator("shotboard.import_images", icon='IMAGE_DATA')
        col.operator("shotboard.import_videos", icon='FILE_MOVIE')
        col.operator("shotboard.strip_from_selection", icon='OUTLINER_OB_IMAGE')
        col.operator("shotboard.sync_shot", icon='FILE_REFRESH')
        col.operator("shotboard.fit_length", icon='TIME')


def header_draw(self, context):
    row = self.layout.row(align=True)
    row.operator("shotboard.enter_shot", text="Enter", icon='SCENE')
    row.operator("shotboard.back_to_edit", text="Back", icon='LOOP_BACK')


# ------------------------- Synchronisation automatique -----------------

_last_sig = {}          # scène -> signature des strips image
_timer_pending = set()  # scènes dont la synchronisation est planifiée


def _run_auto_sync(scene_name):
    _timer_pending.discard(scene_name)
    shot = bpy.data.scenes.get(scene_name)
    if shot is None:
        return None
    if _is_playing():                 # pas d'écriture de données pendant la lecture
        return 0.5
    try:
        st = sync_image_planes(shot)
        if st["created"] or st["orphans"] or st["retargeted"] or st["kept"]:
            redraw_all(bpy.context)
    except Exception as e:
        print(f"[Shotboard] auto-sync {scene_name}: {e}")
    return None


def _retry_planes(scene_name, attempts=4):
    """Retente la création des plans vidéo : les métadonnées d'un fichier vidéo ne sont pas
    toujours disponibles immédiatement après la création du strip."""
    sc = bpy.data.scenes.get(scene_name)
    if sc is not None and not _is_playing():
        try:
            st = sync_image_planes(sc)
            if st["created"] or st["orphans"] or st["retargeted"] or st["kept"]:
                redraw_all(bpy.context)
                return None
        except Exception as e:
            print(f"[Shotboard] retry planes {scene_name}: {e}")
    return 0.7 if attempts > 1 else None


@persistent
def _on_depsgraph_update(scene, depsgraph=None):
    """Détecte les changements de strips image/vidéo (plans créés/supprimés via une minuterie)
    et synchronise sélection/mute/frame immédiatement (sync_ui est signature-protégée)."""
    try:
        if bpy.context.window is None or _is_playing():   # lecture : ne rien écrire
            return
        seq = getattr(bpy.context, "sequencer_scene", None) or scene
        if seq is not None and seq.camera is not None and seq.sequence_editor is not None:
            if AUTO_SYNC_IMAGE_PLANES:
                sig = tuple(sorted(s.name for s in managed_strips(seq)))
                if _last_sig.get(seq.name) != sig:
                    _last_sig[seq.name] = sig
                    if seq.name not in _timer_pending:
                        _timer_pending.add(seq.name)
                        bpy.app.timers.register(lambda n=seq.name: _run_auto_sync(n),
                                                first_interval=0.3)
        if AUTO_SELECT_PLANES or SYNC_MUTE:
            for sc in {scene, seq}:
                if sc is not None and sc.camera is not None and sc.sequence_editor is not None:
                    sync_ui(sc)
    except Exception:
        pass


@persistent
def _on_load(*args):
    _last_sig.clear()
    _timer_pending.clear()
    _ui_sig.clear()
    _deferred.clear()
    _debug_seen.clear()
    global _hover_hit
    _hover_hit = None


# --------- Synchronisation strip <-> plan (sélection, mute, frame) ------

FALLBACK_INTERVAL = 0.15   # léger : signature-compares + survol du curseur
DEBUG = True               # édition de test : erreurs de synchro affichées dans la console
_ui_sig = {}            # scène -> dernier état appliqué (plans, strips, frame)
_deferred = set()       # scènes dont la synchronisation est planifiée (msgbus)
_msgbus_owner = None
_hover_hit = None       # (scène, strip) survolés au tick précédent (stabilité du survol)
_debug_seen = set()


def _debug_exc(where, e):
    """Affiche une erreur de synchro une seule fois (console : Window > Toggle System Console)."""
    if not DEBUG:
        return
    key = (where, repr(e))
    if key in _debug_seen:
        return
    _debug_seen.add(key)
    print(f"[Shotboard] {where}: {e!r}")
    import traceback
    traceback.print_exc()


def active_sequencer_scene():
    ctx = bpy.context
    seq = getattr(ctx, "sequencer_scene", None)
    if seq is None:
        seq = getattr(getattr(ctx, "workspace", None), "sequencer_scene", None)
    return seq or ctx.scene


def shot_view_layers(shot):
    return list(shot.view_layers) or [bpy.context.view_layer]


def apply_strip_to_plane_selection(shot, sel_names):
    """Sélectionne (et déverrouille) les plans des strips sélectionnés ; les autres plans
    sont désélectionnés et reverrouillés (on ne les attrape pas en dessinant). On ne touche
    pas au reste de la sélection (autres objets, autres types de strips).
    Le plan du strip actif devient l'objet actif : ses clés/drivers apparaissent dans le
    dope sheet."""
    planes = reference_planes(shot)
    target = [pl for pl in planes
              if {n for _, n in plane_driver_targets(pl)} & sel_names]
    active_name = None
    try:
        if shot.sequence_editor.active_strip is not None:
            active_name = shot.sequence_editor.active_strip.name
    except Exception:
        pass
    active = next((pl for pl in target
                   if active_name and active_name in {n for _, n in plane_driver_targets(pl)}),
                  target[0] if target else None)
    for vl in shot_view_layers(shot):
        for pl in planes:
            if pl in target:
                pl.hide_select = False
                pl.select_set(True, view_layer=vl)
            else:
                if pl.select_get(view_layer=vl):
                    pl.select_set(False, view_layer=vl)
                pl.hide_select = True
        if active is not None:
            vl.objects.active = active


def apply_plane_to_strip_selection(shot, sel_planes):
    """Sélectionne dans le séquenceur les strips des plans sélectionnés et fait du strip
    du plan actif le strip actif (dans les deux sens, l'actif suit l'actif)."""
    se = shot.sequence_editor
    if se is None:
        return
    strips = managed_strips(shot)
    targets = {n for pl in sel_planes for _, n in plane_driver_targets(pl)}
    active = None
    for vl in shot_view_layers(shot):
        if vl.objects.active is not None and vl.objects.active in sel_planes:
            active = vl.objects.active
            break
    active_names = {n for _, n in plane_driver_targets(active)} if active is not None else set()
    active_name = (next((s.name for s in strips if s.name in active_names), None)
                   or next((s.name for s in strips if s.name in targets), None))
    for s in strips:
        s.select = s.name in targets
    if active_name:
        try:
            se.active_strip = next(s for s in strips if s.name == active_name)
        except Exception:
            pass


HIDE_PROP = "sb_hide_viewport"   # masquage manuel mémorisé sur le plan (le mute n'est pas touché)


def sync_ui(shot):
    """Synchronisation événementielle de la scène `shot` (ne fait rien si rien n'a changé) :
    - sélection : strips du séquenceur <-> plans de référence (dans les deux sens) ; le plan
      du strip actif devient objet actif (clés/drivers visibles dans le dope sheet)
    - mute du strip -> œil du plan, élément par élément, dans le viewport uniquement :
      H (mute) masque le plan de CE strip, Alt+H le démasque. La synchro n'écrit JAMAIS
      le mute : la logique de montage/rendu des strips reste celle de Blender.
    - œil masqué/affiché à la main -> mémorisé sur le plan (sb_hide_viewport), par élément
    - œil effectif = masquage manuel OU mute OU frame hors du strip
    Ne touche jamais au rendu : hide_render reste piloté par la frame seule.
    Pendant la lecture : seule la visibilité (œil) suit la frame — aucune autre écriture,
    pour ne pas ralentir le playback."""
    se = shot.sequence_editor
    if shot.camera is None or se is None:
        _ui_sig.pop(shot.name, None)
        return False
    strips = managed_strips(shot)
    planes = reference_planes(shot)
    if not strips and not planes:
        _ui_sig.pop(shot.name, None)
        return False

    vl = shot.view_layers[0] if shot.view_layers else bpy.context.view_layer

    def manual_hidden(pl):
        try:
            return bool(pl.get(HIDE_PROP, False))
        except Exception:
            return False

    def plane_state():
        return tuple(sorted((pl.name, bool(pl.hide_get(view_layer=vl)), manual_hidden(pl),
                             bool(pl.select_get(view_layer=vl)))
                            for pl in planes))

    def strip_state():
        return tuple(sorted((s.name, bool(s.select), bool(s.mute)) for s in strips))

    frame = int(shot.frame_current)
    cur = (plane_state(), strip_state(), frame)
    last = _ui_sig.get(shot.name)
    if last == cur:
        return False

    last_planes = {n: (he, hb, s) for n, he, hb, s in last[0]} if last else {}
    last_strips = {n: (s, m) for n, s, m in last[1]} if last else {}
    sel_strips_before = {n for n, (s, _m) in last_strips.items() if s}
    sel_planes_before = {n for n, (_he, _hb, s) in last_planes.items() if s}
    sel_strips_now = {n for n, s, _m in cur[1] if s}
    sel_planes_now = {n for n, _he, _hb, s in cur[0] if s}

    strips_by_name = {s.name: s for s in strips}
    strip_to_plane = {}
    for pl in planes:
        for _, n in plane_driver_targets(pl):
            strip_to_plane.setdefault(n, pl)

    playing = _is_playing()
    changed = False
    if not playing and AUTO_SELECT_PLANES and bpy.context.mode == 'OBJECT':  # ne perturbe pas le dessin
        try:
            if sel_strips_now != sel_strips_before:
                apply_strip_to_plane_selection(shot, sel_strips_now)
                changed = True
            elif sel_planes_now != sel_planes_before:
                apply_plane_to_strip_selection(
                    shot, [pl for pl in planes if pl.name in sel_planes_now])
                changed = True
        except Exception as e:
            _debug_exc("sync_ui.selection", e)

    if SYNC_MUTE:
        frame_changed = last is not None and frame != last[2]

        def set_eye(pl, hidden):
            """Uniquement l'œil de l'outliner (mute in the viewport) ; ni le moniteur
            (hide_viewport) ni le mute du strip ne sont écrits."""
            for v in shot_view_layers(shot):
                try:
                    pl.hide_set(bool(hidden), view_layer=v)
                except Exception as e:
                    _debug_exc("sync_ui.hide_set", e)

        first = last is None     # premier passage (installation, ouverture) : appliquer l'état
                                 # voulu, ne JAMAIS interpréter l'œil actuel comme manuel
        for name, _sel, mute in cur[1]:
            pl = strip_to_plane.get(name)
            if pl is None:
                continue
            strip = strips_by_name[name]
            in_range = strip.frame_final_start <= frame < strip.frame_final_end
            want = bool(manual_hidden(pl) or mute or not in_range)
            he = pl.hide_get(view_layer=vl)
            if playing:                                       # lecture : visibilité seule
                if frame_changed and he != want:
                    set_eye(pl, want)
                    changed = True
                continue
            if not first and he != last_planes.get(pl.name, (None, None, None))[0]:
                pl[HIDE_PROP] = bool(he)                      # masquage manuel mémorisé
                changed = True
            elif first or mute != last_strips.get(name, (None, None))[1] or frame_changed:
                if he != want:                                # mute (H/Alt+H), frame ou init
                    set_eye(pl, want)
                    changed = True

    _ui_sig[shot.name] = (plane_state(), strip_state(), frame)
    if changed and not playing:
        redraw_all(bpy.context)
    return changed


def _deferred_sync(scene_name):
    _deferred.discard(scene_name)
    try:
        if _is_playing():
            return None
        sc = bpy.data.scenes.get(scene_name)
        if sc is not None and sc.camera is not None and sc.sequence_editor is not None:
            sync_ui(sc)
    except Exception:
        pass
    return None


def _on_msgbus(*args):
    """Notification msgbus (sélection ou mute d'un strip) : synchronisation différée d'un tick
    (on ne modifie pas les données pendant la notification)."""
    try:
        seq = active_sequencer_scene()
        name = seq.name if seq is not None else None
        if name and name not in _deferred:
            _deferred.add(name)
            bpy.app.timers.register(lambda n=name: _deferred_sync(n), first_interval=0.0)
    except Exception:
        pass


def _subscribe_msgbus():
    global _msgbus_owner
    try:
        owner = object()
        strip_type = getattr(bpy.types, "Strip", None) or getattr(bpy.types, "Sequence", None)
        if strip_type is not None:
            for prop in ("select", "mute"):
                bpy.msgbus.subscribe_rna(key=(strip_type, prop),
                                         owner=owner, args=(), notify=_on_msgbus)
        _msgbus_owner = owner
    except Exception as e:
        _msgbus_owner = None
        _debug_exc("msgbus.subscribe", e)


def _unsubscribe_msgbus():
    global _msgbus_owner
    if _msgbus_owner is not None:
        try:
            bpy.msgbus.clear_by_owner(_msgbus_owner)
        except Exception:
            pass
        _msgbus_owner = None


def _strip_under_mouse(seq):
    """Strip géré sous le curseur dans la timeline d'un séquenceur de la fenêtre active,
    ou None (y compris curseur hors séquenceur, sur l'aperçu ou sur une zone vide)."""
    win = bpy.context.window
    if win is None or len(getattr(win, "modal_operators", [])) > 0:   # pas pendant un drag
        return None
    strips = managed_strips(seq)
    if not strips:
        return None
    mx, my = win.mouse_x, win.mouse_y
    for area in win.screen.areas:
        if area.type != 'SEQUENCE_EDITOR':
            continue
        if getattr(area.spaces.active, "view_type", None) == 'PREVIEW':
            continue            # la zone affiche l'aperçu, pas la timeline
        if not (area.x <= mx < area.x + area.width and area.y <= my < area.y + area.height):
            continue
        region = next((r for r in area.regions if r.type == 'WINDOW'), None)
        if region is None or not (region.x <= mx < region.x + region.width
                                  and region.y <= my < region.y + region.height):
            return None
        try:
            x, y = region.view2d.region_to_view(mx - region.x, my - region.y)
        except Exception:
            return None
        frame = int(x)
        cand = [s for s in strips if s.frame_final_start <= frame < s.frame_final_end]
        for ch in (int(y) + 1, int(y), int(round(y))):
            s = next((st for st in cand if st.channel == ch), None)
            if s is not None:
                return s
        return None
    return None


def _hover_sync(seq):
    """Sélectionne (sans rien désélectionner) le strip géré sous le curseur, stable depuis
    le tick précédent, et en fait le strip actif : sync_ui (appelé juste après) active son
    plan, dont les clés/drivers apparaissent aussitôt dans le dope sheet."""
    global _hover_hit
    strip = _strip_under_mouse(seq)
    if strip is None:
        _hover_hit = None
        return
    key = (seq.name, strip.name)
    if _hover_hit != key:         # stable 2 ticks : pas d'écriture pendant le balayage
        _hover_hit = key
        return
    if not strip.select:
        strip.select = True
    try:
        if seq.sequence_editor.active_strip != strip:
            seq.sequence_editor.active_strip = strip
    except Exception as e:
        _debug_exc("hover.active_strip", e)


def _poll_ui_fallback():
    """Boucle légère : survol du curseur (sélection immédiate du strip survolé) + filet de
    sécurité au cas où msgbus ou depsgraph ne signaleraient pas un changement ; sync_ui
    compare une signature et ne modifie rien si rien n'a bougé."""
    try:
        if bpy.context.window is not None and not _is_playing():
            seq = active_sequencer_scene()
            if seq is not None and seq.camera is not None and seq.sequence_editor is not None:
                if AUTO_SELECT_PLANES and bpy.context.mode == 'OBJECT':
                    _hover_sync(seq)
                sync_ui(seq)
    except Exception:
        pass
    return FALLBACK_INTERVAL


# --------------------------------- Enregistrement ----------------------

classes = (
    SHOTBOARD_OT_enter_shot,
    SHOTBOARD_OT_back_to_edit,
    SHOTBOARD_OT_import_images,
    SHOTBOARD_OT_import_videos,
    SHOTBOARD_OT_sync_image_planes,
    SHOTBOARD_OT_refresh_gp_strips,
    SHOTBOARD_OT_apply_gp_timing,
    SHOTBOARD_OT_sync_shot,
    SHOTBOARD_OT_strip_from_selection,
    SHOTBOARD_OT_fit_length,
    SHOTBOARD_PT_panel,
)
_keymaps = []


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    try:
        bpy.types.SEQUENCER_HT_header.append(header_draw)
    except Exception:
        pass
    for lst, fn in ((bpy.app.handlers.depsgraph_update_post, _on_depsgraph_update),
                    (bpy.app.handlers.load_post, _on_load)):
        if fn not in lst:
            lst.append(fn)
    _subscribe_msgbus()
    if not bpy.app.timers.is_registered(_poll_ui_fallback):
        bpy.app.timers.register(_poll_ui_fallback, first_interval=1.0, persistent=True)
    kc = bpy.context.window_manager.keyconfigs.addon
    if kc:
        km = kc.keymaps.new(name="Sequencer", space_type='SEQUENCE_EDITOR')
        kmi = km.keymap_items.new("shotboard.enter_shot", 'LEFTMOUSE', 'DOUBLE_CLICK')
        kmi.properties.from_keymap = True
        _keymaps.append((km, kmi))


def unregister():
    for km, kmi in _keymaps:
        try:
            km.keymap_items.remove(kmi)
        except Exception:
            pass
    _keymaps.clear()
    try:
        if bpy.app.timers.is_registered(_poll_ui_fallback):
            bpy.app.timers.unregister(_poll_ui_fallback)
    except Exception:
        pass
    _unsubscribe_msgbus()
    for lst, fn in ((bpy.app.handlers.depsgraph_update_post, _on_depsgraph_update),
                    (bpy.app.handlers.load_post, _on_load)):
        if fn in lst:
            lst.remove(fn)
    try:
        bpy.types.SEQUENCER_HT_header.remove(header_draw)
    except Exception:
        pass
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)
