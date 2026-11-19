using System;
using CUE4Parse.UE4.Assets.Exports.Texture;
using CUE4Parse.UE4.Objects.Core.Math;

namespace FortnitePorting.Exporting.MaterialPorter;

/// <summary>A texture's colour adjustments (Adjust* in its details), which the engine bakes into the cooked texture but
/// a UEFN project's source pixels don't have: TextureCompressorModule.cpp AdjustColorsNew, on linear colours.</summary>
public sealed record TextureAdjustments(float Brightness, float BrightnessCurve, float Vibrance, float Saturation, float RgbCurve,
    float Hue, float MinAlpha, float MaxAlpha)
{
    public static TextureAdjustments? Of(UTexture texture)
    {
        var a = new TextureAdjustments(texture.GetOrDefault("AdjustBrightness", 1f), texture.GetOrDefault("AdjustBrightnessCurve", 1f),
            texture.GetOrDefault("AdjustVibrance", 0f), texture.GetOrDefault("AdjustSaturation", 1f), texture.GetOrDefault("AdjustRGBCurve", 1f),
            texture.GetOrDefault("AdjustHue", 0f), texture.GetOrDefault("AdjustMinAlpha", 0f), texture.GetOrDefault("AdjustMaxAlpha", 1f));
        return a.Needed ? a : null;
    }

    static bool Near(float a, float b) => Math.Abs(a - b) <= 1e-4f;

    bool Needed => !Near(Brightness, 1) || !Near(BrightnessCurve, 1) || !Near(Saturation, 1) || !Near(Vibrance, 0)
                   || !Near(RgbCurve, 1) || !Near(Hue, 0) || !Near(MinAlpha, 0) || !Near(MaxAlpha, 1);

    /// <summary>Adjusts 8-bit BGRA pixels in place (sRGB-encoded when srgb).</summary>
    public void ApplyBgra8(byte[] pixels, bool srgb)
    {
        var toLinear = new float[256];
        for (var i = 0; i < 256; i++) toLinear[i] = srgb ? SrgbToLinear(i / 255f) : i / 255f;
        var curve = !Near(BrightnessCurve, 1) && BrightnessCurve != 0;
        var vibrance = !Near(Vibrance, 0);
        var rgbCurve = !Near(RgbCurve, 1) && RgbCurve != 0;
        var adjustSaturation = Saturation != 1f || vibrance;
        var adjustValue = Brightness != 1f || curve;
        var hue = Hue is < 0 or > 360 ? (Hue % 360 + 360) % 360 : Hue;
        for (var i = 0; i + 3 < pixels.Length; i += 4)
        {
            var hsv = new FLinearColor(toLinear[pixels[i + 2]], toLinear[pixels[i + 1]], toLinear[pixels[i]], 1).LinearRGBToHsv();
            float h = hsv.R, s = hsv.G, v = hsv.B;
            if (adjustValue)
            {
                v *= Brightness;
                if (curve) v = MathF.Pow(v, BrightnessCurve);
                v = Math.Clamp(v, 0, 1);
            }
            if (adjustSaturation)
            {
                if (vibrance) s += Math.Clamp(Vibrance, 0, 1) * 0.5f * MathF.Pow(1 - s, 5);
                s *= Saturation;
            }
            var c = new FLinearColor(h + hue, s, v, 1).HSVToLinearRGB();
            if (rgbCurve) c = new FLinearColor(MathF.Pow(c.R, RgbCurve), MathF.Pow(c.G, RgbCurve), MathF.Pow(c.B, RgbCurve), 1);
            pixels[i + 2] = Encode(c.R, srgb);
            pixels[i + 1] = Encode(c.G, srgb);
            pixels[i] = Encode(c.B, srgb);
            pixels[i + 3] = (byte) Math.Round(Math.Clamp(MinAlpha + (MaxAlpha - MinAlpha) * (pixels[i + 3] / 255f), 0, 1) * 255);
        }
    }

    static float SrgbToLinear(float c) => c <= 0.04045f ? c / 12.92f : MathF.Pow((c + 0.055f) / 1.055f, 2.4f);

    static byte Encode(float linear, bool srgb)
    {
        var c = Math.Clamp(linear, 0, 1);
        if (srgb) c = c <= 0.0031308f ? c * 12.92f : 1.055f * MathF.Pow(c, 1 / 2.4f) - 0.055f;
        return (byte) Math.Round(c * 255);
    }
}
