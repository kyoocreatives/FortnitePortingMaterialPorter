using System;
using System.Collections.Generic;
using System.Linq;
using CUE4Parse.UE4.Assets.Exports;
using CUE4Parse.UE4.Assets.Exports.Component;
using FortnitePorting.CUE4Parse.Models.Unreal.Lights;
using CUE4Parse.UE4.Assets.Exports.Component.SkeletalMesh;
using CUE4Parse.UE4.Assets.Exports.Component.StaticMesh;
using CUE4Parse.UE4.Assets.Exports.Material;
using CUE4Parse.UE4.Assets.Objects;
using CUE4Parse.UE4.Objects.Core.Math;
using CUE4Parse.UE4.Objects.Engine;
using CUE4Parse.UE4.Objects.UObject;
using FortnitePorting.Exporting.MaterialPorter;
using FortnitePorting.CUE4Parse.Extensions;
using FortnitePorting.Exporting.Models;
using FortnitePorting.Shared.Extensions;

namespace FortnitePorting.Exporting.Context;

/// <summary>
/// MP: a gameplay actor whole (the storm, a deployed shield bubble). Every component its class chain builds (construction
/// scripts and inherited overrides, a child class's own winning), placed through its attach parents; child actor components
/// and the actors its defaults spawn, placed the same way; post process blendables as post process materials. Values its
/// graph sets at run time come from ActorSpawns.
/// </summary>
public partial class ExportContext
{
    private sealed record ActorPart(string Var, UObject Template, string? Parent);

    /// <summary>The actor's objects, relative to its root; with spawns, the actors it spawns and plays with too (a prop or placed actor leaves them out).</summary>
    public List<ExportObject> WholeActor(UBlueprintGeneratedClass actorClass, bool spawns = false)
        => WholeActor(actorClass, FTransform.Identity, spawns ? 0 : ActorSpawns.MostDepth, new HashSet<string>(StringComparer.OrdinalIgnoreCase));

    /// <summary>The drawn actors a class's defaults spawn (a projectile's deployed BGA), whole, at the origin.</summary>
    public List<ExportObject> SpawnedActors(UBlueprintGeneratedClass actorClass)
    {
        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase) { actorClass.GetPathName() };
        return ActorSpawns.Spawned(ActorSpawns.Chain(actorClass))
            .SelectMany(spawned => WholeActor(spawned, FTransform.Identity, 1, seen)).ToList();
    }

    /// <summary>The actors an item's projectile deploys (a shield bubble's dome), whole, at the item's origin.</summary>
    public List<ExportObject> ItemDeploys(UObject item)
    {
        try
        {
            return ItemEffects.Projectile(item) is { } projectile ? SpawnedActors(projectile) : [];
        }
        catch (Exception e)
        {
            Serilog.Log.Warning("[Material Porter] {Item}: what it deploys wasn't read ({Error})", item.Name, e.Message);
            return [];
        }
    }

    private List<ExportObject> WholeActor(UBlueprintGeneratedClass actorClass, FTransform at, int depth, HashSet<string> seen)
    {
        var objects = new List<ExportObject>();
        if (seen.Count >= ActorSpawns.MostActors || !seen.Add(actorClass.GetPathName())) return objects;
        var chain = ActorSpawns.Chain(actorClass);
        var defaults = ActorSpawns.Defaults(chain);

        // a skin built around a skeletal mesh keeps its own placement (sockets on bones)
        if (actorClass.GetOrDefault<UObject?>("SimpleConstructionScript") is { } ownScript && SkeletalConstructionScript(ownScript) is { } skin)
        {
            objects.AddRange(skin);
            objects.AddRange(BlueprintEffects(actorClass));
        }
        else
        {
            var parts = ActorParts(chain);
            var worlds = new Dictionary<string, FTransform>(StringComparer.OrdinalIgnoreCase);
            foreach (var part in parts.Values)
            {
                try
                {
                    objects.AddRange(PartObjects(part, PartWorld(part.Var, parts, worlds, chain, defaults) * at, depth, seen));
                }
                catch (Exception e)
                {
                    Serilog.Log.Warning("[Material Porter] {Actor}: its {Component} wasn't read ({Error})", actorClass.Name, part.Var, e.Message);
                }
            }
        }

        // native components the class defaults hold (a building's StaticMeshComponent)
        if (defaults.FirstOrDefault() is { } classDefaults)
            objects.AddRange(Placed(Actor(classDefaults, loadTemplate: false), at));
        foreach (var settings in defaults.SelectMany(PostProcessSettings).Take(1))
            objects.AddIfNotNull(PostProcessNode(actorClass.Name, settings, at));

        if (depth < ActorSpawns.MostDepth)
        {
            foreach (var spawned in ActorSpawns.Spawned(chain))
                objects.AddRange(WholeActor(spawned, at, depth + 1, seen));
            foreach (var (pattern, companion) in ActorSpawns.Companions)
                if (chain.Any(c => pattern.IsMatch(c.Name)) && FileProvider.TryLoadPackageObject(companion, out var loaded)
                    && loaded is UBlueprintGeneratedClass companionClass)
                    objects.AddRange(WholeActor(companionClass, at, depth + 1, seen));
        }
        return objects;
    }

    /// <summary>The chain's components by variable name with their attach parent: construction script nodes, a child class's inherited override in place of its template.</summary>
    private static Dictionary<string, ActorPart> ActorParts(List<UBlueprintGeneratedClass> chain)
    {
        var parts = new Dictionary<string, ActorPart>(StringComparer.OrdinalIgnoreCase);
        var overrides = new Dictionary<string, UObject>(StringComparer.OrdinalIgnoreCase);
        foreach (var c in chain)
        {
            foreach (var record in c.GetOrDefault<UObject?>("InheritableComponentHandler")?.GetOrDefault("Records", Array.Empty<FStructFallback>()) ?? [])
            {
                var name = record.GetOrDefault<FStructFallback?>("ComponentKey")?.GetOrDefault<FName>("SCSVariableName").Text;
                if (!string.IsNullOrEmpty(name) && record.GetOrDefault<UObject?>("ComponentTemplate") is { } template)
                    overrides.TryAdd(name, template);
            }
            if (c.GetOrDefault<UObject?>("SimpleConstructionScript") is not { } script) continue;
            var nodes = script.GetOrDefault("AllNodes", Array.Empty<UObject>());
            var parentOf = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
            foreach (var node in nodes)
                foreach (var child in node.GetOrDefault("ChildNodes", Array.Empty<UObject>()))
                    parentOf.TryAdd(child.GetOrDefault<FName>("InternalVariableName").Text, node.GetOrDefault<FName>("InternalVariableName").Text);
            foreach (var node in nodes)
            {
                var name = node.GetOrDefault<FName>("InternalVariableName").Text;
                if (string.IsNullOrEmpty(name) || node.GetOrDefault<UObject?>("ComponentTemplate") is not { } template) continue;
                var parent = parentOf.GetValueOrDefault(name) ?? node.GetOrDefault<FName>("ParentComponentOrVariableName").Text;
                parts.TryAdd(name, new ActorPart(name, overrides.GetValueOrDefault(name) ?? template, parent is "None" or "" ? null : parent));
            }
        }
        return parts;
    }

    // a component's transform in the actor, through its attach parents; a run-time scale (ActorSpawns.RuntimeScales) on its own
    private FTransform PartWorld(string name, Dictionary<string, ActorPart> parts, Dictionary<string, FTransform> worlds,
        List<UBlueprintGeneratedClass> chain, List<UObject> defaults, int guard = 0)
    {
        if (worlds.TryGetValue(name, out var known)) return known;
        if (!parts.TryGetValue(name, out var part) || guard > 32) return FTransform.Identity;
        var scale = Inherited(part.Template, "RelativeScale3D", FVector.OneVector);
        foreach (var (pattern, component, scaleBy) in ActorSpawns.RuntimeScales)
            if (component.Equals(name, StringComparison.OrdinalIgnoreCase) && chain.Any(c => pattern.IsMatch(c.Name))
                && defaults.Select(d => d.Properties.FirstOrDefault(p => p.Name.Text == scaleBy)?.Tag?.GenericValue).FirstOrDefault(v => v is not null) is { } value
                && ActorSpawns.Scalable(value, FileProvider) is { } factor and > 0)
            {
                scale *= factor;
                Serilog.Log.Information("[Material Porter] {Actor}: {Component} scaled by {ScaleBy} = {Factor}", chain[0].Name, name, scaleBy, factor);
            }
        var local = new FTransform(Inherited(part.Template, "RelativeRotation", FRotator.ZeroRotator),
            Inherited(part.Template, "RelativeLocation", FVector.ZeroVector), scale);
        var world = part.Parent is { } parent ? local * PartWorld(parent, parts, worlds, chain, defaults, guard + 1) : local;
        return worlds[name] = world;
    }

    // a value from the component or the templates it overrides
    private static T Inherited<T>(UObject component, string name, T fallback)
    {
        for (var (o, guard) = (component, 0); o is not null && guard < 8; o = o.Template?.Load(), guard++)
            if (o.TryGetValue(out T value, name)) return value;
        return fallback;
    }

    private IEnumerable<ExportObject> PartObjects(ActorPart part, FTransform world, int depth, HashSet<string> seen)
    {
        var template = part.Template;
        if (!Inherited(template, "bVisible", true) || Inherited(template, "bHiddenInGame", false)) return [];
        switch (template)
        {
            case UStaticMeshComponent or USkeletalMeshComponent:
                return MeshComponent(template) is { } mesh ? At([mesh], world) : [];
            case ULightComponentBase light:
                return LightComponent(light) is { } exportLight ? At([exportLight], world) : [];
            case UGeometryCollectionComponent geometry:
                return GeometryCollectionComponent(geometry);
        }
        switch (template.ExportType)
        {
            case var type when type.EndsWith("NiagaraComponent", StringComparison.Ordinal):
                return NiagaraComponentEffect(template) is { } effect ? At([effect], world) : [];
            case "PostProcessComponent":
                return Inherited<FStructFallback?>(template, "Settings", null) is { } settings
                    && PostProcessNode(part.Var, settings, world) is { } node ? [node] : [];
            case "ChildActorComponent":
                return Inherited<UBlueprintGeneratedClass?>(template, "ChildActorClass", null) is { } child
                    ? WholeActor(child, world, depth + 1, seen) : [];
        }
        return [];
    }

    // a component's objects at its transform in the actor (in place of the relative one they carry)
    private static IEnumerable<ExportObject> At(IEnumerable<ExportObject> objects, FTransform world)
    {
        foreach (var o in objects)
        {
            o.Location = world.Translation;
            o.Rotation = world.Rotator();
            o.Scale = world.Scale3D;
            yield return o;
        }
    }

    // objects moved by a transform (their own one kept under it)
    private static IEnumerable<ExportObject> Placed(IEnumerable<ExportObject> objects, FTransform at)
    {
        foreach (var o in objects)
        {
            var own = new FTransform(o.Rotation, o.Location, o.Scale) * at;
            o.Location = own.Translation;
            o.Rotation = own.Rotator();
            o.Scale = own.Scale3D;
            yield return o;
        }
    }

    // post process settings structs a class default holds (a camera modifier cue's "Post Process Settings")
    private static IEnumerable<FStructFallback> PostProcessSettings(UObject defaults)
        => defaults.Properties.Select(p => p.Tag?.GenericValue).OfType<FScriptStruct>().Select(s => s.StructType).OfType<FStructFallback>()
            .Where(s => s.TryGetValue(out FStructFallback _, "WeightedBlendables"));

    /// <summary>A post process: its blendable materials (weight above 0) and the settings it overrides (grading, bloom, exposure), on an empty node; null when it sets nothing.</summary>
    private MaterialPorterMesh? PostProcessNode(string name, FStructFallback settings, FTransform at)
    {
        var blendables = settings.GetOrDefault<FStructFallback?>("WeightedBlendables")?.GetOrDefault("Array", Array.Empty<FStructFallback>()) ?? [];
        var materials = new List<ExportMaterial>();
        foreach (var blendable in blendables)
            if (blendable.GetOrDefault("Weight", 1f) > 0 && blendable.GetOrDefault<UObject?>("Object") is UMaterialInterface material)
                materials.AddIfNotNull(Material(material, materials.Count));
        var overrides = new Dictionary<string, object>();
        foreach (var property in settings.Properties)
        {
            var flag = property.Name.Text;
            if (!flag.StartsWith("bOverride_", StringComparison.Ordinal) || property.Tag?.GenericValue is not true) continue;
            var key = flag["bOverride_".Length..];
            object? value = settings.Properties.FirstOrDefault(p => p.Name.Text == key)?.Tag?.GenericValue switch
            {
                float f => f,
                int i => i,
                bool b => b,
                FScriptStruct { StructType: FVector4 v } => new[] { v.X, v.Y, v.Z, v.W },
                FScriptStruct { StructType: FLinearColor c } => new[] { c.R, c.G, c.B, c.A },
                FScriptStruct { StructType: FVector v } => new[] { v.X, v.Y, v.Z },
                FName n => n.Text,
                string text => text,
                _ => null,
            };
            if (value is not null) overrides[key] = value;
        }
        if (materials.Count == 0 && overrides.Count == 0) return null;
        var node = new MaterialPorterMesh
        {
            Name = name + " post process", IsEmpty = true,
            MPPostMaterials = materials.Count > 0 ? materials : null,
            MPPostSettings = overrides.Count > 0 ? overrides : null,
        };
        return Placed([node], at).OfType<MaterialPorterMesh>().First();
    }
}
