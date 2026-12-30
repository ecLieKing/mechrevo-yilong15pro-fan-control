using System.Windows;
using System.Windows.Automation;

namespace MechrevoFan.Desktop;

public partial class PresetNameWindow : Window
{
    private readonly Func<string, string?> apply;
    private readonly SystemTheme theme;

    public PresetNameWindow(string title, string initialName, Func<string, string?> apply, string label = "预设名称")
    {
        this.apply = apply;
        InitializeComponent();
        theme = new SystemTheme(this);
        Title = title;
        EntryLabel.Text = label;
        AutomationProperties.SetName(NameEntry, label);
        NameEntry.Text = initialName;
        Loaded += (_, _) =>
        {
            NameEntry.Focus();
            NameEntry.SelectAll();
        };
    }

    private void Accept_Click(object sender, RoutedEventArgs e)
    {
        var name = NameEntry.Text.Trim();
        var error = apply(name);
        if (string.IsNullOrWhiteSpace(error))
        {
            DialogResult = true;
            return;
        }

        ErrorText.Text = error;
        ErrorText.Visibility = Visibility.Visible;
        NameEntry.Focus();
        NameEntry.SelectAll();
    }

    protected override void OnClosed(EventArgs e)
    {
        theme.Dispose();
        base.OnClosed(e);
    }
}
