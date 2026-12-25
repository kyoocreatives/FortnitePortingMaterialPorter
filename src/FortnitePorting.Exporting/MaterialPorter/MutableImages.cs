using System.Numerics;
using CUE4Parse_Conversion.Textures;
using global::CUE4Parse.FileProvider;
using global::CUE4Parse.UE4.Assets.Exports.Texture;
using FortnitePorting.CUE4Parse.Extensions;
using Newtonsoft.Json.Linq;

namespace FortnitePorting.Exporting.MaterialPorter;

/// <summary>What a program's image ops read: the model's constant images and meshes, and the textures its parameters are set to.</summary>
public sealed class MutableImages(IFileProvider provider, MutableMeshes data)
{
    readonly Dictionary<int, MutableImage> constants = new();
    readonly Dictionary<int, RawSkinnedMesh?> meshes = new();
    readonly Dictionary<string, MutableImage?> textures = new(StringComparer.OrdinalIgnoreCase);

    public MutableImage Constant(int index) => constants.TryGetValue(index, out var image) ? image
        : constants[index] = MutableImage.FromConstant(data.Image(index) ?? throw new InvalidDataException($"Mutable constant image {index} isn't there"));

    public RawSkinnedMesh? Mesh(int constant) => meshes.TryGetValue(constant, out var mesh) ? mesh : meshes[constant] = data.Skinned(constant, []);

    public MutableImage? Texture(string path)
    {
        if (textures.TryGetValue(path, out var image)) return image;
        if (provider.TryLoadPackageObject<UTexture2D>(path, out var texture))
        {
            using var bitmap = texture.Decode()?.ToSkBitmap();
            if (bitmap is not null) image = MutableImage.FromBitmap(bitmap);
        }
        return textures[path] = image;
    }
}

/// <summary>A planar projector: the image is centred on Position, faces against Direction, and spans Scale (cm; z its depth).</summary>
public sealed record MutableProjector(Vector3 Position, Vector3 Direction, Vector3 Up, Vector3 Scale)
{
    public static MutableProjector Read(JToken json, string scale = "Scale", string up = "Up") =>
        new(Vector(json["Position"]), Vector(json["Direction"]), Vector(json[up]), Vector(json[scale]));

    static Vector3 Vector(JToken? v) => new((float?)v?["X"] ?? 0, (float?)v?["Y"] ?? 0, (float?)v?["Z"] ?? 0);
}

// The image ops, by 5.8's codes; read off 44.10's CO_M_MED_Jumpsuit against 5.8's runtime (CodeRunner, OpImageProject,
// OpImageLayer, OpImageDisplace):
//   34 constant   37 conditional   38 switch   41 layer (base, mask, blended, blend, alpha blend, alpha's channel, flags)
//   42 layer a colour   43 pixel format   44 conform (_, width, height, format)   45 mips   53 saturate (_, factor)
//   55 swizzle (format, 4 channels, 3 pad, 4 refs)   58 plain colour (colour, format, pad, width, height)
//   61 raster (block id, mesh, image, fade, mask, projector, width, height ..)   63 displace (_, map)   65 invert
//   68 a texture parameter
public sealed partial class MutableProgram
{
    /// <summary>The image a surface's texture parameter gets (Surface.Images) under these values; null if its textures are missing.</summary>
    public MutableImage? Image(IReadOnlyDictionary<string, object> values, uint reference, MutableImages source) =>
        new Run(this, values) { Source = source }.Image(reference);

    int Size(int o) => BitConverter.ToUInt16(code, o);

    sealed partial class Run
    {
        const int MaskFromBlended = 4, BlendedFromAlpha = 16;

        readonly Dictionary<int, MutableImage?> built = new();
        public MutableImages Source { get; init; } = null!;

        public MutableImage? Image(uint r)
        {
            if (r == 0) return null;
            var o = Off(r);
            return built.TryGetValue(o, out var done) ? done : built[o] = Build(o);
        }

        MutableImage? Build(int o)
        {
            var a = o + 1;
            switch (p.Op(o))
            {
                case 34: return Source.Constant((int)p.U(a));
                case 37: return Image(Num(p.U(a)) != 0 ? p.U(a + 4) : p.U(a + 8));
                case 38: return Switch(o, Image);
                case 41: return Layer(Image(p.U(a)), Image(p.U(a + 4)), Image(p.U(a + 8)), a + 12);
                case 42:
                {
                    if (Image(p.U(a)) is not { } under) return null;
                    return Layer(under, Image(p.U(a + 4)), Plain(Colour(p.U(a + 8)), under.Width, under.Height), a + 12);
                }
                case 43:
                case 45: return Image(p.U(a));
                case 44: return Image(p.U(a))?.Resized(p.Size(a + 4), p.Size(a + 6));
                case 53: return Saturated(Image(p.U(a)), Scalar(p.U(a + 4)) ?? 1);
                case 55: return Swizzled(a);
                case 58: return Plain(Colour(p.U(a)), p.Size(a + 6), p.Size(a + 8));
                case 61: return Projected(a);
                case 63: return Displaced(Image(p.U(a)), Image(p.U(a + 4)));
                case 65: return Inverted(Image(p.U(a)));
                case 68: return Param(p.MaterialParam(o)) is string path ? Source.Texture(path) : null;
                default: throw new NotSupportedException($"Mutable image op {p.code[o]} at {o}");
            }
        }

        static byte Byte(double x) => (byte)Math.Clamp(x * 255 + 0.5, 0, 255);

        static MutableImage Plain(double[]? colour, int w, int h)
        {
            var image = new MutableImage(w, h);
            if (colour is null || colour.All(x => x == 0)) return image;
            for (var i = 0; i < image.Pixels.Length; i++) image.Pixels[i] = Byte(colour[i & 3]);
            return image;
        }

        MutableImage? Layer(MutableImage? under, MutableImage? mask, MutableImage? over, int options)
        {
            if (under is null || over is null) return under;
            int blend = p.code[options], alphaBlend = p.code[options + 1], alphaChannel = p.code[options + 2], flags = p.code[options + 3];
            if ((flags & ~(MaskFromBlended | BlendedFromAlpha)) != 0) throw new NotSupportedException($"Mutable layer flags {flags}");
            if ((flags & MaskFromBlended) != 0 && over.IsClear) return under;
            over = over.Resized(under.Width, under.Height);
            mask = mask?.Resized(under.Width, under.Height);
            var result = new MutableImage(under.Width, under.Height);
            byte[] b = under.Pixels, v = over.Pixels, r = result.Pixels;
            for (var i = 0; i < r.Length; i += 4)
            {
                var m = (flags & MaskFromBlended) != 0 ? v[i + 3] : mask?.Pixels[i] ?? 255;
                for (var c = 0; c < 3; c++)
                {
                    var x = Blend(blend, b[i + c], (flags & BlendedFromAlpha) != 0 ? v[i + 3] : v[i + c]);
                    r[i + c] = (byte)(((255 - m) * b[i + c] + m * x) / 255);
                }
                r[i + 3] = alphaBlend == 0 ? b[i + 3] : (byte)Blend(alphaBlend, b[i + 3], v[i + alphaChannel]);
            }
            return result;
        }

        static int Blend(int type, int under, int over) => type switch
        {
            7 => over,
            8 => under * over / 255,
            9 => under + (over * (255 - under) >> 8),
            _ => throw new NotSupportedException($"Mutable blend {type}"),
        };

        static MutableImage? Saturated(MutableImage? image, double factor)
        {
            var f = (int)(factor * 255);
            if (image is null || f == 255) return image;
            var result = new MutableImage(image.Width, image.Height, (byte[])image.Pixels.Clone());
            var r = result.Pixels;
            for (var i = 0; i < r.Length; i += 4)
            {
                var grey = (76 * r[i] + 150 * r[i + 1] + 29 * r[i + 2]) / 255;
                for (var c = 0; c < 3; c++) r[i + c] = (byte)Math.Clamp((r[i + c] * f + grey * (255 - f)) / 255, 0, 255);
            }
            return result;
        }

        static MutableImage? Inverted(MutableImage? image)
        {
            if (image is null) return null;
            var result = new MutableImage(image.Width, image.Height, (byte[])image.Pixels.Clone());
            for (var i = 0; i < result.Pixels.Length; i++)
                if ((i & 3) != 3) result.Pixels[i] = (byte)(255 - result.Pixels[i]);
            return result;
        }

        MutableImage? Swizzled(int a)
        {
            var sources = new MutableImage?[4];
            for (var c = 0; c < 4; c++)
                if ((sources[c] = Image(p.U(a + 8 + 4 * c))) is null) return null;
            var result = new MutableImage(sources[0]!.Width, sources[0]!.Height);
            for (var c = 0; c < 4; c++)
            {
                var from = sources[c]!.Resized(result.Width, result.Height).Pixels;
                for (var i = 0; i < result.Pixels.Length; i += 4) result.Pixels[i + c] = from[i + p.code[a + 1 + c]];
            }
            return result;
        }

        // each pixel takes one up to 8 away (a nibble per axis, less 7): it pads the UV islands
        static MutableImage? Displaced(MutableImage? image, MutableImage? map)
        {
            if (image is null || map is null || image.IsClear) return image;
            if (map.Width != image.Width || map.Height != image.Height) throw new NotSupportedException("a Mutable displacement of another size");
            var result = new MutableImage(image.Width, image.Height);
            for (var y = 0; y < image.Height; y++)
            for (var x = 0; x < image.Width; x++)
            {
                var i = (y * image.Width + x) * 4;
                var d = map.Pixels[i];
                int fromX = Math.Clamp(x + (d >> 4) - 7, 0, image.Width - 1), fromY = Math.Clamp(y + (d & 15) - 7, 0, image.Height - 1);
                image.Pixels.AsSpan((fromY * image.Width + fromX) * 4, 4).CopyTo(result.Pixels.AsSpan(i));
            }
            return result;
        }

        // ------------------------------------------------------------ projection
        MutableProjector Projector(uint r)
        {
            var o = Off(r);
            if (p.Op(o) != 33) throw new NotSupportedException($"Mutable projector op {p.code[o]} at {o}");
            var parameter = p.parameters[(int)p.U(o + 1)];
            if (values.GetValueOrDefault(parameter.Name) is MutableProjector set) return set;
            if ((string?)parameter.Default["Type"] != "Planar") throw new NotSupportedException("a Mutable projector that isn't planar");
            return MutableProjector.Read(parameter.Default);
        }

        /// <summary>The constant a projected mesh is, and the UV channel (layout) it is drawn on.</summary>
        (int Constant, int Layout) ProjectedMesh(uint r)
        {
            var layout = 0;
            for (var o = Off(r);; o = Off(p.U(o + 1)))
                switch (p.Op(o))
                {
                    case 70: return ((int)p.U(o + 1), layout);
                    case 76: continue;
                    case 89: layout = p.code[o + 9]; continue;
                    default: throw new NotSupportedException($"Mutable projected mesh op {p.code[o]} at {o}");
                }
        }

        /// <summary>
        /// An image projected onto a mesh, drawn over the mesh's UVs: its alpha fades between two angles to the surface, and
        /// one mip pair serves the whole image (from the area the projection covers in each).
        /// </summary>
        MutableImage Projected(int a)
        {
            if (p.U(a + 20) != 0) throw new NotSupportedException("a masked Mutable projection");
            var result = new MutableImage(p.Size(a + 28), p.Size(a + 30));
            var (constant, layout) = ProjectedMesh(p.U(a + 8));
            if (Image(p.U(a + 12)) is not { } image || Source.Mesh(constant) is not { } mesh || mesh.Uvs.Count <= layout) return result;
            var projector = Projector(p.U(a + 24));
            var fade = Colour(p.U(a + 16)) ?? [180, 180];
            var full = Math.Max(0f, MathF.Cos((float)fade[0] * MathF.PI / 180));
            var none = Math.Max(0f, MathF.Cos((float)fade[1] * MathF.PI / 180));

            var facing = Vector3.Normalize(projector.Direction);
            var side = Vector3.Normalize(Vector3.Cross(projector.Up, facing));
            var up = Vector3.Normalize(projector.Up);
            // per vertex: the place in the image, its depth and how much it faces the projector (x y, z w); its pixel
            var projected = new Vector4[mesh.VertexCount];
            var pixels = new Vector2[mesh.VertexCount];
            for (var v = 0; v < mesh.VertexCount; v++)
            {
                var at = new Vector3(mesh.Positions[v * 3], mesh.Positions[v * 3 + 1], mesh.Positions[v * 3 + 2]) - projector.Position;
                var normal = new Vector3(mesh.Normals[v * 4], mesh.Normals[v * 4 + 1], mesh.Normals[v * 4 + 2]);
                projected[v] = new Vector4(Vector3.Dot(at, side) / projector.Scale.X + 0.5f, 0.5f - Vector3.Dot(at, up) / projector.Scale.Y,
                    Vector3.Dot(at, facing) / projector.Scale.Z, -Vector3.Dot(normal, facing));
                pixels[v] = new Vector2(mesh.Uvs[layout][v * 2] * result.Width, mesh.Uvs[layout][v * 2 + 1] * result.Height);
            }

            var faces = new List<int>();
            float covered = 0, drawn = 0;
            for (var t = 0; t + 2 < mesh.Indices.Length; t += 3)
            {
                int i0 = mesh.Indices[t], i1 = mesh.Indices[t + 1], i2 = mesh.Indices[t + 2];
                Vector4 p0 = projected[i0], p1 = projected[i1], p2 = projected[i2];
                Vector4 low = Vector4.Min(p0, Vector4.Min(p1, p2)), high = Vector4.Max(p0, Vector4.Max(p1, p2));
                if (high.X < 0 || high.Y < 0 || high.Z < 0 || low.X >= 1 || low.Y >= 1 || low.Z > 1 || high.W <= none) continue;
                faces.Add(t);
                var weight = Math.Clamp((p0.W + p1.W + p2.W) / 3, 0, 1);
                covered += Math.Abs(Cross(new(p0.X, p0.Y), new(p1.X, p1.Y), new(p2.X, p2.Y))) * weight;
                drawn += Math.Abs(Cross(pixels[i0], pixels[i1], pixels[i2])) * weight;
            }
            if (faces.Count == 0) return result;
            var level = drawn > 0 ? Math.Max(0, 0.5f * MathF.Log2(Math.Max(1e-6f, covered * image.Width * image.Height / drawn))) : 0;
            var near = image;
            for (var k = 0; k < (int)level && near.Width > 1; k++) near = near.Halved();
            var far = near.Halved();

            Span<float> sample = stackalloc float[4], next = stackalloc float[4];
            foreach (var t in faces)
            {
                int i0 = mesh.Indices[t], i1 = mesh.Indices[t + 1], i2 = mesh.Indices[t + 2];
                Vector2 s0 = pixels[i0], s1 = pixels[i1], s2 = pixels[i2];
                var area = Cross(s0, s1, s2);
                if (Math.Abs(area) < 1e-9f) continue;
                Vector2 low = Vector2.Min(s0, Vector2.Min(s1, s2)), high = Vector2.Max(s0, Vector2.Max(s1, s2));
                int x0 = Math.Max(0, (int)(low.X - 0.5f)), x1 = Math.Min(result.Width - 1, (int)(high.X + 0.5f));
                int y0 = Math.Max(0, (int)(low.Y - 0.5f)), y1 = Math.Min(result.Height - 1, (int)(high.Y + 0.5f));
                for (var y = y0; y <= y1; y++)
                for (var x = x0; x <= x1; x++)
                {
                    var centre = new Vector2(x + 0.5f, y + 0.5f);
                    float w0 = Cross(centre, s1, s2) / area, w1 = Cross(s0, centre, s2) / area, w2 = 1 - w0 - w1;
                    if (w0 < -1e-4f || w1 < -1e-4f || w2 < -1e-4f) continue;
                    var at = projected[i0] * w0 + projected[i1] * w1 + projected[i2] * w2;
                    if (at.X < 0 || at.X >= 1 || at.Y < 0 || at.Y >= 1 || at.Z < 0 || at.Z > 1 || at.W <= none) continue;
                    near.Sample(at.X, at.Y, sample);
                    far.Sample(at.X, at.Y, next);
                    var strength = full > none ? Math.Clamp((at.W - none) / (full - none), 0, 1) : 1;
                    var i = (y * result.Width + x) * 4;
                    for (var c = 0; c < 4; c++)
                        result.Pixels[i + c] = (byte)((sample[c] + (next[c] - sample[c]) * (level - (int)level)) * (c == 3 ? strength : 1) + 0.5f);
                }
            }
            return result;
        }

        static float Cross(Vector2 a, Vector2 b, Vector2 c) => (b.X - a.X) * (c.Y - a.Y) - (c.X - a.X) * (b.Y - a.Y);
    }
}
