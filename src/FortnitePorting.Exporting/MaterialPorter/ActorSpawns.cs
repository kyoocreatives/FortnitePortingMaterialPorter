using System;
using System.Collections.Generic;
using System.Linq;
using System.Text.RegularExpressions;
using CUE4Parse.FileProvider;
using CUE4Parse.UE4.Assets.Exports;
using CUE4Parse.UE4.Assets.Exports.Engine;
using CUE4Parse.UE4.Assets.Objects;
using CUE4Parse.UE4.Objects.Engine;
using CUE4Parse.UE4.Objects.Engine.Curves;
using CUE4Parse.UE4.Objects.UObject;

namespace FortnitePorting.Exporting.MaterialPorter;

/// <summary>
/// What a gameplay actor brings into the world besides its own components: the actor classes its defaults spawn
/// (a shield bubble projectile's BGAToSpawn), and the values its graph sets at run time that the export can't read
/// from components (the bubble's MaxScale, the storm's screen effect cue).
/// </summary>
public static class ActorSpawns
{
    // classes that draw nothing of their own in the world: abilities, effects, cues, sound volumes, UI, pickups, AI
    private static readonly Regex NotDrawn = new(@"(^|_)(GA|GAB|GE|GEB|GC|GCN|GCNL|AGV|W|WBP|ABP|AnimBP|CamMod|CameraLens|Lens|LensEffect|Camera|Pickup|Indicator|Ability|Abilities|Cue|Sound|Audio|Quest|Mutator|Damage|AI|AIC|Controller|Widget|HUD|Volume|Tooltip|Marker|Ping|ItemDef|WID|AGID)(_|$)", RegexOptions.IgnoreCase);

    /// <summary>Whether a class name says it draws nothing of its own (an ability, a cue, a widget...).</summary>
    public static bool IsNotDrawn(string name) => NotDrawn.IsMatch(name);

    // spawn hops past the actor itself, and actors in all, before the walk stops
    public const int MostDepth = 2;
    public const int MostActors = 8;

    /// <summary>A class, then its blueprint parents (child first), up to its native parent.</summary>
    public static List<UBlueprintGeneratedClass> Chain(UBlueprintGeneratedClass start)
    {
        var chain = new List<UBlueprintGeneratedClass>();
        for (var c = start; c is not null && chain.Count < 12; c = c.SuperStruct?.Load<UBlueprintGeneratedClass>())
            chain.Add(c);
        return chain;
    }

    /// <summary>The class defaults down the chain, child first.</summary>
    public static List<UObject> Defaults(List<UBlueprintGeneratedClass> chain)
        => chain.Select(c => c.ClassDefaultObject?.Load()).OfType<UObject>().ToList();

    /// <summary>The drawn actor classes the chain's defaults name (child value first), each once.</summary>
    public static List<UBlueprintGeneratedClass> Spawned(List<UBlueprintGeneratedClass> chain)
    {
        var own = chain.Select(c => c.GetPathName()).ToHashSet(StringComparer.OrdinalIgnoreCase);
        var found = new Dictionary<string, UBlueprintGeneratedClass>(StringComparer.OrdinalIgnoreCase);
        foreach (var defaults in Defaults(chain))
            foreach (var property in defaults.Properties)
                foreach (var leaf in ItemEffects.Leaves(property.Tag))
                {
                    if (found.Count >= MostActors) return found.Values.ToList();
                    if (Class(leaf) is { } cls && !own.Contains(cls.GetPathName()) && IsActor(cls)) found.TryAdd(cls.GetPathName(), cls);
                }
        // variables typed to an actor class its graph spawns (the shield bubble core's SpawnedBGA: the dome)
        foreach (var c in chain)
            foreach (var field in c.ChildProperties ?? [])
            {
                if (found.Count >= MostActors) break;
                var type = field switch { FClassProperty p => p.MetaClass, FObjectProperty p => p.PropertyClass, _ => null };
                if (Class(type) is { } cls && !own.Contains(cls.GetPathName()) && IsActor(cls)) found.TryAdd(cls.GetPathName(), cls);
            }
        return found.Values.ToList();
    }

    // native parents of blueprints that aren't actors placed in the world (a projectile's sound component, its camera shake)
    private static readonly Regex NotActor = new(@"Component|Camera|Sound|Audio|Modifier|Object$|Subsystem|Library|Data|Movement|Animation|Effect$", RegexOptions.IgnoreCase);

    /// <summary>Whether a class is an actor in the world: its native parent isn't a component, a camera shake...</summary>
    public static bool IsActor(UBlueprintGeneratedClass cls)
    {
        var native = cls.SuperStruct;
        for (var i = 0; i < 12 && native?.ResolvedObject is { } parent && parent.Class?.Name.Text == "BlueprintGeneratedClass"; i++)
            native = native.Load<UBlueprintGeneratedClass>()?.SuperStruct;
        return native?.ResolvedObject?.Name.Text is not { } name || !NotActor.IsMatch(name);
    }

    // a value naming a blueprint class that may draw something; loaded only when its name passes
    private static UBlueprintGeneratedClass? Class(object? value)
    {
        try
        {
            switch (value)
            {
                case FPackageIndex { ResolvedObject: { } resolved } index
                    when resolved.Class?.Name.Text == "BlueprintGeneratedClass" && !NotDrawn.IsMatch(resolved.Name.Text):
                    return index.Load() as UBlueprintGeneratedClass;
                case FSoftObjectPath path when path.AssetPathName.Text.EndsWith("_C", StringComparison.Ordinal)
                    && !NotDrawn.IsMatch(path.AssetPathName.Text.Split('.')[^1]) && path.TryLoad(out UObject? soft):
                    return soft as UBlueprintGeneratedClass;
            }
        }
        catch (Exception e)
        {
            Failures.Note("actor spawns", value?.ToString() ?? "", e);
        }
        return null;
    }

    /// <summary>A scalable float (Value times its curve table row at level 1), or null when the value isn't one.</summary>
    public static float? Scalable(object? value, IFileProvider provider)
    {
        if (value is FScriptStruct { StructType: { } inner }) value = inner;
        if (value is not FStructFallback scalable) return null;
        // a child class's default keeps only what it changes (Shield Bubble Jr. sets the curve, not Value: 1)
        var baseValue = scalable.GetOrDefault("Value", 1f);
        var curve = scalable.GetOrDefault<FStructFallback?>("Curve");
        var row = curve?.GetOrDefault<FName>("RowName").Text;
        if (curve is null || string.IsNullOrEmpty(row) || row == "None") return baseValue;
        try
        {
            if (curve.GetOrDefault<UCurveTable?>("CurveTable") is { } table
                && table.RowMap.FirstOrDefault(p => p.Key.Text.Equals(row, StringComparison.OrdinalIgnoreCase)).Value is { } data)
            {
                FRealCurve real = table.CurveTableMode == ECurveTableMode.SimpleCurves ? new FSimpleCurve(data) : new FRichCurve(data);
                return baseValue * real.Eval(1f, 1f);
            }
        }
        catch (Exception e)
        {
            Failures.Note("scalable float", row, e);
        }
        return baseValue;
    }

    /// <summary>
    /// Run-time values a class's graph sets on a component, by class name: the component's scale times a default's value.
    /// The shield bubble's dome (SafeZone) grows to MaxScale over its deploy timeline (ScaleSafeZone ends at 1).
    /// </summary>
    public static readonly (Regex Class, string Component, string ScaleBy)[] RuntimeScales =
    [
        (new Regex("SilverBlazer", RegexOptions.IgnoreCase), "SafeZone", "MaxScale"),
    ];

    /// <summary>
    /// Classes that play with an actor but that it doesn't name (a cue the game triggers by tag): exported beside it.
    /// The storm's inside look (the outside-safe-zone camera modifier's post process).
    /// </summary>
    public static readonly (Regex Class, string Companion)[] Companions =
    [
        (new Regex("^SafeZoneIndicator_C$"), "/FNGameplayCues/Athena/GameplayCueNotifies/B_CamMod_OutsideSafeZone_PostProcess.B_CamMod_OutsideSafeZone_PostProcess_C"),
    ];
}
