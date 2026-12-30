using System.Windows;
using System.Windows.Controls;
using System.Windows.Controls.Primitives;
using System.Windows.Input;

namespace MechrevoFan.Desktop;

public partial class MainWindow : Window
{
    private readonly IAppController controller;
    private readonly SystemTheme theme;
    private IReadOnlyList<PresetItem> displayedPresets = Array.Empty<PresetItem>();
    private Guid? displayedSelection;
    private bool synchronizing;
    private bool connectionAvailable;
    private bool autoStartEnabled;
    private bool synchronizingAutoStart;
    private bool synchronizingBoost;

    public MainWindow(IAppController controller)
    {
        this.controller = controller;
        InitializeComponent();
        theme = new SystemTheme(this);
        CpuEditor.SetChannel("CPU 风扇", "CpuBrush");
        GpuEditor.SetChannel("GPU 风扇", "GpuBrush");
        CpuTemperatureCard.SetSensor("CPU");
        Gpu0TemperatureCard.SetSensor("GPU0");
        Gpu1TemperatureCard.SetSensor("GPU1");
        CpuEditor.DutyChanged += (index, duty) => controller.SetDuty(FanChannel.Cpu, index, duty);
        GpuEditor.DutyChanged += (index, duty) => controller.SetDuty(FanChannel.Gpu, index, duty);
        RefreshAutoStart();
        controller.Changed += Refresh;
        Refresh();
    }

    protected override void OnClosed(EventArgs e)
    {
        controller.Changed -= Refresh;
        theme.Dispose();
        base.OnClosed(e);
    }

    private void Refresh()
    {
        var state = controller.State;
        var selectionChanged = displayedSelection != state.SelectedId;
        var selected = state.Presets.FirstOrDefault(preset => preset.Id == state.SelectedId);
        var text = selected?.Name ?? "风扇控制";
        var draft = state.Draft;
        var canEdit = draft is not null && !state.Busy;
        var canWrite = selected is not null && !state.Busy;

        synchronizing = true;
        try
        {
            if (!displayedPresets.SequenceEqual(state.Presets))
            {
                displayedPresets = state.Presets.ToArray();
                PresetList.ItemsSource = displayedPresets;
            }
            if (!Equals(PresetList.SelectedItem, selected))
            {
                PresetList.SelectedItem = selected;
                if (selected is not null)
                    PresetList.ScrollIntoView(selected);
            }
            displayedSelection = state.SelectedId;
        }
        finally
        {
            synchronizing = false;
        }

        PresetTitle.Text = text;
        PresetTitle.ToolTip = selected?.Name;
        DirtyBadge.Visibility = state.Dirty ? Visibility.Visible : Visibility.Collapsed;
        if (connectionAvailable != state.Boost.HasValue)
        {
            connectionAvailable = state.Boost.HasValue;
            ConnectionMarker.SetResourceReference(System.Windows.Shapes.Shape.FillProperty, connectionAvailable ? "ConnectedBrush" : "MutedBrush");
        }
        ConnectionText.Text = string.IsNullOrWhiteSpace(state.Connection) ? "设备状态未知" : state.Connection;
        ConnectionText.ToolTip = ConnectionText.Text;
        CpuTemperatureCard.SetReading("处理器", state.CpuTemperature, state.CpuTemperature.HasValue);
        Gpu0TemperatureCard.SetReading(state.Gpu0.Label, state.Gpu0.IsAvailable ? state.Gpu0.Temperature : 0, state.Gpu0.IsAvailable);
        Gpu1TemperatureCard.SetReading(state.Gpu1.Label, state.Gpu1.IsAvailable ? state.Gpu1.Temperature : 0, state.Gpu1.IsAvailable);

        CreateButton.IsEnabled = !state.Busy;
        PresetList.IsEnabled = !state.Busy;
        CopyButton.IsEnabled = canWrite && state.Sources.Count > 0;
        SaveButton.IsEnabled = canWrite && state.Dirty && draft is not null;
        ApplyButton.IsEnabled = canWrite && draft is not null;
        MinimumButton.IsEnabled = canEdit;
        UndoMinimumButton.IsEnabled = canEdit;
        UndoMinimumButton.Visibility = state.CanUndoMinimum ? Visibility.Visible : Visibility.Collapsed;

        CurveWorkspace.Visibility = draft is null ? Visibility.Collapsed : Visibility.Visible;
        EmptyWorkspace.Visibility = draft is null ? Visibility.Visible : Visibility.Collapsed;
        EmptyMessage.Text = selected is null ? "新建或选择一个本地预设。" : state.Sources.Count > 0
            ? "当前预设没有可用的风扇曲线，请选择一个来源复制。"
            : "当前预设没有可用的风扇曲线。";
        CpuEditor.SetCurve(draft?.Cpu, canEdit, selectionChanged);
        GpuEditor.SetCurve(draft?.Gpu, canEdit, selectionChanged);

        BoostSwitch.IsEnabled = state.CanBoost && !state.Busy;
        synchronizingBoost = true;
        try { BoostSwitch.IsChecked = state.Boost == true; }
        finally { synchronizingBoost = false; }
        BoostSwitch.ToolTip = state.Boost switch { true => "关闭强冷", false => "开启强冷", null => "风扇状态未知" };

        OperationStatus.Text = state.Status;
        OperationStatus.Visibility = string.IsNullOrWhiteSpace(state.Status) ? Visibility.Collapsed : Visibility.Visible;
        AppliedText.Text = $"自定义模式预设 · {state.AppliedName}";
        AppliedText.Visibility = string.IsNullOrWhiteSpace(state.AppliedName) ? Visibility.Collapsed : Visibility.Visible;
        OperationError.Text = state.Error;
        OperationError.Visibility = string.IsNullOrWhiteSpace(state.Error) ? Visibility.Collapsed : Visibility.Visible;
        OperationProgress.IsIndeterminate = state.Busy;
        OperationProgress.Visibility = state.Busy ? Visibility.Visible : Visibility.Collapsed;
    }

    private void PresetList_SelectionChanged(object sender, SelectionChangedEventArgs e)
    {
        if (!synchronizing && PresetList.SelectedItem is PresetItem item && item.Id != controller.State.SelectedId)
            controller.Select(item.Id);
    }

    private void Create_Click(object sender, RoutedEventArgs e) => ShowNameDialog("新建预设", string.Empty, controller.Create);

    private void Rename_Click(object sender, RoutedEventArgs e)
    {
        if (sender is Button { DataContext: PresetItem item })
            RenamePreset(item);
    }

    private void Delete_Click(object sender, RoutedEventArgs e)
    {
        if (sender is Button { DataContext: PresetItem item })
            DeletePreset(item);
    }

    private void PresetList_PreviewKeyDown(object sender, KeyEventArgs e)
    {
        if (Keyboard.Modifiers != ModifierKeys.None || e.OriginalSource is not ListBoxItem { DataContext: PresetItem item })
            return;

        if (e.Key == Key.F2)
            RenamePreset(item);
        else if (e.Key == Key.Delete)
            DeletePreset(item);
        else
            return;

        e.Handled = true;
    }

    private void RenamePreset(PresetItem item) =>
        ShowNameDialog("重命名预设", item.Name, name => controller.Rename(item.Id, name));

    private void DeletePreset(PresetItem item)
    {
        var message = $"删除预设“{item.Name}”？";
        if (controller.State.AppliedId == item.Id)
            message += "\n删除后，自定义模式将使用原厂风扇控制。";

        if (MessageBox.Show(this, message, "删除预设", MessageBoxButton.YesNo, MessageBoxImage.Warning,
                MessageBoxResult.No) == MessageBoxResult.Yes)
            controller.Delete(item.Id);
    }

    private void ShowNameDialog(string title, string initialName, Action<string> apply)
    {
        var dialog = new PresetNameWindow(title, initialName, name =>
        {
            apply(name);
            return controller.State.Error;
        }) { Owner = this };
        dialog.ShowDialog();
    }

    private void Copy_Click(object sender, RoutedEventArgs e)
    {
        var sources = controller.State.Sources;
        var menu = new ContextMenu
        {
            PlacementTarget = CopyButton,
            Placement = PlacementMode.Bottom,
            MinWidth = Math.Max(172, CopyButton.ActualWidth),
            Style = (Style)FindResource("CopyMenu")
        };
        AddSources(menu, "内置模式", sources.Where(source => source.Mode.HasValue));
        AddSources(menu, "本地预设", sources.Where(source => source.PresetId.HasValue));
        CopyButton.ContextMenu = menu;
        menu.IsOpen = true;
    }

    private void AddSources(ContextMenu menu, string title, IEnumerable<CurveSource> sources)
    {
        var items = sources.ToArray();
        if (items.Length == 0)
            return;

        if (menu.Items.Count != 0)
            menu.Items.Add(new Separator());
        menu.Items.Add(new MenuItem
        {
            Header = title, IsEnabled = false, FontSize = 11, Style = (Style)FindResource("CopyMenuItem")
        });
        foreach (var source in items)
        {
            var item = new MenuItem { Header = source.Name, Style = (Style)FindResource("CopyMenuItem") };
            item.Click += (_, _) => controller.CopyFrom(source);
            menu.Items.Add(item);
        }
    }

    private void Save_Click(object sender, RoutedEventArgs e) => controller.Save();

    private void Minimum_Click(object sender, RoutedEventArgs e)
    {
        var dialog = new PresetNameWindow("最低转速", string.Empty, input =>
        {
            if (!int.TryParse(input, out var duty) || duty is < 0 or > 100)
                return "请输入 0 至 100 的整数。";
            controller.SetMinimumDuty(duty);
            return controller.State.Error;
        }, "CPU 和 GPU 最低转速（%）") { Owner = this };
        dialog.ShowDialog();
    }

    private void UndoMinimum_Click(object sender, RoutedEventArgs e) => controller.UndoMinimumDuty();

    private async void Apply_Click(object sender, RoutedEventArgs e) => await controller.ApplyAsync();

    private async void Boost_Changed(object sender, RoutedEventArgs e)
    {
        if (!synchronizingBoost)
            await controller.SetBoostAsync(BoostSwitch.IsChecked == true);
    }

    private void AutoStart_Changed(object sender, RoutedEventArgs e)
    {
        if (synchronizingAutoStart)
            return;

        string? error = null;
        try
        {
            var enabled = AutoStartSwitch.IsChecked == true;
            controller.SetAutoStart(enabled);
            autoStartEnabled = enabled;
        }
        catch (Exception ex) { error = $"无法设置开机自启动。{ex.Message}"; }
        RefreshAutoStart(error);
    }

    private void RefreshAutoStart(string? error = null)
    {
        try { autoStartEnabled = controller.AutoStartEnabled; }
        catch (Exception ex) { error ??= $"无法读取开机自启动设置。{ex.Message}"; }
        synchronizingAutoStart = true;
        try { AutoStartSwitch.IsChecked = autoStartEnabled; }
        finally { synchronizingAutoStart = false; }
        StartupError.Text = error;
        StartupError.Visibility = error is null ? Visibility.Collapsed : Visibility.Visible;
    }
}
