using System.IO;
using System.Security.Principal;
using System.Xml.Linq;

namespace MechrevoFan;

internal sealed class AutoStart
{
    internal const string LaunchArgument = "--autostart";

    private const string TaskSource = "MechrevoFan";
    private const int CreateTask = 2;
    private const int UpdateTask = 4;
    private const int InteractiveToken = 3;
    private static readonly XNamespace SchedulerXml = "http://schemas.microsoft.com/windows/2004/02/mit/task";

    public bool IsEnabled
    {
        get
        {
            if (CurrentExecutable() is not { } executable)
                return false;

            using var user = WindowsIdentity.GetCurrent();
            var task = FindTask(OpenRootFolder(), TaskName(GetUserId(user)));
            return task is not null && (bool)((dynamic)task).Enabled &&
                MatchesLaunch(ReadDefinition(task), user, executable);
        }
    }

    public void SetEnabled(bool enabled)
    {
        using var user = WindowsIdentity.GetCurrent();
        var userId = GetUserId(user);
        var name = TaskName(userId);
        var folder = OpenRootFolder();
        var existing = FindTask(folder, name);
        if (existing is not null && !IsOwned(ReadDefinition(existing), user))
            throw new InvalidOperationException($"计划任务「{name}」已被占用。");

        if (!enabled)
        {
            if (existing is not null)
            {
                try { ((dynamic)folder).DeleteTask(name, 0); }
                catch (FileNotFoundException) { }
            }
            return;
        }

        var executable = CurrentExecutable() ??
            throw new InvalidOperationException("请直接运行风扇控制器的 EXE 文件，再开启登录时启动。");
        // Task Scheduler expands %VARIABLE% references in executable and working directory paths.
        if (executable.IndexOf('%') != executable.LastIndexOf('%'))
            throw new InvalidOperationException("请将 EXE 移到不含成对百分号（%）的路径，再开启登录时启动。");
        var definition = CreateDefinition(userId, executable);
        ((dynamic)folder).RegisterTask(name, definition.ToString(SaveOptions.DisableFormatting),
            existing is null ? CreateTask : UpdateTask, userId, null, InteractiveToken, null);
    }

    private static string? CurrentExecutable()
    {
        var path = Environment.ProcessPath;
        return path is not null && Path.IsPathFullyQualified(path) && File.Exists(path) &&
            Path.GetExtension(path).Equals(".exe", StringComparison.OrdinalIgnoreCase) &&
            !Path.GetFileName(path).Equals("dotnet.exe", StringComparison.OrdinalIgnoreCase) ? path : null;
    }

    private static string GetUserId(WindowsIdentity user) =>
        user.User?.Value ?? throw new InvalidOperationException("无法识别当前 Windows 用户。");

    private static string TaskName(string userId) => $"MechrevoFan-{userId}";

    private static object OpenRootFolder()
    {
        var type = Type.GetTypeFromProgID("Schedule.Service");
        if (type is null || Activator.CreateInstance(type) is not { } instance)
            throw new InvalidOperationException("无法连接 Windows 任务计划程序。");

        dynamic service = instance;
        service.Connect();
        return service.GetFolder(@"\");
    }

    private static object? FindTask(object folder, string name)
    {
        try { return ((dynamic)folder).GetTask(name); }
        catch (FileNotFoundException) { return null; }
    }

    private static XElement ReadDefinition(object task) => XElement.Parse((string)((dynamic)task).Xml);

    private static bool IsOwned(XElement task, WindowsIdentity user) =>
        (string?)task.Element(SchedulerXml + "RegistrationInfo")?.Element(SchedulerXml + "Source") == TaskSource &&
        IsCurrentUser(task.Element(SchedulerXml + "Principals")?.Element(SchedulerXml + "Principal"), user);

    private static bool IsCurrentUser(XElement? element, WindowsIdentity user)
    {
        // Task Scheduler can serialize the logon trigger as a DOMAIN\user account name.
        var value = (string?)element?.Element(SchedulerXml + "UserId");
        return value is not null && (value.Equals(user.User?.Value, StringComparison.OrdinalIgnoreCase) ||
            value.Equals(user.Name, StringComparison.OrdinalIgnoreCase));
    }

    private static bool MatchesLaunch(XElement task, WindowsIdentity user, string executable)
    {
        var principal = task.Element(SchedulerXml + "Principals")?.Element(SchedulerXml + "Principal");
        var triggers = task.Element(SchedulerXml + "Triggers")?.Elements().ToArray();
        var actions = task.Element(SchedulerXml + "Actions")?.Elements().ToArray();
        return IsOwned(task, user) &&
            (string?)principal?.Element(SchedulerXml + "LogonType") == "InteractiveToken" &&
            (string?)principal.Element(SchedulerXml + "RunLevel") is null or "LeastPrivilege" &&
            triggers is [var logon] && logon.Name == SchedulerXml + "LogonTrigger" &&
            IsCurrentUser(logon, user) &&
            ((bool?)logon.Element(SchedulerXml + "Enabled") ?? true) &&
            actions is [var action] && action.Name == SchedulerXml + "Exec" &&
            string.Equals((string?)action.Element(SchedulerXml + "Command"), executable, StringComparison.OrdinalIgnoreCase) &&
            (string?)action.Element(SchedulerXml + "Arguments") == LaunchArgument &&
            string.Equals((string?)action.Element(SchedulerXml + "WorkingDirectory"), Path.GetDirectoryName(executable),
                StringComparison.OrdinalIgnoreCase);
    }

    private static XElement CreateDefinition(string userId, string executable)
    {
        var ns = SchedulerXml;
        return new XElement(ns + "Task", new XAttribute("version", "1.2"),
            new XElement(ns + "RegistrationInfo",
                new XElement(ns + "Source", TaskSource),
                new XElement(ns + "Description", "Start MechrevoFan when the current Windows user signs in.")),
            new XElement(ns + "Triggers",
                new XElement(ns + "LogonTrigger", new XElement(ns + "UserId", userId))),
            new XElement(ns + "Principals",
                new XElement(ns + "Principal", new XAttribute("id", "CurrentUser"),
                    new XElement(ns + "UserId", userId),
                    new XElement(ns + "LogonType", "InteractiveToken"),
                    new XElement(ns + "RunLevel", "LeastPrivilege"))),
            new XElement(ns + "Settings",
                new XElement(ns + "MultipleInstancesPolicy", "IgnoreNew"),
                new XElement(ns + "DisallowStartIfOnBatteries", false),
                new XElement(ns + "StopIfGoingOnBatteries", false),
                new XElement(ns + "ExecutionTimeLimit", "PT0S")),
            new XElement(ns + "Actions", new XAttribute("Context", "CurrentUser"),
                new XElement(ns + "Exec",
                    new XElement(ns + "Command", executable),
                    new XElement(ns + "Arguments", LaunchArgument),
                    new XElement(ns + "WorkingDirectory", Path.GetDirectoryName(executable)))));
    }
}
