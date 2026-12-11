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
    public sealed record BasePass(string Platform, string VertexFactory, string PixelType, byte[] Pixel, string VertexType, byte[] Vertex);

    static readonly object LibLock = new();
    static IFileProvider libProvider;
    static List<(Lib Lib, string File)> libs;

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
        return new BasePass(map.ShaderPlatform.ToString(), "FLocalVertexFactory", ps.Type, Container(code(ps.S.ResourceIndex)),
            vs.Type, vs.S == null ? null : Container(code(vs.S.ResourceIndex)));
    }

    /// <summary>A map's shader code by resource index: inline, or from the shader library its resource hash names.</summary>
    public static Func<int, byte[]> CodeOf(IFileProvider provider, FMaterialShaderMap map)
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
        var hit = Libraries(provider).Select(l => (l.Lib, Index: Array.IndexOf(l.Lib.ShaderMapHashes, hash?[..16]))).FirstOrDefault(x => x.Index >= 0);
        if (hit.Lib == null) return _ => null;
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

    /// <summary>The DXIL container ("DXBC" header, size at +24) inside a shader's code, which carries a platform header first.</summary>
    public static byte[] Container(byte[] code)
    {
        if (code == null) return null;
        var at = code.AsSpan().IndexOf("DXBC"u8);
        if (at < 0) return null;
        var size = BitConverter.ToInt32(code, at + 24);
        return size > 0 && at + size <= code.Length ? code[at..(at + size)] : null;
    }

    /// <summary>Every mounted shader library, parsed once per provider (an island mounts its own).</summary>
    public static List<(Lib Lib, string File)> Libraries(IFileProvider provider, Action<string, Lib, Exception> each = null)
    {
        lock (LibLock)
        {
            var files = provider.Files.Where(f => f.Key.EndsWith(".ushaderbytecode", StringComparison.OrdinalIgnoreCase)).ToList();
            if (libProvider == provider && libs != null && libs.Count == files.Count && each == null) return libs;
            var parsed = new List<(Lib, string)>();
            foreach (var f in files)
            {
                try
                {
                    var data = f.Value.Read();
                    var lib = new Lib(new FByteArchive(f.Key, data, provider.Versions) { Position = 4 }, BitConverter.ToUInt32(data, 0));
                    parsed.Add((lib, f.Key));
                    each?.Invoke(f.Key, lib, null);
                }
                catch (Exception e) { each?.Invoke(f.Key, null, e); }
            }
            (libProvider, libs) = (provider, parsed);
            return parsed;
        }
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
