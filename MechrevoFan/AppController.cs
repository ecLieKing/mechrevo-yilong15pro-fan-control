using MechrevoFan.Hardware;
using MechrevoFan.Presets;

namespace MechrevoFan;

internal sealed class AppController(FanControl fanControl, PresetStore store, AutoStart autoStart) : IAppController, IAsyncDisposable
{
    private static readonly (BuiltInMode Mode, string Name)[] BuiltInNames =
        [(BuiltInMode.Office, "办公"), (BuiltInMode.Balanced, "均衡"), (BuiltInMode.Turbo, "狂暴")];
    private readonly CancellationTokenSource lifetime = new();
    private readonly SemaphoreSlim hardware = new(1);
    private readonly GpuTemperatureMonitor gpuMonitor = new();
    private readonly Dictionary<Guid, Curve> drafts = [];
    private PresetLibrary library = new([]);
    private Guid? selectedId;
    private HardwareState? hardwareState;
    private (int? Cpu, int? DiscreteGpu) ecTemperatures;
    private (TemperatureReading Gpu0, TemperatureReading Gpu1) gpuTemperatures =
        (new("核显", 0, false), new("独显", 0, false));
    private string? hardwareError;
    private string status = "请选择或新建预设。";
    private string? error;
    private string? storageError;
    private bool busy;
    private (Guid PresetId, Curve Previous)? minimumUndo;
    private Task? monitoring;

    public event Action? Changed;

    public bool HasUnsavedEdits => drafts.Count != 0;
    public bool AutoStartEnabled => autoStart.IsEnabled;

    public void SetAutoStart(bool enabled) => autoStart.SetEnabled(enabled);

    public AppViewState State
    {
        get
        {
            var selected = Selected;
            var sources = BuiltInNames.Select(item => new CurveSource(item.Name, item.Mode))
                .Concat(library.Presets.Where(preset => preset.Id != selectedId)
                    .Select(preset => new CurveSource(preset.Name, PresetId: preset.Id))).ToArray();
            return new AppViewState(library.Presets.Select(preset => new PresetItem(preset.Id, preset.Name)).ToArray(),
                selectedId, sources, selected is null ? null : GetDraft(selected),
                selected is not null && drafts.ContainsKey(selected.Id), status, ConnectionText(),
                busy, hardwareState?.Boost, !busy && hardwareState is { Mode: not MachineMode.Unknown },
                library.Applied?.PresetName, error ?? storageError, selected is not null && minimumUndo?.PresetId == selected.Id)
            {
                AppliedId = library.Applied?.PresetId,
                CpuTemperature = ecTemperatures.Cpu,
                Gpu0 = gpuTemperatures.Gpu0,
                Gpu1 = gpuTemperatures.Gpu1
            };
        }
    }

    private Preset? Selected => library.Presets.FirstOrDefault(preset => preset.Id == selectedId);

    public void Start()
    {
        if (monitoring is not null)
            return;

        try
        {
            var saved = store.Load();
            library = saved with
            {
                Presets = saved.Presets.Select(preset => preset with { Curve = CurveRules.Ascending(preset.Curve) }).ToArray()
            };
            selectedId = library.Presets.FirstOrDefault(p => p.Id == library.Applied?.PresetId)?.Id ??
                library.Presets.FirstOrDefault()?.Id;
            if (library.Applied is not null)
                status = "已载入上次选用的预设。";
        }
        catch (Exception ex)
        {
            storageError = $"无法读取预设库。{ex.Message}";
        }

        Notify();
        monitoring = MonitorAsync();
    }

    public void Select(Guid id) => Edit(() =>
    {
        if (library.Presets.Any(preset => preset.Id == id))
            selectedId = id;
    });

    public void Create(string name) => Edit(() =>
    {
        var preset = new Preset(Guid.NewGuid(), CheckedName(name), FactoryCurves.Layout);
        SaveLibrary(library with { Presets = [.. library.Presets, preset] });
        selectedId = preset.Id;
        status = "已新建预设，初始值来自原厂均衡曲线。";
    });

    public void Rename(Guid id, string name) => Edit(() =>
    {
        var preset = RequirePreset(id);
        var renamed = preset with { Name = CheckedName(name, id) };
        var applied = library.Applied;
        if (applied?.PresetId == renamed.Id)
            applied = applied with { PresetName = renamed.Name };

        SaveLibrary(new PresetLibrary(ReplacePreset(renamed), applied));
        status = "预设已重命名。";
    });

    public void Delete(Guid id) => Edit(() =>
    {
        var preset = RequirePreset(id);
        var index = library.Presets.TakeWhile(item => item.Id != id).Count();
        var remaining = library.Presets.Where(item => item.Id != id).ToArray();
        var wasApplied = library.Applied?.PresetId == id;
        SaveLibrary(new PresetLibrary(remaining, wasApplied ? null : library.Applied));
        drafts.Remove(id);
        if (minimumUndo?.PresetId == id)
            minimumUndo = null;
        if (selectedId == id)
            selectedId = remaining.Length == 0 ? null : remaining[Math.Min(index, remaining.Length - 1)].Id;
        status = wasApplied ? $"已删除「{preset.Name}」，将交还风扇控制。" : $"已删除「{preset.Name}」。";
    });

    public void CopyFrom(CurveSource source) => Edit(() =>
    {
        var selected = RequireSelected();
        Curve? from = source.Mode is { } mode ? FactoryCurves.Templates.GetValueOrDefault(mode) :
            library.Presets.FirstOrDefault(preset => preset.Id == source.PresetId)?.Curve;
        if (from is null)
            throw new InvalidOperationException("找不到所选曲线。");

        minimumUndo = null;
        SetDraft(selected, CurveRules.Ascending(CurveRules.CopyToLayout(from, GetDraft(selected))));
        status = $"已复制「{source.Name}」的曲线值。";
    });

    public void SetDuty(FanChannel channel, int index, int duty) => Edit(() =>
    {
        var selected = RequireSelected();
        var current = GetDraft(selected);
        var updated = CurveRules.WithDuty(CurveRules.Ascending(current), channel, index, duty);
        if (!CurveRules.SameCurve(current, updated))
        {
            minimumUndo = null;
            SetDraft(selected, updated);
        }
    });

    public void SetMinimumDuty(int duty) => Edit(() =>
    {
        var selected = RequireSelected();
        var previous = GetDraft(selected);
        var raised = CurveRules.WithMinimum(previous, duty);
        if (CurveRules.SameCurve(previous, raised))
            return;

        minimumUndo = (selected.Id, previous);
        SetDraft(selected, raised);
        status = $"最低转速已设为 {duty}%。";
    });

    public void UndoMinimumDuty() => Edit(() =>
    {
        var selected = RequireSelected();
        if (minimumUndo is { } undo && undo.PresetId == selected.Id)
        {
            SetDraft(selected, undo.Previous);
            minimumUndo = null;
            status = "已撤回最低转速设置。";
        }
    });

    public void Save() => Edit(() =>
    {
        var selected = RequireSelected();
        SaveLibrary(library with { Presets = ReplacePreset(selected with { Curve = GetDraft(selected) }) });
        drafts.Remove(selected.Id);
        minimumUndo = null;
        status = "预设已保存。";
    });

    public async Task ApplyAsync()
    {
        var saved = false;
        Edit(() =>
        {
            var selected = RequireSelected();
            var preset = selected with { Curve = CurveRules.Ascending(GetDraft(selected)) };
            SaveLibrary(new PresetLibrary(ReplacePreset(preset), new AppliedPreset(preset.Id, preset.Name, preset.Curve)));
            drafts.Remove(preset.Id);
            minimumUndo = null;
            status = $"已选用「{preset.Name}」作为自定义模式曲线。";
            saved = true;
        });
        if (saved)
            await ReconcileAsync(lifetime.Token, retry: true);
    }

    public async Task SetBoostAsync(bool enabled)
    {
        var ct = lifetime.Token;
        if (busy || ct.IsCancellationRequested)
            return;
        busy = true;
        error = null;
        Notify();
        var acquired = false;
        try
        {
            await hardware.WaitAsync(ct);
            acquired = true;
            hardwareState = await Task.Run(() => fanControl.SetBoost(enabled), ct);
            if (hardwareState.Boost != enabled)
                throw new InvalidOperationException("固件未确认强冷状态已切换。");
            status = enabled ? "强冷已开启。" : "强冷已关闭。";
        }
        catch (OperationCanceledException) when (ct.IsCancellationRequested) { }
        catch (Exception ex) { error = $"强冷切换未确认。{ex.Message}"; }
        finally
        {
            busy = false;
            if (acquired)
                hardware.Release();
            Notify();
        }
    }

    public async ValueTask DisposeAsync()
    {
        await lifetime.CancelAsync();
        if (monitoring is not null)
            await monitoring;
        await hardware.WaitAsync();
        try { await Task.Run(fanControl.Dispose); }
        finally
        {
            gpuMonitor.Dispose();
            lifetime.Dispose();
            hardware.Dispose();
        }
    }

    private async Task MonitorAsync()
    {
        var ct = lifetime.Token;
        try
        {
            while (!ct.IsCancellationRequested)
            {
                await ReconcileAsync(ct);
                ct.ThrowIfCancellationRequested();
                var sampled = gpuMonitor.Read(ecTemperatures.DiscreteGpu);
                if (sampled != gpuTemperatures)
                {
                    gpuTemperatures = sampled;
                    Notify();
                }
                await Task.Delay(hardwareState is null ? 2000 : 650, ct);
            }
        }
        catch (OperationCanceledException) when (ct.IsCancellationRequested) { }
    }

    private async Task ReconcileAsync(CancellationToken ct, bool retry = false)
    {
        if (busy || ct.IsCancellationRequested)
            return;
        var previousState = hardwareState;
        var previousError = hardwareError;
        var previousTemperatures = ecTemperatures;
        var acquired = false;
        try
        {
            acquired = await hardware.WaitAsync(retry ? Timeout.Infinite : 0, ct);
            if (!acquired)
                return;

            var curve = library.Applied?.Curve;
            (hardwareState, ecTemperatures) = await Task.Run(() =>
            {
                if (retry)
                    fanControl.Retry();
                var current = fanControl.Reconcile(curve is null ? null :
                    CurveRules.Ascending(CurveRules.CopyToLayout(curve, FactoryCurves.Layout)));
                return (current, fanControl.ReadTemperatures());
            }, ct);
            hardwareError = null;
        }
        catch (OperationCanceledException) when (ct.IsCancellationRequested) { }
        catch (Exception ex)
        {
            hardwareState = null;
            ecTemperatures = default;
            hardwareError = ex.Message;
        }
        finally
        {
            if (acquired)
                hardware.Release();
            if (previousState != hardwareState || previousError != hardwareError || previousTemperatures != ecTemperatures)
                Notify();
        }
    }

    private string ConnectionText()
    {
        if (hardwareState is not { } current)
            return hardwareError ?? "正在读取机器模式";
        var mode = current.Mode switch
        {
            MachineMode.Office => "办公",
            MachineMode.Balanced => "均衡",
            MachineMode.Turbo => "狂暴",
            MachineMode.Custom => "自定义",
            _ => "档位未知"
        };
        if (current.Protected)
            return $"{mode} · 风扇保护中";
        if (current.Yielded)
            return $"{mode} · 已让位给原厂控制";
        if (current.OwnsCurve)
            return current.Mode == MachineMode.Custom ? $"{mode} · 预设控制" : $"{mode} · 正在交还";
        return current.Mode == MachineMode.Unknown ? mode : $"{mode} · 原厂散热";
    }

    private void Edit(Action action)
    {
        error = null;
        try { action(); }
        catch (Exception ex) { error = ex.Message; }
        Notify();
    }

    private string CheckedName(string name, Guid? except = null)
    {
        var value = name.Trim();
        if (value.Length is 0 or > 60 || value.Any(char.IsControl))
            throw new ArgumentException("预设名称应包含 1–60 个字符。");
        if (library.Presets.Any(preset => preset.Id != except &&
                string.Equals(preset.Name, value, StringComparison.OrdinalIgnoreCase)))
            throw new ArgumentException("已存在同名预设。");
        return value;
    }

    private void SaveLibrary(PresetLibrary updated)
    {
        store.Save(updated);
        library = updated;
    }

    private IReadOnlyList<Preset> ReplacePreset(Preset updated) =>
        library.Presets.Select(preset => preset.Id == updated.Id ? updated : preset).ToArray();

    private Preset RequireSelected() => Selected ?? throw new InvalidOperationException("请先选择预设。");
    private Preset RequirePreset(Guid id) => library.Presets.FirstOrDefault(item => item.Id == id)
        ?? throw new InvalidOperationException("找不到所选预设。");
    private Curve GetDraft(Preset preset) => drafts.GetValueOrDefault(preset.Id, preset.Curve);

    private void SetDraft(Preset preset, Curve curve)
    {
        if (CurveRules.SameCurve(preset.Curve, curve))
            drafts.Remove(preset.Id);
        else
            drafts[preset.Id] = curve;
    }

    private void Notify() => Changed?.Invoke();
}
