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
        using var showRequested = new EventWaitHandle(false, EventResetMode.AutoReset, @"Local\MechrevoFan.ShowWindow");
        using var instance = new Mutex(initiallyOwned: true, @"Local\MechrevoFan", out var ownsInstance);
        if (!ownsInstance)
        {
            if (!fromLogon)
                showRequested.Set();
            return;
        }

        var app = new Application { ShutdownMode = ShutdownMode.OnExplicitShutdown };
        var storage = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            "MechrevoFan", "presets.json");
        var controller = new AppController(new FanControl(() => new AcpiDriver(),
            Path.Combine(Path.GetDirectoryName(storage)!, "fan-ownership.json")), new PresetStore(storage), new AutoStart());
        var window = new MainWindow(controller);
        app.MainWindow = window;
        var exiting = false;
        var confirmingExit = false;
        using var tray = new TrayIcon(window, ShowWindow, () => _ = ExitAsync());
        window.Closing += (_, args) =>
        {
            if (exiting)
                return;
            args.Cancel = true;
            // Hide after WPF has finished processing WM_CLOSE.
            window.Dispatcher.BeginInvoke(DispatcherPriority.Send, new Action(window.Hide));
        };
        app.Startup += (_, _) =>
        {
            tray.Show();
            controller.Start();
            if (!fromLogon)
                ShowWindow();
        };

        var activation = ThreadPool.RegisterWaitForSingleObject(showRequested, (_, _) =>
            window.Dispatcher.BeginInvoke(new Action(ShowWindow)), null, Timeout.Infinite, executeOnlyOnce: false);
        try { app.Run(); }
        finally { activation.Unregister(null); }

        void ShowWindow()
        {
            if (exiting)
                return;
            window.Show();
            if (window.WindowState == WindowState.Minimized)
                window.WindowState = WindowState.Normal;
            window.Activate();
        }

        async Task ExitAsync()
        {
            if (exiting || confirmingExit)
                return;
            if (controller.HasUnsavedEdits && ConfirmExit() != MessageBoxResult.Yes)
                return;

            exiting = true;
            window.Hide();
            try { await controller.DisposeAsync(); }
            catch (Exception ex)
            {
                MessageBox.Show($"未能确认已交还风扇控制。{ex.Message}", window.Title,
                    MessageBoxButton.OK, MessageBoxImage.Warning);
            }
            finally
            {
                app.Shutdown();
            }
        }

        MessageBoxResult ConfirmExit()
        {
            confirmingExit = true;
            try
            {
                ShowWindow();
                return MessageBox.Show(window, "还有未保存的曲线修改。要退出吗？", "退出风扇控制器",
                    MessageBoxButton.YesNo, MessageBoxImage.Question, MessageBoxResult.No);
            }
            finally { confirmingExit = false; }
        }
    }
}
