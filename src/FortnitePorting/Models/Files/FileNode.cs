using System;
using System.Collections.Generic;
using System.Linq;
using System.Threading;
using CUE4Parse.FileProvider.Objects;
using CUE4Parse.UE4.VirtualFileSystem;

namespace FortnitePorting.Models.Files;

/// <summary>
/// A file or folder of the game's file tree. A folder only holds the indices of the files below it
/// and creates its children the first time they are accessed.
/// </summary>
public class FileNode
{
    public string Name { get; }
    public string Path { get; }
    public ENodeType Type { get; }

    public int FileChildCount => GetChildren().FileCount;
    public int FolderChildCount => GetChildren().FolderCount;
    public IReadOnlyCollection<FileNode> Children => GetChildren().Nodes;

    private readonly GameFile[] _files;
    private readonly int _depth;
    private readonly List<string> _vfsNames = [];

    // released once the children exist, as they hold the same indices
    private List<int>? _fileIndices;
    private ChildCollection? _children;
    private readonly Lock _childrenLock = new();

    private FileNode(string name, string path, ENodeType type, GameFile[] files, int depth)
    {
        Name = name;
        Path = path;
        Type = type;
        _files = files;
        _depth = depth;
    }

    public static FileNode CreateRoot(string name, GameFile[] files)
    {
        return new FileNode(name, string.Empty, ENodeType.Folder, files, depth: 0)
        {
            _fileIndices = Enumerable.Range(0, files.Length).ToList()
        };
    }

    /// <summary>
    /// Creates everything needed to open the folders that hold at least <paramref name="minFileCount"/> files,
    /// so that opening them later doesn't stall the ui.
    /// </summary>
    public void PrepareLargeFolders(int minFileCount)
    {
        if (_fileIndices is not { } fileIndices || fileIndices.Count < minFileCount) return;

        foreach (var child in Children)
        {
            child.PrepareLargeFolders(minFileCount);

            // an opened folder shows the child count of its subfolders
            child.GetChildren();
        }
    }

    public bool IsInAnyVfs(HashSet<string> vfsNames)
    {
        foreach (var vfsName in _vfsNames)
        {
            if (vfsNames.Contains(vfsName))
                return true;
        }

        return false;
    }

    private void AddVfsName(string vfsName)
    {
        if (string.IsNullOrEmpty(vfsName)) return;

        // files are grouped by vfs, so the last added name is nearly always the one we are looking for
        if (_vfsNames.Count > 0 && _vfsNames[^1] == vfsName) return;
        if (!_vfsNames.Contains(vfsName))
            _vfsNames.Add(vfsName);
    }

    private ChildCollection GetChildren()
    {
        if (Volatile.Read(ref _children) is { } existingChildren) return existingChildren;

        lock (_childrenLock)
        {
            if (_children is not null) return _children;

            var children = CreateChildren();
            Volatile.Write(ref _children, children);
            _fileIndices = null;
            return children;
        }
    }

    private ChildCollection CreateChildren()
    {
        if (Type is ENodeType.File || _fileIndices is null) return ChildCollection.Empty;

        var nodes = new Dictionary<string, FileNode>();
        var nodesByName = nodes.GetAlternateLookup<ReadOnlySpan<char>>();
        var fileCount = 0;

        foreach (var index in _fileIndices)
        {
            var file = _files[index];
            var path = file.Path;
            if (!TryGetPart(path, _depth, out var part)) continue;

            var isFile = !TryGetPart(path, _depth + 1, out _);
            var name = path.AsSpan(part);
            if (!nodesByName.TryGetValue(name, out var node))
            {
                node = new FileNode(name.ToString(),
                    isFile ? path : path[..part.End],
                    isFile ? ENodeType.File : ENodeType.Folder,
                    _files, _depth + 1);
                nodes.Add(node.Name, node);

                if (isFile) fileCount++;
            }

            if (file is VfsEntry vfsEntry)
                node.AddVfsName(vfsEntry.Vfs.Name);

            if (node.Type is ENodeType.Folder)
                (node._fileIndices ??= []).Add(index);
        }

        return new ChildCollection(nodes.Values.ToArray(), fileCount);
    }

    private static bool TryGetPart(string path, int depth, out Range part)
    {
        var start = 0;
        while (true)
        {
            while (start < path.Length && path[start] == '/') start++;

            if (start == path.Length)
            {
                part = default;
                return false;
            }

            var length = path.AsSpan(start).IndexOf('/');
            var end = length < 0 ? path.Length : start + length;
            if (depth-- == 0)
            {
                part = start..end;
                return true;
            }

            start = end;
        }
    }

    private sealed record ChildCollection(FileNode[] Nodes, int FileCount)
    {
        public static readonly ChildCollection Empty = new([], 0);

        public int FolderCount => Nodes.Length - FileCount;
    }
}
