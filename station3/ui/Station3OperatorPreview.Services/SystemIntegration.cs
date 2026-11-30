using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text.Json;
using Microsoft.Win32;

namespace Station3OperatorPreview.Services;

public static class SystemIntegration
{
	private const string RunKeyPath = "Software\\Microsoft\\Windows\\CurrentVersion\\Run";

	private const string RunValueName = "ZhihuiStation3Vision";

	private const string SettingsFileName = "app_settings.json";

	private static readonly JsonSerializerOptions JsonOptions = new JsonSerializerOptions
	{
		PropertyNamingPolicy = JsonNamingPolicy.CamelCase,
		PropertyNameCaseInsensitive = true,
		WriteIndented = true
	};

	public static bool IsAutoStartEnabled()
	{
		string processPath = Environment.ProcessPath;
		if (string.IsNullOrWhiteSpace(processPath))
		{
			return false;
		}
		string autoStartShortcutPath = GetAutoStartShortcutPath();
		if (File.Exists(autoStartShortcutPath))
		{
			return string.Equals(GetShortcutTarget(autoStartShortcutPath), processPath, StringComparison.OrdinalIgnoreCase);
		}
		using RegistryKey registryKey = Registry.CurrentUser.OpenSubKey("Software\\Microsoft\\Windows\\CurrentVersion\\Run", writable: false);
		return registryKey?.GetValue("ZhihuiStation3Vision") is string text && string.Equals(text.Trim().Trim('"'), processPath, StringComparison.OrdinalIgnoreCase);
	}

	public static void SetAutoStart(bool enabled)
	{
		string autoStartShortcutPath = GetAutoStartShortcutPath();
		using RegistryKey registryKey = Registry.CurrentUser.CreateSubKey("Software\\Microsoft\\Windows\\CurrentVersion\\Run", writable: true) ?? throw new InvalidOperationException("无法打开当前用户登录启动注册表项。");
		registryKey.DeleteValue("ZhihuiStation3Vision", throwOnMissingValue: false);
		registryKey.Flush();
		if (enabled)
		{
			string text = Environment.ProcessPath ?? throw new InvalidOperationException("无法确定当前软件入口。");
			dynamic val = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell") ?? throw new InvalidOperationException("系统不支持创建Windows快捷方式。"));
			SystemIntegration.SaveShortcut(val, autoStartShortcutPath, text);
			if (!string.Equals(GetShortcutTarget(autoStartShortcutPath), text, StringComparison.OrdinalIgnoreCase))
			{
				throw new InvalidOperationException("开启登录自启动失败：快捷方式目标不正确。");
			}
		}
		else
		{
			if (File.Exists(autoStartShortcutPath))
			{
				File.Delete(autoStartShortcutPath);
			}
			if (File.Exists(autoStartShortcutPath))
			{
				throw new InvalidOperationException("关闭登录自启动失败：启动快捷方式仍然存在。");
			}
		}
	}

	public static DesktopPreferences LoadPreferences(string dataRoot)
	{
		string path = Path.Combine(dataRoot, "app_settings.json");
		if (!File.Exists(path))
		{
			return new DesktopPreferences(MemoryCleanupEnabled: true, 30);
		}
		try
		{
			DesktopPreferences desktopPreferences = JsonSerializer.Deserialize<DesktopPreferences>(File.ReadAllText(path), JsonOptions);
			DesktopPreferences result;
			if ((object)desktopPreferences != null)
			{
				int memoryCleanupIntervalMinutes = desktopPreferences.MemoryCleanupIntervalMinutes;
				if (memoryCleanupIntervalMinutes >= 5 && memoryCleanupIntervalMinutes <= 1440)
				{
					result = desktopPreferences;
					goto IL_0050;
				}
			}
			result = new DesktopPreferences(MemoryCleanupEnabled: true, 30);
			goto IL_0050;
			IL_0050:
			return result;
		}
		catch (JsonException)
		{
			return new DesktopPreferences(MemoryCleanupEnabled: true, 30);
		}
	}

	public static void SavePreferences(string dataRoot, DesktopPreferences preferences)
	{
		int memoryCleanupIntervalMinutes = preferences.MemoryCleanupIntervalMinutes;
		if ((memoryCleanupIntervalMinutes < 5 || memoryCleanupIntervalMinutes > 1440) ? true : false)
		{
			throw new InvalidDataException("内存整理周期必须在5到1440分钟之间。");
		}
		Directory.CreateDirectory(dataRoot);
		File.WriteAllText(Path.Combine(dataRoot, "app_settings.json"), JsonSerializer.Serialize(preferences, JsonOptions));
	}

	public static MemoryCleanupResult CleanupCurrentProcessMemory()
	{
		int num = GC.CollectionCount(2);
		GC.Collect();
		GC.WaitForPendingFinalizers();
		GC.Collect();
		bool workingSetTrimmed = SetProcessWorkingSetSize(Process.GetCurrentProcess().Handle, -1, -1);
		return new MemoryCleanupResult(GC.CollectionCount(2) - num, workingSetTrimmed);
	}

	private static string GetAutoStartShortcutPath()
	{
		return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Startup), "Station3 Vision.lnk");
	}

	private static void SaveShortcut(dynamic shell, string path, string exe)
	{
		dynamic val = shell.CreateShortcut(path);
		val.TargetPath = exe;
		val.WorkingDirectory = Path.GetDirectoryName(exe);
		val.Description = "Zhihui Station3 Vision";
		val.Save();
	}

	private static string GetShortcutTarget(string path)
	{
		dynamic val = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell") ?? throw new InvalidOperationException("系统不支持读取Windows快捷方式。"));
		dynamic val2 = val.CreateShortcut(path);
		return (string)val2.TargetPath;
	}

	[DllImport("kernel32.dll", SetLastError = true)]
	[return: MarshalAs(UnmanagedType.Bool)]
	private static extern bool SetProcessWorkingSetSize(nint process, nint minimumWorkingSetSize, nint maximumWorkingSetSize);
}
