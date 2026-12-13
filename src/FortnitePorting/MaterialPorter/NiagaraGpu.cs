#nullable disable
using System;
using System.Linq;
using CUE4Parse.UE4.Assets.Exports;
using CUE4Parse.UE4.Assets.Exports.Material;
using CUE4Parse.UE4.Assets.Exports.Niagara;
using CUE4Parse.UE4.Assets.Readers;
using CUE4Parse.UE4.Readers;
using Newtonsoft.Json.Linq;
using Serilog;

namespace FortnitePorting.MaterialPorter;

/// <summary>
/// A GPU emitter's compiled compute shader, for the plugin to run (material_porter/niagara): the SM5 DXBC container of each
/// permutation and its parameter bindings, read from the script's cooked shader map and the shader library holding it.
/// </summary>
public static class NiagaraGpu
{
    // SM5 first: plain DXBC, and the SM6 groups of game containers use a compression not read yet (ES3_1 is the same code)
    static readonly string[] Platforms = ["SP_PCD3D_SM5", "SP_PCD3D_ES3_1", "SP_PCD3D_SM6"];

    public static JObject Program(UObject script)
    {
        if (script is not UNiagaraScript { RawScriptResources: { } raw } || script.Owner is not { } package) return null;
        try
        {
            // the package's name map resolves the shader maps' names, as when the script was read
            var ar = new FAssetArchive(new FByteArchive("niagara shader scripts", raw, package.Provider.Versions), package);
            var resources = ar.ReadArray(() => new FNiagaraShaderScript(ar));
            var maps = resources.Select(r => r.RenderingThreadShaderMap).Where(m => m?.Content != null).ToList();
            foreach (var platform in Platforms)
            {
                var map = maps.FirstOrDefault(m => m.ShaderPlatform.ToString() == platform);
                if (map == null) continue;
                var code = ShaderCode.CodeOf(package.Provider, map);
                var shaders = new JArray();
                foreach (var shader in map.Content.Shaders.Where(s => s != null).OrderBy(s => s.ResourceIndex))
                {
                    var dxbc = ShaderCode.Container(code(shader.ResourceIndex));
                    if (dxbc == null) { shaders = null; break; }
                    shaders.Add(new JObject
                    {
                        ["type"] = ShaderCode.Name(shader.Type),
                        ["permutation"] = shaders.Count,
                        ["dxbc"] = Convert.ToBase64String(dxbc),
                        ["bindings"] = Bindings(shader.ParameterMapInfo),
                        // each parameter's offset in the engine's C++ struct (named after it, UE's FNiagaraShader::FParameters) and in cb0
                        ["parameters"] = shader.Bindings == null ? null : JObject.FromObject(shader.Bindings),
                        ["interfaces"] = shader.NiagaraDataInterfaceOffsets == null ? null : new JArray(shader.NiagaraDataInterfaceOffsets),
                    });
                }
                if (shaders is not { Count: > 0 }) continue;
                return new JObject { ["platform"] = platform, ["shaders"] = shaders };
            }
            Log.Information("[Material Porter] {Script}: no GPU shader code found in the mounted libraries", script.GetPathName());
        }
        catch (Exception e)
        {
            Log.Warning("[Material Porter] {Script}: GPU shader not read ({Error})", script.GetPathName(), e.Message);
        }
        return null;
    }

    // where the shader expects its constants and buffers: loose parameters (cb0) by byte offset, then SRV/UAV/sampler slots
    static JObject Bindings(FShaderParameterMapInfo info)
    {
        if (info == null) return null;
        var j = JObject.FromObject(info);
        j.Remove("Hash");
        return j;
    }
}
