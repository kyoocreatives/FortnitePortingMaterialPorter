using System;
using System.Collections.Generic;
using System.Linq;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using CUE4Parse.FileProvider;
using CUE4Parse.UE4.Assets;
using CUE4Parse.UE4.Assets.Exports;
using CUE4Parse.UE4.Assets.Exports.Component.StaticMesh;
using CUE4Parse.UE4.Assets.Exports.Material;
using CUE4Parse.UE4.Assets.Exports.StaticMesh;
using CUE4Parse.UE4.Assets.Objects;
using CUE4Parse.UE4.Objects.Engine;
using CUE4Parse.UE4.Objects.UObject;
using FortnitePorting.CUE4Parse.Extensions;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;

namespace FortnitePorting.Exporting.MaterialPorter;

/// <summary>
/// Material Porter fork: Fortnite's time of day (a TODM). A day sequence actor (DSA_*, a
/// FortDaySequenceActor Blueprint) carries the sky dome, the baked clouds, the sun, the sky light,
/// the atmosphere and the height fog; the day sequences of its collection key them over the day.
/// It exports as the actor's meshes (dome and clouds, where its classes put them) under a node the
/// plugin builds the sky and the day from (<see cref="Node"/>): the actor's class chain and the
/// sequences its collections always play, as CUE4Parse reads them.
/// </summary>
public static class TimeOfDay
{
    public sealed record Outline(string? Class) : Unloaded.IOutline;

    static readonly JsonSerializerSettings Ser = new() { ReferenceLoopHandling = ReferenceLoopHandling.Ignore };

    static bool IsActor(string name) =>
        (name.StartsWith("DSA_", StringComparison.OrdinalIgnoreCase) || name.StartsWith("BP_DaySequence_", StringComparison.OrdinalIgnoreCase))
        && !name.EndsWith("_Parent", StringComparison.OrdinalIgnoreCase) && !name.EndsWith("_UtilityMacros", StringComparison.OrdinalIgnoreCase);

    /// <summary>The time of day managers before day sequences (Chapters 1 to 3: TODM_*), but test and disabled ones.</summary>
    static bool IsLegacy(string name) =>
        name.StartsWith("TODM_", StringComparison.OrdinalIgnoreCase)
        && !Regex.IsMatch(name, "Disabled|Capture|sidewaysTest|STATIC_SKYLIGHT|WeatherComp|_Child$", RegexOptions.IgnoreCase);

    /// <summary>
    /// What the tab lists: every day sequence actor's class (DSA_X_C in DSA_X, LEGO's BP_DaySequence_X),
    /// but the parents the others derive from; and every day sequence collection (DSCA_*) none of
    /// them plays - Chapter 4's, UEFN's, LEGO's arenas and caves, which levels give a generic actor.
    /// </summary>
    public static List<(string Package, string Name)> Listed(IFileProvider provider)
    {
        var found = new Dictionary<string, (string, string)>(StringComparer.OrdinalIgnoreCase);
        var collections = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        var actors = new List<string>();
        foreach (var path in provider.Files.Keys)
        {
            if (!path.EndsWith(".uasset", StringComparison.OrdinalIgnoreCase) || path.EndsWith(".o.uasset", StringComparison.OrdinalIgnoreCase)) continue;
            var name = path[(path.LastIndexOf('/') + 1)..^".uasset".Length];
            var package = Effects.MountPath(path[..^".uasset".Length]);
            if (name.StartsWith("DSCA_", StringComparison.OrdinalIgnoreCase))
                collections[package] = name;
            else if (IsLegacy(name))
                found.TryAdd(package, (package, name + "_C"));
            else if (name.StartsWith("DSA_", StringComparison.OrdinalIgnoreCase) || name.StartsWith("BP_DaySequence_", StringComparison.OrdinalIgnoreCase))
            {
                actors.Add(package);
                if (IsActor(name)) found.TryAdd(package, (package, name + "_C"));
            }
        }
        // the collections the actors (and their parents) play
        var played = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach (var actor in actors)
        {
            try
            {
                foreach (var export in provider.LoadPackage(actor).GetExports())
                    if (export.Name.StartsWith("Default__") && export.TryGetValue(out UObject[] used, "DaySequenceCollections"))
                        foreach (var c in used)
                            if (c is not null) played.Add(c.Name);
            }
            catch (Exception)
            {
                // an actor that doesn't read leaves its collections listed
            }
        }
        foreach (var (package, name) in collections)
            if (!played.Contains(name)) found.TryAdd(package, (package, name));
        return found.Values.ToList();
    }

    /// <summary>The actor a collection listed alone is played by: LEGO's for LEGO's, the generic one (BP_TODM) for the rest.</summary>
    public static UBlueprintGeneratedClass? ActorFor(UObject collection, IFileProvider provider)
    {
        var path = collection.GetPathName();
        // the Blueprint that plays it, where one does under another name (Chapter 4's BP_Asteria_DaySequence): its
        // components are the ones the sequences bind (PostProcess_01...)
        foreach (var file in provider.Files.Keys)
        {
            if (!file.EndsWith(".uasset", StringComparison.OrdinalIgnoreCase) || file.EndsWith(".o.uasset", StringComparison.OrdinalIgnoreCase)) continue;
            var name = file[(file.LastIndexOf('/') + 1)..^".uasset".Length];
            if (!Regex.IsMatch(name, "^(BP|UEFN)_.*(DaySequence|TODM)", RegexOptions.IgnoreCase)) continue;
            var package = Effects.MountPath(file[..^".uasset".Length]);
            try
            {
                foreach (var export in provider.LoadPackage(package).GetExports())
                    if (export.Name.StartsWith("Default__") && export.TryGetValue(out UObject[] used, "DaySequenceCollections")
                        && used.Any(c => c is not null && c.GetPathName().Equals(path, StringComparison.OrdinalIgnoreCase))
                        && provider.LoadPackageObject(package + "." + name + "_C") is UBlueprintGeneratedClass player)
                        return player;
            }
            catch (Exception)
            {
                // not an actor that reads
            }
        }
        var candidates = path.Contains("/Juno", StringComparison.OrdinalIgnoreCase)
            ? collection.Name.Contains("Sprout", StringComparison.OrdinalIgnoreCase)
                ? new[] { "BP_DaySequence_Sprout", "BP_DaySequence_Juno" }
                : new[] { "BP_DaySequence_Juno" }
            : new[] { "BP_TODM" };
        foreach (var name in candidates)
        {
            var file = provider.Files.Keys.FirstOrDefault(f => f.EndsWith("/" + name + ".uasset", StringComparison.OrdinalIgnoreCase));
            if (file is null) continue;
            if (provider.LoadPackageObject(Effects.MountPath(file[..^".uasset".Length]) + "." + name + "_C") is UBlueprintGeneratedClass cls)
                return cls;
        }
        return null;
    }

    /// <summary>The class of the package's object of that name, from its export map.</summary>
    public static async Task<Unloaded.IOutline?> ReadOutline(IFileProvider provider, string package, string name)
    {
        try
        {
            var loaded = await provider.LoadPackageAsync(package);
            for (var i = 0; i < loaded.ExportMapLength; i++)
                if (loaded.ResolvePackageIndex(new FPackageIndex(loaded, i + 1)) is { } export && export.Name.Text.Equals(name, StringComparison.OrdinalIgnoreCase))
                    return new Outline(export.Class?.Name.Text);
            return new Outline(null);
        }
        catch (Exception)
        {
            return null;
        }
    }

    /// <summary>
    /// "Chapter 7 Season 4" for DSA_BR_Ch7S4, "Chapter 6 Season 4 FNM25" for DSA_BR_Ch6S4_FNM25, "Chapter 4"
    /// for DSCA_Asteria, "LEGO Fortnite" for BP_DaySequence_Juno, "LEGO Cave Ice" for DSCA_Juno_CaveIce;
    /// the rest by name.
    /// </summary>
    public static string DisplayName(UObject asset)
    {
        var name = Regex.Replace(Regex.Replace(asset.Name, "_C$", ""), "^(DSA_|DSCA_|BP_DaySequence_)", "");
        var path = asset.GetPathName();
        if (name.StartsWith("TODM_", StringComparison.OrdinalIgnoreCase))
        {
            var legacy = name[5..];
            return legacy.ToLowerInvariant() switch
            {
                "br" => "Chapter 1-2 (Battle Royale)",
                "br_s8" => "Chapter 1 Season 8",
                "br_halloween" => "Chapter 1-2 Fortnitemares",
                "br_s14" => "Chapter 2 Season 4",
                "br_artemis" => "Chapter 3",
                "papaya" => "Party Royale",
                "creative" => "Creative (Chapter 1-3)",
                "bluecheese_evergreen" => "BlueCheese Evergreen (LTM)",
                "weathercomp_tempest" => "Tempest Weather",
                _ => legacy.Replace('_', ' ') + " (Chapter 1-3)",
            };
        }
        if (path.Contains("/Juno", StringComparison.OrdinalIgnoreCase))
        {
            var rest = Regex.Replace(name, "^Juno_?", "");
            return rest.Length == 0 ? "LEGO Fortnite" : "LEGO " + Regex.Replace(rest.Replace('_', ' '), "([a-z])([A-Z])", "$1 $2");
        }
        if (name.Equals("Asteria", StringComparison.OrdinalIgnoreCase)) return "Chapter 4";
        var ch = Regex.Match(name, @"^Ch(\d+)_UEFN$", RegexOptions.IgnoreCase);
        if (ch.Success) return $"Chapter {ch.Groups[1].Value} (UEFN)";
        var m = Regex.Match(name, @"^(BR|UEFN)_Ch(\d+)S(\d+)(?:_(.*))?$", RegexOptions.IgnoreCase);
        if (!m.Success) return name.Replace('_', ' ');
        var tail = m.Groups[4].Success ? " " + m.Groups[4].Value.Replace('_', ' ') : "";
        var uefn = m.Groups[1].Value.Equals("UEFN", StringComparison.OrdinalIgnoreCase) ? " (UEFN)" : "";
        return $"Chapter {m.Groups[2].Value} Season {m.Groups[3].Value}{tail}{uefn}";
    }

    public static string Describe(UObject asset)
    {
        var path = asset.GetPathName();
        return path[..Math.Max(0, path.LastIndexOf('/'))];
    }

    /// <summary>The class and its Blueprint parents, child first.</summary>
    public static List<UBlueprintGeneratedClass> Chain(UBlueprintGeneratedClass cls)
    {
        var chain = new List<UBlueprintGeneratedClass>();
        for (UStruct? cur = cls; cur is UBlueprintGeneratedClass bp && chain.Count < 16; cur = bp.SuperStruct?.Load<UStruct>())
            chain.Add(bp);
        return chain;
    }

    /// <summary>A class's own static mesh component objects: its class default object's subobjects, its construction script's templates, its overrides of inherited ones.</summary>
    static IEnumerable<UObject> ClassComponents(UBlueprintGeneratedClass bp)
    {
        if (bp.Owner is { } package)
            foreach (var export in package.GetExports())
                if (export is UStaticMeshComponent && export.Outer?.Name.Text.StartsWith("Default__") == true) yield return export;
        if (bp.TryGetValue(out UObject construction, "SimpleConstructionScript"))
            foreach (var node in construction.GetOrDefault("AllNodes", Array.Empty<UObject>()))
                if (node.GetOrDefault<UObject>("ComponentTemplate") is { } template) yield return template;
        if (bp.TryGetValue(out UObject handler, "InheritableComponentHandler"))
            foreach (var record in handler.GetOrDefault("Records", Array.Empty<FStructFallback>()))
                if (record.GetOrDefault<UObject>("ComponentTemplate") is { } template) yield return template;
    }

    static string Key(UObject component) => component.Name.Replace("_GEN_VARIABLE", "");

    /// <summary>
    /// The actor's static mesh components: its class default object's (the sky dome is a native one),
    /// its construction script's and the overrides of inherited ones, a child's over its parent's by
    /// name, each with what its templates set.
    /// </summary>
    public static List<UStaticMeshComponent> Components(UBlueprintGeneratedClass cls)
    {
        var byName = new Dictionary<string, UStaticMeshComponent>(StringComparer.OrdinalIgnoreCase);
        foreach (var bp in Chain(cls))
            foreach (var component in ClassComponents(bp))
            {
                if (component is not UStaticMeshComponent mesh || byName.ContainsKey(Key(mesh))) continue;
                mesh.GatherTemplateProperties();
                byName[Key(mesh)] = mesh;
            }
        return byName.Values.Where(c => c.GetStaticMesh() is { IsNull: false }).ToList();
    }

    /// <summary>
    /// The material a component's slot is left without (no override there, none on its mesh: Festival
    /// S15's dome swaps in a mesh with an empty slot): the nearest parent class's same component's,
    /// its override else its mesh's - a sky rather than UE's grid.
    /// </summary>
    public static UMaterialInterface? Inherited(UBlueprintGeneratedClass cls, string component, int slot)
    {
        foreach (var bp in Chain(cls).Skip(1))
            foreach (var c in ClassComponents(bp))
            {
                if (c is not UStaticMeshComponent mesh || !Key(mesh).Equals(component, StringComparison.OrdinalIgnoreCase)) continue;
                var overrides = mesh.GetOrDefault("OverrideMaterials", Array.Empty<UMaterialInterface?>());
                if (slot < overrides.Length && overrides[slot] is { } own) return own;
                if (mesh.GetStaticMesh() is { IsNull: false } meshRef && meshRef.TryLoad(out UStaticMesh? sm) && sm is not null
                    && slot < sm.StaticMaterials.Length && sm.StaticMaterials[slot].MaterialInterface?.TryLoad(out UMaterialInterface? meshMaterial) == true && meshMaterial is not null)
                    return meshMaterial;
            }
        return null;
    }

    public static string ComponentName(UObject component) => Key(component);

    const string GenericActor = "/Game/TimeOfDay/TODM_Sequence/Blueprint/BP_DaySequence.BP_DaySequence_C";

    /// <summary>
    /// A dome for an actor whose SkyDome has no mesh of its own (BP_TODM, which plays Chapter 4's, UEFN's and Del Mar's
    /// collections lone: the mesh is the native class's, not in its packages): BP_DaySequence's SkyDome, the generic
    /// day's dome, so the sequences' dome material swaps draw on something. Null when the actor has its own.
    /// </summary>
    public static UStaticMeshComponent? FallbackDome(UBlueprintGeneratedClass cls, IFileProvider provider)
    {
        var hasDome = false;
        foreach (var bp in Chain(cls))
            foreach (var component in ClassComponents(bp))
                if (Key(component).Equals("SkyDome", StringComparison.OrdinalIgnoreCase))
                {
                    if (component is UStaticMeshComponent mesh && mesh.GetStaticMesh() is { IsNull: false }) return null;
                    hasDome = true;
                }
        if (!hasDome || provider.LoadPackageObject(GenericActor) is not UBlueprintGeneratedClass generic) return null;
        return Components(generic).FirstOrDefault(c => Key(c).Equals("SkyDome", StringComparison.OrdinalIgnoreCase));
    }

    /// <summary>Whether the node's sequences swap a component's material (the dome's, on the collections played by BP_TODM).</summary>
    public static bool SwapsMaterial(Dictionary<string, object>? node) =>
        node is not null && node.TryGetValue("Sequences", out var sequences) && sequences is List<object> list && list.OfType<Dictionary<string, object>>()
            .Any(s => s.TryGetValue("Exports", out var e) && e is JToken exports
                      && exports.Children().Any(x => (string?) x["Type"] == "MovieScenePrimitiveMaterialTrack"));

    /// <summary>
    /// What the plugin builds the day from: Name; Actors, the class chain's packages (child first);
    /// Sequences, each sequence the actor's collections play without a condition (scalability ones
    /// aside), with its Bias (a higher one wins a track both key) - each package as CUE4Parse writes
    /// its exports.
    /// </summary>
    public static Dictionary<string, object> Node(UBlueprintGeneratedClass cls, UObject? collectionOverride = null, string? name = null)
    {
        var chain = Chain(cls);
        var actors = chain.Select(bp => (object)Dump(bp.Owner)).ToList();
        var sequences = new List<object>();
        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach (var bp in chain)
        {
            // the nearest class that sets the collections: a child's replace its parent's
            if (bp.ClassDefaultObject is not { } cdoRef || !cdoRef.TryLoad(out var cdo) || cdo is null) continue;
            UObject[] collections;
            if (collectionOverride is not null) collections = [collectionOverride];
            else if (!cdo.TryGetValue(out collections, "DaySequenceCollections")) continue;
            foreach (var collection in collections)
            {
                if (collection is null) continue;
                foreach (var entry in collection.GetOrDefault("DaySequences", Array.Empty<FStructFallback>()))
                {
                    var conditions = entry.GetOrDefault<FStructFallback?>("Conditions");
                    if (conditions?.GetOrDefault<UScriptMap?>("Conditions") is { Properties.Count: > 0 }) continue;
                    if (!entry.TryGetValue(out UObject sequence, "Sequence") || sequence is null) continue;
                    if (!seen.Add(sequence.GetPathName())) continue;
                    sequences.Add(new Dictionary<string, object>
                    {
                        ["Name"] = sequence.Name, ["Bias"] = entry.GetOrDefault("BiasOffset", 0), ["Exports"] = Dump(sequence.Owner),
                    });
                }
            }
            break;
        }
        return new Dictionary<string, object>
        {
            ["Name"] = name ?? DisplayName(cls), ["Actor"] = cls.GetPathName(), ["Actors"] = actors, ["Sequences"] = sequences,
        };
    }

    static JToken Dump(IPackage? package) =>
        package is null ? new JArray() : JToken.Parse(JsonConvert.SerializeObject(package.GetExports(), Ser));
}
