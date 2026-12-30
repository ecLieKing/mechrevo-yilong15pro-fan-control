namespace MechrevoFan;

public enum FanChannel { Cpu, Gpu }
public enum BuiltInMode { Office, Balanced, Turbo }

public sealed record FanPoint(int UpT, int DownT, int Duty);
public sealed record FanCurve(IReadOnlyList<FanPoint> Points, int LevelCount);
public sealed record Curve(FanCurve Cpu, FanCurve Gpu);
public sealed record Preset(Guid Id, string Name, Curve Curve);
public sealed record AppliedPreset(Guid PresetId, string PresetName, Curve Curve);
public sealed record PresetLibrary(IReadOnlyList<Preset> Presets, AppliedPreset? Applied = null);
public sealed record PresetItem(Guid Id, string Name);
public sealed record CurveSource(string Name, BuiltInMode? Mode = null, Guid? PresetId = null);
public sealed record TemperatureReading(string Label, int Temperature, bool IsAvailable);

public sealed record AppViewState(IReadOnlyList<PresetItem> Presets, Guid? SelectedId,
    IReadOnlyList<CurveSource> Sources, Curve? Draft, bool Dirty, string Status, string Connection,
    bool Busy, bool? Boost, bool CanBoost, string? AppliedName, string? Error, bool CanUndoMinimum)
{
    public Guid? AppliedId { get; init; }
    public int? CpuTemperature { get; init; }
    public TemperatureReading Gpu0 { get; init; } = new("核显", 0, false);
    public TemperatureReading Gpu1 { get; init; } = new("独显", 0, false);
}

public interface IAppController
{
    AppViewState State { get; }
    event Action? Changed;
    void Select(Guid id);
    void Create(string name);
    void Rename(Guid id, string name);
    void Delete(Guid id);
    bool AutoStartEnabled { get; }
    void SetAutoStart(bool enabled);
    void CopyFrom(CurveSource source);
    void SetDuty(FanChannel channel, int index, int duty);
    void SetMinimumDuty(int duty);
    void UndoMinimumDuty();
    void Save();
    Task ApplyAsync();
    Task SetBoostAsync(bool enabled);
}
