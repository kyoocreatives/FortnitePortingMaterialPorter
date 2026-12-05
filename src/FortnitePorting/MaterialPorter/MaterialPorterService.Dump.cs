using System;
using System.Collections.Specialized;
using System.Threading.Tasks;
using FortnitePorting.Services;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;

namespace FortnitePorting.MaterialPorter;

// The UE bridge's material rebuilder (FortMaterialRebuild): a package's exports as CUE4Parse writes them, for what it
// builds beside a material's graph (colour curves and their atlases, functions, parameter collections).
//   asset-dump?path=/Game/.../VFX_CurveAtlas   [{Type, Name, Class, Outer, Properties, ...}, ...]
// The same list fork-dump?full=1 gives (a Debug-only test route): without it a published build left a curve atlas
// unbuilt and its material without one, which UE does not compile (the default checkerboard material).
public partial class MaterialPorterService
{
    private async Task<object?> DumpRouteAsync(string route, NameValueCollection query)
    {
        if (route != "asset-dump") return null;
        var package = await Game.Provider.LoadPackageAsync(query["path"] ?? throw new ArgumentException("path missing"));
        var settings = new JsonSerializerSettings { ReferenceLoopHandling = ReferenceLoopHandling.Ignore };
        return new JRaw(JsonConvert.SerializeObject(package.GetExports(), settings));
    }
}
