using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;

namespace MechrevoFan.Desktop;

public partial class CurveEditor : UserControl
{
    private IReadOnlyList<FanPoint> points = Array.Empty<FanPoint>();
    private FanCurve? displayedCurve;
    private bool editable;
    private int selected = -1;

    public CurveEditor()
    {
        InitializeComponent();
        Chart.PointSelected += SelectPoint;
        Chart.PointEdited += PublishDuty;
        AutomationProperties.SetHelpText(Chart, "左右方向键选档，上下方向键调整转速。按住 Ctrl 可每次调整 5%。");
    }

    internal event Action<int, int>? DutyChanged;

    internal void SetChannel(string title, string brush)
    {
        ChannelTitle.Text = title;
        Chart.SetResourceReference(CurveChart.AccentProperty, brush);
        ChannelMarker.SetResourceReference(Border.BackgroundProperty, brush);
        SelectedDuty.SetResourceReference(TextBlock.ForegroundProperty, brush);
    }

    internal void SetCurve(FanCurve? curve, bool canEdit, bool resetSelection)
    {
        if (!resetSelection && ReferenceEquals(displayedCurve, curve) && editable == canEdit)
            return;

        displayedCurve = curve;
        points = curve is null ? Array.Empty<FanPoint>() : curve.Points.Take(curve.LevelCount).ToArray();
        editable = canEdit;
        selected = points.Count == 0 ? -1 : resetSelection ? 0 : Math.Clamp(selected, 0, points.Count - 1);
        Refresh();
    }

    private void SelectPoint(int index)
    {
        if (index == selected)
            return;

        selected = index;
        Refresh();
    }

    private void Refresh()
    {
        Chart.SetCurve(points, selected, editable);
        Details.Visibility = selected < 0 ? Visibility.Collapsed : Visibility.Visible;
        if (selected < 0)
        {
            AutomationProperties.SetName(Chart, $"{ChannelTitle.Text}曲线");
            return;
        }

        var point = points[selected];
        var cooling = point.DownT == 255 ? "—" : $"{point.DownT} °C";
        SelectedLevel.Text = $"第 {selected + 1} 档";
        SelectedTemperatures.Text = $"升温 {point.UpT} °C  ·  降温 {cooling}";
        SelectedDuty.Text = $"{point.Duty}%";
        AutomationProperties.SetName(Chart, $"{ChannelTitle.Text}曲线，第 {selected + 1} 档，转速 {point.Duty}%");
    }

    private void PublishDuty(int index, int speed)
    {
        if (editable && points[index].Duty != speed)
            DutyChanged?.Invoke(index, speed);
    }
}
