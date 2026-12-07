using System.Linq;
using System.Threading.Tasks;
using CUE4Parse.UE4.Assets.Exports.Material;
using CUE4Parse.UE4.Assets.Exports.SkeletalMesh;
using CUE4Parse.UE4.Assets.Exports.StaticMesh;
using CUE4Parse.UE4.Objects.Core.Math;
using CUE4Parse.Utils;
using FluentAvalonia.UI.Controls;
using FortnitePorting.Exporting.MaterialPorter;
using FortnitePorting.Exporting.Models.Files;
using FortnitePorting.MaterialPorter;
using FortnitePorting.Models.Information;
using FortnitePorting.Services;
using FortnitePorting.Windows;
using Serilog;

namespace FortnitePorting.ViewModels;

public partial class FilesViewModel
{
    const int OfferedMeshes = 4;

    public static bool IsMaterialType(string? exportType)
        => exportType is not null && (exportType.EndsWith("Material") || exportType.Contains("MaterialInstance"));

    // the context menu's "Export onto Mesh": the meshes the game shows the material on are offered first, then the picker
    public async Task ExportMaterialOntoMesh(string materialPath)
    {
        if (await _ueParse.Provider.SafeLoadPackageObjectAsync(_exporter.FixPath(materialPath)) is not UMaterialInterface material)
        {
            _info.Message("Export onto Mesh", "This file holds no material.", InfoBarSeverity.Warning);
            return;
        }

        Log.Information("Finding the meshes {Material} is shown on", material.Name);
        var found = await MaterialMeshes.FindAsync(_ueParse.Provider, materialPath, material.GetPathName());
        Log.Information("{Material}: {Count} meshes found", material.Name, found.Count);
        if (found.Count == 0)
        {
            await PickMeshFor(material, materialPath);
            return;
        }

        var buttons = found.Take(OfferedMeshes).Select((f, i) => new DialogButton
        {
            Text = f.MeshPath.SubstringAfterLast("."),
            IsPrimary = i == 0,
            Action = () => TaskService.RunDispatcher(async () => await ExportOnto(new ExportMaterialOntoMeshFileMeta
                { Material = material, Location = f.Location, Rotation = f.Rotation, Scale = f.Scale, Slots = f.Slots }, f.MeshPath))
        }).Append(new DialogButton
        {
            Text = "Other Mesh...",
            Action = () => TaskService.RunDispatcher(async () => await PickMeshFor(material, materialPath))
        }).ToArray();
        var lines = found.Take(OfferedMeshes).Select(f => $"{f.MeshPath.SubstringAfterLast(".")} ({f.Via}{(f.Scale.Equals(FVector.OneVector) ? "" : $", scale {f.Scale.X:0.##} x {f.Scale.Y:0.##} x {f.Scale.Z:0.##}")})");
        _info.Dialog($"Export {material.Name} onto", "In the game files it is on: " + string.Join(", ", lines) + ".", buttons: buttons);
    }

    async Task PickMeshFor(UMaterialInterface material, string materialPath)
    {
        var picked = await FilePickerWindow.OpenBrowserAsync($"Mesh for {material.Name}", startPath: materialPath);
        if (picked is { Length: > 0 }) await ExportOnto(new ExportMaterialOntoMeshFileMeta { Material = material }, _exporter.FixPath(picked[0]));
    }

    async Task ExportOnto(ExportMaterialOntoMeshFileMeta onto, string meshPath)
    {
        var mesh = await _ueParse.Provider.SafeLoadPackageObjectAsync(meshPath);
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
                Meta = onto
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
