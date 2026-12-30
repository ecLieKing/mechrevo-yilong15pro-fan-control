using System.Diagnostics;
using System.IO;
using MechrevoFan.Presets;

namespace MechrevoFan.Hardware;

internal enum MachineMode { Unknown, Office, Balanced, Turbo, Custom }
internal sealed record HardwareState(MachineMode Mode, bool Boost, bool Protected, bool OwnsCurve, bool Yielded = false);

internal sealed class FanControl(Func<IFanRegisters> connect, string ownershipPath, Func<bool>? oemServiceRunning = null) : IDisposable
{
    private const int ModeRegister = 0x751;
    private const int FanSettings = 0x7c5;
    private const int CurveSwitch = 0x7c6;
    private const int TableStart = 0x0f00;
    private const int TableLength = 96;
    private const byte Boost = 0x40;
    private const byte Enabled = 0x04;
    private const byte Independent = 0x80;
    private const int CpuTemperatureRegister = 0x43e;
    private const int GpuTemperatureRegister = 0x44f;
    private const int CpuThermalLimit = 88;
    private const int GpuThermalLimit = 82;
    private IFanRegisters? ec;
    private Ownership? ownership;
    private bool ownsBoost;
    private bool loadedOwnership;
    private bool inhibitUntilModeChanges;
    private bool checkedInitialOwnership;
    private bool thermalYield;
    private readonly Stopwatch handoff = new();
    private IFanRegisters Ec => ec ??= connect();

    public HardwareState Reconcile(Curve? applied)
    {
        LoadOwnership();
        var state = ReadState();
        if (!state.Boost)
            ownsBoost = false;
        if (state.Mode == MachineMode.Unknown)
            return state;
        if (!checkedInitialOwnership)
        {
            checkedInitialOwnership = true;
            if (ownership is { Ready: false })
            {
                // An interrupted upload may have left the RAM table incomplete.
                if ((Ec.Read(CurveSwitch) & Enabled) == 0 && state.Mode == MachineMode.Custom)
                    inhibitUntilModeChanges = true;
                ClearOwnership();
            }
        }
        if (state.Mode != MachineMode.Custom)
        {
            inhibitUntilModeChanges = false;
            if (ownership is not null)
            {
                // The OEM service queues a complete table after changing the mode.
                if (!handoff.IsRunning)
                    handoff.Start();
                if (!(oemServiceRunning ?? OemServiceRunning)() || handoff.Elapsed >= TimeSpan.FromSeconds(3))
                    Release(state);
            }
            thermalYield = false;
            return state with { OwnsCurve = ownership is not null };
        }

        handoff.Reset();
        state = state with { Protected = state.Protected || ThermalLimitReached() };
        if (state.Protected || applied is null)
        {
            Release(state);
            return state;
        }
        if (inhibitUntilModeChanges)
            return state with { Yielded = true };

        var target = Encode(applied);
        var snapshot = ReadTable();
        if (ownership is not null && snapshot.AsSpan().SequenceEqual(target) &&
            (Ec.Read(CurveSwitch) & Enabled) != 0 && (Ec.Read(FanSettings) & Independent) != 0)
            return state with { OwnsCurve = true };

        if (ownership is { } previous && !snapshot.AsSpan().SequenceEqual(previous.Target))
        {
            // An external writer replaced the table. Avoid competing with it.
            ClearOwnership();
            inhibitUntilModeChanges = true;
            return state with { Yielded = true };
        }

        var record = new Ownership(target, ownership?.Baseline ?? snapshot,
            ownership?.BaselineIndependent ?? ((Ec.Read(FanSettings) & Independent) != 0),
            ownership?.BaselineEnabled ?? ((Ec.Read(CurveSwitch) & Enabled) != 0), false);
        try { WriteCustom(record, snapshot); }
        catch (Exception)
        {
            inhibitUntilModeChanges = true;
            throw;
        }
        return ReadState() with { OwnsCurve = true };
    }

    public HardwareState SetBoost(bool enabled)
    {
        var state = ReadState();
        if (state.Mode == MachineMode.Unknown)
            throw new IOException("未识别当前机器模式。");
        if (state.Boost != enabled)
        {
            UpdateBits(ModeRegister, Boost, enabled);
            ownsBoost = enabled;
        }
        return ReadState() with { OwnsCurve = ownership is not null, Yielded = inhibitUntilModeChanges };
    }

    public void Retry()
    {
        inhibitUntilModeChanges = false;
    }

    public (int? Cpu, int? DiscreteGpu) ReadTemperatures()
    {
        return (Sample(CpuTemperatureRegister), Sample(GpuTemperatureRegister));

        int? Sample(int address)
        {
            try { return Ec.Read(address) is > 0 and <= 125 and var temperature ? temperature : null; }
            catch (IOException) { return null; }
        }
    }

    public void Dispose()
    {
        if (ec is null)
            return;
        try
        {
            if (ownsBoost)
                UpdateBits(ModeRegister, Boost, false);
            if (ownership is not null)
                Release(ReadState());
        }
        finally { ec.Dispose(); }
    }

    private HardwareState ReadState()
    {
        var mode = Ec.Read(ModeRegister);
        var custom = (Ec.Read(0x727) & 0x40) != 0;
        var status = Ec.Read(FanSettings);
        var modeAgain = Ec.Read(ModeRegister);
        var sameMode = (mode & 0xb0) == (modeAgain & 0xb0) && custom == ((Ec.Read(0x727) & 0x40) != 0);
        var decoded = !sameMode ? MachineMode.Unknown : custom && (mode & 0xb0) is 0 or 0x10
            ? MachineMode.Custom : (mode & 0xb0) switch
            {
                0x00 when !custom => MachineMode.Balanced,
                0xa0 => MachineMode.Office,
                0x10 when !custom => MachineMode.Turbo,
                _ => MachineMode.Unknown
            };
        return new HardwareState(decoded, (modeAgain & Boost) != 0,
            (status & 0x08) != 0 || (Ec.Read(0x741) & 0x20) != 0, false);
    }

    private void RequireCustom()
    {
        var state = ReadState();
        if (state.Mode != MachineMode.Custom || state.Protected || ThermalLimitReached() || (Ec.Read(0x78e) & 0x40) == 0)
            throw new IOException("当前模式或固件保护状态不允许接管风扇。");
    }

    private bool ThermalLimitReached()
    {
        var cpu = Ec.Read(CpuTemperatureRegister);
        var gpu = Ec.Read(GpuTemperatureRegister);
        // A sleeping dGPU may report zero. CPU temperature must remain available.
        thermalYield = cpu == 0 || cpu >= (thermalYield ? CpuThermalLimit - 8 : CpuThermalLimit) ||
            gpu >= (thermalYield ? GpuThermalLimit - 8 : GpuThermalLimit);
        return thermalYield;
    }

    private void WriteCustom(Ownership record, byte[] snapshot)
    {
        RequireCustom();
        UpdateBits(CurveSwitch, Enabled, false);
        AtomicJsonFile.Write(ownershipPath, record);
        ownership = record;
        // Leave the unused first falling-threshold slot per channel as the firmware left it.
        var writes = 0;
        for (var i = 0; i < TableLength; i++)
        {
            if (i is 0x10 or 0x40 || record.Target[i] == snapshot[i])
                continue;
            if (writes++ % 4 == 0)
                RequireCustom();
            WriteChecked(TableStart + i, record.Target[i]);
        }
        RequireCustom();
        if (!ReadTable().AsSpan().SequenceEqual(record.Target))
            throw new IOException("直连风扇表读回不一致，固件自动散热保持开启。");
        RequireCustom();
        UpdateBits(FanSettings, Independent, true);
        ownership = record with { Ready = true };
        AtomicJsonFile.Write(ownershipPath, ownership);
        UpdateBits(CurveSwitch, Enabled, true);
    }

    private void Release(HardwareState state)
    {
        var record = ownership;
        if (record is null || state.Mode == MachineMode.Unknown)
            return;

        if (!ReadTable().AsSpan().SequenceEqual(record.Target))
        {
            ClearOwnership();
            return;
        }

        var current = ReadState();
        if (current.Mode != state.Mode)
            return;
        UpdateBits(CurveSwitch, Enabled, false);
        if (state.Mode == MachineMode.Custom && !state.Protected && !current.Protected)
        {
            for (var i = 0; i < record.Baseline.Length; i++)
            {
                if (i is not (0x10 or 0x40) && record.Target[i] != record.Baseline[i])
                {
                    if (ReadState() is not { Mode: MachineMode.Custom, Protected: false })
                        break;
                    WriteChecked(TableStart + i, record.Baseline[i]);
                }
            }
            if (ReadState() is { Mode: MachineMode.Custom, Protected: false } &&
                ReadTable().AsSpan().SequenceEqual(record.Baseline))
            {
                UpdateBits(FanSettings, Independent, record.BaselineIndependent);
                UpdateBits(CurveSwitch, Enabled, record.BaselineEnabled);
            }
        }
        ClearOwnership();
    }

    private byte[] ReadTable()
    {
        var result = new byte[TableLength];
        for (var i = 0; i < result.Length; i++)
            if (i is not (0x10 or 0x40))
                result[i] = Ec.Read(TableStart + i);
        return result;
    }

    private void UpdateBits(int address, byte mask, bool on)
    {
        var current = Ec.Read(address);
        var desired = (byte)(on ? current | mask : current & ~mask);
        if (desired == current)
            return;

        Ec.Write(address, desired);
        if ((Ec.Read(address) & mask) != (desired & mask))
            throw new IOException("固件状态读回不一致。");
    }

    private void WriteChecked(int address, byte value)
    {
        Ec.Write(address, value);
        if (Ec.Read(address) != value)
            throw new IOException("固件风扇表写入读回不一致。");
    }

    private void LoadOwnership()
    {
        if (loadedOwnership)
            return;
        var previous = AtomicJsonFile.Read<Ownership>(ownershipPath);
        if (previous is not null &&
            (previous.Target?.Length != TableLength || previous.Baseline?.Length != TableLength))
            throw new InvalidDataException("风扇接管记录损坏。");
        ownership = previous;
        loadedOwnership = true;
    }

    private void ClearOwnership()
    {
        File.Delete(ownershipPath);
        ownership = null;
    }

    private static bool OemServiceRunning()
    {
        var processes = Process.GetProcessesByName("GCUService");
        foreach (var process in processes)
            process.Dispose();
        return processes.Length != 0;
    }

    internal static byte[] Encode(Curve curve)
    {
        var buffer = new byte[TableLength];
        Fill(curve.Cpu, 0, CpuThermalLimit);
        Fill(curve.Gpu, 0x30, GpuThermalLimit);
        return buffer;

        void Fill(FanCurve fan, int offset, int thermalLimit)
        {
            var last = fan.LevelCount - 1;
            if (last + 1 >= fan.Points.Count || fan.Points[last].UpT >= thermalLimit)
                throw new InvalidDataException("当前曲线布局未预留高温保护档。");

            for (var i = 0; i < fan.Points.Count; i++)
            {
                // Firmware can still reach a full-speed stage if this process exits unexpectedly.
                buffer[offset + i] = (byte)(i == last ? thermalLimit : i < last ? fan.Points[i + 1].UpT : 255);
                if (i < 15)
                    buffer[offset + 0x11 + i] = (byte)(i == last ? thermalLimit - 2 : i < last ? fan.Points[i].DownT : 255);
                buffer[offset + 0x20 + i] = (byte)(i > last ? 200 : fan.Points[i].Duty * 2);
            }
        }
    }

    private sealed record Ownership(byte[] Target, byte[] Baseline, bool BaselineIndependent, bool BaselineEnabled, bool Ready);
}
