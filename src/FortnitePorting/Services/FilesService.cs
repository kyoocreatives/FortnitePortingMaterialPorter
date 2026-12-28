using System;
using System.Collections.Generic;
using System.Threading;
using System.Threading.Tasks;
using CommunityToolkit.Mvvm.ComponentModel;
using DynamicData;
using FortnitePorting.Framework;
using FortnitePorting.Models.Files;
using CUE4Parse.FileProvider.Objects;
using CUE4Parse.UE4.VirtualFileSystem;

namespace FortnitePorting.Services;

public partial class FilesService : ObservableObject, IService, IResettable
{
    private const int ProgressBatchSize = 2048;
    private const int LargeFolderFileCount = 20_000;

    public FileNode RootFileNode { get; private set; } = CreateRootNode([]);

    public SourceCache<FlatItem, string> FlatViewAssetCache = new(item => item.Path);

    [ObservableProperty, NotifyPropertyChangedFor(nameof(LoadingPercentageText))] private int _loadedFiles;
    [ObservableProperty, NotifyPropertyChangedFor(nameof(LoadingPercentageText))] private int _totalFiles = int.MaxValue;
    [ObservableProperty] private bool _isLoading = true;

    private readonly Lock _flatViewLock = new();
    private GameFile[]? _files;
    private bool _flatViewRequested;
    private bool _flatViewLoaded;

    public string LoadingPercentageText => $"{(LoadedFiles == 0 && TotalFiles == 0 ? 0 : LoadedFiles * 100f / TotalFiles):N0}%";

    public void Reset()
    {
        lock (_flatViewLock)
        {
            _files = null;
            _flatViewRequested = false;
            _flatViewLoaded = false;
            FlatViewAssetCache.Dispose();
            FlatViewAssetCache = new SourceCache<FlatItem, string>(item => item.Path);
        }

        RootFileNode = CreateRootNode([]);
        LoadedFiles = 0;
        TotalFiles = int.MaxValue;
        IsLoading = true;
    }

    public async Task Initialize()
    {
        if (UEParse.Provider is null) return;

        await TaskService.RunDispatcherAsync(() =>
        {
            IsLoading = true;
            LoadedFiles = 0;
        });

        await TaskService.RunAsync(BuildFileList);

        await TaskService.RunDispatcherAsync(() => IsLoading = false);
    }

    private void BuildFileList()
    {
        var totalFiles = UEParse.Provider.Files.Count;
        TaskService.RunDispatcher(() => TotalFiles = totalFiles);

        var files = new List<GameFile>();
        var processed = 0;
        var lastReported = 0;

        foreach (var (_, file) in UEParse.Provider.Files)
        {
            processed++;

            if (IsValidFilePath(file.Path))
                files.Add(file);

            if (processed - lastReported >= ProgressBatchSize || processed == totalFiles)
            {
                lastReported = processed;
                var report = processed;
                TaskService.RunDispatcher(() => LoadedFiles = report);
            }
        }

        var validFiles = files.ToArray();
        var rootNode = CreateRootNode(validFiles);
        rootNode.PrepareLargeFolders(LargeFolderFileCount);
        RootFileNode = rootNode;

        lock (_flatViewLock)
        {
            _files = validFiles;
            if (_flatViewRequested)
                LoadFlatView();
        }
    }

    /// <summary>
    /// Fills <see cref="FlatViewAssetCache"/> the first time a flat view is opened, or once the files are loaded if they aren't yet.
    /// </summary>
    public Task EnsureFlatViewLoadedAsync() => _flatViewLoaded ? Task.CompletedTask : Task.Run(() =>
    {
        lock (_flatViewLock)
        {
            _flatViewRequested = true;
            LoadFlatView();
        }
    });

    private void LoadFlatView()
    {
        if (_flatViewLoaded || _files is null) return;

        FlatViewAssetCache.Edit(updater =>
        {
            foreach (var file in _files)
                updater.AddOrUpdate(new FlatItem(file.Path, file is VfsEntry vfsEntry ? vfsEntry.Vfs.Name : string.Empty));
        });
        _flatViewLoaded = true;
    }

    private static FileNode CreateRootNode(GameFile[] files) => FileNode.CreateRoot("Files", files);

    private bool IsValidFilePath(string path)
    {
        var isValidExtension = path.EndsWith(".uasset", StringComparison.Ordinal)
                               || path.EndsWith(".umap", StringComparison.Ordinal)
                               || path.EndsWith(".ufont", StringComparison.Ordinal);
        var isVerse = path.Contains("/_Verse/");
        return isValidExtension && !isVerse;
    }
}
