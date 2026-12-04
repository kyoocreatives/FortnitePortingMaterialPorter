using CUE4Parse_Conversion.Options;
using CUE4Parse_Conversion.Writers.UEFormat.Enums;

namespace FortnitePorting.Exporting.Models;

public class ExportSettings
{
    public EFileCompressionFormat CompressionFormat { get; set; } = EFileCompressionFormat.ZSTD;
    public EImageFormat ImageFormat { get; set; } = EImageFormat.PNG;
    /// <summary>MP: pixels, the largest a texture is exported at (0: full size).</summary>
    public int MaxTextureSize { get; set; }
    /// <summary>MP: the same for a map or prefab (hundreds of textures).</summary>
    public int MapTextureSize { get; set; } = 1024;
    /// <summary>MP: on maps and prefabs, each texture only as large as the objects using it need (up to MapTextureSize).</summary>
    public bool MapTextureSizeByObject { get; set; } = true;
    /// <summary>MP: for scenes the UE render bridge draws: Blender makes light previews; textures go out at full size for UE.</summary>
    public bool BridgeImport { get; set; }
    /// <summary>MP: every Nth line of a landscape's grid imported (1: all).</summary>
    public int LandscapeDetail { get; set; } = 1;
    /// <summary>MP: the cap an export of this type uses. None on a Bridge import: UE streams the mips itself.</summary>
    public int TextureCapFor(EExportType type) => BridgeImport ? 0 : type is EExportType.World or EExportType.Prefab ? MapTextureSize : MaxTextureSize;
    public bool ExportMaterials { get; set; } = true;
    public EMeshFormat MeshFormat { get; set; } = EMeshFormat.UEFormat;
    public EMeshQuality MeshQuality { get; set; } = EMeshQuality.All;
    public bool ExportNanite { get; set; } = false;
    public bool ImportInstancedFoliage { get; set; } = true;
    public bool ImportLobbyPoses { get; set; } = false;
    public ESoundFormat SoundFormat { get; set; } = ESoundFormat.WAV;
    public bool OpenFoldersOnExport { get; set; } = false;

    public ExportOptions CreateExportOptions(bool includeDisabledMeshSections = false)
    {
        return new ExportOptions(
            meshFormat: MeshFormat,
            naniteMeshFormat: ExportNanite ? ENaniteMeshFormat.NaniteLast : ENaniteMeshFormat.NoNanite,
            meshQuality: MeshQuality,
            textureFormat: ImageFormat switch
            {
                EImageFormat.TGA => ETextureFormat.Tga,
                _ => ETextureFormat.Png
            },
            compressionFormat: CompressionFormat,
            exportMorphTargets: true,
            exportMaterials: false,
            includeDisabledMeshSections: includeDisabledMeshSections);
    }
}
