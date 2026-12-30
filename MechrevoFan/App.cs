using System.IO;
using System.Threading;
using System.Windows;
using System.Windows.Threading;
using MechrevoFan.Desktop;
using MechrevoFan.Hardware;
using MechrevoFan.Presets;

namespace MechrevoFan;

public static class App
{
    [STAThread]
    public static void Main(string[] args)
    {
        var fromLogon = args.Contains(AutoStart.LaunchArgument, StringComparer.OrdinalIgnoreCase);
        using var instance = new Mutex(initiallyOwned: true, @"Local\MechrevoFan", out var ownsInstance);
        if (!ownsInstance)
        {
            if (!fromLogon)
                MessageBox.Show("风扇控制器已在运行。", "风扇控制器", MessageBoxButton.OK, MessageBoxImage.Information);
            return;
        }

        var app = new Application { ShutdownMode = ShutdownMode.OnExplicitShutdown };
        var storage = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            "MechrevoFan", "presets.json");
        var controller = new AppController(new FanControl(() => new AcpiDriver(),
            Path.Combine(Path.GetDirectoryName(storage)!, "fan-ownership.json")), new PresetStore(storage), new AutoStart());
        var window = new MainWindow(controller);
        if (fromLogon)
            window.WindowState = WindowState.Minimized;
        window.Loaded += (_, _) => controller.Start();
        var closing = false;
        var confirmed = false;
        window.Closing += async (_, args) =>
        {
            if (confirmed)
                return;

            args.Cancel = true;
            if (closing)
                return;

            if (controller.HasUnsavedEdits && MessageBox.Show(window,
                    "还有未保存的曲线修改。要退出吗？", "退出风扇控制器",
                    MessageBoxButton.YesNo, MessageBoxImage.Question, MessageBoxResult.No) != MessageBoxResult.Yes)
                return;

            closing = true;
            window.IsEnabled = false;
            await Dispatcher.Yield();
            try { await controller.DisposeAsync(); }
            catch (Exception ex)
            {
                MessageBox.Show(window, $"未能确认已交还风扇控制。{ex.Message}", "机械革命风扇控制",
                    MessageBoxButton.OK, MessageBoxImage.Warning);
            }
            finally
            {
                confirmed = true;
                window.Close();
                app.Shutdown();
            }
        };
        app.Run(window);
    }
}
