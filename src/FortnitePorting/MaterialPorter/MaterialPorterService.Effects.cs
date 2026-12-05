using System;
using System.Collections.Generic;
using System.Collections.Specialized;
using System.IO;
using System.Linq;
using System.Threading.Tasks;
using CUE4Parse.UE4.Assets.Exports;
using FortnitePorting.Exporting.MaterialPorter;
using FortnitePorting.Services;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;

namespace FortnitePorting.MaterialPorter;

// The UE render bridge's effects (its add-on's fx_sync): one Niagara system's replay program by object path.
//   effect-export?path=/Game/.../NS_X.NS_X   {MetaData: {Version}, Exports: [{Name, Meshes: [{Name, MPEffect: {Kind, Exports, Fields}}]}]}
// The same payload an Effect export carries (fork-export-asset?type=Effect, browse-export), read straight from the
// package: no Effects listing (browse-export needs the system listed in the Effects tab, which skin effects aren't in a
// published build) and no textures or meshes written. 404 when the system has no CPU emitter (nothing to replay).
public partial class MaterialPorterService
{
    private async Task<object?> EffectRouteAsync(string route, NameValueCollection query)
    {
        if (route != "effect-export") return null;
        var path = query["path"] ?? throw new ArgumentException("path missing");
        UObject system;
        if (path.Contains('.'))
            system = await Game.Provider.LoadPackageObjectAsync(path);
        else
            system = (await Game.Provider.LoadPackageAsync(path)).GetExports().FirstOrDefault(e => e.ExportType == "NiagaraSystem")
                     ?? throw new FileNotFoundException("no Niagara system in " + path);
        if (system.ExportType != "NiagaraSystem") throw new ArgumentException(path + " is a " + system.ExportType + ", not a NiagaraSystem");
        if (Effects.Emitters(system).All(e => e.Sim == "GPU")) throw new FileNotFoundException("no CPU emitter in " + system.Name);
        var effect = new Dictionary<string, object> { ["Kind"] = "System", ["Exports"] = Effects.Program(system), ["Fields"] = Effects.Fields(system) };
        return new JRaw(JsonConvert.SerializeObject(new
        {
            MetaData = new { Version = Globals.VersionString },
            Exports = new[] { new { Name = system.Name, Meshes = new[] { new { Name = system.Name, MPEffect = effect } } } },
        }));
    }
}
