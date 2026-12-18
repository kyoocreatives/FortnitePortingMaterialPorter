using System;
using System.Collections.Generic;
using System.Linq;
using System.Text.RegularExpressions;
using CUE4Parse.UE4.Assets.Exports;
using CUE4Parse.UE4.Assets.Objects;
using CUE4Parse.UE4.Assets.Objects.Properties;
using CUE4Parse.UE4.Objects.Core.Math;
using CUE4Parse.UE4.Objects.Engine;
using CUE4Parse.UE4.Objects.GameplayTags;
using CUE4Parse.UE4.Objects.UObject;
using FortnitePorting.CUE4Parse.Extensions;

namespace FortnitePorting.Exporting.MaterialPorter;

/// <summary>
/// A weapon or thrown item's effects as its blueprints name them: Niagara components on the weapon actor and on its projectile
/// (a grenade's fuse), systems its classes spawn by property (a muzzle flash, a grenade's explosion), and the systems of the
/// GameplayCues its classes, abilities and gameplay effects trigger. Cascade systems are listed too; they don't export.
/// </summary>
public static class ItemEffects
{
    /// <summary>
    /// One effect: its row label, role ("idle" plays by itself, "event" waits for Replay Effect), the socket it sits on and its
    /// offset there; Thrown marks a projectile's own, Cue the GameplayCue tag that plays it, Cascade a legacy particle system.
    /// </summary>
    public sealed record Found(string Label, string Role, UObject System, string? Socket, FTransform? Place, bool Thrown,
        string? Cue = null, string? Trigger = null)
    {
        public string Path => System.GetPathName();
        public bool Cascade => System.ExportType == "ParticleSystem";
    }

    // the weapon bases every gun or grenade shares: their impact, shell and dust systems are no item's own
    private static readonly Regex SharedBase = new(@"^/Game/Weapons/Blueprints/|_Generic(_|$)|_Base(_|$)|_Consumable_Thrown_C$", RegexOptions.IgnoreCase);

    // cues every item triggers (hit reactions on whoever is hit, generic pass/cook feedback): no item's own
    private static readonly Regex SharedCue = new(@"\.Generic(\.|$)|^GameplayCue\.(Damage|Impact)\.", RegexOptions.IgnoreCase);

    // abilities and gameplay effects an item's classes name: their cue tags are the item's
    private static readonly Regex CueHolder = new(@"^(GA|GE|GAB|GEB)_", RegexOptions.IgnoreCase);

    // a spawned system's property name: the words to drop for its label
    private static readonly Regex LabelNoise = new(@"^(NS|FX|PS|P|GC|GCN|GCNL)_|(_?(FX)?(Niagara)?System( Asset)?|_?Niagara|_?FX|_?Particles?)$|_GEN_VARIABLE$", RegexOptions.IgnoreCase);

    // a muzzle flash by its label or path (/Effects/Muzzle/, NS_MF_SideBlast): it goes on the weapon's Muzzle socket
    private static readonly Regex MuzzleFx = new(@"Muzzle|[/_]MF_", RegexOptions.IgnoreCase);

    // a label that says nothing (FXSystem Asset): the system's own name says more, without the season and view words
    private static readonly Regex Vague = new(@"System|Asset|Template|^.{0,2}$", RegexOptions.IgnoreCase);
    private static readonly Regex NameNoise = new(@"(^|_)(Athena|FP|Converted)(?=_|$)", RegexOptions.IgnoreCase);

    /// <summary>The item's effects, weapon actor's first, then its projectile's, then its cues'; each system once.</summary>
    public static List<Found> Find(UObject item)
    {
        var found = new List<Found>();
        var cues = new List<(string Tag, string Trigger)>();
        var holders = new List<UBlueprintGeneratedClass>();
        try
        {
            Scan(item, item.Name, cues, holders);
            var actor = item.GetOrDefault<UObject?>("WeaponActorClass") ?? item.GetDataListItem<UObject?>("WeaponActorClass");
            Collect(actor as UBlueprintGeneratedClass, false, found, cues, holders);
            if (Projectile(item) is { } thrown)
            {
                Collect(thrown, true, found, cues, holders);
                // what it deploys (a shield bubble's core, then its dome) plays its own effects
                var deploys = ActorSpawns.Spawned(ActorSpawns.Chain(thrown));
                for (var i = 0; i < deploys.Count && i < ActorSpawns.MostActors; i++)
                {
                    Collect(deploys[i], false, found, cues, holders);
                    if (i < 4) deploys.AddRange(ActorSpawns.Spawned(ActorSpawns.Chain(deploys[i])).Where(d => !deploys.Contains(d) && d != thrown));
                }
            }
            // abilities and gameplay effects: only their cue tags (one hop: a GE an ability applies)
            var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            for (var i = 0; i < holders.Count && i < 24; i++)
                if (seen.Add(holders[i].GetPathName()))
                    foreach (var c in Chain(holders[i], 4))
                        if (c.ClassDefaultObject?.Load() is { } defaults)
                            Scan(defaults, c.Name, cues, i < 12 ? holders : null);
            if (item.Owner?.Provider is { } provider) Cues(provider, cues, found);
        }
        catch (Exception e)
        {
            Failures.Note("item effects", item.Name, e);
        }
        return found.DistinctBy(f => f.Path, StringComparer.OrdinalIgnoreCase).ToList();
    }

    /// <summary>The item's projectile class (a grenade, a thrown shield bubble), or null.</summary>
    public static UBlueprintGeneratedClass? Projectile(UObject item)
    {
        var projectile = item.GetOrDefault<FSoftObjectPath>("ProjectileTemplate");
        if (!Effects.Named(projectile.AssetPathName)) projectile = item.GetDataListItem<FSoftObjectPath>("ProjectileTemplate");
        return Effects.Named(projectile.AssetPathName) && projectile.TryLoad(out UObject? thrown) ? thrown as UBlueprintGeneratedClass : null;
    }

    private static List<UBlueprintGeneratedClass> Chain(UBlueprintGeneratedClass start, int most)
    {
        var chain = new List<UBlueprintGeneratedClass>();
        for (var c = start; c is not null && chain.Count < most && !SharedBase.IsMatch(c.GetPathName()); c = c.SuperStruct?.Load<UBlueprintGeneratedClass>())
            chain.Add(c);
        return chain;
    }

    private static void Collect(UBlueprintGeneratedClass? actorClass, bool thrown, List<Found> found,
        List<(string, string)>? cues, List<UBlueprintGeneratedClass>? holders, string? cue = null)
    {
        if (actorClass is null) return;
        var chain = Chain(actorClass, 8);
        var role = cue is null ? null : "event";

        foreach (var (component, socket, asset) in Components(chain))
        {
            if (Drawn(asset) is not { } system) continue;
            var place = new FTransform(component.GetOrDefault("RelativeRotation", FRotator.ZeroRotator).Quaternion(),
                component.GetOrDefault("RelativeLocation", FVector.ZeroVector), component.GetOrDefault("RelativeScale3D", FVector.OneVector));
            var auto = component.GetOrDefault("bAutoActivate", true);
            found.Add(new Found(cue is null ? Label(component.Name, system) : Named(system), role ?? (auto ? "idle" : "event"), system, socket, place, thrown, cue, Trigger(cue)));
        }

        // spawned by property (also inside structs: a cue notify's burst list): the child class's value wins
        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach (var c in chain)
        {
            if (c.ClassDefaultObject?.Load() is not { } defaults) continue;
            foreach (var property in defaults.Properties)
            {
                var name = property.Name.Text;
                if (!seen.Add(name)) continue;
                foreach (var leaf in Leaves(property.Tag))
                    if (Spawned(leaf) is { } system)
                    {
                        var label = cue is null ? Label(name, system) : Named(system);
                        found.Add(new Found(label, "event", system, MuzzleFx.IsMatch(label + " " + system.GetPathName()) ? "Muzzle" : null, null, thrown, cue, Trigger(cue)));
                    }
            }
            if (cues is not null) Scan(defaults, c.Name, cues, holders);
        }
    }

    /// <summary>A class default object's cue tags (with the property naming each) and the abilities and gameplay effects it names.</summary>
    private static void Scan(UObject defaults, string owner, List<(string, string)> cues, List<UBlueprintGeneratedClass>? holders)
    {
        foreach (var property in defaults.Properties)
            foreach (var leaf in Leaves(property.Tag))
            {
                var tag = leaf switch { FGameplayTag t => t.TagName.Text, FName n => n.Text, _ => null };
                if (tag is not null && tag.StartsWith("GameplayCue.", StringComparison.OrdinalIgnoreCase))
                    cues.Add((tag, $"{owner}.{property.Name.Text}"));
                else if (holders is not null && leaf is FPackageIndex { ResolvedObject: { } resolved } index
                         && resolved.Class?.Name.Text == "BlueprintGeneratedClass" && CueHolder.IsMatch(resolved.Name.Text)
                         && index.Load() is UBlueprintGeneratedClass holder)
                    holders.Add(holder);
                else if (holders is not null && leaf is FSoftObjectPath path && CueHolder.IsMatch(path.AssetPathName.Text.Split('.')[^1])
                         && path.TryLoad(out UObject? soft) && soft is UBlueprintGeneratedClass softHolder)
                    holders.Add(softHolder);
            }
    }

    /// <summary>Each cue tag's notifies (CueNotifies: the tag's own, else its nearest parent's), their systems as event effects.</summary>
    private static void Cues(global::CUE4Parse.FileProvider.IFileProvider provider, List<(string Tag, string Trigger)> cues, List<Found> found)
    {
        foreach (var (tag, trigger) in cues.DistinctBy(c => c.Tag, StringComparer.OrdinalIgnoreCase))
        {
            if (SharedCue.IsMatch(tag)) continue;
            foreach (var notify in CueNotifies.Resolve(tag))
            {
                try
                {
                    if (provider.TryLoadPackageObject(notify, out var loaded) && loaded is UBlueprintGeneratedClass cueClass)
                        Collect(cueClass, false, found, null, null, $"{tag}|{trigger}");
                }
                catch (Exception e)
                {
                    Failures.Note("item cue effects", tag, e);
                }
            }
        }
    }

    // "tag|owner.property" as the row tells it
    private static string? Trigger(string? cue) => cue?.Split('|') is [var tag, var by] ? $"{tag} ({by})" : cue;

    /// <summary>A class chain's particle components (Niagara and Cascade), child first, with the socket their construction script node attaches them to.</summary>
    private static IEnumerable<(UObject Component, string? Socket, UObject? Asset)> Components(List<UBlueprintGeneratedClass> chain)
    {
        var exports = chain.SelectMany(c => c.Owner?.GetExports() ?? []).ToList();
        var sockets = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        foreach (var node in exports.Where(e => e.ExportType == "SCS_Node"))
        {
            var socket = node.GetOrDefault<FName>("AttachToName");
            if (node.GetOrDefault<FPackageIndex?>("ComponentTemplate")?.Name is { } template && Effects.Named(socket))
                sockets.TryAdd(template, socket.Text);
        }
        var names = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach (var component in exports)
        {
            var asset = component.ExportType switch
            {
                "NiagaraComponent" => component.GetOrDefault<UObject?>("Asset"),
                "ParticleSystemComponent" or "FortParticleSystemComponent" => component.GetOrDefault<UObject?>("Template"),
                _ => null,
            };
            if (asset is not null && names.Add(component.Name))
                yield return (component, sockets.GetValueOrDefault(component.Name), asset);
        }
    }

    /// <summary>A property's values, down through structs, arrays, sets, maps and tag containers.</summary>
    internal static IEnumerable<object> Leaves(object? value, int depth = 0)
    {
        if (value is null || depth > 10) yield break;
        IEnumerable<object?> inner = value switch
        {
            FPropertyTagType tag => [tag.GenericValue],
            FScriptStruct script => [script.StructType],
            FStructFallback fallback => fallback.Properties.Select(p => (object?) p.Tag),
            UScriptArray array => array.Properties,
            UScriptSet set => set.Properties,
            UScriptMap map => map.Properties.SelectMany(p => new object?[] { p.Key, p.Value }),
            FGameplayTagContainer container => container.GameplayTags.Select(t => (object?) t),
            _ => null!,
        };
        if (inner is null)
        {
            yield return value;
            yield break;
        }
        foreach (var item in inner)
            foreach (var leaf in Leaves(item, depth + 1))
                yield return leaf;
    }

    // a Niagara or Cascade system a value names (object or soft path), if it draws something; the class is checked before anything loads
    private static UObject? Spawned(object? value)
    {
        try
        {
            return value switch
            {
                FPackageIndex index when index.ResolvedObject?.Class?.Name.Text is "NiagaraSystem" or "ParticleSystem" => Drawn(index.Load()),
                FSoftObjectPath path when Regex.IsMatch(path.AssetPathName.Text, @"[./](NS|P|PS)_", RegexOptions.IgnoreCase)
                    && path.TryLoad(out UObject? soft) => Drawn(soft),
                _ => null,
            };
        }
        catch (Exception e)
        {
            Failures.Note("item effects", value?.ToString() ?? "", e);
            return null;
        }
    }

    // the system, if it shows something: a Niagara one with a renderer, a Cascade one with an emitter
    private static UObject? Drawn(UObject? system) => system?.ExportType switch
    {
        "NiagaraSystem" when Effects.Emitters(system).Any(e => e.Renderers.Count > 0) => system,
        "ParticleSystem" when system.GetOrDefault("Emitters", Array.Empty<UObject>()).Length > 0 => system,
        _ => null,
    };

    /// <summary>A row label from a component or property name: NS_Explosion is "Explosion", Muzzle System "Muzzle".</summary>
    public static string Label(string name, UObject system)
    {
        var label = Clean(name);
        return Vague.IsMatch(label) ? Named(system) : label;
    }

    // a cue's systems sit in generic notify properties (Burst Effects): their own names say what they are
    private static string Named(UObject system) => Clean(NameNoise.Replace(system.Name, ""));

    private static string Clean(string name)
    {
        var label = name;
        for (var i = 0; i < 3; i++) label = LabelNoise.Replace(label, "");
        label = Regex.Replace(label.Replace('_', ' '), @"(?<=[a-z])(?=[A-Z])", " ").Trim();
        label = Regex.Replace(label, @"\s+", " ");
        return label.Length == 0 ? name : char.ToUpper(label[0]) + label[1..];
    }
}
