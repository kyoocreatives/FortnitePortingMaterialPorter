using Avalonia.Controls;
using Avalonia.Interactivity;

namespace FortnitePorting.Views.MaterialPorter;

public partial class StyleChecklist : UserControl
{
    private bool _syncing;

    public StyleChecklist()
    {
        InitializeComponent();
    }

    private void OnAllChanged(object? sender, RoutedEventArgs e)
    {
        if (_syncing || AllBox.IsChecked is not { } all) return;
        if (all) Rows.SelectAll();
        else Rows.UnselectAll();
    }

    // All shows ticked when every row is, empty when none, else mixed
    private void OnRowsChanged(object? sender, SelectionChangedEventArgs e)
    {
        _syncing = true;
        var picked = Rows.SelectedItems?.Count ?? 0;
        AllBox.IsChecked = picked == 0 ? false : picked == Rows.ItemCount ? true : null;
        _syncing = false;
    }
}
