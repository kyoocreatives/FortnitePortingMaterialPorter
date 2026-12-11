#if DEBUG
#nullable disable
using System;
using System.Collections.Generic;
using System.Collections.Specialized;
using System.IO;
using System.Linq;
using CUE4Parse.Compression;
using CUE4Parse.FileProvider;
using CUE4Parse.UE4.Assets.Exports.Material;
using CUE4Parse.UE4.IO;
using CUE4Parse.UE4.IO.Objects;
using CUE4Parse.UE4.Readers;
using CUE4Parse.UE4.Shaders;
using CUE4Parse.UE4.Objects.Core.Misc;
using Newtonsoft.Json.Linq;

namespace FortnitePorting.MaterialPorter;

// Spike (fork-shader-code): a cooked master's compiled shaders, written out as DXIL containers.
// ?path=<master object path>&out=<folder>&freq=Pixel (default) | all
public static class ShaderCodeRoute
{
    static string Name(FHashedName n) => HashedNamesProvider.TryGetEntry(n.Hash, out var s) ? s : n.Hash.ToString("X16");

    public static JObject Run(IFileProvider provider, NameValueCollection query)
    {
        try { return RunInner(provider, query); }
        catch (Exception e) { return new JObject { ["exception"] = e.ToString() }; }
    }

    static JObject RunInner(IFileProvider provider, NameValueCollection query)
    {
        var master = query["path"] ?? throw new ArgumentException("path missing");
        if (query["hints"] == "1")
        {
            // ShaderMapHints as island materials use it
            var m = provider.LoadPackageObject<UMaterial>(master);
            var hints = ShaderMapHints.From(provider, master, m, Array.Empty<string>());
            return hints == null ? new JObject { ["hints"] = null } : JObject.FromObject(hints);
        }
        var outDir = query["out"] ?? throw new ArgumentException("out missing");
        var allFreq = query["freq"] == "all";
        Directory.CreateDirectory(outDir);
        var debug = new JObject();
        var maps = ReadMaps(provider, master, debug);
        var result = new JObject { ["maps"] = maps.Count, ["debug"] = debug };
        var mapsOut = new JArray();
        result["shader_maps"] = mapsOut;
        Dictionary<string, (Lib Lib, string File)> libs = null;

        for (var mi = 0; mi < maps.Count; mi++)
        {
            var map = maps[mi];
            var content = map.Content as FMaterialShaderMapContent;
            var shaders = new List<(FShader S, string Vf)>();
            if (content != null)
            {
                shaders.AddRange(content.Shaders.Where(s => s != null).Select(s => (s, "")));
                foreach (var mesh in content.OrderedMeshShaderMaps ?? Array.Empty<FMeshMaterialShaderMap>())
                    if (mesh != null) shaders.AddRange(mesh.Shaders.Where(s => s != null).Select(s => (s, Name(mesh.VertexFactoryTypeName))));
            }
            var m = new JObject
            {
                ["platform"] = map.ShaderPlatform.ToString(),
                ["inline_code"] = map.Code != null,
                ["resource_hash"] = map.ResourceHash?.ToString() ?? map.Code?.ResourceHash.ToString(),
                ["shader_count"] = shaders.Count,
            };
            mapsOut.Add(m);

            // the code of each shader by its ResourceIndex
            Func<int, (byte[] Code, string Freq)> codeOf;
            if (map.Code != null)
            {
                var code = map.Code;
                codeOf = i =>
                {
                    if (code.ShaderCodeResources.Length > i)
                    {
                        var r = code.ShaderCodeResources[i];
                        return (r.Code.Data, r.Header.Frequency.ToString());
                    }
                    if (code.ShaderEntries.Length > i)
                    {
                        var e = code.ShaderEntries[i];
                        var data = e.Code.Length == e.UncompressedSize ? e.Code : Compression.Decompress(e.Code, e.UncompressedSize, CompressionMethod.Oodle);
                        return (data, e.Frequency.ToString());
                    }
                    return (null, "?");
                };
            }
            else
            {
                libs ??= LoadLibraries(provider, result, query["dumplib"] == "1" ? outDir : null);
                var hash = map.ResourceHash?.ToString();
                var hit = libs.Values.Select(l => (l.Lib, l.File, Index: Array.IndexOf(l.Lib.ShaderMapHashes, hash?[..16])))
                    .FirstOrDefault(x => x.Index >= 0);
                if (hit.Lib == null) { m["error"] = "resource hash in no shader library"; continue; }
                m["library"] = hit.File;
                m["library_info"] = result["libraries"]?.FirstOrDefault(n => n.ToString().StartsWith(hit.File + " "))?.ToString();
                var entry = hit.Lib.ShaderMapEntries[hit.Index];
                m["map_entry"] = $"index={hit.Index} offset={entry.ShaderIndicesOffset} num={entry.NumShaders}";
                var groupCache = new Dictionary<uint, byte[]>();
                codeOf = i =>
                {
                    if (i < 0 || i >= entry.NumShaders) return (null, "?");
                    var shaderIndex = hit.Lib.ShaderIndices[entry.ShaderIndicesOffset + i];
                    var se = hit.Lib.ShaderEntries[shaderIndex];
                    if (!groupCache.TryGetValue(se.ShaderGroupIndex, out var group))
                        groupCache[se.ShaderGroupIndex] = group = ReadGroup(provider, hit.Lib, se.ShaderGroupIndex);
                    if (group == null) return (null, se.Frequency.ToString());
                    // a shader runs to the next one's start in its group
                    var g = hit.Lib.ShaderGroupEntries[se.ShaderGroupIndex];
                    var end = (uint) group.Length;
                    for (var k = 0; k < g.NumShaders; k++)
                    {
                        var other = hit.Lib.ShaderEntries[hit.Lib.ShaderIndices[g.ShaderIndicesOffset + k]];
                        if (other.UncompressedOffsetInGroup > se.UncompressedOffsetInGroup && other.UncompressedOffsetInGroup < end) end = (uint) other.UncompressedOffsetInGroup;
                    }
                    return (group[(int) se.UncompressedOffsetInGroup..(int) end], se.Frequency.ToString());
                };
            }

            var list = new JArray();
            m["shaders"] = list;
            foreach (var (s, vf) in shaders)
            {
                var type = Name(s.Type);
                byte[] code; string freq;
                try { (code, freq) = codeOf(s.ResourceIndex); }
                catch (Exception e) { list.Add(new JObject { ["type"] = type, ["vf"] = vf, ["resource"] = s.ResourceIndex, ["error"] = e.Message }); continue; }
                var item = new JObject { ["type"] = type, ["vf"] = vf, ["resource"] = s.ResourceIndex, ["freq"] = freq, ["bytes"] = code?.Length ?? 0 };
                list.Add(item);
                if (code == null || (!allFreq && freq != "SF_Pixel")) continue;
                var dxbc = code.AsSpan().IndexOf("DXBC"u8);
                item["dxbc_at"] = dxbc;
                var file = Path.Combine(outDir, $"m{mi}_{s.ResourceIndex:D3}_{Safe(type)}_{Safe(vf)}.{(dxbc >= 0 ? "dxil" : "bin")}");
                var blob = code;
                if (dxbc >= 0)
                {
                    var size = BitConverter.ToInt32(code, dxbc + 24);
                    if (size > 0 && dxbc + size <= code.Length) blob = code[dxbc..(dxbc + size)];
                }
                File.WriteAllBytes(file, blob);
                item["file"] = file;
            }
        }
        return result;
    }

    // ShaderMapHints.ReadMaps, but a content that fails late (UE 6 layouts) keeps what it read, and the
    // code reference after it is still read (it sits outside the frozen content).
    static List<FMaterialShaderMap> ReadMaps(IFileProvider provider, string master, JObject debug)
    {
        var maps = new List<FMaterialShaderMap>();
        var path = master.LastIndexOf('.') > master.LastIndexOf('/') ? master[..master.LastIndexOf('.')] : master;
        if (!provider.TrySavePackage(path, out var files)) { debug["error"] = "package not found"; return maps; }
        var data = files.Where(f => !f.Key.EndsWith(".o.uasset", StringComparison.OrdinalIgnoreCase))
            .OrderBy(f => f.Key.EndsWith(".uasset", StringComparison.OrdinalIgnoreCase) ? 0 : 1).SelectMany(f => f.Value).ToArray();
        var marker = System.Text.Encoding.ASCII.GetBytes("FMaterialShaderMapContent\0");
        var at = data.AsSpan().IndexOf(marker);
        debug["marker_at"] = at;
        if (at < 12) return maps;
        var num = BitConverter.ToInt32(data, at - 12);
        debug["num_maps"] = num;
        var ar = new FByteArchive("shader maps", data, provider.Versions) { Position = at - 8 };
        var proxy = new NumberedProxyReader(ar);
        for (var i = 0; i < num && i < 16; i++)
        {
            try
            {
                if (!proxy.ReadBoolean() || !proxy.ReadBoolean()) continue;
                var map = new FMaterialShaderMap();
                map.FrozenArchive = new FMemoryImageResult();
                map.FrozenArchive.LoadFromArchive(proxy, map.PointerTable);
                try
                {
                    map.Content.Deserialize(new FMemoryImageArchive(new FByteArchive("FShaderMapContent", map.FrozenArchive.FrozenObject, proxy.Versions))
                        { Names = (Dictionary<int, (global::CUE4Parse.UE4.Objects.UObject.FName, bool)>) typeof(FMemoryImageResult).GetMethod("GetNames", System.Reflection.BindingFlags.NonPublic | System.Reflection.BindingFlags.Instance)!.Invoke(map.FrozenArchive, null), PointerTable = map.PointerTable });
                }
                catch (Exception e) { debug["content_error_" + i] = string.Join(" | ", e.ToString().Split((char) 10).Take(12)); }
                var share = proxy.ReadBoolean();
                if (proxy.bUseNewFormat)
                {
                    var platform = proxy.ReadFString();
                    Enum.TryParse("SP_" + platform, out map.ShaderPlatform);
                }
                if (share) map.ResourceHash = new FSHAHash(proxy, 8);
                else map.Code = new FShaderMapResourceCode(proxy);
                maps.Add(map);
                _ = new FMaterialShaderMapId(proxy);      // UE 6: the id follows each map
            }
            catch (Exception e) { debug["map_error_" + i] = e.GetType().Name + ": " + e.Message.Split('\n')[0]; break; }
        }
        return maps;
    }

    static string Safe(string s) => new string((s ?? "").Select(c => char.IsLetterOrDigit(c) ? c : '_').ToArray());

    static Dictionary<string, (Lib, string)> LoadLibraries(IFileProvider provider, JObject result, string dump)
    {
        var libs = new Dictionary<string, (Lib, string)>();
        var names = new JArray();
        foreach (var f in provider.Files.Where(f => f.Key.EndsWith(".ushaderbytecode", StringComparison.OrdinalIgnoreCase)))
        {
            try
            {
                var data = f.Value.Read();
                if (dump != null) File.WriteAllBytes(Path.Combine(dump, Path.GetFileName(f.Key)), data);
                var version = BitConverter.ToUInt32(data, 0);
                var ar = new FByteArchive(f.Key, data, provider.Versions) { Position = 4 };
                var io = new Lib(ar, version);
                libs[f.Key] = (io, f.Key);
                names.Add($"{f.Key} v{version} maps={io.ShaderMapHashes.Length}/{io.ShaderMapEntries.Length} shaders={io.ShaderHashCount}/{io.ShaderEntries.Length} groups={io.ShaderGroupEntries.Length}/{io.ShaderGroupIoHashes.Length} "
                          + $"indices={io.ShaderIndices.Length} maxIndex={io.ShaderIndices.DefaultIfEmpty().Max()} maxGroup={io.ShaderEntries.Select(e => e.ShaderGroupIndex).DefaultIfEmpty().Max()} "
                          + $"maxMapEnd={io.ShaderMapEntries.Select(e => (long) e.ShaderIndicesOffset + e.NumShaders).DefaultIfEmpty().Max()} left={data.Length - ar.Position}");
            }
            catch (Exception e) { names.Add(f.Key + " ! " + e.GetType().Name + ": " + e.Message); }
        }
        result["libraries"] = names;
        return libs;
    }

    static byte[] ReadGroup(IFileProvider provider, Lib lib, uint groupIndex)
    {
        var id = lib.ShaderGroupIoHashes[groupIndex];
        var g = lib.ShaderGroupEntries[groupIndex];
        foreach (var reader in ((global::CUE4Parse.FileProvider.Vfs.AbstractVfsFileProvider) provider).MountedVfs.OfType<IoStoreReader>())
        {
            if (!reader.DoesChunkExist(id)) continue;
            var raw = reader.Read(id);
            if (g.CompressedSize == g.UncompressedSize) return raw;
            return Compression.Decompress(raw, 0, (int) g.CompressedSize, (int) g.UncompressedSize, CompressionMethod.Oodle);
        }
        return null;
    }
}
// The IoStore shader library header. Fortnite 44.00 writes version 3: UE 5.8's version 1 with 8-byte hashes and
// a fifth (so far always 0) field in each group entry.
public sealed class Lib
{
    public readonly string[] ShaderMapHashes;
    public readonly int ShaderHashCount;
    public readonly FIoChunkId[] ShaderGroupIoHashes;
    public readonly FIoStoreShaderMapEntry[] ShaderMapEntries;
    public readonly FIoStoreShaderCodeEntry[] ShaderEntries;
    public readonly Group[] ShaderGroupEntries;
    public readonly uint[] ShaderIndices;

    public readonly record struct Group(uint ShaderIndicesOffset, uint NumShaders, uint UncompressedSize, uint CompressedSize);

    public Lib(FArchive Ar, uint version)
    {
        ShaderMapHashes = Ar.ReadArray(() => Convert.ToHexString(Ar.ReadBytes(8)));
        ShaderHashCount = Ar.ReadArray(() => Ar.ReadBytes(8)).Length;
        ShaderGroupIoHashes = Ar.ReadArray<FIoChunkId>();
        ShaderMapEntries = Ar.ReadArray<FIoStoreShaderMapEntry>();
        ShaderEntries = Ar.ReadArray<FIoStoreShaderCodeEntry>();
        ShaderGroupEntries = Ar.ReadArray(() =>
        {
            var g = new Group(Ar.Read<uint>(), Ar.Read<uint>(), Ar.Read<uint>(), Ar.Read<uint>());
            if (version >= 3) Ar.Read<uint>();
            return g;
        });
        ShaderIndices = Ar.ReadArray<uint>();
    }
}
#endif
