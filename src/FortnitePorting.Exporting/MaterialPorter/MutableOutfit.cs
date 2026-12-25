using global::CUE4Parse.FileProvider;
using global::CUE4Parse.UE4.Assets.Exports;
using global::CUE4Parse.UE4.Assets.Exports.Texture;
using global::CUE4Parse.UE4.Objects.GameplayTags;
using global::CUE4Parse.UE4.Objects.UObject;
using FortnitePorting.CUE4Parse.Extensions;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;

namespace FortnitePorting.Exporting.MaterialPorter;

/// <summary>
/// An outfit whose styles set the parameters of a Mutable CustomizableObject (Alias, Caper): the object its DataList names, and a
/// channel per item variant: options with their parameter values, or a slot any spray goes on.
/// </summary>
public sealed class MutableOutfit
{
    /// <summary>An option: a name (null if the game gives none), its icon, and the values it sets (an enum's by name).</summary>
    public sealed record Option(string? Name, string? Icon, bool Default, IReadOnlyDictionary<string, object> Values);

    /// <summary>A spray slot: its number in the parameters' names, the item's own spray, and where a face mask goes instead (the face's only).</summary>
    public sealed record Spray(string Number, string? Default, MutableProjector? Mask);

    public sealed record Channel(string Name, IReadOnlyList<Option> Options, Spray? Slot, string? Icon);

    public required string ObjectPath { get; init; }
    public List<Channel> Channels { get; } = [];

    static readonly JsonSerializerSettings Ser = new() { ReferenceLoopHandling = ReferenceLoopHandling.Ignore };
    static JToken Json(object o) => JToken.Parse(JsonConvert.SerializeObject(o, Ser));

    static string? Text(JToken? text) => text switch
    {
        JObject o => Text(o["LocalizedString"]) ?? Text(o["SourceString"]) ?? Text(o["CultureInvariantString"]),
        JValue { Type: JTokenType.String } v when !string.IsNullOrWhiteSpace((string?)v) => (string?)v,
        _ => null,
    };

    static string? Asset(JToken? reference) => Text(reference?["AssetPathName"]) is { } path && path != "None" ? path : null;

    /// <summary>The CustomizableObject an item names, if any.</summary>
    public static string? ObjectOf(UObject item) =>
        item.GetDataListItem<FSoftObjectPath>("CustomizableObject") is { AssetPathName: { IsNone: false } path } ? path.Text : null;

    public static MutableOutfit? Read(UObject item)
    {
        if (ObjectOf(item) is not { } path) return null;
        var outfit = new MutableOutfit { ObjectPath = path };
        foreach (var variant in item.GetOrDefault("ItemVariants", Array.Empty<UObject>()))
        {
            if (Json(variant)["Properties"] is not JObject p || Text(p["VariantChannelName"]) is not { } name) continue;
            switch (variant.ExportType)
            {
                case "FortCustomizableObjectParameterVariant":
                {
                    var options = (p["ParameterOptions"] ?? new JArray()).Select(ReadOption).ToList();
                    // a channel that only sets the object's state (gameplay or locker) changes nothing here
                    if (options.Any(o => o.Values.Count > 0)) outfit.Channels.Add(new Channel(name, options, null, null));
                    break;
                }
                case "FortCustomizableObjectSprayVariant" when Text(p["EnabledParamName"]) is { } enabled:
                {
                    var own = p["DefaultSprayCustomization"];
                    var mask = p["TagQueryForShouldOverrideCODefaultsWithFixedLocationParameters"]?["TagDictionary"] is JArray { Count: > 0 }
                        && p["FixedSprayLocation"] is { } place ? MutableProjector.Read(place, "BaseScale", "UpDirection") : null;
                    var spray = new Spray(enabled[(enabled.LastIndexOf('_') + 1)..], Text(own?["TextureSource"]?["PrimaryAssetName"]) is { } s && s != "None" ? s : null, mask);
                    outfit.Channels.Add(new Channel(name, [], spray, Asset(own?["PreviewImage"])));
                    break;
                }
            }
        }
        return outfit;
    }

    static Option ReadOption(JToken option)
    {
        var values = new Dictionary<string, object>();
        var set = option["CustomizableObjectParams"];
        foreach (var kind in new[] { "EnumParameters", "FloatParameters", "VectorParameters", "ColorParameters" })
            foreach (var entry in set?[kind] as JArray ?? [])
                if ((string?)entry["Key"] is { } key)
                    switch (entry["Value"])
                    {
                        case JObject v:
                            values[key] = v["R"] is null ? Four(v, "X", "Y", "Z", "W") : Four(v, "R", "G", "B", "A");
                            break;
                        case JValue { Type: JTokenType.String } v: values[key] = (string)v!; break;
                        case JValue v: values[key] = (double)v; break;
                    }
        return new Option(Text(option["VariantName"]), Asset(option["PreviewImage"]), (bool?)option["bIsDefault"] ?? false, values);

        static double[] Four(JObject v, params string[] names) => names.Select(n => (double?)v[n] ?? 1).ToArray();
    }

    // ------------------------------------------------------------ sprays
    const string SprayFolder = "/BRCosmetics/Athena/Items/Cosmetics/Sprays/";

    /// <summary>A spray item by its asset name.</summary>
    public static UObject? SprayItem(IFileProvider provider, string name) =>
        provider.TryLoadPackageObject($"{SprayFolder}{name}.{name}", out var item) ? item : null;

    /// <summary>Whether a spray is a face mask, which the face slot places on its own.</summary>
    public static bool IsMask(UObject spray) =>
        spray.GetDataListItem<FGameplayTagContainer>("Tags").GameplayTags is { } tags && tags.Any(t => t.TagName.Text == "Cosmetics.Spray.FaceMask");

    // ------------------------------------------------------------ values
    /// <summary>The program's values for the picked options; a channel without a pick takes the item's default. Also names the picks that aren't.</summary>
    public (Dictionary<string, object> Values, string Label) Values(IFileProvider provider, MutableProgram program, IReadOnlyCollection<ExportMutableStyle> picks)
    {
        var values = new Dictionary<string, object>(StringComparer.OrdinalIgnoreCase);
        var labels = new List<string>();
        foreach (var channel in Channels)
        {
            var pick = picks.FirstOrDefault(p => p.Channel == channel.Name);
            if (channel.Slot is { } slot)
            {
                PutSpray(provider, program, values, slot, pick?.Spray);
                continue;
            }
            var own = Math.Max(0, channel.Options.ToList().FindIndex(o => o.Default));
            var index = pick is not null && pick.Option >= 0 && pick.Option < channel.Options.Count ? pick.Option : own;
            var option = channel.Options[index];
            if (index != own) labels.Add(option.Name ?? $"{channel.Name} {index + 1}");
            foreach (var (name, value) in option.Values)
                if (value is not string text) values[name] = value;
                else if (program.EnumValue(name, text) is { } number) values[name] = number;
        }
        return (values, labels.Count == 0 ? "style" : string.Join(", ", labels.Take(3)) + (labels.Count > 3 ? $" +{labels.Count - 3}" : ""));
    }

    static void PutSpray(IFileProvider provider, MutableProgram program, Dictionary<string, object> values, Spray slot, string? pick)
    {
        void Enum(string name, string value)
        {
            if (program.EnumValue(name, value) is { } number) values[name] = number;
        }

        UObject? item = null;
        if (pick is { Length: > 0 }) provider.TryLoadPackageObject(pick, out item);
        else if (pick is null && slot.Default is { } own) item = SprayItem(provider, own);
        var texture = item?.GetOrDefault<UTexture2D?>("DecalTexture");
        Enum("Enable_" + slot.Number, texture is null ? "Disabled" : "Enabled");
        if (texture is null) return;
        values["Texture_" + slot.Number] = texture.GetPathName();
        values["Saturation_" + slot.Number] = 1.0;
        values["Wear_" + slot.Number] = 0.0;
        if (slot.Mask is not { } mask || !IsMask(item!)) return;
        values["Projector_" + slot.Number] = mask;
        Enum("MaskSwitch_" + slot.Number, "FaceMask");
    }
}
