namespace MechrevoFan.Hardware;

internal sealed class GpuTemperatureMonitor : IDisposable
{
    private const long SampleIntervalMs = 1000;
    private const long SampleLifetimeMs = 5000;
    private readonly Lock sync = new();
    private readonly WindowsGpuSensors sensors = new();
    private Task<GpuSample>? pending;
    private GpuSample lastSample;
    private long nextSampleAt;
    private bool disposed;

    public (TemperatureReading Gpu0, TemperatureReading Gpu1) Read(int? ecDiscreteTemperature)
    {
        lock (sync)
        {
            if (disposed)
                return (Reading("核显", null), Reading("独显", null));

            var now = Environment.TickCount64;
            if (pending is { IsCompleted: true })
            {
                lastSample = pending.GetAwaiter().GetResult();
                pending = null;
            }
            if (pending is null && now >= nextSampleAt)
            {
                pending = Task.Run(Capture);
                nextSampleAt = now + SampleIntervalMs;
            }

            var current = now - lastSample.StartedAt <= SampleLifetimeMs ? lastSample : default;
            var discreteTemperature = current.Discrete.Temperature;
            if (discreteTemperature is null && current.Discrete.AcceptsEcFallback &&
                ecDiscreteTemperature is > 0 and <= 150)
                discreteTemperature = ecDiscreteTemperature;

            return (Reading(current.Integrated.Label ?? "核显", current.Integrated.Temperature),
                Reading(current.Discrete.Label ?? "独显", discreteTemperature));
        }
    }

    public void Dispose()
    {
        lock (sync)
        {
            // The worker owns its temporary handles and closes them before it returns.
            disposed = true;
            pending = null;
        }
    }

    private GpuSample Capture()
    {
        var startedAt = Environment.TickCount64;
        try
        {
            var (integrated, discrete) = sensors.Read();
            return new(startedAt, integrated, discrete);
        }
        catch (Exception ex) when (ex is DllNotFoundException or EntryPointNotFoundException or BadImageFormatException)
        {
            return new(startedAt, default, default);
        }
    }

    private static TemperatureReading Reading(string label, int? temperature) =>
        new(label, temperature.GetValueOrDefault(), temperature.HasValue);

    private readonly record struct GpuSample(long StartedAt, GpuSensorSample Integrated, GpuSensorSample Discrete);
}
