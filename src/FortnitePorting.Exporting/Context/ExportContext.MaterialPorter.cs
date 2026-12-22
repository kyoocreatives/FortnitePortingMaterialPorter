using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Numerics;
using CUE4Parse.FileProvider;
using CUE4Parse.UE4.Assets.Exports;
using CUE4Parse.UE4.Assets.Exports.Actor;
using CUE4Parse.UE4.Assets.Exports.Component.Landscape;
using CUE4Parse.UE4.Assets.Exports.Material;
using CUE4Parse.UE4.Assets.Exports.SkeletalMesh;
using CUE4Parse.UE4.Assets.Exports.StaticMesh;
using CUE4Parse.UE4.Assets.Exports.Texture;
using CUE4Parse.UE4.Objects.Core.Math;
using CUE4Parse.UE4.Objects.Engine;
using CUE4Parse.UE4.Assets.Objects;
using CUE4Parse.UE4.Objects.UObject;
using FortnitePorting.CUE4Parse.Extensions;
using FortnitePorting.CUE4Parse.Models.Fortnite.Enums;
using FortnitePorting.Exporting.MaterialPorter;
using FortnitePorting.Exporting.Models;
using FortnitePorting.Shared.Extensions;
using Serilog;

namespace FortnitePorting.Exporting.Context;

/// <summary>
/// Material Porter's map reader. An actor's components come from the level's own exports over the class
/// templates (attachments, overrides, dynamic material instances, texture data, custom primitive and
/// per-instance data, level instances, spline meshes, water bodies). HLODs, devices, hidden actors,
/// ziplines and meshes drawn only into the terrain's virtual texture are left out. Landscapes and FP's
/// HLOD export still use FP's actor export. Rocket Racing tracks without saved road pieces get them
/// laid along the spline (DelMarTracks).
/// </summary>
public partial class ExportContext
{
    /// <summary>Tests: only actors whose name holds this (null: all).</summary>
    public static string? MaterialPorterActorFilter;

    /// <summary>The Map page's filter, else the tests' (null: all).</summary>
    string? ActorFilter => Meta.ActorFilter ?? MaterialPorterActorFilter;

    string[]? _filterTerms;
    string[] FilterTerms => _filterTerms ??= (ActorFilter ?? "").Split(',', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries);

    /// <summary>Whether any of the filter's comma-separated terms is in the actor's name or the mesh's (no terms: all).</summary>
    bool PassesFilter(string actor, string? meshPath = null) => FilterTerms.Length == 0 || FilterTerms.Any(term =>
        actor.Contains(term, StringComparison.OrdinalIgnoreCase)
        || meshPath is not null && Path.GetFileName(meshPath).Contains(term, StringComparison.OrdinalIgnoreCase));

    /// <summary>The largest textures are exported at for this export's type (0: full size).</summary>
    public int TextureCap;

    public void MaterialPorterBegin(ExportSettings settings, EExportType type)
    {
        TextureCap = settings.TextureCapFor(type);
    }

    private readonly HashSet<string> _mpTexturesQueued = new(StringComparer.OrdinalIgnoreCase);

    /// <summary>Whether a texture's file needs writing: missing, or smaller than the mip this export's cap picks
    /// (FP compared against the full mip, so every capped texture was encoded again). Once per path per export.</summary>
    private bool MaterialPorterTextureNeedsExport(UTexture texture, string path)
    {
        lock (_mpTexturesQueued)
            if (_mpTexturesQueued.Contains(path)) return false;
        bool needed;
        try
        {
            if (Meta.Settings.BridgeImport && CookedDds.DdsOnly(texture)) needed = !CookedDds.AtLeast(path, LargestWanted(texture));
            else if (!File.Exists(path)) needed = true;
            else if (Meta.Settings.BridgeImport && CookedDds.Applies(texture) && !File.Exists(CookedDds.PathFor(path))) needed = true;
            else if (PngAtLeast(path, LargestWanted(texture))) needed = false;
            else
            {
                var mip = TextureCap > 0 && texture is not UTextureCube ? texture.GetMipByMaxSize(TextureCap) : texture.GetFirstMip();
                if (mip is null) needed = true;
                else
                {
                    using var file = File.OpenRead(path);
                    using var image = System.Drawing.Image.FromStream(file, useEmbeddedColorManagement: false, validateImageData: false);
                    needed = mip.SizeX > image.PhysicalDimension.Width && mip.SizeY > image.PhysicalDimension.Height;
                }
            }
        }
        catch (Exception)
        {
            needed = true;
        }
        if (!needed) return false;
        lock (_mpTexturesQueued) return _mpTexturesQueued.Add(path);
    }

    /// <summary>A Bridge export's cooked DDS for UE, next to the PNG (timed for fork-perf). True when it replaces the PNG.</summary>
    bool MPCookedDds(UTexture texture, string png)
    {
        if (!Meta.Settings.BridgeImport || !CookedDds.Applies(texture)) return false;
        using var perf = ExportPerf.Stage("texture cooked dds");
        return CookedDds.Write(texture, png, TextureCap) && CookedDds.DdsOnly(texture);
    }

    /// <summary>The size the cap allows from the texture's mip list, read without loading any pixels (the check below
    /// loads the mip's data to see which mips exist, from the CDN for streamed textures).</summary>
    (int X, int Y) LargestWanted(UTexture texture)
    {
        if (texture is UTextureCube || texture.PlatformData.Mips is not { Length: > 0 } mips) return (int.MaxValue, int.MaxValue);
        var mip = TextureCap > 0 ? mips.FirstOrDefault(m => Math.Max(m.SizeX, m.SizeY) <= TextureCap) ?? mips[^1] : mips[0];
        return (mip.SizeX, mip.SizeY);
    }

    /// <summary>Whether a PNG on disk is at least this large, from its header.</summary>
    static bool PngAtLeast(string path, (int X, int Y) size)
    {
        Span<byte> head = stackalloc byte[24];
        using var file = File.OpenRead(path);
        if (file.Read(head) != 24 || head[0] != 0x89 || head[1] != (byte) 'P') return false;
        var width = System.Buffers.Binary.BinaryPrimitives.ReadInt32BigEndian(head[16..]);
        var height = System.Buffers.Binary.BinaryPrimitives.ReadInt32BigEndian(head[20..]);
        return width >= size.X && height >= size.Y;
    }

    /// <summary>A mesh already on disk isn't serialized again: for UEFormat, whether it has a Nanite file follows from
    /// its LODs, so the files are built only when written.</summary>
    string MPExportMesh(UObject mesh, bool anyNaniteLod, Func<IReadOnlyList<CUE4Parse_Conversion.ExportFile>> build, bool embeddedAsset = false) =>
        FileExportOptions.MeshFormat is CUE4Parse_Conversion.Options.EMeshFormat.UEFormat
            ? ExportMeshFiles(mesh, Meta.Settings.ExportNanite && anyNaniteLod, build, embeddedAsset)
            : ExportMeshFiles(mesh, build(), embeddedAsset);

    /// <summary>This export's steps, as the status log shows them.</summary>
    ExportTrace MPTrace => ExportTrace.Of(Meta);

    private readonly Dictionary<string, ExportMesh?> _mpMeshes = new(StringComparer.OrdinalIgnoreCase);

    /// <summary>Lights read so far; a world export puts them in its Lights (MeshExport).</summary>
    public readonly List<ExportLight> MaterialPorterLights = [];

    /// <summary>Decals read so far; a world export puts them in its Decals (MeshExport).</summary>
    public readonly List<ExportDecal> MaterialPorterDecals = [];

    /// <summary>Particle systems read so far; a world export puts them in its Effects (MeshExport).</summary>
    public readonly List<ExportEffect> MaterialPorterEffects = [];

    /// <summary>Post process volumes read so far (with the lights); a world export puts them in its Posts (MeshExport).</summary>
    public readonly List<ExportPost> MaterialPorterPosts = [];

    /// <summary>Water bodies read so far (with the actors, whose surface meshes they are); a world export puts them in its Waters (MeshExport).</summary>
    public readonly List<ExportWater> MaterialPorterWaters = [];

    public List<ExportMesh>? MaterialPorterLevel(ULevel level)
    {
        if (level.Owner?.Name is not { } package) return null;

        var meshes = new List<ExportMesh>();
        // Map page toggles (Actors, Lights, Decals, Effects): the level is read when any is on,
        // each kind is exported only when its own flag is
        var actors = Meta.WorldFlags.HasFlag(EWorldFlags.Actors);
        var withLights = Meta.WorldFlags.HasFlag(EWorldFlags.Lights);
        var withDecals = Meta.WorldFlags.HasFlag(EWorldFlags.Decals);
        var withEffects = Meta.WorldFlags.HasFlag(EWorldFlags.Effects);
        if (actors || withLights || withDecals || withEffects)
        {
            var options = new MapOptions
            {
                Instances = actors && Meta.WorldFlags.HasFlag(EWorldFlags.InstancedFoliage),
                Landscape = false,
                Hidden = Meta.WorldFlags.HasFlag(EWorldFlags.Hidden),
            };
            var scan = new MapScan { Name = package, Key = package };
            var reader = new MapReader(new MapGame { Provider = FileProvider }, options, scan) { ActorPackages = Meta.MPActorPackages };
            // UEFN island cells aren't in the runtime hash (FP never visits them); read them too
            var levels = Meta.MPLevels ?? [package, ..IslandCells(level, package)];
            try
            {
                foreach (var read in levels)
                {
                    CancellationToken.ThrowIfCancellationRequested();
                    reader.Layer = Meta.MPLayerOf?.GetValueOrDefault(read);
                    try
                    {
                        reader.LevelAsync(read, Matrix4x4.Identity, 0, CancellationToken).GetAwaiter().GetResult();
                    }
                    catch (Exception e) when (e is not OperationCanceledException && Meta.MPLevels != null)
                    {
                        // a loose actor package deleted or being saved since it was listed
                        scan.Skip("unreadable actor packages");
                        MaterialPorter.Failures.Note("level reads", read, e);
                    }
                }
            }
            catch (OperationCanceledException)
            {
                return meshes;
            }

            // Rocket Racing tracks whose level didn't save their road pieces (DelMarTracks)
            var tracks = new List<MapMesh>();
            foreach (var read in levels)
            {
                if (!actors || CancellationToken.IsCancellationRequested) break;
                tracks.AddRange(DelMarTracks.Place(FileProvider, read, (what, n) => scan.Skip(what, n)));
            }
            if (actors && DelMarTracks.TestTrack is { } test)
            {
                // once: a world's streamed levels come through here too
                DelMarTracks.TestTrack = null;
                if (LoadMaterialPorterObject(test.Actor) is { } testActor) tracks.AddRange(DelMarTracks.Lay(FileProvider, testActor, package, test.Points));
            }
            if (tracks.Count > 0)
                Log.Information("[Material Porter] {Level}: {Pieces} Rocket Racing road pieces laid along {Tracks} tracks", package, tracks.Count,
                    tracks.Select(t => t.Actor).Distinct().Count());

            var placed = (actors ? reader.Placed.Concat(tracks) : [])
                .Where(m => PassesFilter(m.Actor, m.Mesh))
                .OrderBy(m => m.Actor, StringComparer.Ordinal).ThenBy(m => m.Mesh, StringComparer.Ordinal).ToList();
            var done = 0;
            var groups = placed.Where(m => m.Group != null).GroupBy(m => m.Group).ToDictionary(g => g.Key, g => g.ToList());
            foreach (var m in placed)
            {
                if (CancellationToken.IsCancellationRequested) break;
                if (++done % 200 == 0) Meta.OnUpdateProgress(m.Actor, done, placed.Count);
                if (m.Group is null) meshes.AddIfNotNull(Placement(m));
                else if (groups.Remove(m.Group, out var members)) meshes.AddRange(InstanceGroup(members));
            }
            var lights = reader.Lights.Where(l => PassesFilter(l.Actor))
                .OrderBy(l => l.Actor, StringComparer.Ordinal).ThenBy(l => l.Name, StringComparer.Ordinal)
                .ThenBy(l => l.World.M41).ThenBy(l => l.World.M42).ThenBy(l => l.World.M43);
            if (withLights)
                foreach (var l in lights) MaterialPorterLights.Add(Light(l));
            if (withLights)
                foreach (var p in reader.Posts.Where(p => PassesFilter(p.Actor)).OrderBy(p => p.Actor, StringComparer.Ordinal).ThenBy(p => p.Name, StringComparer.Ordinal))
                    MaterialPorterPosts.Add(Post(p));
            if (actors)
                foreach (var w in reader.Waters.Where(w => PassesFilter(w.Actor)).OrderBy(w => w.Actor, StringComparer.Ordinal))
                    MaterialPorterWaters.Add(Water(w));

            var decals = reader.Decals.Where(d => PassesFilter(d.Actor))
                .OrderBy(d => d.Actor, StringComparer.Ordinal).ThenBy(d => d.Name, StringComparer.Ordinal)
                .ThenBy(d => d.World.M41).ThenBy(d => d.World.M42).ThenBy(d => d.World.M43);
            if (withDecals)
                foreach (var d in decals)
                {
                    if (CancellationToken.IsCancellationRequested) break;
                    MaterialPorterDecals.AddIfNotNull(Decal(d));
                }
            var effects = reader.Effects.Where(e => PassesFilter(e.Actor))
                .OrderBy(e => e.Actor, StringComparer.Ordinal).ThenBy(e => e.Name, StringComparer.Ordinal)
                .ThenBy(e => e.World.M41).ThenBy(e => e.World.M42).ThenBy(e => e.World.M43);
            if (withEffects)
                foreach (var e in effects) MaterialPorterEffects.Add(Effect(e));
            MPTrace.Level($"{package}: {meshes.Count} placements ({meshes.Count(m => m is MaterialPorterMesh { MPCastShadow: false })} casting no shadow), " +
                          $"{(withLights ? reader.Lights.Count : 0)} lights, {(withDecals ? reader.Decals.Count : 0)} decals, " +
                          $"{(withEffects ? reader.Effects.Count : 0)} effects, {(withLights ? reader.Posts.Count : 0)} post process volumes, {(actors ? reader.Waters.Count : 0)} water bodies, skipped {string.Join(", ", scan.Skipped.Select(kv => $"{kv.Value} {kv.Key}"))}");
        }

        // terrain and HLODs go through FP's own export
        foreach (var actor in TerrainActors(level))
        {
            if (CancellationToken.IsCancellationRequested) break;
            if (!PassesFilter(actor.Name)) continue;
            if (actor is ALandscapeProxy proxy)
            {
                if (!InTerrainAreas(proxy)) continue;
                // FP names a weight layer after its LayerInfo asset; exact materials ask by LayerName
                var names = LandscapeLayerNames(proxy);
                foreach (var landscape in Actor(actor, loadTemplate: false).Where(x => x is not null))
                {
                    var export = new MaterialPorterMesh
                    {
                        Name = landscape.Name, Path = landscape.Path, NumLods = landscape.NumLods, IsEmpty = landscape.IsEmpty,
                        Location = landscape.Location, Rotation = landscape.Rotation, Scale = landscape.Scale,
                        MPLayerNames = names,
                        MPGrass = LandscapeGrass(landscape),
                    };
                    export.Materials.AddRange(landscape.Materials);
                    export.OverrideMaterials.AddRange(landscape.OverrideMaterials);
                    meshes.Add(export);
                }
            }
            else if (actor.ExportType == "FortMainHLOD")
                meshes.AddRange(Actor(actor, loadTemplate: false).Where(x => x is not null));
        }

        return meshes;
    }

    static bool IsTerrain(string type) => type.Contains("Landscape", StringComparison.Ordinal) || type == "FortMainHLOD";

    /// <summary>Whether a landscape piece touches the ground asked for (MPTerrainAreas), by its own extent: the mesh starts at its actor.</summary>
    private bool InTerrainAreas(ALandscapeProxy proxy)
    {
        if (Meta.MPTerrainAreas is not { } areas) return true;
        int minX = int.MaxValue, minY = int.MaxValue, maxX = int.MinValue, maxY = int.MinValue;
        foreach (var component in proxy.LandscapeComponents ?? [])
            component.Load<ULandscapeComponent>()?.GetComponentExtent(ref minX, ref minY, ref maxX, ref maxY);
        if (minX > maxX) return false;
        var at = proxy.GetAbsoluteTransformFromRootComponent();
        var piece = new TerrainArea(at.Translation.X, at.Translation.Y,
            at.Translation.X + (maxX - minX) * at.Scale3D.X, at.Translation.Y + (maxY - minY) * at.Scale3D.Y);
        return areas.Any(piece.Overlaps);
    }

    /// <summary>The level's terrain and HLOD actors, or those of the packages read in its place (MPLevels: an editor
    /// map's actors, each in its own package, found by class without reading the others).</summary>
    private IEnumerable<UObject> TerrainActors(ULevel level)
    {
        if (Meta.MPLevels is null)
        {
            foreach (var actorLazy in level.Actors)
            {
                if (actorLazy is null || actorLazy.IsNull) continue;
                if (!IsTerrain(actorLazy.ResolvedObject?.Class?.Name.Text ?? string.Empty)) continue;
                if (actorLazy.Load() is { } actor) yield return actor;
            }
            yield break;
        }
        foreach (var key in Meta.MPLevels)
        {
            if (!FileProvider.TryLoadPackage(key, out var loaded) || loaded is not global::CUE4Parse.UE4.Assets.Package package) continue;
            global::CUE4Parse.UE4.Assets.IPackage lazy = package;
            for (var i = 0; i < package.ExportMap.Length; i++)
            {
                var export = package.ExportMap[i];
                if (export.OuterIndex is not { IsImport: true } outer || package.ImportMap[-outer.Index - 1].ObjectName.Text != "PersistentLevel") continue;
                var type = export.ClassIndex.IsImport ? package.ImportMap[-export.ClassIndex.Index - 1].ObjectName.Text : "";
                if (IsTerrain(type) && lazy.GetExport(i) is { } actor) yield return actor;
            }
        }
    }

    /// <summary>The _Generated_ cell levels beside a World Partition map whose runtime hash lists none (UEFN islands).</summary>
    private List<string> IslandCells(ULevel level, string package)
    {
        if (package.Contains("/_Generated_/", StringComparison.OrdinalIgnoreCase)) return [];
        if (level.GetOrDefault<UObject>("WorldSettings") is not { } settings
            || settings.GetOrDefault<UObject>("WorldPartition") is not { } partition
            || partition.GetOrDefault<UObject>("RuntimeHash") is not { } hash) return [];
        foreach (var data in hash.GetOrDefault("RuntimeStreamingData", Array.Empty<FStructFallback>()))
            if (data.GetOrDefault("SpatiallyLoadedCells", Array.Empty<FPackageIndex>()).Length
                + data.GetOrDefault("NonSpatiallyLoadedCells", Array.Empty<FPackageIndex>()).Length > 0) return [];
        foreach (var grid in hash.GetOrDefault("StreamingGrids", Array.Empty<FStructFallback>()))
        foreach (var gridLevel in grid.GetOrDefault("GridLevels", Array.Empty<FStructFallback>()))
        foreach (var layerCell in gridLevel.GetOrDefault("LayerCells", Array.Empty<FStructFallback>()))
            if (layerCell.GetOrDefault("GridCells", Array.Empty<UObject>()).Length > 0) return [];

        string key;
        try { key = FileProvider.FixPath(package); }
        catch (Exception e) { Log.Warning("[Material Porter] {Package}: island cells not read: {Error}", package, e.Message); return []; }
        var dot = key.LastIndexOf('.');
        if (dot > key.LastIndexOf('/')) key = key[..dot];
        var prefix = key + "/_Generated_/";
        var cells = FileProvider.Files.Keys
            .Where(k => k.StartsWith(prefix, StringComparison.OrdinalIgnoreCase) && k.EndsWith(".umap", StringComparison.OrdinalIgnoreCase))
            .OrderBy(k => k, StringComparer.OrdinalIgnoreCase).ToList();
        Log.Information("[Material Porter] {Map}: {Count} island cells beside it", package, cells.Count);
        return cells;
    }

    private readonly Dictionary<string, Dictionary<string, object>?> _mpGrass = new(StringComparer.OrdinalIgnoreCase);

    /// <summary>A landscape's grass outputs (GrassTypes.Landscape), read once per set of masters.</summary>
    private Dictionary<string, object>? LandscapeGrass(ExportMesh landscape)
    {
        var masters = landscape.Materials.Concat(landscape.OverrideMaterials).Select(m => m.BaseMaterial).OfType<UMaterial>()
            .DistinctBy(m => m.GetPathName()).ToList();
        var key = string.Join("|", masters.Select(m => m.GetPathName()));
        lock (_mpGrass)
        {
            if (_mpGrass.TryGetValue(key, out var known)) return known;
            try { return _mpGrass[key] = GrassTypes.Landscape(FileProvider, masters); }
            catch (Exception e)
            {
                MaterialPorter.Failures.Note("landscape grass", key, e);
                return _mpGrass[key] = null;
            }
        }
    }

    /// <summary>A landscape's weight layers: LayerInfo asset name -> LayerName that materials sample.</summary>
    private static Dictionary<string, string> LandscapeLayerNames(ALandscapeProxy proxy)
    {
        var names = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        foreach (var componentLazy in proxy.LandscapeComponents ?? [])
        {
            ULandscapeComponent? component;
            try { component = componentLazy.Load<ULandscapeComponent>(); }
            catch (Exception e) { MaterialPorter.Failures.Note("landscape components", componentLazy.Name, e); continue; }
            if (component is null) continue;
            foreach (var allocation in component.GetWeightmapLayerAllocations() ?? [])
            {
                var asset = allocation.GetLayerName();
                if (asset is null || names.ContainsKey(asset)) continue;
                try
                {
                    // read the tagged property; this CUE4Parse's LayerName field stays None
                    var layer = allocation.LayerInfo.Load()?.GetOrDefault<FName>("LayerName") ?? default;
                    if (!layer.IsNone && !string.IsNullOrEmpty(layer.Text)) names[asset] = layer.Text;
                }
                catch (Exception e)
                {
                    MaterialPorter.Failures.Note("landscape layer infos", asset, e);
                    // unreadable layer info keeps FP's name
                }
            }
        }
        return names;
    }

    /// <summary>One light as FP's light record: transform like the meshes, LightColor as linear, other values in engine units (the plugin converts).</summary>
    private static ExportLight Light(MapLight l)
    {
        ExportLight export = l.Kind switch
        {
            "Spot" => new ExportSpotLight { InnerConeAngle = l.InnerConeAngle, OuterConeAngle = l.OuterConeAngle },
            "Rect" => new ExportRectLight { SourceWidth = l.SourceWidth, SourceHeight = l.SourceHeight, BarnDoorAngle = l.BarnDoorAngle },
            _ => new ExportPointLight(),
        };
        export = export with
        {
            Name = $"{l.Name}.{l.Actor}",
            Actor = l.Actor,
            Color = l.Color.ToLinearColor(),
            Intensity = l.Intensity,
            IntensityUnits = l.Units,
            InverseSquaredFalloff = l.InverseSquared,
            FalloffExponent = l.FalloffExponent,
            UseTemperature = l.UseTemperature,
            Temperature = l.Temperature,
            AttenuationRadius = l.AttenuationRadius,
            Radius = l.SourceRadius,
            CastShadows = l.CastShadows,
            MPHidden = l.Hidden ? true : null,
            MPLayer = l.Layer,
        };
        SetMaterialPorterTransform(export, l.World);
        return export;
    }

    /// <summary>Light units from the name of UE's ELightUnits value; unset is candelas.</summary>
    private static string MaterialPorterLightUnits(string? name) =>
        name is null ? "Candelas"
        : name.Contains("Lumens", StringComparison.Ordinal) ? "Lumens"
        : name.Contains("Unitless", StringComparison.Ordinal) ? "Unitless"
        : name.EndsWith("EV", StringComparison.Ordinal) ? "EV"
        : name.Contains("Nits", StringComparison.Ordinal) ? "Nits"
        : "Candelas";

    /// <summary>One decal as the world export's record: world transform, projection box and material (via SlotMaterial, as Placement does). Null when the material can't be exported.</summary>
    private ExportDecal? Decal(MapDecal d)
    {
        if (LoadMaterialPorterObject(d.Material) is not UMaterialInterface mi || Material(mi, 0) is not { } material) return null;
        var export = new ExportDecal
        {
            Name = d.Name,
            DecalSize = new FVector(d.DecalSize.X, d.DecalSize.Y, d.DecalSize.Z),
            SortOrder = d.SortOrder,
            FadeScreenSize = d.FadeScreenSize,
            Material = SlotMaterial(material, 0, d.Params ?? new ParamSet()),
            MPHidden = d.Hidden ? true : null,
            MPLayer = d.Layer,
        };
        SetMaterialPorterTransform(export, d.World);
        return export;
    }

    /// <summary>One post process volume as the world export's record: the box's frame, the box, how it blends, settings and blendables.</summary>
    private static ExportPost Post(MapPost p)
    {
        var export = new ExportPost
        {
            Name = p.Name, Center = new FVector(p.Center.X, p.Center.Y, p.Center.Z), Extent = new FVector(p.Extent.X, p.Extent.Y, p.Extent.Z),
            Unbound = p.Unbound, Priority = p.Priority, BlendRadius = p.BlendRadius, BlendWeight = p.BlendWeight,
            Settings = p.Settings, Materials = p.Materials, MPHidden = p.Hidden ? true : null, MPLayer = p.Layer,
        };
        SetMaterialPorterTransform(export, p.World);
        return export;
    }

    /// <summary>One water body as the world export's record: its spline (world cm), river shape, waves and underwater post process.</summary>
    private static ExportWater Water(MapWater w)
    {
        static FVector V(System.Numerics.Vector3 v) => new(v.X, v.Y, v.Z);
        return new ExportWater
        {
            Name = w.Name, Kind = w.Kind, Points = w.Points.Select(V).ToList(), Arrive = w.Arrive.Select(V).ToList(), Leave = w.Leave.Select(V).ToList(),
            Widths = w.Widths, Depths = w.Depths, WaveHeight = w.WaveHeight, WaterMaterial = w.WaterMaterial,
            Underwater = w.Underwater, UnderwaterMaterial = w.UnderwaterMaterial, UnderwaterSettings = w.UnderwaterSettings, Shading = w.Shading,
            MPHidden = w.Hidden ? true : null, MPLayer = w.Layer,
        };
    }

    /// <summary>One particle system as the world export's record: world transform, system path and user parameters.</summary>
    private ExportEffect Effect(MapEffect e)
    {
        var export = new ExportEffect
        {
            Name = e.Name, System = e.System, Parameters = e.Parameters, MPHidden = e.Hidden ? true : null, MPLayer = e.Layer,
            MPPieces = BridgeEffectPieces(e.System),
        };
        SetMaterialPorterTransform(export, e.World);
        return export;
    }

    /// <summary>A slot's material for the plugin: the slot's material with a dynamic instance's or building's values (MPValues) on top.</summary>
    private static ExportMaterial SlotMaterial(ExportMaterial material, int slot, ParamSet values)
    {
        var hasValues = values.Scalars.Count + values.Vectors.Count + values.Textures.Count > 0;
        if (!hasValues) return material with { Slot = slot };
        return new MaterialPorterMaterial(material with { Slot = slot })
        {
            MPValues = values,
            Hash = HashCode.Combine(material.Hash, values.Key()),
        };
    }

    // A placement whose mesh couldn't be exported: UEFN project code may put something in its place.
    partial void MissingMesh(MapMesh m, ref ExportMesh? empty);

    // A mesh UEFN project code exports itself (an uncooked one, which has no render data).
    partial void UefnStaticMesh<T>(UStaticMesh mesh, ref T? export) where T : ExportMesh, new();
    partial void UefnSkeletalMesh<T>(USkeletalMesh mesh, ref T? export) where T : ExportMesh, new();

    /// <summary>
    /// The slots a component's material `index` covers: a component overrides by the mesh's material index, the exported
    /// meshes have a slot per section, and the sections may come in another order (a window's two sides) or share a material.
    /// </summary>
    private static IEnumerable<int> SectionSlots(ExportMesh mesh, int index) =>
        mesh.SectionMaterials.Count == 0
            ? [index]
            : Enumerable.Range(0, mesh.SectionMaterials.Count).Where(slot => mesh.SectionMaterials[slot] == index);

    /// <summary>One placement as FP's mesh record: the mesh (exported once), its transform and slot materials.</summary>
    private ExportMesh? Placement(MapMesh m)
    {
        if (!_mpMeshes.TryGetValue(m.Mesh, out var template))
        {
            template = LoadMaterialPorterObject(m.Mesh) switch
            {
                UStaticMesh staticMesh => Mesh(staticMesh),
                USkeletalMesh skeletalMesh => Mesh(skeletalMesh),
                _ => null
            };
            _mpMeshes[m.Mesh] = template;
        }
        if (template is null)
        {
            ExportMesh? empty = null;
            MissingMesh(m, ref empty);     // MP: a project mesh's placeholder
            return empty;
        }

        var export = new MaterialPorterMesh
        {
            Name = template.Name,
            Path = template.Path,
            NumLods = template.NumLods,
            MPPrimitiveData = m.PrimitiveData,
            MPInstanceData = m.InstanceData,
            MPSpline = m.Spline,
            MPCastShadow = m.CastShadow ? null : false,
            MPShadowOnly = m.ShadowOnly ? true : null,
            MPHidden = m.Hidden ? true : null,
            MPLayer = m.Layer,
            MPActor = m.Actor,
        };
        export.Materials.AddRange(template.Materials);
        SetMaterialPorterTransform(export, m.World);

        // each slot: the component's override, else the mesh's own, with dynamic instance values and building texture data on top
        var slots = template.Materials.Select(x => x.Slot).Concat(m.Overrides.Keys.SelectMany(i => SectionSlots(template, i))).Distinct();
        foreach (var slot in slots)
        {
            ExportMaterial? material = null;
            var index = slot < template.SectionMaterials.Count ? template.SectionMaterials[slot] : slot;
            if (m.Overrides.TryGetValue(index, out var path) && LoadMaterialPorterObject(path) is UMaterialInterface mi)
                material = Material(mi, slot);
            var values = new ParamSet();
            if (m.Params.TryGetValue(index, out var mine)) values.MergeFrom(mine);
            if (m.AllSlots is { } skin) values.MergeFrom(skin);
            var hasValues = values.Scalars.Count + values.Vectors.Count + values.Textures.Count > 0;
            if (material is null && !hasValues) continue;

            material ??= template.Materials.FirstOrDefault(x => x.Slot == slot);
            if (material is null) continue;
            export.OverrideMaterials.Add(SlotMaterial(material, slot, values));
        }
        return export;
    }

    /// <summary>An instanced mesh component's instances as one record at the origin (MPInstances); one placement each when its mesh is a placeholder.</summary>
    private IEnumerable<ExportMesh> InstanceGroup(List<MapMesh> members)
    {
        var first = members[0];
        if (Placement(first) is not MaterialPorterMesh export) return members.Select(Placement).OfType<ExportMesh>();
        var floats = first.InstanceData?.Length ?? 0;
        var transforms = new float[members.Count * 9];
        var data = floats > 0 ? new float[members.Count * floats] : null;
        for (var i = 0; i < members.Count; i++)
        {
            var (l, r, s) = MaterialPorterTransform(members[i].World);
            new[] { l.X, l.Y, l.Z, r.Pitch, r.Yaw, r.Roll, s.X, s.Y, s.Z }.CopyTo(transforms, i * 9);
            members[i].InstanceData?.CopyTo(data!, i * floats);
        }
        export.Location = FVector.ZeroVector;
        export.Rotation = FRotator.ZeroRotator;
        export.Scale = FVector.OneVector;
        export.MPInstanceData = null;
        if (first.Group.PrimitiveData) export.MPPrimitiveData = null;
        export.MPInstances = new MaterialPorterInstances
        {
            Class = first.Group.Class, Component = first.Group.Component, Actor = first.Actor, Count = members.Count,
            Transforms = transforms, Floats = floats, Data = data, PrimitiveData = first.Group.PrimitiveData,
        };
        return [export];
    }

    /// <summary>A Rocket Racing car: body with the tier's (or a decal's) material, picked wheels on the wheel sockets, and the Mutable values per material. Picks: channel index -> option index.</summary>
    public List<ExportMesh> MaterialPorterCar(UObject body, IReadOnlyDictionary<int, int> picks)
    {
        if (Cars.Items is null || body.Owner?.Name is not { } package) return [];
        var (skins, wheels) = Cars.Items().GetAwaiter().GetResult();
        var plan = new Cars(FileProvider).PlanAsync(package, body.Name, skins, wheels, picks).GetAwaiter().GetResult();
        Log.Information("[Material Porter] car {Body}: {Styles} (options: {Channels})", body.Name, string.Join(", ", plan.Styles),
            string.Join(", ", plan.Channels.Select(c => $"{c.Name} {c.Options.Count}")));
        if (plan.BuildNotes.Count > 0) Log.Warning("[Material Porter] car {Body}: building it, Mutable couldn't follow: {Notes}", body.Name, string.Join("; ", plan.BuildNotes));
        var export = plan.BodyMesh is not null
            ? LoadMaterialPorterObject(plan.BodyMesh) is USkeletalMesh bodyMesh ? Mesh(bodyMesh) : null
            : plan.BuiltBody is { } builtBody ? BuiltCarMesh(builtBody) : null;
        if (export is null) return [];
        export.Name = body.Name;
        CarMaterials(export, plan, plan.BodyOverrides);

        var wheel = plan.WheelMesh is null ? plan.BuiltWheel is { } builtWheel ? BuiltCarMesh(builtWheel) : null : LoadMaterialPorterObject(plan.WheelMesh) switch
        {
            USkeletalMesh sk => Mesh(sk),
            UStaticMesh sm => Mesh(sm),
            _ => null
        };
        if (wheel is not null)
            foreach (var (label, transform) in plan.Wheels)
            {
                var child = new ExportMesh { Name = label, Path = wheel.Path, NumLods = wheel.NumLods };
                child.Materials.AddRange(wheel.Materials);
                CarMaterials(child, plan, null);
                SetMaterialPorterTransform(child, transform);
                export.Children.Add(child);
            }
        return [export];
    }

    /// <summary>A Mutable-built car part, written once as a UEFormat model on its skeleton, with slot materials.</summary>
    private ExportMesh? BuiltCarMesh(BuiltCarMesh built)
    {
        if (LoadMaterialPorterObject(built.Skeleton) is not global::CUE4Parse.UE4.Assets.Exports.Animation.USkeleton skeleton) return null;
        var path = $"/MaterialPorter/Cars/{built.Name}.{built.Name}";
        var file = BuildExportPath(path, "uemodel");
        if (!File.Exists(file)) UEModelWriter.Write(file, built.Name, built.Mesh, skeleton, built.Slots);
        var export = new ExportMesh { Name = built.Name, Path = path, NumLods = 1 };
        for (var slot = 0; slot < built.Slots.Count; slot++)
            if (built.Slots[slot].Path.Length > 0 && LoadMaterialPorterObject(built.Slots[slot].Path) is UMaterialInterface mi
                && Material(mi, slot) is { } material)
                export.Materials.Add(material with { Slot = slot });
        return export;
    }

    /// <summary>A LEGO figure: cooked skeletal meshes (schema's or Bake folder's) with baked materials, else its FigureRecipe (shared Mutable body plus cooked parts with materials, colours, decos).</summary>
    public List<ExportMesh> MaterialPorterFigure(UObject item, IReadOnlyDictionary<string, int> face)
    {
        var meshes = Figures.BakedMeshes(FileProvider, item);
        if (meshes.Count > 0)
        {
            Log.Information("[Material Porter] figure {Item}: {Meshes}", item.Name, string.Join(", ", meshes.Select(m => m.Name)));
            // first part is the body; the plugin merges the rest onto its armature
            var cooked = meshes.Select(m => Mesh<ExportPart>(m)).OfType<ExportPart>().ToList();
            for (var i = 0; i < cooked.Count; i++) cooked[i].Type = i == 0 ? EFortCustomPartType.Body : EFortCustomPartType.MiscOrTail;
            FigureFace(item, cooked, face);
            return cooked.Cast<ExportMesh>().ToList();
        }
        if (Figures.RecipeInstance(FileProvider, item) is not { } instance)
        {
            Log.Warning("[Material Porter] figure {Item}: no cooked mesh and no recipe: {Trace}", item.Name, Figures.Trace(FileProvider, item));
            return [];
        }
        var recipe = FigureRecipe.LoadAsync(FileProvider, instance).GetAwaiter().GetResult();
        if (recipe is null) return [];
        foreach (var (feature, pose) in face) recipe.FacePoses[feature] = pose;
        var parts = recipe.PartsAsync(FileProvider).GetAwaiter().GetResult();
        Log.Information("[Material Porter] figure {Item}: recipe {Instance}, parts {Parts}", item.Name, instance, string.Join(", ", parts.Select(p => p.Name)));

        var exports = new List<ExportMesh>();
        foreach (var part in parts)
        {
            ExportMesh? export;
            var slots = 1;
            if (part.Raw is { } raw)
            {
                // a body's geometry is shared by every recipe figure using it: one file each
                var skeleton = FigureRecipe.SkeletonAsync(FileProvider).GetAwaiter().GetResult();
                var bodyPath = $"/MaterialPorter/Figures/{part.RawName}.{part.RawName}";
                var file = BuildExportPath(bodyPath, "uemodel");
                if (!File.Exists(file)) UEModelWriter.Write(file, part.RawName, raw, skeleton, [("Body", part.Material ?? "")]);
                export = new ExportPart { Name = part.RawName, Path = bodyPath, NumLods = 1, Type = EFortCustomPartType.Body };
            }
            else
            {
                if (part.Mesh is null || LoadMaterialPorterObject(part.Mesh) is not USkeletalMesh sk || Mesh<ExportPart>(sk) is not { } cooked) continue;
                // parts merge onto the body's armature (the head as FP's heads)
                cooked.Type = part.Name == "Head" ? EFortCustomPartType.Head : EFortCustomPartType.MiscOrTail;
                export = cooked;
                slots = Math.Max(1, sk.Materials?.Length ?? 1);
            }
            if (part.Material is not null && LoadMaterialPorterObject(part.Material) is UMaterialInterface mi)
            {
                var values = new ParamSet { Label = part.Name };
                foreach (var (k, v) in part.Textures) values.Textures[k] = v;
                foreach (var (k, v) in part.Scalars) values.Scalars[k] = v;
                export.Materials.Clear();
                for (var slot = 0; slot < slots; slot++)
                {
                    if (Material(mi, slot) is not { } material) continue;
                    var hasValues = values.Textures.Count + values.Scalars.Count > 0;
                    export.Materials.Add(!hasValues && part.FaceRig is null
                        ? material with { Slot = slot }
                        : new MaterialPorterMaterial(material with { Slot = slot })
                        {
                            MPValues = hasValues ? values : null, MPFaceRig = part.FaceRig,
                            Hash = hasValues ? HashCode.Combine(material.Hash, values.Key()) : material.Hash,
                        });
                }
            }
            exports.Add(export);
        }
        return exports;
    }

    /// <summary>A LEGO creature: the schema's skeletal meshes as parts (first is the body) with the schema's textures (colour LUT) per material, else its one skeletal mesh with override materials.</summary>
    public List<ExportMesh> MaterialPorterCreature(UObject item)
    {
        var meshes = Figures.BakedMeshes(FileProvider, item);
        var single = false;
        if (meshes.Count == 0 && item.GetOrDefault<USkeletalMesh?>("SkeletalMesh") is { } mesh)
        {
            meshes = [mesh];
            single = true;
        }
        var parts = meshes.Select(m => Mesh<ExportPart>(m)).OfType<ExportPart>().ToList();
        for (var i = 0; i < parts.Count; i++) parts[i].Type = i == 0 ? EFortCustomPartType.Body : EFortCustomPartType.MiscOrTail;
        if (single && parts.Count == 1)
        {
            var overrides = item.GetOrDefault("OverrideMaterials", Array.Empty<FStructFallback>());
            for (var slot = 0; slot < overrides.Length; slot++)
                if (overrides[slot].GetOrDefault<UMaterialInterface?>("Material") is { } mi && Material(mi, slot) is { } material)
                    parts[0].OverrideMaterials.Add(material with { Slot = slot });
        }
        var textures = Figures.SchemaTextures(FileProvider, item);
        Log.Information("[Material Porter] creature {Item}: {Meshes}, textures {Textures}", item.Name,
            string.Join(", ", parts.Select(p => p.Name)), string.Join(", ", textures.Select(kv => $"{kv.Key}={kv.Value}")));
        if (textures.Count == 0) return parts.Cast<ExportMesh>().ToList();
        var values = new ParamSet { Label = item.Name };
        foreach (var (param, texture) in textures) values.Textures[param] = texture;
        foreach (var part in parts)
            for (var i = 0; i < part.Materials.Count; i++)
                part.Materials[i] = new MaterialPorterMaterial(part.Materials[i])
                {
                    MPValues = values, Hash = HashCode.Combine(part.Materials[i].Hash, values.Key()),
                };
        return parts.Cast<ExportMesh>().ToList();
    }

    /// <summary>A cooked figure's face (M_Figure_RigDrivenFace instance): the picked expression with accents placed by the face rig for the picked mouth, plus accent positions for every mouth pose (for face-animating emotes).</summary>
    private void FigureFace(UObject item, List<ExportPart> parts, IReadOnlyDictionary<string, int> face)
    {
        var schema = Figures.Schema(item, FileProvider)?.GetPathName();
        string? rig = null;
        var rigRead = false;
        foreach (var part in parts)
            for (var i = 0; i < part.Materials.Count; i++)
            {
                var material = part.Materials[i];
                if (!material.BaseMaterialPath.Contains("RigDrivenFace", StringComparison.OrdinalIgnoreCase)) continue;
                if (!rigRead)
                {
                    rig = FigureRecipe.AccentRigAsync(FileProvider, schema).GetAwaiter().GetResult();
                    rigRead = true;
                }
                ParamSet? values = null;
                if (face.Count > 0)
                {
                    values = new ParamSet { Label = "expression" };
                    foreach (var (k, v) in FigureRecipe.FaceScalars(face)) values.Scalars[k] = v;
                    if (face.TryGetValue("Mouth", out var mouth))
                        foreach (var (k, v) in FigureRecipe.AccentScalarsAsync(FileProvider, schema, material.Path, mouth).GetAwaiter().GetResult())
                            values.Scalars[k] = v;
                }
                if (values is null && rig is null) continue;
                part.Materials[i] = new MaterialPorterMaterial(material)
                {
                    MPValues = values, MPFaceRig = rig,
                    Hash = values is null ? material.Hash : HashCode.Combine(material.Hash, values.Key()),
                };
            }
    }

    /// <summary>A car part's slots: a decal's material where it goes, Mutable's values on top of the materials they touch.</summary>
    private void CarMaterials(ExportMesh mesh, CarPlan plan, Dictionary<int, string>? overrides)
    {
        var slots = mesh.Materials.GroupBy(m => m.Slot).ToDictionary(g => g.Key, g => g.First());
        var changed = new HashSet<int>();
        foreach (var (slot, path) in overrides ?? [])
            if (LoadMaterialPorterObject(path) is UMaterialInterface mi && Material(mi, slot) is { } decal)
            {
                slots[slot] = decal;
                changed.Add(slot);
            }
        foreach (var (slot, material) in slots)
        {
            var tail = material.Path[(material.Path.LastIndexOf('/') + 1)..];
            if (plan.Params.TryGetValue(tail, out var values))
            {
                mesh.OverrideMaterials.Add(new MaterialPorterMaterial(material with { Slot = slot })
                {
                    MPValues = values,
                    Hash = HashCode.Combine(material.Hash, values.Key()),
                });
            }
            else if (changed.Contains(slot)) mesh.OverrideMaterials.Add(material with { Slot = slot });
        }
    }

    /// <summary>A UE world matrix (row vectors) as FP's location, rotation and scale; a mirror goes into X scale.</summary>
    private static void SetMaterialPorterTransform(ExportObject export, Matrix4x4 world)
    {
        (export.Location, export.Rotation, export.Scale) = MaterialPorterTransform(world);
    }

    private static (FVector Location, FRotator Rotation, FVector Scale) MaterialPorterTransform(Matrix4x4 world)
    {
        var mirrored = world.GetDeterminant() < 0;
        if (mirrored) world = Matrix4x4.CreateScale(-1, 1, 1) * world;
        if (!Matrix4x4.Decompose(world, out var scale, out var rotation, out var translation))
        {
            scale = Vector3.One;
            rotation = Quaternion.Identity;
            translation = world.Translation;
        }
        if (mirrored) scale.X = -scale.X;
        return (new FVector(translation.X, translation.Y, translation.Z), new FQuat(rotation.X, rotation.Y, rotation.Z, rotation.W).Rotator(),
                new FVector(scale.X, scale.Y, scale.Z));
    }

    /// <summary>An object by its path, also one nested in a level ("/Map.Map:PersistentLevel.Actor.Component.WaterInfoMesh_0").</summary>
    private UObject? LoadMaterialPorterObject(string path)
    {
        try
        {
            if (!path.Contains(':')) return FileProvider.TryLoadPackageObject(path, out var obj) ? obj : null;
            var slash = path.LastIndexOf('/');
            var package = FileProvider.LoadPackage(path[..path.IndexOf('.', slash)]);
            return package.GetExports().FirstOrDefault(e => e.GetPathName() == path);
        }
        catch (Exception e)
        {
            Log.Warning("[Material Porter] {Path}: {Message}", path, e.Message);
            return null;
        }
    }
}
