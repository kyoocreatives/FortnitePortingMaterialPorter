using System;
using System.Collections.Generic;
using System.Linq;
using CUE4Parse_Conversion.Dto;
using CUE4Parse_Conversion.Options;
using CUE4Parse.UE4.Assets.Exports;
using CUE4Parse.UE4.Assets.Exports.Actor;
using CUE4Parse.UE4.Assets.Exports.Animation;
using CUE4Parse.UE4.Assets.Exports.Component;
using CUE4Parse.UE4.Assets.Exports.Component.SkeletalMesh;
using CUE4Parse.UE4.Assets.Exports.Component.SplineMesh;
using CUE4Parse.UE4.Assets.Exports.Component.StaticMesh;
using CUE4Parse.UE4.Assets.Exports.Material;
using CUE4Parse.UE4.Assets.Exports.SkeletalMesh;
using CUE4Parse.UE4.Assets.Exports.StaticMesh;
using CUE4Parse.UE4.Assets.Objects;
using CUE4Parse.UE4.Objects.Core.Math;
using CUE4Parse.UE4.Objects.UObject;
using CUE4Parse.Utils;
using FortnitePorting.Exporting.Models;
using FortnitePorting.Shared.Extensions;

namespace FortnitePorting.Exporting.Context;

public partial class ExportContext
{
    // meshes already handled by this export, a null value means that the mesh has nothing to export
    private readonly Dictionary<string, ConvertedMesh?> MeshCache = [];

     public ExportMesh? Mesh(UObject obj)
    {
        return obj switch
        {
            USkeletalMesh skeletalMesh => Mesh(skeletalMesh),
            UStaticMesh staticMesh => Mesh(staticMesh),
            USkeleton skeleton => Skeleton(skeleton),
            _ => null
        };
    }
    
    public ExportMesh? Mesh(USkeletalMesh? mesh)
    {
        return Mesh<ExportMesh>(mesh);
    }
    
    public T? Mesh<T>(USkeletalMesh? mesh) where T : ExportMesh, new()
    {
        if (mesh is null) return null;

        try
        {
            return ConvertOnce(MeshKey(mesh), () =>
            {
                if (ExistingMesh(mesh) is { } existing) return existing;

                if (FileExportOptions.ExportMorphTargets)
                    mesh.PopulateMorphTargetVerticesData();

                using var dto = new SkeletalMeshDto(mesh, FileExportOptions.MeshQuality, FileExportOptions.NaniteMeshFormat);
                if (dto.LODs.Count <= 0) return null;

                var files = CreateMeshFormat().BuildSkeletalMesh(mesh.Name, mesh.GetPathName(), FileExportOptions, dto);
                return new ConvertedMesh(mesh.Name, ExportMeshFiles(mesh, files), LodCount(dto), MeshMaterials(dto));
            })?.ToExportMesh<T>();
        }
        catch (Exception)
        {
            return null;
        }
    }
    
    public ExportMesh? Mesh(UStaticMesh? mesh)
    {
        return Mesh<ExportMesh>(mesh);
    }
    
    public T? Mesh<T>(UStaticMesh? mesh) where T : ExportMesh, new()
    {
        if (mesh is null) return null;

        try
        {
            return ConvertOnce(MeshKey(mesh), () =>
            {
                var embeddedAsset = mesh.Owner?.Name.SubstringAfterLast("/") != mesh.Name;
                if (ExistingMesh(mesh, mesh, embeddedAsset, FileExportOptions.NaniteMeshFormat) is { } existing) return existing;

                using var dto = new StaticMeshDto(mesh, FileExportOptions.MeshQuality, FileExportOptions.NaniteMeshFormat);
                if (dto.LODs.Count <= 0) return null;

                var files = CreateMeshFormat().BuildStaticMesh(mesh.Name, mesh.GetPathName(), FileExportOptions, dto);
                return new ConvertedMesh(mesh.Name, ExportMeshFiles(mesh, files, embeddedAsset), LodCount(dto), MeshMaterials(dto));
            })?.ToExportMesh<T>();
        }
        catch (Exception)
        {
            return null;
        }
    }
    
    public ExportMesh? Skeleton(USkeleton? skeleton)
    {
        if (skeleton is null) return null;

        var exportMesh = new ExportMesh
        {
            Name = skeleton.Name,
            Path = Export(skeleton)
        };

        return exportMesh;
    }
    
    
    public ExportMesh? MeshComponent(UObject genericComponent)
    {
        return genericComponent switch
        {
            UInstancedStaticMeshComponent instancedStaticMeshComponent => MeshComponent(instancedStaticMeshComponent),
            USplineMeshComponent splineMeshComponent => MeshComponent(splineMeshComponent),
            UStaticMeshComponent staticMeshComponent => MeshComponent(staticMeshComponent),
            USkeletalMeshComponent skeletalMeshComponent => MeshComponent(skeletalMeshComponent),
            _ => null
        };
    }
    
    public ExportMesh? MeshComponent(USkeletalMeshComponent meshComponent)
    {
        var mesh = meshComponent.GetSkeletalMesh().Load<USkeletalMesh>();
        if (mesh is null) return null;

        var exportMesh = Mesh(mesh);
        if (exportMesh is null) return null;
        
        SetMeshComponentTransforms(exportMesh, meshComponent);

        var overrideMaterials = meshComponent.GetOrDefault("OverrideMaterials", Array.Empty<UMaterialInterface?>());
        for (var idx = 0; idx < overrideMaterials.Length; idx++)
        {
            var material = overrideMaterials[idx];
            if (material is null) continue;

            exportMesh.OverrideMaterials.AddIfNotNull(Material(material, idx));
        }

        return exportMesh;
    }
    
    public ExportMesh? MeshComponent(UStaticMeshComponent meshComponent)
    {
        var mesh = meshComponent.GetStaticMesh().Load<UStaticMesh>();
        if (mesh is null) return null;

        var exportMesh = meshComponent is USplineMeshComponent splineComp ? MeshComponent(splineComp) : Mesh(mesh);
        if (exportMesh is null) return null;
        
        SetMeshComponentTransforms(exportMesh, meshComponent);

        var overrideMaterials = meshComponent.GetOrDefault("OverrideMaterials", Array.Empty<UMaterialInterface?>());
        for (var idx = 0; idx < overrideMaterials.Length; idx++)
        {
            var material = overrideMaterials[idx];
            if (material is null) continue;
            
            exportMesh.OverrideMaterials.AddIfNotNull(Material(material, idx));
        }

        if (meshComponent.LODData?.FirstOrDefault()?.OverrideVertexColors is { } overrideVertexColors)
        {
            exportMesh.OverrideVertexColors = overrideVertexColors.Data;
        }

        return exportMesh;
    }

    public ExportMesh? MeshComponent(UInstancedStaticMeshComponent instanceComponent)
    {
        var mesh = instanceComponent.GetOrDefault<UStaticMesh?>("StaticMesh");
        var exportMesh = Mesh(mesh);
        if (exportMesh is null) return null;
                
        SetMeshComponentTransforms(exportMesh, instanceComponent);

        foreach (var instance in instanceComponent.PerInstanceSMData ?? [])
        {
            exportMesh.Instances.Add(new ExportTransform(instance.TransformData));
        }

        return exportMesh;
    }
    
    public ExportMesh? MeshComponent(USplineMeshComponent? mesh)
    {
        return MeshComponent<ExportMesh>(mesh);
    }
    
    public T? MeshComponent<T>(USplineMeshComponent? mesh) where T : ExportMesh, new()
    {
        if (mesh is null) return null;

        try
        {
            var staticMesh = mesh.GetStaticMesh().Load<UStaticMesh>();
            if (staticMesh is null) return null;

            // the same component can be instanced with different curves or meshes
            var key = $"{MeshKey(mesh)}|{mesh.GetMeshId()}|{MeshKey(staticMesh)}";
            return ConvertOnce(key, () =>
            {
                if (ExistingMesh(mesh, staticMesh, embeddedAsset: true, ENaniteMeshFormat.NoNanite) is { } existing) return existing;

                using var dto = new StaticMeshDto(mesh, FileExportOptions.MeshQuality);
                if (dto.LODs.Count <= 0) return null;

                var files = CreateMeshFormat().BuildStaticMesh(mesh.Name, mesh.GetPathName(), FileExportOptions, dto);
                return new ConvertedMesh(mesh.Name, ExportMeshFiles(mesh, files, embeddedAsset: true), LodCount(dto), MeshMaterials(dto));
            })?.ToExportMesh<T>();
        }
        catch (Exception)
        {
            return null;
        }
    }
    
    public void SetMeshComponentTransforms(ExportMesh exportMesh, USceneComponent meshComponent)
    {
        if (!exportMesh.IsEmpty)
        {
            var meshComponentAbsTransform = meshComponent.GetAbsoluteTransform();
            exportMesh.Location = meshComponentAbsTransform.Translation;
            exportMesh.Rotation = meshComponentAbsTransform.Rotator();
            exportMesh.Scale = meshComponentAbsTransform.Scale3D;
        }
        else
        {
            exportMesh.Location = meshComponent.GetOrDefault("RelativeLocation", FVector.ZeroVector);
            exportMesh.Rotation = meshComponent.GetOrDefault("RelativeRotation", FRotator.ZeroRotator);
            exportMesh.Scale = meshComponent.GetOrDefault("RelativeScale3D", FVector.OneVector);
        }
    }
    
    public ExportOverrideMorphTargets? OverrideMorphTargets(FStructFallback overrideData)
    {
        if (overrideData.TryGetValue<FName>(out var name, "Name") &&
            overrideData.TryGetValue<float>(out var value, "Value"))
            return new ExportOverrideMorphTargets(name.PlainText, value);

        return null;
    }

    private ExportMesh LandscapeMesh(ALandscapeProxy landscape)
    {
        return ConvertOnce(MeshKey(landscape), () =>
        {
            using var dto = new LandscapeMeshDto(landscape, ELandscapeFlags.Mesh);

            // landscapes are always written, even when the file exists
            var path = GetExportPath(landscape, MeshExtension(Meta.Settings.MeshFormat), embeddedAsset: true, excludeGamePath: Meta.CustomPath is not null);
            StartMeshWrite(landscape, path, () => CreateMeshFormat().BuildStaticMesh(landscape.Name, landscape.GetPathName(), FileExportOptions, dto), synchronous: true);

            return new ConvertedMesh(landscape.Name, PluginObjectPath(landscape, embeddedAsset: true, isNanite: false), LodCount(dto), MeshMaterials(dto));
        })!.ToExportMesh<ExportMesh>();
    }

    private ConvertedMesh? ConvertOnce(string key, Func<ConvertedMesh?> convert)
    {
        if (MeshCache.TryGetValue(key, out var cached)) return cached;

        // failures throw and are not cached
        return MeshCache[key] = convert();
    }

    private static string MeshKey(UObject mesh) => $"{mesh.Owner?.Name}|{mesh.GetPathName()}";

    private ConvertedMesh? ExistingMesh(USkeletalMesh mesh)
    {
        if (mesh.LODModels is not { } lods) return null;

        // same condition as SkeletalMeshDto, which only reads nanite data for meshes with morph targets
        var hasNanite = FileExportOptions.NaniteMeshFormat != ENaniteMeshFormat.NoNanite
            && mesh.Owner?.Provider?.ReadNaniteData == true
            && mesh.MorphTargets is { Length: > 0 }
            && mesh.NaniteResources is { PageStreamingStates.Length: > 0 };

        return ExistingMesh(mesh, embeddedAsset: false, hasNanite, lods.Length, i => lods[i].SkipLod,
            i => lods[i].Sections.Select(section => (int) section.MaterialIndex),
            mesh.SkeletalMaterials.Select(material => material.Material).ToArray());
    }

    private ConvertedMesh? ExistingMesh(UObject asset, UStaticMesh mesh, bool embeddedAsset, ENaniteMeshFormat naniteFormat)
    {
        if (mesh.RenderData is not { LODs: { } lods, Bounds: not null } renderData) return null;

        var hasNanite = naniteFormat != ENaniteMeshFormat.NoNanite
            && mesh.Owner?.Provider?.ReadNaniteData == true
            && renderData.NaniteResources is { PageStreamingStates.Length: > 0 };

        return ExistingMesh(asset, embeddedAsset, hasNanite, lods.Length, i => lods[i].SkipLod,
            i => lods[i].Sections.Select(section => section.MaterialIndex),
            mesh.StaticMaterials.Select(material => material.MaterialInterface).ToArray());
    }

    /// <summary>
    /// Describes a mesh whose files are already on disk without converting it.
    /// Returns null when the files are missing or outdated, or when only a conversion can tell what the mesh contains.
    /// </summary>
    private ConvertedMesh? ExistingMesh(UObject asset, bool embeddedAsset, bool hasNanite, int lodCount, Func<int, bool> skipLod,
        Func<int, IEnumerable<int>> sectionMaterials, FPackageIndex?[] materials)
    {
        if (!MeshFilesUpToDate(asset, embeddedAsset, hasNanite)) return null;

        var lods = Enumerable.Range(0, lodCount).Where(i => !skipLod(i)).ToArray();
        if (lods.Length == 0) return null;

        // same selection as EMeshQuality.GetRange in CUE4Parse
        var mainLod = FileExportOptions.MeshQuality is EMeshQuality.Lowest ? lods[^1] : lods[0];
        var numLods = FileExportOptions.MeshQuality is EMeshQuality.All ? lods.Length : 1;

        // same clamping as MeshLodDto
        var slots = sectionMaterials(mainLod)
            .Select(index => materials.Length > 0 ? materials[Math.Clamp(index, 0, materials.Length - 1)] : null);

        return new ConvertedMesh(asset.Name, PluginObjectPath(asset, embeddedAsset, hasNanite), numLods, SectionMaterials(slots));
    }

    private List<ExportMaterial> MeshMaterials<TVertex>(MeshDto<TVertex> dto) where TVertex : struct, IMeshVertex
    {
        var lod = dto.LODs.FirstOrDefault(l => !l.IsNanite) ?? dto.LODs[0];
        return SectionMaterials(lod.Sections.Select(section => dto.GetMaterial(section)?.Material));
    }

    private List<ExportMaterial> SectionMaterials(IEnumerable<FPackageIndex?> slots)
    {
        var materials = new List<ExportMaterial>();
        foreach (var (index, packageIndex) in slots.Enumerate())
        {
            if (packageIndex is null) continue;
            if (!packageIndex.TryLoad(out var materialObject)) continue;
            if (materialObject is not UMaterialInterface material) continue;

            materials.AddIfNotNull(Material(material, index));
        }

        return materials;
    }

    private static int LodCount<TVertex>(MeshDto<TVertex> dto) where TVertex : struct, IMeshVertex
    {
        var regular = dto.LODs.Count(lod => !lod.IsNanite);
        return regular > 0 ? regular : dto.LODs.Count;
    }

    private sealed record ConvertedMesh(string Name, string Path, int NumLods, List<ExportMaterial> Materials)
    {
        // every actor gets its own instance, since transforms, overrides and children are set on it afterwards
        public T ToExportMesh<T>() where T : ExportMesh, new()
        {
            var exportMesh = new T { Name = Name, Path = Path, NumLods = NumLods };
            exportMesh.Materials.AddRange(Materials.Select(material => material with { }));
            return exportMesh;
        }
    }
}
