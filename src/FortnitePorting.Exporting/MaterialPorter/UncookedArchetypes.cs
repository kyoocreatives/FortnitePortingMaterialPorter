#nullable disable
using System.Collections.Concurrent;
using global::CUE4Parse.UE4.Assets;
using global::CUE4Parse.UE4.Assets.Exports;
using global::CUE4Parse.UE4.Assets.Exports.Engine;
using global::CUE4Parse.UE4.Objects.Engine;
using global::CUE4Parse.UE4.Objects.UObject;

namespace FortnitePorting.Exporting.MaterialPorter;

/// <summary>
/// The archetype of an object in an uncooked package (a UEFN project's actor), which UE saves without one: only a cook writes
/// TemplateIndex. As UE finds it: an actor's is its class's default object; a component's is that default object's subobject
/// of its name (native components), else the template a Blueprint up its class chain keeps for it (its inherited-component
/// override, else its construction script node).
/// </summary>
public sealed class UncookedArchetypes
{
    readonly ConcurrentDictionary<string, Lazy<UObject>> found = new(StringComparer.OrdinalIgnoreCase);

    public UObject Of(UObject o)
    {
        // the outer's class, not the outer itself: an external actor's level is the map's (loading it reads the whole map)
        if (o.Outer?.Class is not { } outerClass || o.Class == null) return null;
        string Path(ResolvedObject r)
        {
            try { return r.GetPathName(); }
            catch { return null; }
        }
        // an actor: its outer is its level
        if (outerClass.Name.Text == "Level")
            return Path(o.Class) is { } cp ? found.GetOrAdd(cp, _ => new Lazy<UObject>(() => Load(o.Class) is UClass c ? Load(c.ClassDefaultObject) : null)).Value : null;
        return Path(outerClass) is { } ap ? found.GetOrAdd(ap + ":" + o.Name, _ => new Lazy<UObject>(() => Component(Load(outerClass) as UClass, o.Name))).Value : null;
    }

    static UObject Component(UClass cls, string name)
    {
        if (cls == null) return null;
        // a native component: the class default object's subobject of that name
        if (Load(cls.ClassDefaultObject) is { } cdo && cdo.Owner is { } pkg)
            foreach (var e in pkg.GetExports())
                if (e.Name == name && e.Outer?.Name.Text == cdo.Name)
                    return e;
        for (var (c, guard) = (cls, 0); c != null && guard < 16; c = Load(c.SuperStruct) as UClass, guard++)
        {
            if (c is not UBlueprintGeneratedClass bp) continue;
            if (Load(bp.InheritableComponentHandler) is UInheritableComponentHandler ich && ich.FindTemplate(name) is { } over && Load(over) is { } t)
                return t;
            if (Load(bp.SimpleConstructionScript) is USimpleConstructionScript scs)
                foreach (var nodeIndex in scs.AllNodes)
                    if (Load(nodeIndex) is USCS_Node node && node.InternalVariableName.Text == name && Load(node.ComponentTemplate) is { } nt)
                        return nt;
        }
        return null;
    }

    static UObject Load(FPackageIndex i)
    {
        if (i == null || i.IsNull) return null;
        try { return i.Load(); }
        catch { return null; }
    }

    static UObject Load(ResolvedObject r)
    {
        if (r == null) return null;
        try { return r.Load(); }
        catch { return null; }
    }
}
