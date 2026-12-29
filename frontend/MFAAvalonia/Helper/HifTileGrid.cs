using Avalonia;
using Avalonia.Controls.Primitives;
using System;

namespace MFAAvalonia.Helper;

public sealed class HifTileGrid : UniformGrid
{
    public const double CardTileWidth = 340;

    public double MinTileWidth { get; init; } = 296;

    protected override Size MeasureOverride(Size availableSize)
    {
        Columns = double.IsInfinity(availableSize.Width)
            ? Math.Max(1, Children.Count)
            : Math.Max(1, (int)(availableSize.Width / MinTileWidth));
        return base.MeasureOverride(availableSize);
    }
}
