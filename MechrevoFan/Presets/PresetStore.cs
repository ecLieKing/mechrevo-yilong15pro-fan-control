using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;

namespace MechrevoFan.Presets;

public sealed class PresetStore
{
    private const int SchemaVersion = 2;
    private readonly string path;
    private readonly object sync = new();

    public PresetStore(string path)
    {
        ArgumentException.ThrowIfNullOrWhiteSpace(path);
        this.path = Path.GetFullPath(path);
    }

    public PresetLibrary Load()
    {
        lock (sync)
            return ReadLibrary() ?? new PresetLibrary(Array.Empty<Preset>());
    }

    public void Save(PresetLibrary library)
    {
        ArgumentNullException.ThrowIfNull(library);
        Validate(library);

        lock (sync)
        {
            // Check the current file before replacing it so unreadable data stays available for recovery.
            ReadLibrary();
            AtomicJsonFile.Write(path, new Document
            {
                Version = SchemaVersion,
                Presets = library.Presets,
                Applied = library.Applied
            });
        }
    }

    private PresetLibrary? ReadLibrary()
    {
        var document = AtomicJsonFile.Read<Document>(path);
        if (document is null)
            return null;

        if (document.Version is not (1 or SchemaVersion))
            throw new InvalidDataException($"不支持的预设文件版本 {document.Version}：{path}");

        var library = new PresetLibrary(document.Presets, document.Version == 1 ? null : document.Applied);
        try
        {
            Validate(library);
            if (document.Version == 1 && document.Pending is { } pending)
            {
                Validate(new PresetLibrary([], pending));
                var preset = library.Presets.FirstOrDefault(item => item.Id == pending.PresetId);
                if (preset is null)
                    library = library with { Presets = [.. library.Presets,
                        new Preset(pending.PresetId, RecoveredName(library, pending.PresetName), pending.Curve)] };
            }
        }
        catch (ArgumentException exception)
        {
            throw new InvalidDataException($"预设文件内容有误：{path}。{exception.Message}", exception);
        }

        return library;
    }

    private static void Validate(PresetLibrary library)
    {
        if (library.Presets is null)
            throw new ArgumentException("预设列表缺失。");

        var ids = new HashSet<Guid>();
        var names = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach (var preset in library.Presets)
        {
            if (preset is null || preset.Id == Guid.Empty || !IsValidName(preset.Name))
                throw new ArgumentException("预设缺少有效的 ID 或名称。");

            if (!ids.Add(preset.Id))
                throw new ArgumentException($"预设 ID 重复：{preset.Id}");

            if (!names.Add(preset.Name.Trim()))
                throw new ArgumentException($"预设名称重复：{preset.Name}");

            CurveRules.Validate(preset.Curve);
        }

        if (library.Applied is { } applied)
        {
            if (applied.PresetId == Guid.Empty || !IsValidName(applied.PresetName))
                throw new ArgumentException("已应用记录缺少有效的预设 ID 或名称。");

            CurveRules.Validate(applied.Curve);
        }
    }

    private static bool IsValidName(string? name)
    {
        if (string.IsNullOrWhiteSpace(name))
            return false;

        var trimmed = name.Trim();
        return trimmed.Length <= 60 && !trimmed.Any(char.IsControl);
    }

    private static string RecoveredName(PresetLibrary library, string name)
    {
        var baseName = name[..Math.Min(42, name.Length)].TrimEnd();
        var candidate = $"{baseName}（旧版待应用）";
        for (var count = 2; library.Presets.Any(p => p.Name.Equals(candidate, StringComparison.OrdinalIgnoreCase)); count++)
            candidate = $"{baseName}（旧版待应用 {count}）";
        return candidate;
    }

    private sealed class Document
    {
        public required int Version { get; init; }
        public required IReadOnlyList<Preset> Presets { get; init; }
        public AppliedPreset? Applied { get; init; }
        [System.Text.Json.Serialization.JsonIgnore(Condition = System.Text.Json.Serialization.JsonIgnoreCondition.WhenWritingNull)]
        public AppliedPreset? Pending { get; init; }
    }
}
