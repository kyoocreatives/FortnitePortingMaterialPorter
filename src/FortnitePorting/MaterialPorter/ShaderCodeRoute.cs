#if DEBUG
#nullable disable
using System;
using System.Collections.Specialized;
using System.IO;
using System.Linq;
using CUE4Parse.FileProvider;
using CUE4Parse.UE4.Assets.Exports.Material;
using CUE4Parse.UE4.Shaders;
using Newtonsoft.Json.Linq;

namespace FortnitePorting.MaterialPorter;

// fork-shader-code: a cooked master's compiled shaders written out as DXIL containers, or its shader hints.
// ?path=<master object path>&out=<folder>[&freq=all] | &hints=1 | &libs=1 (the mounted shader libraries)
public static class ShaderCodeRoute
{
    public static JObject Run(IFileProvider provider, NameValueCollection query)
    {
        try { return RunInner(provider, query); }
        catch (Exception e) { return new JObject { ["exception"] = e.ToString() }; }
    }

    static JObject RunInner(IFileProvider provider, NameValueCollection query)
    {
        if (query["libs"] == "1")
        {
            var names = new JArray();
            ShaderCode.Libraries(provider, (file, lib, e) => names.Add(lib == null ? file + " ! " + e.Message
                : $"{file} maps={lib.ShaderMapHashes.Length} shaders={lib.ShaderEntries.Length} groups={lib.ShaderGroupEntries.Length}"));
            return new JObject { ["libraries"] = names };
        }
        var master = query["path"] ?? throw new ArgumentException("path missing");
        if (query["hints"] == "1")
        {
            var m = provider.LoadPackageObject<UMaterial>(master);
            var hints = ShaderMapHints.From(provider, master, m, Array.Empty<string>());
            return hints == null ? new JObject { ["hints"] = null } : JObject.FromObject(hints);
        }
        var outDir = query["out"] ?? throw new ArgumentException("out missing");
        var allFreq = query["freq"] == "all";
        Directory.CreateDirectory(outDir);
        var maps = ShaderMapHints.ReadMaps(provider, master, null);
        var mapsOut = new JArray();
        for (var mi = 0; mi < maps.Count; mi++)
        {
            var map = maps[mi];
            var list = new JArray();
            mapsOut.Add(new JObject { ["platform"] = map.ShaderPlatform.ToString(), ["inline_code"] = map.Code != null, ["shaders"] = list });
            if (map.Content is not FMaterialShaderMapContent content) continue;
            var shaders = content.Shaders.Where(s => s != null).Select(s => (S: s, Vf: "")).ToList();
            foreach (var mesh in content.OrderedMeshShaderMaps ?? [])
                if (mesh != null) shaders.AddRange(mesh.Shaders.Where(s => s != null).Select(s => (s, ShaderCode.Name(mesh.VertexFactoryTypeName))));
            var code = ShaderCode.CodeOf(provider, map);
            foreach (var (s, vf) in shaders)
            {
                var type = ShaderCode.Name(s.Type);
                var item = new JObject { ["type"] = type, ["vf"] = vf, ["resource"] = s.ResourceIndex };
                list.Add(item);
                if (!allFreq && !type.Contains("PS")) continue;
                var blob = ShaderCode.Container(code(s.ResourceIndex));
                if (blob == null) { item["error"] = "no code"; continue; }
                var file = Path.Combine(outDir, $"m{mi}_{s.ResourceIndex:D3}_{Safe(type)}_{Safe(vf)}.dxil");
                File.WriteAllBytes(file, blob);
                item["file"] = file;
            }
        }
        return new JObject { ["shader_maps"] = mapsOut };
    }

    static string Safe(string s) => new string((s ?? "").Select(c => char.IsLetterOrDigit(c) ? c : '_').ToArray());
}
#endif
