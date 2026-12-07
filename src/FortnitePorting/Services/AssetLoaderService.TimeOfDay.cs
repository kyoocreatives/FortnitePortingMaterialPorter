using System;
using System.IO;
using System.Linq;
using CUE4Parse.UE4.Assets.Exports;
using CUE4Parse.UE4.Assets.Exports.Texture;
using CUE4Parse.UE4.Assets.Objects;
using CUE4Parse.UE4.Objects.Core.i18N;
using CUE4Parse.UE4.Objects.UObject;
using FortnitePorting.CUE4Parse.Extensions;
using FortnitePorting.Exporting.MaterialPorter;
using FortnitePorting.MaterialPorter;
using FortnitePorting.Models.Assets.Filters;
using FortnitePorting.Models.Assets.Loading;

namespace FortnitePorting.Services;

public partial class AssetLoaderService
{
    /// <summary>
    /// Times of day (Fortnite's TODMs): the day sequence actors, found by file name (the registry keeps
    /// Blueprints apart from their classes); exported as their sky, clouds, sun and day.
    /// </summary>
    private void AddTimeOfDayLoader()
    {
        if (!Fork.TimeOfDayExport) return;
        Categories.First(category => category.Category == EAssetCategory.Gameplay).Loaders.Add(new AssetLoader(EExportType.TimeOfDay)
        {
            ClassNames = ["BlueprintGeneratedClass", "DaySequenceCollectionAsset"],
            HideRarity = true,
            SortType = EAssetSortType.AZ,
            DisplayNameHandler = TimeOfDay.DisplayName,
            DescriptionHandler = TimeOfDay.Describe,
            MPUnregistered = _ => UEParse.Provider is { } provider ? TimeOfDay.Listed(provider) : [],
            MPOutline = async (package, name) => await TimeOfDay.ReadOutline(UEParse.Provider, package, name),
        });
    }
}
