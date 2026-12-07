using System.Collections.Generic;
using System.Linq;
using CUE4Parse.UE4.Assets.Exports.Material;
using CUE4Parse.UE4.Objects.Core.Math;
using FortnitePorting.Exporting.Context;
using FortnitePorting.Exporting.Models;
using FortnitePorting.Exporting.Models.Files.Meta;

namespace FortnitePorting.Exporting.MaterialPorter;

// A mesh exported with one material in all its slots: for a material the game sets at runtime or draws
// with no mesh of its own (storm, safe zone), put on the mesh that shows it in game.
public class ExportMaterialOntoMeshFileMeta : IExportFileMeta
{
    public required UMaterialInterface Material { get; init; }
    // where the game places the mesh (the component that shows the material), so a shader built for that size works
    public FVector Location { get; init; } = FVector.ZeroVector;
    public FRotator Rotation { get; init; } = FRotator.ZeroRotator;
    public FVector Scale { get; init; } = FVector.OneVector;
    public int[] Slots { get; init; } = [];     // the slots that get it (empty: all)
}

public static class MaterialOntoMesh
{
    public static void Apply(ExportContext context, List<ExportMesh> meshes, ExportMaterialOntoMeshFileMeta onto)
    {
        foreach (var mesh in meshes)
        {
            mesh.Location = onto.Location;
            mesh.Rotation = onto.Rotation;
            mesh.Scale = onto.Scale;
        }
        Replace(context, meshes, onto.Material, onto.Slots);
    }

    static void Replace(ExportContext context, IEnumerable<ExportMesh> meshes, UMaterialInterface material, int[] only)
    {
        foreach (var mesh in meshes)
        {
            var slots = only.Length > 0 ? only.ToList() : mesh.Materials.Select(m => m.Slot).Concat(mesh.OverrideMaterials.Select(m => m.Slot))
                .DefaultIfEmpty(0).Distinct().ToList();
            mesh.Materials.RemoveAll(m => slots.Contains(m.Slot));
            mesh.OverrideMaterials.RemoveAll(m => slots.Contains(m.Slot));
            foreach (var slot in slots)
                if (context.Material(material, slot) is { } exported) mesh.Materials.Add(exported);
            Replace(context, mesh.Children, material, only);
        }
    }
}
