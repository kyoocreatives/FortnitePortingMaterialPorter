using System.Globalization;
using CUE4Parse.UE4.Assets.Exports;
using CUE4Parse.UE4.Assets.Exports.Animation;
using CUE4Parse.UE4.Assets.Exports.Material;
using FortnitePorting.CUE4Parse.Models.Fortnite.Enums;
using FortnitePorting.Exporting.MaterialPorter;
using FortnitePorting.Exporting.Models;
using Serilog;

namespace FortnitePorting.Exporting.Context;

public partial class ExportContext
{
    /// <summary>
    /// An outfit built by a CustomizableObject (Alias, Caper): its cooked parts get the object's materials with the picked
    /// colours and the sprays drawn on their UVs, and the headgear, which has no cooked mesh, is added as a part.
    /// </summary>
    public void MutableOutfit(UObject item, List<ExportMesh> parts, IReadOnlyCollection<ExportMutableStyle> picks)
    {
        if (MaterialPorter.MutableOutfit.Read(item) is not { } outfit) return;
        try
        {
            var package = outfit.ObjectPath[..outfit.ObjectPath.LastIndexOf('.')];
            var program = MutableProgram.LoadAsync(FileProvider, package).GetAwaiter().GetResult();
            var meshes = MutableMeshes.LoadAsync(FileProvider, package).GetAwaiter().GetResult();
            var images = new MutableImages(FileProvider, meshes);
            var (values, label) = outfit.Values(FileProvider, program, picks);
            var problems = new List<string>();
            foreach (var surface in program.MeshSurfaces(values, problems: problems))
            {
                if (surface.Material?.Asset is not { } path || LoadMaterialPorterObject(path) is not UMaterialInterface material) continue;
                var set = SurfaceValues(program, surface, values, images, label, problems);
                if (!Dress(parts, material, set) && MutablePart(surface, meshes, material, set) is { } part) parts.Add(part);
            }
            Log.Information("[Material Porter] {Item}: Mutable styles {Label}{Problems}", item.Name, label,
                problems.Count == 0 ? "" : ", not read: " + string.Join("; ", problems));
        }
        catch (Exception e)
        {
            Log.Warning(e, "[Material Porter] {Item}: its Mutable styles weren't applied", item.Name);
        }
    }

    private static ParamSet SurfaceValues(MutableProgram program, MutableProgram.MeshSurface surface, Dictionary<string, object> values,
        MutableImages images, string label, List<string> problems)
    {
        var set = new ParamSet { Label = label };
        foreach (var (name, value) in surface.Material.Vectors) set.Vectors[name] = value;
        foreach (var (name, value) in surface.Material.Scalars) set.Scalars[name] = value;
        foreach (var (name, reference) in surface.Material.Images)
            try
            {
                if (program.Image(values, reference, images) is { } image)
                    set.Textures[name] = (image.IsClear ? new MutableImage(4, 4) : image).Save("T_" + surface.Name + name);
            }
            catch (NotSupportedException e) { problems.Add($"{surface.Name} {name}: {e.Message}"); }
        return set;
    }

    /// <summary>Puts a surface's material on the cooked part slots that hold the one of the same name; false if none does.</summary>
    private bool Dress(List<ExportMesh> parts, UMaterialInterface material, ParamSet values)
    {
        var found = false;
        foreach (var part in parts)
            for (var i = 0; i < part.Materials.Count; i++)
            {
                var slot = part.Materials[i].Slot;
                if (!Same(part.Materials[i].Name, material.Name) || Material(material, slot) is not { } export) continue;
                part.Materials[i] = Valued(export with { Slot = slot }, values);
                part.OverrideMaterials.RemoveAll(m => m.Slot == slot);
                found = true;
            }
        return found;

        // M_MED_Jumpsuit_Eyes on the cooked head is MI_M_MED_Jumpsuit_Eyes in the object
        static bool Same(string a, string b) => Bare(a).Equals(Bare(b), StringComparison.OrdinalIgnoreCase);
        static string Bare(string name) => name.StartsWith("MI_", StringComparison.OrdinalIgnoreCase) ? name[3..] : name;
    }

    private static MaterialPorterMaterial Valued(ExportMaterial material, ParamSet values) =>
        new(material) { MPValues = values, Hash = HashCode.Combine(material.Hash, values.Key()) };

    /// <summary>A surface as a part of its own, without the elements its material hides; null if nothing is left of it.</summary>
    private ExportPart? MutablePart(MutableProgram.MeshSurface surface, MutableMeshes meshes, UMaterialInterface material, ParamSet values)
    {
        if (surface.Skeleton is not { } path || LoadMaterialPorterObject(path) is not USkeleton skeleton) return null;
        if (meshes.Skinned(surface.Constant, skeleton.ReferenceSkeleton.FinalRefBoneInfo.Select(b => b.Name.Text).ToList()) is not { } mesh) return null;
        var hidden = HiddenElements(values);
        mesh = mesh.Without(Element(mesh, hidden));
        if (mesh.Indices.Length == 0) return null;

        var name = $"{skeleton.Name.Replace("_Skeleton", "")}_{surface.Constant}_{string.Join("", hidden.Select(e => e.ToString("X", CultureInfo.InvariantCulture)))}";
        var export = new ExportPart { Name = name, Path = $"/MaterialPorter/Outfits/{name}.{name}", NumLods = 1, Type = EFortCustomPartType.Face };
        var file = BuildExportPath(export.Path, "uemodel");
        if (!File.Exists(file)) UEModelWriter.Write(file, name, mesh, skeleton, [(surface.Name, material.GetPathName())]);
        if (Material(material, 0) is { } slot) export.Materials.Add(Valued(slot, values));
        return export;
    }

    // "Hide Element 03" hides the faces whose vertex colour is 0.3
    private static List<int> HiddenElements(ParamSet values) => values.Scalars
        .Where(s => s.Value > 0 && s.Key.StartsWith("Hide Element ", StringComparison.OrdinalIgnoreCase))
        .Select(s => int.TryParse(s.Key.AsSpan("Hide Element ".Length), out var number) ? number : 0)
        .Where(number => number > 0).Order().ToList();

    private static HashSet<int> Element(RawSkinnedMesh mesh, List<int> elements)
    {
        var vertices = new HashSet<int>();
        if (mesh.Colors is not { } colors) return vertices;
        for (var v = 0; v < mesh.VertexCount; v++)
            if (elements.Any(e => Math.Abs(colors[v * 4] / 255f - e / 10f) <= 0.025f)) vertices.Add(v);
        return vertices;
    }
}
