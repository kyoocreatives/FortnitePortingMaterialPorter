using System.Collections.Generic;
using System.Linq;
using CUE4Parse.UE4.Assets.Exports.Material;
using FortnitePorting.Exporting.Context;
using FortnitePorting.Exporting.Models;
using FortnitePorting.Exporting.Models.Files.Meta;

namespace FortnitePorting.Exporting.MaterialPorter;

// A mesh exported with one material in all its slots: for a material the game sets at runtime or draws
// with no mesh of its own (storm, safe zone), put on the mesh that shows it in game.
public class ExportMaterialOntoMeshFileMeta : IExportFileMeta
{
    public required UMaterialInterface Material { get; init; }
}

public static class MaterialOntoMesh
{
    public static void Apply(ExportContext context, IEnumerable<ExportMesh> meshes, UMaterialInterface material)
    {
        foreach (var mesh in meshes)
        {
            var slots = mesh.Materials.Select(m => m.Slot).Concat(mesh.OverrideMaterials.Select(m => m.Slot))
                .DefaultIfEmpty(0).Distinct().ToList();
            mesh.Materials.Clear();
            mesh.OverrideMaterials.Clear();
            foreach (var slot in slots)
                if (context.Material(material, slot) is { } exported) mesh.Materials.Add(exported);
            Apply(context, mesh.Children, material);
        }
    }
}
