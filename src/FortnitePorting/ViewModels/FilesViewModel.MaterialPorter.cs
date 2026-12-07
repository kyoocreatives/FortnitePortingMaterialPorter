using System.Threading.Tasks;
using CUE4Parse.UE4.Assets.Exports.Material;
using CUE4Parse.UE4.Assets.Exports.SkeletalMesh;
using CUE4Parse.UE4.Assets.Exports.StaticMesh;
using FluentAvalonia.UI.Controls;
using FortnitePorting.Exporting.MaterialPorter;
using FortnitePorting.Exporting.Models.Files;
using FortnitePorting.Windows;

namespace FortnitePorting.ViewModels;

public partial class FilesViewModel
{
    public static bool IsMaterialType(string? exportType)
        => exportType is not null && (exportType.EndsWith("Material") || exportType.Contains("MaterialInstance"));

    // a material exported on a mesh picked in the game files, in every slot (the context menu's "Export onto Mesh")
    public async Task ExportMaterialOntoMesh(string materialPath)
    {
        if (await _ueParse.Provider.SafeLoadPackageObjectAsync(_exporter.FixPath(materialPath)) is not UMaterialInterface material)
        {
            _info.Message("Export onto Mesh", "This file holds no material.", InfoBarSeverity.Warning);
            return;
        }

        var picked = await FilePickerWindow.OpenBrowserAsync($"Mesh for {material.Name}",
            startPath: materialPath);
        if (picked is not { Length: > 0 }) return;

        var mesh = await _ueParse.Provider.SafeLoadPackageObjectAsync(_exporter.FixPath(picked[0]));
        if (mesh is not (UStaticMesh or USkeletalMesh))
        {
            _info.Message("Export onto Mesh", "Pick a static or skeletal mesh.", InfoBarSeverity.Warning);
            return;
        }

        _exportMeta = _settings.ExportSettings.CreateExportMeta(AssetExportLocation);
        IsExporting = true;
        try
        {
            await _exporter.Export([new ExportFileEntry
            {
                Object = mesh, Type = EExportType.Mesh,
                Meta = new ExportMaterialOntoMeshFileMeta { Material = material }
            }], _exportMeta);
        }
        finally
        {
            _exportMeta?.Dispose();
            _exportMeta = null;
            IsExporting = false;
        }
    }
}
