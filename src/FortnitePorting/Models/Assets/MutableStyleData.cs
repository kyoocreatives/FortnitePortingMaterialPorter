namespace FortnitePorting.Models.Assets;

/// <summary>A Mutable outfit's option (Alias, Caper): its channel, and its index there or, in a spray slot, a spray's path ("" for none, null for the outfit's own).</summary>
public partial class MutableStyleData : BaseStyleData
{
    public string Channel { get; }
    public int Option { get; }
    public string? Spray { get; }

    public MutableStyleData(string name, string channel, int option, string? spray = null)
    {
        StyleName = name;
        Channel = channel;
        Option = option;
        Spray = spray;
        ShowName = true;
    }
}
