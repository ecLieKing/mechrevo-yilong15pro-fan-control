using System;
using System.Linq;

namespace MechrevoFan.Presets;

public static class CurveRules
{
    private const int SlotCount = 16;
    private const int MaxTemperature = 255;

    public static void Validate(Curve curve)
    {
        ArgumentNullException.ThrowIfNull(curve);
        ValidateFan(curve.Cpu, "CPU");
        ValidateFan(curve.Gpu, "GPU");
    }

    public static Curve CopyToLayout(Curve source, Curve target)
    {
        Validate(source);
        Validate(target);

        return new Curve(CopyFanToLayout(source.Cpu, target.Cpu), CopyFanToLayout(source.Gpu, target.Gpu));
    }

    public static Curve WithDuty(Curve curve, FanChannel channel, int index, int duty)
    {
        Validate(curve);
        ArgumentOutOfRangeException.ThrowIfNegative(duty);
        ArgumentOutOfRangeException.ThrowIfGreaterThan(duty, 100);
        return channel switch
        {
            FanChannel.Cpu => curve with { Cpu = SetDuty(curve.Cpu, index, duty) },
            FanChannel.Gpu => curve with { Gpu = SetDuty(curve.Gpu, index, duty) },
            _ => throw new ArgumentOutOfRangeException(nameof(channel))
        };
    }

    public static Curve WithMinimum(Curve curve, int duty)
    {
        Validate(curve);
        ArgumentOutOfRangeException.ThrowIfNegative(duty);
        ArgumentOutOfRangeException.ThrowIfGreaterThan(duty, 100);
        return new Curve(RaiseFloor(curve.Cpu, duty), RaiseFloor(curve.Gpu, duty));
    }

    public static Curve Ascending(Curve curve) => WithMinimum(curve, 0);

    public static bool SameCurve(Curve first, Curve second) =>
        SameFan(first.Cpu, second.Cpu) && SameFan(first.Gpu, second.Gpu);

    private static bool SameFan(FanCurve first, FanCurve second) =>
        first.LevelCount == second.LevelCount && first.Points.SequenceEqual(second.Points);

    private static void ValidateFan(FanCurve? fan, string label)
    {
        if (fan?.Points is null || fan.Points.Count != SlotCount || fan.LevelCount is < 1 or > SlotCount)
            throw new ArgumentException($"{label} 曲线须包含 {SlotCount} 个槽位，并指定 1–{SlotCount} 个有效温度档。");

        for (var index = 0; index < fan.Points.Count; index++)
        {
            var point = fan.Points[index];
            if (point is null || point.UpT is < 0 or > MaxTemperature ||
                point.DownT is < 0 or > MaxTemperature || point.Duty is < 0 or > 100)
                throw new ArgumentException($"{label} 曲线第 {index + 1} 个槽位的温度或占空比超出范围。");

            if (index > 0 && index < fan.LevelCount && point.UpT < fan.Points[index - 1].UpT)
                throw new ArgumentException($"{label} 曲线第 {index + 1} 个有效档的升温阈值低于上一档。");
        }
    }

    private static FanCurve SetDuty(FanCurve fan, int index, int duty)
    {
        ArgumentOutOfRangeException.ThrowIfNegative(index);
        ArgumentOutOfRangeException.ThrowIfGreaterThanOrEqual(index, fan.LevelCount);
        var minimum = index == 0 ? 0 : fan.Points[index - 1].Duty;
        var maximum = index + 1 == fan.LevelCount ? 100 : fan.Points[index + 1].Duty;
        duty = Math.Clamp(duty, minimum, maximum);
        if (fan.Points[index].Duty == duty)
            return fan;

        var points = fan.Points.ToArray();
        points[index] = points[index] with { Duty = duty };
        if (index == fan.LevelCount - 1)
            FillTail(points, fan.LevelCount);

        return fan with { Points = points };
    }

    private static FanCurve RaiseFloor(FanCurve fan, int minimum)
    {
        var points = fan.Points.ToArray();
        for (var index = 0; index < fan.LevelCount; index++)
        {
            minimum = Math.Max(minimum, points[index].Duty);
            points[index] = points[index] with { Duty = minimum };
        }

        FillTail(points, fan.LevelCount);
        return fan with { Points = points };
    }

    private static FanCurve CopyFanToLayout(FanCurve source, FanCurve target)
    {
        var points = target.Points.ToArray();
        if (HasSameLayout(source, target))
        {
            for (var index = 0; index < points.Length; index++)
                points[index] = points[index] with { Duty = source.Points[index].Duty };

            return target with { Points = points };
        }

        for (var index = 0; index < target.LevelCount; index++)
        {
            var lower = points[index].UpT;
            var upper = index + 1 < target.LevelCount ? points[index + 1].UpT : MaxTemperature + 1;
            points[index] = points[index] with { Duty = SampleMaximum(source, lower, upper) };
        }

        FillTail(points, target.LevelCount);
        return target with { Points = points };
    }

    private static bool HasSameLayout(FanCurve first, FanCurve second)
    {
        if (first.LevelCount != second.LevelCount)
            return false;

        for (var index = 0; index < SlotCount; index++)
        {
            if (first.Points[index].UpT != second.Points[index].UpT ||
                first.Points[index].DownT != second.Points[index].DownT)
                return false;
        }

        return true;
    }

    private static int SampleMaximum(FanCurve source, int lower, int upper)
    {
        var activeIndex = 0;
        while (activeIndex + 1 < source.LevelCount && source.Points[activeIndex + 1].UpT <= lower)
            activeIndex++;

        // A repeated target threshold uses the source duty at that temperature for the zero-width slot.
        var maximum = source.Points[activeIndex].Duty;
        for (var index = activeIndex + 1; index < source.LevelCount; index++)
        {
            var point = source.Points[index];
            if (point.UpT >= upper)
                break;

            // At a shared threshold, the last source slot is the one with a non-empty interval.
            if (index + 1 == source.LevelCount || source.Points[index + 1].UpT > point.UpT)
                maximum = Math.Max(maximum, point.Duty);
        }

        return maximum;
    }

    private static void FillTail(FanPoint[] points, int levelCount)
    {
        var duty = points[levelCount - 1].Duty;
        for (var index = levelCount; index < points.Length; index++)
            points[index] = points[index] with { Duty = duty };
    }
}
