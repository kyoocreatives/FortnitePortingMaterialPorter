using System.Threading.Tasks;
using CommunityToolkit.Mvvm.Input;
using FortnitePorting.Application;
using FortnitePorting.Exporting;
using Microsoft.Extensions.DependencyInjection;

namespace FortnitePorting.Models.Assets;

/// <summary>One of a weapon's effects in its page's Effects list: picked ones go with the item's export.</summary>
public partial class ItemEffectStyleData : BaseStyleData
{
    public string SystemPath { get; }

    /// <summary>When the game plays it, as the row shows it: idle, on an event, on the thrown projectile.</summary>
    public string When { get; }

    public string Tip { get; }

    /// <summary>Whether it exports (a Cascade system is listed, not exported).</summary>
    public bool Importable { get; }

    public ItemEffectStyleData(string label, string systemPath, string when, string tip, bool importable)
    {
        Importable = importable;
        StyleName = label;
        SystemPath = systemPath;
        When = when;
        Tip = tip;
        ShowName = true;
    }

    public override async Task CopyPath() => await App.Clipboard.SetTextAsync(SystemPath);

    /// <summary>The effect by itself, as the Effects tab exports it.</summary>
    [RelayCommand(CanExecute = nameof(Importable))]
    public async Task ExportAlone()
    {
        if (!AppServices.UEParse.Provider!.TryLoadPackageObject(SystemPath, out var system)) return;
        var location = AppServices.Services.GetRequiredService<ViewModels.AssetsViewModel>().ExportLocation;
        using var meta = AppServices.AppSettings.ExportSettings.CreateExportMeta(location);
        await AppServices.Exporter.Export(system, EExportType.Effect, meta);
    }
}
