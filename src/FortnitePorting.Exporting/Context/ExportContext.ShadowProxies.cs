using System;
using System.Collections.Generic;
using System.Linq;
using CUE4Parse.UE4.Assets.Exports;
using FortnitePorting.Exporting.MaterialPorter;
using FortnitePorting.Exporting.Models;

namespace FortnitePorting.Exporting.Context;

/// <summary>
/// Shadow proxies in blueprints (props, galleries): the proxy shows only in shadows and the tree casts none,
/// as the map reader does for placed actors (MapReader.Components).
/// </summary>
public partial class ExportContext
{
    static bool IsShadowProxy(UObject component) => component.ExportType.StartsWith("ShadowProxy", StringComparison.Ordinal);

    static ExportMesh MarkShadowProxy(ExportMesh mesh, UObject component)
    {
        if (!IsShadowProxy(component)) return mesh;
        if (mesh is MaterialPorterMesh own)
        {
            own.MPShadowOnly = true;
            return own;
        }
        return new MaterialPorterMesh(mesh) { MPShadowOnly = true };
    }

    static void ShadowThroughProxies(List<ExportObject> objects)
    {
        if (!objects.Any(o => o is MaterialPorterMesh { MPShadowOnly: true })) return;
        for (var i = 0; i < objects.Count; i++)
        {
            switch (objects[i])
            {
                case MaterialPorterMesh { MPShadowOnly: true }:
                    break;
                case MaterialPorterMesh own:
                    own.MPCastShadow = false;
                    break;
                case ExportMesh mesh:
                    objects[i] = new MaterialPorterMesh(mesh) { MPCastShadow = false };
                    break;
            }
        }
    }
}
