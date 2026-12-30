using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Interop;
using System.Windows.Media;
using Microsoft.Win32;

namespace MechrevoFan.Desktop;

internal sealed class SystemTheme : IDisposable
{
    private const string PersonalizeKey = @"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize";
    private static readonly Dictionary<string, string> DarkPalette = new()
    {
        ["CanvasBrush"] = "#202020", ["SidebarBrush"] = "#242425", ["SurfaceBrush"] = "#2A2A2C",
        ["InkBrush"] = "#F5F5F8", ["MutedBrush"] = "#BCBCC5", ["DividerBrush"] = "#3B3B40",
        ["ButtonBorderBrush"] = "#4A4A50", ["HoverBrush"] = "#35353A", ["SelectedBrush"] = "#2D4056",
        ["AccentBrush"] = "#8FC7FF", ["AccentHoverBrush"] = "#A9D4FF", ["AccentPressedBrush"] = "#75B5F9",
        ["PrimaryBackgroundBrush"] = "#8FC7FF", ["PrimaryInkBrush"] = "#10263D", ["ConnectedBrush"] = "#6ADEA9",
        ["ErrorBrush"] = "#FFADB2", ["NoticeBackgroundBrush"] = "#4C3C20", ["NoticeInkBrush"] = "#F4D994",
        ["CpuBrush"] = "#7BC6FF", ["GpuBrush"] = "#BBA7F7",
        ["ChartGridBrush"] = "#3D3D45", ["ChartAxisBrush"] = "#888894", ["SwitchKnobBrush"] = "#BCBCC5",
        ["ScrollThumbBrush"] = "#73737D"
    };

    private readonly Window window;
    private HwndSource? source;
    private bool disposed;
    private bool? usingDarkPalette;

    public SystemTheme(Window window)
    {
        this.window = window;
        Apply();
        window.SourceInitialized += SourceInitialized;
        SystemEvents.UserPreferenceChanged += PreferenceChanged;
    }

    private void SourceInitialized(object? sender, EventArgs args)
    {
        source = (HwndSource?)PresentationSource.FromVisual(window);
        source?.AddHook(WindowMessage);
        Apply();
    }

    private void PreferenceChanged(object sender, UserPreferenceChangedEventArgs args) => Refresh();

    private nint WindowMessage(nint hwnd, int message, nint wParam, nint lParam, ref bool handled)
    {
        if (message is 0x001A or 0x031A)
            Refresh();
        return 0;
    }

    private void Refresh()
    {
        if (!disposed && !window.Dispatcher.HasShutdownStarted)
            window.Dispatcher.InvokeAsync(() => { if (!disposed) Apply(); });
    }

    private void Apply()
    {
        using var key = Registry.CurrentUser.OpenSubKey(PersonalizeKey);
        var dark = !SystemParameters.HighContrast && key?.GetValue("AppsUseLightTheme") is 0;
        ApplyPalette(dark);

        if (source is not null)
        {
            var enabled = dark ? 1 : 0;
            _ = DwmSetWindowAttribute(source.Handle, 20, ref enabled, sizeof(int));
        }
    }

    private void ApplyPalette(bool dark)
    {
        if (usingDarkPalette == dark)
            return;
        usingDarkPalette = dark;
        foreach (var (name, value) in DarkPalette)
        {
            if (dark)
            {
                var brush = new SolidColorBrush((Color)ColorConverter.ConvertFromString(value));
                brush.Freeze();
                window.Resources[name] = brush;
            }
            else
                window.Resources.Remove(name);
        }
    }

    public void Dispose()
    {
        disposed = true;
        source?.RemoveHook(WindowMessage);
        window.SourceInitialized -= SourceInitialized;
        SystemEvents.UserPreferenceChanged -= PreferenceChanged;
    }

    [DllImport("dwmapi.dll")]
    private static extern int DwmSetWindowAttribute(nint hwnd, int attribute, ref int value, int size);
}
