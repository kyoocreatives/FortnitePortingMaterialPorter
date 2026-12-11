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
    static readonly TimeSpan KeepCaches = TimeSpan.FromMinutes(3);
    static readonly Timer Timer = new(_ => Trim(), null, Timeout.Infinite, Timeout.Infinite);
    static readonly Timer CacheTimer = new(_ => DropCaches(), null, Timeout.Infinite, Timeout.Infinite);
    static int _exporting;
    static int _pending;     // 1: an export ended since the last trim

    /// <summary>Exports running now and whether a trim waits (fork-mem).</summary>
    public static (int Exporting, bool Pending) State => (Volatile.Read(ref _exporting), Volatile.Read(ref _pending) == 1);

    /// <summary>An export running; disposing it ends it.</summary>
    public static IDisposable Exporting()
    {
        // export code mutates loaded objects (blueprint templates): a new batch of exports starts from fresh packages
        if (Interlocked.Increment(ref _exporting) == 1) Trimming?.Invoke();
        return new Running();
    }

    /// <summary>Exports running now: a cache kept only while exports run reads this.</summary>
    public static bool IsExporting => Volatile.Read(ref _exporting) > 0;

    static int _reading;

    /// <summary>Other long reads of many packages (a map's picture drawn): the export caches kept while they run, without
    /// starting a batch of exports (which drops them).</summary>
    public static IDisposable Reading()
    {
        Interlocked.Increment(ref _reading);
        return new Read();
    }

    /// <summary>Exports or reads running now: packages are kept.</summary>
    public static bool KeepsPackages => IsExporting || Volatile.Read(ref _reading) > 0;

    sealed class Read : IDisposable
    {
        int _ended;

        public void Dispose()
        {
            if (Interlocked.Exchange(ref _ended, 1) == 1) return;
            Interlocked.Decrement(ref _reading);
            CacheTimer.Change(KeepCaches, Timeout.InfiniteTimeSpan);
        }
    }

    /// <summary>Raised when a batch of exports starts and a few minutes after the last one: drop what was kept for exports.</summary>
    public static event Action? Trimming;

    /// <summary>Some other work for Blender: the trim waits until it has been quiet for a while, and caches it filled
    /// drop a few minutes after.</summary>
    public static void Touch()
    {
        if (Volatile.Read(ref _pending) == 1) Timer.Change(Quiet, Timeout.InfiniteTimeSpan);
        CacheTimer.Change(KeepCaches, Timeout.InfiniteTimeSpan);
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
            CacheTimer.Change(KeepCaches, Timeout.InfiniteTimeSpan);
        }
    }

    static void Trim()
    {
        if (Volatile.Read(ref _exporting) > 0) return;     // its end starts the wait again
        if (Interlocked.Exchange(ref _pending, 0) == 0) return;
        Collect("memory after exports given back");
    }

    static void DropCaches()
    {
        if (KeepsPackages || Trimming is null) return;     // its end starts the wait again
        Trimming.Invoke();
        Collect("export caches dropped");
    }

    static void Collect(string what)
    {
        var before = PrivateBytes();
        var watch = Stopwatch.StartNew();
        GCSettings.LargeObjectHeapCompactionMode = GCLargeObjectHeapCompactionMode.CompactOnce;
        GC.Collect(GC.MaxGeneration, GCCollectionMode.Aggressive, blocking: true, compacting: true);
        var after = PrivateBytes();
        Log.Information("[Material Porter] {What}: {Before} -> {After} MB in {Ms} ms", what,
            before >> 20, after >> 20, watch.ElapsedMilliseconds);
    }

    static long PrivateBytes()
    {
        using var process = Process.GetCurrentProcess();
        return process.PrivateMemorySize64;
    }
}
