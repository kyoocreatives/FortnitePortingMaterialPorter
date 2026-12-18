using System.Collections.Generic;
using CUE4Parse.UE4.Objects.Core.Math;

namespace FortnitePorting.Exporting.Models;

/// <summary>A post process volume a level places (PostProcessVolume, a Blueprint's PostProcessComponent). Transform is the box's frame;
/// the box is Center +- Extent (cm, before Scale) in it, unused when Unbound.</summary>
public record ExportPost : ExportObject
{
    public FVector Center;
    public FVector Extent;
    public bool Unbound;
    public float Priority;
    public float BlendRadius = 100;
    public float BlendWeight = 1;
    /// <summary>FPostProcessSettings as stored (bOverride_ flags and values), blendables apart.</summary>
    public Newtonsoft.Json.Linq.JObject? Settings;
    /// <summary>The blendables: Path, Base (root material), Weight.</summary>
    public List<Dictionary<string, object>> Materials = [];
    [Newtonsoft.Json.JsonProperty(NullValueHandling = Newtonsoft.Json.NullValueHandling.Ignore)]
    public bool? MPHidden;
    [Newtonsoft.Json.JsonProperty(NullValueHandling = Newtonsoft.Json.NullValueHandling.Ignore)]
    public string? MPLayer;
}

/// <summary>A water body a level places (lake, ocean, river): the game's spline in world space (UE cm, Name the actor), the river's
/// width and depth per point, wave height, surface material and underwater post process. An ocean's spline is its coast.</summary>
public record ExportWater : ExportObject
{
    public string Kind = "Lake";
    public List<FVector> Points = [];
    public List<FVector> Arrive = [];
    public List<FVector> Leave = [];
    public List<float> Widths = [];
    public List<float> Depths = [];
    public float WaveHeight;
    public string? WaterMaterial;
    public bool Underwater = true;
    /// <summary>The underwater post process material: Path, Base (root material).</summary>
    public Dictionary<string, object>? UnderwaterMaterial;
    public Newtonsoft.Json.Linq.JObject? UnderwaterSettings;
    /// <summary>The surface material's shading values (Absorption, Scattering, Water Albedo...: float or RGBA), the chain's overrides over the master's defaults.</summary>
    [Newtonsoft.Json.JsonProperty(NullValueHandling = Newtonsoft.Json.NullValueHandling.Ignore)]
    public Dictionary<string, object>? Shading;
    [Newtonsoft.Json.JsonProperty(NullValueHandling = Newtonsoft.Json.NullValueHandling.Ignore)]
    public bool? MPHidden;
    [Newtonsoft.Json.JsonProperty(NullValueHandling = Newtonsoft.Json.NullValueHandling.Ignore)]
    public string? MPLayer;
}

/// <summary>A decal a level places (DecalComponent). Transform is the world transform like meshes'; projects along X over a box of DecalSize (half extents, cm) times Scale.</summary>
public record ExportDecal : ExportObject
{
    /// <summary>cm, before Scale: X the depth along the projection, Y and Z the footprint (UE's default is 128, 256, 256).</summary>
    public FVector DecalSize = new(128, 256, 256);
    public int SortOrder;
    public float FadeScreenSize = 0.01f;
    /// <summary>The decal material as a mesh slot entry (dynamic instance values as MPValues).</summary>
    public ExportMaterial? Material;
    /// <summary>True when the game hides it (the map export's Hidden Actors option); omitted otherwise.</summary>
    [Newtonsoft.Json.JsonProperty(NullValueHandling = Newtonsoft.Json.NullValueHandling.Ignore)]
    public bool? MPHidden;
    /// <summary>The data layer it comes from (a map's event the Map page added); omitted otherwise.</summary>
    [Newtonsoft.Json.JsonProperty(NullValueHandling = Newtonsoft.Json.NullValueHandling.Ignore)]
    public string? MPLayer;
}

/// <summary>A particle system a level places (NiagaraComponent). Transform is the world transform like meshes'.</summary>
public record ExportEffect : ExportObject
{
    /// <summary>The NiagaraSystem's object path, e.g. "/Game/.../NS_X.NS_X".</summary>
    public string System = string.Empty;
    /// <summary>User parameter overrides by name ("x", not "User.x"): float, int, bool, or floats (vector, colour); may be empty.</summary>
    public Dictionary<string, object> Parameters = [];
    /// <summary>A Bridge import's: the system's mesh renderer pieces (emitter nodes with their meshes), for UE to draw them; omitted otherwise.</summary>
    [Newtonsoft.Json.JsonProperty(NullValueHandling = Newtonsoft.Json.NullValueHandling.Ignore)]
    public List<ExportMesh>? MPPieces;
    /// <summary>True when the game hides it (the map export's Hidden Actors option); omitted otherwise.</summary>
    [Newtonsoft.Json.JsonProperty(NullValueHandling = Newtonsoft.Json.NullValueHandling.Ignore)]
    public bool? MPHidden;
    /// <summary>The data layer it comes from (a map's event the Map page added); omitted otherwise.</summary>
    [Newtonsoft.Json.JsonProperty(NullValueHandling = Newtonsoft.Json.NullValueHandling.Ignore)]
    public string? MPLayer;
}
