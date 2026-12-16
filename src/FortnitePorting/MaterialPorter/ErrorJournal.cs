using System;
using System.IO;
using System.Text.Json;
using Serilog.Core;
using Serilog.Events;

namespace FortnitePorting.MaterialPorter;

/// <summary>Errors and crashes with an exception, one JSON line each, appended to a local error journal that a nightly
/// check reads. Only where the journal's folder exists (Documents/Claude/.journal) or CLAUDE_ERROR_JOURNAL names a file.</summary>
public sealed class ErrorJournal : ILogEventSink
{
    public static readonly ErrorJournal Instance = new();
    private static readonly object Gate = new();
    private readonly string? _path = Locate();

    private static string? Locate()
    {
        var env = Environment.GetEnvironmentVariable("CLAUDE_ERROR_JOURNAL");
        if (!string.IsNullOrWhiteSpace(env)) return env;
        var dir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments), "Claude", ".journal");
        return Directory.Exists(dir) ? Path.Combine(dir, "errors.jsonl") : null;
    }

    public void Emit(LogEvent e)
    {
        if (_path is null || e.Level < LogEventLevel.Error || (e.Exception is null && e.Level < LogEventLevel.Fatal)) return;
        var line = JsonSerializer.Serialize(new
        {
            ts = e.Timestamp.ToString("o"),
            source = "fork-app" + (Fork.Profile.Length > 0 ? ":" + Fork.Profile : ""),
            pid = Environment.ProcessId,
            kind = e.Level == LogEventLevel.Fatal ? "crash" : "exception",
            message = e.RenderMessage(),
            text = e.Exception?.ToString() ?? e.RenderMessage(),
        });
        try
        {
            lock (Gate) File.AppendAllText(_path, line + "\n");
        }
        catch (IOException)
        {
        }
    }
}
