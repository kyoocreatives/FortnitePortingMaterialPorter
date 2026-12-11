using System.Linq;
using Avalonia.Controls;
using Avalonia.Interactivity;
using FortnitePorting.Models.Assets;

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
        Rows.UnselectAll();
        if (!all) return;
        for (var i = 0; i < Rows.ItemCount; i++)
            if (Rows.Items[i] is ItemEffectStyleData { Importable: true }) Rows.Selection.Select(i);
    }

    // All shows ticked when every row is, empty when none, else mixed
    private void OnRowsChanged(object? sender, SelectionChangedEventArgs e)
    {
        _syncing = true;
        var picked = Rows.SelectedItems?.Count ?? 0;
        var importable = Rows.Items.OfType<ItemEffectStyleData>().Count(r => r.Importable);
        AllBox.IsChecked = picked == 0 ? false : picked >= importable ? true : null;
        _syncing = false;
    }
}
