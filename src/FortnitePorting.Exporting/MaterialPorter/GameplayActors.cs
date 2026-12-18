using System;
using System.Collections.Generic;
using System.Linq;
using System.Threading.Tasks;
using CUE4Parse.FileProvider;
using CUE4Parse.UE4.Assets.Exports;
using CUE4Parse.UE4.Objects.UObject;

namespace FortnitePorting.Exporting.MaterialPorter;

/// <summary>
/// The Gameplay Actors tab's listing: actor blueprints found by file name (BGA_, BP_, B_), kept when their own package
/// holds components that draw (meshes, effects, child actors), plus the actors items deploy (ActorOwners in the app).
/// </summary>
public static class GameplayActors
{
    public const string ClassName = "BlueprintGeneratedClass";

    // whole folders of other tabs' or of nothing placeable: LEGO, cosmetics (their own tabs), templates
    private static readonly string[] SkippedRoots =
        ["/Juno/", "/BRCosmetics/", "/VehicleCosmetics/", "/VKTemplates/", "/Cosmetics/", "/GameplayCues/", "/UI/", "/Audio/", "/Sounds/"];

    private static readonly string[] Prefixes = ["B_BGA_", "BGA_", "BP_", "B_"];

    /// <summary>Candidate packages: actor-like names, and the packages given (items' deploys); not those in <paramref name="listedApart"/>.</summary>
    public static List<(string Package, string Name)> Candidates(IFileProvider provider, IEnumerable<string> owned, ICollection<string> listedApart)
    {
        var found = new Dictionary<string, (string, string)>(StringComparer.OrdinalIgnoreCase);
        void Add(string package)
        {
            if (listedApart.Contains(package)) return;
            found.TryAdd(package, (package, package[(package.LastIndexOf('/') + 1)..] + "_C"));
        }
        foreach (var package in owned) Add(package);
        foreach (var path in provider.Files.Keys)
        {
            if (!path.StartsWith("FortniteGame/", StringComparison.OrdinalIgnoreCase) || !path.EndsWith(".uasset", StringComparison.OrdinalIgnoreCase)
                || path.EndsWith(".o.uasset", StringComparison.OrdinalIgnoreCase)) continue;     // the game's, not the engine's tools
            var name = path[(path.LastIndexOf('/') + 1)..^".uasset".Length];
            if (!Prefixes.Any(p => name.StartsWith(p, StringComparison.OrdinalIgnoreCase)) || ActorSpawns.IsNotDrawn(name)) continue;
            if (SkippedRoots.Any(r => path.Contains(r, StringComparison.OrdinalIgnoreCase))) continue;
            Add(Effects.MountPath(path[..^".uasset".Length]));
        }
        return found.Values.ToList();
    }

    /// <summary>What a blueprint's own package draws: its component templates (its own and its overrides of a parent's).</summary>
    public sealed record Outline(string? Class, int Meshes, int Effects, int Lights, int Children) : Unloaded.IOutline
    {
        public bool Draws => Meshes + Effects + Children > 0;

        public string Describe(string folder)
        {
            var parts = new List<string>();
            void Count(int n, string what) { if (n > 0) parts.Add($"{n} {what}{(n == 1 ? "" : what.EndsWith('h') ? "es" : "s")}"); }
            Count(Meshes, "mesh");
            Count(Effects, "effect");
            Count(Lights, "light");
            Count(Children, "child actor");
            return (parts.Count > 0 ? string.Join(", ", parts) : "Inherited parts") + $" · {folder}";
        }
    }

    // outlines from an earlier listing of the same build
    private static readonly OutlineCache<Outline> _cache = new("actor",
        f => f.Length == 6 && int.TryParse(f[2], out var m) && int.TryParse(f[3], out var e) && int.TryParse(f[4], out var l) && int.TryParse(f[5], out var c)
            ? new Outline(f[1].Length > 0 ? f[1] : null, m, e, l, c) : null,
        o => $"{o.Class}\t{o.Meshes}\t{o.Effects}\t{o.Lights}\t{o.Children}");

    public static void Recall(string file, string key) => _cache.Recall(file, key);

    public static void Remember() => _cache.Remember();

    /// <summary>A package's outline; its class is <see cref="ClassName"/> only when it draws or <paramref name="owned"/> (an item deploys it).</summary>
    public static async Task<Unloaded.IOutline?> ReadOutline(IFileProvider provider, string package, string name, bool owned)
    {
        var outline = await _cache.Get(package, () => ReadMaps(provider, package, name));
        return outline is { Class: ClassName } && !outline.Draws && !owned ? outline with { Class = null } : outline;
    }

    private static async Task<Outline?> ReadMaps(IFileProvider provider, string package, string name)
    {
        try
        {
            var loaded = await provider.LoadPackageAsync(package);
            string? found = null;
            int meshes = 0, effects = 0, lights = 0, children = 0;
            for (var i = 0; i < loaded.ExportMapLength; i++)
            {
                if (loaded.ResolvePackageIndex(new FPackageIndex(loaded, i + 1)) is not { } export) continue;
                var type = export.Class?.Name.Text ?? "";
                if (export.Name.Text.Equals(name, StringComparison.OrdinalIgnoreCase)) found = type;
                if (!export.Name.Text.EndsWith("_GEN_VARIABLE", StringComparison.Ordinal)) continue;
                if (type.EndsWith("MeshComponent", StringComparison.Ordinal) && !type.Contains("Spline")) meshes++;
                else if (type.Contains("Niagara") && type.EndsWith("Component", StringComparison.Ordinal)) effects++;
                else if (type.EndsWith("LightComponent", StringComparison.Ordinal)) lights++;
                else if (type == "ChildActorComponent") children++;
            }
            return new Outline(found, meshes, effects, lights, children);
        }
        catch (KeyNotFoundException)
        {
            return null;     // a plugin's file the game doesn't mount (a Creative device's leftovers): nothing to list
        }
        catch (Exception e)
        {
            Failures.Note("actor outlines", package, e);
            return null;
        }
    }

    /// <summary>The tab's description of an actor listed unread.</summary>
    public static string? Describe(UObject actor)
    {
        var path = actor.GetPathName();
        var folder = path[..Math.Max(0, path.LastIndexOf('/'))];
        return Unloaded.Detail(actor) is Outline outline ? outline.Describe(folder) : folder;
    }

    public static bool HasEffects(UObject actor) => Unloaded.Detail(actor) is Outline { Effects: > 0 };
}
