using System;
using System.Collections.Generic;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;
using CUE4Parse.FileProvider;
using CUE4Parse.UE4.Assets.Exports;
using CUE4Parse.UE4.Assets.Exports.SkeletalMesh;
using CUE4Parse.UE4.Assets.Exports.StaticMesh;
using CUE4Parse.UE4.Objects.Core.Math;
using CUE4Parse.UE4.Objects.UObject;
using CUE4Parse.Utils;

namespace FortnitePorting.MaterialPorter;

// The meshes a material is shown on in the game files: meshes whose own slots hold it, and mesh components (blueprints,
// levels) that put it on theirs. Fortnite's asset registry ships without references, so the material's folder is read,
// then its parent's while no component was found (a component tells where and how big the game places the mesh).
public static class MaterialMeshes
{
    // Location/Rotation/Scale: the component's, relative to its actor (a mesh found by its own material: none);
    // Slots: those the component puts the material in (empty: all)
    public record Found(string MeshPath, string Via, FVector Location, FRotator Rotation, FVector Scale, int[] Slots);

    const int MaxPackages = 1500;
    const string OwnMaterial = "its own material";
    static readonly string[] MeshProperties = ["StaticMesh", "SkeletalMesh", "SkinnedAsset", "SkeletalMeshAsset"];

    public static async Task<List<Found>> FindAsync(IFileProvider provider, string materialFile, string materialPath, CancellationToken ct = default)
    {
        var folder = materialFile.SubstringBeforeLast("/");
        var found = new Dictionary<string, Found>(StringComparer.OrdinalIgnoreCase);
        for (var level = 0; level < 2 && folder.Contains('/'); level++, folder = folder.SubstringBeforeLast("/"))
        {
            foreach (var hit in await Task.Run(() => Search(provider, folder, materialPath, ct), ct))
                if (!found.TryGetValue(hit.MeshPath, out var had) || had.Via == OwnMaterial && hit.Via != OwnMaterial)
                    found[hit.MeshPath] = hit;
            if (found.Values.Any(f => f.Via != OwnMaterial)) break;
        }
        return found.Values.OrderBy(f => f.Via == OwnMaterial).ToList();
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
                        found[hit.MeshPath] = found.TryGetValue(hit.MeshPath, out var had) ? Shared(had, hit) : hit;
                }
                catch (Exception e)
                {
                    Exporting.MaterialPorter.Failures.Note("material meshes", file.Path, e);
                }
            }
        }
        return found.Values.ToList();
    }

    // a mesh several components show (pieces of a ring): only what they all share, else the actor's centre;
    // a component beats the mesh's own slots
    static Found Shared(Found a, Found b) => a.Via == OwnMaterial ? b : b.Via == OwnMaterial ? a : a with
    {
        Location = a.Location.Equals(b.Location) ? a.Location : FVector.ZeroVector,
        Rotation = a.Rotation.Equals(b.Rotation) ? a.Rotation : FRotator.ZeroRotator,
        Scale = a.Scale.Equals(b.Scale) ? a.Scale : FVector.OneVector,
        Slots = a.Slots.Union(b.Slots).Order().ToArray(),
    };

    static IEnumerable<Found> Hits(UObject? export, string materialPath, string owner)
    {
        bool Is(FPackageIndex? index) => index?.ResolvedObject?.GetPathName().Equals(materialPath, StringComparison.OrdinalIgnoreCase) == true;
        switch (export)
        {
            case UStaticMesh mesh when mesh.StaticMaterials.Any(m => Is(m.MaterialInterface)):
            case USkeletalMesh skeletal when skeletal.Materials.Any(Is):
                yield return new Found(export.GetPathName(), OwnMaterial, FVector.ZeroVector, FRotator.ZeroRotator, FVector.OneVector, []);
                yield break;
            case null:
                yield break;
        }
        var overrides = export.GetOrDefault("OverrideMaterials", Array.Empty<FPackageIndex?>());
        var slots = Enumerable.Range(0, overrides.Length).Where(i => Is(overrides[i])).ToArray();
        if (slots.Length == 0) yield break;
        foreach (var property in MeshProperties)
            if (export.GetOrDefault<FPackageIndex?>(property)?.ResolvedObject is { } mesh)
                yield return new Found(mesh.GetPathName(), owner, export.GetOrDefault("RelativeLocation", FVector.ZeroVector),
                    export.GetOrDefault("RelativeRotation", FRotator.ZeroRotator), export.GetOrDefault("RelativeScale3D", FVector.OneVector), slots);
    }
}
