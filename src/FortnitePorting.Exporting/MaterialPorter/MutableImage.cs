using System.Security.Cryptography;
using global::CUE4Parse.UE4.Assets.Exports.CustomizableObject.Mutable.Images;
using SkiaSharp;
using EFormat = global::CUE4Parse.UE4.Assets.Exports.CustomizableObject.Mutable.Images.EImageFormat;

namespace FortnitePorting.Exporting.MaterialPorter;

/// <summary>An 8-bit RGBA image; a one-channel one repeats its value in R, G and B.</summary>
public sealed class MutableImage(int width, int height, byte[]? pixels = null)
{
    public int Width { get; } = width;
    public int Height { get; } = height;
    public byte[] Pixels { get; } = pixels ?? new byte[width * height * 4];

    public bool IsClear => Pixels.AsSpan().IndexOfAnyExcept((byte)0) < 0;

    /// <summary>A constant image, uncompressed: its raw or run-length encoded bytes.</summary>
    public static MutableImage FromConstant(FImage image)
    {
        var storage = image.DataStorage;
        int w = storage.Size.X, h = storage.Size.Y;
        var data = storage.Buffers[0];
        var channels = storage.ImageFormat switch
        {
            EFormat.L_UByte or EFormat.L_UByteRLE => 1,
            EFormat.RGB_UByte => 3,
            EFormat.RGBA_UByte => 4,
            _ => throw new NotSupportedException("Mutable image format " + storage.ImageFormat),
        };
        if (storage.ImageFormat == EFormat.L_UByteRLE) data = Unpacked(data, w, h);
        var result = new MutableImage(w, h);
        for (var i = 0; i < w * h; i++)
        for (var c = 0; c < 4; c++)
            result.Pixels[i * 4 + c] = c == 3 && channels < 4 ? (byte)255 : data[i * channels + (channels == 1 ? 0 : c)];
        return result;
    }

    // a size and an offset per row, then runs: u16 repeats, u8 literals, the repeated value, the literals
    static byte[] Unpacked(byte[] data, int w, int h)
    {
        var result = new byte[w * h];
        var at = (h + 1) * 4;
        for (var i = 0; i < result.Length;)
        {
            int same = BitConverter.ToUInt16(data, at), literals = data[at + 2];
            result.AsSpan(i, same).Fill(data[at + 3]);
            data.AsSpan(at + 4, literals).CopyTo(result.AsSpan(i + same));
            at += 4 + literals;
            i += same + literals;
        }
        return result;
    }

    public static MutableImage FromBitmap(SKBitmap bitmap)
    {
        var result = new MutableImage(bitmap.Width, bitmap.Height);
        using var rgba = bitmap.ColorType == SKColorType.Rgba8888 ? null : bitmap.Copy(SKColorType.Rgba8888);
        (rgba ?? bitmap).GetPixelSpan()[..result.Pixels.Length].CopyTo(result.Pixels);
        return result;
    }

    public MutableImage Resized(int w, int h)
    {
        if (w == Width && h == Height) return this;
        var source = this;
        while (source.Width >= w * 2 && source.Height >= h * 2) source = source.Halved();
        var result = new MutableImage(w, h);
        Span<float> pixel = stackalloc float[4];
        for (var y = 0; y < h; y++)
        for (var x = 0; x < w; x++)
        {
            source.Sample((x + 0.5f) / w, (y + 0.5f) / h, pixel);
            for (var c = 0; c < 4; c++) result.Pixels[(y * w + x) * 4 + c] = (byte)(pixel[c] + 0.5f);
        }
        return result;
    }

    /// <summary>The next mip.</summary>
    public MutableImage Halved()
    {
        int w = Math.Max(1, Width / 2), h = Math.Max(1, Height / 2);
        var result = new MutableImage(w, h);
        for (var y = 0; y < h; y++)
        for (var x = 0; x < w; x++)
        {
            int x0 = x * 2, y0 = y * 2, x1 = Math.Min(x0 + 1, Width - 1), y1 = Math.Min(y0 + 1, Height - 1);
            for (var c = 0; c < 4; c++)
                result.Pixels[(y * w + x) * 4 + c] = (byte)((this[x0, y0, c] + this[x1, y0, c] + this[x0, y1, c] + this[x1, y1, c] + 2) / 4);
        }
        return result;
    }

    byte this[int x, int y, int c] => Pixels[(y * Width + x) * 4 + c];

    /// <summary>The bilinear sample at a UV, clamped at the borders.</summary>
    public void Sample(float u, float v, Span<float> pixel)
    {
        var x = Math.Clamp(u * Width - 0.5f, 0, Width - 1);
        var y = Math.Clamp(v * Height - 0.5f, 0, Height - 1);
        int x0 = (int)x, y0 = (int)y, x1 = Math.Min(x0 + 1, Width - 1), y1 = Math.Min(y0 + 1, Height - 1);
        float fx = x - x0, fy = y - y0;
        for (var c = 0; c < 4; c++)
        {
            var top = this[x0, y0, c] + (this[x1, y0, c] - this[x0, y0, c]) * fx;
            var bottom = this[x0, y1, c] + (this[x1, y1, c] - this[x0, y1, c]) * fx;
            pixel[c] = top + (bottom - top) * fy;
        }
    }

    /// <summary>Writes it as a generated texture, named for its content; returns its path.</summary>
    public string Save(string kind)
    {
        var name = kind + "_" + Convert.ToHexString(SHA1.HashData(Pixels))[..12];
        var file = Path.Combine(FigureRecipe.GeneratedDir ?? throw new InvalidOperationException("FigureRecipe.GeneratedDir isn't set"), name + ".png");
        if (!File.Exists(file))
        {
            using var bitmap = new SKBitmap(Width, Height, SKColorType.Rgba8888, SKAlphaType.Unpremul);
            System.Runtime.InteropServices.Marshal.Copy(Pixels, 0, bitmap.GetPixels(), Pixels.Length);
            using var png = bitmap.Encode(SKEncodedImageFormat.Png, 100);
            File.WriteAllBytes(file, png.ToArray());
        }
        return FigureRecipe.GeneratedRoot + name + "." + name;
    }
}
