using System.IO;
using System.Linq;
using System.Text.RegularExpressions;
using System.Threading.Tasks;
using FortnitePorting.Application;
using FortnitePorting.Exporting.MaterialPorter;

namespace FortnitePorting.MaterialPorter;

/// <summary>The GameplayCue notifies' index (CueNotifies), read once per build when an item's effects are first listed.</summary>
public static class CueIndex
{
    private static readonly Regex NotifyName = new("^(GC|GCN|GCNL)_", RegexOptions.IgnoreCase);
    private static readonly object Gate = new();
    private static Task? _ready;

    public static Task Ready()
    {
        lock (Gate)
            return _ready ??= Task.Run(async () =>
            {
                var packages = AppServices.UEParse.AssetRegistry
                    .Where(a => a.AssetClass.Text == "Blueprint" && NotifyName.IsMatch(a.AssetName.Text))
                    .Select(a => a.PackageName.Text).Distinct().ToList();
                var file = Path.Combine(AppServices.App.DataFolder.FullName, "mp_cue_notifies.tsv");
                await CueNotifies.Build(AppServices.UEParse.Provider!, packages, file, $"1 {MaterialPorterService.Instance.Game.BuildVersion}");
            });
    }
}
