using System;
using System.IO;
using System.Linq;
using FortnitePorting.Exporting.MaterialPorter;
using FortnitePorting.MaterialPorter;
using FortnitePorting.Models.Assets.Filters;
using FortnitePorting.Models.Assets.Loading;

namespace FortnitePorting.Services;

public partial class AssetLoaderService
{
    /// <summary>
    /// Gameplay actors, exported whole (ExportContext.WholeActor): the few below by name, then every actor blueprint whose
    /// package draws something (found by file name, outlined from its export map) and every actor an item places, with
    /// the item's name and icon. Indexes kept per build: later listings read only what was added since.
    /// </summary>
    private void AddGameplayActorLoader()
    {
        var named = GameplayActors.Select(a => a.AssetPath.Split('.')[0]).Select(Effects.MountPath).ToHashSet(StringComparer.OrdinalIgnoreCase);
        Categories.First(category => category.Category == EAssetCategory.Gameplay).Loaders.Add(new AssetLoader(EExportType.GameplayActor)
        {
            ClassNames = [Exporting.MaterialPorter.GameplayActors.ClassName],
            ManuallyDefinedAssetsFactory = () => GameplayActors,
            HideRarity = true,
            SortType = EAssetSortType.AZ,
            DisplayNameHandler = ActorOwners.DisplayName,
            DescriptionHandler = Exporting.MaterialPorter.GameplayActors.Describe,
            MPIconPath = ActorOwners.IconPath,
            MPPlaceholderAssetPath = "avares://FortnitePorting/Assets/FN/GameplayActor.png",
            MPBeforeListing = async loader =>
            {
                var key = ListingKey();
                var data = FortnitePorting.Application.AppServices.App.DataFolder.FullName;
                await ActorOwners.Build(Path.Combine(data, "mp_actor_owners.tsv"), MaterialPorterService.Instance.Game.BuildVersion,
                    (done, all) => (loader.LoadedAssets, loader.TotalAssets) = (done, all));
                Exporting.MaterialPorter.GameplayActors.Recall(Path.Combine(data, "mp_actors.tsv"), key);
            },
            MPUnregistered = _ => UEParse.Provider is { } provider
                ? Exporting.MaterialPorter.GameplayActors.Candidates(provider, ActorOwners.Packages, named) : [],
            MPOutline = async (package, name) =>
                await Exporting.MaterialPorter.GameplayActors.ReadOutline(UEParse.Provider, package, name, ActorOwners.Owns(package)),
            MPAfterListing = Exporting.MaterialPorter.GameplayActors.Remember,
            FilterCategories =
            {
                new FilterCategory("ACTOR", [EExportType.GameplayActor])
                {
                    Filters = [new FilterItem("Of an Item", asset => ActorOwners.Owned(asset.CreationData.Object)),
                        new FilterItem("With Effects", asset => Exporting.MaterialPorter.GameplayActors.HasEffects(asset.CreationData.Object)),
                        ..EffectOwners.Kinds.Select(kind => new FilterItem(kind, asset => EffectOwners.PathKind(asset.CreationData.Object.GetPathName()) == kind))]
                }
            },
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
