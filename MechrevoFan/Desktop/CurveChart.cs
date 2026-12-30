using System.Globalization;
using System.Windows;
using System.Windows.Automation.Peers;
using System.Windows.Input;
using System.Windows.Media;

namespace MechrevoFan.Desktop;

public sealed class CurveChart : FrameworkElement
{
    internal static readonly DependencyProperty AccentProperty = BrushProperty("Accent");
    private static readonly DependencyProperty GridProperty = BrushProperty("Grid");
    private static readonly DependencyProperty AxisProperty = BrushProperty("Axis");
    private static readonly DependencyProperty LabelsProperty = BrushProperty("Labels");
    private static readonly DependencyProperty SurfaceProperty = BrushProperty("Surface");
    private static readonly Typeface AxisTypeface = new("Segoe UI");
    private IReadOnlyList<FanPoint> points = Array.Empty<FanPoint>();
    private const int MaximumSpeed = 100;
    private bool editable;
    private int selectedPoint = -1;
    private int draggedPoint = -1;
    private Point dragStart;
    private int dragOrigin;

    public CurveChart()
    {
        Focusable = true;
        UseLayoutRounding = true;
        SetResourceReference(GridProperty, "ChartGridBrush");
        SetResourceReference(AxisProperty, "ChartAxisBrush");
        SetResourceReference(LabelsProperty, "MutedBrush");
        SetResourceReference(SurfaceProperty, "SurfaceBrush");
    }

    internal event Action<int>? PointSelected;

    internal event Action<int, int>? PointEdited;

    internal void SetCurve(IReadOnlyList<FanPoint> curve, int selection, bool canEdit)
    {
        points = curve;
        selectedPoint = selection;
        editable = canEdit;
        InvalidateVisual();
    }

    private Rect Plot => new(42, 13, Math.Max(1, ActualWidth - 55), Math.Max(1, ActualHeight - 57));

    protected override void OnRender(DrawingContext drawing)
    {
        base.OnRender(drawing);
        drawing.DrawRectangle(Brushes.Transparent, null, new Rect(RenderSize));
        var plot = Plot;
        if (plot.Width < 25 || plot.Height < 25)
            return;
        var stroke = Brush(AccentProperty);
        var accent = (stroke as SolidColorBrush)?.Color ?? Colors.Teal;
        var surface = Brush(SurfaceProperty);

        if (IsKeyboardFocused)
        {
            var focusPen = new Pen(stroke, 1) { DashStyle = DashStyles.Dot };
            drawing.DrawRoundedRectangle(null, focusPen, new Rect(1, 1, ActualWidth - 2, ActualHeight - 2), 8, 8);
        }

        var grid = new Pen(Brush(GridProperty), 1);
        for (var speed = 0; speed <= MaximumSpeed; speed += 10)
        {
            var y = MapY(speed);
            drawing.DrawLine(grid, new Point(plot.Left, y), new Point(plot.Right, y));
            var label = Format($"{speed}%");
            drawing.DrawText(label, new Point(plot.Left - 8 - label.Width, y - label.Height / 2));
        }

        var labelSize = 10.5;
        if (points.Count > 1)
        {
            var available = plot.Width / points.Count - 2;
            labelSize *= Math.Min(1, Math.Max(1, available) / Format("100%").Width);
        }
        for (var i = 0; i < points.Count; i++)
        {
            var x = MapX(i);
            drawing.DrawLine(grid, new Point(x, plot.Top), new Point(x, plot.Bottom));
            var label = Format($"{points[i].Duty}%", labelSize, i == selectedPoint ? stroke : null);
            drawing.DrawText(label, new Point(x - label.Width / 2, plot.Bottom + 7));
        }

        var axis = new Pen(Brush(AxisProperty), 1);
        drawing.DrawLine(axis, plot.BottomLeft, plot.BottomRight);
        drawing.DrawLine(axis, plot.BottomLeft, plot.TopLeft);
        if (points.Count == 0)
            return;

        var axisLabel = Format("各档转速");
        drawing.DrawText(axisLabel, new Point(plot.Left + (plot.Width - axisLabel.Width) / 2, plot.Bottom + 23));
        var nodes = Enumerable.Range(0, points.Count).Select(Position).ToArray();
        if (nodes.Length > 1)
        {
            var fill = new LinearGradientBrush(Color.FromArgb(8, accent.R, accent.G, accent.B),
                Color.FromArgb(52, accent.R, accent.G, accent.B), 90);
            drawing.DrawGeometry(fill, null, CreatePath(nodes, plot.Bottom));
            drawing.DrawGeometry(null, new Pen(stroke, 2.3) { LineJoin = PenLineJoin.Round }, CreatePath(nodes));
        }

        for (var i = 0; i < points.Count; i++)
        {
            if (i != selectedPoint)
                drawing.DrawEllipse(stroke, new Pen(surface, 1.3), nodes[i], 4.3, 4.3);
        }
        if (selectedPoint >= 0 && selectedPoint < points.Count)
        {
            var position = nodes[selectedPoint];
            var halo = new SolidColorBrush(Color.FromArgb(42, accent.R, accent.G, accent.B));
            drawing.DrawEllipse(halo, null, position, 9, 9);
            drawing.DrawEllipse(stroke, new Pen(surface, 1.7), position, 5.5, 5.5);
        }
    }

    private static StreamGeometry CreatePath(Point[] nodes, double? baseline = null)
    {
        var path = new StreamGeometry();
        using var geometry = path.Open();
        geometry.BeginFigure(nodes[0], baseline.HasValue, baseline.HasValue);
        for (var i = 1; i < nodes.Length; i++)
            geometry.LineTo(nodes[i], true, false);
        if (baseline is { } y)
        {
            geometry.LineTo(new Point(nodes[^1].X, y), false, false);
            geometry.LineTo(new Point(nodes[0].X, y), false, false);
        }
        return path;
    }

    protected override void OnMouseLeftButtonDown(MouseButtonEventArgs e)
    {
        base.OnMouseLeftButtonDown(e);
        var mouse = e.GetPosition(this);
        var hit = FindPoint(mouse);
        if (hit < 0)
            return;

        Focus();
        PointSelected?.Invoke(hit);
        if (editable && CaptureMouse())
        {
            draggedPoint = hit;
            dragStart = mouse;
            dragOrigin = points[hit].Duty;
        }
        e.Handled = true;
    }

    protected override void OnMouseMove(MouseEventArgs e)
    {
        base.OnMouseMove(e);
        var mouse = e.GetPosition(this);
        if (editable && draggedPoint >= 0 && IsMouseCaptured)
        {
            var delta = mouse - dragStart;
            var speed = dragOrigin - (int)Math.Round(delta.Y * MaximumSpeed / Plot.Height);
            PointEdited?.Invoke(draggedPoint, Math.Clamp(speed, 0, MaximumSpeed));
        }

        Cursor = editable && (draggedPoint >= 0 || FindPoint(mouse) >= 0) ? Cursors.SizeNS : Cursors.Arrow;
    }

    protected override void OnMouseLeftButtonUp(MouseButtonEventArgs e)
    {
        base.OnMouseLeftButtonUp(e);
        if (draggedPoint < 0)
            return;
        ReleaseMouseCapture();
        e.Handled = true;
    }

    protected override void OnLostMouseCapture(MouseEventArgs e)
    {
        base.OnLostMouseCapture(e);
        draggedPoint = -1;
    }

    protected override void OnKeyDown(KeyEventArgs e)
    {
        base.OnKeyDown(e);
        if (selectedPoint < 0 || selectedPoint >= points.Count)
            return;

        if (e.Key is Key.PageUp or Key.PageDown or Key.Left or Key.Right or Key.Home or Key.End)
        {
            var next = e.Key switch
            {
                Key.Home => 0,
                Key.End => points.Count - 1,
                Key.PageUp or Key.Left => selectedPoint - 1,
                _ => selectedPoint + 1
            };
            PointSelected?.Invoke(Math.Clamp(next, 0, points.Count - 1));
            e.Handled = true;
            return;
        }
        if (!editable)
            return;

        var current = points[selectedPoint];
        var step = Keyboard.Modifiers.HasFlag(ModifierKeys.Control) ? 5 : 1;
        int? changed = e.Key switch
        {
            Key.Down => current.Duty - step,
            Key.Up => current.Duty + step,
            _ => null
        };
        if (changed is { } speed)
        {
            PointEdited?.Invoke(selectedPoint, Math.Clamp(speed, 0, MaximumSpeed));
            e.Handled = true;
        }
    }

    protected override void OnIsKeyboardFocusedChanged(DependencyPropertyChangedEventArgs e)
    {
        base.OnIsKeyboardFocusedChanged(e);
        InvalidateVisual();
    }

    protected override AutomationPeer OnCreateAutomationPeer() => new FrameworkElementAutomationPeer(this);

    private int FindPoint(Point mouse)
    {
        var closest = -1;
        var bestDistance = 12.0;
        for (var i = 0; i < points.Count; i++)
        {
            var distance = (mouse - Position(i)).Length;
            if (distance < bestDistance || distance == bestDistance && i == selectedPoint)
            {
                closest = i;
                bestDistance = distance;
            }
        }
        return closest;
    }

    private Point Position(int index) => new(MapX(index), MapY(points[index].Duty));

    private double MapX(int index) => Plot.Left + (index + 0.5) * Plot.Width / points.Count;

    private double MapY(double speed) => Plot.Bottom - speed * Plot.Height / MaximumSpeed;

    private FormattedText Format(string label, double size = 10.5, Brush? brush = null) => new(label,
        CultureInfo.CurrentUICulture, FlowDirection.LeftToRight, AxisTypeface, size,
        brush ?? Brush(LabelsProperty), VisualTreeHelper.GetDpi(this).PixelsPerDip);

    private Brush Brush(DependencyProperty property) => (Brush)GetValue(property);
    private static DependencyProperty BrushProperty(string name) => DependencyProperty.Register(name,
        typeof(Brush), typeof(CurveChart), new FrameworkPropertyMetadata(Brushes.Gray, FrameworkPropertyMetadataOptions.AffectsRender));
}
