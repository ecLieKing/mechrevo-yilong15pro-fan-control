using System.ComponentModel;
using System.Drawing;
using System.Drawing.Drawing2D;
using Forms = System.Windows.Forms;
using Media = System.Windows.Media;
using Application = System.Windows.Application;
using Window = System.Windows.Window;

namespace MechrevoFan.Desktop;

internal sealed class TrayIcon : IDisposable
{
    private readonly Forms.NotifyIcon icon;
    private readonly Icon artwork;
    private readonly TrayMenu menu;

    public TrayIcon(Window window, Action showWindow, Action exit)
    {
        var resource = Application.GetResourceStream(new Uri("/Assets/fan.ico", UriKind.Relative));
        using var stream = resource.Stream;
        artwork = new Icon(stream, Forms.SystemInformation.SmallIconSize);
        menu = new TrayMenu(window);
        menu.Items.Add(new Forms.ToolStripMenuItem("打开窗口", null, (_, _) => showWindow()));
        menu.Items.Add(new Forms.ToolStripSeparator());
        menu.Items.Add(new Forms.ToolStripMenuItem("退出程序", null, (_, _) => exit()));
        icon = new Forms.NotifyIcon { Icon = artwork, Text = window.Title, ContextMenuStrip = menu };
        icon.MouseClick += (_, args) =>
        {
            if (args.Button == Forms.MouseButtons.Left)
                showWindow();
        };
    }

    public void Show() => icon.Visible = true;

    public void Dispose()
    {
        icon.Dispose();
        menu.Dispose();
        artwork.Dispose();
    }

    private sealed class TrayMenu(Window window) : Forms.ContextMenuStrip
    {
        private readonly TrayMenuRenderer renderer = new();

        protected override void OnOpening(CancelEventArgs e)
        {
            var highContrast = Forms.SystemInformation.HighContrast;
            BackColor = highContrast ? SystemColors.Menu : ColorOf("SurfaceBrush");
            ForeColor = highContrast ? SystemColors.MenuText : ColorOf("InkBrush");
            renderer.Hover = ColorOf("HoverBrush");
            renderer.Border = ColorOf("ButtonBorderBrush");
            renderer.Divider = ColorOf("DividerBrush");
            if (highContrast)
                RenderMode = Forms.ToolStripRenderMode.System;
            else
                Renderer = renderer;

            ShowImageMargin = false;
            Padding = new Forms.Padding(Scale(5));
            foreach (Forms.ToolStripItem item in Items)
            {
                item.ForeColor = ForeColor;
                if (item is Forms.ToolStripMenuItem)
                    item.Padding = new Forms.Padding(Scale(14), Scale(5), Scale(50), Scale(5));
            }
            base.OnOpening(e);
        }

        protected override void OnOpened(EventArgs e)
        {
            UpdateShape();
            base.OnOpened(e);
        }

        protected override void OnSizeChanged(EventArgs e)
        {
            base.OnSizeChanged(e);
            if (Visible)
                UpdateShape();
        }

        private void UpdateShape()
        {
            var previous = Region;
            if (Forms.SystemInformation.HighContrast || Width < 20 || Height < 20)
                Region = null;
            else
            {
                using var path = Rounded(new Rectangle(0, 0, Width, Height), Scale(8));
                Region = new Region(path);
            }
            previous?.Dispose();
        }

        private int Scale(int px) => (px * DeviceDpi + 48) / 96;

        private Color ColorOf(string resource)
        {
            var brush = (Media.SolidColorBrush)window.FindResource(resource);
            return Color.FromArgb(brush.Color.R, brush.Color.G, brush.Color.B);
        }
    }

    private sealed class TrayMenuRenderer : Forms.ToolStripRenderer
    {
        public Color Hover { get; set; }
        public Color Border { get; set; }
        public Color Divider { get; set; }

        protected override void OnRenderToolStripBackground(Forms.ToolStripRenderEventArgs e)
        {
            using var background = new SolidBrush(e.ToolStrip.BackColor);
            e.Graphics.FillRectangle(background, e.AffectedBounds);
        }

        protected override void OnRenderToolStripBorder(Forms.ToolStripRenderEventArgs e)
        {
            e.Graphics.SmoothingMode = SmoothingMode.AntiAlias;
            using var pen = new Pen(Border);
            using var path = Rounded(new Rectangle(0, 0, e.ToolStrip.Width - 1, e.ToolStrip.Height - 1),
                Scale(e.ToolStrip, 8));
            e.Graphics.DrawPath(pen, path);
        }

        protected override void OnRenderMenuItemBackground(Forms.ToolStripItemRenderEventArgs e)
        {
            if (!e.Item.Selected && !e.Item.Pressed)
                return;
            e.Graphics.SmoothingMode = SmoothingMode.AntiAlias;
            using var brush = new SolidBrush(Hover);
            using var path = Rounded(new Rectangle(Point.Empty, e.Item.Size), Scale(e.ToolStrip, 5));
            e.Graphics.FillPath(brush, path);
        }

        protected override void OnRenderItemText(Forms.ToolStripItemTextRenderEventArgs e)
        {
            var inset = Scale(e.ToolStrip, 12);
            var bounds = new Rectangle(inset, 0, e.Item.Width - 2 * inset, e.Item.Height);
            Forms.TextRenderer.DrawText(e.Graphics, e.Text, e.TextFont, bounds, e.TextColor,
                Forms.TextFormatFlags.Left | Forms.TextFormatFlags.VerticalCenter | Forms.TextFormatFlags.SingleLine);
        }

        protected override void OnRenderSeparator(Forms.ToolStripSeparatorRenderEventArgs e)
        {
            var inset = Scale(e.ToolStrip, 6);
            var y = e.Item.Height / 2;
            using var pen = new Pen(Divider);
            e.Graphics.DrawLine(pen, inset, y, e.Item.Width - inset, y);
        }

        private static int Scale(Forms.ToolStrip? strip, int px) => (px * (strip?.DeviceDpi ?? 96) + 48) / 96;
    }

    private static GraphicsPath Rounded(Rectangle bounds, int radius)
    {
        var path = new GraphicsPath();
        var diameter = Math.Min(radius * 2, Math.Min(bounds.Width, bounds.Height));
        if (diameter <= 0)
            return path;
        path.AddArc(bounds.Left, bounds.Top, diameter, diameter, 180, 90);
        path.AddArc(bounds.Right - diameter, bounds.Top, diameter, diameter, 270, 90);
        path.AddArc(bounds.Right - diameter, bounds.Bottom - diameter, diameter, diameter, 0, 90);
        path.AddArc(bounds.Left, bounds.Bottom - diameter, diameter, diameter, 90, 90);
        path.CloseFigure();
        return path;
    }
}
