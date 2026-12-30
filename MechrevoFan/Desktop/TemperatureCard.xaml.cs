using System.Windows;
using System.Windows.Automation;
using System.Windows.Controls;

namespace MechrevoFan.Desktop;

public partial class TemperatureCard : UserControl
{
    private (string? Model, int? Temperature, bool Available)? displayedReading;

    public TemperatureCard()
    {
        InitializeComponent();
    }

    internal void SetSensor(string name) => SensorName.Text = name;

    internal void SetReading(string? model, int? temperature, bool available)
    {
        var reading = (Model: model, Temperature: temperature, Available: available);
        if (displayedReading == reading)
            return;

        if (displayedReading is null || displayedReading?.Model != model)
        {
            SensorModel.Text = model;
            SensorModel.Visibility = string.IsNullOrWhiteSpace(model) ? Visibility.Collapsed : Visibility.Visible;
        }
        if (displayedReading is null || displayedReading?.Temperature != temperature)
            SensorValue.Text = temperature is { } value ? $"{value} °C" : "—";
        if (displayedReading?.Available != available)
        {
            SensorValue.SetResourceReference(TextBlock.ForegroundProperty, available ? "InkBrush" : "MutedBrush");
            AutomationProperties.SetHelpText(SensorValue, available ? string.Empty : "暂无温度读数");
        }

        ToolTip = available ? model : string.IsNullOrWhiteSpace(model) ? "暂无温度读数" : $"{model} · 暂无温度读数";
        displayedReading = reading;
    }
}
