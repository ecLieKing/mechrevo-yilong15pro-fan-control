using System.ComponentModel;
using System.IO;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using Microsoft.Win32;
using Microsoft.Win32.SafeHandles;

namespace MechrevoFan.Hardware;

internal interface IFanRegisters : IDisposable
{
    byte Read(int address);
    void Write(int address, byte value);
}

internal sealed class AcpiDriver : IFanRegisters
{
    private const uint ReadRequest = 2621482120u;
    private const uint WriteRequest = 2621482124u;
    private const string DriverHash = "E9840521975E9073881A488F9E978A18C93AED44C57FE2382B1D513FD27126E2";
    private static readonly TimeSpan WriteSpacing = TimeSpan.FromMilliseconds(10);
    private readonly SafeFileHandle handle;

    public AcpiDriver()
    {
        using var bios = Registry.LocalMachine.OpenSubKey(@"HARDWARE\DESCRIPTION\System\BIOS");
        if (bios?.GetValue("SystemManufacturer") is not "MECHREVO" ||
            bios.GetValue("SystemProductName") is not "Yilong15Pro Series GM5HG7A" ||
            bios.GetValue("BIOSVersion") is not "N.1.08MRO16" || bios.GetValue("ECFirmwareMajorRelease") is not 1 ||
            bios.GetValue("ECFirmwareMinorRelease") is not 15)
            throw new InvalidOperationException("当前机型或固件版本未适配风扇直连。");

        var path = Path.Combine(Environment.SystemDirectory, "drivers", "UWACPIDriver.sys");
        if (!File.Exists(path))
            throw new IOException("未安装此机型的原厂 UWACPI 驱动。");
        using var file = File.OpenRead(path);
        if (Convert.ToHexString(SHA256.HashData(file)) != DriverHash)
            throw new IOException("原厂 UWACPI 驱动版本未适配。");

        handle = CreateFile(@"\\.\ACPIDriver", 0xc0000000, 3, 0, 3, 0, 0);
        if (handle.IsInvalid)
        {
            var error = new Win32Exception(Marshal.GetLastWin32Error());
            handle.Dispose();
            throw new IOException($"无法打开原厂 UWACPI 驱动。{error.Message}", error);
        }
    }

    public byte Read(int address)
    {
        if (!DeviceIoControl(handle, ReadRequest, [address], 4, out var value, 4, out var bytes, 0) || bytes != 4)
            throw Failure("读取");
        return (byte)value;
    }

    public void Write(int address, byte value)
    {
        if (!(address == 0x751 || address == 0x7c5 || address == 0x7c6 || address is >= 0x0f00 and <= 0x0f5f))
            throw new ArgumentOutOfRangeException(nameof(address));
        if (!DeviceIoControl(handle, WriteRequest, [address, value], 8, out _, 4, out _, 0))
            throw Failure("写入");
        Thread.Sleep(WriteSpacing);
    }

    public void Dispose() => handle.Dispose();

    private static IOException Failure(string operation)
    {
        var error = new Win32Exception(Marshal.GetLastWin32Error());
        return new IOException($"风扇驱动{operation}失败。{error.Message}", error);
    }

    [DllImport("kernel32.dll", EntryPoint = "CreateFileW", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern SafeFileHandle CreateFile(string name, uint access, uint share, nint security,
        uint disposition, uint flags, nint template);

    [DllImport("kernel32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool DeviceIoControl(SafeFileHandle device, uint request, int[] input, int inputSize,
        out int output, int outputSize, out int returned, nint overlapped);
}
