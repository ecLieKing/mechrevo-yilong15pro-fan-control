using System;
using System.IO;
using System.Text.Json;
using System.Text.Json.Serialization.Metadata;

namespace MechrevoFan.Presets;

internal static class AtomicJsonFile
{
    private static readonly JsonSerializerOptions Options = new()
    {
        PropertyNamingPolicy = JsonNamingPolicy.CamelCase,
        WriteIndented = true,
        TypeInfoResolver = new DefaultJsonTypeInfoResolver { Modifiers = { RequireCurveProperties } }
    };

    private static void RequireCurveProperties(JsonTypeInfo type)
    {
        if (type.Type != typeof(FanPoint) && type.Type != typeof(FanCurve) && type.Type != typeof(Curve) &&
            type.Type != typeof(Preset) && type.Type != typeof(AppliedPreset))
            return;

        foreach (var property in type.Properties)
            property.IsRequired = true;
    }

    public static T? Read<T>(string path) where T : class
    {
        try
        {
            using var input = new FileStream(path, FileMode.Open, FileAccess.Read,
                FileShare.ReadWrite | FileShare.Delete);
            return JsonSerializer.Deserialize<T>(input, Options)
                ?? throw new JsonException("文件内容为空。");
        }
        catch (FileNotFoundException)
        {
            return null;
        }
        catch (DirectoryNotFoundException)
        {
            return null;
        }
        catch (JsonException exception)
        {
            throw new InvalidDataException($"本地文件格式有误：{path}", exception);
        }
    }

    public static void Write<T>(string path, T data)
    {
        var directory = Path.GetDirectoryName(path)!;
        Directory.CreateDirectory(directory);
        var temporaryPath = Path.Combine(directory, $".{Path.GetFileName(path)}.{Guid.NewGuid():N}.tmp");

        try
        {
            using (var output = new FileStream(temporaryPath, FileMode.CreateNew, FileAccess.Write, FileShare.None))
            {
                JsonSerializer.Serialize(output, data, Options);
                output.Flush(flushToDisk: true);
            }

            File.Move(temporaryPath, path, overwrite: true);
        }
        finally
        {
            try
            {
                File.Delete(temporaryPath);
            }
            catch (IOException)
            {
                // Preserve the original error if the temporary file cannot be removed.
            }
            catch (UnauthorizedAccessException)
            {
                // Preserve the original error if the temporary file cannot be removed.
            }
        }
    }
}
