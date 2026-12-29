# SPDX-License-Identifier: GPL-3.0-or-later
bl_info = {
    "name": "Kimodo Bridge",
    "author": "OpenAI Codex",
    "version": (0, 5, 0),
    "blender": (4, 0, 0),
    "location": "View3D > Sidebar > Kimodo",
    "description": "Generate Kimodo text-to-motion BVH files and import them into Blender.",
    "category": "Animation",
}

import os
import importlib.util
import math
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path

import bpy
from mathutils import Matrix, Quaternion, Vector
from bpy.props import BoolProperty, FloatProperty, PointerProperty, StringProperty


ROOT = Path(os.environ.get("KIMODO_BRIDGE_ROOT", r"E:\AI\Nvidia Kimodo")).expanduser().resolve()
REPO = ROOT / "kimodo"
PYTHON_EXE = ROOT / "conda_envs" / "kimodo" / "python.exe"
HF_CACHE = ROOT / "hf_cache"
DEFAULT_OUTPUT = ROOT / "outputs" / "blender_addon"
LOG_PATH = ROOT / "logs" / "blender_addon.log"
DEFAULT_PROMPT = "A person walks forward slowly, turns right, waves with one hand, then stops."
MODEL_NAME = "kimodo-soma-rp"
KIMODO_DEMO_URL = "http://127.0.0.1:7860"
LAUNCH_DEMO_SCRIPT = ROOT / "launch_demo.ps1"
SIMPLE_RETARGET_DIR = ROOT / "third_party" / "Simple-Retarget-Tool-Blender-main"
SIMPLE_RETARGET_SCRIPT = SIMPLE_RETARGET_DIR / "Simple_Retarget_Tool.py"
SIMPLE_RETARGET_PRESET = ROOT / "blender_addon" / "kimodo_simple_retarget_preset.txt"

PROMPT_PRESETS = {
    "Simple Walk": "A person walks forward slowly, turns right, waves with one hand, then stops.",
    "Combat Dodge": (
        "A fighter stands ready, steps forward cautiously, suddenly dodges left, ducks under an imaginary attack, "
        "rolls to the side, springs back up, and raises both hands in a defensive stance."
    ),
    "Injured Limp": (
        "An injured person limps forward slowly, favoring one leg, pauses to hold their side, takes a few uneven "
        "steps, looks around tiredly, then stops and lowers their head."
    ),
    "Sneak / Crouch": (
        "A person crouches low and sneaks forward carefully, moving quietly with bent knees, looks over one shoulder, "
        "pauses, then creeps to the right while keeping their body low."
    ),
    "Zombie Motion": (
        "A zombie staggers forward with stiff arms, drags one foot, sways from side to side, reaches forward slowly, "
        "then lurches ahead with an unsteady stumble."
    ),
    "Heavy Carry": (
        "A worker carries an imaginary heavy box with both hands while walking forward slowly, struggles with the "
        "weight, shifts it to rebalance, turns carefully, then squats down and sets it on the ground."
    ),
}

_RUNNING_PROCESS = None
_DEMO_PROCESS = None
GENERATED_ACTION_NAME = "Kimodo_Retargeted_Action"
BAKED_ACTION_NAME = "Kimodo_Baked_Action"
TORSO_CANONICALS = {"spine", "chest", "neck", "head"}
MIXAMO_SAFE_SKIP_CANONICALS = {"hips", "spine", "chest", "neck", "head"}
RETARGET_CONSTRAINT_NAMES = {
    "CopyLoc SMPTarget",
    "CopyRot SMPTarget",
    "TranformLoc SMPTarget",
    "TranformRot SMPTarget",
    "Kimodo_Mixamo_Copy_Rotation",
    "Kimodo_Rokoko_Copy_Rotation",
    "Kimodo_Rokoko_Copy_Location",
}
ROKOKO_HELPER_ID = "_KIMODO_ROKOKO_HELPER"

HUMANOID_BONE_ALIASES = {
    "hips": ("hips", "pelvis", "root", "hip", "mixamorig:hips", "mixamorig_hips", "soma_hips"),
    "spine": ("spine", "spine1", "spine_01", "mixamorig:spine"),
    "chest": ("chest", "spine2", "spine_02", "upperchest", "mixamorig:spine1", "mixamorig:spine2"),
    "neck": ("neck", "neck1", "mixamorig:neck"),
    "head": ("head", "mixamorig:head"),
    "left_shoulder": ("leftshoulder", "lshoulder", "shoulder_l", "left_shoulder", "mixamorig:leftshoulder"),
    "right_shoulder": ("rightshoulder", "rshoulder", "shoulder_r", "right_shoulder", "mixamorig:rightshoulder"),
    "left_upper_arm": ("leftarm", "leftupperarm", "upperarm_l", "arm_l", "lupperarm", "mixamorig:leftarm"),
    "right_upper_arm": ("rightarm", "rightupperarm", "upperarm_r", "arm_r", "rupperarm", "mixamorig:rightarm"),
    "left_lower_arm": ("leftforearm", "leftlowerarm", "forearm_l", "lowerarm_l", "mixamorig:leftforearm"),
    "right_lower_arm": ("rightforearm", "rightlowerarm", "forearm_r", "lowerarm_r", "mixamorig:rightforearm"),
    "left_hand": ("lefthand", "hand_l", "lhand", "mixamorig:lefthand"),
    "right_hand": ("righthand", "hand_r", "rhand", "mixamorig:righthand"),
    "left_upper_leg": ("leftupleg", "leftupperleg", "thigh_l", "upleg_l", "mixamorig:leftupleg"),
    "right_upper_leg": ("rightupleg", "rightupperleg", "thigh_r", "upleg_r", "mixamorig:rightupleg"),
    "left_lower_leg": ("leftleg", "leftlowerleg", "shin_l", "calf_l", "leg_l", "mixamorig:leftleg"),
    "right_lower_leg": ("rightleg", "rightlowerleg", "shin_r", "calf_r", "leg_r", "mixamorig:rightleg"),
    "left_foot": ("leftfoot", "foot_l", "lfoot", "mixamorig:leftfoot"),
    "right_foot": ("rightfoot", "foot_r", "rfoot", "mixamorig:rightfoot"),
    "left_toe": ("lefttoe", "lefttoebase", "toe_l", "toebase_l", "mixamorig:lefttoebase"),
    "right_toe": ("righttoe", "righttoebase", "toe_r", "toebase_r", "mixamorig:righttoebase"),
}

_ALIAS_TO_CANONICAL = {}
for _canonical, _aliases in HUMANOID_BONE_ALIASES.items():
    for _alias in _aliases:
        _ALIAS_TO_CANONICAL[_alias] = _canonical


def _scene_props(context):
    return context.scene.kimodo_bridge


def _set_status(context, message):
    _scene_props(context).status = message


def _append_log(message):
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("a", encoding="utf-8") as log_file:
        log_file.write(message.rstrip() + "\n")


def _safe_output_dir(raw_path):
    output_dir = Path(bpy.path.abspath(raw_path)).resolve()
    root = ROOT.resolve()
    try:
        output_dir.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"Output folder must stay inside {root}") from exc
    return output_dir


def _kimodo_environment():
    env = os.environ.copy()
    env["HF_HOME"] = str(HF_CACHE)
    env["TRANSFORMERS_CACHE"] = str(HF_CACHE)
    env["HF_HUB_CACHE"] = str(HF_CACHE)
    env["HF_HUB_DISABLE_XET"] = "1"
    env["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"
    env["XDG_CACHE_HOME"] = str(HF_CACHE)
    env["TEXT_ENCODER_DEVICE"] = "cpu"
    env["KIMODO_OUTPUT_DIR"] = str(DEFAULT_OUTPUT)
    env["PIP_CACHE_DIR"] = str(ROOT / "pip_cache")
    env["TMP"] = str(ROOT / "tmp")
    env["TEMP"] = str(ROOT / "tmp")
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _check_kimodo_demo_online(timeout=2.0):
    try:
        request = urllib.request.Request(KIMODO_DEMO_URL, headers={"User-Agent": "KimodoBridge/1.0"})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status < 500, f"HTTP {response.status}"
    except urllib.error.HTTPError as exc:
        return exc.code < 500, f"HTTP {exc.code}"
    except Exception as exc:
        return False, str(exc)


def _load_simple_retarget_module():
    if not SIMPLE_RETARGET_SCRIPT.exists():
        raise FileNotFoundError(f"Missing Simple Retarget Tool: {SIMPLE_RETARGET_SCRIPT}")
    spec = importlib.util.spec_from_file_location("kimodo_simple_retarget_tool", SIMPLE_RETARGET_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _new_output_stem(output_dir):
    stamp = time.strftime("%Y%m%d_%H%M%S")
    return output_dir / f"kimodo_blender_{stamp}"


def _latest_bvh(output_dir):
    files = list(Path(output_dir).glob("*.bvh"))
    if not files:
        return None
    return max(files, key=lambda path: path.stat().st_mtime)


def _import_bvh_into_scene(bvh_path, import_scale=0.01):
    import_stamp = time.time()
    before = set(bpy.context.scene.objects)
    try:
        bpy.ops.import_anim.bvh(
            filepath=str(bvh_path),
            global_scale=float(import_scale),
            frame_start=1,
            rotate_mode="NATIVE",
        )
    except TypeError:
        bpy.ops.import_anim.bvh(
            filepath=str(bvh_path),
            frame_start=1,
            rotate_mode="NATIVE",
        )

    imported = [obj for obj in bpy.context.scene.objects if obj not in before]
    for obj in imported:
        obj.location = (0.0, 0.0, 0.0)
        if obj.type == "ARMATURE":
            obj.name = "Kimodo_Generated_Motion"
            obj.data.name = "Kimodo_Generated_Motion_Data"
            if "kimodo_bridge_import_time" not in obj:
                obj.scale = (float(import_scale), float(import_scale), float(import_scale))
            obj["kimodo_bridge_import_time"] = import_stamp
            obj["kimodo_bridge_bvh_path"] = str(bvh_path)
            obj["kimodo_bridge_import_scale"] = float(import_scale)
    return imported


def _is_kimodo_armature(obj):
    if obj is None or obj.type != "ARMATURE":
        return False
    lowered = obj.name.lower()
    return "kimodo" in lowered or "generated_motion" in lowered


def _validate_source_target(context, source, target):
    if source is None or source.type != "ARMATURE":
        _set_status(context, "Source armature missing")
        return False
    if target is None or target.type != "ARMATURE":
        _set_status(context, "Target armature missing")
        return False
    if source == target:
        _set_status(context, "Invalid setup: source and target are the same")
        return False
    if _is_kimodo_armature(target):
        _set_status(context, "Invalid target: select your Mixamo character rig")
        return False
    return True


def _armature_world_bounds(obj):
    if obj is None or obj.type != "ARMATURE" or not obj.pose.bones:
        return None
    points = [(obj.matrix_world @ bone.head) for bone in obj.pose.bones]
    points.extend((obj.matrix_world @ bone.tail) for bone in obj.pose.bones)
    min_v = Vector((min(p.x for p in points), min(p.y for p in points), min(p.z for p in points)))
    max_v = Vector((max(p.x for p in points), max(p.y for p in points), max(p.z for p in points)))
    return min_v, max_v


def _armature_height(obj):
    bounds = _armature_world_bounds(obj)
    if bounds is None:
        return 0.0
    min_v, max_v = bounds
    return max(0.0, max_v.z - min_v.z)


def _root_bone_name(armature):
    _, canonical = _bone_lookup(armature)
    return canonical.get("hips") or canonical.get("root") or (armature.pose.bones[0].name if armature.pose.bones else "")


def _root_world_location(armature):
    root_name = _root_bone_name(armature)
    bone = armature.pose.bones.get(root_name) if root_name else None
    if bone is None:
        return armature.matrix_world.translation.copy()
    return armature.matrix_world @ bone.head


def _scale_compensation(source, target):
    source_height = _armature_height(source)
    target_height = _armature_height(target)
    if source_height <= 0.0 or target_height <= 0.0:
        return 1.0, source_height, target_height
    return target_height / source_height, source_height, target_height


def _related_meshes_for_armature(armature):
    meshes = []
    for obj in bpy.context.scene.objects:
        if obj.type != "MESH":
            continue
        uses_armature = obj.parent == armature
        for modifier in obj.modifiers:
            if modifier.type == "ARMATURE" and modifier.object == armature:
                uses_armature = True
                break
        if uses_armature:
            meshes.append(obj)
    return meshes


def _object_transform_summary(obj):
    rot = tuple(round(value, 4) for value in obj.rotation_euler)
    scale = tuple(round(value, 4) for value in obj.scale)
    return f"{obj.name}: rotation={rot}, scale={scale}"


def _clear_retarget_constraints(armature):
    removed = 0
    for bone in armature.pose.bones:
        for constraint in list(bone.constraints):
            if constraint.name in RETARGET_CONSTRAINT_NAMES or constraint.name.startswith("Kimodo_Mixamo_"):
                bone.constraints.remove(constraint)
                removed += 1
    return removed


def _set_active(obj):
    obj.select_set(True)
    obj.hide_set(False)
    bpy.context.view_layer.objects.active = obj


def _vec_roll_to_mat3(vec, roll):
    target = Vector((0.0, 0.1, 0.0))
    normal = vec.normalized()
    axis = target.cross(normal)
    if axis.dot(axis) > 0.0000000001:
        axis.normalize()
        theta = target.angle(normal)
        base = Matrix.Rotation(theta, 3, axis)
    else:
        updown = 1 if target.dot(normal) > 0 else -1
        base = Matrix.Scale(updown, 3)
        base[2][2] = 1.0
    return Matrix.Rotation(roll, 3, normal) @ base


def _mat3_to_vec_roll(mat):
    vecmat = _vec_roll_to_mat3(mat.col[1], 0)
    rollmat = vecmat.inverted() @ mat
    return math.atan2(rollmat[0][2], rollmat[2][2])


def _read_action_frame_range(armature):
    action = armature.animation_data.action if armature.animation_data else None
    if not action:
        return bpy.context.scene.frame_start, bpy.context.scene.frame_end
    start, end = action.frame_range
    return int(start), int(end)


def _normalize_bone_name(name):
    lowered = name.rsplit(":", 1)[-1].lower().replace("mixamorig_", "")
    return "".join(ch for ch in lowered if ch.isalnum())


def _canonical_bone_name(name):
    normalized = _normalize_bone_name(name)
    if normalized in _ALIAS_TO_CANONICAL:
        return _ALIAS_TO_CANONICAL[normalized]
    for canonical, aliases in HUMANOID_BONE_ALIASES.items():
        if normalized == _normalize_bone_name(canonical):
            return canonical
        if normalized in {_normalize_bone_name(alias) for alias in aliases}:
            return canonical
    return normalized


def _bone_lookup(armature):
    exact = {}
    canonical = {}
    for bone in armature.pose.bones:
        normalized = _normalize_bone_name(bone.name)
        exact[normalized] = bone.name
        canonical.setdefault(_canonical_bone_name(bone.name), bone.name)
    return exact, canonical


def _build_bone_mapping(source, target, core_body_only=True):
    source_exact, source_canonical = _bone_lookup(source)
    target_exact, target_canonical = _bone_lookup(target)
    mapped = []
    used_targets = set()
    mapped_canonicals = set()
    allowed_canonicals = set(HUMANOID_BONE_ALIASES) if core_body_only else None

    for normalized, source_name in source_exact.items():
        target_name = target_exact.get(normalized)
        canonical = _canonical_bone_name(source_name)
        if allowed_canonicals is not None and canonical not in allowed_canonicals:
            continue
        if target_name and target_name not in used_targets:
            mapped.append((canonical, source_name, target_name))
            used_targets.add(target_name)
            mapped_canonicals.add(canonical)

    for canonical, source_name in source_canonical.items():
        if allowed_canonicals is not None and canonical not in allowed_canonicals:
            continue
        target_name = target_canonical.get(canonical)
        if target_name and target_name not in used_targets:
            mapped.append((canonical, source_name, target_name))
            used_targets.add(target_name)
            mapped_canonicals.add(canonical)

    missing = sorted(
        canonical
        for canonical, source_name in source_canonical.items()
        if canonical in HUMANOID_BONE_ALIASES and canonical not in mapped_canonicals
    )
    return mapped, missing


def _find_latest_kimodo_armature():
    armatures = [obj for obj in bpy.context.scene.objects if obj.type == "ARMATURE"]
    tagged = [obj for obj in armatures if "kimodo_bridge_import_time" in obj]
    if tagged:
        return max(tagged, key=lambda obj: float(obj.get("kimodo_bridge_import_time", 0.0)))

    named = [
        obj
        for obj in armatures
        if "kimodo_generated_motion" in obj.name.lower() or "kimodo" in obj.name.lower()
    ]
    if named:
        return named[-1]
    return None


def _source_frame_range(source):
    action = source.animation_data.action if source.animation_data else None
    if action:
        start, end = action.frame_range
        return int(start), int(end)
    return bpy.context.scene.frame_start, bpy.context.scene.frame_end


def _reset_target_pose(target, mapped):
    for _, _, target_bone_name in mapped:
        bone = target.pose.bones.get(target_bone_name)
        if bone is None:
            continue
        bone.location = (0.0, 0.0, 0.0)
        bone.rotation_mode = "QUATERNION"
        bone.rotation_quaternion = Quaternion((1.0, 0.0, 0.0, 0.0))
        bone.scale = (1.0, 1.0, 1.0)


def _reset_all_pose_bones(armature):
    for bone in armature.pose.bones:
        bone.location = (0.0, 0.0, 0.0)
        bone.rotation_mode = "QUATERNION"
        bone.rotation_quaternion = Quaternion((1.0, 0.0, 0.0, 0.0))
        bone.scale = (1.0, 1.0, 1.0)


def _first_frame_quaternion_offsets(armature, frame):
    offsets = {}
    bpy.context.scene.frame_set(frame)
    for bone in armature.pose.bones:
        offsets[bone.name] = bone.matrix_basis.to_quaternion().inverted()
    return offsets


def _apply_source_first_frame_correction(armature, offsets, frame_start, frame_end):
    action = armature.animation_data.action if armature.animation_data else None
    if action is None:
        return 0
    corrected = 0
    original_frame = bpy.context.scene.frame_current
    for frame in range(frame_start, frame_end + 1):
        bpy.context.scene.frame_set(frame)
        for bone in armature.pose.bones:
            offset = offsets.get(bone.name)
            if offset is None:
                continue
            bone.rotation_mode = "QUATERNION"
            bone.rotation_quaternion = offset @ bone.matrix_basis.to_quaternion()
            bone.keyframe_insert(data_path="rotation_quaternion", frame=frame)
            corrected += 1
    bpy.context.scene.frame_set(original_frame)
    return corrected


def _source_rest_delta(source_bone):
    source_rest = source_bone.bone.matrix_local
    return source_rest.inverted_safe() @ source_bone.matrix


def _apply_rest_pose_delta(source_bone, target_bone, rotation_strength=1.0):
    source_delta = _source_rest_delta(source_bone)
    strength = max(0.0, min(1.0, float(rotation_strength)))
    identity = Quaternion((1.0, 0.0, 0.0, 0.0))
    damped_rotation = identity.slerp(source_delta.to_quaternion(), strength)
    target_bone.rotation_mode = "QUATERNION"
    target_bone.rotation_quaternion = damped_rotation


def _apply_direction_delta(source_bone, target_bone, rotation_strength=1.0):
    rest_direction = source_bone.bone.tail_local - source_bone.bone.head_local
    pose_direction = source_bone.tail - source_bone.head
    if rest_direction.length < 0.0001 or pose_direction.length < 0.0001:
        return
    strength = max(0.0, min(1.0, float(rotation_strength)))
    delta = rest_direction.normalized().rotation_difference(pose_direction.normalized())
    identity = Quaternion((1.0, 0.0, 0.0, 0.0))
    damped_rotation = identity.slerp(delta, strength)
    target_bone.rotation_mode = "QUATERNION"
    target_bone.rotation_quaternion = damped_rotation


def _insert_rotation_key(target_bone, frame):
    target_bone.rotation_mode = "QUATERNION"
    target_bone.keyframe_insert(data_path="rotation_quaternion", frame=frame)


class KimodoBridgeProperties(bpy.types.PropertyGroup):
    prompt: StringProperty(
        name="Prompt",
        description="Text prompt for Kimodo motion generation",
        default=DEFAULT_PROMPT,
    )
    output_folder: StringProperty(
        name="Output Folder",
        description="Folder where Kimodo Bridge writes NPZ, BVH, and logs",
        default=str(DEFAULT_OUTPUT),
        subtype="DIR_PATH",
    )
    status: StringProperty(
        name="Status",
        default="Idle",
    )
    kimodo_demo_status: StringProperty(
        name="Kimodo Demo Status",
        default="Unknown",
    )
    kimodo_demo_status_detail: StringProperty(
        name="Kimodo Demo Status Detail",
        default=KIMODO_DEMO_URL,
    )
    is_running: BoolProperty(
        name="Generation Running",
        default=False,
    )
    last_bvh: StringProperty(
        name="Last BVH",
        default="",
    )
    bvh_import_scale: FloatProperty(
        name="BVH Import Scale",
        description="Scale applied when importing Kimodo BVH files",
        default=0.01,
        min=0.001,
        max=1.0,
    )
    source_armature: PointerProperty(
        name="Source Armature",
        description="Kimodo BVH source armature",
        type=bpy.types.Object,
    )
    target_armature: PointerProperty(
        name="Target Armature",
        description="Character rig that receives the retargeted action",
        type=bpy.types.Object,
    )
    full_rotation_retarget: BoolProperty(name="Full Rotation Retarget",description="Preserve complete joint rotations using Standard T-pose offsets",default=True)
    full_rotation_duplicate: BoolProperty(name="Retarget On Duplicate",description="Keep the original character untouched and animate a separate copy",default=True)
    only_rotation_retarget: BoolProperty(
        name="Only Rotation Retarget",
        description="Copy bone rotations only, avoiding location changes except optional root motion",
        default=True,
    )
    copy_root_motion: BoolProperty(
        name="Copy Root Motion",
        description="Copy source hips/root location movement onto the target hips/root bone",
        default=False,
    )
    rest_pose_aware_retarget: BoolProperty(
        name="Rest Pose Aware Retarget",
        description="Apply source motion as a rest-pose-relative delta on the target rig",
        default=True,
    )
    core_body_only_retarget: BoolProperty(
        name="Core Body Only Retarget",
        description="Map only the main humanoid body bones for a safer first pass",
        default=True,
    )
    retarget_rotation_strength: FloatProperty(
        name="Rotation Strength",
        description="Blend strength for copied rotations; lower values reduce broken poses on mismatched rigs",
        default=0.35,
        min=0.0,
        max=1.0,
    )
    keep_hips_upright: BoolProperty(
        name="Keep Hips Upright",
        description="Use reduced hips/root rotation, preventing the whole target from tipping sideways",
        default=True,
    )
    hip_motion_strength: FloatProperty(
        name="Hip Rotation Strength",
        description="Reduced local hips rotation amount. Leave at 0 for mismatched rigs.",
        default=0.0,
        min=0.0,
        max=1.0,
    )
    pelvis_bob_strength: FloatProperty(
        name="Pelvis Bob Strength",
        description="Copy a small vertical pelvis offset without rotating the hips/root",
        default=0.08,
        min=0.0,
        max=1.0,
    )
    lock_torso_upright: BoolProperty(
        name="Lock Torso Upright",
        description="Skip spine, chest, neck, and head rotation for safer mismatched character rigs",
        default=True,
    )
    direction_based_retarget: BoolProperty(
        name="Direction Based Retarget",
        description="Use source bone direction changes instead of raw source rotations for mismatched rigs",
        default=True,
    )
    retarget_scale_compensation: BoolProperty(
        name="Retarget Scale Compensation",
        description="Scale copied root motion by target/source armature height ratio",
        default=True,
    )
    root_motion_strength: FloatProperty(
        name="Root Motion Strength",
        description="Strength of copied root motion, from none to full",
        default=0.0,
        min=0.0,
        max=1.0,
    )


class KIMODO_OT_generate_animation(bpy.types.Operator):
    bl_idname = "kimodo.generate_animation"
    bl_label = "Generate From Prompt"
    bl_description = "Generate a Kimodo BVH animation from the current prompt"

    _timer = None
    _process = None
    _log_file = None
    _output_stem = None
    _output_dir = None

    def execute(self, context):
        global _RUNNING_PROCESS

        props = _scene_props(context)
        if _RUNNING_PROCESS is not None and _RUNNING_PROCESS.poll() is None:
            _set_status(context, "Generating animation...")
            return {"CANCELLED"}

        if not PYTHON_EXE.exists():
            _set_status(context, f"Missing Python env: {PYTHON_EXE}")
            return {"CANCELLED"}
        if not REPO.exists():
            _set_status(context, f"Missing Kimodo repo: {REPO}")
            return {"CANCELLED"}

        try:
            output_dir = _safe_output_dir(props.output_folder)
        except ValueError as exc:
            _set_status(context, str(exc))
            return {"CANCELLED"}

        output_dir.mkdir(parents=True, exist_ok=True)
        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        (ROOT / "tmp").mkdir(parents=True, exist_ok=True)
        output_stem = _new_output_stem(output_dir)

        command = [
            str(PYTHON_EXE),
            "-m",
            "kimodo.scripts.generate",
            props.prompt.strip() or DEFAULT_PROMPT,
            "--model",
            MODEL_NAME,
            "--duration",
            "2.0",
            "--num_samples",
            "1",
            "--diffusion_steps",
            "4",
            "--no-postprocess",
            "--bvh",
            "--bvh_standard_tpose",
            "--output",
            str(output_stem),
            "--seed",
            "7",
        ]

        try:
            self._log_file = LOG_PATH.open("a", encoding="utf-8")
            self._log_file.write("\n=== Kimodo Bridge generation started ===\n")
            self._log_file.write(time.strftime("%Y-%m-%d %H:%M:%S") + "\n")
            self._log_file.write("Output stem: " + str(output_stem) + "\n")
            self._log_file.flush()

            self._process = subprocess.Popen(
                command,
                cwd=str(REPO),
                env=_kimodo_environment(),
                stdout=self._log_file,
                stderr=subprocess.STDOUT,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        except Exception as exc:
            if self._log_file:
                self._log_file.write(f"Failed to start Kimodo: {exc}\n")
                self._log_file.close()
            _set_status(context, f"Failed to start Kimodo: {exc}")
            return {"CANCELLED"}

        _RUNNING_PROCESS = self._process
        self._output_stem = output_stem
        self._output_dir = output_dir
        props.is_running = True
        props.last_bvh = ""
        _set_status(context, "Generating animation...")

        self._timer = context.window_manager.event_timer_add(1.0, window=context.window)
        context.window_manager.modal_handler_add(self)
        return {"RUNNING_MODAL"}

    def modal(self, context, event):
        global _RUNNING_PROCESS

        if event.type != "TIMER":
            return {"PASS_THROUGH"}

        if self._process is None or self._process.poll() is None:
            return {"PASS_THROUGH"}

        return_code = self._process.returncode
        if self._timer is not None:
            context.window_manager.event_timer_remove(self._timer)

        if self._log_file:
            self._log_file.write(f"Kimodo exited with code {return_code}\n")
            self._log_file.close()

        props = _scene_props(context)
        props.is_running = False
        _RUNNING_PROCESS = None

        bvh_path = Path(str(self._output_stem) + ".bvh")
        npz_path = Path(str(self._output_stem) + ".npz")
        if return_code == 0 and bvh_path.exists():
            props.last_bvh = str(bvh_path)
            try:
                imported = _import_bvh_into_scene(bvh_path, props.bvh_import_scale)
            except Exception as exc:
                _set_status(context, f"BVH found, but import failed: {exc}")
            else:
                imported_armatures = [obj for obj in imported if obj.type == "ARMATURE"]
                if imported_armatures:
                    props.source_armature = imported_armatures[0]
                if imported:
                    _set_status(context, f"BVH imported with scale {props.bvh_import_scale:g}")
                else:
                    _set_status(context, f"Generation complete - BVH found: {bvh_path.name}")
        elif return_code == 0:
            _set_status(context, f"No BVH found. See {LOG_PATH}")
        else:
            extra = ""
            if npz_path.exists():
                extra = " NPZ was created, but BVH failed."
            _set_status(context, f"Generation failed.{extra} See {LOG_PATH}")

        return {"FINISHED"}

    def cancel(self, context):
        if self._timer is not None:
            context.window_manager.event_timer_remove(self._timer)
        if self._log_file:
            self._log_file.close()


class KIMODO_OT_import_latest_bvh(bpy.types.Operator):
    bl_idname = "kimodo.import_latest_bvh"
    bl_label = "Import Latest BVH"
    bl_description = "Import the newest Kimodo BVH from the output folder"

    def execute(self, context):
        props = _scene_props(context)
        try:
            output_dir = _safe_output_dir(props.output_folder)
        except ValueError as exc:
            _set_status(context, str(exc))
            return {"CANCELLED"}

        bvh_path = _latest_bvh(output_dir)
        if bvh_path is None:
            _set_status(context, "No BVH found")
            return {"CANCELLED"}

        try:
            imported = _import_bvh_into_scene(bvh_path, props.bvh_import_scale)
        except Exception as exc:
            _set_status(context, f"BVH import failed: {exc}")
            return {"CANCELLED"}

        props.last_bvh = str(bvh_path)
        imported_armatures = [obj for obj in imported if obj.type == "ARMATURE"]
        if imported_armatures:
            props.source_armature = imported_armatures[0]
        if imported:
            _set_status(context, f"BVH imported with scale {props.bvh_import_scale:g}")
        else:
            _set_status(context, f"BVH found, but no new object appeared: {bvh_path.name}")
        return {"FINISHED"}


class KIMODO_OT_set_prompt_preset(bpy.types.Operator):
    bl_idname = "kimodo.set_prompt_preset"
    bl_label = "Set Prompt Preset"
    bl_description = "Fill the animation prompt with a preset"

    preset_name: StringProperty(default="")

    def execute(self, context):
        props = _scene_props(context)
        prompt = PROMPT_PRESETS.get(self.preset_name)
        if prompt is None:
            _set_status(context, "Idle")
            return {"CANCELLED"}
        props.prompt = prompt
        _set_status(context, "Idle")
        return {"FINISHED"}


class KIMODO_OT_set_import_scale_preset(bpy.types.Operator):
    bl_idname = "kimodo.set_import_scale_preset"
    bl_label = "Set BVH Import Scale"
    bl_description = "Set the BVH import scale preset"

    scale_value: FloatProperty(default=0.01, min=0.001, max=1.0)

    def execute(self, context):
        props = _scene_props(context)
        props.bvh_import_scale = self.scale_value
        _set_status(context, f"BVH Import Scale set to {self.scale_value:g}")
        return {"FINISHED"}


class KIMODO_OT_check_demo_status(bpy.types.Operator):
    bl_idname = "kimodo.check_demo_status"
    bl_label = "Check Kimodo Status"
    bl_description = "Check whether the local Kimodo demo is reachable at 127.0.0.1:7860"

    def execute(self, context):
        props = _scene_props(context)
        online, detail = _check_kimodo_demo_online()
        props.kimodo_demo_status = "Online" if online else "Offline"
        props.kimodo_demo_status_detail = detail
        _set_status(context, f"Kimodo demo {props.kimodo_demo_status.lower()}")
        _append_log("\n=== Kimodo Bridge demo status check ===")
        _append_log(time.strftime("%Y-%m-%d %H:%M:%S"))
        _append_log(f"URL: {KIMODO_DEMO_URL}")
        _append_log(f"Status: {props.kimodo_demo_status}")
        _append_log(f"Detail: {detail}")
        return {"FINISHED"}


class KIMODO_OT_start_demo(bpy.types.Operator):
    bl_idname = "kimodo.start_demo"
    bl_label = "Start Kimodo Demo"
    bl_description = "Start the local Kimodo demo using launch_demo.ps1 if it is not already online"

    def execute(self, context):
        global _DEMO_PROCESS

        props = _scene_props(context)
        online, detail = _check_kimodo_demo_online(timeout=1.0)
        if online:
            props.kimodo_demo_status = "Online"
            props.kimodo_demo_status_detail = detail
            _set_status(context, "Kimodo demo already online")
            return {"FINISHED"}

        if _DEMO_PROCESS is not None and _DEMO_PROCESS.poll() is None:
            props.kimodo_demo_status = "Starting"
            props.kimodo_demo_status_detail = "Launch process is already running"
            _set_status(context, "Kimodo demo starting...")
            return {"FINISHED"}

        if not LAUNCH_DEMO_SCRIPT.exists():
            props.kimodo_demo_status = "Offline"
            props.kimodo_demo_status_detail = f"Missing {LAUNCH_DEMO_SCRIPT}"
            _set_status(context, "Kimodo launch script missing")
            return {"CANCELLED"}

        LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        _append_log("\n=== Kimodo Bridge demo launch requested ===")
        _append_log(time.strftime("%Y-%m-%d %H:%M:%S"))
        _append_log(f"Script: {LAUNCH_DEMO_SCRIPT}")
        _append_log(f"URL: {KIMODO_DEMO_URL}")

        try:
            log_file = LOG_PATH.open("a", encoding="utf-8")
            command = [
                "powershell.exe",
                "-NoProfile",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(LAUNCH_DEMO_SCRIPT),
            ]
            _DEMO_PROCESS = subprocess.Popen(
                command,
                cwd=str(ROOT),
                env=_kimodo_environment(),
                stdout=log_file,
                stderr=subprocess.STDOUT,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            log_file.close()
        except Exception as exc:
            props.kimodo_demo_status = "Offline"
            props.kimodo_demo_status_detail = str(exc)
            _append_log(f"Demo launch failed: {exc}")
            _set_status(context, f"Demo launch failed: {exc}")
            return {"CANCELLED"}

        props.kimodo_demo_status = "Starting"
        props.kimodo_demo_status_detail = "Starting Kimodo demo. Click Check Kimodo Status in a moment."
        _set_status(context, "Kimodo demo starting...")
        return {"FINISHED"}


class KIMODO_OT_rescale_selected_kimodo_armature(bpy.types.Operator):
    bl_idname = "kimodo.rescale_selected_kimodo_armature"
    bl_label = "Rescale Selected Kimodo Armature"
    bl_description = "Apply the current BVH import scale to the selected Kimodo armature"

    def execute(self, context):
        selected = context.object
        props = _scene_props(context)
        if not _is_kimodo_armature(selected):
            _set_status(context, "Invalid selected armature")
            self.report({"WARNING"}, "Select a Kimodo/Generated_Motion armature.")
            return {"CANCELLED"}
        scale = float(props.bvh_import_scale)
        selected.scale = (scale, scale, scale)
        selected["kimodo_bridge_import_scale"] = scale
        _set_status(context, "Selected Kimodo armature rescaled")
        return {"FINISHED"}


class KIMODO_OT_use_selected_as_target(bpy.types.Operator):
    bl_idname = "kimodo.use_selected_as_target"
    bl_label = "Use Selected As Target"
    bl_description = "Use the selected armature as the retarget target"

    def execute(self, context):
        props = _scene_props(context)
        selected = context.object
        if selected is None or selected.type != "ARMATURE":
            _set_status(context, "Target armature missing")
            self.report({"WARNING"}, "Select a character armature first.")
            return {"CANCELLED"}
        if _is_kimodo_armature(selected):
            _set_status(context, "Invalid target: select your Mixamo character rig")
            self.report({"WARNING"}, "Select your Mixamo character rig, not the Kimodo BVH armature.")
            return {"CANCELLED"}
        props.target_armature = selected
        _set_status(context, "Retargeting ready")
        return {"FINISHED"}


class KIMODO_OT_auto_detect_source(bpy.types.Operator):
    bl_idname = "kimodo.auto_detect_source"
    bl_label = "Auto Detect Latest Kimodo Armature"
    bl_description = "Find the newest imported Kimodo BVH armature"

    def execute(self, context):
        props = _scene_props(context)
        source = _find_latest_kimodo_armature()
        if source is None:
            _set_status(context, "Source armature missing")
            return {"CANCELLED"}
        props.source_armature = source
        _set_status(context, "Retargeting ready")
        return {"FINISHED"}


class KIMODO_OT_clear_retarget_setup(bpy.types.Operator):
    bl_idname = "kimodo.clear_retarget_setup"
    bl_label = "Clear Retarget Setup"
    bl_description = "Clear source and target retarget armature fields"

    def execute(self, context):
        props = _scene_props(context)
        props.source_armature = None
        props.target_armature = None
        _set_status(context, "Idle")
        return {"FINISHED"}


class KIMODO_OT_preview_bone_mapping(bpy.types.Operator):
    bl_idname = "kimodo.preview_bone_mapping"
    bl_label = "Preview Bone Mapping"
    bl_description = "Log source-to-target bone mapping and missing bones"

    def execute(self, context):
        props = _scene_props(context)
        source = props.source_armature
        target = props.target_armature
        if not _validate_source_target(context, source, target):
            return {"CANCELLED"}
        mapped, missing_source = _build_bone_mapping(source, target, props.core_body_only_retarget)
        mapped_source = {source_name for _, source_name, _ in mapped}
        mapped_target = {target_name for _, _, target_name in mapped}
        missing_source_bones = [bone.name for bone in source.pose.bones if bone.name not in mapped_source]
        missing_target_bones = [bone.name for bone in target.pose.bones if bone.name not in mapped_target]

        _append_log("\n=== Kimodo Bridge bone mapping preview ===")
        _append_log(time.strftime("%Y-%m-%d %H:%M:%S"))
        _append_log(f"Source armature name: {source.name}")
        _append_log(f"Target armature name: {target.name}")
        _append_log(f"Core body only retarget: {props.core_body_only_retarget}")
        _append_log(f"Number of mapped bones: {len(mapped)}")
        for canonical, source_name, target_name in mapped:
            _append_log(f"  {canonical}: {source_name} -> {target_name}")
        _append_log(f"Missing source humanoid categories: {', '.join(missing_source) if missing_source else 'None'}")
        _append_log(f"Unmapped source bones: {', '.join(missing_source_bones) if missing_source_bones else 'None'}")
        _append_log(f"Unmapped target bones: {', '.join(missing_target_bones) if missing_target_bones else 'None'}")
        _set_status(context, "Bone mapping incomplete" if missing_source else "Retargeting ready")
        return {"FINISHED"}


class KIMODO_OT_align_source_to_target(bpy.types.Operator):
    bl_idname = "kimodo.align_source_to_target"
    bl_label = "Align Source To Target"
    bl_description = "Move the Kimodo source hips/root near the target hips/root and optionally match scale"

    def execute(self, context):
        props = _scene_props(context)
        source = props.source_armature
        target = props.target_armature
        if not _validate_source_target(context, source, target):
            return {"CANCELLED"}
        try:
            ratio, source_height, target_height = _scale_compensation(source, target)
            if props.retarget_scale_compensation and ratio > 0.0:
                source.scale = (source.scale.x * ratio, source.scale.y * ratio, source.scale.z * ratio)
            delta = _root_world_location(target) - _root_world_location(source)
            source.location = source.location + delta
            _append_log("\n=== Kimodo Bridge align source to target ===")
            _append_log(f"Source armature name: {source.name}")
            _append_log(f"Target armature name: {target.name}")
            _append_log(f"Source height: {source_height:.6f}")
            _append_log(f"Target height: {target_height:.6f}")
            _append_log(f"Applied scale factor: {ratio:.6f}")
            _set_status(context, "Source scale matched to target")
            return {"FINISHED"}
        except Exception as exc:
            _append_log(f"Scale match failed: {exc}")
            _set_status(context, "Scale match failed")
            return {"CANCELLED"}


class KIMODO_OT_match_source_scale_to_target(bpy.types.Operator):
    bl_idname = "kimodo.match_source_scale_to_target"
    bl_label = "Match Source Scale To Target"
    bl_description = "Scale the Kimodo source armature to match the target armature height"

    def execute(self, context):
        props = _scene_props(context)
        source = props.source_armature
        target = props.target_armature
        if not _validate_source_target(context, source, target):
            return {"CANCELLED"}
        ratio, source_height, target_height = _scale_compensation(source, target)
        if source_height <= 0.0 or target_height <= 0.0:
            _set_status(context, "Scale match failed")
            return {"CANCELLED"}
        source.scale = (source.scale.x * ratio, source.scale.y * ratio, source.scale.z * ratio)
        _append_log("\n=== Kimodo Bridge source scale match ===")
        _append_log(f"Source armature name: {source.name}")
        _append_log(f"Target armature name: {target.name}")
        _append_log(f"Source height: {source_height:.6f}")
        _append_log(f"Target height: {target_height:.6f}")
        _append_log(f"Applied scale factor: {ratio:.6f}")
        _set_status(context, "Source scale matched to target")
        return {"FINISHED"}


class KIMODO_OT_clear_target_animation(bpy.types.Operator):
    bl_idname = "kimodo.clear_target_animation"
    bl_label = "Clear Target Animation"
    bl_description = "Clear only Kimodo generated actions from the target armature"

    def execute(self, context):
        props = _scene_props(context)
        target = props.target_armature
        if target is None or target.type != "ARMATURE":
            _set_status(context, "Target armature missing")
            return {"CANCELLED"}
        if _is_kimodo_armature(target):
            _set_status(context, "Invalid target: select your Mixamo character rig")
            return {"CANCELLED"}
        if target.animation_data and target.animation_data.action and target.animation_data.action.name.startswith("Kimodo_"):
            target.animation_data.action = None
        _clear_retarget_constraints(target)
        _reset_all_pose_bones(target)
        for action in list(bpy.data.actions):
            if action.name.startswith(GENERATED_ACTION_NAME) or action.name.startswith(BAKED_ACTION_NAME):
                if action.users == 0:
                    bpy.data.actions.remove(action)
        _set_status(context, "Retargeting ready")
        return {"FINISHED"}


class KIMODO_OT_very_safe_retarget_settings(bpy.types.Operator):
    bl_idname = "kimodo.very_safe_retarget_settings"
    bl_label = "Very Safe Retarget Settings"
    bl_description = "Set conservative retarget options for mismatched character rigs"

    def execute(self, context):
        props = _scene_props(context)
        props.only_rotation_retarget = True
        props.copy_root_motion = False
        props.rest_pose_aware_retarget = True
        props.core_body_only_retarget = True
        props.keep_hips_upright = True
        props.hip_motion_strength = 0.0
        props.pelvis_bob_strength = 0.08
        props.lock_torso_upright = True
        props.direction_based_retarget = True
        props.retarget_scale_compensation = True
        props.root_motion_strength = 0.0
        props.retarget_rotation_strength = 0.2
        _set_status(context, "Very safe retarget settings applied")
        return {"FINISHED"}


class KIMODO_OT_apply_simple_retarget_tool(bpy.types.Operator):
    bl_idname = "kimodo.apply_simple_retarget_tool"
    bl_label = "Apply Simple Retarget (Not Mixamo)"
    bl_description = "Use the downloaded Simple Retarget Tool constraint retargeter with the current Kimodo mapping"

    def execute(self, context):
        props = _scene_props(context)
        source = props.source_armature
        target = props.target_armature
        if source is None or source.type != "ARMATURE":
            _set_status(context, "Source armature missing")
            return {"CANCELLED"}
        if target is None or target.type != "ARMATURE":
            _set_status(context, "Target armature missing")
            return {"CANCELLED"}

        try:
            module = _load_simple_retarget_module()
            mapped, missing = _build_bone_mapping(source, target, props.core_body_only_retarget)
            if not mapped:
                _set_status(context, "Bone mapping incomplete")
                return {"CANCELLED"}

            SIMPLE_RETARGET_PRESET.parent.mkdir(parents=True, exist_ok=True)
            with SIMPLE_RETARGET_PRESET.open("w", encoding="utf-8") as preset_file:
                preset_file.write("Kimodo Bridge preset for Blender Simple Retarget Tool\n")
                preset_file.write("https://github.com/cgvirus/Simple-Retarget-Tool-Blender\n")
                preset_file.write("Bone Links are in pair below. EDIT WITH CAUTION IF NEEDED!\n\n")
                for _, source_bone_name, target_bone_name in mapped:
                    preset_file.write(f"{target_bone_name}\n")
                    preset_file.write(f"{source_bone_name}\n")

            original_mode = context.object.mode if context.object else "OBJECT"
            if context.object and original_mode != "OBJECT":
                bpy.ops.object.mode_set(mode="OBJECT")
            bpy.ops.object.select_all(action="DESELECT")
            source.select_set(True)
            target.select_set(True)
            context.view_layer.objects.active = target
            bpy.ops.object.mode_set(mode="POSE")
            module.readPresetApply(context, str(SIMPLE_RETARGET_PRESET))
            bpy.ops.object.mode_set(mode="OBJECT")

            _append_log("\n=== Kimodo Bridge open-source retarget applied ===")
            _append_log(time.strftime("%Y-%m-%d %H:%M:%S"))
            _append_log("Tool: cgvirus/Simple-Retarget-Tool-Blender")
            _append_log(f"Preset: {SIMPLE_RETARGET_PRESET}")
            _append_log(f"Source armature name: {source.name}")
            _append_log(f"Target armature name: {target.name}")
            _append_log(f"Number of mapped bones: {len(mapped)}")
            _append_log(f"Missing bone names: {', '.join(missing) if missing else 'None'}")
            _set_status(context, "Open source retarget applied")
            return {"FINISHED"}
        except Exception as exc:
            _append_log("\n=== Kimodo Bridge open-source retarget failed ===")
            _append_log(time.strftime("%Y-%m-%d %H:%M:%S"))
            _append_log(str(exc))
            _set_status(context, f"Open source retarget failed: {exc}")
            try:
                bpy.ops.object.mode_set(mode="OBJECT")
            except Exception:
                pass
            return {"CANCELLED"}


class KIMODO_OT_apply_mixamo_constraint_retarget(bpy.types.Operator):
    bl_idname = "kimodo.apply_mixamo_constraint_retarget"
    bl_label = "Apply Mixamo Constraint Retarget"
    bl_description = "Apply safer local rotation constraints for Mixamo rigs, skipping root and torso world rotation"

    def execute(self, context):
        props = _scene_props(context)
        source = props.source_armature
        target = props.target_armature
        if not _validate_source_target(context, source, target):
            return {"CANCELLED"}

        try:
            if context.object and context.object.mode != "OBJECT":
                bpy.ops.object.mode_set(mode="OBJECT")

            mapped, missing = _build_bone_mapping(source, target, props.core_body_only_retarget)
            if not mapped:
                _set_status(context, "Bone mapping incomplete")
                return {"CANCELLED"}

            removed = _clear_retarget_constraints(target)
            applied = 0
            skipped = []
            for canonical, source_bone_name, target_bone_name in mapped:
                if canonical in MIXAMO_SAFE_SKIP_CANONICALS:
                    skipped.append(canonical)
                    continue
                target_bone = target.pose.bones.get(target_bone_name)
                if target_bone is None or source.pose.bones.get(source_bone_name) is None:
                    skipped.append(canonical)
                    continue
                constraint = target_bone.constraints.new(type="COPY_ROTATION")
                constraint.name = "Kimodo_Mixamo_Copy_Rotation"
                constraint.target = source
                constraint.subtarget = source_bone_name
                constraint.target_space = "LOCAL"
                constraint.owner_space = "LOCAL"
                constraint.mix_mode = "AFTER"
                constraint.influence = max(0.0, min(1.0, float(props.retarget_rotation_strength)))
                applied += 1

            _append_log("\n=== Kimodo Bridge Mixamo constraint retarget applied ===")
            _append_log(time.strftime("%Y-%m-%d %H:%M:%S"))
            _append_log(f"Source armature name: {source.name}")
            _append_log(f"Target armature name: {target.name}")
            _append_log(f"Constraints removed: {removed}")
            _append_log(f"Constraints applied: {applied}")
            _append_log(f"Skipped categories: {', '.join(sorted(set(skipped))) if skipped else 'None'}")
            _append_log(f"Missing bone names: {', '.join(missing) if missing else 'None'}")
            _set_status(context, "Mixamo constraint retarget applied")
            return {"FINISHED"}
        except Exception as exc:
            _append_log("\n=== Kimodo Bridge Mixamo constraint retarget failed ===")
            _append_log(time.strftime("%Y-%m-%d %H:%M:%S"))
            _append_log(str(exc))
            _set_status(context, f"Mixamo constraint retarget failed: {exc}")
            return {"CANCELLED"}


class KIMODO_OT_apply_rokoko_style_retarget(bpy.types.Operator):
    bl_idname = "kimodo.apply_rokoko_style_retarget"
    bl_label = "Apply Rokoko Style Retarget"
    bl_description = "Use a Rokoko-style helper-bone bake that preserves target rest bone orientation"

    def execute(self, context):
        props = _scene_props(context)
        source_original = props.source_armature
        target = props.target_armature
        if not _validate_source_target(context, source_original, target):
            return {"CANCELLED"}
        if not source_original.animation_data or not source_original.animation_data.action:
            _set_status(context, "Source animation missing")
            return {"CANCELLED"}

        source_copy = None
        original_frame = context.scene.frame_current
        original_target_location = target.location.copy()
        original_target_rotation_mode = target.rotation_mode
        original_target_rotation = target.rotation_euler.copy()
        if original_target_rotation_mode == "QUATERNION":
            original_target_rotation = target.rotation_quaternion.copy()
        original_target_scale = target.scale.copy()

        try:
            if context.object and context.object.mode != "OBJECT":
                bpy.ops.object.mode_set(mode="OBJECT")

            _clear_retarget_constraints(target)
            _reset_all_pose_bones(target)
            mapped, missing = _build_bone_mapping(source_original, target, props.core_body_only_retarget)
            if not mapped:
                _set_status(context, "Bone mapping incomplete")
                return {"CANCELLED"}

            root_targets = {target_name for canonical, _, target_name in mapped if canonical == "hips"}
            if not root_targets:
                root_name = _root_bone_name(target)
                if root_name:
                    root_targets.add(root_name)

            frame_start, frame_end = _read_action_frame_range(source_original)
            context.scene.tool_settings.use_keyframe_insert_auto = False
            source_first_frame_offsets = _first_frame_quaternion_offsets(source_original, frame_start)

            bpy.ops.object.select_all(action="DESELECT")
            _set_active(source_original)
            bpy.ops.object.duplicate()
            source_copy = context.object
            source_copy.name = source_original.name + "_rokoko_helper"
            source_copy.data.name = source_original.data.name + "_rokoko_helper_data"

            action_tmp = source_copy.animation_data.action.copy() if source_copy.animation_data and source_copy.animation_data.action else None
            if action_tmp:
                action_tmp.name = source_original.animation_data.action.name + "_KimodoCorrectedSource"
            if source_copy.animation_data:
                source_copy.animation_data.action = None
            bpy.ops.object.mode_set(mode="POSE")
            bpy.ops.pose.armature_apply()
            bpy.ops.object.mode_set(mode="OBJECT")
            source_copy.animation_data_create()
            source_copy.animation_data.action = action_tmp
            corrected_keys = _apply_source_first_frame_correction(source_copy, source_first_frame_offsets, frame_start, frame_end)

            bpy.ops.object.select_all(action="DESELECT")
            _set_active(target)
            bpy.ops.object.mode_set(mode="EDIT")
            bone_transforms = {}
            for bone in target.data.edit_bones:
                head = source_copy.matrix_world.inverted() @ (target.matrix_world @ bone.head)
                tail = source_copy.matrix_world.inverted() @ (target.matrix_world @ bone.tail)
                roll = _mat3_to_vec_roll(source_copy.matrix_world.inverted().to_3x3() @ target.matrix_world.to_3x3() @ bone.matrix.to_3x3())
                bone_transforms[bone.name] = (head, tail, roll)
            bpy.ops.object.mode_set(mode="OBJECT")

            bpy.ops.object.select_all(action="DESELECT")
            _set_active(source_copy)
            bpy.ops.object.mode_set(mode="EDIT")
            for _, source_bone_name, target_bone_name in mapped:
                source_bone = source_copy.data.edit_bones.get(source_bone_name)
                transform = bone_transforms.get(target_bone_name)
                if source_bone is None or transform is None:
                    continue
                helper = source_copy.data.edit_bones.new(target_bone_name + ROKOKO_HELPER_ID)
                helper.head, helper.tail, helper.roll = transform
                helper.parent = source_bone
            bpy.ops.object.mode_set(mode="OBJECT")

            bpy.ops.object.select_all(action="DESELECT")
            _set_active(target)
            bpy.ops.object.mode_set(mode="POSE")
            selected = 0
            for _, _, target_bone_name in mapped:
                target_bone = target.pose.bones.get(target_bone_name)
                helper_name = target_bone_name + ROKOKO_HELPER_ID
                if target_bone is None or not source_copy.pose.bones.get(helper_name):
                    continue
                constraint = target_bone.constraints.new("COPY_ROTATION")
                constraint.name = "Kimodo_Rokoko_Copy_Rotation"
                constraint.target = source_copy
                constraint.subtarget = helper_name
                constraint.target_space = "POSE"
                constraint.owner_space = "POSE"
                constraint.influence = 1.0
                if target_bone_name in root_targets and props.copy_root_motion:
                    loc_constraint = target_bone.constraints.new("COPY_LOCATION")
                    loc_constraint.name = "Kimodo_Rokoko_Copy_Location"
                    loc_constraint.target = source_copy
                    loc_constraint.subtarget = helper_name
                    loc_constraint.target_space = "POSE"
                    loc_constraint.owner_space = "POSE"
                    loc_constraint.influence = max(0.0, min(1.0, float(props.root_motion_strength)))
                selected += 1

            target.animation_data_create()
            target.animation_data.action = bpy.data.actions.new("Kimodo_Rokoko_Retargeted_Action")
            bpy.ops.nla.bake(
                frame_start=frame_start,
                frame_end=frame_end,
                visual_keying=True,
                only_selected=False,
                use_current_action=True,
                clear_constraints=True,
                bake_types={"POSE"},
            )
            if target.animation_data and target.animation_data.action:
                target.animation_data.action.name = "Kimodo_Rokoko_Retargeted_Action"

            bpy.ops.object.mode_set(mode="OBJECT")
            bpy.ops.object.select_all(action="DESELECT")
            _set_active(source_copy)
            bpy.ops.object.delete()
            source_copy = None

            target.location = original_target_location
            target.scale = original_target_scale
            target.rotation_mode = original_target_rotation_mode
            if original_target_rotation_mode == "QUATERNION":
                target.rotation_quaternion = original_target_rotation
            else:
                target.rotation_euler = original_target_rotation
            context.scene.frame_start = frame_start
            context.scene.frame_end = frame_end
            context.scene.frame_set(original_frame)

            _append_log("\n=== Kimodo Bridge Rokoko-style retarget applied ===")
            _append_log(time.strftime("%Y-%m-%d %H:%M:%S"))
            _append_log("Based on Rokoko helper-bone retarget workflow")
            _append_log(f"Source armature name: {source_original.name}")
            _append_log(f"Target armature name: {target.name}")
            _append_log(f"Mapped bones: {len(mapped)}")
            _append_log(f"Selected/baked bones: {selected}")
            _append_log(f"Source first-frame corrected keys: {corrected_keys}")
            _append_log(f"Missing bone names: {', '.join(missing) if missing else 'None'}")
            _set_status(context, "Rokoko style retarget applied")
            return {"FINISHED"}
        except Exception as exc:
            _append_log("\n=== Kimodo Bridge Rokoko-style retarget failed ===")
            _append_log(time.strftime("%Y-%m-%d %H:%M:%S"))
            _append_log(str(exc))
            _set_status(context, f"Rokoko style retarget failed: {exc}")
            try:
                if context.object and context.object.mode != "OBJECT":
                    bpy.ops.object.mode_set(mode="OBJECT")
                if source_copy:
                    bpy.ops.object.select_all(action="DESELECT")
                    _set_active(source_copy)
                    bpy.ops.object.delete()
            except Exception:
                pass
            return {"CANCELLED"}


class KIMODO_OT_check_rig_transforms(bpy.types.Operator):
    bl_idname = "kimodo.check_rig_transforms"
    bl_label = "Check Rig Transforms"
    bl_description = "Log source and target object rotation/scale values that can break retargeting"

    def execute(self, context):
        props = _scene_props(context)
        source = props.source_armature
        target = props.target_armature
        _append_log("\n=== Kimodo Bridge rig transform check ===")
        _append_log(time.strftime("%Y-%m-%d %H:%M:%S"))
        if source is None or source.type != "ARMATURE":
            _append_log("Source armature missing")
        else:
            _append_log(_object_transform_summary(source))
        if target is None or target.type != "ARMATURE":
            _append_log("Target armature missing")
        else:
            _append_log(_object_transform_summary(target))
            for mesh in _related_meshes_for_armature(target):
                _append_log(_object_transform_summary(mesh))
        _set_status(context, "Rig transforms logged")
        return {"FINISHED"}


class KIMODO_OT_normalize_mixamo_target_transform(bpy.types.Operator):
    bl_idname = "kimodo.normalize_mixamo_target_transform"
    bl_label = "Normalize Mixamo Target Transform"
    bl_description = "Apply rotation and scale to the target armature and its skinned meshes for Mixamo retargeting"

    def execute(self, context):
        props = _scene_props(context)
        target = props.target_armature
        if target is None or target.type != "ARMATURE":
            _set_status(context, "Target armature missing")
            return {"CANCELLED"}
        if _is_kimodo_armature(target):
            _set_status(context, "Invalid target: select your Mixamo character rig")
            return {"CANCELLED"}

        try:
            if context.object and context.object.mode != "OBJECT":
                bpy.ops.object.mode_set(mode="OBJECT")

            related_meshes = _related_meshes_for_armature(target)
            _append_log("\n=== Kimodo Bridge normalize Mixamo target transform ===")
            _append_log(time.strftime("%Y-%m-%d %H:%M:%S"))
            _append_log("Before:")
            _append_log(_object_transform_summary(target))
            for mesh in related_meshes:
                _append_log(_object_transform_summary(mesh))

            bpy.ops.object.select_all(action="DESELECT")
            target.select_set(True)
            for mesh in related_meshes:
                mesh.select_set(True)
            context.view_layer.objects.active = target
            bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)

            _append_log("After:")
            _append_log(_object_transform_summary(target))
            for mesh in related_meshes:
                _append_log(_object_transform_summary(mesh))
            _set_status(context, "Mixamo target transform normalized")
            return {"FINISHED"}
        except Exception as exc:
            _append_log(f"Normalize Mixamo transform failed: {exc}")
            _set_status(context, f"Normalize Mixamo failed: {exc}")
            return {"CANCELLED"}


class KIMODO_OT_bake_retargeted_action(bpy.types.Operator):
    bl_idname = "kimodo.bake_retargeted_action"
    bl_label = "Bake Retargeted Action"
    bl_description = "Bake the target armature's generated action into Kimodo_Baked_Action"

    def execute(self, context):
        props = _scene_props(context)
        target = props.target_armature
        if target is None or target.type != "ARMATURE":
            _set_status(context, "Target armature missing")
            return {"CANCELLED"}
        if target.animation_data is None or target.animation_data.action is None:
            _set_status(context, "Retargeting failed")
            return {"CANCELLED"}
        frame_start, frame_end = _source_frame_range(props.source_armature) if props.source_armature else (context.scene.frame_start, context.scene.frame_end)
        bpy.ops.object.mode_set(mode="OBJECT")
        bpy.ops.object.select_all(action="DESELECT")
        target.select_set(True)
        context.view_layer.objects.active = target
        try:
            bpy.ops.nla.bake(
                frame_start=frame_start,
                frame_end=frame_end,
                only_selected=False,
                visual_keying=True,
                clear_constraints=False,
                clear_parents=False,
                use_current_action=False,
                bake_types={"POSE"},
            )
        except Exception as exc:
            _append_log(f"Retarget bake failed: {exc}")
            _set_status(context, "Retargeting failed")
            return {"CANCELLED"}
        if target.animation_data and target.animation_data.action:
            target.animation_data.action.name = BAKED_ACTION_NAME
        _set_status(context, "Retargeting complete")
        return {"FINISHED"}


def _full_rotation_retarget(context, source, original_target, props):
    # Explicit SOMA-to-Mixamo anatomy; LeftLeg means thigh in SOMA.
    names = {'Hips':'Hips','Spine':'Spine1','Spine1':'Spine2','Spine2':'Chest','Neck':'Neck1','Head':'Head',
             'LeftShoulder':'LeftShoulder','LeftArm':'LeftArm','LeftForeArm':'LeftForeArm','LeftHand':'LeftHand',
             'RightShoulder':'RightShoulder','RightArm':'RightArm','RightForeArm':'RightForeArm','RightHand':'RightHand',
             'LeftUpLeg':'LeftLeg','LeftLeg':'LeftShin','LeftFoot':'LeftFoot','LeftToeBase':'LeftToeBase',
             'RightUpLeg':'RightLeg','RightLeg':'RightShin','RightFoot':'RightFoot','RightToeBase':'RightToeBase'}
    if not source.animation_data or not source.animation_data.action:
        raise ValueError('Source rig has no animation')
    if 'LeftShin' not in source.data.bones:
        raise ValueError('Full Rotation mode requires a Kimodo SOMA source rig')
    # BONES-SEED rest offsets are not anatomical. Never silently apply T-pose offsets to those files.
    direction = source.matrix_world.to_3x3() @ (source.data.bones['LeftLeg'].tail_local-source.data.bones['LeftLeg'].head_local)
    if direction.normalized().dot(Vector((0,0,-1))) < .5:
        raise ValueError('Re-generate/import a Standard T-pose BVH for Full Rotation retargeting')
    for side in ('Left','Right'):
        for digit in ('Thumb','Index','Middle','Ring','Pinky'):
            for index in (1,2,3):
                name=f'{side}Hand{digit}{index}';names[name]=name
    lookup={b.name.rsplit(':',1)[-1].lower():b.name for b in original_target.data.bones}
    mapping={lookup[n.lower()]:s for n,s in names.items() if n.lower() in lookup and s in source.data.bones}
    if len(mapping)<20:
        raise ValueError('Full Rotation requires a Mixamo humanoid target with the main body bones')
    if any(pb.constraints for pb in original_target.pose.bones):
        raise ValueError('Target has pose constraints; use a clean Mixamo T-pose rig')
    target=original_target
    if props.full_rotation_duplicate:
        collection=bpy.data.collections.new('Kimodo Full Rotation Test');context.scene.collection.children.link(collection)
        target=original_target.copy();target.data=original_target.data.copy();target.animation_data_clear();target.name=original_target.name+' - Kimodo Full Rotation';collection.objects.link(target)
        for mesh in list(context.scene.objects):
            if mesh.type!='MESH' or not any(m.type=='ARMATURE' and m.object==original_target for m in mesh.modifiers):continue
            duplicate=mesh.copy();duplicate.data=mesh.data.copy();duplicate.animation_data_clear();collection.objects.link(duplicate);world=mesh.matrix_world.copy()
            if duplicate.parent==original_target:duplicate.parent=target
            duplicate.matrix_world=world
            for modifier in duplicate.modifiers:
                if modifier.type=='ARMATURE' and modifier.object==original_target:modifier.object=target
        target.location.x+=2.1
    elif target.animation_data and target.animation_data.action:
        backup=target.animation_data.action.copy();backup.use_fake_user=True;backup.name+=' - Before Kimodo'
    target.animation_data_create();action=bpy.data.actions.new('Kimodo Full Rotation');target.animation_data.action=action
    for pb in target.pose.bones:
        pb.matrix_basis=Matrix.Identity(4);pb.rotation_mode='QUATERNION'
    rest={b.name:b.matrix_local.to_quaternion() for b in target.data.bones}
    tw=target.matrix_world.to_quaternion();sw=source.matrix_world.to_quaternion()
    first,last=_source_frame_range(source);saved_frame=context.scene.frame_current;previous={};anchor=target.location.copy()
    context.scene.frame_set(first);context.view_layer.update();origin=source.matrix_world@source.pose.bones['Hips'].head
    def bone_length(obj,name):
        b=obj.data.bones[name];return (obj.matrix_world.to_3x3()@(b.tail_local-b.head_local)).length
    target_thigh=lookup['leftupleg'];target_calf=lookup['leftleg']
    ratio=(bone_length(target,target_thigh)+bone_length(target,target_calf))/(bone_length(source,'LeftLeg')+bone_length(source,'LeftShin')) if props.retarget_scale_compensation else 1.0
    max_error=0.0
    for frame in range(first,last+1):
        context.scene.frame_set(frame);context.view_layer.update();desired={}
        for name,source_name in mapping.items():
            pb=source.pose.bones[source_name]
            delta=(sw@pb.matrix.to_quaternion())@(sw@pb.bone.matrix_local.to_quaternion()).inverted()
            desired[name]=tw.inverted()@delta@tw@rest[name]
        posed={}
        for pb in target.pose.bones:
            inherited=posed[pb.parent.name]@rest[pb.parent.name].inverted()@rest[pb.name] if pb.parent else rest[pb.name]
            q=inherited.inverted()@desired[pb.name] if pb.name in desired else Quaternion((1,0,0,0))
            if pb.name in previous and previous[pb.name].dot(q)<0:q.negate()
            previous[pb.name]=q.copy();pb.rotation_quaternion=q;pb.location=(0,0,0);pb.scale=(1,1,1);posed[pb.name]=inherited@q
            if pb.name in desired:pb.keyframe_insert(data_path='rotation_quaternion',frame=frame,group=pb.name)
        if props.copy_root_motion:
            world_delta=((source.matrix_world@source.pose.bones['Hips'].head)-origin)*ratio*props.root_motion_strength
            parent_delta=target.parent.matrix_world.to_3x3().inverted()@world_delta if target.parent else world_delta
            target.location=anchor+parent_delta;target.keyframe_insert(data_path='location',frame=frame,group='Root Travel')
        context.view_layer.update()
        for name,q in desired.items():
            angle=target.pose.bones[name].matrix.to_quaternion().rotation_difference(q).angle
            max_error=max(max_error,min(angle,2*math.pi-angle))
    context.scene.frame_start=first;context.scene.frame_end=last;context.scene.frame_set(saved_frame)
    bpy.ops.object.select_all(action='DESELECT');target.select_set(True);context.view_layer.objects.active=target
    _append_log(f'Full Rotation: {len(mapping)} bones, {last-first+1} frames, max orientation error {max_error:.6f} rad; target {target.name}')
    _set_status(context,f'Full rotation baked: {len(mapping)} bones; '+('duplicate created' if props.full_rotation_duplicate else 'target updated'))
    return {'FINISHED'}


class KIMODO_OT_retarget_to_selected_character(bpy.types.Operator):
    bl_idname = "kimodo.retarget_to_selected_character"
    bl_label = "Retarget To Selected Character"
    bl_description = "Bake Kimodo motion with full rest-pose rotation offsets onto a duplicate Mixamo rig"

    def execute(self, context):
        props = _scene_props(context)
        source = props.source_armature
        target = props.target_armature

        if not _validate_source_target(context, source, target):
            return {"CANCELLED"}

        _set_status(context, "Retargeting ready")
        try:
            if props.full_rotation_retarget:
                return _full_rotation_retarget(context, source, target, props)
            mapped, missing = _build_bone_mapping(source, target, props.core_body_only_retarget)
            if not mapped:
                _set_status(context, "Bone mapping incomplete")
                _append_log("\n=== Kimodo Bridge retarget failed ===")
                _append_log(f"Source armature name: {source.name}")
                _append_log(f"Target armature name: {target.name}")
                _append_log("No matching bones found.")
                return {"CANCELLED"}

            frame_start, frame_end = _source_frame_range(source)
            if frame_end < frame_start:
                frame_start, frame_end = frame_end, frame_start

            target.animation_data_create()
            if target.animation_data.action is not None:
                backup = target.animation_data.action.copy()
                backup.name = f"{target.animation_data.action.name}_KimodoBackup_{time.strftime('%Y%m%d_%H%M%S')}"

            action = bpy.data.actions.new(GENERATED_ACTION_NAME)
            target.animation_data.action = action

            original_frame = context.scene.frame_current
            original_location = target.location.copy()
            original_scale = target.scale.copy()
            _reset_target_pose(target, mapped)
            root_canonicals = {"hips"}
            scale_ratio, source_height, target_height = _scale_compensation(source, target)
            if not props.retarget_scale_compensation:
                scale_ratio = 1.0
            root_strength = float(props.root_motion_strength if props.copy_root_motion else 0.0)
            rotation_strength = float(props.retarget_rotation_strength)
            source_root_initial = None
            source_root_world_initial = None
            for frame in range(frame_start, frame_end + 1):
                context.scene.frame_set(frame)
                for canonical, source_bone_name, target_bone_name in mapped:
                    source_bone = source.pose.bones.get(source_bone_name)
                    target_bone = target.pose.bones.get(target_bone_name)
                    if source_bone is None or target_bone is None:
                        continue
                    if props.lock_torso_upright and canonical in TORSO_CANONICALS:
                        _insert_rotation_key(target_bone, frame)
                        continue
                    if props.keep_hips_upright and canonical in root_canonicals:
                        if props.hip_motion_strength > 0.0:
                            _apply_direction_delta(source_bone, target_bone, props.hip_motion_strength)
                        if props.pelvis_bob_strength > 0.0:
                            current_root_world = source.matrix_world @ source_bone.head
                            if source_root_world_initial is None:
                                source_root_world_initial = current_root_world.copy()
                            bob_delta = (current_root_world.z - source_root_world_initial.z) * scale_ratio * props.pelvis_bob_strength
                            target_bone.location = (0.0, 0.0, bob_delta)
                            target_bone.keyframe_insert(data_path="location", frame=frame)
                        _insert_rotation_key(target_bone, frame)
                        continue

                    if props.direction_based_retarget:
                        _apply_direction_delta(source_bone, target_bone, rotation_strength)
                    elif props.rest_pose_aware_retarget:
                        _apply_rest_pose_delta(source_bone, target_bone, rotation_strength)
                    else:
                        target_bone.rotation_mode = "QUATERNION"
                        source_quat = source_bone.matrix_basis.to_quaternion()
                        identity = Quaternion((1.0, 0.0, 0.0, 0.0))
                        target_bone.rotation_quaternion = identity.slerp(source_quat, rotation_strength)
                    _insert_rotation_key(target_bone, frame)

                    should_copy_location = props.copy_root_motion and canonical in root_canonicals and root_strength > 0.0
                    if should_copy_location:
                        source_translation = source_bone.matrix_basis.to_translation()
                        if source_root_initial is None:
                            source_root_initial = source_translation.copy()
                        root_delta = (source_translation - source_root_initial) * scale_ratio * root_strength
                        target_bone.location = root_delta
                        target_bone.keyframe_insert(data_path="location", frame=frame)

            if not props.copy_root_motion:
                target.location = original_location
                target.scale = original_scale
            context.scene.frame_set(original_frame)
            context.scene.frame_start = frame_start
            context.scene.frame_end = frame_end

            _append_log("\n=== Kimodo Bridge retarget report ===")
            _append_log(time.strftime("%Y-%m-%d %H:%M:%S"))
            _append_log(f"Source armature name: {source.name}")
            _append_log(f"Target armature name: {target.name}")
            _append_log(f"Number of mapped bones: {len(mapped)}")
            _append_log(f"Number of missing bones: {len(missing)}")
            _append_log("Missing bone names: " + (", ".join(missing) if missing else "None"))
            _append_log(f"Action name created: {action.name}")
            _append_log(f"Source height: {source_height:.6f}")
            _append_log(f"Target height: {target_height:.6f}")
            _append_log(f"Scale compensation factor: {scale_ratio:.6f}")
            _append_log(f"Root motion strength: {root_strength:.3f}")
            _append_log(f"Rotation strength: {rotation_strength:.3f}")
            _append_log(f"Keep hips upright: {props.keep_hips_upright}")
            _append_log(f"Hip rotation strength: {props.hip_motion_strength:.3f}")
            _append_log(f"Pelvis bob strength: {props.pelvis_bob_strength:.3f}")
            _append_log(f"Lock torso upright: {props.lock_torso_upright}")
            _append_log(f"Direction based retarget: {props.direction_based_retarget}")
            _append_log(f"Rest pose aware retarget: {props.rest_pose_aware_retarget}")
            _append_log(f"Core body only retarget: {props.core_body_only_retarget}")

            if missing:
                _set_status(context, "Bone mapping incomplete - Retargeting complete")
            else:
                _set_status(context, "Retargeting complete")
            return {"FINISHED"}
        except Exception as exc:
            _append_log("\n=== Kimodo Bridge retarget error ===")
            _append_log(time.strftime("%Y-%m-%d %H:%M:%S"))
            _append_log(str(exc))
            _set_status(context, f"Retargeting failed: {exc}")
            return {"CANCELLED"}


class KIMODO_OT_open_output_folder(bpy.types.Operator):
    bl_idname = "kimodo.open_output_folder"
    bl_label = "Open Output Folder"
    bl_description = "Open the Kimodo Bridge output folder"

    def execute(self, context):
        props = _scene_props(context)
        try:
            output_dir = _safe_output_dir(props.output_folder)
        except ValueError as exc:
            _set_status(context, str(exc))
            return {"CANCELLED"}

        output_dir.mkdir(parents=True, exist_ok=True)
        os.startfile(str(output_dir))
        _set_status(context, "Idle")
        return {"FINISHED"}


class KIMODO_PT_bridge_panel(bpy.types.Panel):
    bl_label = "Kimodo Bridge"
    bl_idname = "KIMODO_PT_bridge_panel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Kimodo"

    def draw(self, context):
        layout = self.layout
        props = _scene_props(context)

        layout.label(text="Type a motion description, generate with Kimodo, then import the latest BVH.")

        prompt_box = layout.box()
        prompt_box.label(text="Animation Prompt")
        prompt_row = prompt_box.row()
        prompt_row.scale_y = 2.4
        prompt_row.prop(props, "prompt", text="")

        preset_box = layout.box()
        preset_box.label(text="Prompt Presets")
        preset_names = list(PROMPT_PRESETS.keys())
        for row_start in range(0, len(preset_names), 2):
            row = preset_box.row(align=True)
            for preset_name in preset_names[row_start : row_start + 2]:
                op = row.operator("kimodo.set_prompt_preset", text=preset_name)
                op.preset_name = preset_name

        layout.prop(props, "output_folder", text="Output Folder")

        status_box = layout.box()
        status_box.label(text="Kimodo Demo")
        status_icon = "QUESTION"
        if props.kimodo_demo_status == "Online":
            status_icon = "CHECKMARK"
        elif props.kimodo_demo_status == "Offline":
            status_icon = "CANCEL"
        elif props.kimodo_demo_status == "Starting":
            status_icon = "TIME"
        status_box.label(text=f"{props.kimodo_demo_status} - {KIMODO_DEMO_URL}", icon=status_icon)
        if props.kimodo_demo_status_detail and props.kimodo_demo_status_detail != KIMODO_DEMO_URL:
            status_box.label(text=props.kimodo_demo_status_detail[:80])
        row = status_box.row(align=True)
        row.operator("kimodo.start_demo", icon="PLAY")
        row.operator("kimodo.check_demo_status", icon="URL")

        row = layout.row()
        row.enabled = not props.is_running
        row.operator("kimodo.generate_animation", text="Generate From Prompt", icon="PLAY")

        import_box = layout.box()
        import_box.label(text="Import Settings")
        import_box.prop(props, "bvh_import_scale")
        row = import_box.row(align=True)
        for label, scale_value in (("Tiny 0.001", 0.001), ("Small 0.01", 0.01), ("Medium 0.1", 0.1), ("Full 1.0", 1.0)):
            op = row.operator("kimodo.set_import_scale_preset", text=label)
            op.scale_value = scale_value
        import_box.operator("kimodo.rescale_selected_kimodo_armature", icon="FULLSCREEN_ENTER")

        layout.operator("kimodo.import_latest_bvh", icon="ARMATURE_DATA")
        layout.operator("kimodo.open_output_folder", icon="FILE_FOLDER")

        layout.separator()
        retarget_box = layout.box()
        retarget_box.label(text="Retargeting")
        retarget_box.prop(props, "source_armature", text="Source Armature")
        retarget_box.operator("kimodo.auto_detect_source", icon="VIEWZOOM")
        retarget_box.prop(props, "target_armature", text="Target Armature")
        retarget_box.operator("kimodo.use_selected_as_target", icon="RESTRICT_SELECT_OFF")
        retarget_box.prop(props, "full_rotation_retarget")
        if props.full_rotation_retarget:
            retarget_box.prop(props, "full_rotation_duplicate")
            retarget_box.prop(props, "copy_root_motion")
            retarget_box.prop(props, "root_motion_strength")
            retarget_box.prop(props, "retarget_scale_compensation")
            retarget_box.label(text="Standard T-pose BVH + Mixamo target")
        else:
            retarget_box.prop(props, "only_rotation_retarget")
            retarget_box.prop(props, "copy_root_motion")
            retarget_box.prop(props, "rest_pose_aware_retarget")
            retarget_box.prop(props, "core_body_only_retarget")
            retarget_box.prop(props, "retarget_rotation_strength")
            retarget_box.prop(props, "keep_hips_upright")
            retarget_box.prop(props, "hip_motion_strength")
            retarget_box.prop(props, "pelvis_bob_strength")
            retarget_box.prop(props, "lock_torso_upright")
            retarget_box.prop(props, "direction_based_retarget")
            retarget_box.prop(props, "retarget_scale_compensation")
            retarget_box.prop(props, "root_motion_strength")
        retarget_box.operator("kimodo.preview_bone_mapping", icon="INFO")
        retarget_box.operator("kimodo.very_safe_retarget_settings", icon="MODIFIER")
        retarget_box.operator("kimodo.check_rig_transforms", icon="OBJECT_DATA")
        retarget_box.operator("kimodo.normalize_mixamo_target_transform", icon="FILE_REFRESH")
        retarget_box.operator("kimodo.apply_simple_retarget_tool", icon="CONSTRAINT_BONE")
        retarget_box.operator("kimodo.apply_mixamo_constraint_retarget", icon="CONSTRAINT")
        retarget_box.operator("kimodo.apply_rokoko_style_retarget", icon="ARMATURE_DATA")
        retarget_box.operator("kimodo.align_source_to_target", icon="ORIENTATION_GLOBAL")
        retarget_box.operator("kimodo.match_source_scale_to_target", icon="DRIVER_DISTANCE")
        retarget_box.operator("kimodo.retarget_to_selected_character", icon="CON_ARMATURE")
        retarget_box.operator("kimodo.bake_retargeted_action", icon="ACTION")
        retarget_box.operator("kimodo.clear_target_animation", icon="TRASH")
        retarget_box.operator("kimodo.clear_retarget_setup", icon="X")

        layout.separator()
        layout.label(text="Status")
        layout.prop(props, "status", text="")
        if props.last_bvh:
            layout.label(text=Path(props.last_bvh).name, icon="FILE_TICK")


classes = (
    KimodoBridgeProperties,
    KIMODO_OT_generate_animation,
    KIMODO_OT_import_latest_bvh,
    KIMODO_OT_set_prompt_preset,
    KIMODO_OT_set_import_scale_preset,
    KIMODO_OT_check_demo_status,
    KIMODO_OT_start_demo,
    KIMODO_OT_rescale_selected_kimodo_armature,
    KIMODO_OT_use_selected_as_target,
    KIMODO_OT_auto_detect_source,
    KIMODO_OT_clear_retarget_setup,
    KIMODO_OT_preview_bone_mapping,
    KIMODO_OT_align_source_to_target,
    KIMODO_OT_match_source_scale_to_target,
    KIMODO_OT_clear_target_animation,
    KIMODO_OT_very_safe_retarget_settings,
    KIMODO_OT_apply_simple_retarget_tool,
    KIMODO_OT_apply_mixamo_constraint_retarget,
    KIMODO_OT_apply_rokoko_style_retarget,
    KIMODO_OT_check_rig_transforms,
    KIMODO_OT_normalize_mixamo_target_transform,
    KIMODO_OT_bake_retargeted_action,
    KIMODO_OT_retarget_to_selected_character,
    KIMODO_OT_open_output_folder,
    KIMODO_PT_bridge_panel,
)


def register():
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.kimodo_bridge = bpy.props.PointerProperty(type=KimodoBridgeProperties)


def unregister():
    global _RUNNING_PROCESS
    if _RUNNING_PROCESS is not None and _RUNNING_PROCESS.poll() is None:
        _RUNNING_PROCESS.terminate()
    _RUNNING_PROCESS = None

    del bpy.types.Scene.kimodo_bridge
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)


if __name__ == "__main__":
    register()
