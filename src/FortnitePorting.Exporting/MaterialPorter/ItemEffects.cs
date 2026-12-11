using System;
using System.Collections.Generic;
using System.Linq;
using System.Text.RegularExpressions;
using CUE4Parse.UE4.Assets.Exports;
using CUE4Parse.UE4.Objects.Core.Math;
using CUE4Parse.UE4.Objects.Engine;
using CUE4Parse.UE4.Objects.UObject;
using FortnitePorting.CUE4Parse.Extensions;

namespace FortnitePorting.Exporting.MaterialPorter;

/// <summary>
/// A weapon or thrown item's effects as its blueprints name them: Niagara components on the weapon actor and on its projectile
/// (a grenade's fuse), and Niagara systems its classes spawn by property (a muzzle flash, a grenade's explosion).
/// </summary>
public static class ItemEffects
{
    /// <summary>
    /// One effect: its row label, role ("idle" plays by itself, "event" waits for Replay Effect), the socket it sits on and its
    /// offset there; Thrown marks a projectile's own.
    /// </summary>
    public sealed record Found(string Label, string Role, UObject System, string? Socket, FTransform? Place, bool Thrown)
    {
        public string Path => System.GetPathName();
    }

    // the weapon bases every gun or grenade shares: their impact, shell and dust systems are no item's own
    private static readonly Regex SharedBase = new(@"^/Game/Weapons/Blueprints/|_Generic(_|$)|_Base(_|$)", RegexOptions.IgnoreCase);

    // a spawned system's property name: the words to drop for its label
    private static readonly Regex LabelNoise = new(@"^(NS|FX|PS|P)_|(_?(FX)?(Niagara)?System( Asset)?|_?Niagara|_?FX|_?Particles?)$|_GEN_VARIABLE$", RegexOptions.IgnoreCase);

    // a muzzle flash by its label or path (/Effects/Muzzle/, NS_MF_SideBlast): it goes on the weapon's Muzzle socket
    private static readonly Regex MuzzleFx = new(@"Muzzle|[/_]MF_", RegexOptions.IgnoreCase);

    // a label that says nothing (FXSystem Asset): the system's own name says more, without the season and view words
    private static readonly Regex Vague = new(@"System|Asset|^.{0,2}$", RegexOptions.IgnoreCase);
    private static readonly Regex NameNoise = new(@"(^|_)(Athena|FP|Converted)(?=_|$)", RegexOptions.IgnoreCase);

    /// <summary>The item's effects, weapon actor's first, each system once.</summary>
    public static List<Found> Find(UObject item)
    {
        var found = new List<Found>();
        try
        {
            var actor = item.GetOrDefault<UObject?>("WeaponActorClass") ?? item.GetDataListItem<UObject?>("WeaponActorClass");
            Collect(actor as UBlueprintGeneratedClass, false, found);
            var projectile = item.GetOrDefault<FSoftObjectPath>("ProjectileTemplate");
            if (!Effects.Named(projectile.AssetPathName)) projectile = item.GetDataListItem<FSoftObjectPath>("ProjectileTemplate");
            if (Effects.Named(projectile.AssetPathName) && projectile.TryLoad(out UObject? thrown))
                Collect(thrown as UBlueprintGeneratedClass, true, found);
        }
        catch (Exception e)
        {
            Failures.Note("item effects", item.Name, e);
        }
        return found.DistinctBy(f => f.Path, StringComparer.OrdinalIgnoreCase).ToList();
    }

    private static void Collect(UBlueprintGeneratedClass? actorClass, bool thrown, List<Found> found)
    {
        if (actorClass is null) return;
        var chain = new List<UBlueprintGeneratedClass>();
        for (var c = actorClass; c is not null && chain.Count < 8 && !SharedBase.IsMatch(c.GetPathName()); c = c.SuperStruct?.Load<UBlueprintGeneratedClass>())
            chain.Add(c);

        foreach (var (component, socket) in Components(chain))
        {
            if (component.GetOrDefault<UObject?>("Asset") is not { } system || !Shows(system)) continue;
            var place = new FTransform(component.GetOrDefault("RelativeRotation", FRotator.ZeroRotator).Quaternion(),
                component.GetOrDefault("RelativeLocation", FVector.ZeroVector), component.GetOrDefault("RelativeScale3D", FVector.OneVector));
            var auto = component.GetOrDefault("bAutoActivate", true);
            found.Add(new Found(Label(component.Name, system), auto ? "idle" : "event", system, socket, place, thrown));
        }

        // spawned by property: the child class's value wins
        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach (var defaults in chain.Select(c => c.ClassDefaultObject?.Load()).OfType<UObject>())
            foreach (var property in defaults.Properties)
            {
                var name = property.Name.Text;
                if (!seen.Add(name) || Spawned(property.Tag?.GenericValue) is not { } system) continue;
                var label = Label(name, system);
                found.Add(new Found(label, "event", system, MuzzleFx.IsMatch(label + " " + system.GetPathName()) ? "Muzzle" : null, null, thrown));
            }
    }

    /// <summary>A class chain's Niagara components, child first, with the socket their construction script node attaches them to.</summary>
    private static IEnumerable<(UObject Component, string? Socket)> Components(List<UBlueprintGeneratedClass> chain)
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
        foreach (var component in exports.Where(e => e.ExportType == "NiagaraComponent"))
            if (names.Add(component.Name))
                yield return (component, sockets.GetValueOrDefault(component.Name));
    }

    // a NiagaraSystem a property names (object or soft path), if it draws something; the class is checked before anything loads
    private static UObject? Spawned(object? value)
    {
        try
        {
            switch (value)
            {
                case FPackageIndex index when index.ResolvedObject?.Class?.Name.Text == "NiagaraSystem":
                    return index.Load() is { } system && Shows(system) ? system : null;
                case FSoftObjectPath path when Regex.IsMatch(path.AssetPathName.Text, @"[./]NS_", RegexOptions.IgnoreCase):
                    return Effects.Shown(path);
                default:
                    return null;
            }
        }
        catch (Exception e)
        {
            Failures.Note("item effects", value?.ToString() ?? "", e);
            return null;
        }
    }

    private static bool Shows(UObject system) =>
        system.ExportType == "NiagaraSystem" && Effects.Emitters(system).Any(e => e.Renderers.Count > 0);

    /// <summary>A row label from a component or property name: NS_Explosion is "Explosion", Muzzle System "Muzzle".</summary>
    public static string Label(string name, UObject system)
    {
        var label = Clean(name);
        return Vague.IsMatch(label) ? Clean(NameNoise.Replace(system.Name, "")) : label;
    }

    private static string Clean(string name)
    {
        var label = name;
        for (var i = 0; i < 3; i++) label = LabelNoise.Replace(label, "");
        label = Regex.Replace(label.Replace('_', ' '), @"(?<=[a-z])(?=[A-Z])", " ").Trim();
        label = Regex.Replace(label, @"\s+", " ");
        return label.Length == 0 ? name : char.ToUpper(label[0]) + label[1..];
    }
}
