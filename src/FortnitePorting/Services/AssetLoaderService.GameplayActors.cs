using System.Linq;
using FortnitePorting.Models.Assets.Loading;

namespace FortnitePorting.Services;

public partial class AssetLoaderService
{
    /// <summary>
    /// Gameplay actors that no item or map lists on its own: exported whole (ExportContext.WholeActor), child actors,
    /// spawned actors, run-time scales and post process included.
    /// </summary>
    private void AddGameplayActorLoader()
    {
        Categories.First(category => category.Category == EAssetCategory.Gameplay).Loaders.Add(new AssetLoader(EExportType.GameplayActor)
        {
            ManuallyDefinedAssetsFactory = () => GameplayActors,
            HideRarity = true,
        });
    }

    private const string ShieldIcon = "FortniteGame/Content/UI/Foundation/Textures/Icons/Athena/T-T-Icon-BR-SilverBlazer";
    private const string StormIcon = "FortniteGame/Content/UI/Foundation/Textures/Icons/Mission/T-Icon-StormZone-128";

    private static readonly ManuallyDefinedAsset[] GameplayActors =
    [
        new()
        {
            Name = "Storm", Description = "The Battle Royale storm: wall, top rim, lower sheet and rain, with the outside-the-zone screen grading.",
            AssetPath = "FortniteGame/Content/Athena/SafeZone/SafeZoneIndicator.SafeZoneIndicator_C", IconPath = StormIcon,
        },
        new()
        {
            Name = "Storm (Classic)", Description = "The older storm actor: cloud quads, rings and the inside-storm screen mesh and post process.",
            AssetPath = "FortniteGame/Content/Athena/SafeZone/BP_SafeZoneStorm.BP_SafeZoneStorm_C", IconPath = StormIcon,
        },
        new()
        {
            Name = "Shield Bubble", Description = "The deployed shield bubble: its dome at full size and its effects.",
            AssetPath = "FortniteGame/Content/Athena/Items/Consumables/SilverBlazer/B_BGA_Athena_SilverBlazer_V2.B_BGA_Athena_SilverBlazer_V2_C", IconPath = ShieldIcon,
        },
        new()
        {
            Name = "Shield Bubble Jr.", Description = "The deployed Shield Bubble Jr.: its dome at full size and its effects.",
            AssetPath = "FortniteGame/Plugins/GameFeatures/ShieldBubble/Content/Gameplay/ShieldBubbleJr/BGA_Athena_SilverBlazer_Mini.BGA_Athena_SilverBlazer_Mini_C",
            IconPath = "FortniteGame/Plugins/GameFeatures/ShieldBubble/Content/Gameplay/ShieldBubbleJr/Icons/T-Icon-BR-Gadget-SilverBlazerMini",
        },
    ];
}
