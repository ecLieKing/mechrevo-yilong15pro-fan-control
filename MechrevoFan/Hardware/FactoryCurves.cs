namespace MechrevoFan.Hardware;

internal static class FactoryCurves
{
    // Factory RAM fan tables observed on GM5HG7A with firmware N.1.08MRO16 / EC 1.15.
    public static IReadOnlyDictionary<BuiltInMode, Curve> Templates { get; } = new Dictionary<BuiltInMode, Curve>
    {
        [BuiltInMode.Office] = new(
            Fan([0, 47, 51, 55, 59, 63, 67, 71, 76], [48, 52, 56, 60, 64, 68, 72, 77, 255], [0, 30, 35, 40, 45, 50, 52, 52, 55]),
            Fan([0, 47, 51, 54, 57, 60, 63, 66, 72], [48, 52, 55, 58, 61, 64, 67, 73, 255], [0, 30, 35, 40, 45, 50, 52, 52, 55])),
        [BuiltInMode.Balanced] = new(
            Fan([0, 48, 57, 60, 64, 68, 72, 75, 78, 81], [48, 58, 61, 65, 69, 73, 76, 79, 82, 255], [0, 30, 30, 35, 45, 55, 65, 75, 85, 95]),
            Fan([0, 53, 53, 56, 59, 62, 65, 68, 71, 74], [48, 48, 57, 60, 63, 66, 69, 72, 75, 255], [0, 0, 30, 35, 45, 55, 65, 75, 85, 95])),
        [BuiltInMode.Turbo] = new(
            Fan([0, 48, 57, 60, 64, 68, 72, 75, 78, 81, 84], [48, 58, 61, 65, 69, 73, 76, 79, 82, 85, 255], [0, 30, 30, 35, 40, 50, 60, 70, 80, 90, 100]),
            Fan([0, 53, 53, 56, 59, 62, 65, 68, 71, 74, 77], [48, 48, 57, 60, 63, 66, 69, 72, 75, 78, 255], [0, 0, 30, 35, 40, 50, 60, 70, 80, 90, 100]))
    };

    public static Curve Layout => Templates[BuiltInMode.Balanced];

    private static FanCurve Fan(int[] up, int[] down, int[] duty) => new(
        Enumerable.Range(0, 16).Select(i => i < duty.Length ? new FanPoint(up[i], down[i], duty[i]) :
            new FanPoint(255, 255, duty[^1])).ToArray(), duty.Length);
}
