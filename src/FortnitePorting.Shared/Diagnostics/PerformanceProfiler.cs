using System.Diagnostics;
using System.Globalization;
using System.Runtime.InteropServices;
using System.Text;
using Serilog;

namespace FortnitePorting.Shared.Diagnostics;

/// <summary>
/// Opt-in timing and memory measurements for loading and exporting.
/// A session covers one user-visible operation and writes one report when disposed.
/// Phases run one after another and split the elapsed time of the session.
/// Steps are small units of work that may overlap across threads, so their times are cumulative.
/// </summary>
public static class PerformanceProfiler
{
    // flows into tasks started by the session, which keeps concurrent sessions separate
    private static readonly AsyncLocal<PerformanceSession?> AmbientSession = new();

    public static bool IsEnabled { get; set; }
    public static string OutputDirectory { get; set; } = Path.Combine(AppContext.BaseDirectory, "Performance");
    public static string ApplicationVersion { get; set; } = string.Empty;

    private static PerformanceSession? Current =>
        IsEnabled && AmbientSession.Value is { IsClosed: false } session ? session : null;

    /// <summary>Returns null when disabled, or when already inside a session, which then receives the measurements.</summary>
    public static PerformanceSession? BeginSession(string name)
    {
        if (!IsEnabled || Current is not null) return null;

        var session = new PerformanceSession(name);
        AmbientSession.Value = session;
        return session;
    }

    public static PhaseScope Phase(string name) => new(Current, name);

    public static StepScope Step(string name, string item) => new(Current, name, item);

    public static T Measure<T>(string name, string item, Func<T> function)
    {
        using var step = Step(name, item);
        return function();
    }

    public static void Note(string label, string value) => Current?.AddNote(label, value);

    public readonly struct PhaseScope : IDisposable
    {
        private readonly PerformanceSession? _session;
        private readonly PerformanceSession.ActivePhase? _phase;

        internal PhaseScope(PerformanceSession? session, string name)
        {
            _session = session;
            _phase = session?.StartPhase(name);
        }

        public void Dispose()
        {
            if (_phase is not null) _session!.EndPhase(_phase);
        }
    }

    public readonly struct StepScope : IDisposable
    {
        private readonly PerformanceSession? _session;
        private readonly string _name;
        private readonly string _item;
        private readonly int _threadId;
        private readonly long _startAllocated;
        private readonly long _startTimestamp;

        internal StepScope(PerformanceSession? session, string name, string item)
        {
            _session = session;
            _name = name;
            _item = item;
            if (session is null) return;

            session.StartStep();
            _threadId = Environment.CurrentManagedThreadId;
            _startAllocated = GC.GetAllocatedBytesForCurrentThread();
            _startTimestamp = Stopwatch.GetTimestamp();
        }

        public void Dispose()
        {
            if (_session is null) return;

            var elapsed = Stopwatch.GetElapsedTime(_startTimestamp);

            // per-thread allocations mean nothing once an await resumed on another thread
            long? allocated = Environment.CurrentManagedThreadId == _threadId
                ? GC.GetAllocatedBytesForCurrentThread() - _startAllocated
                : null;

            _session.EndStep(_name, _item, elapsed, allocated);
        }
    }
}

public sealed class PerformanceSession : IDisposable
{
    private static readonly TimeSpan SampleInterval = TimeSpan.FromMilliseconds(100);
    private static readonly CultureInfo ReportCulture = CultureInfo.GetCultureInfo("fr-FR");

    private readonly Lock _lock = new();
    private readonly string _name;
    private readonly DateTime _startedAt = DateTime.Now;
    private readonly long _startTimestamp = Stopwatch.GetTimestamp();
    private readonly long _startAllocated = GC.GetTotalAllocatedBytes();
    private readonly TimeSpan _startPause = GC.GetTotalPauseDuration();
    private readonly long _startWorkingSet = Environment.WorkingSet;
    private readonly long _startManaged = GC.GetTotalMemory(false);
    private readonly Timer _sampler;

    private readonly List<ActivePhase> _activePhases = [];
    private readonly List<PhaseResult> _phases = [];
    private readonly List<StepResult> _steps = [];
    private readonly List<(string Label, string Value)> _notes = [];

    private long _peakWorkingSet;
    private long _peakManaged;
    private int _runningSteps;

    public bool IsClosed { get; private set; }

    internal PerformanceSession(string name)
    {
        _name = name;
        _peakWorkingSet = _startWorkingSet;
        _peakManaged = _startManaged;
        _sampler = new Timer(_ => Sample(), null, SampleInterval, SampleInterval);
    }

    public void AddNote(string label, string value)
    {
        lock (_lock)
        {
            if (!IsClosed) _notes.Add((label, value));
        }
    }

    internal ActivePhase StartPhase(string name)
    {
        var phase = new ActivePhase(name, Environment.WorkingSet);
        lock (_lock)
            _activePhases.Add(phase);

        return phase;
    }

    internal void EndPhase(ActivePhase phase)
    {
        var elapsed = Stopwatch.GetElapsedTime(phase.StartTimestamp);
        var allocated = GC.GetTotalAllocatedBytes() - phase.StartAllocated;
        Sample();

        lock (_lock)
        {
            if (IsClosed) return;

            _activePhases.Remove(phase);

            var result = _phases.Find(x => x.Name == phase.Name);
            if (result is null)
            {
                result = new PhaseResult(phase.Name);
                _phases.Add(result);
            }

            result.Count++;
            result.Elapsed += elapsed;
            result.Allocated += allocated;
            result.PeakWorkingSet = Math.Max(result.PeakWorkingSet, phase.PeakWorkingSet);
            result.EndWorkingSet = phase.LastWorkingSet;
        }
    }

    internal void StartStep()
    {
        lock (_lock)
            _runningSteps++;
    }

    internal void EndStep(string name, string item, TimeSpan elapsed, long? allocated)
    {
        lock (_lock)
        {
            if (IsClosed) return;

            _runningSteps--;

            var result = _steps.Find(x => x.Name == name);
            if (result is null)
            {
                result = new StepResult(name);
                _steps.Add(result);
            }

            result.Count++;
            result.Elapsed += elapsed;
            result.Items.Add(item);

            if (allocated is null) result.HasUnknownAllocations = true;
            else result.Allocated += allocated.Value;

            if (result.SlowestItem is null || elapsed > result.Slowest)
            {
                result.Slowest = elapsed;
                result.SlowestItem = item;
            }
        }
    }

    private void Sample()
    {
        var workingSet = Environment.WorkingSet;
        var managed = GC.GetTotalMemory(false);

        lock (_lock)
        {
            _peakWorkingSet = Math.Max(_peakWorkingSet, workingSet);
            _peakManaged = Math.Max(_peakManaged, managed);
            foreach (var phase in _activePhases)
            {
                phase.PeakWorkingSet = Math.Max(phase.PeakWorkingSet, workingSet);
                phase.LastWorkingSet = workingSet;
            }
        }
    }

    public void Dispose()
    {
        if (IsClosed) return;

        var elapsed = Stopwatch.GetElapsedTime(_startTimestamp);
        _sampler.Dispose();
        Sample();

        string report;
        lock (_lock)
        {
            IsClosed = true;
            report = BuildReport(elapsed);
        }

        try
        {
            Directory.CreateDirectory(PerformanceProfiler.OutputDirectory);
            var path = Path.Combine(PerformanceProfiler.OutputDirectory, $"{_startedAt:yyyy-MM-dd_HH-mm-ss-fff}_{FileNamePart()}.md");
            File.WriteAllText(path, report, new UTF8Encoding(encoderShouldEmitUTF8Identifier: true));
            Log.Information("Performance report written to {Path}", path);
        }
        catch (Exception e)
        {
            Log.Warning("Failed to write performance report: {Error}", e.ToString());
        }
    }

    private string FileNamePart()
    {
        var name = _name.ToLowerInvariant();
        foreach (var invalid in Path.GetInvalidFileNameChars())
            name = name.Replace(invalid, '-');

        return name.Replace(' ', '-');
    }

    private string BuildReport(TimeSpan elapsed)
    {
        var report = new StringBuilder();
        var gcInfo = GC.GetGCMemoryInfo();

        report.AppendLine($"# {_name}");
        report.AppendLine();
        AppendNote(report, "Date", _startedAt.ToString("dd/MM/yyyy HH:mm:ss", ReportCulture));
        AppendNote(report, "Version", PerformanceProfiler.ApplicationVersion);
        AppendNote(report, "Machine", $"{RuntimeInformation.OSDescription}, {Environment.ProcessorCount} threads, {Megabytes(gcInfo.TotalAvailableMemoryBytes)} Mo de mémoire");
        foreach (var (label, value) in _notes)
            AppendNote(report, label, value);

        if (_runningSteps > 0)
            AppendNote(report, "Attention", $"{_runningSteps} étape(s) encore en cours à la fin de la mesure, absente(s) des tableaux");

        report.AppendLine();
        report.AppendLine("## Total");
        report.AppendLine();
        report.AppendLine("| Mesure | Valeur |");
        report.AppendLine("| --- | ---: |");
        report.AppendLine($"| Temps total | {Seconds(elapsed)} s |");
        report.AppendLine($"| Mémoire de l'app au début | {Megabytes(_startWorkingSet)} Mo |");
        report.AppendLine($"| Mémoire de l'app au maximum | {Megabytes(_peakWorkingSet)} Mo |");
        report.AppendLine($"| Mémoire de l'app à la fin | {Megabytes(Environment.WorkingSet)} Mo |");
        report.AppendLine($"| Objets .NET au début | {Megabytes(_startManaged)} Mo |");
        report.AppendLine($"| Objets .NET au maximum | {Megabytes(_peakManaged)} Mo |");
        report.AppendLine($"| Mémoire .NET allouée puis en partie libérée | {Megabytes(GC.GetTotalAllocatedBytes() - _startAllocated)} Mo |");
        report.AppendLine($"| Pauses du ramasse-miettes | {Seconds(GC.GetTotalPauseDuration() - _startPause)} s |");

        if (_phases.Count > 0)
        {
            report.AppendLine();
            report.AppendLine("## Phases, dans l'ordre");
            report.AppendLine();
            report.AppendLine("| Phase | Passages | Temps (s) | Part du total | Mémoire max (Mo) | Mémoire à la fin (Mo) | Alloué (Mo) |");
            report.AppendLine("| --- | ---: | ---: | ---: | ---: | ---: | ---: |");
            foreach (var phase in _phases)
                report.AppendLine($"| {Cell(phase.Name)} | {phase.Count} | {Seconds(phase.Elapsed)} | {Percent(phase.Elapsed, elapsed)} | {Megabytes(phase.PeakWorkingSet)} | {Megabytes(phase.EndWorkingSet)} | {Megabytes(phase.Allocated)} |");

            var unmeasured = elapsed - _phases.Aggregate(TimeSpan.Zero, (total, phase) => total + phase.Elapsed);
            if (unmeasured > TimeSpan.Zero)
                report.AppendLine($"| Hors phases | | {Seconds(unmeasured)} | {Percent(unmeasured, elapsed)} | | | |");
        }

        if (_steps.Count > 0)
        {
            report.AppendLine();
            report.AppendLine("## Détail par étape");
            report.AppendLine();
            report.AppendLine("Les temps sont cumulés sur tous les threads. Leur somme peut donc dépasser le temps total.");
            report.AppendLine();
            report.AppendLine("| Étape | Passages | Éléments distincts | Temps cumulé (s) | Moyenne (ms) | Plus long (ms) | Alloué (Mo) | Élément le plus long |");
            report.AppendLine("| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |");
            foreach (var step in _steps.OrderByDescending(x => x.Elapsed))
                report.AppendLine($"| {Cell(step.Name)} | {step.Count} | {step.Items.Count} | {Seconds(step.Elapsed)} | {Milliseconds(step.Elapsed / step.Count)} | {Milliseconds(step.Slowest)} | {(step.HasUnknownAllocations ? "non mesuré" : Megabytes(step.Allocated))} | {Cell(step.SlowestItem!)} |");
        }

        return report.ToString();
    }

    private static void AppendNote(StringBuilder report, string label, string value) => report.AppendLine($"- {label} : {value}");

    private static string Cell(string text) => text.Replace("|", "\\|");
    private static string Seconds(TimeSpan time) => time.TotalSeconds.ToString("0.000", ReportCulture);
    private static string Milliseconds(TimeSpan time) => time.TotalMilliseconds.ToString("0.0", ReportCulture);
    private static string Megabytes(long bytes) => (bytes / 1024.0 / 1024.0).ToString("0.0", ReportCulture);
    private static string Percent(TimeSpan part, TimeSpan total) => (part / total).ToString("0.0 %", ReportCulture);

    internal sealed class ActivePhase(string name, long workingSet)
    {
        public readonly string Name = name;
        public readonly long StartTimestamp = Stopwatch.GetTimestamp();
        public readonly long StartAllocated = GC.GetTotalAllocatedBytes();
        public long PeakWorkingSet = workingSet;
        public long LastWorkingSet = workingSet;
    }

    private sealed class PhaseResult(string name)
    {
        public readonly string Name = name;
        public int Count;
        public TimeSpan Elapsed;
        public long Allocated;
        public long PeakWorkingSet;
        public long EndWorkingSet;
    }

    private sealed class StepResult(string name)
    {
        public readonly string Name = name;
        public readonly HashSet<string> Items = [];
        public int Count;
        public TimeSpan Elapsed;
        public long Allocated;
        public bool HasUnknownAllocations;
        public TimeSpan Slowest;
        public string? SlowestItem;
    }
}
