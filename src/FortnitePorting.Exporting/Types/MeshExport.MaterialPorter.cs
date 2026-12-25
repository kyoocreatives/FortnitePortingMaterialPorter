using System;
using System.Collections.Generic;
using System.Linq;
using CUE4Parse.UE4.Assets.Exports;
using CUE4Parse.UE4.Assets.Exports.Material;
using CUE4Parse.UE4.Assets.Objects;
using CUE4Parse.UE4.Objects.Core.Math;
using CUE4Parse.UE4.Objects.Engine;
using CUE4Parse.UE4.Objects.UObject;
using FortnitePorting.CUE4Parse.Extensions;
using FortnitePorting.Exporting.Models;
using FortnitePorting.Exporting.Styles;
using FortnitePorting.Shared.Extensions;

namespace FortnitePorting.Exporting.Types;

// The fork's export types and what its asset pages pick.
public partial class MeshExport
{
    // a level's decals and particle systems (world exports only; omitted from the JSON otherwise)
    [Newtonsoft.Json.JsonProperty(NullValueHandling = Newtonsoft.Json.NullValueHandling.Ignore)]
    public List<ExportDecal>? Decals;
    [Newtonsoft.Json.JsonProperty(NullValueHandling = Newtonsoft.Json.NullValueHandling.Ignore)]
    public List<ExportEffect>? Effects;
    [Newtonsoft.Json.JsonProperty(NullValueHandling = Newtonsoft.Json.NullValueHandling.Ignore)]
    public List<ExportPost>? Posts;
    [Newtonsoft.Json.JsonProperty(NullValueHandling = Newtonsoft.Json.NullValueHandling.Ignore)]
    public List<ExportWater>? Waters;

    // Size By Object (maps, prefabs): textures exported below Map Texture Size, and the materials that applies to
    [Newtonsoft.Json.JsonProperty(NullValueHandling = Newtonsoft.Json.NullValueHandling.Ignore)]
    public Dictionary<string, int>? MPTextureSizes;
    [Newtonsoft.Json.JsonProperty(NullValueHandling = Newtonsoft.Json.NullValueHandling.Ignore)]
    public List<string>? MPSizedMaterials;

    [Newtonsoft.Json.JsonIgnore] public Dictionary<int, int> CarPicks = [];
    [Newtonsoft.Json.JsonIgnore] public Dictionary<string, int> FacePicks = [];
    [Newtonsoft.Json.JsonIgnore] public List<MaterialPorter.ExportMutableStyle> MutablePicks = [];

    // private overlay exports, imported by FortnitePorting.Exporting.csproj when present

    // wrap, effects and weapon mods picked on the asset page; also prefetches a downloaded build's files
    private void ReadPagePicks(UObject asset, ExportStyleBase[] styles)
    {
        Context.StartPrefetch(asset);
        Context.WrapPick = styles.OfType<MaterialPorter.ExportWrapStyle>().FirstOrDefault()?.Path;
        var effects = styles.OfType<MaterialPorter.ExportEffectsStyle>().Where(s => s.On).ToList();
        Context.EffectsPick = effects.Count > 0;
        Context.EffectsOnly = effects.Count > 0 && effects.All(s => s.System is not null)
            ? effects.SelectMany(s => new[] { s.System!, s.Label ?? "" }).ToHashSet(StringComparer.OrdinalIgnoreCase) : null;
        Context.WeaponModPicks = styles.OfType<MaterialPorter.ExportWeaponModStyle>().Where(s => s.Path is not null)
            .GroupBy(s => s.Slot).ToDictionary(g => g.Key, g => g.Last().Path!);
    }

    // car channel picks, LEGO figure expression, a Mutable outfit's styles, and picked styles' effect changes (needed before part effects are exported)
    private void ReadStylePicks(ExportStyleBase[] styles)
    {
        CarPicks = styles.OfType<MaterialPorter.ExportCarStyle>().ToDictionary(s => s.Channel, s => s.Option);
        FacePicks = styles.OfType<MaterialPorter.ExportFigureFaceStyle>().Where(s => s.Pose >= 0).ToDictionary(s => s.Feature, s => s.Pose);
        MutablePicks = styles.OfType<MaterialPorter.ExportMutableStyle>().ToList();
        foreach (var style in styles.OfType<ExportStructStyle>()) Context.AddEffectStyle(style.StyleData);
    }

    // applies the picked wrap to every mesh of the export
    private void ApplyWrapPick()
    {
        if (Context.WrapPick is not { Length: > 0 } path) return;
        try
        {
            if (Context.WrapValuesAt(path) is not { } values) return;
            foreach (var mesh in Meshes.Concat(OverrideMeshes)) Context.ApplyWrapDeep(mesh, values);
        }
        catch (Exception e)
        {
            Serilog.Log.Warning("[Material Porter] {Name}: the wrap wasn't laid over it ({Error})", Name, e.Message);
        }
    }

    // A prop whose parts sit off its pivot (e.g. a billboard) goes under an empty at the item's transform;
    // applying it to each part would move their offsets without rotating or scaling them.
    private static bool GroupOffPivot(FStructFallback prop, FTransform transform, ref List<ExportObject> objects)
    {
        if (!objects.Any(o => o.Location != FVector.ZeroVector || o.Rotation.Pitch != 0 || o.Rotation.Yaw != 0 || o.Rotation.Roll != 0))
            return false;
        var item = new ExportMesh
        {
            Name = prop.GetOrDefault<FName>("RecordUniqueName") is { IsNone: false } record ? record.Text : objects[0].Name,
            IsEmpty = true,
            Location = transform.Translation,
            Rotation = transform.Rotator(),
            Scale = transform.Scale3D
        };
        item.AddChildren(objects);
        objects = [item];
        return true;
    }

    private void SizeTextures()
    {
        if (Context.MapTextureSizes(Type, Meshes) is not { } sizes) return;
        MPTextureSizes = sizes.Textures;
        MPSizedMaterials = sizes.Materials;
    }

    // the level's lights, decals and particle systems
    private void AddLevelExtras()
    {
        Lights.AddRange(Context.MaterialPorterLights);
        Decals = [.. Context.MaterialPorterDecals];
        if (Context.MaterialPorterPosts.Count > 0) Posts = [.. Context.MaterialPorterPosts];
        if (Context.MaterialPorterWaters.Count > 0) Waters = [.. Context.MaterialPorterWaters];
        (Effects ??= []).AddRange(Context.MaterialPorterEffects);
    }

    // a prefab prop's blueprint effects, placed by the prop's transform (the rest may be grouped under an item that drops them)
    private void AddPropEffects(FTransform transform, ref List<ExportObject> objects)
    {
        foreach (var effect in objects.OfType<ExportEffect>())
        {
            var local = new FTransform(effect.Rotation.Quaternion(), effect.Location, effect.Scale);
            var world = local * transform;
            (Effects ??= []).Add(effect with { Location = world.Translation, Rotation = world.Rotator(), Scale = world.Scale3D });
        }
        objects = objects.Where(o => o is not ExportEffect).ToList();
    }

    // a sprite's second material slot and its effects
    private void AddSpriteExtras(UObject asset, ExportMesh? exportMesh)
    {
        if (asset.GetDataListItem<UMaterialInterface>("MaterialSlot2") is { } second)
            exportMesh?.OverrideMaterials.AddIfNotNull(Context.Material(second, 1));
        if (Context.EffectsPick && exportMesh is not null) Context.SpriteEffects(asset, exportMesh);
    }

    // the fork's own export types; false for others
    private bool ExportForkType(UObject asset, EExportType exportType)
    {
        switch (exportType)
        {
            case EExportType.Car:
                Meshes.AddRange(Context.MaterialPorterCar(asset, CarPicks));
                Type = EExportType.Vehicle;     // the plugins import it as a vehicle
                return true;
            case EExportType.Effect:
                // an effect the tab lists unread is read now
            {
                var system = MaterialPorter.Unloaded.Read(asset, Context.Meta.Provider.Provider);
                var effect = Context.Effect(system);
                // a screen effect goes on the scene's camera, as the game plays it
                if (effect is MaterialPorter.MaterialPorterMesh { MPEffect: { } node } && MaterialPorter.LensEffects.Is(system, Context.Meta.Provider.Provider))
                {
                    node["Camera"] = true;
                    // with the user values its lens blueprints play it with (BouncyBug speed lines: IsLocalView)
                    if (MaterialPorter.LensEffects.User(system, Context.Meta.Provider.Provider) is { Count: > 0 } user)
                        node["User"] = node.TryGetValue("User", out var had) && had is Dictionary<string, object> own
                            ? own.Concat(user).GroupBy(p => p.Key).ToDictionary(g => g.Key, g => g.Last().Value) : new Dictionary<string, object>(user);
                    // and the post process its lens blueprints blend while it plays (ScreenFlashAndCA's grade)
                    if (MaterialPorter.LensEffects.Posts(system, Context.Meta.Provider.Provider) is { Count: > 0 } posts)
                        node["Post"] = posts;
                }
                Meshes.Add(effect);
                return true;
            }
            case EExportType.TimeOfDay:
                ExportTimeOfDay(asset);
                return true;
            case EExportType.Contrail:
            {
                if (asset.GetOrDefault<FSoftObjectPath>(MaterialPorter.Effects.ContrailEffect).TryLoad(out UObject? contrail))
                {
                    var effect = Context.Effect(contrail);
                    // as the locker shows it, attached to the selected armature in Blender
                    if (effect is MaterialPorter.MaterialPorterMesh { MPEffect: { } node })
                    {
                        node["User"] = new Dictionary<string, object> { ["User.bIsFrontEnd"] = true, ["User.bIsFrontEndPreview"] = true };
                        node["Attach"] = true;
                    }
                    Meshes.Add(effect);
                }
                Type = EExportType.Effect;      // the plugins import it as an effect
                return true;
            }
            case EExportType.LegoWildlife:
                Meshes.AddRange(Context.MaterialPorterCreature(asset));
                return true;
            case EExportType.LegoProp:
                // building prop or set: the actor its item previews; cave room: its level
                if (MaterialPorter.Figures.PropActor(asset) is { } actorClass)
                {
                    AddObjects(Context.Blueprint(actorClass));
                    AddObjects(Context.NativeGeometryCollections(actorClass));
                }
                else if (asset.GetOrDefault<FSoftObjectPath>("World").TryLoad<UWorld>(out var caveWorld))
                {
                    Meshes.AddRange(Context.World(caveWorld));
                    AddLevelExtras();
                }
                return true;
            case EExportType.LegoOutfit:
                // cooked (Bake folder meshes) or built from its recipe
                Meshes.AddRange(Context.MaterialPorterFigure(asset, FacePicks));
                return true;
            default:
                return false;
        }
    }

    /// <summary>Puts materials over the first mesh's slots (null keeps the slot's own): a grass type's OverrideMaterials.</summary>
    public void OverrideSlots(IReadOnlyList<UMaterialInterface?> materials)
    {
        if (Meshes.FirstOrDefault() is not { } mesh) return;
        for (var slot = 0; slot < materials.Count; slot++)
            if (materials[slot] is { } material) mesh.OverrideMaterials.AddIfNotNull(Context.Material(material, slot));
    }
}
