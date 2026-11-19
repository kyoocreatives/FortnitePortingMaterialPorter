using System;
using System.Security.Cryptography;
using System.Text;
using CUE4Parse.UE4.Assets.Exports;
using CUE4Parse.UE4.Assets.Exports.StaticMesh;

namespace FortnitePorting.Exporting.Context;

public partial class ExportContext
{
    // A mesh nested in a level (each water body's WaterInfoMesh_0) shares its name with others in that level:
    // its file gets a suffix from its full path, or every body would read the first one written.
    private static string MPNestedSuffix(UObject? obj)
    {
        if (obj is not UStaticMesh) return "";
        var path = obj.GetPathName();
        return path.Contains(':') ? "-" + Convert.ToHexString(SHA1.HashData(Encoding.UTF8.GetBytes(path)))[..6].ToLowerInvariant() : "";
    }

    private static string MPNestedPath(UObject asset, bool embeddedAsset, string path)
    {
        var suffix = MPNestedSuffix(asset);
        return suffix.Length == 0 || !embeddedAsset ? path : $"{asset.Owner!.Name}/{asset.Name}{suffix}.{asset.Name}{suffix}";
    }
}
