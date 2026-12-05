using System;
using System.IO;
using System.Linq;
using System.Net.Http;
using System.Threading.Tasks;
using FortnitePorting.Models.API.Responses;
using Newtonsoft.Json.Linq;
using Serilog;

namespace FortnitePorting.MaterialPorter;

/// <summary>Fetch Data's fallback while FP's API can't answer: a version's keys from dippyshere's public AES archive
/// (one JSON per version, main key + dynamic keys), its mappings from a .usmap of that version already in the data folder.</summary>
public static class VersionArchive
{
    const string KeysUrl = "https://raw.githubusercontent.com/dippyshere/fortnite-aes-archive/refs/heads/master/api/archive/{0}.json";

    static string Clean(string version) => version.Trim().TrimStart('v', 'V');

    public static async Task<FortniteVersionResponse?> FetchAsync(string version)
    {
        var v = Clean(version);
        try
        {
            using var client = new HttpClient { Timeout = TimeSpan.FromSeconds(20) };
            client.DefaultRequestHeaders.UserAgent.ParseAdd("FortnitePortingMP");
            var json = JObject.Parse(await client.GetStringAsync(string.Format(KeysUrl, v)));
            var main = json.Value<string>("mainKey");
            if (string.IsNullOrWhiteSpace(main)) return null;

            var keys = new FortniteVersionKeys { MainKey = new AesKey { Key = Hex(main) } };
            foreach (var dynamic in json["dynamicKeys"]?.Children<JObject>() ?? [])
            {
                var key = dynamic.Value<string>("key");
                if (!string.IsNullOrWhiteSpace(key))
                    keys.ExtraKeys.Add(new AesKey { Key = Hex(key), GUID = dynamic.Value<string>("guid") ?? string.Empty });
            }

            Log.Information("[Material Porter] {Version}: keys from the public AES archive ({Count} dynamic)", v, keys.ExtraKeys.Count);
            return new FortniteVersionResponse { Version = v, Keys = keys };
        }
        catch (Exception e)
        {
            Log.Warning("[Material Porter] {Version}: no keys in the public AES archive ({Error})", v, e.Message);
            return null;
        }
    }

    /// <summary>A .usmap named after the version (FP saves them so) in the data folder, newest first.</summary>
    public static string? LocalMappings(string version)
    {
        var v = Clean(version);
        return App.DataFolder.Exists
            ? App.DataFolder.GetFiles("*.usmap")
                .Where(f => Path.GetFileNameWithoutExtension(f.Name).Equals(v, StringComparison.OrdinalIgnoreCase)
                            || f.Name.Contains($"Release-{v}-", StringComparison.OrdinalIgnoreCase))
                .OrderByDescending(f => f.LastWriteTime)
                .FirstOrDefault()?.FullName
            : null;
    }

    static string Hex(string key) => key.StartsWith("0x", StringComparison.OrdinalIgnoreCase) ? key : "0x" + key;
}
