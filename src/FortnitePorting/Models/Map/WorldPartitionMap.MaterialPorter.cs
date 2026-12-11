using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;
using Avalonia;
using Avalonia.Media.Imaging;
using Avalonia.Platform;
using Avalonia.Threading;
using CommunityToolkit.Mvvm.ComponentModel;
using CUE4Parse.FileProvider.Objects;
using CUE4Parse.UE4.Objects.Core.Math;
using CUE4Parse.UE4.Objects.Engine;
using CUE4Parse.Utils;
using FortnitePorting.Exporting.MaterialPorter;
using FortnitePorting.MaterialPorter;
using Serilog;

namespace FortnitePorting.Models.Map;

/// <summary>A map without a minimap of its own (a UEFN island, or a mode whose listed minimap is another map's) shows a picture drawn from its levels.</summary>
// The picture (MapPreview) has the map's cells laid over it where they are. Kept on disk; drawn the first time the map is opened.
public partial class WorldPartitionMap
{
    [ObservableProperty, NotifyPropertyChangedFor(nameof(NoPreview))] private string _previewStatus = string.Empty;
    /// <summary>Only actors whose name holds this are exported (empty: all): a map's roads alone ("Spline"), its terrain and roads ("Landscape").</summary>
    [ObservableProperty] private string _actorFilter = string.Empty;
    // hidden actors too, in the import's Hidden collection (devices and editor-only ones never)
    [ObservableProperty] private bool _worldFlagsHidden;
    // data layers a map can add (a project map's events, which start unloaded): ticked ones export, each in its collection
    public System.Collections.ObjectModel.ObservableCollection<MapLayerToggle> MPLayers { get; } = [];
    [ObservableProperty] private bool _hasMPLayers;
    [ObservableProperty, NotifyPropertyChangedFor(nameof(NoPreview))] private bool _isDrawingPreview;

    public bool NoPreview => MapBitmap is null && !IsDrawingPreview && !_drawnPreview;

    /// <summary>An export meta with the Map page's toggles and actor filter, as Export sets them.</summary>
    protected Exporting.Models.ExportDataMeta WorldExportMeta()
    {
        var meta = AppSettings.ExportSettings.CreateExportMeta(MapVM.ExportLocation);
        meta.WorldFlags = 0;
        if (WorldFlagsActors) meta.WorldFlags |= EWorldFlags.Actors;
        if (WorldFlagsInstancedFoliage) meta.WorldFlags |= EWorldFlags.InstancedFoliage;
        if (WorldFlagsLandscape) meta.WorldFlags |= EWorldFlags.Landscape;
        if (WorldFlagsHLODs) meta.WorldFlags |= EWorldFlags.HLODs;
        if (WorldFlagsLights) meta.WorldFlags |= EWorldFlags.Lights;
        if (WorldFlagsDecals) meta.WorldFlags |= EWorldFlags.Decals;
        if (WorldFlagsEffects) meta.WorldFlags |= EWorldFlags.Effects;
        if (WorldFlagsHidden) meta.WorldFlags |= EWorldFlags.Hidden;
        meta.ActorFilter = string.IsNullOrWhiteSpace(ActorFilter) ? null : ActorFilter.Trim();
        return meta;
    }

    private bool _drawnPreview;
    public bool DrawnPreview => _drawnPreview;
    private CancellationTokenSource? _previewCancel;
    public bool SnapCells;      // cells on the grid's true squares, not FP's hand-placed snapping
    private static readonly SemaphoreSlim Drawing = new(1, 1);     // one map drawn at a time; the others wait

    partial void OnMapBitmapChanged(Bitmap? value) => OnPropertyChanged(nameof(NoPreview));

    private string PreviewFolder => Path.Combine(MapsFolder.FullName, MapInfo.MapPath.SubstringAfterLast("/"));

    // Whether this map's picture is drawn (none, or another map's): before its cells are placed.
    private async Task<bool> NeedsDrawnPreviewAsync()
    {
        // a past island's picture kept with the app (the game only ships the current one's). FP's offsets put the ground
        // on it, but a cell draws at its corner: half a cell more puts cells and POIs on their ground, as GameMaps does.
        var kept = new Uri($"avares://FortnitePorting/Assets/MaterialPorter/Maps/{MapInfo.MapPath.SubstringAfterLast('/')}.jpg");
        if (AssetLoader.Exists(kept))
        {
            using (var stream = AssetLoader.Open(kept)) MapBitmap = new Bitmap(stream);
            MaskBitmap = White();
            if (!SnapCells)
            {
                SnapCells = true;
                var half = (int) Math.Round(MapInfo.Scale * MapInfo.MinGridDistance / 2);
                MapInfo.XOffset += half;
                MapInfo.YOffset += half;
            }
            return false;
        }
        if (MapBitmap is not null && !await MapPreview.IsAnotherMapsAsync(UEParse.Provider, MapInfo.MinimapPath, MapInfo.MapPath))
            return false;
        if (MapBitmap is not null)
            Log.Information("[Material Porter] {Map}: its minimap {Minimap} is another map's: drawing one", MapInfo.Name, MapInfo.MinimapPath);
        MapBitmap = null;
        _drawnPreview = true;
        return true;
    }

    // A cell's corner, on the cell size's grid (FP's snapping sends a negative one to the next).
    private FVector SnapCell(FVector center)
    {
        double size = MapInfo.MinGridDistance;
        return new FVector((float) (Math.Floor(center.X / size) * size), (float) (Math.Floor(center.Y / size) * size), 0);
    }

    /// <summary>Terrain Under Cells: picked cells bring the landscape pieces under them, from wherever those are kept.</summary>
    [ObservableProperty] private bool _terrainUnderCells;

    // one or the other: the whole terrain already holds what's under the cells
    partial void OnTerrainUnderCellsChanged(bool value) { if (value) IncludeMainLevel = false; }
    partial void OnIncludeMainLevelChanged(bool value) { if (value) TerrainUnderCells = false; }

    /// <summary>Terrain Under Cells with no other flag on: the cells' own levels have nothing to add.</summary>
    protected bool TerrainOnly => TerrainUnderCells && !(WorldFlagsActors || WorldFlagsHLODs || WorldFlagsLights || WorldFlagsDecals || WorldFlagsEffects);

    protected List<TerrainArea> PickedAreas() => Grids.Where(g => g.IsSelected).Select(g => g.Area).ToList();

    /// <summary>The worlds that hold terrain for these levels: the map's own, and those with a landscape piece of their own.</summary>
    public async Task<List<UWorld>> TerrainWorldsAsync(IEnumerable<string> levels)
    {
        var worlds = new List<UWorld>();
        if (await UEParse.Provider.SafeLoadPackageObjectAsync<UWorld>(MapInfo.MapPath) is { } own) worlds.Add(own);
        foreach (var path in levels)
        {
            if (await UEParse.Provider.SafeLoadPackageObjectAsync<UWorld>(path) is not { } world
                || await world.PersistentLevel.LoadAsync<ULevel>() is not { } level) continue;
            if (level.Actors.Any(a => a?.ResolvedObject?.Class?.Name.Text is "LandscapeStreamingProxy" or "LandscapeProxy")) worlds.Add(world);
        }
        return worlds;
    }

    // The terrain under the picked cells, before the cells: its flags and areas for this step only.
    private async Task<bool> ExportCellTerrain()
    {
        if (!TerrainUnderCells || _exportMeta is not { } meta) return true;
        var flags = meta.WorldFlags;
        meta.WorldFlags = EWorldFlags.Landscape;
        meta.MPTerrainAreas = PickedAreas();
        try
        {
            var done = true;
            foreach (var world in await TerrainWorldsAsync(SelectedMaps.Select(m => m.Path)))
                done &= await Exporter.Export(world, EExportType.World, meta);
            return done;
        }
        finally
        {
            meta.WorldFlags = flags;
            meta.MPTerrainAreas = null;
        }
    }

    // The levels to read: the map, its streamed cells (an island's beside it).
    protected virtual List<string> PreviewLevels()
    {
        var levels = new List<string> { MapInfo.MapPath };
        var cells = Grids.SelectMany(g => g.Maps).Select(m => m.Path).Distinct(StringComparer.OrdinalIgnoreCase).ToList();
        if (cells.Count == 0)
        {
            var prefix = UEParse.Provider.FixPath(MapInfo.MapPath + ".umap");
            prefix = prefix[..prefix.LastIndexOf('.')] + "/_Generated_/";
            cells = UEParse.Provider.Files.Keys.Where(k => k.StartsWith(prefix, StringComparison.OrdinalIgnoreCase)
                                                           && k.EndsWith(".umap", StringComparison.OrdinalIgnoreCase)).ToList();
        }
        levels.AddRange(cells.Where(c => !c.Contains("HLOD", StringComparison.OrdinalIgnoreCase)).OrderBy(c => c, StringComparer.OrdinalIgnoreCase));
        return levels;
    }

    /// <summary>Listed without reading its world (a UEFN project's: its cells come from its actors when it's opened).</summary>
    protected async Task LoadUnreadAsync()
    {
        Grids = [];
        await NeedsDrawnPreviewAsync();
        WorldName = MapInfo.MapPath.SubstringAfterLast("/");
        Directory.CreateDirectory(ExportPath);
        DataLoaded = true;
    }

    // The world and its level, read off the UI thread (an uncooked map resolves its imports as it's read)
    private async Task EnsureLevelAsync()
    {
        if (_level is not null) return;
        await Task.Run(async () =>
        {
            _world = await UEParse.Provider.SafeLoadPackageObjectAsync<UWorld>(MapInfo.MapPath);
            _level = await _world.PersistentLevel.LoadAsync<ULevel>();
        });
    }

    // Every map's streaming objects from one walk of the provider's files (0.75 s, off the UI thread), walked again when they change
    private static (object Files, int Count, List<KeyValuePair<string, GameFile>> Found)? _streamingObjects;

    private static async Task<IEnumerable<KeyValuePair<string, GameFile>>> StreamingObjectFilesAsync(string worldName)
    {
        var files = UEParse.Provider.Files;
        if (_streamingObjects is not { } kept || !ReferenceEquals(kept.Files, files) || kept.Count != files.Count)
            _streamingObjects = kept = (files, files.Count, await Task.Run(() =>
                files.Where(kvp => kvp.Key.Contains("/_Generated_/StreamingObject", StringComparison.OrdinalIgnoreCase)).ToList()));
        return kept.Found.Where(kvp => kvp.Key.Contains($"{worldName}/_Generated_/StreamingObject", StringComparison.OrdinalIgnoreCase));
    }

    // The kept picture is this one's while the map file and its level count are the same
    protected virtual string PreviewKey(List<string> levels) => MapPreview.Key(UEParse.Provider, MapInfo.MapPath, levels.Count);

    // After Load: the kept picture, if it's this build's (a 2048 px PNG read off the UI thread).
    private async Task ShowKeptPreviewAsync()
    {
        var key = PreviewKey(PreviewLevels());
        if (await Task.Run(() => MapPreview.Cached(PreviewFolder, key)) is { } kept)
            Show(kept);
    }

    /// <summary>Called when the map is opened: draws its picture if it has none yet (one map at a time, in opening order).</summary>
    public virtual void EnsurePreview()
    {
        if (!_drawnPreview || MapBitmap is not null || IsDrawingPreview) return;
        var cancel = _previewCancel = new CancellationTokenSource();
        IsDrawingPreview = true;
        PreviewStatus = "Waiting for another map's drawing...";
        Log.Information("[Material Porter] {Map}: drawing its map", MapInfo.Name);
        var levels = PreviewLevels();
        var key = PreviewKey(levels);
        _ = Task.Run(async () =>
        {
            var entered = false;
            try
            {
                // a project map's kept picture is only known once its actors are read (ShowKeptPreviewAsync can't find it)
                var picture = MapPreview.Cached(PreviewFolder, key);
                if (picture is null)
                {
                    await Drawing.WaitAsync(cancel.Token);
                    entered = true;
                    Dispatcher.UIThread.Post(() => PreviewStatus = "Drawing a map...");
                    picture = await MapPreview.DrawAsync(UEParse.Provider, MapInfo.MapPath, levels, PreviewFolder, key,
                        (shown, status) => Dispatcher.UIThread.Post(() =>
                        {
                            if (cancel.IsCancellationRequested) return;
                            if (shown is not null) Show(shown);
                            PreviewStatus = status;
                        }), cancel.Token);
                }
                Dispatcher.UIThread.Post(() =>
                {
                    if (picture is not null) Show(picture);
                    PreviewStatus = picture is null ? "Nothing to draw a map from" : string.Empty;
                });
            }
            catch (OperationCanceledException)
            {
                Dispatcher.UIThread.Post(() => PreviewStatus = string.Empty);
            }
            catch (Exception e)
            {
                Log.Error(e, "[Material Porter] {Map}: map preview failed", MapInfo.Name);
                Dispatcher.UIThread.Post(() => PreviewStatus = "The map couldn't be drawn");
            }
            finally
            {
                if (entered) Drawing.Release();
                Dispatcher.UIThread.Post(() => IsDrawingPreview = false);
            }
        });
    }

    private void CancelPreview()
    {
        if (IsDrawingPreview) _previewCancel?.Cancel();
    }

    // Shows a drawn picture with its cells placed over it: no rotation, with the scale and offsets that put a cell's square
    // on the ground it covers (FP centres each square at half its margin, so everything is at half scale).
    private void Show(MapPreview.Picture picture)
    {
        var bitmap = new WriteableBitmap(new PixelSize(MapPreview.Size, MapPreview.Size), new Vector(96, 96), PixelFormat.Rgba8888, AlphaFormat.Unpremul);
        using (var buffer = bitmap.Lock())
            System.Runtime.InteropServices.Marshal.Copy(picture.Rgba, 0, buffer.Address, picture.Rgba.Length);
        MaskBitmap ??= White();
        var area = picture.Area;
        var s = 2 * area.K;
        var g = (double) MapInfo.MinGridDistance;
        MapInfo.RotateGrid = false;
        MapInfo.Scale = (float) s;
        MapInfo.XOffset = (int) Math.Round(s * (g / 2 - area.CenterX));
        MapInfo.YOffset = (int) Math.Round(s * (g / 2 - area.CenterY));
        foreach (var grid in Grids) grid.Place(grid.OriginalPosition, (int) Math.Round(g * area.K));
        var old = MapBitmap;
        MapBitmap = bitmap;
        if (!ReferenceEquals(old, bitmap)) old?.Dispose();
    }

    private static Bitmap White()
    {
        var white = new WriteableBitmap(new PixelSize(1, 1), new Vector(96, 96), PixelFormat.Rgba8888, AlphaFormat.Unpremul);
        using var buffer = white.Lock();
        System.Runtime.InteropServices.Marshal.Copy(new byte[] { 255, 255, 255, 255 }, 0, buffer.Address, 4);
        return white;
    }
}

public partial class WorldPartitionGrid
{
    /// <summary>The ground under the cell's square on the page: a cell sits at its corner.</summary>
    public TerrainArea Area => new(OriginalPosition.X, OriginalPosition.Y, OriginalPosition.X + MapInfo.MinGridDistance, OriginalPosition.Y + MapInfo.MinGridDistance);

    /// <summary>Places the cells again over a drawn map (its scale and offsets just changed).</summary>
    public void Place(FVector position, int cellSize)
    {
        Position = position;
        CellSize = cellSize;
        OnPropertyChanged(nameof(OffsetMargin));
    }
}

/// <summary>A data layer on the Map page's flags menu: exported when ticked.</summary>
public partial class MapLayerToggle(string name) : ObservableObject
{
    public string Name { get; } = name;
    public string Label => Name.Replace("_", "__");      // a menu header's first _ marks its access key
    [ObservableProperty] private bool _isChecked;
}
