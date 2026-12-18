using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Linq;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using CUE4Parse.FileProvider;
using CUE4Parse.UE4.Assets.Exports;
using CUE4Parse.UE4.Assets.Exports.Material;
using CUE4Parse.UE4.Assets.Objects;
using CUE4Parse.UE4.Objects.Engine;
using CUE4Parse.UE4.Objects.UObject;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;

namespace FortnitePorting.Exporting.MaterialPorter;

/// <summary>Screen effects: the Niagara systems the game plays as camera lens effects (an actor class from
/// NiagaraLensEffectBase, put on the camera). Found once per run from the lens and camera blueprints' names.</summary>
public static class LensEffects
{
    private static readonly Regex Candidate = new("lens|camera", RegexOptions.IgnoreCase);
    private static readonly Regex NotClass = new("^(T|M|MI|MF|SM|SK|S|NS|P|A|AM|MPC|CS|PA)_", RegexOptions.IgnoreCase);
    private static readonly Regex OwnName = new(@"camera_?lens|lens_?effect|screen_?effect|camera_?effect|/camera_effects/", RegexOptions.IgnoreCase);
    // system package -> the user parameters its lens blueprints' components set alike (empty: none or they disagree)
    private static Dictionary<string, Dictionary<string, object>>? _systems;
    // system package -> its lens blueprints' post process components, where they all carry the same ones
    private static Dictionary<string, List<Dictionary<string, object>>>? _posts;
    private static readonly object Lock = new();

    /// <summary>Whether the game plays this system on the camera.</summary>
    public static bool Is(UObject system, IFileProvider provider)
    {
        var package = system.GetPathName().Split('.')[0];
        return OwnName.IsMatch(package) || Systems(provider).ContainsKey(package);
    }

    /// <summary>The user parameters ("User.x") the game's lens blueprints set on this system, where they all agree.</summary>
    public static Dictionary<string, object> User(UObject system, IFileProvider provider)
        => Systems(provider).TryGetValue(system.GetPathName().Split('.')[0], out var user) ? user : [];

    /// <summary>The post process components the game's lens blueprints for this system carry (ScreenFlashAndCA's grade,
    /// CleanSweep's M_Cloak_Post): each one's Priority, BlendWeight, BlendRadius, Unbound, Enabled, Settings (as the
    /// component stores them, blendables apart) and Materials (Path, Base, Weight).</summary>
    public static List<Dictionary<string, object>> Posts(UObject system, IFileProvider provider)
    {
        Systems(provider);
        return _posts!.TryGetValue(system.GetPathName().Split('.')[0], out var posts) ? posts : [];
    }

    private static Dictionary<string, Dictionary<string, object>> Systems(IFileProvider provider)
    {
        lock (Lock)
        {
            if (_systems is null) (_systems, _posts) = Find(provider);
            return _systems;
        }
    }

    private static (Dictionary<string, Dictionary<string, object>>, Dictionary<string, List<Dictionary<string, object>>>) Find(IFileProvider provider)
    {
        var files = provider.Files.Keys.Where(path => path.EndsWith(".uasset", StringComparison.OrdinalIgnoreCase)
            && !path.EndsWith(".o.uasset", StringComparison.OrdinalIgnoreCase)
            && Candidate.IsMatch(path[(path.LastIndexOf('/') + 1)..])
            && !NotClass.IsMatch(path[(path.LastIndexOf('/') + 1)..])).ToList();
        var found = new ConcurrentDictionary<string, ConcurrentBag<Dictionary<string, object>>>(StringComparer.OrdinalIgnoreCase);
        var posts = new ConcurrentDictionary<string, ConcurrentBag<List<Dictionary<string, object>>>>(StringComparer.OrdinalIgnoreCase);
        Parallel.ForEach(files, new ParallelOptions { MaxDegreeOfParallelism = Math.Max(2, Environment.ProcessorCount / 2) }, file =>
        {
            try
            {
                var package = Effects.MountPath(file[..^".uasset".Length]);
                if (!provider.TryLoadPackage(file, out var loaded)) return;
                if (loaded.GetExports().OfType<UBlueprintGeneratedClass>().FirstOrDefault() is not { } cls || !IsLens(cls)) return;
                if (cls.ClassDefaultObject?.Load() is not { } defaults) return;
                foreach (var component in new[] { "NiagaraComponent", "RootComponent" })
                    if (defaults.GetOrDefault<UObject?>(component) is { } c && c.GetOrDefault<UObject?>("Asset") is { } system)
                    {
                        found.GetOrAdd(system.GetPathName().Split('.')[0], _ => []).Add(MapReader.UserParameters([c]));
                        posts.GetOrAdd(system.GetPathName().Split('.')[0], _ => []).Add(PostComponents(loaded.GetExports()));
                        break;
                    }
            }
            catch (Exception e)
            {
                Failures.Note("lens effects", file, e);
            }
        });
        Serilog.Log.Information("[Material Porter] screen effects: {Count} system(s) from {Files} lens/camera blueprint(s)", found.Count, files.Count);
        return (found.ToDictionary(p => p.Key, p => Agreed(p.Value), StringComparer.OrdinalIgnoreCase),
            posts.ToDictionary(p => p.Key, p => AgreedPosts(p.Value), StringComparer.OrdinalIgnoreCase));
    }

    // the posts when every blueprint playing the system carries the same ones, else none
    private static List<Dictionary<string, object>> AgreedPosts(IEnumerable<List<Dictionary<string, object>>> sets)
    {
        var all = sets.ToList();
        var first = JsonConvert.SerializeObject(all[0]);
        return all.All(x => JsonConvert.SerializeObject(x) == first) ? all[0] : [];
    }

    // A lens blueprint's post process components (construction script templates, default subobjects) as UPostProcessComponent
    // reads them: unset properties at the component's defaults (unbound, enabled, weight 1, blend radius 100 cm).
    private static List<Dictionary<string, object>> PostComponents(IEnumerable<UObject> exports)
    {
        var list = new List<Dictionary<string, object>>();
        foreach (var c in exports.Where(e => e.ExportType == "PostProcessComponent"))
        {
            if (c.GetOrDefault<FStructFallback?>("Settings") is not { } settings) continue;
            var (json, materials) = PostSettings.Read(settings);
            if (!json.HasValues && materials.Count == 0) continue;
            list.Add(new Dictionary<string, object>
            {
                ["Name"] = c.Name.Replace("_GEN_VARIABLE", ""),
                ["Priority"] = c.GetOrDefault("Priority", 0f),
                ["BlendWeight"] = c.GetOrDefault("BlendWeight", 1f),
                ["BlendRadius"] = c.GetOrDefault("BlendRadius", 100f),
                ["Unbound"] = c.GetOrDefault("bUnbound", true),
                ["Enabled"] = c.GetOrDefault("bEnabled", true),
                ["Settings"] = json,
                ["Materials"] = materials,
            });
        }
        return list;
    }

    // the values every blueprint sets alike (a system two blueprints colour differently keeps its own colour)
    private static Dictionary<string, object> Agreed(IEnumerable<Dictionary<string, object>> sets)
    {
        var all = sets.ToList();
        return all[0].Where(p => all.All(s => s.TryGetValue(p.Key, out var v) && Same(v, p.Value)))
            .ToDictionary(p => "User." + p.Key, p => p.Value);
    }

    private static bool Same(object a, object b) => a is float[] x && b is float[] y ? x.SequenceEqual(y) : Equals(a, b);

    // its native parent is a lens effect actor (NiagaraLensEffectBase or a game subclass of it)
    private static bool IsLens(UBlueprintGeneratedClass cls)
    {
        var chain = TimeOfDay.Chain(cls);
        var native = chain[^1].SuperStruct?.Name ?? "";
        return native.Contains("LensEffect", StringComparison.OrdinalIgnoreCase);
    }
}
