using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using CUE4Parse.GameTypes.FN.Assets.Exports;
using CUE4Parse.UE4.Assets.Exports;
using CUE4Parse.UE4.Assets.Exports.Animation;
using CUE4Parse.UE4.Assets.Exports.Component.SkeletalMesh;
using CUE4Parse.UE4.Assets.Exports.Component.StaticMesh;
using CUE4Parse.UE4.Assets.Exports.Material;
using CUE4Parse.UE4.Assets.Exports.SkeletalMesh;
using CUE4Parse.UE4.Assets.Exports.Texture;
using CUE4Parse.UE4.Assets.Objects;
using CUE4Parse.UE4.Objects.Core.Math;
using CUE4Parse.UE4.Objects.Engine;
using CUE4Parse.UE4.Objects.Engine.Animation;
using CUE4Parse.UE4.Objects.GameplayTags;
using CUE4Parse.UE4.Objects.UObject;
using CUE4Parse.Utils;
using FortnitePorting.CUE4Parse.Extensions;
using FortnitePorting.CUE4Parse.Models.Fortnite;
using FortnitePorting.CUE4Parse.Models.Fortnite.Enums;
using FortnitePorting.CUE4Parse.Models.Fortnite.Instructions;
using FortnitePorting.Exporting.Custom;
using FortnitePorting.Exporting.Models;
using FortnitePorting.Exporting.Models.Files.Meta;
using FortnitePorting.Exporting.Styles;
using FortnitePorting.Shared.Extensions;
using Path = System.IO.Path;
using FortnitePorting.Exporting.MaterialPorter;

namespace FortnitePorting.Exporting.Types;

public partial class MeshExport
{
    /// <summary>
    /// A time of day (EExportType.TimeOfDay): a day sequence actor's dome and clouds under the node its sky and
    /// day are built from (a collection listed alone: the actor that plays it).
    /// </summary>
    private void ExportTimeOfDay(UObject asset)
    {
        var listed = Unloaded.Read(asset, Context.Meta.Provider.Provider);
        var collection = listed is UBlueprintGeneratedClass ? null : listed;
        var actorClass = listed as UBlueprintGeneratedClass ?? TimeOfDay.ActorFor(listed, Context.Meta.Provider.Provider);
        if (actorClass is null) return;
        var dayName = TimeOfDay.DisplayName(listed);
        var root = new MaterialPorterMesh
        {
            Name = dayName, IsEmpty = true, MPTimeOfDay = TimeOfDay.Node(actorClass, collection, dayName),
        };
        foreach (var component in TimeOfDay.Components(actorClass))
        {
            if (Context.MeshComponent(component) is not { } exported) continue;
            // a slot left without a material (a dome mesh swapped in with an empty slot): the parent class's
            var slots = component.GetStaticMesh() is { IsNull: false } meshRef
                        && meshRef.TryLoad(out global::CUE4Parse.UE4.Assets.Exports.StaticMesh.UStaticMesh staticMesh) && staticMesh is not null
                ? staticMesh.StaticMaterials.Length : 0;
            foreach (var slot in Enumerable.Range(0, slots))
                if (!exported.Materials.Any(m => m.Slot == slot) && !exported.OverrideMaterials.Any(m => m.Slot == slot)
                    && TimeOfDay.Inherited(actorClass, TimeOfDay.ComponentName(component), slot) is { } inherited)
                    exported.OverrideMaterials.AddIfNotNull(Context.Material(inherited, slot));
            root.Children.Add(exported);
        }
        // a day that swaps the dome's material on an actor without a dome mesh: the generic dome to draw it on
        if (TimeOfDay.SwapsMaterial(root.MPTimeOfDay) && TimeOfDay.FallbackDome(actorClass, Context.Meta.Provider.Provider) is { } dome
            && Context.MeshComponent(dome) is { } domeMesh)
            root.Children.Add(domeMesh);
        Meshes.Add(root);
    }
}
