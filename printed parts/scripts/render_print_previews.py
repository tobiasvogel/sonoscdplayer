"""Render print-ready 3MF files with Blender, without an import add-on.

Run from any directory with:
    blender --background --factory-startup --python-exit-code 1 --python render_print_previews.py

Use the full script path when running from another directory. Each image is
written beside its 3MF file, replacing an existing preview of the same name.
"""

from math import ceil
from pathlib import Path
from urllib.parse import unquote
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import bpy
import numpy as np
from mathutils import Matrix, Vector

PRINT_READY = Path(__file__).resolve().parents[1] / "print-ready"
PLATE_SIZE = 260
REFERENCE_HEIGHT = 200
RENDER_WIDTH = 1280
VERTICAL_MARGIN = 4
UNITS_TO_MM = {
    "micron": 0.001, "millimeter": 1, "centimeter": 10,
    "inch": 25.4, "foot": 304.8, "meter": 1000,
}


def transform_3mf(element):
    if "transform" not in element.attrib:
        return Matrix.Identity(4)
    values = list(map(float, element.attrib["transform"].split()))
    # 3MF stores a row-vector affine matrix. Blender uses column vectors.
    return Matrix((
        values[0:3] + [0],
        values[3:6] + [0],
        values[6:9] + [0],
        values[9:12] + [1],
    )).transposed()


def read_3mf(path):
    meshes, assemblies, build = {}, {}, []
    scale = None
    with ZipFile(path) as archive:
        relationships = ET.fromstring(archive.read("_rels/.rels"))
        model_path = next(
            relationship.attrib["Target"] for relationship in relationships
            if relationship.attrib["Type"].endswith("/3dmodel")
        )
        with archive.open(unquote(model_path).lstrip("/")) as model:
            stack = []
            for event, element in ET.iterparse(model, events=("start", "end")):
                tag = element.tag.rsplit("}", 1)[-1]
                if event == "start":
                    stack.append(element)
                    if tag == "model":
                        scale = UNITS_TO_MM[element.get("unit", "millimeter")]
                    elif tag == "object":
                        object_id = element.attrib["id"]
                        name = element.get("name") or f"Part {object_id}"
                        vertices, triangles, components = [], [], []
                    continue

                if tag == "vertex":
                    vertices.append(tuple(float(element.attrib[axis]) for axis in "xyz"))
                elif tag == "triangle":
                    triangles.append(tuple(int(element.attrib[key]) for key in ("v1", "v2", "v3")))
                elif tag in ("component", "item"):
                    if any(key.endswith("}path") for key in element.attrib):
                        raise ValueError("External 3MF model references are unsupported")
                    reference = element.attrib["objectid"], transform_3mf(element)
                    (components if tag == "component" else build).append(reference)
                elif tag == "object":
                    if vertices and triangles:
                        meshes[object_id] = name, vertices, triangles
                    else:
                        assemblies[object_id] = components

                # Release parsed XML nodes while reading large triangulated models.
                stack.pop()
                if stack:
                    stack[-1].remove(element)
    if scale is None:
        raise ValueError("The 3MF file has no model element")
    return meshes, assemblies, build, scale


def import_model(path, material):
    meshes, assemblies, build, scale = read_3mf(path)
    objects = []
    minima, maxima = [], []

    def add_part(object_id, transform):
        if object_id in assemblies:
            for child, placement in assemblies[object_id]:
                add_part(child, transform @ placement)
            return

        name, vertices, triangles = meshes[object_id]
        matrix = np.asarray(transform)
        placed_vertices = np.asarray(vertices) @ matrix[:3, :3].T + matrix[:3, 3]
        minima.append(placed_vertices.min(axis=0))
        maxima.append(placed_vertices.max(axis=0))
        if transform.to_3x3().determinant() < 0:
            # A mirroring transform turns the faces inside out: swap the winding.
            triangles = [(first_index, third_index, second_index)
                         for first_index, second_index, third_index in triangles]
        mesh = bpy.data.meshes.new(name)
        mesh.from_pydata(placed_vertices.tolist(), [], triangles)
        mesh.update()
        blender_object = bpy.data.objects.new(name, mesh)
        bpy.context.collection.objects.link(blender_object)
        blender_object.data.materials.append(material)
        objects.append(blender_object)

    for object_id, transform in build:
        add_part(object_id, Matrix.Scale(scale, 4) @ transform)
    if not objects:
        raise ValueError("The 3MF build contains no printable geometry")

    minimum = np.min(minima, axis=0)
    maximum = np.max(maxima, axis=0)
    center = (minimum + maximum) / 2
    offset = Vector((-center[0], -center[1], -minimum[2]))
    for blender_object in objects:
        blender_object.location = offset

    return Vector(minimum) + offset, Vector(maximum) + offset


def surface(name, color, roughness=0.55):
    material = bpy.data.materials.new(name)
    if material.node_tree is None:
        material.use_nodes = True
    shader = material.node_tree.nodes.get("Principled BSDF")
    shader.inputs["Base Color"].default_value = (*color, 1)
    shader.inputs["Roughness"].default_value = roughness
    return material


def add_plate():
    bpy.ops.mesh.primitive_cube_add(size=1, location=(0, 0, -3))
    plate = bpy.context.object
    plate.name = "260 × 260 mm build plate"
    plate.dimensions = PLATE_SIZE, PLATE_SIZE, 6
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    bevel = plate.modifiers.new("Rounded plate edges", "BEVEL")
    bevel.width = 1.2
    bevel.segments = 4
    plate.data.materials.append(surface("Anthracite", (0.045, 0.050, 0.058)))


def add_gizmo(camera_rotation):
    half = PLATE_SIZE / 2
    origin = Vector((-half + 7, -half + 7, 1.6))
    shaft_length = 12
    tip_length = 3.5
    axes = (
        ("X", (1, 0, 0), (0.85, 0.026, 0.025)),
        ("Y", (0, 1, 0), (0.035, 0.60, 0.075)),
        ("Z", (0, 0, 1), (0.026, 0.27, 1.0)),
    )
    for label, axis, color in axes:
        direction = Vector(axis)
        rotation = direction.to_track_quat("Z", "Y").to_euler()
        material = surface(label, color)
        bpy.ops.mesh.primitive_cylinder_add(
            radius=0.55, depth=shaft_length,
            location=origin + direction * (shaft_length / 2), rotation=rotation,
        )
        bpy.context.object.data.materials.append(material)
        bpy.ops.mesh.primitive_cone_add(
            radius1=1.45, radius2=0, depth=tip_length,
            location=origin + direction * (shaft_length + tip_length / 2),
            rotation=rotation,
        )
        bpy.context.object.data.materials.append(material)

        text = bpy.data.curves.new(label, "FONT")
        text.body = label
        text.size = 4.8
        text.align_x = "CENTER"
        text.align_y = "CENTER"
        text.materials.append(material)
        label_object = bpy.data.objects.new(label, text)
        bpy.context.collection.objects.link(label_object)
        label_object.location = origin + direction * (shaft_length + tip_length + 4.5)
        label_object.rotation_euler = camera_rotation


def add_camera(scene, minimum, maximum):
    camera = bpy.data.objects.new("Preview camera", bpy.data.cameras.new("Preview camera"))
    bpy.context.collection.objects.link(camera)
    scene.camera = camera
    view = Vector((-245, -490, 465))
    camera.rotation_euler = (-view).to_track_quat("-Z", "Y").to_euler()

    half = PLATE_SIZE / 2
    rotation = camera.rotation_euler.to_matrix()
    project = rotation.transposed()
    bounds = (((-half, -half, -6), (half, half, 0)), (minimum, maximum))
    corners = [
        project @ Vector((x, y, z))
        for box_minimum, box_maximum in bounds
        for x in (box_minimum[0], box_maximum[0])
        for y in (box_minimum[1], box_maximum[1])
        for z in (box_minimum[2], box_maximum[2])
    ]
    view_minimum = Vector(tuple(min(corner[axis_index] for corner in corners)
                                for axis_index in range(3)))
    view_maximum = Vector(tuple(max(corner[axis_index] for corner in corners)
                                for axis_index in range(3)))
    # Reserve headroom for a 200 mm height at the center of the build plate.
    view_minimum.y -= VERTICAL_MARGIN
    reference_top = (project @ Vector((0, 0, REFERENCE_HEIGHT))).y
    view_maximum.y = max(view_maximum.y, reference_top) + VERTICAL_MARGIN
    camera.location = (rotation @ ((view_minimum + view_maximum) / 2)
                       + view.normalized() * (view.length + view_maximum.z - view_minimum.z))
    camera.data.type = "ORTHO"
    camera.data.sensor_fit = "HORIZONTAL"
    camera.data.ortho_scale = (view_maximum.x - view_minimum.x) * 1.10
    scene.render.resolution_x = RENDER_WIDTH
    scene.render.resolution_y = ceil(RENDER_WIDTH * (view_maximum.y - view_minimum.y)
                                     / camera.data.ortho_scale)
    camera.data.clip_end = 4 * (view.length + (view_maximum - view_minimum).length)
    return camera.rotation_euler.copy()


def add_light(name, location, size, power):
    light = bpy.data.lights.new(name, "AREA")
    light.energy = power
    light.size = size
    light_object = bpy.data.objects.new(name, light)
    bpy.context.collection.objects.link(light_object)
    light_object.location = location
    light_object.rotation_euler = (-light_object.location).to_track_quat("-Z", "Y").to_euler()


def render_preview(path):
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene
    scene.unit_settings.system = "METRIC"
    scene.unit_settings.scale_length = 0.001
    scene.unit_settings.length_unit = "MILLIMETERS"
    minimum, maximum = import_model(path, surface("Print blue", (0.025, 0.24, 0.75), 0.34))
    add_plate()
    add_gizmo(add_camera(scene, minimum, maximum))
    add_light("Key light", (-260, -190, 300), 200, 165000)
    add_light("Fill light", (210, -50, 240), 230, 65000)
    add_light("Rim light", (110, 245, 215), 145, 110000)

    world = bpy.data.worlds.new("White background")
    scene.world = world
    if world.node_tree is None:
        world.use_nodes = True
    nodes = world.node_tree.nodes
    background = nodes.get("Background")
    background.inputs["Color"].default_value = (1, 1, 1, 1)
    camera_ray = nodes.new("ShaderNodeLightPath").outputs["Is Camera Ray"]
    strength = nodes.new("ShaderNodeMapRange")
    strength.inputs["To Min"].default_value = 0.24
    world.node_tree.links.new(camera_ray, strength.inputs["Value"])
    world.node_tree.links.new(strength.outputs["Result"], background.inputs["Strength"])

    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = 24
    scene.cycles.use_denoising = True
    scene.view_settings.view_transform = "Standard"
    scene.render.resolution_percentage = 100
    scene.render.image_settings.file_format = "PNG"
    scene.render.image_settings.color_mode = "RGB"
    scene.render.filepath = str(path.with_name(f"{path.stem}_PrintPreview.png"))
    bpy.ops.render.render(write_still=True)


def main():
    models = sorted(
        path for path in PRINT_READY.iterdir()
        if path.is_file() and path.suffix.lower() == ".3mf"
    )
    if not models:
        raise FileNotFoundError(f"No 3MF files in {PRINT_READY}")
    failures = []
    for path in models:
        print(f"Rendering {path.name}", flush=True)
        try:
            render_preview(path)
        except Exception as error:
            failures.append(f"{path.name}: {error}")
    if failures:
        raise RuntimeError("Preview rendering failed:\n" + "\n".join(failures))


if __name__ == "__main__":
    main()
