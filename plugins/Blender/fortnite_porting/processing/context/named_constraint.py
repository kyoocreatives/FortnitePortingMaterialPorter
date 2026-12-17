"""Constraints made with their name, without a rename.

Renaming a constraint makes Blender fix the animation paths of every datablock in the file (about 0.5 us per driver).
With two MetaHuman-faced skins in the scene, a skin import spent 3 s on its ~760 renames. A copy of a template that
already has the name takes it as it is, made unique the same way. During an import (templates()), each template sits
on a bare empty outside the scene, one empty per kind. The empties go when the import ends. Outside an import, and
for kinds whose defaults differ on a bone, new() makes the constraint and renames it."""
from contextlib import contextmanager

import bpy

# an object's CHILD_OF and ACTION get other spaces (and mix) than a bone's
_BONE_DEFAULTS = {'CHILD_OF', 'ACTION'}
_scope = []     # one {"hosts": {kind: empty}, "templates": {(kind, name): constraint}} while an import runs


def new(constraints, kind, name):
    """constraints.new(kind) named `name`."""
    if not _scope or kind in _BONE_DEFAULTS:
        c = constraints.new(kind)
        c.name = name
        return c
    hosts, templates = _scope[-1]["hosts"], _scope[-1]["templates"]
    template = templates.get((kind, name))
    if template is None:
        host = hosts.get(kind)
        if host is None:
            host = hosts[kind] = bpy.data.objects.new(".mp constraint templates", None)
        template = templates[(kind, name)] = host.constraints.new(kind)
        template.name = name
    return constraints.copy(template)


@contextmanager
def templates():
    _scope.append({"hosts": {}, "templates": {}})
    try:
        yield
    finally:
        hosts = list(_scope.pop()["hosts"].values())
        if hosts:
            bpy.data.batch_remove(hosts)
