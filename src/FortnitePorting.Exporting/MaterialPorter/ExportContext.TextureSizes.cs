using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Linq;
using CUE4Parse.UE4.Assets.Exports.Material;
using CUE4Parse_Conversion.Dto;
using CUE4Parse.UE4.Assets.Exports;
using CUE4Parse.UE4.Assets.Exports.SkeletalMesh;
using CUE4Parse.UE4.Assets.Exports.StaticMesh;
using CUE4Parse.UE4.Objects.Meshes;
using FortnitePorting.Exporting.Models;

namespace FortnitePorting.Exporting.Context;

public partial class ExportContext
{
    /// <summary>Each exported mesh's UV densities per section slot (UE's LocalUVDensities: world units per UV unit, by UV
    /// channel; null where the mesh has none), by its export path. Read by <see cref="MaterialPorter.TextureSizes"/>.</summary>
    public readonly ConcurrentDictionary<string, float[]?[]> MPUVDensities = new();

    /// <summary>A map's or prefab's textures below the cap and the materials sized (Size By Object), or null.</summary>
    public (Dictionary<string, int> Textures, List<string> Materials)? MapTextureSizes(EExportType type, IEnumerable<ExportMesh> meshes)
    {
        if (type is not (EExportType.World or EExportType.Prefab) || !Meta.Settings.MapTextureSizeByObject || TextureCap <= 0) return null;
        var watch = System.Diagnostics.Stopwatch.StartNew();
        var sizes = new MaterialPorter.TextureSizes(
            path => FileProvider.TryLoadPackageObject<UMaterialInterface>(path, out var m) ? m : null, MPUVDensities, TextureCap)
            .Of(meshes);
        if (sizes.Textures.Count > 0)
            Serilog.Log.Information("[Material Porter] texture sizes by object: {Below} textures below {Cap} ({Histogram}), {Materials} materials, {Ms} ms",
                sizes.Textures.Count, TextureCap,
                string.Join(", ", sizes.Textures.Values.GroupBy(v => v).OrderBy(g => g.Key).Select(g => $"{g.Key}: {g.Count()}")),
                sizes.Materials.Count, watch.ElapsedMilliseconds);
        return sizes;
    }

    private void NoteUVDensities<TVertex>(ExportMesh part, UObject mesh, MeshDto<TVertex> dto) where TVertex : struct, IMeshVertex
    {
        var infos = mesh switch
        {
            UStaticMesh s => s.StaticMaterials.Select(m => m.UVChannelData).ToArray(),
            USkeletalMesh k => k.SkeletalMaterials.Select(m => m.UVChannelData).ToArray(),
            _ => []
        };
        // the sections AddMeshMaterials numbers the slots by
        var lod = dto.LODs.FirstOrDefault(l => !l.IsNanite) ?? dto.LODs[0];
        MPUVDensities[part.Path] = lod.Sections.Select(section =>
            section.MaterialIndex >= 0 && section.MaterialIndex < infos.Length
            && infos[section.MaterialIndex] is { bInitialized: true, LocalUVDensities: { Length: 4 } d } ? d : null).ToArray();
    }
}
