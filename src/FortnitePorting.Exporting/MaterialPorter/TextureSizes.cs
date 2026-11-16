using System;
using System.Collections.Generic;
using System.Linq;
using CUE4Parse.UE4.Assets.Exports.Material;
using CUE4Parse.UE4.Objects.Core.Math;
using CUE4Parse.UE4.Objects.UObject;
using FortnitePorting.Exporting.Models;

namespace FortnitePorting.Exporting.MaterialPorter;

/// <summary>
/// The size each texture of a map or prefab is exported at, as UE's texture streaming decides it: a texture spans
/// LocalUVDensity / SamplingScale world units on a mesh (UMaterialInterface::GetTextureDensity; without a streaming entry
/// UV 0 at scale 1, FStreamingTextureLevelContext::ProcessMaterial), times the placement's largest scale. It gets the
/// texels that span needs at <see cref="TexelsPerUnit"/>, rounded up to a power of two, the largest of all its uses,
/// between <see cref="Smallest"/> and the cap. Uses that can't be sized (no UV density: landscapes, effects; texture
/// data; cube, array and volume textures) keep the cap; textures left at the cap aren't listed.
/// </summary>
public sealed class TextureSizes(Func<string, UMaterialInterface?> load, IReadOnlyDictionary<string, float[]?[]> densities, int cap)
{
    // texels per centimetre: one per pixel for the game's 1920-wide, 90 degree camera 4 m away (960 px / 400 cm);
    // 1024 px then spans ~4.3 m
    const float TexelsPerUnit = 2.4f;
    const int Smallest = 128;
    static readonly List<(int Uv, float Scale)> Fallback = [(0, 1f)];

    readonly Dictionary<string, int> sizes = new(StringComparer.OrdinalIgnoreCase);
    readonly HashSet<string> materials = new(StringComparer.OrdinalIgnoreCase);
    readonly Dictionary<string, Streaming?> streaming = new(StringComparer.OrdinalIgnoreCase);

    // a material's 2D textures with their streaming entries (UV channel, sampling scale), its others, its parameters' textures
    sealed record Streaming(Dictionary<string, List<(int Uv, float Scale)>> Textures, List<string> Others, Dictionary<string, string> Params);

    /// <summary>Textures below the cap (path -> pixels), and every material the sizes were worked out for.</summary>
    public (Dictionary<string, int> Textures, List<string> Materials) Of(IEnumerable<ExportMesh> meshes)
    {
        foreach (var mesh in meshes) Mesh(mesh, 1f);
        return (sizes.Where(kv => kv.Value < cap).ToDictionary(kv => kv.Key, kv => kv.Value), materials.ToList());
    }

    static float Largest(FVector s) => Math.Max(Math.Abs(s.X), Math.Max(Math.Abs(s.Y), Math.Abs(s.Z)));

    void Mesh(ExportMesh mesh, float parentScale)
    {
        var scale = parentScale * Largest(mesh.Scale);
        var placed = scale;
        if (mesh is MaterialPorterMesh { MPInstances: { } instances })
            for (var i = 0; i + 8 < instances.Transforms.Length; i += 9)
                placed = Math.Max(placed, scale * Largest(new FVector(instances.Transforms[i + 6], instances.Transforms[i + 7], instances.Transforms[i + 8])));
        placed = Math.Max(placed, mesh.Instances.Select(t => scale * Largest(t.Scale)).DefaultIfEmpty(0).Max());

        var slots = mesh is not MaterialPorterMesh { MPEffect: not null } && densities.TryGetValue(mesh.Path, out var d) ? d : null;
        // each slot's final material, as the plugin builds it (mesh_hooks.final_materials)
        var final = new Dictionary<int, ExportMaterial>();
        foreach (var m in mesh.Materials.Concat(mesh.OverrideMaterials)) final[m.Slot] = m;
        foreach (var (slot, material) in final)
            Material(material, slots is not null && slot >= 0 && slot < slots.Length ? slots[slot] : null, placed);
        foreach (var data in mesh.TextureData)
        {
            foreach (var t in new[] { data.Diffuse, data.Normal, data.Specular })
                Need(t?.Path, cap);
            if (data.OverrideMaterial is { } over) Material(over, null, placed);
        }
        foreach (var child in mesh.Children) Mesh(child, scale);
    }

    void Material(ExportMaterial material, float[]? uvDensity, float scale)
    {
        materials.Add(material.Path);
        var info = Info(material.Path);
        // textures a dynamic instance swaps in: sized as the parameter's own texture
        var swapped = (material as MaterialPorterMaterial)?.MPValues?.Textures ?? [];
        if (info is null)
        {
            foreach (var t in material.Textures) Need(t.Texture.Path, cap);
            foreach (var t in swapped.Values) Need(t, cap);
            return;
        }
        foreach (var other in info.Others) Need(other, cap);
        foreach (var (texture, uses) in info.Textures) Need(texture, Size(uses, uvDensity, scale));
        foreach (var (param, texture) in swapped)
            Need(texture, Size(info.Params.TryGetValue(param, out var own) && info.Textures.TryGetValue(own, out var uses) ? uses : Fallback,
                uvDensity, scale));
    }

    int Size(List<(int Uv, float Scale)> uses, float[]? uvDensity, float scale)
    {
        if (uvDensity is null) return cap;
        var span = 0f;
        foreach (var (uv, sampling) in uses)
        {
            if (uv < 0 || uv >= uvDensity.Length || uvDensity[uv] <= 0 || sampling <= 0) return cap;
            span = Math.Max(span, uvDensity[uv] / sampling);
        }
        var texels = span * scale * TexelsPerUnit;
        var size = Smallest;
        while (size < texels && size < cap) size *= 2;
        return Math.Min(size, cap);
    }

    void Need(string? path, int size)
    {
        if (string.IsNullOrEmpty(path)) return;
        sizes[path] = Math.Max(sizes.GetValueOrDefault(path), size);
    }

    Streaming? Info(string path)
    {
        if (streaming.TryGetValue(path, out var known)) return known;
        Streaming? info = null;
        if (load(path) is { } material)
        {
            // the textures it can draw by name: parameters (the instance's first), then its base material's references
            var textures = new Dictionary<string, List<(int, float)>>(StringComparer.OrdinalIgnoreCase);
            var byName = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            var others = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            var byParam = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            void Add(FPackageIndex? index, string? param = null)
            {
                if (index?.ResolvedObject is not { } o) return;
                var texture = o.GetPathName();
                if (param is not null) byParam.TryAdd(param, texture);
                if (o.Class?.Name.Text == "Texture2D")
                {
                    byName.TryAdd(o.Name.Text, texture);
                    textures.TryAdd(texture, []);
                }
                else others.Add(texture);
            }
            for (UMaterialInterface? m = material; m is not null; m = (m as UMaterialInstance)?.Parent?.Load<UMaterialInterface>())
            {
                if (m is UMaterialInstanceConstant mic)
                    foreach (var p in mic.TextureParameterValues) Add(p.ParameterValue, p.Name);
                if (m is UMaterial b)
                    foreach (var r in b.ReferencedTextures) Add(r);
            }
            foreach (var e in material.TextureStreamingData)
                if (byName.TryGetValue(e.TextureName.Text, out var texture))
                    textures[texture].Add((e.UVChannelIndex, e.SamplingScale));
            // without an entry UE streams a texture by UV 0 at scale 1
            foreach (var uses in textures.Values.Where(u => u.Count == 0)) uses.AddRange(Fallback);
            info = new Streaming(textures, others.ToList(), byParam);
        }
        streaming[path] = info;
        return info;
    }
}
