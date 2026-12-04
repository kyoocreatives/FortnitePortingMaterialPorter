using System;
using System.Diagnostics;
using System.Runtime;
using System.Threading;
using Serilog;

namespace FortnitePorting.Exporting.MaterialPorter;

/// <summary>
/// After an export the GC keeps the heap it grew to (2-3 GB over the idle app) until it next needs memory, which an idle
/// app never does. Once nothing has been exported or asked for a while, one aggressive collection hands it back.
/// </summary>
public static class IdleTrim
{
    static readonly TimeSpan Quiet = TimeSpan.FromSeconds(20);
    static readonly Timer Timer = new(_ => Trim(), null, Timeout.Infinite, Timeout.Infinite);
    static int _exporting;
    static int _pending;     // 1: an export ended since the last trim

    /// <summary>Exports running now and whether a trim waits (fork-mem).</summary>
    public static (int Exporting, bool Pending) State => (Volatile.Read(ref _exporting), Volatile.Read(ref _pending) == 1);

    /// <summary>An export running; disposing it ends it.</summary>
    public static IDisposable Exporting()
    {
        Interlocked.Increment(ref _exporting);
        return new Running();
    }

    /// <summary>Exports running now: a cache kept only while exports run reads this.</summary>
    public static bool IsExporting => Volatile.Read(ref _exporting) > 0;

    /// <summary>Raised when exports stopped and memory is given back: drop what was kept for them.</summary>
    public static event Action? Trimming;

    /// <summary>Some other work for Blender: the trim waits until it has been quiet for a while.</summary>
    public static void Touch()
    {
        if (Volatile.Read(ref _pending) == 1) Timer.Change(Quiet, Timeout.InfiniteTimeSpan);
    }

    sealed class Running : IDisposable
    {
        int _ended;

        public void Dispose()
        {
            if (Interlocked.Exchange(ref _ended, 1) == 1) return;
            Interlocked.Decrement(ref _exporting);
            Volatile.Write(ref _pending, 1);
            Timer.Change(Quiet, Timeout.InfiniteTimeSpan);
        }
    }

    static void Trim()
    {
        if (Volatile.Read(ref _exporting) > 0) return;     // its end starts the wait again
        if (Interlocked.Exchange(ref _pending, 0) == 0) return;
        Trimming?.Invoke();
        var before = PrivateBytes();
        var watch = Stopwatch.StartNew();
        GCSettings.LargeObjectHeapCompactionMode = GCLargeObjectHeapCompactionMode.CompactOnce;
        GC.Collect(GC.MaxGeneration, GCCollectionMode.Aggressive, blocking: true, compacting: true);
        var after = PrivateBytes();
        Log.Information("[Material Porter] memory after exports given back: {Before} -> {After} MB in {Ms} ms",
            before >> 20, after >> 20, watch.ElapsedMilliseconds);
    }

    static long PrivateBytes()
    {
        using var process = Process.GetCurrentProcess();
        return process.PrivateMemorySize64;
    }
}
