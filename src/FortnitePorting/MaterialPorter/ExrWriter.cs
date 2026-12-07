using System;
using System.IO;
using System.Text;
using CUE4Parse.UE4.Assets.Exports.Texture;
using CUE4Parse_Conversion.Textures;

namespace FortnitePorting.MaterialPorter;

/// <summary>
/// Float textures as uncompressed OpenEXR (32-bit float RGBA), for Blender. CUE4Parse's Radiance .hdr has no alpha and
/// no sign: a pivot painter texture's negative positions wrapped to large ones and its alpha (branch extent, level
/// mask) read 1, so tree wind turned about wrong pivots.
/// </summary>
public static class ExrWriter
{
    /// <summary>The float formats CUE4Parse's .hdr writer takes (null for any other).</summary>
    public static byte[]? Encode(CTexture ct)
    {
        var half = ct.PixelFormat is EPixelFormat.PF_R16F or EPixelFormat.PF_FloatRGB or EPixelFormat.PF_FloatRGBA;
        var single = ct.PixelFormat is EPixelFormat.PF_R32_FLOAT or EPixelFormat.PF_R32G32B32F or EPixelFormat.PF_A32B32G32R32F;
        if (!half && !single || ct.Data == null
            || !PixelFormatUtils.PixelFormats.TryGetValue(ct.PixelFormat, out var info)) return null;
        int w = ct.Width, h = ct.Height, n = info.NumComponents, size = half ? 2 : 4;
        if (ct.Data.Length < (long) w * h * n * size) return null;
        var flip = ct.PixelFormat == EPixelFormat.PF_A32B32G32R32F;

        float Read(int pixel, int c)
        {
            var at = (pixel * n + (flip ? n - 1 - c : c)) * size;
            return half ? (float) BitConverter.ToHalf(ct.Data, at) : BitConverter.ToSingle(ct.Data, at);
        }

        // RGBA per pixel: one channel is grey, alpha 1 where there's none
        float Channel(int pixel, int c) => n == 1 ? (c == 3 ? 1f : Read(pixel, 0)) : c < n ? Read(pixel, c) : c == 3 ? 1f : 0f;

        using var s = new MemoryStream();
        using var o = new BinaryWriter(s);
        o.Write(20000630);          // magic
        o.Write(2);                 // version 2, single-part scanline
        void Attr(string name, string type, byte[] value)
        {
            o.Write(Encoding.ASCII.GetBytes(name + "\0" + type + "\0"));
            o.Write(value.Length);
            o.Write(value);
        }
        byte[] Ints(params int[] v) { var b = new byte[v.Length * 4]; Buffer.BlockCopy(v, 0, b, 0, b.Length); return b; }
        byte[] Floats(params float[] v) { var b = new byte[v.Length * 4]; Buffer.BlockCopy(v, 0, b, 0, b.Length); return b; }

        // channels in EXR's (alphabetical) order, each FLOAT (2), linear 0, sampling 1x1
        var names = new[] { "A", "B", "G", "R" };
        var order = new[] { 3, 2, 1, 0 };
        using (var cl = new MemoryStream())
        {
            foreach (var name in names)
            {
                cl.Write(Encoding.ASCII.GetBytes(name + "\0"));
                cl.Write(Ints(2, 0, 1, 1));
            }
            cl.WriteByte(0);
            Attr("channels", "chlist", cl.ToArray());
        }
        Attr("compression", "compression", new byte[] { 0 });
        Attr("dataWindow", "box2i", Ints(0, 0, w - 1, h - 1));
        Attr("displayWindow", "box2i", Ints(0, 0, w - 1, h - 1));
        Attr("lineOrder", "lineOrder", new byte[] { 0 });
        Attr("pixelAspectRatio", "float", Floats(1f));
        Attr("screenWindowCenter", "v2f", Floats(0f, 0f));
        Attr("screenWindowWidth", "float", Floats(1f));
        o.Write((byte) 0);

        // the line offset table, then one line per block: y, byte count, each channel's row
        var line = w * 4 * 4;
        var start = s.Position + 8L * h;
        for (var y = 0; y < h; y++) o.Write(start + (long) y * (8 + line));
        for (var y = 0; y < h; y++)
        {
            o.Write(y);
            o.Write(line);
            foreach (var c in order)
                for (var x = 0; x < w; x++)
                    o.Write(Channel(y * w + x, c));
        }
        o.Flush();
        return s.ToArray();
    }
}
