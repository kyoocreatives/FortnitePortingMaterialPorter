using CUE4Parse.UE4.Assets.Exports.Material;
using CUE4Parse.UE4.Readers;
using CUE4Parse.UE4.Versions;
using CUE4Parse.Utils;

namespace CUE4Parse.UE4.Assets.Exports.Niagara.NiagaraShader;

public class FNiagaraShaderMapContent : FShaderMapContent
{
    public string FriendlyName;
    public string DebugDescription;
    public FNiagaraShaderMapId ShaderMapId;

    public override void Deserialize(FMemoryImageArchive Ar)
    {
        base.Deserialize(Ar);

        if (Ar.Game < GAME_UE5_4)
        {
            FriendlyName = Ar.ReadFString();
            DebugDescription = Ar.ReadFString();
            // empty struct NiagaraCompilationOutput = new FNiagaraComputeShaderCompilationOutput(Ar);
        }

        ShaderMapId = new FNiagaraShaderMapId(Ar);
    }

    // MP: FNiagaraShader adds bNeedsViewUniformBuffer, MiscUsageBitMask, ExternalConstantBufferParam[2] and
    // DataInterfaceParameters (each: uint32 ShaderParametersOffset, then the data interface's type and parameters, 24 bytes)
    protected override FShader ReadShader(FMemoryImageArchive Ar)
    {
        var shader = new FShader(Ar);
        var end = Ar.Position;
        try
        {
            Ar.Position = end.Align(8) + 8;
            shader.NiagaraDataInterfaceOffsets = Ar.ReadArray(() =>
            {
                var offset = Ar.Read<uint>();
                Ar.Position += 20;
                return offset;
            });
        }
        catch
        {
            shader.NiagaraDataInterfaceOffsets = null;
        }
        Ar.Position = end;
        return shader;
    }
}
