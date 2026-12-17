using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Net.Http;
using System.Threading.Tasks;
using CUE4Parse.Encryption.Aes;
using CUE4Parse.UE4.Objects.Core.Misc;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using Serilog;

namespace FortnitePorting.Services;

// MP: right after a game update FP's key list can lag (44.10 came with 6 of its 30 dynamic keys, the season's map among
// the locked ones). A pak keeps its key across hotfixes, so keys seen before, and fortnite-api.com's, open them meanwhile.
public partial class CUE4ParseService
{
    private FileInfo KeyCacheFile => new(Path.Combine(App.DataFolder.FullName, "dynamic_keys.json"));

    private async Task SubmitFallbackKeysAsync()
    {
        var known = ReadKeyCache();
        foreach (var (guid, key) in await FortniteApiKeysAsync())
            known[guid] = key;

        var locked = Provider.RequiredKeys.Select(guid => guid.ToString().ToUpperInvariant()).ToHashSet();
        var tried = known.Where(pair => locked.Contains(pair.Key)).ToList();
        if (tried.Count > 0)
        {
            var mounted = await Provider.SubmitKeysAsync(tried.Select(pair =>
                new KeyValuePair<FGuid, FAesKey>(new FGuid(pair.Key), new FAesKey(pair.Value))));
            Log.Information("[Material Porter] fallback keys: {Tried} tried on locked containers, {Mounted} mounted", tried.Count, mounted);
        }

        // every key that opened something goes in the cache, for the next update's gap
        foreach (var reader in Provider.MountedVfs.OfType<global::CUE4Parse.UE4.VirtualFileSystem.IAesVfsReader>())
            if (reader.AesKey is { } key && reader.EncryptionKeyGuid.ToString() is { } guid && guid != Globals.ZERO_GUID.ToString())
                known[guid.ToUpperInvariant()] = key.KeyString;
        WriteKeyCache(known);
    }

    private Dictionary<string, string> ReadKeyCache()
    {
        try
        {
            if (KeyCacheFile.Exists)
                return JsonConvert.DeserializeObject<Dictionary<string, string>>(File.ReadAllText(KeyCacheFile.FullName)) ?? [];
        }
        catch (Exception e)
        {
            Log.Warning("[Material Porter] key cache unreadable: {Error}", e.Message);
        }
        return [];
    }

    private void WriteKeyCache(Dictionary<string, string> keys)
    {
        try
        {
            File.WriteAllText(KeyCacheFile.FullName, JsonConvert.SerializeObject(keys, Formatting.Indented));
        }
        catch (Exception e)
        {
            Log.Warning("[Material Porter] key cache not saved: {Error}", e.Message);
        }
    }

    private static async Task<List<(string Guid, string Key)>> FortniteApiKeysAsync()
    {
        try
        {
            using var client = new HttpClient { Timeout = TimeSpan.FromSeconds(10) };
            var data = JObject.Parse(await client.GetStringAsync("https://fortnite-api.com/v2/aes"))["data"];
            return (data?["dynamicKeys"] ?? new JArray())
                .Select(key => (Guid: key.Value<string>("pakGuid")!.ToUpperInvariant(), Key: key.Value<string>("key")!))
                .Where(key => key.Guid.Length > 0 && key.Key.Length > 0)
                .DistinctBy(key => key.Guid).ToList();
        }
        catch (Exception e)
        {
            Log.Warning("[Material Porter] fortnite-api.com keys unavailable: {Error}", e.Message);
            return [];
        }
    }
}
