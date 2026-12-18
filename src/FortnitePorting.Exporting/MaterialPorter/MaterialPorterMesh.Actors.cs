using System.Collections.Generic;
using FortnitePorting.Exporting.Models;

namespace FortnitePorting.Exporting.MaterialPorter;

public partial record MaterialPorterMesh
{
    /// <summary>A post process component's blendable materials (an actor's screen look, e.g. inside the storm); omitted otherwise.</summary>
    [Newtonsoft.Json.JsonProperty(NullValueHandling = Newtonsoft.Json.NullValueHandling.Ignore)]
    public List<ExportMaterial>? MPPostMaterials;

    /// <summary>The post process settings it overrides, by UE name (ColorGain: RGBA, BloomIntensity, AutoExposureBias...); omitted otherwise.</summary>
    [Newtonsoft.Json.JsonProperty(NullValueHandling = Newtonsoft.Json.NullValueHandling.Ignore)]
    public Dictionary<string, object>? MPPostSettings;
}
