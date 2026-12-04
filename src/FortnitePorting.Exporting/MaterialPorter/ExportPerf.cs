using System;
using System.Collections.Concurrent;
using System.Diagnostics;
using System.Linq;

namespace FortnitePorting.Exporting.MaterialPorter;

/// <summary>Summed time per export stage across threads (texture decode, PNG encode, mesh build...), read by the
/// Debug "fork-perf" route to find where an export's time goes.</summary>
public static class ExportPerf
{
    static readonly ConcurrentDictionary<string, long[]> Stages = new();

    public readonly struct Scope(string stage) : IDisposable
    {
        readonly long _started = Stopwatch.GetTimestamp();

        public void Dispose()
        {
            var sums = Stages.GetOrAdd(stage, _ => new long[2]);
            System.Threading.Interlocked.Add(ref sums[0], Stopwatch.GetTimestamp() - _started);
            System.Threading.Interlocked.Increment(ref sums[1]);
        }
    }

    public static Scope Stage(string stage) => new(stage);

    /// <summary>A count with no time (cache hits, misses).</summary>
    public static void Count(string what) => System.Threading.Interlocked.Increment(ref Stages.GetOrAdd(what, _ => new long[2])[1]);

    /// <summary>Stage -> (seconds summed over threads, count); `reset` starts the next measure from zero.</summary>
    public static object Snapshot(bool reset)
    {
        var result = Stages.OrderBy(p => p.Key).ToDictionary(p => p.Key,
            p => new { seconds = Math.Round((double) p.Value[0] / Stopwatch.Frequency, 3), count = p.Value[1] });
        if (reset) Stages.Clear();
        return result;
    }
}
