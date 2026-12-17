using System;
using System.IO;
using System.Linq;
using System.Net.Http;
using System.Security.Cryptography;
using System.Threading.Tasks;
using FortnitePorting.Models;
using FortnitePorting.Models.API.Responses;
using Newtonsoft.Json.Linq;
using Serilog;

namespace FortnitePorting.MaterialPorter;

/// <summary>A fork release for FP's updater: the exe asset of a GitHub release and its SHA-256.</summary>
public class ForkRelease : RepositoryVersion
{
    public string Tag { get; init; } = string.Empty;
    public string? Sha256 { get; init; }
}

/// <summary>Finds the newest fork release (tagged v4.3.4-mp.1.12.3) on GitHub for FP's updater.</summary>
// "-mp." makes the fork a dev build to FP, so FP's own check (which would install upstream over the fork) never runs.
public static class ForkUpdates
{
    public const string Repository = "kyoocreatives/FortnitePortingMaterialPorter";
    private const string ExecutableName = "FortnitePortingMP.exe";

    // a local release list for testing the updater
    private static string Feed => Environment.GetEnvironmentVariable("FORTNITEPORTING_MP_UPDATE_FEED") is { Length: > 0 } feed
        ? feed : $"https://api.github.com/repos/{Repository}/releases?per_page=100";

#if MP_NO_SELF_UPDATE
    public static bool Enabled => false;
#else
    // release builds only: -dev and commit builds have no Material Porter version
    public static bool Enabled => ForkVersion.MaterialPorter(Globals.VersionString) is not null;
#endif

    public static async Task<ForkRelease?> NewestAsync()
    {
        if (ForkVersion.MaterialPorter(Globals.VersionString) is not { } current) return null;

        using var client = new HttpClient { Timeout = TimeSpan.FromSeconds(15) };
        client.DefaultRequestHeaders.UserAgent.ParseAdd("FortnitePortingMP");
        // the whole list, not releases/latest: GitHub's "latest" stays on the bridge release, for apps from before this numbering
        var releases = JArray.Parse(await client.GetStringAsync(Feed))
            .Where(release => !release.Value<bool>("draft") && !release.Value<bool>("prerelease")).ToList();
        if (ForkVersion.Newest(releases.Select(release => release.Value<string>("tag_name")!)) is not { } tag
            || ForkVersion.MaterialPorter(tag)! <= current) return null;

        var release = releases.First(release => release.Value<string>("tag_name") == tag);
        var asset = release["assets"]?.FirstOrDefault(asset => asset.Value<string>("name") == ExecutableName);
        if (asset?.Value<string>("browser_download_url") is not { } url)
        {
            Log.Warning("[Material Porter] release {Tag} has no {Exe}", tag, ExecutableName);
            return null;
        }

        return new ForkRelease
        {
            Tag = tag,
            Version = new FPVersion(tag.TrimStart('v')),
            ExecutableURL = url,
            UploadTime = release.Value<DateTime>("published_at"),
            Sha256 = asset.Value<string>("digest") is { } digest && digest.StartsWith("sha256:") ? digest["sha256:".Length..] : null
        };
    }

    public static bool Matches(string path, string sha256)
    {
        using var stream = File.OpenRead(path);
        var actual = Convert.ToHexString(SHA256.HashData(stream));
        if (actual.Equals(sha256, StringComparison.OrdinalIgnoreCase)) return true;

        Log.Error("[Material Porter] update hash {Actual} isn't the release's {Expected}", actual, sha256);
        return false;
    }
}
