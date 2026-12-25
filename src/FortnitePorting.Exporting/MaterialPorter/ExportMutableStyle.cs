using FortnitePorting.Exporting.Styles;

namespace FortnitePorting.Exporting.MaterialPorter;

/// <summary>A Mutable outfit channel's pick: the option's index, or for a spray slot the spray's path ("" for none, null its own).</summary>
public class ExportMutableStyle : ExportStyleBase
{
    public string Channel = "";
    public int Option;
    public string? Spray;
}
