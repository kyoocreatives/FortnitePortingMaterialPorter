using CommunityToolkit.Mvvm.ComponentModel;

namespace FortnitePorting.ViewModels.Settings;

public partial class BlenderSettingsViewModel
{
    /// <summary>What the Assets page's rig button applies to the selected armature: the rig chosen here.</summary>
    [Newtonsoft.Json.JsonIgnore] public string RigApplyTip => IsOfficialRig ? "Apply Official Rig" : "Apply Tasty Rig";

    /// <summary>Maps and prefabs: each texture only as large as the objects using it need, up to Map Texture Size.</summary>
    [ObservableProperty] private bool _mapTextureSizeByObject = true;

    partial void OnRigTypeChanged(ERigType value) => OnPropertyChanged(nameof(RigApplyTip));
}
