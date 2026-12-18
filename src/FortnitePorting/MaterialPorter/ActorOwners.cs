using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;
using CUE4Parse.UE4.Assets.Exports;
using CUE4Parse.UE4.Objects.Core.i18N;
using CUE4Parse.UE4.Objects.Engine;
using CUE4Parse.UE4.Objects.UObject;
using FortnitePorting.Application;
using FortnitePorting.Exporting.MaterialPorter;

namespace FortnitePorting.MaterialPorter;

/// <summary>
/// The item (name, icon) that places each Gameplay Actors entry: a trap's or deco's BlueprintClass (a launch pad), a thrown
/// item's projectile and what it spawns (a shield bubble's core, then its dome). Kept in a file per build, like EffectOwners.
/// </summary>
public static class ActorOwners
{
    public sealed record Owner(string Name, string? Icon);

    private static readonly string[] Classes =
    [
        "FortTrapItemDefinition", "FortDecoItemDefinition", "AthenaGadgetItemDefinition", "FortWeaponRangedItemDefinition",
        "FortCreativeWeaponRangedItemDefinition", "FortConsumableItemDefinition",
    ];

    private const int SharedMost = 3; // more items than this on one actor: a family's shared base, no item's

    // actor class package (as mounted) -> its items
    private static readonly ConcurrentDictionary<string, ConcurrentDictionary<Owner, byte>> _byPackage = new(StringComparer.OrdinalIgnoreCase);

    /// <summary>The packages items place (for the listing: some don't have an actor-like name).</summary>
    public static IEnumerable<string> Packages => _byPackage.Where(p => p.Value.Count <= SharedMost).Select(p => p.Key);

    public static async Task Build(string file, string build, Action<int, int>? progress = null)
    {
        _byPackage.Clear();
        var items = UEParse.AssetRegistry.Where(a => Classes.Contains(a.AssetClass.Text)).Select(a => a.ObjectPath).ToList();
        var key = $"4 {build}";
        var known = Recall(file, key);
        var fresh = known is null ? items : items.Where(i => !known.Contains(i)).ToList();
        if (fresh.Count == 0) return;
        var done = 0;
        foreach (var batch in fresh.Chunk(1000))
        {
            var found = await Read(batch, () => progress?.Invoke(Interlocked.Increment(ref done), fresh.Count));
            foreach (var (package, owner) in found) Own(package, owner);
            Save(file, key, batch, found, append: known is not null || done > batch.Length);
        }
        Serilog.Log.Information("[Material Porter] actor owners: {Count} item(s) read", fresh.Count);
    }

    private static async Task<List<(string Package, Owner Owner)>> Read(IEnumerable<string> items, Action read)
    {
        var found = new ConcurrentBag<(string Package, Owner Owner)>();
        await Parallel.ForEachAsync(items, new ParallelOptions { MaxDegreeOfParallelism = Math.Max(2, Environment.ProcessorCount / 2) }, async (path, _) =>
        {
            try
            {
                if (await UEParse.Provider.SafeLoadPackageObjectAsync(path) is not { } item) return;
                var placed = Placed(item);
                if (placed.Count == 0) return;
                var name = item.GetAnyOrDefault<FText?>("DisplayName", "ItemName")?.Text is { Length: > 0 } shown ? shown : item.Name;
                var owner = new Owner(name, AppServices.AssetLoading.Get(EExportType.Item).LowResIconHandler(item));
                foreach (var actor in placed) found.Add((actor.GetPathName().Split('.')[0], owner));
            }
            catch (Exception e)
            {
                Failures.Note("actor owners", path, e);
            }
            finally
            {
                read();
            }
        });
        return found.ToList();
    }

    /// <summary>The actors an item puts in the world: its placed blueprint, its projectile and what that spawns.</summary>
    private static List<UBlueprintGeneratedClass> Placed(UObject item)
    {
        var placed = new List<UBlueprintGeneratedClass>();
        var blueprint = item.GetOrDefault<FSoftObjectPath>("BlueprintClass");
        if (blueprint.AssetPathName.Text is { Length: > 0 } && blueprint.TryLoad(out UObject? placedClass) && placedClass is UBlueprintGeneratedClass own)
            placed.Add(own);
        if (ItemEffects.Projectile(item) is { } thrown) placed.Add(thrown);
        for (var i = 0; i < placed.Count && placed.Count < ActorSpawns.MostActors && i < 4; i++)
            placed.AddRange(ActorSpawns.Spawned(ActorSpawns.Chain(placed[i])).Where(s => !placed.Contains(s)));
        return placed.Where(p => !ActorSpawns.IsNotDrawn(p.Name) && ActorSpawns.IsActor(p)).Take(ActorSpawns.MostActors).ToList();
    }

    // the file: the key, then "item<TAB>path" for each item read and "package<TAB>name<TAB>icon" for each actor an item places
    private static void Save(string file, string key, IEnumerable<string> items, IEnumerable<(string Package, Owner Owner)> found, bool append)
    {
        try
        {
            using var writer = new StreamWriter(file, append);
            if (!append) writer.WriteLine(key);
            foreach (var item in items) writer.WriteLine($"item\t{item}");
            foreach (var (package, owner) in found) writer.WriteLine($"{package}\t{owner.Name}\t{owner.Icon}");
        }
        catch (Exception e)
        {
            Serilog.Log.Warning("[Material Porter] actor owners cache not saved: {Error}", e.Message);
        }
    }

    private static HashSet<string>? Recall(string file, string key)
    {
        try
        {
            if (!File.Exists(file)) return null;
            using var reader = new StreamReader(file);
            if (reader.ReadLine() != key) return null;
            var known = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            while (reader.ReadLine() is { } line)
            {
                var f = line.Split('\t');
                if (f.Length == 2 && f[0] == "item") known.Add(f[1]);
                else if (f.Length == 3) Own(f[0], new Owner(f[1], f[2].Length > 0 ? f[2] : null));
            }
            return known;
        }
        catch (Exception e)
        {
            Serilog.Log.Warning("[Material Porter] actor owners cache unreadable, read again: {Error}", e.Message);
            _byPackage.Clear();
            return null;
        }
    }

    private static void Own(string package, Owner owner) => _byPackage.GetOrAdd(package, _ => new ConcurrentDictionary<Owner, byte>())[owner] = 0;

    private static Owner? Of(UObject actor)
    {
        if (!_byPackage.TryGetValue(actor.GetPathName().Split('.')[0], out var owners) || owners.IsEmpty || owners.Count > SharedMost) return null;
        var sorted = owners.Keys.OrderBy(o => o.Name, StringComparer.OrdinalIgnoreCase).ToList();
        return sorted.Count == 1 ? sorted[0] : new Owner(string.Join(" / ", sorted.Select(o => o.Name).Distinct()), sorted.FirstOrDefault(o => o.Icon is not null)?.Icon);
    }

    public static bool Owns(string package) => _byPackage.TryGetValue(package, out var owners) && owners.Count is > 0 and <= SharedMost;

    public static bool Owned(UObject actor) => Of(actor) is not null;

    /// <summary>An actor's name in the tab (its class's, without _C), then its item's for search.</summary>
    public static string DisplayName(UObject actor)
    {
        var name = actor.Name.EndsWith("_C") ? actor.Name[..^2] : actor.Name;
        return Of(actor) is { } owner ? $"{name} · {owner.Name}" : name;
    }

    public static string? IconPath(UObject actor) => Of(actor)?.Icon;
}
