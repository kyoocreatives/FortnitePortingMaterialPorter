using System.Threading.Tasks;
using CommunityToolkit.Mvvm.Input;
using FortnitePorting.ViewModels;

namespace FortnitePorting.Models.Files;

public partial class TreeItem
{
    public bool IsMaterial => FilesViewModel.IsMaterialType(ExportType);

    partial void OnExportTypeChanged(string? value) => OnPropertyChanged(nameof(IsMaterial));

    [RelayCommand]
    public async Task ExportOntoMesh() => await FilesVM.ExportMaterialOntoMesh(FilePath);
}
