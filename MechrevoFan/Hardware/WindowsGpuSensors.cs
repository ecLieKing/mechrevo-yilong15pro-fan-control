using System.Buffers.Binary;
using System.Runtime.InteropServices;
using System.Text;

namespace MechrevoFan.Hardware;

internal readonly record struct GpuSensorSample(string? Label, int? Temperature, bool AcceptsEcFallback = false);

internal sealed class WindowsGpuSensors
{
    private const string DisplayClass = "{4d36e968-e325-11ce-bfc1-08002be10318}";
    private const uint FilterClass = 0x200;
    private const uint FilterPresent = 0x100;
    private const uint DevNodeStarted = 0x08;
    private const uint PowerDeviceD0 = 1;
    private const uint PropertyDeviceDescription = 2;
    private const uint PropertyFriendlyName = 14;
    private const uint PropertyBusNumber = 23;
    private const uint PropertyAddress = 30;
    private const uint PropertyPowerData = 32;
    private const uint QueryAdapterAddress = 6;
    private const uint QueryAdapterType = 15;
    private const uint QueryAdapterPerfData = 62;
    private const uint HybridDiscrete = 1 << 4;
    private const uint HybridIntegrated = 1 << 5;
    private const long EnumerationRetryMs = 10000;
    private static readonly Guid DeviceProperties = new("a45c254e-df1c-4efd-8020-67d146a850e0");

    private DisplayDevice[] knownDevices = [];
    private Dictionary<AdapterAddress, AdapterBinding> bindings = [];
    private long nextEnumerationAt;

    public (GpuSensorSample Integrated, GpuSensorSample Discrete) Read()
    {
        var devices = FindDisplayDevices();
        var now = Environment.TickCount64;
        if (!devices.SequenceEqual(knownDevices) || now >= nextEnumerationAt && devices.Any(NeedsBinding))
        {
            knownDevices = devices;
            bindings = devices.Length == 0 ? [] : FindAdapterBindings(devices);
            nextEnumerationAt = now + EnumerationRetryMs;
        }

        DisplayDevice? integrated = null;
        DisplayDevice? discrete = null;
        foreach (var device in devices)
        {
            var role = device.KnownRole ?? Classify(bindings.GetValueOrDefault(device.Address).Flags);
            if (role == GpuRole.Integrated && (integrated is null || device.IsBuiltIn))
                integrated = device;
            if (role == GpuRole.Discrete && (discrete is null || device.IsBuiltIn))
                discrete = device;
        }

        return (ReadDevice(integrated, GpuRole.Integrated), ReadDevice(discrete, GpuRole.Discrete));
    }

    private bool NeedsBinding(DisplayDevice device) => !bindings.ContainsKey(device.Address) &&
        (device.KnownRole == GpuRole.Integrated || IsInD0(device.DevInst));

    private GpuSensorSample ReadDevice(DisplayDevice? device, GpuRole role)
    {
        if (device is null)
            return default;

        // Consult Plug and Play before opening the adapter. Polling a sleeping dGPU can wake it.
        if (role == GpuRole.Discrete && !IsInD0(device.DevInst))
            return new(device.Label, null);

        var temperature = bindings.TryGetValue(device.Address, out var binding)
            ? ReadTemperature(device.Address, binding.Luid) : null;
        return new(device.Label, temperature, role == GpuRole.Discrete && device.IsBuiltIn);
    }

    private int? ReadTemperature(AdapterAddress address, Luid luid)
    {
        var open = new OpenAdapter { AdapterLuid = luid };
        if (D3DKMTOpenAdapterFromLuid(ref open) != 0 || open.Handle == 0)
        {
            bindings.Remove(address);
            return null;
        }

        try
        {
            // The WDDM main temperature sensor reports tenths of a degree Celsius.
            var raw = Query<AdapterPerformance>(open.Handle, QueryAdapterPerfData)?.Temperature;
            return raw is >= 5 and <= 1500 ? (int)((raw.Value + 5) / 10) : null;
        }
        finally { CloseAdapterHandle(open.Handle); }
    }

    private static DisplayDevice[] FindDisplayDevices()
    {
        const uint filters = FilterClass | FilterPresent;
        if (CM_Get_Device_ID_List_SizeW(out var size, DisplayClass, filters) != 0 || size is < 2 or > 65536)
            return [];

        var ids = new char[size];
        if (CM_Get_Device_ID_ListW(DisplayClass, ids, size, filters) != 0)
            return [];

        var devices = new List<DisplayDevice>();
        foreach (var id in new string(ids).Split('\0', StringSplitOptions.RemoveEmptyEntries))
        {
            if (!id.StartsWith(@"PCI\VEN_", StringComparison.OrdinalIgnoreCase) ||
                CM_Locate_DevNodeW(out var devInst, id, 0) != 0 ||
                CM_Get_DevNode_Status(out var status, out var problem, devInst, 0) != 0 ||
                (status & DevNodeStarted) == 0 || problem != 0)
                continue;

            if (DeviceUInt32(devInst, PropertyBusNumber) is not { } bus || bus == uint.MaxValue ||
                DeviceUInt32(devInst, PropertyAddress) is not { } slot || slot == uint.MaxValue)
                continue;

            // PCI encodes its device in the high word and its function in the low word.
            var address = new AdapterAddress(bus, slot >> 16, slot & 0xffff);
            var name = DeviceString(devInst, PropertyFriendlyName) ?? DeviceString(devInst, PropertyDeviceDescription);
            var hardwareId = id.Split('\\')[1];
            var is780m = hardwareId.StartsWith("VEN_1002&DEV_1900", StringComparison.OrdinalIgnoreCase);
            var is4070 = hardwareId.StartsWith("VEN_10DE&DEV_2820", StringComparison.OrdinalIgnoreCase);
            var isNvidia = hardwareId.StartsWith("VEN_10DE&", StringComparison.OrdinalIgnoreCase);
            GpuRole? knownRole = is780m ? GpuRole.Integrated : isNvidia ? GpuRole.Discrete : null;
            var label = is780m ? "AMD 780M" : is4070 ? "NVIDIA 4070Laptop" : ShortName(name);
            // The machine EC's discrete sensor belongs to the built-in NVIDIA adapter.
            var isBuiltIn = (is780m || is4070) && hardwareId.Contains("&SUBSYS_13951D05", StringComparison.OrdinalIgnoreCase);
            devices.Add(new(id, devInst, address, label, knownRole, isBuiltIn));
        }

        return devices.OrderBy(device => device.InstanceId, StringComparer.OrdinalIgnoreCase).ToArray();
    }

    private static Dictionary<AdapterAddress, AdapterBinding> FindAdapterBindings(DisplayDevice[] devices)
    {
        var enumeration = new AdapterEnumeration();
        if (D3DKMTEnumAdapters2(ref enumeration) != 0 || enumeration.Count is 0 or > 256)
            return [];

        var adapters = new AdapterInfo[enumeration.Count];
        var pinned = GCHandle.Alloc(adapters, GCHandleType.Pinned);
        try
        {
            enumeration.Adapters = pinned.AddrOfPinnedObject();
            if (D3DKMTEnumAdapters2(ref enumeration) != 0)
                return [];

            var physical = devices.GroupBy(device => device.Address)
                .Where(group => group.Count() == 1).Select(group => group.Key).ToHashSet();
            var result = new Dictionary<AdapterAddress, AdapterBinding>();
            foreach (var adapter in adapters)
            {
                if (adapter.Handle == 0 || Query<AdapterAddress>(adapter.Handle, QueryAdapterAddress) is not { } address ||
                    !physical.Contains(address))
                    continue;

                var flags = Query<uint>(adapter.Handle, QueryAdapterType).GetValueOrDefault();
                result.TryAdd(address, new(adapter.AdapterLuid, flags));
            }
            return result;
        }
        finally
        {
            foreach (var adapter in adapters)
                if (adapter.Handle != 0)
                    CloseAdapterHandle(adapter.Handle);
            pinned.Free();
        }
    }

    private static string? ShortName(string? name) => name?
        .Replace("Radeon ", "", StringComparison.OrdinalIgnoreCase)
        .Replace("GeForce ", "", StringComparison.OrdinalIgnoreCase)
        .Replace("RTX ", "", StringComparison.OrdinalIgnoreCase)
        .Replace(" Graphics", "", StringComparison.OrdinalIgnoreCase)
        .Replace(" Laptop GPU", "Laptop", StringComparison.OrdinalIgnoreCase)
        .Trim();

    private static GpuRole? Classify(uint flags) => (flags & (HybridDiscrete | HybridIntegrated)) switch
    {
        HybridDiscrete => GpuRole.Discrete,
        HybridIntegrated => GpuRole.Integrated,
        _ => null
    };

    private static bool IsInD0(uint devInst)
    {
        var data = DeviceProperty(devInst, PropertyPowerData, expectedType: 0x1003, capacity: 56);
        // CM_POWER_DATA begins with its size followed by PD_MostRecentPowerState.
        return data is { Length: >= 8 } && BinaryPrimitives.ReadUInt32LittleEndian(data.AsSpan(4)) == PowerDeviceD0;
    }

    private static uint? DeviceUInt32(uint devInst, uint property) =>
        DeviceProperty(devInst, property, expectedType: 7, capacity: 4) is { Length: 4 } data
            ? BinaryPrimitives.ReadUInt32LittleEndian(data) : null;

    private static string? DeviceString(uint devInst, uint property) =>
        DeviceProperty(devInst, property, expectedType: 18, capacity: 512) is { Length: >= 2 } data
            ? Encoding.Unicode.GetString(data).TrimEnd('\0') : null;

    private static byte[]? DeviceProperty(uint devInst, uint property, uint expectedType, int capacity)
    {
        var key = new DevicePropertyKey(DeviceProperties, property);
        var bytes = new byte[capacity];
        var size = (uint)bytes.Length;
        return CM_Get_DevNode_PropertyW(devInst, in key, out var type, bytes, ref size, 0) == 0 &&
            type == expectedType && size <= bytes.Length ? bytes[..(int)size] : null;
    }

    private static T? Query<T>(uint handle, uint type) where T : struct
    {
        var size = Marshal.SizeOf<T>();
        var buffer = Marshal.AllocHGlobal(size);
        try
        {
            Marshal.StructureToPtr(default(T), buffer, false);
            var request = new AdapterQuery { Handle = handle, Type = type, Data = buffer, Size = (uint)size };
            return D3DKMTQueryAdapterInfo(in request) == 0 ? Marshal.PtrToStructure<T>(buffer) : null;
        }
        finally { Marshal.FreeHGlobal(buffer); }
    }

    private static void CloseAdapterHandle(uint handle)
    {
        var close = new CloseAdapter { Handle = handle };
        D3DKMTCloseAdapter(in close);
    }

    private enum GpuRole { Integrated, Discrete }
    private sealed record DisplayDevice(string InstanceId, uint DevInst, AdapterAddress Address, string? Label,
        GpuRole? KnownRole, bool IsBuiltIn);
    private readonly record struct AdapterBinding(Luid Luid, uint Flags);

    [StructLayout(LayoutKind.Sequential)]
    private readonly record struct AdapterAddress(uint Bus, uint Device, uint Function);

    [StructLayout(LayoutKind.Sequential)]
    private readonly record struct DevicePropertyKey(Guid Format, uint Property);

    [StructLayout(LayoutKind.Sequential)]
    private struct Luid { public uint LowPart; public int HighPart; }

    [StructLayout(LayoutKind.Sequential)]
    private struct AdapterEnumeration { public uint Count; public nint Adapters; }

    [StructLayout(LayoutKind.Sequential)]
    private struct AdapterInfo
    {
        public uint Handle;
        public Luid AdapterLuid;
        public uint NumberOfSources;
        public int PresentMoveRegionsPreferred;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct OpenAdapter { public Luid AdapterLuid; public uint Handle; }

    [StructLayout(LayoutKind.Sequential)]
    private struct CloseAdapter { public uint Handle; }

    [StructLayout(LayoutKind.Sequential)]
    private struct AdapterQuery { public uint Handle; public uint Type; public nint Data; public uint Size; }

    [StructLayout(LayoutKind.Sequential)]
    private struct AdapterPerformance
    {
        public uint PhysicalAdapterIndex;
        public ulong MemoryFrequency;
        public ulong MaximumMemoryFrequency;
        public ulong MaximumOverclockedMemoryFrequency;
        public ulong MemoryBandwidth;
        public ulong PcieBandwidth;
        public uint FanRpm;
        public uint Power;
        public uint Temperature;
        public byte PowerStateOverride;
    }

    [DllImport("cfgmgr32.dll", ExactSpelling = true, CharSet = CharSet.Unicode)]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    private static extern uint CM_Get_Device_ID_List_SizeW(out uint length, string filter, uint flags);

    [DllImport("cfgmgr32.dll", ExactSpelling = true, CharSet = CharSet.Unicode)]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    private static extern uint CM_Get_Device_ID_ListW(string filter, [Out] char[] buffer, uint length, uint flags);

    [DllImport("cfgmgr32.dll", ExactSpelling = true, CharSet = CharSet.Unicode)]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    private static extern uint CM_Locate_DevNodeW(out uint devInst, string id, uint flags);

    [DllImport("cfgmgr32.dll", ExactSpelling = true)]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    private static extern uint CM_Get_DevNode_Status(out uint status, out uint problem, uint devInst, uint flags);

    [DllImport("cfgmgr32.dll", ExactSpelling = true)]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    private static extern uint CM_Get_DevNode_PropertyW(uint devInst, in DevicePropertyKey property, out uint type,
        [Out] byte[] buffer, ref uint size, uint flags);

    [DllImport("gdi32.dll", ExactSpelling = true)]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    private static extern int D3DKMTEnumAdapters2(ref AdapterEnumeration adapters);

    [DllImport("gdi32.dll", ExactSpelling = true)]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    private static extern int D3DKMTOpenAdapterFromLuid(ref OpenAdapter request);

    [DllImport("gdi32.dll", ExactSpelling = true)]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    private static extern int D3DKMTQueryAdapterInfo(in AdapterQuery info);

    [DllImport("gdi32.dll", ExactSpelling = true)]
    [DefaultDllImportSearchPaths(DllImportSearchPath.System32)]
    private static extern int D3DKMTCloseAdapter(in CloseAdapter request);
}
