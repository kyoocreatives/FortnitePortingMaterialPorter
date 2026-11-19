using System;
using System.Collections.Concurrent;
using System.Collections.Generic;
using System.Threading.Tasks;

namespace FortnitePorting.Exporting.MaterialPorter;

/// <summary>
/// The files exports are writing right now. Map cells export side by side and share textures and meshes: an export
/// that needs a file another one is writing waits for that write instead of reading it half written or skipping it.
/// </summary>
public static class FileWrites
{
    static readonly ConcurrentDictionary<string, Task> Writing = new(StringComparer.OrdinalIgnoreCase);

    /// <summary>The write in flight for this path, or null.</summary>
    public static Task? Pending(string path) => Writing.TryGetValue(path, out var task) && !task.IsCompleted ? task : null;

    /// <summary>Makes this task the path's writer; false when another write is in flight (added to waits instead).</summary>
    public static bool Claim(string path, Task task, List<Task> waits)
    {
        while (true)
        {
            if (Writing.TryAdd(path, task)) break;
            if (!Writing.TryGetValue(path, out var other)) continue;
            if (!other.IsCompleted)
            {
                waits.Add(other);
                return false;
            }
            if (Writing.TryUpdate(path, task, other)) break;
        }
        task.ContinueWith(_ => Writing.TryRemove(new KeyValuePair<string, Task>(path, task)), TaskScheduler.Default);
        return true;
    }
}
