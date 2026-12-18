"""Screen effects: an effect played on the camera, as the game plays a camera lens effect (NiagaraLensEffectBase):
the effect's frame is the camera's, UE axes (X forward, Y right, Z up), at the lens effect's default identity offset."""
import bpy
from mathutils import Matrix

KEY = "mp_screen_effect"
# an effect root's axes (Blender's import of UE: X, -Y, Z) onto a Blender camera's (looks down -Z, Y up)
UE_TO_CAMERA = Matrix(((0.0, -1.0, 0.0, 0.0), (0.0, 0.0, 1.0, 0.0), (-1.0, 0.0, 0.0, 0.0), (0.0, 0.0, 0.0, 1.0)))


def on_camera(root):
    return root.parent is not None and root.parent.type == 'CAMERA' and bool(root.get(KEY))


def attach(root, camera):
    scale = root.matrix_basis.to_scale()
    root.parent = camera
    root.matrix_parent_inverse = Matrix.Identity(4)
    root.matrix_basis = UE_TO_CAMERA @ Matrix.Diagonal(scale.to_4d())
    root[KEY] = 1


def detach(root):
    world = root.matrix_world.copy()
    root.parent = None
    root.matrix_world = world
    root.pop(KEY, None)
