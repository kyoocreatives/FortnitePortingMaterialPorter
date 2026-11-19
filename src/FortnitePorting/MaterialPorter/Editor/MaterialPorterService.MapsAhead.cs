using System;
using System.Collections.Concurrent;
using System.Collections.Specialized;
using System.Linq;
using System.Threading;
using System.Threading.Tasks;

namespace FortnitePorting.MaterialPorter;

// The Map tab sends its cells one at a time and imports each before asking for the next. With next=, the cells after
// this one start exporting now, side by side, so they are ready (textures converted) while Blender imports this one.
public partial class MaterialPorterService
{
    // an export walks its levels on about one core: three cells at once keep the peak memory reasonable
    private static readonly SemaphoreSlim CellGate = new(3, 3);
    private const int MostAhead = 2;
    private static readonly TimeSpan AheadKept = TimeSpan.FromMinutes(15);     // a Blender that went away never asks

    private record CellAhead(string Run, DateTime Started, Task<object?> Export);

    private static readonly ConcurrentDictionary<string, CellAhead> CellsAhead = new();

    // the same cell with the same options: everything the Map tab sends but the queue's own fields
    private static string CellKey(NameValueCollection query, string cell) =>
        string.Join('\n', query["id"], cell, query["flags"], query["filter"], query["layers"], query["settings"], query["run"]);

    private static Task<object?>? ClaimCellAhead(NameValueCollection query)
    {
        if (query["main"] == "1" || query["terrain"] is not null || string.IsNullOrEmpty(query["cells"])) return null;
        return CellsAhead.TryRemove(CellKey(query, query["cells"]!), out var ahead) ? ahead.Export : null;
    }

    private static void StartCellsAhead(NameValueCollection query)
    {
        foreach (var key in CellsAhead.Where(e => DateTime.UtcNow - e.Value.Started > AheadKept).Select(e => e.Key).ToList())
            CellsAhead.TryRemove(key, out _);
        var run = query["run"] ?? "";
        foreach (var cell in (query["next"] ?? "").Split(';', StringSplitOptions.RemoveEmptyEntries).Take(MostAhead))
        {
            var key = CellKey(query, cell);
            if (CellsAhead.ContainsKey(key)) continue;
            var ahead = new NameValueCollection(query) { ["cells"] = cell };
            ahead.Remove("next");
            ahead.Remove("main");
            ahead.Remove("terrain");
            // started only once listed: two requests racing for the key export the cell once
            var export = new Task<Task<object?>>(() => ExportCellAsync(ahead));
            if (!CellsAhead.TryAdd(key, new CellAhead(run, DateTime.UtcNow, export.Unwrap()))) continue;
            export.Start(TaskScheduler.Default);
            StatusLog.Instance.Write($"Map cell {cell}: exporting ahead");
        }
    }

    // Cancel: the run's cells exported ahead are dropped (their exports stop through the run's cancel)
    private static void DropCellsAhead(string? run)
    {
        foreach (var key in CellsAhead.Where(e => string.IsNullOrEmpty(run) || e.Value.Run == run).Select(e => e.Key).ToList())
            CellsAhead.TryRemove(key, out _);
    }
}
