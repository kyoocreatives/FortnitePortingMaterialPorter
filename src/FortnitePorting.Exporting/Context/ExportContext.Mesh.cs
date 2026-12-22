using System;
using System.Linq;
using CUE4Parse_Conversion.Dto;
using CUE4Parse_Conversion.Options;
using CUE4Parse.UE4.Assets.Exports;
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
using FortnitePorting.CUE4Parse.Extensions;
using FortnitePorting.Exporting.Models;
using FortnitePorting.Shared.Extensions;
using Serilog;

namespace FortnitePorting.Exporting.Context;

public partial class ExportContext
{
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

    public ExportMesh? Mesh(USkeletalMesh? mesh, bool includeDisabledMeshSections)
    {
        return Mesh<ExportMesh>(mesh, includeDisabledMeshSections);
    }
    
    public T? Mesh<T>(USkeletalMesh? mesh, bool includeDisabledMeshSections = false) where T : ExportMesh, new()
    {
        if (mesh is null) return null;
        T? owned = null; UefnSkeletalMesh(mesh, ref owned); if (owned != null) return owned;     // MP
        var mpStarted = System.Diagnostics.Stopwatch.GetTimestamp();     // MP

        var exportOptions = includeDisabledMeshSections
            ? Meta.Settings.CreateExportOptions(includeDisabledMeshSections: true)
            : FileExportOptions;

        try
        {
            if (exportOptions.ExportMorphTargets)
                mesh.PopulateMorphTargetVerticesData();

            using var convertedMesh = SkeletalDto(mesh, exportOptions);     // MP
            if (convertedMesh.LODs.Count <= 0) return null;

            var exportPart = new T
            {
                Name = mesh.Name,
                Path = MPExportMesh(mesh, convertedMesh.LODs.Any(l => l.IsNanite),
                    () => CreateMeshFormat().BuildSkeletalMesh(mesh.Name, mesh.GetPathName(), exportOptions, convertedMesh)),     // MP: built only when written
                NumLods = LodCount(convertedMesh)
            };
            MPTrace.Mesh(mesh, mpStarted);     // MP

            AddMeshMaterials(exportPart, convertedMesh);
            NoteUVDensities(exportPart, mesh, convertedMesh);     // MP: map texture sizes
            HideDisabledSections(exportPart, mesh, convertedMesh); // MP
            if (EffectsPick) MeshSockets(exportPart, mesh); // MP
            return exportPart;
        }
        catch (Exception e)
        {
            MaterialPorter.Failures.Note("mesh exports", mesh?.GetPathName() ?? "", e);   // MP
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
        T? owned = null; UefnStaticMesh(mesh, ref owned); if (owned != null) return owned;     // MP
        var mpStarted = System.Diagnostics.Stopwatch.GetTimestamp();     // MP

        try
        {
            using var convertedMesh = new StaticMeshDto(mesh, FileExportOptions);
            if (convertedMesh.LODs.Count <= 0) return null;

            var exportPart = new T
            {
                Name = mesh.Name,
                Path = MPExportMesh(mesh, convertedMesh.LODs.Any(l => l.IsNanite),
                    () => CreateMeshFormat().BuildStaticMesh(mesh.Name, mesh.GetPathName(), FileExportOptions, convertedMesh),
                    embeddedAsset: mesh.Owner?.Name.SubstringAfterLast("/") != mesh.Name),     // MP: built only when written
                NumLods = LodCount(convertedMesh)
            };
            MPTrace.Mesh(mesh, mpStarted);     // MP

            AddMeshMaterials(exportPart, convertedMesh);
            NoteUVDensities(exportPart, mesh, convertedMesh);     // MP: map texture sizes
            if (EffectsPick) MeshSockets(exportPart, mesh); // MP
            return exportPart;
        }
        catch (Exception e)
        {
            MaterialPorter.Failures.Note("mesh exports", mesh?.GetPathName() ?? "", e);   // MP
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
        meshComponent.GatherTemplateProperties();
        
        if (meshComponent.GetSkeletalMesh().LoadOrDefault<USkeletalMesh>() is not { } mesh) return null;

        var exportMesh = Mesh(mesh);
        if (exportMesh is null) return null;
        
        SetMeshComponentTransforms(exportMesh, meshComponent);

        var overrideMaterials = meshComponent.GetOrDefault("OverrideMaterials", Array.Empty<UMaterialInterface?>());
        for (var idx = 0; idx < overrideMaterials.Length; idx++)
        {
            var material = overrideMaterials[idx];
            if (material is null) continue;

            foreach (var slot in SectionSlots(exportMesh, idx))     // MP
                exportMesh.OverrideMaterials.AddIfNotNull(Material(material, slot));
        }

        return exportMesh;
    }
    
    public ExportMesh? MeshComponent(UStaticMeshComponent meshComponent)
    {
        meshComponent.GatherTemplateProperties();
        if (meshComponent.GetStaticMesh().LoadOrDefault<UStaticMesh>() is not { } mesh) return null;

        var exportMesh = meshComponent is USplineMeshComponent splineComp ? MeshComponent(splineComp) : Mesh(mesh);
        if (exportMesh is null) return null;
        exportMesh = MarkShadowProxy(exportMesh, meshComponent);     // MP
        
        SetMeshComponentTransforms(exportMesh, meshComponent);

        var overrideMaterials = meshComponent.GetOrDefault("OverrideMaterials", Array.Empty<UMaterialInterface?>());
        for (var idx = 0; idx < overrideMaterials.Length; idx++)
        {
            var material = overrideMaterials[idx];
            if (material is null) continue;
            
            foreach (var slot in SectionSlots(exportMesh, idx))     // MP
                exportMesh.OverrideMaterials.AddIfNotNull(Material(material, slot));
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
        var mpStarted = System.Diagnostics.Stopwatch.GetTimestamp();     // MP

        try
        {
            using var convertedMesh = new StaticMeshDto(mesh, FileExportOptions);
            if (convertedMesh.LODs.Count <= 0) return null;

            var exportPart = new T
            {
                Name = mesh.Name,
                Path = MPExportMesh(mesh, convertedMesh.LODs.Any(l => l.IsNanite),
                    () => CreateMeshFormat().BuildStaticMesh(mesh.Name, mesh.GetPathName(), FileExportOptions, convertedMesh),
                    embeddedAsset: true),     // MP: built only when written
                NumLods = LodCount(convertedMesh)
            };
            MPTrace.Mesh(mesh, mpStarted);     // MP

            AddMeshMaterials(exportPart, convertedMesh);
            NoteUVDensities(exportPart, mesh, convertedMesh);     // MP: map texture sizes
            if (EffectsPick) MeshSockets(exportPart, mesh); // MP
            return exportPart;
        }
        catch (Exception e)
        {
            MaterialPorter.Failures.Note("mesh exports", mesh?.GetPathName() ?? "", e);   // MP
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

    private void AddMeshMaterials<TVertex>(ExportMesh exportPart, MeshDto<TVertex> dto) where TVertex : struct, IMeshVertex
    {
        var lod = dto.LODs.FirstOrDefault(l => !l.IsNanite) ?? dto.LODs[0];
        foreach (var (index, section) in lod.Sections.Enumerate())
        {
            exportPart.SectionMaterials.Add(section.MaterialIndex);     // MP
            var slot = dto.GetMaterial(section);
            if (slot?.Material is not { } packageIndex) continue;
            if (!packageIndex.TryLoad(out var materialObject)) continue;
            if (materialObject is not UMaterialInterface material) continue;

            exportPart.Materials.AddIfNotNull(Material(material, index));
        }
    }

    private static int LodCount<TVertex>(MeshDto<TVertex> dto) where TVertex : struct, IMeshVertex
    {
        var regular = dto.LODs.Count(lod => !lod.IsNanite);
        return regular > 0 ? regular : dto.LODs.Count;
    }
}
