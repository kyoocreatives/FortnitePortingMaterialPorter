using System;
using CUE4Parse.UE4.Assets.Readers;
using CUE4Parse.UE4.Objects.Engine;
using CUE4Parse.UE4.Versions;

namespace CUE4Parse.UE4.Assets.Exports.StaticMesh;

public class FStaticMeshRayTracingProxy
{
    public FStaticMeshRayTracingProxyLOD[] LODs;

    public FStaticMeshRayTracingProxy(FAssetArchive Ar, int numRenderLODs = 0)
    {
        var stripFlags = new FStripDataFlags(Ar);

        var bUsingRenderingLODs = Ar.ReadBoolean();

        if (!stripFlags.IsAudioVisualDataStripped())
        {
            if (Ar.Game == EGame.GAME_UE5_5)
                LODs = ReadMixedLayout(Ar, numRenderLODs);
            else
                LODs = Ar.ReadArray(() => new FStaticMeshRayTracingProxyLOD(Ar, Ar.Game >= EGame.GAME_UE5_6));
        }
    }

    // MP: some 5.5 builds (Fortnite 33.x) write 5.6's proxy LODs; keep the layout whose next bytes fit
    private static FStaticMeshRayTracingProxyLOD[] ReadMixedLayout(FAssetArchive Ar, int numRenderLODs)
    {
        var start = Ar.Position;
        try
        {
            var lods = Ar.ReadArray(() => new FStaticMeshRayTracingProxyLOD(Ar, false));
            if (InlineDataFollows(Ar, numRenderLODs)) return lods;
        }
        catch (Exception) { }

        Ar.Position = start;
        return Ar.ReadArray(() => new FStaticMeshRayTracingProxyLOD(Ar, true));
    }

    // MP: the inline data representations start with strip flags (2 bytes), then a 0/1 bool per render LOD
    private static bool InlineDataFollows(FAssetArchive Ar, int numRenderLODs)
    {
        var start = Ar.Position;
        try
        {
            if (Ar.Length - start < 2 + 4) return false;
            var globalFlags = Ar.Read<byte>();
            _ = Ar.Read<byte>();
            if (globalFlags > 3) return false;
            if (numRenderLODs == 0) return true;
            var flag = Ar.Read<int>();
            return flag is 0 or 1;
        }
        finally
        {
            Ar.Position = start;
        }
    }
}
