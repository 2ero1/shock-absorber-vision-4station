using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.IO.Compression;
using System.Linq;
using System.Reflection;
using System.Runtime.CompilerServices;
using System.Text.Json;
using System.Text.Json.Nodes;
using Microsoft.Win32;

[CompilerGenerated]
internal class Program
{
	private static int Main(string[] args)
	{
		if (args.Any((string value) => value.Equals("--uninstall", StringComparison.OrdinalIgnoreCase)))
		{
			return RunUninstall(GetArgument(args, "--target"));
		}
		if (!Console.IsInputRedirected)
		{
			string text = GetInstalledLocation();
			if (text != null)
			{
				Console.Write("检测到已安装在 " + text + "。输入 U 卸载，直接回车继续安装：");
				bool flag;
				switch (Console.ReadLine()?.Trim())
				{
				case "U":
				case "u":
				case "卸载":
				case "uninstall":
					flag = true;
					break;
				default:
					flag = false;
					break;
				}
				if (flag)
				{
					return RunUninstall(text);
				}
			}
		}
		string text2 = GetArgument(args, "--target");
		string text3 = ((text2 != null) ? Path.GetFullPath(text2) : (Directory.Exists("D:\\") ? "D:\\ZhihuiVision\\Station3" : "C:\\ZhihuiVision\\Station3"));
		bool isolated = args.Any((string value) => value.Equals("--isolated-test", StringComparison.OrdinalIgnoreCase));
		bool flag2 = isolated || args.Any((string value) => value.Equals("--no-shortcuts", StringComparison.OrdinalIgnoreCase));
		bool flag3 = isolated || args.Any((string value) => value.Equals("--no-start", StringComparison.OrdinalIgnoreCase));
		try
		{
			Console.WriteLine("正在安装 Zhihui Station3 Vision...");
			Console.WriteLine("安装参数：" + FormatArguments(args));
			ValidateInstallTarget(text3);
			bool flag4 = !isolated && ResolveAutoStartChoice(args, text3);
			Console.WriteLine("当前用户登录自启动：" + (flag4 ? "开启" : "关闭"));
			StopRunningProduct(text3);
			string previousConfig = BackupSettings(text3);
			string? obj = Path.GetDirectoryName(text3) ?? throw new InvalidDataException("安装目录无效。");
			Directory.CreateDirectory(obj);
			string text4 = $"{text3}.__stage_{Guid.NewGuid():N}";
			string text5 = Path.Combine(obj, $"station3_payload_{Guid.NewGuid():N}.zip");
			try
			{
				using Stream stream = Assembly.GetExecutingAssembly().GetManifestResourceStream("payload.zip") ?? throw new InvalidDataException("安装包内没有找到程序数据。");
				using (FileStream destination = File.Create(text5))
				{
					stream.CopyTo(destination);
				}
				ZipFile.ExtractToDirectory(text5, text4);
				MigrateSettings(previousConfig, text4);
				ValidateDeployment(text4);
				DeployPayload(text4, text3, isolated && args.Any(value => value == "--test-fail-after-backup"));
			}
			finally
			{
				if (File.Exists(text5))
				{
					File.Delete(text5);
				}
				if (Directory.Exists(text4))
				{
					Directory.Delete(text4, recursive: true);
				}
			}
			ValidateDeployment(text3);
			EnsureRuntimeDirectories(text3);
			File.WriteAllText(Path.Combine(text3, "INSTALL_INFO.txt"), $"Product={"Zhihui Station3 Vision"}{Environment.NewLine}InstalledAt={DateTime.Now:yyyy-MM-dd HH:mm:ss}{Environment.NewLine}InstallRoot={text3}{Environment.NewLine}");
			WriteUninstaller(text3);
			if (!isolated) RegisterUninstaller(text3, "Zhihui Station3 Vision");
			if (!flag2)
			{
				CreateShortcuts(text3);
			}
			if (!isolated) SetAutoStart(text3, flag4);
			Console.WriteLine("安装完成：" + text3);
			if (!flag3)
			{
				StartApplication(text3);
			}
			return 0;
		}
		catch (Exception ex)
		{
			Console.Error.WriteLine("安装失败：" + ex.Message);
			return 1;
		}
		static string? BackupSettings(string target)
		{
			string text6 = Path.Combine(target, "config.json");
			if (!File.Exists(text6))
			{
				return null;
			}
			string text7 = Path.Combine(target, "_upgrade_backup", DateTime.Now.ToString("yyyyMMdd_HHmmss"));
			Directory.CreateDirectory(text7);
			string text8 = Path.Combine(text7, "config.json");
			File.Copy(text6, text8, overwrite: true);
			string text9 = Path.Combine(target, "VERSION.txt");
			if (File.Exists(text9))
			{
				File.Copy(text9, Path.Combine(text7, "VERSION.txt"), overwrite: true);
			}
			return text8;
		}
		static void CopyFields(JsonObject source, JsonObject jsonObject, IEnumerable<string> names)
		{
			foreach (string name in names)
			{
				JsonNode jsonNode = source[name];
				if (jsonNode != null)
				{
					jsonObject[name] = jsonNode.DeepClone();
				}
			}
		}
		static void CopyObject(JsonObject source, JsonObject jsonObject3, string name, HashSet<string> excluded)
		{
			if (!(source[name] is JsonObject jsonObject) || !(jsonObject3[name] is JsonObject jsonObject2))
			{
				return;
			}
			foreach (KeyValuePair<string, JsonNode> item in jsonObject)
			{
				if (!excluded.Contains(item.Key) && item.Value != null)
				{
					jsonObject2[item.Key] = item.Value.DeepClone();
				}
			}
		}
		static void CreateShortcuts(string target)
		{
			string exe = Path.Combine(target, "app", "Station3OperatorPreview.exe");
			object? shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell") ?? throw new InvalidOperationException("系统不支持创建Windows快捷方式。"));
			SaveShortcut(shell, Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory), "Station3 Vision.lnk"), exe);
			string text6 = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Programs), "ZhihuiVision");
			Directory.CreateDirectory(text6);
			SaveShortcut(shell, Path.Combine(text6, "Station3 Vision.lnk"), exe);
		}
        static void DeployPayload(string staging, string target, bool testFail)
        {
            string rollback = $"{target}.__rollback_{Guid.NewGuid():N}";
            Directory.CreateDirectory(target);
            Directory.CreateDirectory(rollback);
            var moved = new List<string>();
            var deployed = new List<string>();
            try
            {
                foreach (string name in OwnedItems())
                {
                    string from = Path.Combine(target, name);
                    string to = Path.Combine(rollback, name);
                    if (Directory.Exists(from)) { Directory.Move(from, to); moved.Add(name); }
                    else if (File.Exists(from)) { File.Move(from, to); moved.Add(name); }
                    if (testFail && moved.Count == 1) throw new IOException("隔离验收：模拟升级中断");
                }
                foreach (string name in OwnedItems())
                {
                    string from = Path.Combine(staging, name);
                    string to = Path.Combine(target, name);
                    if (Directory.Exists(from)) { Directory.Move(from, to); deployed.Add(name); }
                    else if (File.Exists(from)) { File.Move(from, to); deployed.Add(name); }
                }
            }
            catch
            {
                foreach (string name in deployed)
                {
                    string path = Path.Combine(target, name);
                    if (Directory.Exists(path)) Directory.Delete(path, true);
                    else if (File.Exists(path)) File.Delete(path);
                }
                foreach (string name in moved)
                {
                    string from = Path.Combine(rollback, name);
                    string to = Path.Combine(target, name);
                    if (Directory.Exists(from)) Directory.Move(from, to);
                    else if (File.Exists(from)) File.Move(from, to);
                }
                throw;
            }
            finally
            {
                if (Directory.Exists(rollback) && !Directory.EnumerateFileSystemEntries(rollback).Any())
                    Directory.Delete(rollback);
            }
            if (Directory.Exists(rollback)) Directory.Delete(rollback, true);
        }
		static void EnsureRuntimeDirectories(string target)
		{
			string[] array = new string[3] { "data/source", "data/results", "data/logs" };
			foreach (string text6 in array)
			{
				Directory.CreateDirectory(Path.Combine(target, text6.Replace('/', Path.DirectorySeparatorChar)));
			}
		}
		static string FormatArguments(IEnumerable<string> source)
		{
			return string.Join(" ", source.Select((string value) => (!value.Contains(' ')) ? value : ("\"" + value + "\"")));
		}
		static string? GetArgument(string[] array, string name)
		{
			for (int i = 0; i + 1 < array.Length; i++)
			{
				if (array[i].Equals(name, StringComparison.OrdinalIgnoreCase))
				{
					return array[i + 1];
				}
			}
			return null;
		}
		static string? GetAutoStartCommand()
		{
			string path = GetAutoStartShortcutPath();
			if (File.Exists(path))
			{
				return GetShortcutTarget(path);
			}
			using RegistryKey registryKey = Registry.CurrentUser.OpenSubKey("Software\\Microsoft\\Windows\\CurrentVersion\\Run", writable: false);
			return registryKey?.GetValue("ZhihuiStation3Vision") as string;
		}
		static string GetAutoStartShortcutPath()
		{
			return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Startup), "Station3 Vision.lnk");
		}
		static string? GetInstalledLocation()
		{
			using RegistryKey registryKey = Registry.CurrentUser.OpenSubKey("Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\ZhihuiStation3Vision");
			string text6 = registryKey?.GetValue("InstallLocation") as string;
			return string.IsNullOrWhiteSpace(text6) ? null : text6;
		}
		static string GetShortcutTarget(string path)
		{
			dynamic val = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell") ?? throw new InvalidOperationException("系统不支持读取Windows快捷方式。"));
			dynamic val2 = val.CreateShortcut(path);
			return (string)val2.TargetPath;
		}
		static void MigrateSettings(string? text6, string target)
		{
			string path = Path.Combine(target, "config.json");
			JsonObject jsonObject = ReadObject(path);
			if (text6 != null && File.Exists(text6))
			{
				JsonObject source = ReadObject(text6);
				CopyFields(source, jsonObject, new string[] { "source_mode", "keep_source_image", "save_intermediate_images", "allowed_types", "retention_days", "retention_max_gb", "processing_timeout_s", "replay_dir", "output_dir", "raw_dir", "result_dir" });
				CopyObject(source, jsonObject, "camera", new HashSet<string>(StringComparer.OrdinalIgnoreCase) { "mvs_import_dir" });
				CopyObject(source, jsonObject, "model", new HashSet<string>(StringComparer.OrdinalIgnoreCase) { "model_path", "script_path", "device" });
				CopyObject(source, jsonObject, "plc", new HashSet<string>(StringComparer.OrdinalIgnoreCase));
			}
			(jsonObject["camera"]?.AsObject() ?? throw new InvalidDataException("配置缺少camera对象。"))["mvs_import_dir"] = "vendor/MVS/MvImport";
			JsonObject obj2 = jsonObject["model"]?.AsObject() ?? throw new InvalidDataException("配置缺少model对象。");
			obj2["model_path"] = "models/station3.onnx";
			obj2["device"] = "cpu";
			File.WriteAllText(path, jsonObject.ToJsonString(new JsonSerializerOptions
			{
				WriteIndented = true
			}));
			File.WriteAllText(Path.Combine(target, "python_env.txt"), "python-runtime" + Environment.NewLine);
		}
		static string[] OwnedItems()
		{
			return new string[12]
			{
				"app", "python-runtime", "station3_app", "models", "vendor", "samples", "config.json", "python_env.txt", "DEPLOYMENT_README.txt", "VERSION.txt",
				"uninstall.ps1", "INSTALL_INFO.txt"
			};
		}
		static JsonObject ReadObject(string path)
		{
			return JsonNode.Parse(File.ReadAllText(path))?.AsObject() ?? throw new InvalidDataException("JSON文件不是有效对象：" + path);
		}
		static void RegisterUninstaller(string target, string displayName)
		{
			using RegistryKey registryKey = Registry.CurrentUser.CreateSubKey("Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\ZhihuiStation3Vision");
			registryKey.SetValue("DisplayName", displayName);
			registryKey.SetValue("DisplayVersion", "2026.11.17.13");
			registryKey.SetValue("Publisher", "Zhihui Vision");
			registryKey.SetValue("InstallLocation", target);
			string text6 = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.System), "WindowsPowerShell", "v1.0", "powershell.exe");
			if (!File.Exists(text6))
			{
				text6 = "powershell.exe";
			}
			string value = Path.Combine(target, "uninstall.ps1");
			string value2 = $"\"{text6}\" -NoProfile -ExecutionPolicy Bypass -File \"{value}\"";
			registryKey.SetValue("UninstallString", value2);
			registryKey.SetValue("QuietUninstallString", value2);
			registryKey.SetValue("NoModify", 1, RegistryValueKind.DWord);
			registryKey.SetValue("NoRepair", 1, RegistryValueKind.DWord);
		}
		static void RemoveProductShortcuts()
		{
			string folderPath = Environment.GetFolderPath(Environment.SpecialFolder.DesktopDirectory);
			string folderPath2 = Environment.GetFolderPath(Environment.SpecialFolder.Programs);
			string folderPath3 = Environment.GetFolderPath(Environment.SpecialFolder.Startup);
			string[] array = new string[6]
			{
				Path.Combine(folderPath, "Station3 Vision.lnk"),
				Path.Combine(folderPath, "减震器第三工位.lnk"),
				Path.Combine(folderPath, "减震器工位3.lnk"),
				Path.Combine(folderPath2, "ZhihuiVision", "Station3 Vision.lnk"),
				Path.Combine(folderPath2, "智惠减震器", "工位3检测控制台.lnk"),
				Path.Combine(folderPath3, "Station3 Vision.lnk")
			};
			foreach (string path in array)
			{
				try
				{
					if (File.Exists(path))
					{
						File.Delete(path);
					}
				}
				catch
				{
				}
			}
		}
		static bool ResolveAutoStartChoice(string[] source, string target)
		{
			bool num = source.Any((string value) => value.Equals("--autostart", StringComparison.OrdinalIgnoreCase));
			bool flag5 = source.Any((string value) => value.Equals("--no-autostart", StringComparison.OrdinalIgnoreCase));
			if (num && flag5)
			{
				throw new InvalidDataException("不能同时指定--autostart和--no-autostart。");
			}
			if (num)
			{
				return true;
			}
			if (flag5)
			{
				return false;
			}
			bool flag6 = GetAutoStartCommand() != null;
			if (Console.IsInputRedirected)
			{
				return flag6;
			}
			bool flag7 = !Directory.Exists(target) || flag6;
			Console.Write("是否随当前用户登录自动启动？[Y/N，默认" + (flag7 ? "Y" : "N") + "]：");
			string text6 = Console.ReadLine()?.Trim();
			if (string.IsNullOrEmpty(text6))
			{
				return flag7;
			}
			if (!text6.Equals("Y", StringComparison.OrdinalIgnoreCase) && !text6.Equals("YES", StringComparison.OrdinalIgnoreCase))
			{
				return text6.Equals("是", StringComparison.OrdinalIgnoreCase);
			}
			return true;
		}
		static int RunUninstall(string? requestedTarget)
		{
			string text6 = ((requestedTarget != null) ? Path.GetFullPath(requestedTarget) : GetInstalledLocation());
			if (string.IsNullOrWhiteSpace(text6) || !Directory.Exists(text6))
			{
				Console.Error.WriteLine("卸载失败：未找到已安装的工位3（未注册且未用 --target 指定安装目录）。");
				return 1;
			}
			Console.WriteLine("正在卸载 Zhihui Station3 Vision：" + text6);
            string marker = Path.Combine(text6, "INSTALL_INFO.txt");
            if (!File.Exists(marker) || !File.ReadAllText(marker).Contains("Product=Zhihui Station3 Vision"))
            {
                Console.Error.WriteLine("卸载失败：目标不是已识别的工位3安装目录。");
                return 1;
            }
			StopRunningProduct(text6);
			RemoveProductShortcuts();
			try
			{
				using RegistryKey registryKey = Registry.CurrentUser.OpenSubKey("Software\\Microsoft\\Windows\\CurrentVersion\\Run", writable: true);
				registryKey?.DeleteValue("ZhihuiStation3Vision", throwOnMissingValue: false);
			}
			catch (Exception ex2)
			{
				Console.Error.WriteLine("清理登录自启动注册表失败：" + ex2.Message);
			}
			string[] array = new string[2] { "ZhihuiStation3Vision", "ZhihuiStation3" };
			foreach (string text7 in array)
			{
				try
				{
					Registry.CurrentUser.DeleteSubKeyTree("Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\" + text7, throwOnMissingSubKey: false);
				}
				catch (Exception ex3)
				{
					Console.Error.WriteLine("清理卸载注册表项失败：" + ex3.Message);
				}
			}
			int num = 0;
			array = OwnedItems();
			foreach (string text8 in array)
			{
				string path = Path.Combine(text6, text8);
				try
				{
					if (Directory.Exists(path))
					{
						Directory.Delete(path, recursive: true);
					}
					else if (File.Exists(path))
					{
						File.Delete(path);
					}
				}
				catch (Exception ex4)
				{
					num++;
					Console.Error.WriteLine("清理失败 " + text8 + "：" + ex4.Message);
				}
			}
			if (num > 0)
			{
				Console.WriteLine($"卸载完成（{num} 项未能清理）。data 与 _upgrade_backup 目录已保留。");
			}
			else
			{
				Console.WriteLine("卸载完成。data 与 _upgrade_backup 目录已保留。");
			}
			return 0;
		}
		static void SaveShortcut(dynamic shell, string path, string exe)
		{
			dynamic val = shell.CreateShortcut(path);
			val.TargetPath = exe;
			val.WorkingDirectory = Path.GetDirectoryName(exe);
			val.Description = "Zhihui Station3 Vision";
			val.Save();
		}
		static void SetAutoStart(string target, bool enabled)
		{
			string text6 = GetAutoStartShortcutPath();
			using RegistryKey registryKey = Registry.CurrentUser.CreateSubKey("Software\\Microsoft\\Windows\\CurrentVersion\\Run", writable: true) ?? throw new InvalidOperationException("无法打开当前用户登录启动注册表项。");
			registryKey.DeleteValue("ZhihuiStation3Vision", throwOnMissingValue: false);
			registryKey.Flush();
			if (!enabled)
			{
				if (File.Exists(text6))
				{
					File.Delete(text6);
				}
				if (registryKey.GetValue("ZhihuiStation3Vision") != null)
				{
					throw new InvalidOperationException("关闭登录自启动失败：注册表项仍然存在。");
				}
				if (File.Exists(text6))
				{
					throw new InvalidOperationException("关闭登录自启动失败：启动快捷方式仍然存在。");
				}
				Console.WriteLine("已关闭当前用户登录自启动。");
			}
			else
			{
				string text7 = Path.Combine(target, "app", "Station3OperatorPreview.exe");
				SaveShortcut(Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell") ?? throw new InvalidOperationException("系统不支持创建Windows快捷方式。")), text6, text7);
				string text8 = GetShortcutTarget(text6);
				if (!string.Equals(Path.GetFullPath(text8), Path.GetFullPath(text7), StringComparison.OrdinalIgnoreCase))
				{
					throw new InvalidOperationException("开启登录自启动失败：快捷方式目标为“" + text8 + "”。");
				}
				Console.WriteLine("已开启当前用户登录自启动：" + text6);
			}
		}
		static void StartApplication(string target)
		{
			string text6 = Path.Combine(target, "app", "Station3OperatorPreview.exe");
			Process.Start(new ProcessStartInfo(text6)
			{
				WorkingDirectory = Path.GetDirectoryName(text6),
				UseShellExecute = true
			});
			Console.WriteLine("已启动 Station3 Vision。");
		}
		static void StopRunningProduct(string target)
		{
			Process[] processesByName = Process.GetProcessesByName("Station3OperatorPreview");
			foreach (Process process in processesByName)
			{
				try
				{
					string text6 = process.MainModule?.FileName;
					if (text6 != null && Path.GetFullPath(text6).StartsWith(Path.GetFullPath(target), StringComparison.OrdinalIgnoreCase))
					{
						process.Kill(entireProcessTree: true);
						process.WaitForExit(10000);
					}
				}
				catch (InvalidOperationException)
				{
				}
				catch (Win32Exception)
				{
				}
				finally
				{
					process.Dispose();
				}
			}
		}
		static void ValidateDeployment(string target)
		{
			string[] array = new string[12]
			{
				"app/Station3OperatorPreview.exe", "app/Python/wpf_preview_service.py", "python-runtime/python.exe", "models/station3.onnx", "models/s3_text_obb.onnx", "models/s3_text_obb.config.json", "models/s1_text_obb4.onnx", "models/s1_text_obb4.config.json", "station3_app/algorithm/obb_entry.py", "station3_app/runtime.py",
				"vendor/MVS/MvImport/MvCameraControl_class.py", "config.json"
			};
			foreach (string text6 in array)
			{
				string text7 = Path.Combine(target, text6.Replace('/', Path.DirectorySeparatorChar));
				if (!File.Exists(text7))
				{
					throw new FileNotFoundException("安装文件不完整：" + text6, text7);
				}
			}
			JsonObject jsonObject = ReadObject(Path.Combine(target, "config.json"));
			JsonObject jsonObject2 = jsonObject["model"]?.AsObject() ?? throw new InvalidDataException("配置缺少model对象。");
			JsonObject jsonObject3 = jsonObject["camera"]?.AsObject() ?? throw new InvalidDataException("配置缺少camera对象。");
			foreach (KeyValuePair<string, string> item2 in new Dictionary<string, string>
			{
				["replay_dir"] = jsonObject["replay_dir"]?.GetValue<string>(),
				["output_dir"] = jsonObject["output_dir"]?.GetValue<string>(),
				["raw_dir"] = jsonObject["raw_dir"]?.GetValue<string>(),
				["result_dir"] = jsonObject["result_dir"]?.GetValue<string>(),
				["camera.mvs_import_dir"] = jsonObject3["mvs_import_dir"]?.GetValue<string>(),
				["model.model_path"] = jsonObject2["model_path"]?.GetValue<string>(),
				["model.script_path"] = jsonObject2["script_path"]?.GetValue<string>()
			})
			{
				if (string.IsNullOrWhiteSpace(item2.Value) || ((item2.Key.StartsWith("camera.") || item2.Key.StartsWith("model.")) && Path.IsPathRooted(item2.Value)))
				{
					throw new InvalidDataException("安装配置路径无效（程序依赖须为相对路径）：" + item2.Key);
				}
			}
			string text8 = File.ReadAllText(Path.Combine(target, "station3_app", "runtime.py"));
			array = new string[4] { "_timeout_request", "late_result_ignored", "timeout_recovered", "RESULT_NG" };
			foreach (string text9 in array)
			{
				if (!text8.Contains(text9, StringComparison.Ordinal))
				{
					throw new InvalidDataException("运行时缺少超时恢复逻辑：" + text9);
				}
			}
		}
		static void ValidateInstallTarget(string target)
		{
			if (Directory.Exists(target) && Directory.EnumerateFileSystemEntries(target).Any())
			{
				string path = Path.Combine(target, "INSTALL_INFO.txt");
				if (!File.Exists(path) || !File.ReadAllText(path).Contains("Product=Zhihui Station3 Vision", StringComparison.Ordinal))
				{
					throw new InvalidOperationException("目标目录非空且不是已识别的工位3安装目录，请选择空目录。");
				}
			}
		}
		static void WriteUninstaller(string target)
		{
			using Stream stream2 = Assembly.GetExecutingAssembly().GetManifestResourceStream("uninstall.ps1") ?? throw new InvalidDataException("安装包内没有找到卸载脚本。");
			using FileStream destination2 = File.Create(Path.Combine(target, "uninstall.ps1"));
			stream2.CopyTo(destination2);
		}
	}
}


