#nullable disable
using global::CUE4Parse.UE4.Assets;
using global::CUE4Parse.UE4.Assets.Exports;
using global::CUE4Parse.UE4.Assets.Exports.Texture;
using global::CUE4Parse.UE4.Assets.Objects;
using global::CUE4Parse.UE4.Objects.Engine;
using global::CUE4Parse.UE4.Objects.UObject;
using global::CUE4Parse_Conversion.Options;
using global::CUE4Parse_Conversion.Textures;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using FortnitePorting.CUE4Parse.Extensions;
using FortnitePorting.CUE4Parse.Options;

namespace FortnitePorting.MaterialPorter;

/// <summary>Everything a Blender build needs about one material instance: its chain, the master's graph and settings, and the chain's parameter values (child first).</summary>
public sealed class MaterialInfo
{
    public string Name { get; set; }
    public string Path { get; set; }
    public string Master { get; set; }
    public string Graph { get; set; }
    public List<string> Chain { get; set; } = new();
    public Dictionary<string, object> Asset { get; set; } = new();
    public Dictionary<string, object> Overrides { get; set; } = new();
    // parameter names are FNames, case-insensitive: an instance may spell "diffuse" what its parent calls "Diffuse"
    public Dictionary<string, double> Scalars { get; set; } = new(StringComparer.OrdinalIgnoreCase);
    public Dictionary<string, double[]> Vectors { get; set; } = new(StringComparer.OrdinalIgnoreCase);
    public Dictionary<string, string> Textures { get; set; } = new(StringComparer.OrdinalIgnoreCase);
    public Dictionary<string, bool> Switches { get; set; } = new(StringComparer.OrdinalIgnoreCase);
    public Dictionary<string, bool[]> Masks { get; set; } = new(StringComparer.OrdinalIgnoreCase);
    /// <summary>The Subsurface Profile skin scatters by (nearest instance overriding it, else the master's).</summary>
    public SubsurfaceInfo Subsurface { get; set; }
    /// <summary>True when the master was cooked without its editor graph (a UEFN island's material): Blender approximates from the textures and values.</summary>
    public bool Fallback { get; set; }
    /// <summary>Every texture the master samples, parameter or hard-coded (the only way a fallback knows the fixed ones).</summary>
    public List<string> ReferencedTextures { get; set; } = new();
    /// <summary>What the master's compiled shader (inline shader map) uses: textures sampled, parameters read (for fallbacks).</summary>
    public ShaderHints Shader { get; set; }

    internal static readonly JsonSerializer Snake = JsonSerializer.Create(new JsonSerializerSettings
    {
        ContractResolver = new Newtonsoft.Json.Serialization.DefaultContractResolver
        {
            NamingStrategy = new Newtonsoft.Json.Serialization.SnakeCaseNamingStrategy(),
        },
    });

    /// <summary>As the Blender extension reads it (snake_case; parameter names as they are).</summary>
    public JObject ToJson() => JObject.FromObject(this, Snake);
}

/// <summary>A Subsurface Profile as Blender's subsurface wants it: Radius (per channel, relative) and Scale (metres).</summary>
// UE's Burley profile scatters over MeanFreePathColor x MeanFreePathDistance / WorldUnitScale cm (Fortnite skin: ~2.6 / 1.5 / 0.7 mm);
// the legacy one over FalloffColor x ScatterRadius x WorldUnitScale cm.
public sealed class SubsurfaceInfo
{
    public string Profile { get; set; }
    public double[] Radius { get; set; }
    public double Scale { get; set; }
}

/// <summary>A texture on disk, as Blender should read it.</summary>
public sealed class TextureFile
{
    public string File { get; set; }
    public bool Srgb { get; set; }
    public int Width { get; set; }
    public int Height { get; set; }
    /// <summary>"2d", "cube", "volume" or "array"; volumes and arrays are stacks of slices, slice 0 on top.</summary>
    public string Kind { get; set; } = "2d";
    public int Depth { get; set; } = 1;
    public bool Hdr { get; set; }
    /// <summary>Sampled unfiltered (Filter TF_Nearest, or the Pixels2D group): a LUT, a pixel grid.</summary>
    public bool Nearest { get; set; }
    /// <summary>How UE addresses it past 0..1, per axis (AddressX, AddressY): "Wrap", "Clamp" or "Mirror".</summary>
    public string AddressX { get; set; } = "Wrap";
    public string AddressY { get; set; } = "Wrap";
    /// <summary>The cooked pixel format (PF_DXT1, PF_BC5, ...).</summary>
    public string Format { get; set; }
}

public sealed class MaterialService
{
    readonly GameContext game;
    readonly string cache;
    readonly SemaphoreSlim gate = new(1, 1);   // CUE4Parse loads one at a time
    readonly Dictionary<string, object> memo = new();
    readonly System.Collections.Concurrent.ConcurrentDictionary<string, JObject> mainExports = new();

    static readonly JsonSerializerSettings Ser = new() { ReferenceLoopHandling = ReferenceLoopHandling.Ignore };

    public MaterialService(GameContext game)
    {
        this.game = game;
        cache = Directory.CreateDirectory(System.IO.Path.Combine(GameContext.DataDir, "cache")).FullName;
        FortnitePorting.Exporting.MaterialPorter.IdleTrim.Trimming += mainExports.Clear;
    }

    string Dir(string sub) => Directory.CreateDirectory(System.IO.Path.Combine(cache, game.BuildVersion, sub)).FullName;

    static string Safe(string key) =>
        string.Join("~", key.Replace(".o.uasset", "").Replace(".uasset", "").Split('/', StringSplitOptions.RemoveEmptyEntries));

    // ------------------------------------------------------------ paths
    /// <summary>The key of the package holding path's editor-only half: its old "<path>.o.uasset", or (CUE4Parse since
    /// October 2026) the cooked package its optional segment is merged into; null if the game has neither.</summary>
    public string? EditorKey(string path)
    {
        if (ResolveKey(path, ".o.uasset") is { } old) return old;
        if (ResolveKey(path, ".uasset") is not { } key) return null;
        var files = game.Provider.Files;
        if (files.TryGetValue(key, out var loose) && IsLoose(loose)) return key;     // an uncooked package holds its own graph
        return files.TryGetValue(key, out var f) && f is global::CUE4Parse.UE4.IO.Objects.FIoStoreEntry entry &&
               files.TryGetOptionalSegmentPackage(entry.ChunkId.AsPackageId(), out _) ? key : null;
    }

    // A package read from a file on disk (an uncooked one, e.g. a UEFN project's), not from the game's containers.
    static bool IsLoose(global::CUE4Parse.FileProvider.Objects.GameFile file) =>
        file is global::CUE4Parse.FileProvider.Objects.OsGameFile;

    /// <summary>The editor-only exports of EditorKey's package (what an .o.uasset holds): its optional segment loaded on its
    /// own, as the .o.uasset was (merged into the cooked package, its references to the cooked half come out unresolved).</summary>
    async Task<List<global::CUE4Parse.UE4.Assets.Exports.UObject>> EditorExportsAsync(string key)
    {
        var files = game.Provider.Files;
        if (files.TryGetValue(key, out var loose) && IsLoose(loose))
            return (await game.Provider.LoadPackageAsync(key)).GetExports().Where(e => !NotGraph.Contains(e.ExportType)).ToList();
        if (!key.EndsWith(".o.uasset", StringComparison.OrdinalIgnoreCase) && files.TryGetValue(key, out var f) &&
            f is global::CUE4Parse.UE4.IO.Objects.FIoStoreEntry entry && files.TryGetOptionalSegmentPackage(entry.ChunkId.AsPackageId(), out var segment))
            return (await game.Provider.LoadPackageAsync(segment)).GetExports().ToList();
        return (await game.Provider.LoadPackageAsync(key)).GetExports().ToList();
    }

    /// <summary>Resolves "/Game/..", "/Engine/..", "/Plugin/..", "Pkg.Object", "Pkg.0" or a file key to the file key of "package+ext", if the game has it.</summary>
    public string ResolveKey(string p, string ext)
    {
        var provider = game.Provider;
        p = p.Trim();
        var dot = p.LastIndexOf('.');
        if (dot > p.LastIndexOf('/')) p = p[..dot];
        if (p.EndsWith(".o")) p = p[..^2];
        var tries = new List<string>();
        if (p.StartsWith("/Game/")) tries.Add("FortniteGame/Content/" + p[6..]);
        else if (p.StartsWith("/Engine/")) tries.Add("Engine/Content/" + p[8..]);
        else if (!p.StartsWith("/")) tries.Add(p);
        try { tries.Add(provider.FixPath(p)); } catch { /* not a mount path */ }
        foreach (var t in tries)
        {
            var baseKey = t;
            var d2 = baseKey.LastIndexOf('.');
            if (d2 > baseKey.LastIndexOf('/')) baseKey = baseKey[..d2];
            var k = baseKey + ext;
            if (provider.Files.TryGetValue(k, out var f)) return f.Path;
        }
        // a plugin mount: "/Plugin/Rest/Name" -> a key ending ".../Rest/Name<ext>" under that plugin
        // (walks every key; remembered until a newly mounted island adds keys)
        if (p.StartsWith("/"))
        {
            var scan = p + "|" + ext;
            if (mountScans.TryGetValue(scan, out var seen) && seen.Files == provider.Files.Count) return seen.Key;
            var parts = p.Trim('/').Split('/');
            // a mount FixPath knows was tried above (an island's missing .o.uasset walked 4 M keys, ~150 ms each)
            if (provider.VirtualPaths.ContainsKey(parts[0])) return null;
            var tail = "/" + string.Join('/', parts.Skip(1)) + ext;
            var hit = provider.Files.Keys.FirstOrDefault(k => k.EndsWith(tail, StringComparison.OrdinalIgnoreCase)
                                                             && k.Contains("/" + parts[0] + "/", StringComparison.OrdinalIgnoreCase));
            var found = hit == null ? null : provider.Files[hit].Path;
            mountScans[scan] = (provider.Files.Count, found);
            return found;
        }
        return null;
    }

    readonly System.Collections.Concurrent.ConcurrentDictionary<string, (int Files, string Key)> mountScans = new(StringComparer.OrdinalIgnoreCase);

    /// <summary>"/Game/X/T_A.0" (CUE4Parse's export index) -> "/Game/X/T_A.T_A".</summary>
    public static string ObjectPath(JToken reference)
    {
        if (reference == null || reference.Type != JTokenType.Object) return null;
        var path = (string)reference["ObjectPath"];
        var name = (string)reference["ObjectName"] ?? "";
        if (string.IsNullOrEmpty(path)) return null;
        var q = name.IndexOf('\'');
        if (q >= 0) name = name[(q + 1)..].TrimEnd('\'');
        name = name.Split(':').Last().Split('.').Last();
        var dot = path.LastIndexOf('.');
        return dot > 0 && path[(dot + 1)..].All(char.IsDigit) ? path[..dot] + "." + name : path;
    }

    async Task<T> Locked<T>(Func<Task<T>> f)
    {
        await gate.WaitAsync();
        try { return await f(); }
        finally { gate.Release(); }
    }

    // A package's main export (the one named after it), as JSON. Game packages' are kept until the export caches drop:
    // a master's JSON loads every package it references, again for each instance of it otherwise.
    async Task<JObject> MainExportAsync(string path)
    {
        var key = ResolveKey(path, ".uasset") ?? throw new FileNotFoundException("No package for " + path);
        var memoKey = game.BuildVersion + "|" + key;
        if (mainExports.TryGetValue(memoKey, out var kept)) return (JObject) kept.DeepClone();
        var pkg = await game.Provider.LoadPackageAsync(key);
        var name = System.IO.Path.GetFileNameWithoutExtension(key);
        var obj = pkg.GetExports().FirstOrDefault(e => e.Name == name) ?? pkg.GetExports().First();
        var json = JObject.Parse(JsonConvert.SerializeObject(obj, Ser));
        // a loose package (a UEFN project) can change under the app
        if (!(game.Provider.Files.TryGetValue(key, out var file) && file is global::CUE4Parse.FileProvider.Objects.OsGameFile))
            mainExports[memoKey] = (JObject) json.DeepClone();
        return json;
    }

    // ------------------------------------------------------------ graphs
    /// <summary>The expression graph of a material or function (in the editor-only .o.uasset), dumped as ue_graph reads it.</summary>
    public Task<string> GraphAsync(string path) => Locked(async () =>
    {
        var key = EditorKey(path);
        if (key == null)
        {
            // an island's own master or function: the cooked pak has no editor graph, the creator's project does
            if (await ProjectGraphAsync(path) is { } project) return project;
            throw new FileNotFoundException("No editor graph for " + path);
        }
        var file = System.IO.Path.Combine(Dir("graphs"), Safe(key) + ".json");
        // a loose package's graph is redone when its file changed (a project edited in UEFN)
        if (File.Exists(file) && !(game.Provider.Files.TryGetValue(key, out var source) && source is global::CUE4Parse.FileProvider.Objects.OsGameFile os
                                   && File.GetLastWriteTimeUtc(os.ActualFile.FullName) > File.GetLastWriteTimeUtc(file))) return file;
        await File.WriteAllTextAsync(file, JsonConvert.SerializeObject((await EditorExportsAsync(key)).ToArray(), Formatting.None, Ser));
        return file;
    });

    // What the editor-only package (<path>.o.uasset) holds of an uncooked package: expressions and editor data.
    // The Material or function itself, the instance and the thumbnail are in the cooked one.
    static readonly HashSet<string> NotGraph = new(StringComparer.Ordinal)
        { "Material", "MaterialFunction", "MaterialFunctionInstance", "MaterialInstanceConstant", "SceneThumbnailInfoWithPrimitive", "SceneThumbnailInfo" };

    // Bumped when the dump format of a project graph changes (older cached ones aren't reused).
    const int ProjectGraphRev = 3;

    // The graph of an island's master or function, from the uncooked package in the creator's UEFN project (IslandProjects).
    // Exports are dumped as GraphAsync does for an .o.uasset (enum values qualified as the cooked path writes them), with
    // the project's mount renamed to the island's ("/Cristaline/X/T_A" -> "/<guid>/X/T_A"), since the cooked pak has the
    // textures and functions under those paths; the project's uncooked textures are never read.
    // Cached beside the others, dropped when the project file is newer. Null if no project has it. Call inside the gate.
    async Task<string> ProjectGraphAsync(string path)
    {
        var hit = IslandProjects.Find(game.Provider, path);
        if (hit == null) return null;
        var safeProject = string.Concat(hit.Project.Name.Select(c => char.IsLetterOrDigit(c) || c is '-' or '_' ? c : '_'));
        var file = System.IO.Path.Combine(Dir("graphs"), Safe("island/" + hit.Guid + "/" + hit.Rel) + "~project" + ProjectGraphRev + "~" + safeProject + ".json");
        if (File.Exists(file) && File.GetLastWriteTimeUtc(file) >= File.GetLastWriteTimeUtc(hit.File)) return file;
        var key = hit.Project.KeyOf(hit.Rel) ?? throw new FileNotFoundException($"{hit.Project.Name} lists no package {hit.Rel}");
        var pkg = await hit.Project.Provider.LoadPackageAsync(key);
        var exports = pkg.GetExports().Where(e => !NotGraph.Contains(e.ExportType)).ToArray();
        await File.WriteAllTextAsync(file, IslandProjects.ToIsland(exports, Ser, hit));
        return file;
    }

    // ------------------------------------------------------------ instances
    /// <summary>An instance (or a material) and everything its chain sets, child first.</summary>
    public async Task<MaterialInfo> DescribeAsync(string path)
    {
        var sw = System.Diagnostics.Stopwatch.StartNew();
        // the chain only reads packages: Blender's parallel prefetch of an import's materials runs these side by side
        var info = await ChainAsync(path);
        await Locked(async () => { SkyValues(info, await DayValuesAsync()); return true; });
        if (info.Master != null && EditorKey(info.Master) == null)
        {
            // an island's own master: the creator's project if set up and it has it, else an approximation
            var project = await Locked(() => ProjectGraphAsync(info.Master));
            if (project != null) info.Graph = project;
            else
            {
                info.Fallback = true;
                await Locked(() => CookedDefaultsAsync(info));
            }
        }
        else if (info.Master != null) info.Graph = await GraphAsync(info.Master);
        Timing.Log("describe " + Bridge.ShortName(path), sw);
        return info;
    }

    // A sky dome's material (a master named M_Sky*) and its sun/moon's (a master naming a moon) get what the day sequence
    // gives the sky mesh's "Skydome" and "SunMoon" slots: the season's dome, whose parameters every M_Sky master shares.
    static void SkyValues(MaterialInfo info, DayValues day)
    {
        var master = (info.Master ?? "").Split('/').Last().Split('.')[0];
        var slot = master.StartsWith("M_Sky", StringComparison.OrdinalIgnoreCase) ? "Skydome"
                   : master.Contains("Moon", StringComparison.OrdinalIgnoreCase) ? "SunMoon" : null;
        if (slot == null || !day.Slots.TryGetValue(slot, out var set)) return;
        foreach (var (k, v) in set.Scalars) info.Scalars[k] = v;
        foreach (var (k, v) in set.Vectors) info.Vectors[k] = v;
    }

    async Task<MaterialInfo> ChainAsync(string path)
    {
        var info = new MaterialInfo { Path = path, Name = path.Split('/').Last().Split('.').Last() };
        var cur = path;
        string profile = null;
        for (var depth = 0; depth < 24 && cur != null; depth++)
        {
            var obj = await MainExportAsync(cur);
            info.Chain.Add(cur);
            var p = obj["Properties"] as JObject ?? new JObject();
            // an instance's profile counts when it overrides; the master's otherwise
            if (profile == null && ((string)obj["Type"] == "Material" || (bool?)p["bOverrideSubsurfaceProfile"] == true))
                profile = ObjectPath(p["SubsurfaceProfile"]);
            if ((string)obj["Type"] == "Material")
            {
                info.Master = cur;
                foreach (var k in new[] { "BlendMode", "ShadingModel", "TwoSided", "OpacityMaskClipValue", "bUseMaterialAttributes",
                                          "bTangentSpaceNormal", "MaterialDomain", "bIsSky", "bUsedWithSkeletalMesh",
                                          "TranslucencyLightingMode", "bAllowNegativeEmissiveColor", "DecalBlendMode", "ShadingModels",
                                          "BlendableLocation", "BlendablePriority", "bIsBlendable", "BlendableOutputAlpha" })
                    if (p[k] != null) info.Asset[k] = p[k].ToObject<object>();
                // UE's default, which the cooked asset leaves out (the add-on can't tell it from an older app's silence)
                info.Asset.TryAdd("TranslucencyLightingMode", "ETranslucencyLightingMode::TLM_VolumetricNonDirectional");
                // a master's own parameters are its graph's defaults, which the translator reads
                break;
            }
            Collect(p, info);
            await EditorMasksAsync(cur, info);
            cur = ObjectPath(p["Parent"]);
        }
        if (profile != null)
        {
            try { info.Subsurface = await ProfileAsync(profile); }
            catch { /* no profile to read: Blender's skin radius */ }
        }
        return info;
    }

    // A cooked master's parameter defaults (CachedExpressionData: names of each runtime parameter type beside values)
    // where the instances set none, plus every texture it references.
    async Task<bool> CookedDefaultsAsync(MaterialInfo info)
    {
        var obj = await MainExportAsync(info.Master);
        if (obj["CachedExpressionData"] is JObject ced)
        {
            JArray Names(int type) => ced[type == 0 ? "RuntimeEntries" : $"RuntimeEntries[{type}]"]?["ParameterInfoSet"] as JArray ?? new JArray();
            var scalars = ced["ScalarValues"] as JArray ?? new JArray();
            var vectors = ced["VectorValues"] as JArray ?? new JArray();
            var textures = ced["TextureValues"] as JArray ?? new JArray();
            var n = Names(0);
            for (var i = 0; i < n.Count && i < scalars.Count; i++)
                if ((string)n[i]["Name"] is { } name) info.Scalars.TryAdd(name, (double?)scalars[i] ?? 0);
            n = Names(1);
            for (var i = 0; i < n.Count && i < vectors.Count; i++)
                if ((string)n[i]["Name"] is { } name && vectors[i] is JObject v)
                    info.Vectors.TryAdd(name, new[] { (double?)v["R"] ?? 0, (double?)v["G"] ?? 0, (double?)v["B"] ?? 0, (double?)v["A"] ?? 1 });
            n = Names(3);
            for (var i = 0; i < n.Count && i < textures.Count; i++)
                if ((string)n[i]["Name"] is { } name && ObjectPath(textures[i]) is { } t) info.Textures.TryAdd(name, t);
        }
        try
        {
            if (await game.Provider.LoadPackageObjectAsync(info.Master) is global::CUE4Parse.UE4.Assets.Exports.Material.UMaterial m)
            {
                var list = new List<global::CUE4Parse.UE4.Objects.UObject.FPackageIndex>();
                m.AppendReferencedTextures(list, false);
                foreach (var t in list.Select(i => i.LoadOrDefault<UTexture>()).OfType<UTexture>().Concat(ImportedTextures(m)))
                    if (t.GetPathName() is { } tp && !info.ReferencedTextures.Contains(tp)) info.ReferencedTextures.Add(tp);
                // what the compiled shader really uses (its shader map): textures sampled, parameters read
                info.Shader = ShaderMapHints.For(ShaderMapHints.From(game.Provider, info.Master, m, info.ReferencedTextures), info.Scalars, info.Vectors);
            }
        }
        catch { /* only the parameters' textures, then */ }
        foreach (var t in info.Textures.Values)
            if (!info.ReferencedTextures.Contains(t)) info.ReferencedTextures.Add(t);
        return true;
    }

    /// <summary>The textures a cooked material's package imports, i.e. those its graph samples directly.</summary>
    // CUE4Parse fills ReferencedTextures this way only if the provider allows it (FortnitePorting's doesn't), and island masters have no others.
    public static List<UTexture> ImportedTextures(global::CUE4Parse.UE4.Assets.Exports.UObject material)
    {
        var found = new List<UTexture>();
        if (material.Owner is not global::CUE4Parse.UE4.Assets.AbstractUePackage pkg) return found;
        for (var i = 0; i < pkg.ImportMapLength; i++)
        {
            try
            {
                var r = pkg.ResolvePackageIndex(new global::CUE4Parse.UE4.Objects.UObject.FPackageIndex(pkg, -i - 1));
                if (r?.Class?.Name.Text.StartsWith("Texture", StringComparison.OrdinalIgnoreCase) == true
                    && r.TryLoad(out var tex) && tex is UTexture t)
                    found.Add(t);
            }
            catch { /* an import this build can't resolve */ }
        }
        return found;
    }

    async Task<SubsurfaceInfo> ProfileAsync(string path)
    {
        var s = (await MainExportAsync(path))["Properties"]?["Settings"];
        if (s == null) return null;
        double F(string k, double d) => (double?)s[k] ?? d;
        double[] Rgb(string k) => s[k] is JObject c ? new[] { (double?)c["R"] ?? 1, (double?)c["G"] ?? 1, (double?)c["B"] ?? 1 } : new[] { 1.0, 0.2, 0.1 };
        var wus = Math.Max(1e-4, F("WorldUnitScale", 0.1));
        var burley = (bool?)s["bEnableBurley"] ?? true;
        var cm = burley ? F("MeanFreePathDistance", 1.2) / wus : F("ScatterRadius", 1.2) * wus;
        return new SubsurfaceInfo
        {
            Profile = path.Split('/').Last().Split('.').Last(),
            Radius = burley ? Rgb("MeanFreePathColor") : Rgb("FalloffColor"),
            Scale = cm * 0.01,
        };
    }

    static string ParamName(JToken e) => (string)e["ParameterInfo"]?["Name"] ?? (string)e["ParameterName"];

    // An instance's static component masks. UE 5 keeps them editor-only (FStaticParameterSetEditorOnlyData) in the
    // MaterialInstanceEditorOnlyData of its optional <path>.o.uasset, which Fortnite ships beside the graphs; without
    // them a mask fell back to its default. A mask the instance doesn't override (bOverride false) is left to its parent.
    async Task EditorMasksAsync(string path, MaterialInfo info)
    {
        var key = EditorKey(path);
        // an island's instance has no editor package in the cooked pak: use the creator's project's
        var hit = key == null ? IslandProjects.Find(game.Provider, path) : null;
        if (key == null && hit == null) return;
        try
        {
            var exports = hit == null ? await EditorExportsAsync(key!)
                                      : (await hit.Project.Provider.LoadPackageAsync(hit.Project.KeyOf(hit.Rel) ?? throw new FileNotFoundException(hit.Rel))).GetExports();
            var ed = exports.FirstOrDefault(e => e.ExportType == "MaterialInstanceEditorOnlyData");
            if (ed == null) return;
            var sp = JObject.Parse(JsonConvert.SerializeObject(ed, Ser))["Properties"]?["StaticParameters"];
            foreach (var e in sp?["StaticComponentMaskParameters"] ?? new JArray())
                if (ParamName(e) is { } name && (bool?)e["bOverride"] != false)
                    info.Masks.TryAdd(name, new[] { (bool?)e["R"] ?? false, (bool?)e["G"] ?? false, (bool?)e["B"] ?? false, (bool?)e["A"] ?? false });
        }
        catch (Exception e) { Timing.Log($"editor data of {Bridge.ShortName(path)}: {e.Message}", new System.Diagnostics.Stopwatch()); }
    }

    // One level of the chain: values the child didn't set already.
    static void Collect(JObject p, MaterialInfo info)
    {
        static string Name(JToken e) => ParamName(e);
        foreach (var e in p["ScalarParameterValues"] ?? new JArray())
            info.Scalars.TryAdd(Name(e), (double)e["ParameterValue"]);
        foreach (var e in p["VectorParameterValues"] ?? new JArray())
        {
            var v = e["ParameterValue"];
            info.Vectors.TryAdd(Name(e), new[] { (double)v["R"], (double)v["G"], (double)v["B"], (double?)v["A"] ?? 1.0 });
        }
        foreach (var e in p["TextureParameterValues"] ?? new JArray())
        {
            var t = ObjectPath(e["ParameterValue"]);
            if (t != null) info.Textures.TryAdd(Name(e), t);
        }
        // static values: UE 5 keeps them in StaticParametersRuntime (older builds, StaticParameters)
        foreach (var sp in new[] { p["StaticParametersRuntime"], p["StaticParameters"] })
        {
            if (sp == null) continue;
            foreach (var e in sp["StaticSwitchParameters"] ?? new JArray())
                info.Switches.TryAdd(Name(e), (bool?)e["Value"] ?? false);
            foreach (var e in sp["StaticComponentMaskParameters"] ?? new JArray())
                info.Masks.TryAdd(Name(e), new[] { (bool?)e["R"] ?? false, (bool?)e["G"] ?? false, (bool?)e["B"] ?? false, (bool?)e["A"] ?? false });
        }
        // an override set to the struct's default value (Opaque, DefaultLit, one-sided...) isn't serialized,
        // only its bOverride_ flag: that default is the override
        if (p["BasePropertyOverrides"] is JObject o)
            foreach (var (k, d) in OverrideDefaults)
                if ((bool?)o["bOverride_" + k] == true)
                    info.Overrides.TryAdd(k, o[k]?.ToObject<object>() ?? d);
    }

    // FMaterialInstanceBasePropertyOverrides' defaults (its constructor).
    static readonly (string Key, object Default)[] OverrideDefaults =
    {
        ("BlendMode", "EBlendMode::BLEND_Opaque"), ("ShadingModel", "EMaterialShadingModel::MSM_DefaultLit"),
        ("TwoSided", false), ("OpacityMaskClipValue", 0.333333), ("bIsThinSurface", false),
    };

    // ------------------------------------------------------------ textures
    // One task per texture, so a prefetch and Blender's request share it; a texture is decoded to a file in the cache
    // (PNG, or HDR for float formats) with a sidecar record that a later session reuses.
    readonly System.Collections.Concurrent.ConcurrentDictionary<string, Lazy<Task<TextureFile>>> textures = new(StringComparer.OrdinalIgnoreCase);
    readonly SemaphoreSlim encoders = new(Math.Max(2, Environment.ProcessorCount / 2));

    /// <summary>The largest mip textures are exported at (0: full size); a map import sets it for its duration.</summary>
    // Hundreds of full-size textures make a map scene slow to show in Blender, and the smaller mips are often
    // already in the install (no CDN download).
    public int MaxTextureSize { get; set; }

    /// <summary>A texture as a PNG (HDR for float formats): what the app shows and the Files page exports.</summary>
    public Task<TextureFile> TextureAsync(string path) => TextureAsync(path, false);

    /// <summary>A texture for Blender: for the game's own compression (BC1/BC3/BC5/BC7, BGRA8) the mip data as a DDS, with no decode or encode (loads faster than PNG); else a PNG. A normal map has X in alpha and Y in green (<see cref="NormalPacking"/>).</summary>
    public Task<TextureFile> BlenderTextureAsync(string path, int? cap = null) => TextureAsync(path, true, cap);

    Task<TextureFile> TextureAsync(string path, bool raw, int? sizeCap = null)
    {
        var cap = sizeCap ?? MaxTextureSize;
        var key = (cap > 0 ? path + "@" + cap : path) + (raw ? "#dds" : "");
        var lazy = textures.GetOrAdd(key, _ => new Lazy<Task<TextureFile>>(() =>
        {
            var t = Task.Run(() => ExportTextureAsync(path, cap, raw));
            // a failure isn't kept: the next ask tries again
            t.ContinueWith(_ => textures.TryRemove(key, out var _), TaskContinuationOptions.OnlyOnFaulted);
            return t;
        }));
        return lazy.Value;
    }

    // The game's pixel formats Blender reads from a DDS as they are (DXGI format numbers).
    static readonly Dictionary<string, uint> RawFormats = new()
    {
        ["PF_DXT1"] = 71, ["PF_DXT3"] = 74, ["PF_DXT5"] = 77, ["PF_BC5"] = 83, ["PF_BC7"] = 98, ["PF_B8G8R8A8"] = 87,
    };

    // A texture's mips as a DDS file, first mip first. BC1-BC3 get the legacy "DXT1"/"DXT3"/"DXT5" header, the only ones Blender
    // keeps compressed on the GPU (4-8x less memory than the RGBA it decodes the others to), with their mips (without
    // them a distant surface shimmers). Others: DX10 header, one mip.
    static void WriteDds(string file, int width, int height, uint dxgi, IReadOnlyList<byte[]> mips)
    {
        uint? legacy = dxgi switch { 71 => 0x31545844u, 74 => 0x33545844u, 77 => 0x35545844u, _ => null };   // "DXT1" "DXT3" "DXT5"
        if (legacy is null) mips = [mips[0]];
        using var f = new BinaryWriter(File.Create(file));
        f.Write(0x20534444u);                                   // "DDS "
        f.Write(124u);
        f.Write(0x1u | 0x2u | 0x4u | 0x1000u | 0x80000u | (mips.Count > 1 ? 0x20000u : 0u));   // + mip count
        f.Write((uint)height);
        f.Write((uint)width);
        f.Write((uint)mips[0].Length);
        f.Write(0u);                                            // depth
        f.Write((uint)mips.Count);
        for (var i = 0; i < 11; i++) f.Write(0u);
        f.Write(32u); f.Write(0x4u); f.Write(legacy ?? 0x30315844u);   // pixel format: its FourCC, or "DX10"
        for (var i = 0; i < 5; i++) f.Write(0u);
        f.Write(0x1000u | (mips.Count > 1 ? 0x400008u : 0u)); f.Write(0u); f.Write(0u); f.Write(0u); f.Write(0u);
        if (legacy is null)
        {
            f.Write(dxgi); f.Write(3u); f.Write(0u); f.Write(1u); f.Write(0u);   // 2D texture, one
        }
        foreach (var mip in mips) f.Write(mip);
    }

    /// <summary>Textures Blender will soon ask for, exported in the background meanwhile.</summary>
    public void Prefetch(IEnumerable<string> paths)
    {
        foreach (var p in paths.Where(p => !string.IsNullOrEmpty(p)))
            _ = BlenderTextureAsync(p).ContinueWith(t => _ = t.Exception, TaskContinuationOptions.OnlyOnFaulted);
    }

    /// <summary>Bumped when what a cached texture file holds changes.</summary>
    const int TextureCacheVersion = 6;     // 3: BC1-BC3 DDS with the legacy header and their mips; 5: normal maps X in alpha; 6: UEFN colour adjustments

    /// <summary>Textures made here, not in the game (LEGO colour grids, an effect's exposed curve), written to GeneratedDir.</summary>
    // /MaterialPorter/Generated/<name>.<name> is GeneratedDir/<name>.png (or .hdr, linear), named for its content;
    // a name ending in _Lin is linear, else sRGB.
    public const string GeneratedRoot = "/MaterialPorter/Generated/";

    public string GeneratedDir => Directory.CreateDirectory(System.IO.Path.Combine(cache, "generated")).FullName;   // named for content: no version

    TextureFile GeneratedTexture(string path)
    {
        var name = path[GeneratedRoot.Length..].Split('.')[0];
        // an effect's curve past 1 (FortnitePorting's Effects.ExposedCurve): Radiance HDR, linear
        var hdr = System.IO.Path.Combine(GeneratedDir, name + ".hdr");
        if (File.Exists(hdr) && HdrSize(hdr) is (int w, int h))
            return new TextureFile { File = hdr, Width = w, Height = h, Srgb = false, Hdr = true };
        var file = System.IO.Path.Combine(GeneratedDir, name + ".png");
        if (!File.Exists(file)) throw new FileNotFoundException("no generated texture " + name);
        using var codec = SkiaSharp.SKCodec.Create(file);
        return new TextureFile
        {
            File = file, Width = codec.Info.Width, Height = codec.Info.Height,
            Srgb = !name.EndsWith("_Lin", StringComparison.OrdinalIgnoreCase),
        };
    }

    // A Radiance HDR file's size, from its resolution line ("-Y h +X w"), or null.
    static (int Width, int Height)? HdrSize(string file)
    {
        using var reader = new StreamReader(file, System.Text.Encoding.ASCII);
        for (var i = 0; i < 32 && reader.ReadLine() is { } line; i++)
        {
            var parts = line.Split(' ', StringSplitOptions.RemoveEmptyEntries);
            if (parts.Length == 4 && parts[0] is "-Y" or "+Y" && int.TryParse(parts[1], out var h) && int.TryParse(parts[3], out var w))
                return (w, h);
        }
        return null;
    }

    async Task<TextureFile> ExportTextureAsync(string path, int cap = 0, bool raw = false)
    {
        if (path.StartsWith(GeneratedRoot, StringComparison.OrdinalIgnoreCase)) return GeneratedTexture(path);
        var sw = System.Diagnostics.Stopwatch.StartNew();
        var tex = await game.Provider.LoadPackageObjectAsync<UTexture>(path);
        var stem = System.IO.Path.Combine(Dir("textures"), Safe(ResolveKey(path, ".uasset") ?? path));
        // a copy made while the full-size mips couldn't stream is made again once they can
        var full = tex.PlatformData?.Mips?.FirstOrDefault()?.SizeX ?? 0;
        if (cap > 0 && full > cap)
        {
            stem += "@" + cap;      // kept apart from the full-size copy
            full = cap;
        }
        else cap = 0;
        var meta = stem + (raw ? ".dds" : "") + ".meta.json";
        try
        {
            if (File.Exists(meta))
            {
                var rec = JsonConvert.DeserializeObject<CachedTexture>(await File.ReadAllTextAsync(meta));
                // a non-BC5 normal map once copied raw lacks X in alpha: made again
                var unpacked = tex.IsNormalMap && rec?.Texture?.File?.EndsWith(".dds") == true && rec.Texture.Format != "PF_BC5";
                // an array once cached as its first slice only (a tall slice counted as several): made again
                var sliced = tex is UTexture2DArray && rec?.Texture is { } t && tex.PlatformData?.Mips?.FirstOrDefault() is { SizeZ: > 0 } m
                             && (t.Depth != m.SizeZ || (long) t.Height * m.SizeX != (long) t.Width * m.SizeY * t.Depth);
                // 6: UEFN project textures with colour adjustments (only those were made wrong before)
                var current = rec?.Version == TextureCacheVersion
                              || (rec?.Version == 5 && FortnitePorting.Exporting.MaterialPorter.TextureAdjustments.Of(tex) == null);
                // a float texture once cached as .hdr (no sign, no alpha): made again as .exr
                var rgbe = rec?.Texture?.File?.EndsWith(".hdr") == true;
                if (current && rec!.Texture != null && File.Exists(rec.Texture.File) && rec.Texture.Width >= full && !unpacked && !sliced && !rgbe)
                {
                    Timing.Log($"texture {Bridge.ShortName(path)} (cached)", sw);
                    return Sampling(rec.Texture, tex);
                }
            }
        }
        catch { /* a broken record: export again */ }

        // the mip's own data, when Blender reads its format: no decode or encode. Normal maps only as BC5, the one
        // raw format repacked with X in alpha (UEFN project ones arrive as BGRA8 decoded from their source)
        if (raw && tex is UTexture2D t2 && t2.PlatformData is { } pd && pd.VTData == null && RawFormats.TryGetValue(pd.PixelFormat ?? "", out var dxgi)
            && (!tex.IsNormalMap || dxgi == 83))
        {
            try
            {
                var mip = pd.Mips.Where(m => cap <= 0 || m.SizeX <= cap).FirstOrDefault(m => m.EnsureValidBulkData(null, 0));
                if (mip?.BulkData?.Data is { Length: > 0 } bytes)
                {
                    var file = stem + ".dds";
                    // a BC5 normal map as DXT5 (X in alpha): kept compressed on the GPU, with its mips
                    var packNormal = tex.IsNormalMap;
                    if (packNormal) dxgi = 77;
                    // the smaller mips after it, while each exists and is half the one before
                    var chain = new List<byte[]> { packNormal ? NormalPacking.Bc5ToDxt5(bytes) : bytes };
                    var (w, h) = (mip.SizeX, mip.SizeY);
                    foreach (var next in pd.Mips.SkipWhile(m => m != mip).Skip(1))
                    {
                        if (next.SizeX != Math.Max(1, w / 2) || next.SizeY != Math.Max(1, h / 2)
                            || !next.EnsureValidBulkData(null, 0) || next.BulkData?.Data is not { Length: > 0 } data) break;
                        chain.Add(packNormal ? NormalPacking.Bc5ToDxt5(data) : data);
                        (w, h) = (next.SizeX, next.SizeY);
                    }
                    WriteDds(file, mip.SizeX, mip.SizeY, dxgi, chain);
                    var rec = Sampling(new TextureFile { File = file, Srgb = tex.SRGB, Width = mip.SizeX, Height = mip.SizeY }, tex);
                    await File.WriteAllTextAsync(meta, JsonConvert.SerializeObject(new CachedTexture { Version = TextureCacheVersion, Texture = rec }));
                    Timing.Log($"texture {Bridge.ShortName(path)} {mip.SizeX}x{mip.SizeY} {pd.PixelFormat} as DDS", sw);
                    return rec;
                }
            }
            catch (Exception e) { Timing.Log($"texture {Bridge.ShortName(path)}: raw copy failed ({e.Message}), decoded", sw); }
        }

        await encoders.WaitAsync();
        try
        {
            var tLoad = sw.Elapsed.TotalMilliseconds;
            var slices = 1;
            CTexture? ct;
            if (tex is UTexture2DArray array)
            {
                ct = StackSlices(array, cap, out slices);
                // some arrays don't decode from their platform data (PN_EndGame's biome grass, 44.00): their sources do
                if (ct == null) (ct, slices) = StackSources(array, cap);
            }
            else ct = cap > 0 ? TextureDecoder.Decode(tex, cap, SharedExportOptions.Default) : tex.Decode(SharedExportOptions.Default);
            if (ct == null) throw new InvalidDataException("Could not decode " + path);
            var tDecode = sw.Elapsed.TotalMilliseconds;
            if (raw && tex.IsNormalMap) NormalPacking.RedToAlpha(ct);     // Blender reads every normal map's X from alpha
            var (data, ext) = EncodeTexture(ct);
            var tEncode = sw.Elapsed.TotalMilliseconds;
            var file = stem + "." + ext;
            await File.WriteAllBytesAsync(file, data);
            var kind = tex switch
            {
                UTextureCube => "cube",
                UVolumeTexture => "volume",
                UTexture2DArray => "array",
                _ => "2d",
            };
            var depth = kind == "array" ? slices : kind == "volume" && ct.Width > 0 ? Math.Max(1, ct.Height / ct.Width) : 1;
            var result = Sampling(new TextureFile
            {
                File = file, Srgb = tex.SRGB, Width = ct.Width, Height = ct.Height, Kind = kind, Depth = depth,
                Hdr = ext is "hdr" or "exr",
            }, tex);
            await File.WriteAllTextAsync(meta, JsonConvert.SerializeObject(new CachedTexture { Version = TextureCacheVersion, Texture = result }));
            Timing.Log($"texture {Bridge.ShortName(path)} {ct.Width}x{ct.Height} {ct.PixelFormat}: load {tLoad:0} decode {tDecode - tLoad:0} encode {tEncode - tDecode:0} ({data.Length / 1024} KB)", sw);
            return result;
        }
        finally { encoders.Release(); }
    }

    // CUE4Parse's plain Decode keeps an array's first slice only; the plugin reads all of them as one vertical stack,
    // slice 0 on top (LEGO faces keep their lashes in slice 2 of the eye atlas)
    static CTexture? StackSlices(UTexture2DArray tex, int cap, out int count)
    {
        var slices = tex.DecodeTextureArray(cap > 0 ? tex.GetMipIndexByMaxSize(cap) : tex.GetFirstMipIndex(), SharedExportOptions.Default);
        count = slices?.Length ?? 0;
        if (slices is not { Length: > 0 } || slices.Any(s => s == null)) return null;
        return new CTexture(slices[0].Width, slices[0].Height * slices.Length, slices[0].PixelFormat, slices.SelectMany(s => s.Data).ToArray());
    }

    // The same stack from the array's SourceTextures, each decoded on its own; null unless all match in size and format.
    static (CTexture?, int) StackSources(UTexture2DArray tex, int cap)
    {
        if (tex.GetOrDefault<FPackageIndex[]>("SourceTextures") is not { Length: > 0 } sources) return (null, 0);
        var slices = new List<CTexture>();
        foreach (var source in sources)
        {
            if (!source.TryLoad<UTexture2D>(out var src)) return (null, 0);
            var s = cap > 0 ? TextureDecoder.Decode(src, cap, SharedExportOptions.Default) : src.Decode(SharedExportOptions.Default);
            if (s == null || slices.Count > 0 && (s.Width != slices[0].Width || s.Height != slices[0].Height || s.PixelFormat != slices[0].PixelFormat))
                return (null, 0);
            slices.Add(s);
        }
        return (new CTexture(slices[0].Width, slices[0].Height * slices.Count, slices[0].PixelFormat, slices.SelectMany(s => s.Data).ToArray()), slices.Count);
    }

    // A record's sampler state, read from the texture each time (cached records predate some of it).
    // Unfiltered means Filter is TF_Nearest, counting only a stored property (CUE4Parse's UTexture.Filter says
    // TF_Nearest when it isn't stored, where UE's default is TF_Default), or TEXTUREGROUP_Pixels2D.
    static TextureFile Sampling(TextureFile rec, UTexture tex)
    {
        if (tex.Format != EPixelFormat.PF_Unknown)
        {
            rec.Format = tex.Format.ToString();
            // UE decodes sRGB in the sampler, and only formats with an sRGB variant have one (BC1-3, BC7, 8-bit RGBA);
            // a BC4/BC5/BC6H/G8/float texture reads as stored whatever its SRGB flag says
            rec.Srgb = tex.SRGB && SrgbFormat(tex.Format);
        }
        rec.Nearest = Nearest(tex);
        rec.AddressX = Address(tex.GetTextureAddressX());
        rec.AddressY = Address(tex.GetTextureAddressY());
        return rec;
    }

    static bool SrgbFormat(EPixelFormat f) => f is EPixelFormat.PF_DXT1 or EPixelFormat.PF_DXT3 or EPixelFormat.PF_DXT5
        or EPixelFormat.PF_BC7 or EPixelFormat.PF_B8G8R8A8 or EPixelFormat.PF_R8G8B8A8 or EPixelFormat.PF_A8R8G8B8
        || f.ToString().StartsWith("PF_ASTC", StringComparison.Ordinal) || f.ToString().StartsWith("PF_ETC2", StringComparison.Ordinal);

    static string Address(TextureAddress a) => a switch
    {
        TextureAddress.TA_Clamp => "Clamp",
        TextureAddress.TA_Mirror => "Mirror",
        _ => "Wrap",
    };

    static bool Nearest(UTexture tex) =>
        tex.Properties.FirstOrDefault(p => p.Name.Text == "Filter")?.Tag?.GenericValue?.ToString()?.EndsWith("TF_Nearest", StringComparison.Ordinal) == true
        || tex.LODGroup == global::CUE4Parse.UE4.Assets.Exports.Texture.TextureGroup.TEXTUREGROUP_Pixels2D;

    sealed class CachedTexture
    {
        public int Version { get; set; }
        public TextureFile Texture { get; set; }
    }

    // 8-bit colour straight to PNG with Skia at a fast setting (Sub filter, zlib 1): 3-6x quicker than the library's
    // default (all filters, zlib 6) for files about a third bigger. Anything else goes through CUE4Parse.
    static (byte[] Data, string Ext) EncodeTexture(CTexture ct)
    {
        var type = ct.PixelFormat switch
        {
            EPixelFormat.PF_R8G8B8A8 => SkiaSharp.SKColorType.Rgba8888,
            EPixelFormat.PF_B8G8R8A8 => SkiaSharp.SKColorType.Bgra8888,
            _ => SkiaSharp.SKColorType.Unknown,
        };
        if (ExrWriter.Encode(ct) is { } exr) return (exr, "exr");
        if (type != SkiaSharp.SKColorType.Unknown && ct.Data != null && ct.Data.Length >= ct.Width * ct.Height * 4)
        {
            var info = new SkiaSharp.SKImageInfo(ct.Width, ct.Height, type, SkiaSharp.SKAlphaType.Unpremul);
            var pin = System.Runtime.InteropServices.GCHandle.Alloc(ct.Data, System.Runtime.InteropServices.GCHandleType.Pinned);
            try
            {
                using var pm = new SkiaSharp.SKPixmap(info, pin.AddrOfPinnedObject());
                using var png = pm.Encode(new SkiaSharp.SKPngEncoderOptions(SkiaSharp.SKPngEncoderFilterFlags.Sub, 1));
                if (png != null) return (png.ToArray(), "png");
            }
            finally { pin.Free(); }
        }
        var opts = new ExportOptions(texturePlatform: ETexturePlatform.DesktopMobile, textureFormat: ETextureFormat.Png,
                                     exportHdrTexturesAsHdr: true);
        var data = ct.Encode(opts, out var ext);
        return (data, ext.Trim('.').ToLowerInvariant());
    }

    // ------------------------------------------------------------ collections
    /// <summary>A material parameter collection's values {"scalars": {..}, "vectors": {..}}: defaults, overlaid with what the season's day sequence gives at <see cref="TimeOfDay"/>.</summary>
    // FortniteMaterialParameters' sky and cloud colours are black placeholders that the sequence drives.
    /// <summary>A material's compiled base pass shaders (its master's, base64 DXIL) and shader hints under its chain's values,
    /// for the UE bridge to translate when the master has no graph.</summary>
    public async Task<object> ShaderCodeAsync(string path)
    {
        var info = await ChainAsync(path);
        await Locked(() => CookedDefaultsAsync(info));
        var code = await Locked(() => Task.FromResult(ShaderCode.Read(game.Provider, info.Master)))
                   ?? throw new KeyNotFoundException("no base pass shaders for " + info.Master);
        return new
        {
            master = info.Master, platform = code.Platform, vertex_factory = code.VertexFactory,
            pixel_type = code.PixelType, pixel = Convert.ToBase64String(code.Pixel ?? []),
            vertex_type = code.VertexType, vertex = code.Vertex == null ? null : Convert.ToBase64String(code.Vertex),
            pixel_binds = code.PixelBinds, vertex_binds = code.VertexBinds, code_note = code.Note,
            depth = code.Depth == null ? null : new
            {
                pixel_type = code.Depth.PixelType, pixel = Convert.ToBase64String(code.Depth.Pixel ?? []), pixel_binds = code.Depth.PixelBinds,
                vertex_type = code.Depth.VertexType, vertex = Convert.ToBase64String(code.Depth.Vertex ?? []), vertex_binds = code.Depth.VertexBinds,
            },
            shader = info.Shader == null ? null : JObject.FromObject(info.Shader, MaterialInfo.Snake),
            collections = await Locked(() => ShaderCollectionsAsync(info.Master)),
        };
    }

    // The master's parameter collections in binding order (each a uniform buffer: its scalars packed four to a
    // register, then one register per vector), with their parameters' names and ids.
    async Task<List<object>> ShaderCollectionsAsync(string master)
    {
        var ced = (await MainExportAsync(master))["CachedExpressionData"];
        var paths = (ced?["ParameterCollectionValues"] as JArray ?? new JArray())
            .Select(v => (string)v["AssetPathName"]).Where(v => !string.IsNullOrEmpty(v)).Distinct().ToList();
        var list = new List<object>();
        foreach (var path in paths)
        {
            var p = (await MainExportAsync(path))["Properties"] as JObject ?? new JObject();
            object[] Of(string key) => (p[key] as JArray ?? new JArray())
                .Select(e => (object)new { name = (string)e["ParameterName"], id = (string)e["Id"] }).ToArray();
            list.Add(new { path, scalars = Of("ScalarParameters"), vectors = Of("VectorParameters") });
        }
        return list;
    }

    public Task<JObject> CollectionAsync(string path) => Locked(async () =>
    {
        var p = (await MainExportAsync(path))["Properties"] as JObject ?? new JObject();
        var scalars = new JObject();
        var vectors = new JObject();
        foreach (var e in p["ScalarParameters"] ?? new JArray())
            scalars[(string)e["ParameterName"]] = (double?)e["DefaultValue"] ?? 0.0;
        foreach (var e in p["VectorParameters"] ?? new JArray())
        {
            // left out when it's the struct's own default, (0,0,0,0) (FCollectionVectorParameter: ForceInitToZero)
            var v = e["DefaultValue"];
            vectors[(string)e["ParameterName"]] = new JArray((double?)v?["R"] ?? 0, (double?)v?["G"] ?? 0, (double?)v?["B"] ?? 0, (double?)v?["A"] ?? 0);
        }
        var day = await DayValuesAsync();
        var name = path.Split('/').Last().Split('.')[0];
        if (day.Collections.TryGetValue(name, out var set))
        {
            foreach (var (k, v) in set.Scalars) scalars[k] = v;
            foreach (var (k, v) in set.Vectors) vectors[k] = new JArray(v);
        }
        return new JObject { ["scalars"] = scalars, ["vectors"] = vectors };
    });

    // ------------------------------------------------------------ time of day
    /// <summary>The in-game hour (0-24) whose day sequence values materials get.</summary>
    public double TimeOfDay { get; set; } = 12;

    sealed class ParamValues
    {
        public Dictionary<string, double> Scalars { get; } = new();
        public Dictionary<string, double[]> Vectors { get; } = new();
    }

    sealed class DayValues
    {
        /// <summary>A parameter collection (by asset name) -> the values the sequence gives it.</summary>
        public Dictionary<string, ParamValues> Collections { get; } = new(StringComparer.OrdinalIgnoreCase);
        /// <summary>A sky mesh's material slot ("Skydome", "SunMoon") -> the values the sequence gives its material.</summary>
        public Dictionary<string, ParamValues> Slots { get; } = new(StringComparer.OrdinalIgnoreCase);
        public double Hour;
    }

    DayValues day;

    (object Provider, List<IPackage> Packages) daySequences;

    // The season's day sequences, lowest bias first (a higher one wins a track both key): what the current island plays,
    // else the newest DS_BR_Ch<n>S<n> for a build whose map data doesn't say.
    async Task<List<IPackage>> DaySequencesAsync()
    {
        if (daySequences.Provider == game.Provider) return daySequences.Packages;
        var packages = await IslandSequencesAsync();
        if (packages == null || packages.Count == 0)
        {
            var key = game.Provider.Files.Keys
                .Select(k => (Key: k, M: System.Text.RegularExpressions.Regex.Match(System.IO.Path.GetFileName(k), @"^DS_BR_Ch(\d+)S(\d+)\.uasset$", System.Text.RegularExpressions.RegexOptions.IgnoreCase)))
                .Where(x => x.M.Success)
                .OrderByDescending(x => int.Parse(x.M.Groups[1].Value)).ThenByDescending(x => int.Parse(x.M.Groups[2].Value))
                .Select(x => x.Key).FirstOrDefault();
            packages = key != null ? [await game.Provider.LoadPackageAsync(key)] : [];
        }
        daySequences = (game.Provider, packages);
        return packages;
    }

    // Battle Royale's map (the one map UI data under the Apollo minimap material names) -> its world settings'
    // WorldTimeOfDayManager -> the nearest class's DaySequenceCollections -> their sequences without a condition
    // (the rest are scalability's). Null when the build's data doesn't lead there.
    async Task<List<IPackage>> IslandSequencesAsync()
    {
        try
        {
            var maps = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            foreach (var file in game.Provider.Files.Keys.Where(f => f.Contains("/Content/UI/IngameMap/", StringComparison.OrdinalIgnoreCase)
                                                                     && f.EndsWith("MapUIData.uasset", StringComparison.OrdinalIgnoreCase)).ToList())
            {
                var data = (await game.Provider.LoadPackageAsync(file)).GetExports().FirstOrDefault(e => e.ExportType == "FortMapUIData");
                if (data != null && data.TryGetValue(out string map, "MapPath") && data.TryGetValue(out FSoftObjectPath material, "MapMaterial")
                    && material.AssetPathName.Text.Contains("Apollo", StringComparison.OrdinalIgnoreCase))
                    maps.Add(map);
            }
            if (maps.Count != 1) return null;
            var world = (await game.Provider.LoadPackageAsync(maps.Single())).GetExports().FirstOrDefault(e => e.ExportType.EndsWith("WorldSettings"));
            if (world == null || !world.TryGetValue(out FSoftObjectPath manager, "WorldTimeOfDayManager")) return null;
            var sequences = new List<(int Bias, IPackage Package)>();
            for (var cls = await manager.LoadAsync() as UBlueprintGeneratedClass; cls != null; cls = cls.SuperStruct?.Load<UStruct>() as UBlueprintGeneratedClass)
            {
                if (cls.ClassDefaultObject is not { } cdoRef || !cdoRef.TryLoad(out var cdo) || cdo == null) continue;
                if (!cdo.TryGetValue(out UObject[] collections, "DaySequenceCollections")) continue;
                foreach (var collection in collections.Where(c => c != null))
                    foreach (var entry in collection.GetOrDefault("DaySequences", Array.Empty<FStructFallback>()))
                    {
                        if (entry.GetOrDefault<FStructFallback>("Conditions")?.GetOrDefault<UScriptMap>("Conditions") is { Properties.Count: > 0 }) continue;
                        if (entry.TryGetValue(out UObject sequence, "Sequence") && sequence?.Owner is { } package)
                            sequences.Add((entry.GetOrDefault("BiasOffset", 0), package));
                    }
                break;
            }
            return sequences.OrderBy(s => s.Bias).Select(s => s.Package).ToList();
        }
        catch (Exception e)
        {
            Serilog.Log.Warning("[Material Porter] time of day: the island's day sequences didn't read ({Error})", e.Message);
            return null;
        }
    }

    // The season's day sequences evaluated at TimeOfDay: their parameter collection tracks and their sky mesh's
    // material tracks. A sequence is one day long (playback range 24 in-game hours); channel keys are cubic, linear
    // or constant, held before the first and after the last.
    async Task<DayValues> DayValuesAsync()
    {
        if (day != null && day.Hour == TimeOfDay) return day;
        var values = new DayValues { Hour = TimeOfDay };
        var sw = System.Diagnostics.Stopwatch.StartNew();
        try
        {
            var packages = await DaySequencesAsync();
            foreach (var pkg in packages)
            {
                // by export index: a sequence's names repeat (each track's section is "..._0")
                var exports = pkg.GetExports().Select(e => JObject.Parse(JsonConvert.SerializeObject(e, Ser))).ToList();
                var movie = exports.FirstOrDefault(e => (string)e["Type"] == "MovieScene")?["Properties"];
                var dayTicks = (double?)movie?["PlaybackRange"]?["Value"]?["UpperBound"]?["Value"]?["Value"] ?? 19200000;
                var t = TimeOfDay / 24.0 * dayTicks;
                JObject Section(JToken r) => ((string)r?["ObjectPath"])?.Split('.').Last() is { } i && int.TryParse(i, out var n) && n >= 0 && n < exports.Count
                    ? exports[n]["Properties"] as JObject : null;
                foreach (var e in exports)
                {
                    var p = e["Properties"];
                    ParamValues target = null;
                    if ((string)e["Type"] == "MovieSceneMaterialParameterCollectionTrack" && ((string)p?["MPC"]?["ObjectName"])?.Split('\'') is { Length: > 1 } mpc)
                        target = values.Collections.TryGetValue(mpc[1], out var c) ? c : values.Collections[mpc[1]] = new ParamValues();
                    else if ((string)e["Type"] == "MovieSceneComponentMaterialTrack" && (string)p?["MaterialInfo"]?["MaterialSlotName"] is { } slot)
                        target = values.Slots.TryGetValue(slot, out var s) ? s : values.Slots[slot] = new ParamValues();
                    if (target == null) continue;
                    foreach (var r in p["Sections"] ?? new JArray())
                    {
                        if (Section(r) is not { } sec) continue;
                        foreach (var sp in (sec["ScalarParameterNamesAndCurves"] ?? sec["ScalarParameterInfosAndCurves"]) ?? new JArray())
                            if (((string)sp["ParameterName"] ?? (string)sp["ParameterInfo"]?["Name"]) is { } n && Channel(sp["ParameterCurve"], t) is { } v)
                                target.Scalars[n] = v;
                        foreach (var cp in (sec["ColorParameterNamesAndCurves"] ?? sec["ColorParameterInfosAndCurves"]) ?? new JArray())
                        {
                            if (((string)cp["ParameterName"] ?? (string)cp["ParameterInfo"]?["Name"]) is not { } n) continue;
                            var rgba = new[] { Channel(cp["RedCurve"], t), Channel(cp["GreenCurve"], t), Channel(cp["BlueCurve"], t), Channel(cp["AlphaCurve"], t) };
                            if (rgba.All(x => x == null)) continue;
                            target.Vectors[n] = rgba.Select((x, i) => x ?? (i == 3 ? 1.0 : 0.0)).ToArray();
                        }
                    }
                }
            }
            if (packages.Count > 0)
                Serilog.Log.Information("[Material Porter] time of day {Hour:0.#} h from {Sequences}: {Collection} collection and {Sky} sky values ({Ms:0} ms)", TimeOfDay,
                    string.Join(", ", packages.Select(p => p.Name.Split('/').Last())), values.Collections.Sum(c => c.Value.Scalars.Count + c.Value.Vectors.Count),
                    values.Slots.Sum(c => c.Value.Scalars.Count + c.Value.Vectors.Count), sw.Elapsed.TotalMilliseconds);
        }
        catch (Exception e) { Serilog.Log.Warning("[Material Porter] time of day: the day sequence didn't read ({Error})", e.Message); }
        return day = values;
    }

    // A movie scene float channel at tick t (null if it has no keys and no default).
    static double? Channel(JToken ch, double t)
    {
        if (ch is not JObject) return null;
        var times = (ch["Times"] as JArray ?? new JArray()).Select(x => (double?)x["Value"] ?? 0).ToArray();
        var keys = ch["Values"] as JArray ?? new JArray();
        if (times.Length == 0 || keys.Count == 0)
            return (bool?)ch["bHasDefaultValue"] == true ? (double?)ch["DefaultValue"] : null;
        double V(int i) => (double?)keys[i]["Value"] ?? 0;
        if (t <= times[0]) return V(0);
        var last = Math.Min(times.Length, keys.Count) - 1;
        if (t >= times[last]) return V(last);
        var k = 0;
        while (k + 1 < last && times[k + 1] <= t) k++;
        var dt = times[k + 1] - times[k];
        var a = dt > 0 ? (t - times[k]) / dt : 0;
        switch ((int?)keys[k]["InterpMode"] ?? 2)
        {
            case 1: return V(k);                                   // constant
            case 0: return V(k) + (V(k + 1) - V(k)) * a;           // linear
            default:
            {
                // cubic: a Bezier through the keys, tangents in value per tick
                var p0 = V(k); var p3 = V(k + 1);
                var p1 = p0 + ((double?)keys[k]["Tangent"]?["LeaveTangent"] ?? 0) * dt / 3;
                var p2 = p3 - ((double?)keys[k + 1]["Tangent"]?["ArriveTangent"] ?? 0) * dt / 3;
                var b = 1 - a;
                return b * b * b * p0 + 3 * b * b * a * p1 + 3 * b * a * a * p2 + a * a * a * p3;
            }
        }
    }

    /// <summary>The material assets with these names (an FP import keeps only names): name -> object paths.</summary>
    // One pass over the file table; a package counts when its main export is a material or material instance.
    public Task<JObject> FindMaterialsAsync(IEnumerable<string> names) => Locked(async () =>
    {
        var wanted = new HashSet<string>(names.Where(n => !string.IsNullOrWhiteSpace(n)), StringComparer.OrdinalIgnoreCase);
        var found = new Dictionary<string, List<string>>(StringComparer.OrdinalIgnoreCase);
        foreach (var key in game.Provider.Files.Keys)
        {
            if (!key.EndsWith(".uasset", StringComparison.OrdinalIgnoreCase) || key.EndsWith(".o.uasset", StringComparison.OrdinalIgnoreCase)) continue;
            var name = System.IO.Path.GetFileNameWithoutExtension(key);
            if (!wanted.Contains(name)) continue;
            if (!found.TryGetValue(name, out var l)) found[name] = l = new List<string>();
            if (!l.Contains(key)) l.Add(key);
        }
        var result = new JObject();
        foreach (var (name, keys) in found)
        {
            var paths = new JArray();
            foreach (var key in keys)
            {
                try
                {
                    var pkg = await game.Provider.LoadPackageAsync(key);
                    var main = pkg.GetExports().FirstOrDefault(e => e.Name.Equals(name, StringComparison.OrdinalIgnoreCase));
                    if (main is global::CUE4Parse.UE4.Assets.Exports.Material.UMaterialInterface)
                        paths.Add(pkg.Name + "." + main.Name);
                }
                catch { /* a package that won't load isn't offered */ }
            }
            if (paths.Count > 0) result[name] = paths;
        }
        return result;
    });

    /// <summary>A package's main export as JSON (the details view shows it raw).</summary>
    public Task<JObject> RawAsync(string path) => Locked(() => MainExportAsync(path));
}
