using System;
using System.Collections.Generic;
using System.IO;
using CUE4Parse.UE4.Assets.Exports.Texture;

namespace FortnitePorting.Exporting.MaterialPorter;

/// <summary>A Bridge export's textures for UE as the game cooked them: the block-compressed mips copied into a DDS
/// (DX10 header, the whole chain) next to where the PNG goes, so UE needs neither a PNG decode nor its own compression.
/// The texture's sRGB flag and sampler stay UE's to set; a format UE's sampler can't take falls back to the PNG.</summary>
public static class CookedDds
{
    // the game's block formats as DXGI numbers (UNORM: sRGB is the UE texture's flag)
    static readonly Dictionary<string, uint> Formats = new()
    {
        ["PF_DXT1"] = 71, ["PF_DXT3"] = 74, ["PF_DXT5"] = 77, ["PF_BC4"] = 80, ["PF_BC5"] = 83, ["PF_BC6H"] = 95, ["PF_BC7"] = 98,
    };

    public static string PathFor(string png) => Path.ChangeExtension(png, "dds");

    /// <summary>Whether this texture has a cooked block format a DDS can carry (2D, not virtual textured).</summary>
    public static bool Applies(UTexture texture) => texture is UTexture2D { PlatformData: { VTData: null } pd }
                                                    && Formats.ContainsKey(pd.PixelFormat ?? "");

    // formats UE reads from the DDS alone; the others keep their PNG for UE's fallback (BC5 too: under a colour
    // sampler UE can't use cooked BC5 data)
    static readonly HashSet<string> WithoutPng = ["PF_DXT1", "PF_DXT3", "PF_DXT5", "PF_BC7"];

    /// <summary>Whether a Bridge export can write only the DDS, no PNG.</summary>
    public static bool DdsOnly(UTexture texture) => Applies(texture) && WithoutPng.Contains(texture.PlatformData.PixelFormat!);

    /// <summary>Whether the DDS at `png`'s place is at least this size (its header only).</summary>
    public static bool AtLeast(string png, (int X, int Y) size)
    {
        var file = PathFor(png);
        if (!File.Exists(file)) return false;
        using var f = new BinaryReader(File.OpenRead(file));
        if (f.BaseStream.Length < 20 || f.ReadUInt32() != 0x20534444u) return false;
        f.ReadUInt32(); f.ReadUInt32();
        var (height, width) = (f.ReadUInt32(), f.ReadUInt32());
        return width >= size.X && height >= size.Y;
    }

    /// <summary>Writes the DDS: the largest mip with data under the cap (0: none), then each half-size one after it.
    /// False when no mip has data.</summary>
    public static bool Write(UTexture texture, string png, int cap)
    {
        if (!Applies(texture)) return false;
        var pd = texture.PlatformData;
        FTexture2DMipMap? top = null;
        foreach (var mip in pd.Mips)
            if ((cap <= 0 || Math.Max(mip.SizeX, mip.SizeY) <= cap) && mip.EnsureValidBulkData(null, 0)) { top = mip; break; }
        if (top?.BulkData?.Data is not { Length: > 0 } first) return false;

        var chain = new List<byte[]> { first };
        var (w, h) = (top.SizeX, top.SizeY);
        var after = false;
        foreach (var next in pd.Mips)
        {
            if (!after) { after = next == top; continue; }
            if (next.SizeX != Math.Max(1, w / 2) || next.SizeY != Math.Max(1, h / 2)
                || !next.EnsureValidBulkData(null, 0) || next.BulkData?.Data is not { Length: > 0 } data) break;
            chain.Add(data);
            (w, h) = (next.SizeX, next.SizeY);
        }

        var file = PathFor(png);
        Directory.CreateDirectory(Path.GetDirectoryName(file)!);
        using var f = new BinaryWriter(File.Create(file));
        f.Write(0x20534444u);                                   // "DDS "
        f.Write(124u);
        f.Write(0x1u | 0x2u | 0x4u | 0x1000u | 0x80000u | 0x20000u);     // caps, height, width, pixel format, linear size, mip count
        f.Write((uint) top.SizeY);
        f.Write((uint) top.SizeX);
        f.Write((uint) first.Length);
        f.Write(0u);                                            // depth
        f.Write((uint) chain.Count);
        for (var i = 0; i < 11; i++) f.Write(0u);
        f.Write(32u); f.Write(0x4u); f.Write(0x30315844u);     // pixel format: "DX10"
        for (var i = 0; i < 5; i++) f.Write(0u);
        f.Write(0x1000u | 0x400008u); f.Write(0u); f.Write(0u); f.Write(0u); f.Write(0u);     // texture, mipmap, complex
        f.Write(Formats[pd.PixelFormat!]); f.Write(3u); f.Write(0u); f.Write(1u); f.Write(0u);  // DXGI format, 2D, one
        foreach (var mip in chain) f.Write(mip);
        return true;
    }
}
