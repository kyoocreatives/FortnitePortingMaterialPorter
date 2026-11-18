using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using CUE4Parse.FileProvider.Vfs;
using CUE4Parse.UE4.IO;
using CUE4Parse.UE4.Readers;
using CUE4Parse.UE4.Versions;
using CUE4Parse.Utils;
using EpicManifestParser.UE;

namespace FortnitePorting.Models.CUE4Parse;

public partial class HybridFileProvider : AbstractVfsFileProvider     // MP: partial
{
    public bool LoadExtraDirectories;
    public bool LoadOnDemandTocs;
    private readonly DirectoryInfo WorkingDirectory;
    private readonly IEnumerable<DirectoryInfo> ExtraDirectories;
    private const SearchOption SearchOption = System.IO.SearchOption.AllDirectories;
    
    private static readonly EnumerationOptions EnumerationOptions = new()
    {
        RecurseSubdirectories = SearchOption == SearchOption.AllDirectories,
        IgnoreInaccessible = true,
    };

    public HybridFileProvider(VersionContainer? version = null)  : base(version, StringComparer.OrdinalIgnoreCase)
    {
        SkipReferencedTextures = true;
    }

    public HybridFileProvider(string directory, List<DirectoryInfo>? extraDirectories = null, VersionContainer? version = null) : this(version)
    {
        WorkingDirectory = new DirectoryInfo(directory);
        ExtraDirectories = extraDirectories?.Where(dir => dir.Exists) ?? [];
        SkipReferencedTextures = true;
    }

    public override void Initialize()
    {
        InitializeAsync().GetAwaiter().GetResult();
    }

    public async Task InitializeAsync()
    {
        if (!WorkingDirectory.Exists) 
            throw new DirectoryNotFoundException($"Provided installation folder does not exist: {WorkingDirectory.FullName}");
        
        await RegisterFiles(WorkingDirectory);
        
        if (LoadExtraDirectories)
        {
            foreach (var extraDirectory in ExtraDirectories)
            {
                await RegisterFiles(extraDirectory, FortnitePorting.MaterialPorter.IslandBundles.Stale(extraDirectory)); // MP
            }
        }
    }

    private static FileStream OpenShared(string path) =>
        new(path, FileMode.Open, FileAccess.Read, FileShare.ReadWrite | FileShare.Delete);

    public async Task RegisterFiles(DirectoryInfo directory, HashSet<string>? skip = null) // MP: skip
    {
        foreach (var file in directory.EnumerateFiles("*.*", EnumerationOptions))
        {
            if (skip is not null && file.DirectoryName is { } folder && skip.Contains(folder)) continue; // MP: an island's older version
            UEParse.UpdateStatus($"Registering {file.Name}");


            var extension = file.Extension.SubstringAfter('.').ToLower();
            if (extension is "pak" or "utoc")
            {
                RegisterVfs(file.FullName, [ OpenShared(file.FullName) ], it => new FStreamArchive(it, OpenShared(it), Versions));
            }

            if (extension is "uondemandtoc" && LoadOnDemandTocs)
            {
                // MP: a TOC that won't read (an older build's) loses its streaming, not the whole load
                try
                {
                    var archive = new FByteArchive(file.FullName, await File.ReadAllBytesAsync(file.FullName), Versions);
                    var ioChunkToc = new IoChunkToc(archive);
                    await RegisterVfsAsync(ioChunkToc);
                }
                catch (Exception e)
                {
                    Serilog.Log.Warning("[Material Porter] {File}: on-demand TOC not read, its textures stay as installed: {Error}", file.Name, e.Message);
                }
            }
        }
    }
    
    public async Task RegisterFiles(FBuildPatchAppManifest manifest)
    {
        var targetCacheDirectory = Path.Combine(UEParse.CacheFolder.FullName, "uondemandtoc", manifest.Meta.BuildVersion);
        Directory.CreateDirectory(targetCacheDirectory);
        
        foreach (var file in manifest.Files)
        {
            if (!file.FileName.Contains("FortniteGame/Content/Paks")) continue;
            
            UEParse.UpdateStatus($"Registering {file.FileName.SubstringAfterLast("/")}");
            
            // MP: after the last dot (editor data containers are <name>.o.utoc)
            var extension = file.FileName.SubstringAfterLast('.').ToLower();
            if (extension is "pak" or "utoc")
            {
                // MP: random-access archives; a stream archive's seek-then-read mixes up parallel reads
                RegisterRandomAccessVfs(new FRandomAccessStreamArchive(file.FileName, file.GetStream(), Versions), (FArchive?) null,
                    name => new FRandomAccessStreamArchive(name,
                        manifest.Files.First(subFile => subFile.FileName.Equals(name)).GetStream(), Versions));
            }

            if (extension is "uondemandtoc" && LoadOnDemandTocs)
            {
                var targetPath = Path.Combine(targetCacheDirectory, file.FileName.SubstringAfterLast("/"));
                if (!File.Exists(targetPath))
                {
                    await using var fileStream = new FileStream(targetPath, FileMode.Create, FileAccess.Write);
                    await file.GetStream().CopyToAsync(fileStream);
                }
                
                var archive = new FByteArchive(targetPath, await File.ReadAllBytesAsync(targetPath), Versions);
                var ioChunkToc = new IoChunkToc(archive);
                
                await RegisterVfsAsync(ioChunkToc);
            }

        }
    }
}