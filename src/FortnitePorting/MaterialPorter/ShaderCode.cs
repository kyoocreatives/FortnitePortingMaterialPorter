#nullable disable
using System;
using System.Collections.Generic;
using System.Linq;
using CUE4Parse.Compression;
using CUE4Parse.FileProvider;
using CUE4Parse.UE4.Assets.Exports.Material;
using CUE4Parse.UE4.IO;
using CUE4Parse.UE4.IO.Objects;
using CUE4Parse.UE4.Readers;
using CUE4Parse.UE4.Shaders;

namespace FortnitePorting.MaterialPorter;

/// <summary>A cooked master's compiled base pass shaders (DXIL containers), for the UE bridge to translate.</summary>
public static class ShaderCode
{
    public sealed record BasePass(string Platform, string VertexFactory, string PixelType, byte[] Pixel, string VertexType, byte[] Vertex,
        Binds PixelBinds = null, Binds VertexBinds = null, Pass Depth = null, string Note = null);

    /// <summary>Another pass's shaders: a masked material's depth prepass clips by its opacity mask, the base pass doesn't.</summary>
    public sealed record Pass(string PixelType, byte[] Pixel, Binds PixelBinds, string VertexType, byte[] Vertex, Binds VertexBinds);

    /// <summary>A shader's global uniform buffers ("register:name") and where each of their textures, SRVs and samplers
    /// is bound, from the code's resource table (token streams as UE writes them).</summary>
    public sealed record Binds(string[] Buffers, uint[] Textures, uint[] Srvs, uint[] Samplers);

    static readonly object LibLock = new();
    static IFileProvider libProvider;
    static List<(Lib Lib, string File)> libs;
    static Dictionary<string, (Lib Lib, int Index)> byHash;
    static int libSources;

    public static string Name(FHashedName n) => HashedNamesProvider.TryGetEntry(n.Hash, out var s) ? s : n.Hash.ToString("X16");

    /// <summary>The SM6 base pass pixel and vertex shaders of the local vertex factory, or null when the master has none.</summary>
    public static BasePass Read(IFileProvider provider, string master)
    {
        var maps = ShaderMapHints.ReadMaps(provider, master, null);
        var map = maps.FirstOrDefault(m => m.ShaderPlatform.ToString().Contains("SM6")) ?? maps.FirstOrDefault();
        if (map?.Content is not FMaterialShaderMapContent content) return null;
        var mesh = (content.OrderedMeshShaderMaps ?? []).FirstOrDefault(m => m != null && Name(m.VertexFactoryTypeName) == "FLocalVertexFactory");
        if (mesh == null) return null;
        var shaders = mesh.Shaders.Where(s => s != null).Select(s => (S: s, Type: Name(s.Type))).ToList();
        // the lightmap policy without baked lighting first: bridge scenes are lit dynamically
        string Policy(string type) => type[(type.IndexOf('F') is var i and >= 0 ? i : 0)..];
        var ps = shaders.Where(s => s.Type.StartsWith("TBasePassPS")).OrderBy(s => s.Type.Contains("FNoLightMapPolicy") ? 0 : 1).FirstOrDefault();
        if (ps.S == null) return null;
        var vs = shaders.FirstOrDefault(s => s.Type.StartsWith("TBasePassVS") && Policy(s.Type) == Policy(ps.Type));
        var code = CodeOf(provider, map);
        var psCode = code(ps.S.ResourceIndex);
        var vsCode = vs.S == null ? null : code(vs.S.ResourceIndex);
        Pass depth = null;
        var dps = shaders.FirstOrDefault(s => s.Type.Contains("DepthOnlyPS"));
        var dvs = shaders.Where(s => s.Type.Contains("DepthOnlyVS")).OrderBy(s => s.Type.Contains("true") ? 1 : 0).FirstOrDefault();
        if (dps.S != null && dvs.S != null)
        {
            var dpsCode = code(dps.S.ResourceIndex);
            var dvsCode = code(dvs.S.ResourceIndex);
            depth = new Pass(dps.Type, Container(dpsCode), BindsOf(dps.S, dpsCode), dvs.Type, Container(dvsCode), BindsOf(dvs.S, dvsCode));
        }
        return new BasePass(map.ShaderPlatform.ToString(), "FLocalVertexFactory", ps.Type, Container(psCode),
            vs.Type, Container(vsCode), BindsOf(ps.S, psCode), vs.S == null ? null : BindsOf(vs.S, vsCode), depth,
            psCode == null ? Missing(provider, map) : Container(psCode) == null ? "no DXIL container in the pixel shader's code" : null);
    }

    /// <summary>The resource table D3D shader code starts with (FShaderResourceTable), entries split into their fields.</summary>
    public static Binds BindsOf(FShader shader, byte[] code)
    {
        if (code == null) return null;
        try
        {
            var at = 0;
            uint U() { var v = BitConverter.ToUInt32(code, at); at += 4; return v; }
            // each map is a token stream: one offset per uniform buffer index (0: none), the entries
            // (buffer index << 24 | resource index << 8 | register), an end token
            uint[] List()
            {
                var raw = new uint[(int) U()];
                for (var i = 0; i < raw.Length; i++) raw[i] = U();
                return raw;
            }
            U();                        // ResourceTableBits
            var srvs = List();
            var samplers = List();
            List();                     // UAVs
            List();                     // layout hashes
            var textures = List();
            var structs = shader.UniformBufferParameterStructs ?? [];
            var slots = shader.UniformBufferParameters ?? [];
            var names = structs.Select((n, i) => (i < slots.Length ? slots[i].BaseIndex + ":" : "") + Name(n)).ToArray();
            return new Binds(names, textures, srvs, samplers);
        }
        catch (Exception e) when (e is ArgumentException or IndexOutOfRangeException) { return null; }
    }

    /// <summary>A map's shader code by resource index: inline, or from the shader library its resource hash names.</summary>
    public static Func<int, byte[]> CodeOf(IFileProvider provider, FShaderMapBase map)
    {
        if (map.Code is { } inline)
        {
            return i =>
            {
                if (inline.ShaderCodeResources.Length > i) return inline.ShaderCodeResources[i].Code.Data;
                if (inline.ShaderEntries.Length <= i) return null;
                var e = inline.ShaderEntries[i];
                return e.Code.Length == e.UncompressedSize ? e.Code : Compression.Decompress(e.Code, e.UncompressedSize, CompressionMethod.Oodle);
            };
        }
        var hash = map.ResourceHash?.ToString();
        Libraries(provider);
        if (hash == null || !byHash.TryGetValue(hash[..16], out var hit)) return _ => null;
        var entry = hit.Lib.ShaderMapEntries[hit.Index];
        var groups = new Dictionary<uint, byte[]>();
        return i =>
        {
            if (i < 0 || i >= entry.NumShaders) return null;
            var se = hit.Lib.ShaderEntries[hit.Lib.ShaderIndices[entry.ShaderIndicesOffset + i]];
            if (!groups.TryGetValue(se.ShaderGroupIndex, out var group)) groups[se.ShaderGroupIndex] = group = ReadGroup(provider, hit.Lib, se.ShaderGroupIndex);
            if (group == null) return null;
            // a shader runs to the next one's start in its group
            var g = hit.Lib.ShaderGroupEntries[se.ShaderGroupIndex];
            var end = (uint) group.Length;
            for (var k = 0; k < g.NumShaders; k++)
            {
                var other = hit.Lib.ShaderEntries[hit.Lib.ShaderIndices[g.ShaderIndicesOffset + k]];
                if (other.UncompressedOffsetInGroup > se.UncompressedOffsetInGroup && other.UncompressedOffsetInGroup < end) end = (uint) other.UncompressedOffsetInGroup;
            }
            return group[(int) se.UncompressedOffsetInGroup..(int) end];
        };
    }

    /// <summary>Why a map's shader code reads as nothing.</summary>
    static string Missing(IFileProvider provider, FShaderMapBase map)
    {
        if (map.Code != null) return "inline code without this shader";
        var hash = map.ResourceHash?.ToString();
        if (hash == null) return "no resource hash";
        Libraries(provider);
        if (!byHash.TryGetValue(hash[..16], out var hit)) return $"shader map {hash[..16]} in none of {libs.Count} libraries";
        return $"shader map in {libs.FirstOrDefault(l => l.Lib == hit.Lib).File}, its group not read (missing chunk or compression)";
    }

    /// <summary>The DXIL container ("DXBC" header, size at +24) inside a shader's code, which carries a platform header first.</summary>
    public static byte[] Container(byte[] code)
    {
        if (code == null) return null;
        var at = code.AsSpan().IndexOf("DXBC"u8);
        if (at < 0) return null;
        var size = BitConverter.ToInt32(code, at + 24);
        return size > 0 && at + size <= code.Length ? code[at..(at + size)] : null;
    }

    /// <summary>
    /// Every mounted shader library, parsed once per provider (an island mounts its own): the named .ushaderbytecode files
    /// (Global, Chunk0, UEFN, islands) and the unnamed ShaderCodeLibrary chunks every game container carries (pakchunk20...).
    /// </summary>
    public static List<(Lib Lib, string File)> Libraries(IFileProvider provider, Action<string, Lib, Exception> each = null)
    {
        lock (LibLock)
        {
            var files = provider.Files.Where(f => f.Key.EndsWith(".ushaderbytecode", StringComparison.OrdinalIgnoreCase)).ToList();
            var readers = ((global::CUE4Parse.FileProvider.Vfs.AbstractVfsFileProvider) provider).MountedVfs.OfType<IoStoreReader>().ToList();
            if (libProvider == provider && libs != null && libSources == files.Count + readers.Count && each == null) return libs;
            var parsed = new List<(Lib, string)>();
            void Add(string name, Func<byte[]> read)
            {
                try
                {
                    var data = read();
                    var lib = new Lib(new FByteArchive(name, data, provider.Versions) { Position = 4 }, BitConverter.ToUInt32(data, 0));
                    parsed.Add((lib, name));
                    each?.Invoke(name, lib, null);
                }
                catch (Exception e) { each?.Invoke(name, null, e); }
            }
            foreach (var f in files) Add(f.Key, () => f.Value.Read());
            foreach (var reader in readers)
                foreach (var id in reader.TocResource.ChunkIds)
                    if (id.ChunkType == (byte) EIoChunkType5.ShaderCodeLibrary)
                        Add($"{reader.Name}#{id.ChunkId:X16}", () => reader.Read(id));
            var index = new Dictionary<string, (Lib, int)>();
            foreach (var (lib, _) in parsed)
                for (var i = 0; i < lib.ShaderMapHashes.Length; i++)
                    index.TryAdd(lib.ShaderMapHashes[i], (lib, i));
            (libProvider, libs, byHash, libSources) = (provider, parsed, index, files.Count + readers.Count);
            return parsed;
        }
    }

    // a group's chunk can be listed by more than one container (an on-demand copy without its data): the first that reads wins
    static byte[] ReadGroup(IFileProvider provider, Lib lib, uint groupIndex)
    {
        var id = lib.ShaderGroupIoHashes[groupIndex];
        var g = lib.ShaderGroupEntries[groupIndex];
        foreach (var reader in ((global::CUE4Parse.FileProvider.Vfs.AbstractVfsFileProvider) provider).MountedVfs.OfType<IoStoreReader>())
        {
            if (!reader.DoesChunkExist(id)) continue;
            try
            {
                var raw = reader.Read(id);
                if (g.CompressedSize == g.UncompressedSize) return raw;
                return Compression.Decompress(raw, 0, (int) g.CompressedSize, (int) g.UncompressedSize, CompressionMethod.Oodle);
            }
            catch (Exception)
            {
                // SM6 groups of game containers use another compression (header 0C 06): not read yet
            }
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
