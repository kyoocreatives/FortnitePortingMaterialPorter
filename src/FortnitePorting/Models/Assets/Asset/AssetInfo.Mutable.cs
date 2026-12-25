using System;
using System.Collections.Generic;
using System.Linq;
using System.Threading.Tasks;
using Avalonia.Threading;
using FortnitePorting.Exporting.MaterialPorter;
using Serilog;

namespace FortnitePorting.Models.Assets.Asset;

// The styles of an outfit built by a CustomizableObject (Alias, Caper): its colours and headgear, and a spray for each of its
// slots (any spray, the outfits' own first).
public partial class AssetInfo
{
    private static readonly ItemList SprayItems = new("AthenaSprayItemDefinition", spray => spray.GetObjectPath("DecalTexture") is not null);

    private void AddMutableStyles()
    {
        var item = Asset.CreationData.Object;
        if (item is null || Asset.CreationData.ExportType is not EExportType.Outfit || MutableOutfit.ObjectOf(item) is null) return;
        _ = Task.Run(async () =>
        {
            try
            {
                if (MutableOutfit.Read(item) is not { } outfit) return;
                var shown = new HashSet<BaseStyleData>();
                var tiles = new Dictionary<string, List<MutableStyleData>>();
                await Show(outfit.Channels.Where(c => c.Slot is null).Select(c => (c, Options(c, tiles))));
                await Fill();
                if (outfit.Channels.All(c => c.Slot is null)) return;
                // the sprays' names take a second or two the first time
                var sprays = await SprayItems.Get();
                await Show(outfit.Channels.Where(c => c.Slot is not null).Select(c => (c, SprayOptions(c, sprays, tiles))));
                await Fill();

                async Task Show(IEnumerable<(MutableOutfit.Channel Channel, List<MutableStyleData> Datas)> channels)
                {
                    var infos = channels.Select(c => new AssetStyleInfo(c.Channel.Name, c.Datas)
                    {
                        SelectedStyleIndex = Math.Max(0, c.Channel.Options.ToList().FindIndex(o => o.Default)),
                        IsPicker = c.Datas.Count > 30,
                    }).ToList();
                    shown.UnionWith(infos.Select(i => i.SelectedStyle));
                    await Dispatcher.UIThread.InvokeAsync(() => infos.ForEach(StyleInfos.Add));
                }

                // an icon serves every slot listing its spray; the ones shown closed come first
                async Task Fill()
                {
                    foreach (var (icon, datas) in tiles.OrderByDescending(t => t.Value.Any(shown.Contains)))
                        if (Tile(icon) is { } bitmap)
                            await Dispatcher.UIThread.InvokeAsync(() => datas.ForEach(d => d.StyleDisplayImage = bitmap));
                    tiles.Clear();
                }
            }
            catch (Exception e)
            {
                Log.Warning(e, "[Material Porter] Mutable styles for {Name}", item.Name);
            }
        });
    }

    private static List<MutableStyleData> Options(MutableOutfit.Channel channel, Dictionary<string, List<MutableStyleData>> tiles)
    {
        var datas = new List<MutableStyleData>();
        for (var o = 0; o < channel.Options.Count; o++)
        {
            datas.Add(new MutableStyleData(channel.Options[o].Name ?? $"{channel.Name} {o + 1}", channel.Name, o));
            AddTile(tiles, channel.Options[o].Icon, datas[^1]);
        }
        return datas;
    }

    // the outfit's own spray, none, then every spray: the outfits' own first (the face slot's masks before them)
    private static List<MutableStyleData> SprayOptions(MutableOutfit.Channel channel, List<(string Name, string Path, string? Icon)> sprays,
        Dictionary<string, List<MutableStyleData>> tiles)
    {
        var datas = new List<MutableStyleData>();
        if (channel.Slot!.Default is { } own)
        {
            var spray = sprays.FirstOrDefault(s => s.Path.EndsWith("." + own, StringComparison.OrdinalIgnoreCase));
            datas.Add(new MutableStyleData($"Default ({spray.Name ?? own})", channel.Name, 0));
            AddTile(tiles, spray.Icon, datas[^1]);
        }
        datas.Add(new MutableStyleData("None", channel.Name, 0, ""));
        AddTile(tiles, channel.Icon, datas[^1]);
        foreach (var (name, path, icon) in sprays.OrderBy(s => Rank(s.Path)))
        {
            datas.Add(new MutableStyleData(name, channel.Name, 0, path));
            AddTile(tiles, icon, datas[^1]);
        }
        return datas;

        int Rank(string path) => path.Contains("/Spray_JumpsuitMasks_") ? channel.Slot.Mask is null ? 1 : 0 : path.Contains("/Spray_Jumpsuit_") ? 1 : 2;
    }

    private static void AddTile(Dictionary<string, List<MutableStyleData>> tiles, string? icon, MutableStyleData data)
    {
        if (icon is null) return;
        if (!tiles.TryGetValue(icon, out var datas)) tiles[icon] = datas = [];
        datas.Add(data);
    }
}
