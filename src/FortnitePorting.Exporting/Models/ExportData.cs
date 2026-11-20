using System;
using System.Collections.Generic;
using System.Threading;
using FortnitePorting.Exporting.Models;
using FortnitePorting.Exporting.Providers;
using FortnitePorting.Exporting.Types;
using Newtonsoft.Json;

namespace FortnitePorting.Exporting.Models;

public class ExportData
{
    public ExportDataMeta MetaData;
    public BaseExport[] Exports;
}

public class ExportDataMeta : IDisposable
{
    public string Version = string.Empty;
    public string AssetsRoot;
    public ExportSettings Settings = new();

    [JsonIgnore] public EExportLocation ExportLocation;
    [JsonIgnore] public string? CustomPath;
    [JsonIgnore] public string? ActorFilter;     // MP: Map page "Only actors named" (null: all)
    [JsonIgnore] public List<string>? MPLevels;     // MP: packages a world export reads in place of its level (an editor map's actors)
    [JsonIgnore] public Dictionary<string, string>? MPLayerOf;     // MP: of those, the ones a data layer adds -> its name
    [JsonIgnore] public Dictionary<string, string>? MPActorPackages;     // MP: actor name -> its package (attachments across actor packages)
    [JsonIgnore] public List<FortnitePorting.Exporting.MaterialPorter.TerrainArea>? MPTerrainAreas;     // MP: only landscape pieces touching these (null: all)
    [JsonIgnore] public EWorldFlags WorldFlags = EWorldFlags.Actors | EWorldFlags.WorldPartitionGrids | EWorldFlags.Landscape | EWorldFlags.InstancedFoliage | EWorldFlags.HLODs | EWorldFlags.Lights | EWorldFlags.Decals | EWorldFlags.Effects;
    [JsonIgnore] public IExportAssetProvider Provider = null!;

    private readonly CancellationTokenSource _cancellationSource = new();

    [JsonIgnore] public CancellationToken CancellationToken => _cancellationSource.Token;

    public event ExportProgressUpdate UpdateProgress;

    public virtual void OnUpdateProgress(string name, int current, int total)
    {
        UpdateProgress?.Invoke(name, current, total);
    }

    public void Cancel() => _cancellationSource.Cancel();

    public void Dispose() => _cancellationSource.Dispose();
}

public delegate void ExportProgressUpdate(string name, int current, int total);

public static class ExportLocationExtensions
{
    extension(EExportLocation exportLocation)
    {
        public bool IsFolder => exportLocation is EExportLocation.AssetsFolder or EExportLocation.CustomFolder;
    }
}
