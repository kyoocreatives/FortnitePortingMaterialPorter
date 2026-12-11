using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Threading.Tasks;
using CUE4Parse.FileProvider;
using CUE4Parse.UE4.Objects.GameplayTags;
using CUE4Parse.UE4.Objects.UObject;

namespace FortnitePorting.Exporting.MaterialPorter;

/// <summary>
/// GameplayCue tags to the notify classes that play them, as the game's cue manager finds them: each notify's class default
/// object names its tag. Read from every GC_/GCN_/GCNL_ blueprint once per build and kept in a file.
/// </summary>
public static class CueNotifies
{
    private static ConcurrentDictionary<string, List<string>> _byTag = new(StringComparer.OrdinalIgnoreCase);

    /// <summary>A tag's notifies: its own, else its nearest parent tag's (a notify for GameplayCue.A plays for GameplayCue.A.B).</summary>
    public static IReadOnlyList<string> Resolve(string tag)
    {
        for (var t = tag; t.Contains('.'); t = t[..t.LastIndexOf('.')])
            if (_byTag.TryGetValue(t, out var notifies)) return notifies;
        return [];
    }

    /// <summary>Reads the notifies (packages: their blueprints' package paths), or recalls them from the file kept for this key.</summary>
    public static async Task Build(IFileProvider provider, IReadOnlyCollection<string> packages, string file, string key)
    {
        if (Recall(file, key)) return;
        var byTag = new ConcurrentDictionary<string, List<string>>(StringComparer.OrdinalIgnoreCase);
        await Parallel.ForEachAsync(packages, new ParallelOptions { MaxDegreeOfParallelism = Math.Max(2, Environment.ProcessorCount / 2) }, (package, _) =>
        {
            var name = package[(package.LastIndexOf('/') + 1)..];
            try
            {
                if (provider.TryLoadPackageObject($"{package}.Default__{name}_C", out var defaults)
                    && (defaults.GetOrDefault<FGameplayTag?>("GameplayCueTag")?.TagName.Text ?? defaults.GetOrDefault<FName>("GameplayCueName").Text) is { Length: > 0 } tag
                    && tag != "None")
                {
                    var list = byTag.GetOrAdd(tag, _ => []);
                    lock (list) list.Add($"{package}.{name}_C");
                }
            }
            catch (Exception e)
            {
                Failures.Note("cue notifies", package, e);
            }
            return ValueTask.CompletedTask;
        });
        _byTag = byTag;
        Save(file, key);
        Serilog.Log.Information("[Material Porter] cue notifies: {Tags} tag(s) from {Count} blueprint(s)", byTag.Count, packages.Count);
    }

    // the file: the key, then "tag<TAB>notify class path" per notify
    private static void Save(string file, string key)
    {
        try
        {
            using var writer = new StreamWriter(file);
            writer.WriteLine(key);
            foreach (var (tag, notifies) in _byTag)
                foreach (var notify in notifies)
                    writer.WriteLine($"{tag}\t{notify}");
        }
        catch (Exception e)
        {
            Serilog.Log.Warning("[Material Porter] cue notifies not saved: {Error}", e.Message);
        }
    }

    private static bool Recall(string file, string key)
    {
        try
        {
            if (!File.Exists(file)) return false;
            using var reader = new StreamReader(file);
            if (reader.ReadLine() != key) return false;
            var byTag = new ConcurrentDictionary<string, List<string>>(StringComparer.OrdinalIgnoreCase);
            while (reader.ReadLine() is { } line)
                if (line.Split('\t') is [var tag, var path])
                    byTag.GetOrAdd(tag, _ => []).Add(path);
            _byTag = byTag;
            return true;
        }
        catch (Exception e)
        {
            Serilog.Log.Warning("[Material Porter] cue notifies unreadable, read again: {Error}", e.Message);
            return false;
        }
    }
}
