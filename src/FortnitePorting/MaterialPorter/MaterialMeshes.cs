using System;
using System.Collections.Generic;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;
using CUE4Parse.FileProvider;
using CUE4Parse.UE4.Assets.Exports;
using CUE4Parse.UE4.Assets.Exports.SkeletalMesh;
using CUE4Parse.UE4.Assets.Exports.StaticMesh;
using CUE4Parse.UE4.Objects.UObject;
using CUE4Parse.Utils;

namespace FortnitePorting.MaterialPorter;

// The meshes a material is shown on in the game files: meshes whose own slots hold it, and mesh components (blueprints,
// levels) that put it on theirs. Fortnite's asset registry ships without references, so the material's folder is read,
// then its parent's when that finds nothing.
public static class MaterialMeshes
{
    public record Found(string MeshPath, string Via);

    const int MaxPackages = 1500;
    static readonly string[] MeshProperties = ["StaticMesh", "SkeletalMesh", "SkinnedAsset", "SkeletalMeshAsset"];

    public static async Task<List<Found>> FindAsync(IFileProvider provider, string materialFile, string materialPath, CancellationToken ct = default)
    {
        var folder = materialFile.SubstringBeforeLast("/");
        for (var level = 0; level < 2 && folder.Contains('/'); level++, folder = folder.SubstringBeforeLast("/"))
        {
            var found = await Task.Run(() => Search(provider, folder, materialPath, ct), ct);
            if (found.Count > 0) return found;
        }
        return [];
    }

    static List<Found> Search(IFileProvider provider, string folder, string materialPath, CancellationToken ct)
    {
        var prefix = folder + "/";
        var packages = provider.Files.Values
            .Where(f => f.Path.StartsWith(prefix, StringComparison.OrdinalIgnoreCase) && f.Extension is "uasset" or "umap"
                        && !f.Path.EndsWith(".o.uasset", StringComparison.OrdinalIgnoreCase))
            .OrderBy(f => f.Path.Count(c => c == '/')).ThenBy(f => f.Path)
            .Take(MaxPackages);
        var found = new Dictionary<string, Found>(StringComparer.OrdinalIgnoreCase);
        foreach (var file in packages)
        {
            ct.ThrowIfCancellationRequested();
            if (!provider.TryLoadPackage(file.Path, out var package)) continue;
            for (var i = 0; i < package.ExportMapLength; i++)
            {
                if (package.ResolvePackageIndex(new FPackageIndex(package, i + 1)) is not { } export) continue;
                var type = export.Class?.Name.Text ?? "";
                if (type is not ("StaticMesh" or "SkeletalMesh") && !type.EndsWith("MeshComponent")) continue;
                try
                {
                    foreach (var hit in Hits(export.Load(), materialPath, file.PathWithoutExtension.SubstringAfterLast("/")))
                        found.TryAdd(hit.MeshPath, hit);
                }
                catch (Exception e)
                {
                    Exporting.MaterialPorter.Failures.Note("material meshes", file.Path, e);
                }
            }
        }
        return found.Values.ToList();
    }

    static IEnumerable<Found> Hits(UObject? export, string materialPath, string owner)
    {
        bool Is(FPackageIndex? index) => index?.ResolvedObject?.GetPathName().Equals(materialPath, StringComparison.OrdinalIgnoreCase) == true;
        switch (export)
        {
            case UStaticMesh mesh when mesh.StaticMaterials.Any(m => Is(m.MaterialInterface)):
            case USkeletalMesh skeletal when skeletal.Materials.Any(Is):
                yield return new Found(export.GetPathName(), "its own material");
                yield break;
            case null:
                yield break;
        }
        if (!export.GetOrDefault("OverrideMaterials", Array.Empty<FPackageIndex?>()).Any(Is)) yield break;
        foreach (var property in MeshProperties)
            if (export.GetOrDefault<FPackageIndex?>(property)?.ResolvedObject is { } mesh)
                yield return new Found(mesh.GetPathName(), owner);
    }
}
