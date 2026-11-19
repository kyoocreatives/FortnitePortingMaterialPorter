using System.Threading.Tasks;
using FortnitePorting.Exporting.MaterialPorter;

namespace FortnitePorting.Exporting.Context;

public partial class ExportContext
{
    // True when another export is writing the path: this export waits for that write (now, if it needs the file now).
    private bool MPWaitForWriter(string path, bool synchronous)
    {
        if (FileWrites.Pending(path) is not { } pending) return false;
        if (synchronous) pending.Wait(CancellationToken);
        else ExportTasks.Add(pending);
        return true;
    }

    // False when another export claimed the path first; then that write is waited for instead.
    private bool MPClaimWrite(string path, bool synchronous, Task task)
    {
        var waits = synchronous ? new System.Collections.Generic.List<Task>() : ExportTasks;
        if (FileWrites.Claim(path, task, waits)) return true;
        if (synchronous) Task.WaitAll(waits.ToArray(), CancellationToken);
        return false;
    }
}
