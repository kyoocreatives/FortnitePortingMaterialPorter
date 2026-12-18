using System;
using System.Collections.Generic;
using CUE4Parse.UE4.Assets.Exports.Material;
using CUE4Parse.UE4.Assets.Objects;
using CUE4Parse.UE4.Objects.UObject;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;

namespace FortnitePorting.Exporting.MaterialPorter;

/// <summary>A post process volume's or component's FPostProcessSettings as the plugin reads them.</summary>
public static class PostSettings
{
    /// <summary>The settings as stored (bOverride_ flags and their values), blendables apart, and the blendables as
    /// materials: Path, Base (the instance's root material) and Weight.</summary>
    public static (JObject Settings, List<Dictionary<string, object>> Materials) Read(FStructFallback settings)
    {
        var json = JObject.Parse(JsonConvert.SerializeObject(settings));
        json.Remove("WeightedBlendables");
        var materials = new List<Dictionary<string, object>>();
        foreach (var b in settings.GetOrDefault<FStructFallback?>("WeightedBlendables")?.GetOrDefault("Array", Array.Empty<FStructFallback>()) ?? [])
        {
            if (Material(b.GetOrDefault<FPackageIndex?>("Object")) is not { } m) continue;
            m["Weight"] = b.GetOrDefault("Weight", 1f);
            materials.Add(m);
        }
        return (json, materials);
    }

    /// <summary>A post process material as the plugin reads it: Path and Base (the instance's root material), or null.</summary>
    public static Dictionary<string, object>? Material(FPackageIndex? index)
    {
        if (index is not { IsNull: false } || !index.TryLoad(out UMaterialInterface? material) || material is null) return null;
        var baseMaterial = material;
        for (var i = 0; i < 16 && baseMaterial is UMaterialInstance { Parent: { IsNull: false } parent } && parent.TryLoad(out UMaterialInterface? up) && up is not null; i++)
            baseMaterial = up;
        return new Dictionary<string, object> { ["Path"] = material.GetPathName(), ["Base"] = baseMaterial.GetPathName() };
    }
}
