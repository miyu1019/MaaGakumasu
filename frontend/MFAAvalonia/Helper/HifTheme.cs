using Avalonia;
using Avalonia.Media;

namespace MFAAvalonia.Helper;

public static class HifTheme
{
    public static IBrush LineBrush
    {
        get
        {
            var app = Application.Current;
            if (app != null && app.TryGetResource("SukiLightBorderBrush", app.ActualThemeVariant, out var value))
            {
                if (value is IBrush brush) return brush;
                if (value is Color color) return new SolidColorBrush(color);
            }
            return Brushes.LightGray;
        }
    }

    public const double SecondaryOpacity = 0.65;
}
