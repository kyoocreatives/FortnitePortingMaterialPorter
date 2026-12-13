using CUE4Parse.UE4.Assets.Readers;
using CUE4Parse.UE4.Versions;

namespace CUE4Parse.UE4.Assets.Exports.Niagara;

public class UNiagaraScript : UNiagaraScriptBase
{
    public FNiagaraShaderScript[]? LoadedScriptResources;
    // MP: the cooked shader scripts' bytes, kept unread (a GPU emitter's compute shaders; read on demand with the package's names)
    public byte[]? RawScriptResources;

    public override void Deserialize(FAssetArchive Ar, long validPos)
    {
        base.Deserialize(Ar, validPos);

        if (Ar.Position == validPos)
            return;

        if (Ar is { Game: >= GAME_UE4_25, Owner.Provider.ReadShaderMaps: true })
        {
            try
            {
                LoadedScriptResources = Ar.ReadArray(() => new FNiagaraShaderScript(Ar));
            }
            finally
            {
                Ar.Position = validPos;
            }
        }
        else
        {
            // MP: a CPU script's resources are a few bytes; a GPU one's hold its shader maps
            if (validPos - Ar.Position > 256) RawScriptResources = Ar.ReadBytes((int) (validPos - Ar.Position));
            Ar.Position = validPos;
        }
    }
}
