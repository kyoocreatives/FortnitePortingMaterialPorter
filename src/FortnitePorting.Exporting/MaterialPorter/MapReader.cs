#nullable disable
using System.Globalization;
using System.Collections.Concurrent;
using System.Numerics;
using global::CUE4Parse.UE4.Assets.Exports;
using global::CUE4Parse.UE4.Assets.Exports.Component.StaticMesh;
using global::CUE4Parse.UE4.Assets.Exports.Material;
using global::CUE4Parse.UE4.Objects.Core.Math;
using global::CUE4Parse.UE4.Objects.Core.Misc;
using global::CUE4Parse.UE4.Assets.Exports.Actor;
using global::CUE4Parse.UE4.Assets.Objects;
using global::CUE4Parse.UE4.Objects.Engine;
using global::CUE4Parse.UE4.Objects.UObject;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using FortnitePorting.CUE4Parse.Extensions;

namespace FortnitePorting.Exporting.MaterialPorter;

/// <summary>
/// Maps (FortnitePorting's map export, but every material exact): a level's actors, their components' meshes placed where the level
/// puts them. A placed Blueprint keeps only what it changes in the level; the rest (mesh, materials, component offsets) comes from
/// its class's templates up the template chain. World Partition maps are their persistent level plus their _Generated_ cells (and,
/// if asked, the cells external data layers add); level instances and streamed sublevels are read in place. A building's texture
/// data (wall/floor skin) goes onto its materials as FortnitePorting does it: layer i's textures as Diffuse/Normals/SpecularMasks
/// (suffixed past the first), its override material on slot 0.
/// </summary>

public sealed class MapReader
{
    readonly MapGame game;
    readonly MapOptions options;
    readonly MapScan scan;
    readonly ConcurrentDictionary<string, Lazy<UObject>> templates = new(StringComparer.OrdinalIgnoreCase);
    readonly ConcurrentDictionary<string, byte> streamed = new(StringComparer.OrdinalIgnoreCase);
    readonly UncookedArchetypes uncooked = new();
    public readonly ConcurrentBag<MapMesh> Placed = new();
    public readonly ConcurrentBag<MapLight> Lights = new();
    public readonly ConcurrentBag<MapDecal> Decals = new();
    public readonly ConcurrentBag<MapEffect> Effects = new();
    public readonly ConcurrentBag<MapPost> Posts = new();
    public readonly ConcurrentBag<MapWater> Waters = new();
    public readonly ConcurrentBag<MapLandscape> Landscapes = new();
    public int Count => Placed.Count;
    static readonly JsonSerializerSettings Ser = new() { ReferenceLoopHandling = ReferenceLoopHandling.Ignore };

    public MapReader(MapGame game, MapOptions options, MapScan scan)
    {
        this.game = game;
        this.options = options;
        this.scan = scan;
    }

    // ------------------------------------------------------------ properties through the template chain

    /// <summary>A placed object's archetype: its class's template (cached; natives have none we can read).</summary>
    UObject Template(UObject o)
    {
        var t = o.Template;
        if (t == null) return uncooked.Of(o);
        string path;
        try { path = t.GetPathName(); }
        catch { return null; }
        if (string.IsNullOrEmpty(path) || path.StartsWith("/Script/", StringComparison.Ordinal)) return null;
        return templates.GetOrAdd(path, _ => new Lazy<UObject>(() =>
        {
            try { return t.Load(); }
            catch { return null; }
        })).Value;
    }

    IEnumerable<UObject> Chain(UObject o)
    {
        for (var i = 0; o != null && i < 12; i++, o = Template(o)) yield return o;
    }

    T Prop<T>(UObject o, string name, T fallback = default)
    {
        foreach (var x in Chain(o))
            if (x.TryGetValue(out T v, name)) return v;
        return fallback;
    }

    static FPackageIndex Ref(UObject o, string name) => o.TryGetValue(out FPackageIndex i, name) && !i.IsNull ? i : null;

    FPackageIndex RefChain(UObject o, string name)
    {
        foreach (var x in Chain(o))
            if (Ref(x, name) is { } i) return i;
        return null;
    }

    static string PathOf(FPackageIndex i)
    {
        try { return i?.ResolvedObject?.GetPathName(); }
        catch { return null; }
    }

    // A UEFN water body keeps its surface mesh inside the actor: its path names the level's package, not the external
    // actor package it's saved in, so it's addressed by that package and its own name.
    static string InlinePathOf(FPackageIndex i)
    {
        var path = PathOf(i);
        try
        {
            if (path == null || !path.Contains(':') || i.ResolvedObject?.Package?.Name is not { } owner) return path;
            return Package(path) == owner ? path : owner + "." + i.ResolvedObject.Name.Text;
        }
        catch { return path; }
    }

    static string Package(string objectPath)
    {
        var dot = objectPath.LastIndexOf('.');
        return dot > objectPath.LastIndexOf('/') ? objectPath[..dot] : objectPath;
    }

    // ------------------------------------------------------------ levels

    /// <summary>The data layer the levels read next come from (each placement says so), or null.</summary>
    public string Layer { get; set; }

    /// <summary>A level's actors placed under `parent`; `hidden`: all of them hidden (a hidden level instance's).</summary>
    public async Task LevelAsync(string path, Matrix4x4 parent, int depth, CancellationToken ct, bool hidden = false)
    {
        ct.ThrowIfCancellationRequested();
        var pkg = await game.Provider.LoadPackageAsync(path);
        var exports = pkg.GetExports().ToList();
        var level = exports.OfType<ULevel>().FirstOrDefault();
        var world = exports.OfType<UWorld>().FirstOrDefault();
        // no level: an editor map's external actor (World Partition keeps each in its own package, outside its level),
        // whose editor-only components a cook would have left out
        var levelName = level?.Name ?? "PersistentLevel";

        // components by actor (names are unique within a level)
        var byActor = new Dictionary<string, List<UObject>>(StringComparer.Ordinal);
        var levelOwned = new Dictionary<string, UObject>(StringComparer.Ordinal);
        foreach (var e in exports)
        {
            var outer = e.Outer?.Name.Text;
            if (outer == null) continue;
            if (outer == levelName) levelOwned[e.Name] = e;
            else if (e.ExportType.Contains("Component", StringComparison.Ordinal))
            {
                if (level == null && EditorOnly.Component(e, (o, name) => Prop(o, name, false)))
                {
                    scan.Skip("editor-only components");
                    continue;
                }
                if (!byActor.TryGetValue(outer, out var l)) byActor[outer] = l = new List<UObject>();
                l.Add(e);
            }
        }
        var ctx = new LevelContext(this, byActor, parent) { Level = path, Hidden = hidden };
        var actorNames = level?.Actors?.Where(idx => idx != null && !idx.IsNull).Select(idx => idx.Name) ?? levelOwned.Keys.ToList();
        foreach (var name in actorNames)
        {
            ct.ThrowIfCancellationRequested();
            if (!levelOwned.TryGetValue(name, out var actor)) continue;
            Interlocked.Increment(ref scan.Actors);
            try { await ActorAsync(actor, ctx, depth, ct); }
            catch (OperationCanceledException) { throw; }
            catch (Exception e)
            {
                var why = (e.Message ?? "").Split('\n')[0];
                scan.Skip($"unreadable actors ({e.GetType().Name}: {(why.Length > 90 ? why[..90] : why)})");
            }
        }

        // a classic map's streamed sublevels, each where its streaming object puts it
        foreach (var sl in world?.StreamingLevels ?? Array.Empty<FPackageIndex>())
        {
            if (depth > 3 || sl == null || sl.IsNull) continue;
            UObject streaming;
            try { streaming = sl.Load(); }
            catch { continue; }
            if (streaming == null || streaming.ExportType.StartsWith("WorldPartition", StringComparison.Ordinal)) continue;
            if (!streaming.TryGetValue(out FSoftObjectPath wa, "WorldAsset") || wa.AssetPathName.IsNone) continue;
            var sub = Package(wa.AssetPathName.Text);
            if (!streamed.TryAdd(sub, 0)) continue;
            var t = streaming.TryGetValue(out FTransform lt, "LevelTransform") ? Of(lt) : Matrix4x4.Identity;
            try { await LevelAsync(sub, t * parent, depth + 1, ct); }
            catch (OperationCanceledException) { throw; }
            catch { scan.Skip("unreadable sublevels"); }
        }
    }

    sealed class LevelContext
    {
        readonly MapReader reader;
        readonly Dictionary<string, List<UObject>> byActor;
        public readonly Matrix4x4 Parent;
        public string Level { get; init; }
        public bool Hidden { get; init; }
        /// <summary>How many attachments across actor packages led here.</summary>
        public int Depth { get; init; }
        readonly Dictionary<UObject, Matrix4x4> worlds = new(ReferenceEqualityComparer.Instance);

        public LevelContext(MapReader reader, Dictionary<string, List<UObject>> byActor, Matrix4x4 parent)
        {
            this.reader = reader;
            this.byActor = byActor;
            Parent = parent;
        }

        public List<UObject> Components(string actor) => byActor.TryGetValue(actor, out var l) ? l : new List<UObject>();

        /// <summary>A component's world matrix: its offsets, then its attach parent's, up to the level's.</summary>
        public Matrix4x4 World(UObject c, UObject root, int guard = 0)
        {
            if (worlds.TryGetValue(c, out var w)) return w;
            var local = reader.Local(c);
            UObject parent = null;
            Matrix4x4? external = null;
            // the level's own attachment only: a template's points into its Blueprint
            if (Ref(c, "AttachParent") is { } ap)
            {
                // a parent in another actor's package (World Partition saves each actor apart)
                external = reader.ExternalWorld(c, ap, Depth);
                var owner = external == null ? ap.ResolvedObject?.Outer?.Name.Text : null;
                if (owner != null) parent = Components(owner).FirstOrDefault(x => x.Name == ap.Name);
            }
            if (parent == null && root != null && !ReferenceEquals(c, root)) parent = root;
            w = external is { } e ? local * e
                : parent != null && guard < 32 ? local * World(parent, null, guard + 1) : local * Parent;
            worlds[c] = w;
            return w;
        }
    }

    /// <summary>A UEFN project map's actor packages by actor name, for attachments across them (null elsewhere).</summary>
    public IReadOnlyDictionary<string, string> ActorPackages { get; init; }
    readonly ConcurrentDictionary<string, Matrix4x4?> externalWorlds = new(StringComparer.Ordinal);

    /// <summary>
    /// The world matrix of c's attach parent when it's another actor's component in that actor's own package (an import
    /// "PersistentLevel.Actor.Component"), read there; null when it's not one or can't be read.
    /// </summary>
    Matrix4x4? ExternalWorld(UObject c, FPackageIndex ap, int depth)
    {
        if (ActorPackages == null || depth > 8 || !ap.IsImport || c.Owner is not global::CUE4Parse.UE4.Assets.Package pkg) return null;
        var import = pkg.ImportMap[-ap.Index - 1];
        if (import.OuterIndex is not { IsImport: true } outer) return null;
        var actor = pkg.ImportMap[-outer.Index - 1].ObjectName.Text;
        var component = import.ObjectName.Text;
        if (!ActorPackages.TryGetValue(actor, out var key)) return null;
        return externalWorlds.GetOrAdd(actor + "." + component, _ =>
        {
            try
            {
                var exports = game.Provider.LoadPackage(key).GetExports().ToList();
                var comps = exports.Where(e => e.Outer?.Name.Text == actor && e.ExportType.Contains("Component", StringComparison.Ordinal)).ToList();
                if (comps.FirstOrDefault(x => x.Name == component) is not { } target) return null;
                var owner = exports.FirstOrDefault(e => e.Name == actor);
                var rootName = owner == null ? null : RefChain(owner, "RootComponent")?.Name;
                var ctx = new LevelContext(this, new Dictionary<string, List<UObject>> { [actor] = comps }, Matrix4x4.Identity) { Depth = depth + 1 };
                return ctx.World(target, comps.FirstOrDefault(x => x.Name == rootName));
            }
            catch { return null; }
        });
    }

    /// <summary>Devices: nothing of theirs is placed (they play when someone interacts).</summary>
    static readonly string[] SkipActorPrefixes = { "Device_", "VerseDevice_" };
    /// <summary>Blueprint devices: meshes and lights stay out too, but their particle systems play on their own (a mushroom bouncer's light beams).</summary>
    static readonly string[] EffectsOnlyPrefixes = { "BP_Device_" };
    /// <summary>An instanced mesh with this many instances exports as one group; fewer stay separate objects (a few props are edited one by one).</summary>
    const int MinGroup = 4;

    async Task ActorAsync(UObject actor, LevelContext ctx, int depth, CancellationToken ct)
    {
        var type = actor.ExportType;
        if (type == "LODActor" || type.Contains("HLOD", StringComparison.Ordinal)) { scan.Skip("HLOD actors"); return; }
        if (actor is global::CUE4Parse.UE4.Assets.Exports.Actor.ALandscapeProxy lp && lp.LandscapeComponents is { Length: > 0 })
        {
            // World Partition keeps its landscape in streaming proxies; a classic map in the landscape actor
            // (its spline meshes, i.e. roads, are still placed by the component loop below)
            if (!options.Landscape) scan.Skip("landscape");
            else
            {
                var lcomps = ctx.Components(actor.Name);
                var lrootName = RefChain(actor, "RootComponent")?.Name;
                var lroot = lrootName == null ? null : lcomps.FirstOrDefault(c => c.Name == lrootName);
                var m = lroot != null ? ctx.World(lroot, null) : ctx.Parent;
                Matrix4x4.Decompose(m, out var sc, out var rot, out var tr);
                Landscapes.Add(new MapLandscape
                {
                    Proxy = lp, Name = actor.Name, Level = ctx.Level, Scale = sc,
                    World = Matrix4x4.CreateFromQuaternion(rot) * Matrix4x4.CreateTranslation(tr),
                });
            }
        }
        // A landscape spline actor holds the roads' shape. Fortnite's World Partition cooks the road meshes into
        // LandscapeSplineMeshesActors (spline and control-point meshes), placed like any other. A UEFN island keeps them on the spline
        // actor itself (spline mesh and control-point mesh components attached to its LandscapeSplinesComponent), read below like
        // any actor's. Shape-only: nothing to place.
        else if (type == "LandscapeSplineActor" && !ctx.Components(actor.Name).Any(c => c.ExportType.Contains("MeshComponent", StringComparison.Ordinal)))
        {
            scan.Skip("landscape spline shapes (their meshes come separately)");
            return;
        }
        if (SkipActorPrefixes.Any(p => type.StartsWith(p, StringComparison.Ordinal) || actor.Name.StartsWith(p, StringComparison.Ordinal))) { scan.Skip("devices"); return; }
        var hidden = ctx.Hidden || Prop(actor, "bHidden", false);
        // a water body whose body component is switched off draws no water in the game (frozen lakes): hidden as a whole
        if (!hidden && ctx.Components(actor.Name).Any(c => WaterKind(c.ExportType) != null && !Prop(c, "bVisible", true))) hidden = true;
        if (hidden && !options.Hidden) { scan.Skip("hidden actors"); return; }
        // a zipline's cable is laid between its poles at run time (its saved root sits at the origin)
        if (type.Contains("ZipLine_Spline", StringComparison.OrdinalIgnoreCase)) { scan.Skip("ziplines (laid when the game runs)"); return; }

        var comps = ctx.Components(actor.Name);
        var rootName = RefChain(actor, "RootComponent")?.Name;
        var root = rootName == null ? null : comps.FirstOrDefault(c => c.Name == rootName);

        if (EffectsOnlyPrefixes.Any(p => type.StartsWith(p, StringComparison.Ordinal) || actor.Name.StartsWith(p, StringComparison.Ordinal)))
        {
            scan.Skip("devices");
            if (hidden) return;
            foreach (var c in comps)
                if (c.ExportType.EndsWith("NiagaraComponent", StringComparison.Ordinal)) Effect(c, actor, ctx, root, false);
            return;
        }

        // level instances and a foundation's extra worlds: those levels are placed here
        if (depth < 4)
        {
            var worlds = new List<string>();
            if (Prop<FSoftObjectPath?>(actor, "WorldAsset") is { } wa && !wa.AssetPathName.IsNone) worlds.Add(wa.AssetPathName.Text);
            if (Prop<FSoftObjectPath[]>(actor, "AdditionalWorlds") is { } aw)
                worlds.AddRange(aw.Where(x => !x.AssetPathName.IsNone).Select(x => x.AssetPathName.Text));
            var at = root != null ? ctx.World(root, null) : ctx.Parent;
            foreach (var w in worlds.Distinct())
            {
                try { await LevelAsync(Package(w), at, depth + 1, ct, hidden); }
                catch (OperationCanceledException) { throw; }
                catch { scan.Skip("unreadable level instances"); }
            }
        }

        // a water body: its surface mesh (WaterInfoMeshComponent: the ocean's, a lake's outline, a river's ribbon at its real height) or
        // a custom body's own mesh (pools, waterfalls), with the body's WaterMaterial; its other components (hidden lake plane, river
        // spline meshes, the dilated copy) are runtime helpers
        var waterBody = comps.FirstOrDefault(x => x.ExportType.Contains("WaterBody", StringComparison.Ordinal)
                                                  && !x.ExportType.Contains("Mesh", StringComparison.Ordinal));
        if (waterBody != null && !options.Water) { scan.Skip("water bodies"); return; }
        // the body component carries the material; a Helios body lists its FortWaterBodyComponentCommon first, which has none
        var waterMaterial = waterBody == null ? null : comps
            .Where(x => x.ExportType.Contains("WaterBody", StringComparison.Ordinal) && !x.ExportType.Contains("Mesh", StringComparison.Ordinal))
            .Select(x => PathOf(RefChain(x, "WaterMaterial"))).FirstOrDefault(x => x != null);
        if (waterBody != null) WaterBody(actor, comps, ctx, root, hidden, waterMaterial);

        // a building's skin: texture data by layer, on its main mesh
        var mainName = RefChain(actor, "StaticMeshComponent")?.Name ?? rootName;
        var (skin, skinMaterial, skinTints) = TextureData(actor);
        // an actor with a shadow proxy casts its shadow through the proxy only (the tree itself casts none)
        var hasShadowProxy = comps.Any(x => x.ExportType.StartsWith("ShadowProxy", StringComparison.Ordinal));

        if (type == "PostProcessVolume")
        {
            Volume(actor, ctx, root, hidden);
            return;
        }

        foreach (var c in comps)
        {
            var ctype = c.ExportType;
            if (ctype.Contains("HLOD", StringComparison.Ordinal)) { scan.Skip("HLOD meshes"); continue; }
            if (ctype == "PostProcessComponent")
            {
                PostComponent(c, actor, ctx, root, comps, hidden);
                continue;
            }
            var waterSurface = waterBody != null && (c.Name is "WaterInfoMeshComponent" or "CustomMeshComponent");
            if (waterBody != null && !waterSurface) continue;
            if (LightKind(c) is { } lightKind)
            {
                Light(c, lightKind, actor, ctx, root, hidden);
                continue;
            }
            if (ctype.EndsWith("DecalComponent", StringComparison.Ordinal))
            {
                Decal(c, actor, ctx, root, hidden);
                continue;
            }
            if (ctype.EndsWith("NiagaraComponent", StringComparison.Ordinal))
            {
                Effect(c, actor, ctx, root, hidden);
                continue;
            }
            // a shadow proxy: hidden and out of the main pass, but it casts its actor's shadow (a palm tree casts none itself)
            var shadowProxy = ctype.StartsWith("ShadowProxy", StringComparison.Ordinal);
            if (!waterSurface && (ctype.Contains("Landscape", StringComparison.Ordinal)
                || ctype.Contains("Water", StringComparison.Ordinal))) continue;
            var meshRef = RefChain(c, "StaticMesh") ?? RefChain(c, "SkeletalMesh") ?? RefChain(c, "SkeletalMeshAsset");
            if (meshRef == null) continue;
            Dictionary<string, object> spline = null;
            if (ctype.Contains("SplineMesh", StringComparison.Ordinal) && (spline = Spline(c)) == null)
            {
                scan.Skip("spline meshes shaped at runtime (ziplines...)");
                continue;
            }
            // a water body's surface mesh is hidden: the game draws the water from it at run time
            var hiddenMesh = hidden || !waterSurface && !shadowProxy && HiddenComponent(c);
            if (hiddenMesh && !options.Hidden) continue;
            // drawn only into the terrain's runtime virtual texture (a dirt track on the landscape), never on its own
            if (!shadowProxy && !Prop(c, "bRenderInMainPass", true)
                || (Prop(c, "VirtualTextureRenderPassType", new FName()).Text?.EndsWith("Never", StringComparison.Ordinal) == true
                    && Prop(c, "RuntimeVirtualTextures", Array.Empty<FPackageIndex>()).Length > 0))
            {
                scan.Skip("meshes drawn only into the terrain's virtual texture");
                continue;
            }
            var mesh = waterSurface ? InlinePathOf(meshRef) : PathOf(meshRef);
            if (mesh == null) continue;

            var overrides = new Dictionary<int, string>();
            var ps = new Dictionary<int, ParamSet>();
            foreach (var (slot, idx) in OverrideSlots(c))
            {
                var (mp, mparams) = Material(idx);
                if (mp == null) continue;
                overrides[slot] = mp;
                if (mparams != null) ps[slot] = mparams;
            }
            var main = c.Name == mainName;
            if (main && skinMaterial != null) overrides[0] = skinMaterial;
            (float, float, float, float)? area = null;
            if (waterSurface)
            {
                if (waterMaterial != null) overrides[0] = waterMaterial;
                area = Covers(meshRef, ctx.World(c, root));
            }
            float[] cpd = null;
            foreach (var x in Chain(c))
                if (x.TryGetValue(out FStructFallback data, "CustomPrimitiveData") && data.TryGetValue(out float[] d, "Data") && d.Length > 0)
                {
                    cpd = d;
                    break;
                }
            // the game writes the texture data's tints into the main mesh's custom primitive data
            if (main && skinTints != null)
            {
                var all = new float[Math.Max(cpd?.Length ?? 0, skinTints.Keys.Max() + 1)];
                cpd?.CopyTo(all, 0);
                foreach (var (i, v) in skinTints) all[i] = v;
                cpd = all;
            }
            var world = ctx.World(c, root);
            var castShadow = shadowProxy || !hasShadowProxy && Prop(c, "CastShadow", true) && (Prop(c, "bCastDynamicShadow", true) || Prop(c, "bCastStaticShadow", true));

            if (c is UInstancedStaticMeshComponent ism)
            {
                // the instances and their custom data come from the same component (the level's, else a template's)
                var owner = Chain(c).OfType<UInstancedStaticMeshComponent>().FirstOrDefault(t => t.PerInstanceSMData?.Length > 0);
                var data = owner?.PerInstanceSMData;
                if (data == null || data.Length == 0) continue;
                if (!options.Instances) { scan.Skip("instanced meshes", data.Length); continue; }
                var floats = Prop(c, "NumCustomDataFloats", 0);
                var custom = floats > 0 && owner.PerInstanceSMCustomData is { } cd && cd.Length >= data.Length * floats ? cd : null;
                // a building ISM stands in for building actors (TemplateActorClass): each instance's floats are its building's
                // custom primitive data (36 of them; texture data tints at 30/31/35)
                var perInstanceCpd = custom != null && ctype.Contains("BuildingInstancedStaticMesh", StringComparison.Ordinal);
                var group = data.Length >= MinGroup ? new MapInstances { Class = actor.ExportType, Component = ctype, PrimitiveData = perInstanceCpd } : null;
                for (var i = 0; i < data.Length; i++)
                {
                    var mine = custom?[(i * floats)..((i + 1) * floats)];
                    Placed.Add(new MapMesh
                    {
                        Mesh = mesh, World = Of(data[i].TransformData) * world, Overrides = overrides, Params = ps,
                        AllSlots = main ? skin : null, Actor = actor.Name, Level = ctx.Level,
                        PrimitiveData = perInstanceCpd ? mine : cpd, InstanceData = mine, CastShadow = castShadow, ShadowOnly = shadowProxy,
                        Hidden = hiddenMesh, Layer = Layer, Group = group,
                    });
                }
                continue;
            }
            Placed.Add(new MapMesh { Mesh = mesh, World = world, Overrides = overrides, Params = ps, AllSlots = main ? skin : null, Actor = actor.Name, Level = ctx.Level, Spline = spline,
                               PrimitiveData = cpd, Area = area, CastShadow = castShadow, ShadowOnly = shadowProxy, Hidden = hiddenMesh, Layer = Layer });
        }
    }

    /// <summary>
    /// A spline mesh component's bend: SplineParams member by member (the level's, its templates', else the engine's defaults: a
    /// straight 100 cm along X), its forward axis, up direction and boundary. Null when nothing stores it.
    /// </summary>
    Dictionary<string, object> Spline(UObject c)
    {
        var structs = Chain(c).Select(x => x.TryGetValue(out FStructFallback s, "SplineParams") ? s : null).Where(s => s != null).ToList();
        // none stored: the Blueprint shapes it at run time (a zipline's cable)
        if (structs.Count == 0) return null;
        T Member<T>(string name, T fallback)
        {
            foreach (var s in structs)
                if (s.TryGetValue(out T v, name)) return v;
            return fallback;
        }
        static double[] V3(FVector v) => new double[] { v.X, v.Y, v.Z };
        static double[] V2(FVector2D v) => new double[] { v.X, v.Y };
        var axis = 0;
        foreach (var x in Chain(c))
        {
            if (x.TryGetValue(out FName e, "ForwardAxis")) { axis = e.Text.EndsWith("Y") ? 1 : e.Text.EndsWith("Z") ? 2 : 0; break; }
        }
        return new Dictionary<string, object>
        {
            ["axis"] = axis,
            ["up"] = V3(Prop(c, "SplineUpDir", new FVector(0, 0, 1))),
            ["min"] = Prop(c, "SplineBoundaryMin", 0f),
            ["max"] = Prop(c, "SplineBoundaryMax", 0f),
            ["smooth"] = Prop(c, "bSmoothInterpRollScale", false),
            ["p0"] = V3(Member("StartPos", new FVector(0, 0, 0))),
            ["t0"] = V3(Member("StartTangent", new FVector(100, 0, 0))),
            ["p1"] = V3(Member("EndPos", new FVector(100, 0, 0))),
            ["t1"] = V3(Member("EndTangent", new FVector(100, 0, 0))),
            ["s0"] = V2(Member("StartScale", new FVector2D(1, 1))),
            ["s1"] = V2(Member("EndScale", new FVector2D(1, 1))),
            ["r0"] = Member("StartRoll", 0f),
            ["r1"] = Member("EndRoll", 0f),
            ["o0"] = V2(Member("StartOffset", new FVector2D(0, 0))),
            ["o1"] = V2(Member("EndOffset", new FVector2D(0, 0))),
        };
    }

    // ------------------------------------------------------------ lights

    /// <summary>"Spot", "Rect" or "Point" for a light component (its class or a class it derives from), else null.</summary>
    static string LightKind(UObject c)
    {
        var k = c.Class;
        for (var i = 0; k != null && i < 10; i++, k = k.Super)
        {
            var n = k.Name.Text;
            if (n == null) continue;
            if (n.EndsWith("SpotLightComponent", StringComparison.Ordinal)) return "Spot";
            if (n.EndsWith("RectLightComponent", StringComparison.Ordinal)) return "Rect";
            if (n.EndsWith("PointLightComponent", StringComparison.Ordinal)) return "Point";
        }
        return null;
    }

    /// <summary>
    /// A point, spot or rect light: its world matrix and the values the engine reads (the level's own over its templates', else the
    /// engine's defaults: white, 6500 K, 1000 cm reach, 44 degree spot, 64 cm rect, 8 candelas). Fortnite's lights state no units
    /// unless they leave the project's default (a street lamp: 20, a floodlight: 8); those figures are candelas, and Unitless would
    /// make them 1/625 as bright. Hidden lights (bVisible, bHiddenInGame, bAffectsWorld) place nothing; lights of no brightness
    /// (a car's headlights, which its Blueprint turns on when driving) are placed at 0.
    /// </summary>
    void Light(UObject c, string kind, UObject actor, LevelContext ctx, UObject root, bool hidden)
    {
        hidden |= HiddenComponent(c);
        if (hidden && !options.Hidden || !Prop(c, "bAffectsWorld", true))
        {
            scan.Skip("hidden lights");
            return;
        }
        var intensity = Prop(c, "Intensity", Prop(c, "Brightness", 8f));
        // a light of no brightness stays (a car's headlights are lights at 0)
        if (intensity < 0 || !float.IsFinite(intensity))
        {
            scan.Skip("lights of negative brightness");
            return;
        }
        var unitsName = Prop(c, "IntensityUnits", new FName()).Text ?? "";
        var units = unitsName.Contains("Lumens", StringComparison.Ordinal) ? "Lumens"
                  : unitsName.Contains("Unitless", StringComparison.Ordinal) ? "Unitless"
                  : unitsName.EndsWith("EV", StringComparison.Ordinal) ? "EV"
                  : unitsName.Contains("Nits", StringComparison.Ordinal) ? "Nits"
                  : "Candelas";
        Lights.Add(new MapLight
        {
            Kind = kind, Name = c.Name, Actor = actor.Name, Level = ctx.Level, World = ctx.World(c, root),
            Intensity = intensity,
            Units = units,
            InverseSquared = kind == "Rect" || Prop(c, "bUseInverseSquaredFalloff", Prop(c, "InverseSquaredFalloff", true)),
            FalloffExponent = Prop(c, "LightFalloffExponent", 8f),
            Color = Prop(c, "LightColor", new FColor(255, 255, 255, 255)),
            UseTemperature = Prop(c, "bUseTemperature", false),
            Temperature = Prop(c, "Temperature", 6500f),
            AttenuationRadius = Prop(c, "AttenuationRadius", 1000f),
            SourceRadius = kind == "Rect" ? 0f : Prop(c, "SourceRadius", 0f),
            CastShadows = Prop(c, "CastShadows", true) && (Prop(c, "CastDynamicShadows", true) || Prop(c, "CastStaticShadows", true)),
            InnerConeAngle = kind == "Spot" ? Prop(c, "InnerConeAngle", 0f) : 0f,
            OuterConeAngle = kind == "Spot" ? Prop(c, "OuterConeAngle", 44f) : 0f,
            SourceWidth = kind == "Rect" ? Prop(c, "SourceWidth", 64f) : 0f,
            SourceHeight = kind == "Rect" ? Prop(c, "SourceHeight", 64f) : 0f,
            BarnDoorAngle = kind == "Rect" ? Prop(c, "BarnDoorAngle", 88f) : 0f,
            Hidden = hidden, Layer = Layer,
        });
    }

    // ------------------------------------------------------------ decals and particle systems

    /// <summary>
    /// A decal: its world matrix (it projects along its X axis) and what the engine reads of it (DecalSize, the half extents before the
    /// component's scale: UE's 128, 256, 256 unless stored; SortOrder; FadeScreenSize), with DecalMaterial (a dynamic instance's
    /// values over its parent). Hidden decals and decals without a material place nothing.
    /// </summary>
    void Decal(UObject c, UObject actor, LevelContext ctx, UObject root, bool hidden)
    {
        hidden |= HiddenComponent(c);
        if (hidden && !options.Hidden)
        {
            scan.Skip("hidden decals");
            return;
        }
        var (material, values) = RefChain(c, "DecalMaterial") is { } idx ? Material(idx) : (null, null);
        if (material == null)
        {
            scan.Skip("decals without a material");
            return;
        }
        var size = Prop(c, "DecalSize", new FVector(128f, 256f, 256f));
        Decals.Add(new MapDecal
        {
            Name = c.Name, Actor = actor.Name, Level = ctx.Level, World = ctx.World(c, root),
            DecalSize = new Vector3((float)size.X, (float)size.Y, (float)size.Z),
            SortOrder = Prop(c, "SortOrder", 0),
            FadeScreenSize = Prop(c, "FadeScreenSize", 0.01f),
            Material = material, Params = values, Hidden = hidden, Layer = Layer,
        });
    }

    /// <summary>
    /// A PostProcessVolume: its brush's bounds (the convex hulls' box, in the brush component's frame), unbound or not, priority,
    /// blend radius and weight (APostProcessVolume's defaults: 0, 100 cm, 1), its settings and blendables. A volume of nothing
    /// (no settings, no blendables) or switched off places nothing.
    /// </summary>
    void Volume(UObject actor, LevelContext ctx, UObject root, bool hidden)
    {
        var unbound = Prop(actor, "bUnbound", false);
        var box = unbound || root == null ? null : BrushBox(root);
        if (!unbound && box == null)
        {
            scan.Skip("post process volumes without a brush");
            return;
        }
        AddPost(actor, actor, ctx.Level, root != null ? ctx.World(root, null) : ctx.Parent, box ?? default, unbound,
            Prop(actor, "Priority", 0f), Prop(actor, "BlendRadius", 100f), Prop(actor, "BlendWeight", 1f), hidden);
    }

    /// <summary>
    /// A Blueprint's PostProcessComponent (a waterfall's look behind its curtain, a rift's): unbound (UPostProcessComponent's
    /// default), or bound to its attach parent's bounds as UE 5.8 does it (GetPostProcessBounds): a box's BoxExtent, a sphere's or
    /// capsule's radius as a box. A bound one under no primitive is global, as in UE; one under another primitive is skipped.
    /// </summary>
    void PostComponent(UObject c, UObject actor, LevelContext ctx, UObject root, List<UObject> comps, bool hidden)
    {
        var unbound = Prop(c, "bUnbound", true);
        var frame = ctx.World(c, root);
        (Vector3, Vector3)? box = null;
        if (!unbound)
        {
            var parentName = RefChain(c, "AttachParent")?.Name;
            var parent = parentName == null ? null : comps.FirstOrDefault(x => x.Name == parentName);
            box = parent == null ? null : ShapeBox(parent);
            if (box != null) frame = ctx.World(parent, root);
            else if (parent == null || !parent.ExportType.EndsWith("Component", StringComparison.Ordinal) || parent.ExportType == "SceneComponent") unbound = true;
            else
            {
                scan.Skip("post process components bound to a shape we don't read");
                return;
            }
        }
        AddPost(c, actor, ctx.Level, frame, box ?? default, unbound,
            Prop(c, "Priority", 0f), Prop(c, "BlendRadius", 100f), Prop(c, "BlendWeight", 1f), hidden || HiddenComponent(c));
    }

    void AddPost(UObject o, UObject actor, string level, Matrix4x4 frame, (Vector3 Center, Vector3 Extent) box, bool unbound,
        float priority, float blendRadius, float blendWeight, bool hidden)
    {
        if (hidden && !options.Hidden)
        {
            scan.Skip("hidden post process volumes");
            return;
        }
        if (!Prop(o, "bEnabled", true))
        {
            scan.Skip("post process volumes switched off");
            return;
        }
        var settings = Prop<FStructFallback>(o, "Settings");
        var (json, materials) = settings != null ? PostSettings.Read(settings) : (new JObject(), new List<Dictionary<string, object>>());
        if (!json.HasValues && materials.Count == 0)
        {
            scan.Skip("post process volumes of nothing");
            return;
        }
        Posts.Add(new MapPost
        {
            Name = o == actor ? actor.Name : o.Name, Actor = actor.Name, Level = level, World = frame,
            Center = box.Center, Extent = box.Extent, Unbound = unbound,
            Priority = priority, BlendRadius = blendRadius, BlendWeight = blendWeight, Enabled = true,
            Settings = json, Materials = materials, Hidden = hidden, Layer = Layer,
        });
    }

    /// <summary>
    /// A lake, ocean or river: its spline in world space (an ocean's is its coast), a river's width and depth per point, its waves'
    /// height and its underwater post process. Custom bodies (pools, waterfalls) are their mesh only.
    /// </summary>
    void WaterBody(UObject actor, List<UObject> comps, LevelContext ctx, UObject root, bool hidden, string waterMaterial)
    {
        var body = comps.FirstOrDefault(x => WaterKind(x.ExportType) != null);
        if (body == null) return;
        var splineComp = comps.FirstOrDefault(x => x.ExportType == "WaterSplineComponent");
        var curve = splineComp == null ? null : DelMarTracks.TrackCurve.Read(splineComp);
        if (curve == null)
        {
            scan.Skip("water bodies without a spline");
            return;
        }
        var world = ctx.World(splineComp, root);
        var kind = WaterKind(body.ExportType);
        List<float> widths = [], depths = [];
        if (kind == "River" && LoadRef(actor, "WaterSplineMetadata") is { } meta)
        {
            for (var i = 0; i < curve.Points.Count; i++)
            {
                widths.Add(CurveAt(meta, "RiverWidth", i, 400f));
                depths.Add(CurveAt(meta, "Depth", i, 100f));
            }
        }
        var waveHeight = 0f;
        if (LoadRef(actor, "WaterWaves") is { } waves)
        {
            var list = Prop(waves, "GerstnerWaves", Array.Empty<FStructFallback>());
            waveHeight = list.Length > 0 ? list.Sum(w => w.GetOrDefault("Amplitude", 0f)) : Prop(waves, "MaxWaveHeight", 0f);
        }
        var settings = Prop<FStructFallback>(body, "UnderwaterPostProcessSettings");
        var inner = settings?.GetOrDefault<FStructFallback>("PostProcessSettings");
        Waters.Add(new MapWater
        {
            Name = actor.Name, Actor = actor.Name, Level = ctx.Level, Kind = kind,
            Points = curve.Points.Select(p => Vector3.Transform(p, world)).ToList(),
            Arrive = curve.Arrive.Select(t => Vector3.TransformNormal(t, world)).ToList(),
            Leave = curve.Leave.Select(t => Vector3.TransformNormal(t, world)).ToList(),
            Widths = widths, Depths = depths, WaveHeight = waveHeight, WaterMaterial = waterMaterial,
            Underwater = settings?.GetOrDefault("bEnabled", true) ?? true,
            UnderwaterMaterial = PostSettings.Material(RefChain(body, "UnderwaterPostProcessMaterial")),
            UnderwaterSettings = inner != null ? PostSettings.Read(inner).Settings : null,
            Shading = WaterShading(waterMaterial),
            Hidden = hidden, Layer = Layer,
        });
    }

    /// <summary>
    /// The water masters' values a body's colour comes from: Absorption (distance rgb x a), Scattering (rgb x a / 100), the phase
    /// Anisotropy, the surface's albedo (Water Albedo; BaseColor in M_Water_Ocean_02_NewModel), Specular and Roughness.
    /// </summary>
    static readonly HashSet<string> WaterShadingNames = ["Absorption", "Scattering", "Anisotropy", "Water Albedo", "BaseColor", "Specular", "Roughness"];
    readonly ConcurrentDictionary<string, Lazy<Dictionary<string, object>>> waterShading = new(StringComparer.OrdinalIgnoreCase);

    /// <summary>A water material's shading values: the instance chain's overrides (child first), then the master's cooked defaults.</summary>
    Dictionary<string, object> WaterShading(string path) => path == null ? null
        : waterShading.GetOrAdd(path, p => new Lazy<Dictionary<string, object>>(() =>
        {
            try { return ReadWaterShading(p); }
            catch { return null; }
        })).Value;

    Dictionary<string, object> ReadWaterShading(string path)
    {
        var values = new Dictionary<string, object>();
        var cur = game.Provider.LoadPackageObject(path) as UUnrealMaterial;
        for (var guard = 0; cur != null && guard < 12; guard++)
        {
            if (cur is UMaterialInstance mi)
            {
                var mic = mi as UMaterialInstanceConstant;
                foreach (var sp in mic?.ScalarParameterValues ?? [])
                    if (WaterShadingNames.Contains(sp.Name)) values.TryAdd(sp.Name, sp.ParameterValue);
                foreach (var vp in mic?.VectorParameterValues ?? [])
                    if (WaterShadingNames.Contains(vp.Name) && vp.ParameterValue is { } c) values.TryAdd(vp.Name, new[] { c.R, c.G, c.B, c.A });
                cur = mi.Parent?.LoadOrDefault<UUnrealMaterial>();
                continue;
            }
            if (cur is UMaterial um && um.CachedExpressionData is { } ced && JToken.Parse(JsonConvert.SerializeObject(ced, Ser)) is JObject ce)
            {
                JArray Names(int type) => ce[type == 0 ? "RuntimeEntries" : $"RuntimeEntries[{type}]"]?["ParameterInfoSet"] as JArray ?? [];
                var sv = ce["ScalarValues"] as JArray ?? [];
                var vv = ce["VectorValues"] as JArray ?? [];
                var n = Names(0);
                for (var i = 0; i < n.Count && i < sv.Count; i++)
                    if ((string)n[i]["Name"] is { } name && WaterShadingNames.Contains(name)) values.TryAdd(name, (float)sv[i]);
                n = Names(1);
                for (var i = 0; i < n.Count && i < vv.Count; i++)
                    if ((string)n[i]["Name"] is { } name && WaterShadingNames.Contains(name) && vv[i] is JObject v)
                        values.TryAdd(name, new[] { (float?)v["R"] ?? 0, (float?)v["G"] ?? 0, (float?)v["B"] ?? 0, (float?)v["A"] ?? 1 });
            }
            break;
        }
        return values.Count > 0 ? values : null;
    }

    static string WaterKind(string type) =>
        !type.Contains("WaterBody", StringComparison.Ordinal) || type.Contains("Mesh", StringComparison.Ordinal) ? null
        : type.Contains("Lake", StringComparison.Ordinal) ? "Lake"
        : type.Contains("Ocean", StringComparison.Ordinal) ? "Ocean"
        : type.Contains("River", StringComparison.Ordinal) ? "River" : null;

    UObject LoadRef(UObject o, string name)
    {
        try { return RefChain(o, name)?.Load(); }
        catch { return null; }
    }

    /// <summary>A spline metadata curve (Points: InVal = spline point, OutVal) at point i, linear between keys.</summary>
    float CurveAt(UObject meta, string name, int i, float fallback)
    {
        var keys = Prop<FStructFallback>(meta, name)?.GetOrDefault("Points", Array.Empty<FStructFallback>())
            .Select(p => (In: p.GetOrDefault("InVal", 0f), Out: p.GetOrDefault("OutVal", fallback))).OrderBy(k => k.In).ToList();
        if (keys == null || keys.Count == 0) return fallback;
        if (i <= keys[0].In) return keys[0].Out;
        for (var k = 1; k < keys.Count; k++)
            if (i <= keys[k].In)
                return keys[k - 1].Out + (keys[k].Out - keys[k - 1].Out) * (i - keys[k - 1].In) / Math.Max(keys[k].In - keys[k - 1].In, 1e-6f);
        return keys[^1].Out;
    }

    /// <summary>A brush component's convex hulls' box (centre, half extents; cm in its frame), or null without any.</summary>
    (Vector3, Vector3)? BrushBox(UObject brush)
    {
        UObject body;
        try { body = RefChain(brush, "BrushBodySetup")?.Load(); }
        catch { return null; }
        if (body == null || !body.TryGetValue(out FStructFallback agg, "AggGeom")
            || !agg.TryGetValue(out FStructFallback[] convex, "ConvexElems") || convex.Length == 0) return null;
        var lo = new Vector3(float.MaxValue);
        var hi = new Vector3(float.MinValue);
        foreach (var e in convex)
            if (e.TryGetValue(out FBox b, "ElemBox"))
            {
                lo = Vector3.Min(lo, new Vector3((float)b.Min.X, (float)b.Min.Y, (float)b.Min.Z));
                hi = Vector3.Max(hi, new Vector3((float)b.Max.X, (float)b.Max.Y, (float)b.Max.Z));
            }
        return lo.X > hi.X ? null : ((lo + hi) / 2, (hi - lo) / 2);
    }

    /// <summary>A box, sphere or capsule component's shape as a box (centre, half extents; cm, before its scale), else null.</summary>
    (Vector3, Vector3)? ShapeBox(UObject shape)
    {
        switch (shape.ExportType)
        {
            case "BoxComponent":
                var e = Prop(shape, "BoxExtent", new FVector(32, 32, 32));
                return (Vector3.Zero, new Vector3((float)e.X, (float)e.Y, (float)e.Z));
            case "SphereComponent":
                var r = Prop(shape, "SphereRadius", 32f);
                return (Vector3.Zero, new Vector3(r));
            case "CapsuleComponent":
                var cr = Prop(shape, "CapsuleRadius", 22f);
                return (Vector3.Zero, new Vector3(cr, cr, Prop(shape, "CapsuleHalfHeight", 44f)));
            default:
                return null;
        }
    }

    /// <summary>A particle system (NiagaraComponent): its world matrix, system path and the user parameters its overrides set. Hidden components and ones without a system place nothing.</summary>
    void Effect(UObject c, UObject actor, LevelContext ctx, UObject root, bool hidden)
    {
        hidden |= HiddenComponent(c);
        if (hidden && !options.Hidden)
        {
            scan.Skip("hidden effects");
            return;
        }
        var system = PathOf(RefChain(c, "Asset"));
        if (system == null)
        {
            scan.Skip("effects without a system");
            return;
        }
        Effects.Add(new MapEffect
        {
            Name = c.Name, Actor = actor.Name, Level = ctx.Level, World = ctx.World(c, root),
            System = system, Parameters = UserParametersSafe(c), Hidden = hidden, Layer = Layer,
        });
    }

    /// <summary>A component the game doesn't draw (bVisible off, or bHiddenInGame).</summary>
    bool HiddenComponent(UObject c) => !Prop(c, "bVisible", true) || Prop(c, "bHiddenInGame", false);

    Dictionary<string, object> UserParametersSafe(UObject c)
    {
        try { return UserParameters(c); }
        catch (Exception e)
        {
            scan.Skip($"effects whose parameters couldn't be read ({e.GetType().Name}: {(e.Message ?? "").Split('\n')[0]})");
            return new Dictionary<string, object>();
        }
    }

    /// <summary>
    /// A Niagara component's user parameter overrides: its OverrideParameters store (the level's, else its template's) is a byte block
    /// (ParameterData) plus where each named parameter sits in it (SortedParameterOffsets: Offset, Name, TypeDef). Floats, ints, bools,
    /// vectors and colours are read; a store naming no parameters (or types read elsewhere) gives none.
    /// </summary>
    Dictionary<string, object> UserParameters(UObject c) => UserParameters(Chain(c));

    /// <summary>The same, over a component and its templates (first store that names parameters wins).</summary>
    public static Dictionary<string, object> UserParameters(IEnumerable<UObject> chain)
    {
        var found = new Dictionary<string, object>(StringComparer.Ordinal);
        foreach (var x in chain)
        {
            // read through the export's JSON, as a dynamic instance's values are (the struct's arrays come as plain tokens)
            if (JObject.Parse(JsonConvert.SerializeObject(x, Ser))["Properties"]?["OverrideParameters"] is not JObject store) continue;
            if (store["SortedParameterOffsets"] is not JArray offsets || offsets.Count == 0) continue;
            if (store["ParameterData"] is not JArray bytes || bytes.Count == 0) continue;
            var data = bytes.Select(b => (byte)b).ToArray();
            foreach (var entry in offsets)
            {
                var name = (string)entry["Name"];
                // named as the system names them: the store says "User.x", the plugin sets "User." + name
                if (name != null && name.StartsWith("User.", StringComparison.Ordinal)) name = name[5..];
                var offset = (int?)entry["Offset"] ?? -1;
                var typeName = (string)entry["TypeDef"]?["ClassStructOrEnum"]?["ObjectName"] ?? "";
                if (string.IsNullOrEmpty(name) || offset < 0) continue;
                // "Class'NiagaraFloat'" -> NiagaraFloat
                var q = typeName.IndexOf('\'');
                var type = q >= 0 && typeName.LastIndexOf('\'') > q ? typeName[(q + 1)..typeName.LastIndexOf('\'')] : typeName;
                var floats = type switch
                {
                    "NiagaraFloat" => 1,
                    "Vector2f" => 2,
                    "Vector3f" or "NiagaraPosition" => 3,
                    "Vector4f" or "LinearColor" or "Quat4f" => 4,
                    _ => 0,
                };
                if (floats > 0 && offset + floats * 4 <= data.Length)
                {
                    var v = new float[floats];
                    for (var i = 0; i < floats; i++) v[i] = BitConverter.ToSingle(data, offset + i * 4);
                    if (v.All(float.IsFinite)) found[name] = floats == 1 ? (object)v[0] : v;
                }
                else if (type is "NiagaraInt32" or "NiagaraBool" && offset + 4 <= data.Length)
                {
                    var n = BitConverter.ToInt32(data, offset);
                    found[name] = type == "NiagaraBool" ? n != 0 : n;
                }
            }
            break;
        }
        return found;
    }

    // ------------------------------------------------------------ materials

    /// <summary>A component's material overrides by slot: its own over its templates'.</summary>
    IEnumerable<(int Slot, FPackageIndex Material)> OverrideSlots(UObject c)
    {
        var r = new SortedDictionary<int, FPackageIndex>();
        foreach (var x in Chain(c))
            if (x.TryGetValue(out FPackageIndex[] arr, "OverrideMaterials"))
                for (var i = 0; i < arr.Length; i++)
                    if (arr[i] != null && !arr[i].IsNull) r.TryAdd(i, arr[i]);
        return r.Select(kv => (kv.Key, kv.Value));
    }

    /// <summary>A material reference: an asset's path, or (a dynamic instance the level made) its parent's path and the values it sets over it.</summary>
    (string Path, ParamSet Params) Material(FPackageIndex idx)
    {
        ParamSet ps = null;
        for (var guard = 0; idx != null && guard < 8; guard++)
        {
            if (!idx.IsExport) return (PathOf(idx), ps);
            UObject o;
            try { o = idx.Load(); }
            catch { return (null, null); }
            if (o == null) return (null, null);
            if (!o.ExportType.Contains("MaterialInstanceDynamic", StringComparison.Ordinal)) return (o.GetPathName(), ps);
            // the child's values win: collect them first, the parent's only where it's silent
            var mine = Values(o);
            if (ps == null)
            {
                ps = mine;
                ps.Label = o.Name;
            }
            else
            {
                foreach (var kv in mine.Scalars) ps.Scalars.TryAdd(kv.Key, kv.Value);
                foreach (var kv in mine.Vectors) ps.Vectors.TryAdd(kv.Key, kv.Value);
                foreach (var kv in mine.Textures) ps.Textures.TryAdd(kv.Key, kv.Value);
            }
            idx = Ref(o, "Parent");
        }
        return (null, null);
    }

    static ParamSet Values(UObject mid)
    {
        var p = JObject.Parse(JsonConvert.SerializeObject(mid, Ser))["Properties"] as JObject ?? new JObject();
        var ps = new ParamSet();
        static string Name(JToken e) => (string)e["ParameterInfo"]?["Name"] ?? (string)e["ParameterName"];
        foreach (var e in p["ScalarParameterValues"] ?? new JArray())
            if (Name(e) is { } n) ps.Scalars[n] = (double?)e["ParameterValue"] ?? 0;
        foreach (var e in p["VectorParameterValues"] ?? new JArray())
            if (Name(e) is { } n && e["ParameterValue"] is JObject v)
                ps.Vectors[n] = new[] { (double?)v["R"] ?? 0, (double?)v["G"] ?? 0, (double?)v["B"] ?? 0, (double?)v["A"] ?? 1 };
        foreach (var e in p["TextureParameterValues"] ?? new JArray())
            if (Name(e) is { } n && MaterialService.ObjectPath(e["ParameterValue"]) is { } t) ps.Textures[n] = t;
        return ps;
    }

    /// <summary>Custom primitive data index of each texture data layer's tint (the materials' CPD_PackedHSV_1/_2/_3).</summary>
    static readonly int[] TintIndex = [30, 31, 35, 29];

    static float Linear(byte b)
    {
        var x = b / 255f;
        return x <= 0.04045f ? x / 12.92f : MathF.Pow((x + 0.055f) / 1.055f, 2.4f);
    }

    /// <summary>
    /// A colour as the materials' packed HSV float: the bits of hue degrees (12) | saturation * 1023 (10) | value * 1023 (10),
    /// which MF_ColorTint_Unpack reads back with asuint. HSV of the linear colour.
    /// </summary>
    static float PackedHsv(FColor c)
    {
        float r = Linear(c.R), g = Linear(c.G), b = Linear(c.B);
        float max = MathF.Max(r, MathF.Max(g, b)), min = MathF.Min(r, MathF.Min(g, b)), range = max - min;
        var h = max == min ? 0f
              : max == r ? ((g - b) / range * 60f + 360f) % 360f
              : max == g ? (b - r) / range * 60f + 120f
              : (r - g) / range * 60f + 240f;
        var s = max == 0 ? 0f : range / max;
        var bits = ((uint)MathF.Round(h) % 360u << 20) | ((uint)MathF.Round(s * 1023f) << 10) | (uint)MathF.Round(max * 1023f);
        return BitConverter.UInt32BitsToSingle(bits);
    }

    /// <summary>
    /// A building's texture data (by layer index, the level's over its class's): its textures as parameters, the first override
    /// material among them, and each layer's tint as custom primitive data (index, packed float).
    /// </summary>
    (ParamSet Skin, string Material, Dictionary<int, float> Tints) TextureData(UObject actor)
    {
        var layers = new SortedDictionary<int, FPackageIndex>();
        foreach (var x in Chain(actor))
            foreach (var tag in x.Properties)
            {
                if (tag.Name.Text != "TextureData") continue;
                // a layer saved empty clears its parent class's (the blockout pieces' grid)
                if (tag.Tag?.GenericValue is FPackageIndex i) layers.TryAdd(tag.ArrayIndex, i);
            }
        if (layers.Count == 0) return (null, null, null);
        var ps = new ParamSet();
        string material = null;
        var tints = new Dictionary<int, float>();
        var names = new List<string>();
        foreach (var (index, idx) in layers)
        {
            if (idx.IsNull) continue;
            UObject td;
            try { td = idx.Load(); }
            catch { continue; }
            if (td == null) continue;
            names.Add(td.Name);
            var ts = index > 0 ? $"_Texture_{index + 1}" : "";
            var ss = index > 0 ? $"_{index + 1}" : "";
            if (PathOf(Ref(td, "Diffuse")) is { } d) ps.Textures["Diffuse" + ts] = d;
            if (PathOf(Ref(td, "Normal")) is { } n) ps.Textures["Normals" + ts] = n;
            if (PathOf(Ref(td, "Specular")) is { } s) ps.Textures["SpecularMasks" + ss] = s;
            material ??= PathOf(Ref(td, "OverrideMaterial"));
            // a tint left out reads as none: white (cooked data stores explicit black, never white)
            if (index < TintIndex.Length)
                tints[TintIndex[index]] = PackedHsv(td.TryGetValue(out FColor tint, "TintColorA", "TintColor") ? tint : new FColor(255, 255, 255, 255));
            LayerValues(td, $"L{index + 1} ", ps);
        }
        if (names.Count == 0) return (null, null, null);
        ps.Label = string.Join(", ", names);
        return (ps, material, tints.Count > 0 ? tints : null);
    }

    /// <summary>The rest of a texture data's look (M_4Layer's per layer parameters); what it leaves out stays the material's.</summary>
    static void LayerValues(UObject td, string layer, ParamSet ps)
    {
        void Scalar(string field, string name)
        {
            if (td.TryGetValue(out float v, field)) ps.Scalars[layer + name] = v;
        }
        void Color(string field, string name)
        {
            if (td.TryGetValue(out FColor c, field)) ps.Vectors[layer + name] = [Linear(c.R), Linear(c.G), Linear(c.B), c.A / 255.0];
        }
        void Pair(string field, string name)
        {
            if (!td.TryGetValue(out FStructFallback v, field)) return;
            foreach (var axis in new[] { "X", "Y" })
                if (v.TryGetValue(out float x, axis)) ps.Scalars[$"{layer}{name} {axis}"] = x;
        }
        Pair("Tiling", "Tiling");
        Pair("VariationTiling", "Variation Tile");
        // the materials take this one where the primitive carries no tint
        Color("TintColorA", "Tint Color A");
        Color("TintColorB", "Tint Color B");
        Color("OverlayTintColor", "Overlay Tint Color");
        Scalar("TintMaskContrast", "Tint Mask Contrast");
        Scalar("OverlayIntensity", "Overlay Intensity");
        Scalar("OverlayMaskWeight", "Overlay Mask From Layers");
        Scalar("VariationIntensity", "Variation Value");
        Scalar("VariationColorShift", "Variation Color");
        Scalar("SheenIntensity", "Sheen Intensity");
        Scalar("SheenFlatMasking", "Sheen Flat Masking");
        if (td.TryGetValue(out FName channel, "OverlayMaskChannel")
            && Array.FindIndex(["Red", "Green", "Blue", "Alpha"], x => channel.Text.EndsWith(x, StringComparison.Ordinal)) is >= 0 and var at)
            ps.Scalars[layer + "Overlay Mask Channel"] = at;
        if (td.TryGetValue(out FStructFallback range, "VariationSpecularFromRoughness"))
            foreach (var end in new[] { "Low", "High" })
                if (range.TryGetValue(out float v, end)) ps.Scalars[$"{layer}Variation Specular From Roughness {end}"] = v;
    }

    /// <summary>The X/Y a static mesh covers placed by `world` (its bounds' corners), or null when it has none.</summary>
    static (float, float, float, float)? Covers(FPackageIndex meshRef, Matrix4x4 world)
    {
        try
        {
            if (meshRef.Load() is not global::CUE4Parse.UE4.Assets.Exports.StaticMesh.UStaticMesh sm || sm.RenderData?.Bounds is not { } b) return null;
            float x0 = float.MaxValue, y0 = float.MaxValue, x1 = float.MinValue, y1 = float.MinValue;
            for (var i = 0; i < 8; i++)
            {
                var p = Vector3.Transform(new Vector3(
                    (float)(b.Origin.X + ((i & 1) == 0 ? -b.BoxExtent.X : b.BoxExtent.X)),
                    (float)(b.Origin.Y + ((i & 2) == 0 ? -b.BoxExtent.Y : b.BoxExtent.Y)),
                    (float)(b.Origin.Z + ((i & 4) == 0 ? -b.BoxExtent.Z : b.BoxExtent.Z))), world);
                x0 = Math.Min(x0, p.X); y0 = Math.Min(y0, p.Y); x1 = Math.Max(x1, p.X); y1 = Math.Max(y1, p.Y);
            }
            return (x0, y0, x1, y1);
        }
        catch { return null; }
    }

    // ------------------------------------------------------------ transforms

    Matrix4x4 Local(UObject c)
    {
        var l = Prop(c, "RelativeLocation", new FVector(0, 0, 0));
        // a DecalActor's decal faces down unless the level stores another rotation (ADecalActor's constructor sets pitch to -90)
        var r = Prop(c, "RelativeRotation", c.Outer?.Class?.Name.Text == "DecalActor" && c.ExportType.EndsWith("DecalComponent", StringComparison.Ordinal) ? new FRotator(-90, 0, 0) : new FRotator(0, 0, 0));
        var s = Prop(c, "RelativeScale3D", new FVector(1, 1, 1));
        var q = r.Quaternion();
        return Matrix4x4.CreateScale((float)s.X, (float)s.Y, (float)s.Z)
               * Matrix4x4.CreateFromQuaternion(Quaternion.Normalize(new Quaternion((float)q.X, (float)q.Y, (float)q.Z, (float)q.W)))
               * Matrix4x4.CreateTranslation((float)l.X, (float)l.Y, (float)l.Z);
    }

    static Matrix4x4 Of(FTransform t)
    {
        var q = t.Rotation;
        var quat = new Quaternion((float)q.X, (float)q.Y, (float)q.Z, (float)q.W);
        quat = quat.LengthSquared() > 1e-8f ? Quaternion.Normalize(quat) : Quaternion.Identity;
        return Matrix4x4.CreateScale((float)t.Scale3D.X, (float)t.Scale3D.Y, (float)t.Scale3D.Z)
               * Matrix4x4.CreateFromQuaternion(quat)
               * Matrix4x4.CreateTranslation((float)t.Translation.X, (float)t.Translation.Y, (float)t.Translation.Z);
    }
}
