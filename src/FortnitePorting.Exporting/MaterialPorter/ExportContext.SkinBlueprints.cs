using System;
using System.Collections.Generic;
using System.Linq;
using CUE4Parse.UE4.Assets.Exports;
using CUE4Parse.UE4.Assets.Exports.Component;
using CUE4Parse.UE4.Assets.Exports.Component.SkeletalMesh;
using CUE4Parse.UE4.Assets.Exports.Component.StaticMesh;
using CUE4Parse.UE4.Assets.Exports.SkeletalMesh;
using CUE4Parse.UE4.Objects.Core.Math;
using CUE4Parse.UE4.Objects.UObject;
using CUE4Parse.Utils;
using FortnitePorting.CUE4Parse.Extensions;
using FortnitePorting.Exporting.Models;
using FortnitePorting.Shared.Extensions;

namespace FortnitePorting.Exporting.Context;

// MP: Blueprints built around a skeletal mesh (UEFN character skins: the mesh with the skin's materials, accessories on
// its bones). Each component is placed through the construction script's tree, a bone socket included, as UE does.
public partial class ExportContext
{
    private List<ExportObject>? SkeletalConstructionScript(UObject constructionScript)
    {
        var allNodes = constructionScript.GetOrDefault("AllNodes", Array.Empty<UObject>());
        if (!allNodes.Any(n => n.GetOrDefault<UObject>("ComponentTemplate") is USkeletalMeshComponent)) return null;

        var objects = new List<ExportObject>();
        foreach (var root in constructionScript.GetOrDefault("RootNodes", Array.Empty<UObject>()))
            PlaceNode(root, FTransform.Identity, null, objects);
        return objects;
    }

    private void PlaceNode(UObject node, FTransform parentWorld, USkeletalMesh? parentMesh, List<ExportObject> objects)
    {
        var template = node.GetOrDefault<UObject>("ComponentTemplate");
        var world = parentWorld;
        USkeletalMesh? mesh = null;
        if (template is USceneComponent component)
        {
            component.GatherTemplateProperties();
            var local = new FTransform(component.GetOrDefault("RelativeRotation", FRotator.ZeroRotator),
                component.GetOrDefault("RelativeLocation", FVector.ZeroVector), component.GetOrDefault("RelativeScale3D", FVector.OneVector));
            var socket = node.GetOrDefault<FName>("AttachToName");
            world = local * SocketTransform(parentMesh, socket.Text) * parentWorld;

            var exportMesh = template switch
            {
                USkeletalMeshComponent skeletal => MeshComponent(skeletal),
                UStaticMeshComponent staticMesh => MeshComponent(staticMesh),
                _ => null
            };
            if (exportMesh != null)
            {
                exportMesh.Location = world.Translation;
                exportMesh.Rotation = world.Rotator();
                exportMesh.Scale = world.Scale3D;
                objects.Add(exportMesh);
            }
            mesh = (template as USkeletalMeshComponent)?.GetSkeletalMesh().LoadOrDefault<USkeletalMesh>();
        }

        foreach (var child in node.GetOrDefault("ChildNodes", Array.Empty<UObject>()))
            PlaceNode(child, world, mesh, objects);
    }

    // a bone's (or a mesh socket's) component-space transform on the reference pose, bone scales included
    private static FTransform SocketTransform(USkeletalMesh? mesh, string name)
    {
        if (mesh == null || string.IsNullOrEmpty(name) || name == "None") return FTransform.Identity;
        var offset = FTransform.Identity;
        var bone = name;
        foreach (var s in mesh.Sockets ?? [])
        {
            if (s.Load<USkeletalMeshSocket>() is not { } socket || !socket.SocketName.Text.Equals(name, StringComparison.OrdinalIgnoreCase)) continue;
            offset = new FTransform(socket.RelativeRotation, socket.RelativeLocation, socket.RelativeScale);
            bone = socket.BoneName.Text;
            break;
        }
        var rs = mesh.ReferenceSkeleton;
        var index = Array.FindIndex(rs.FinalRefBoneInfo, b => b.Name.Text.Equals(bone, StringComparison.OrdinalIgnoreCase));
        if (index < 0) return FTransform.Identity;
        var result = offset;
        for (var i = index; i >= 0; i = rs.FinalRefBoneInfo[i].ParentIndex)
            result *= rs.FinalRefBonePose[i];
        return result;
    }
}
