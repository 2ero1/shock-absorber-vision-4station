using System;
using System.Diagnostics;
using System.IO;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Threading;
using System.Threading.Tasks;

namespace Station3OperatorPreview.Services;

public sealed class PreviewBackend : IDisposable
{
	private const string SoftwareVersion = "2026.11.17.13";

	private readonly string _pythonPath;

	private readonly string _servicePath;

	private readonly string _configPath;

	private readonly string _softwareRoot;

	private readonly string _logDirectory;

	private readonly object _writeLock = new object();

	private readonly object _logLock = new object();

	private Process? _process;

	public bool IsRunning
	{
		get
		{
			Process process = _process;
			if (process != null)
			{
				return !process.HasExited;
			}
			return false;
		}
	}

	public event Action<JsonObject>? MessageReceived;

	public event Action? ProcessExited;

	public PreviewBackend(PreviewConfigStore store)
	{
		string text = File.ReadAllText(Path.Combine(store.SoftwareRoot, "python_env.txt")).Trim();
		if (!Path.IsPathRooted(text))
		{
			text = Path.GetFullPath(Path.Combine(store.SoftwareRoot, text));
		}
		_pythonPath = Path.Combine(text, "python.exe");
		_servicePath = Path.Combine(AppContext.BaseDirectory, "Python", "wpf_preview_service.py");
		_configPath = store.ConfigPath;
		_softwareRoot = store.SoftwareRoot;
		_logDirectory = store.LogDirectory;
		Directory.CreateDirectory(_logDirectory);
	}

	public void Start()
	{
		AppendLog("桌面版本：v2026.11.17.13");
		AppendLog($"启动Python服务：python={_pythonPath}; service={_servicePath}; config={_configPath}; root={_softwareRoot}");
		if (IsRunning)
		{
			return;
		}
		if (!File.Exists(_pythonPath))
		{
			throw new FileNotFoundException("python_env.txt 指向的 Python 未找到。", _pythonPath);
		}
		if (!File.Exists(_servicePath))
		{
			throw new FileNotFoundException("Python预览服务文件不存在。", _servicePath);
		}
		ProcessStartInfo processStartInfo = new ProcessStartInfo(_pythonPath)
		{
			WorkingDirectory = _softwareRoot,
			UseShellExecute = false,
			RedirectStandardInput = true,
			RedirectStandardOutput = true,
			RedirectStandardError = true,
			StandardInputEncoding = new UTF8Encoding(encoderShouldEmitUTF8Identifier: false),
			StandardOutputEncoding = new UTF8Encoding(encoderShouldEmitUTF8Identifier: false),
			StandardErrorEncoding = new UTF8Encoding(encoderShouldEmitUTF8Identifier: false),
			CreateNoWindow = true
		};
		processStartInfo.Environment["PYTHONUTF8"] = "1";
		processStartInfo.Environment["PYTHONIOENCODING"] = "utf-8";
		processStartInfo.ArgumentList.Add("-X");
		processStartInfo.ArgumentList.Add("utf8");
		processStartInfo.ArgumentList.Add(_servicePath);
		processStartInfo.ArgumentList.Add("--config");
		processStartInfo.ArgumentList.Add(_configPath);
		processStartInfo.ArgumentList.Add("--software-root");
		processStartInfo.ArgumentList.Add(_softwareRoot);
		_process = new Process
		{
			StartInfo = processStartInfo,
			EnableRaisingEvents = true
		};
		_process.OutputDataReceived += delegate(object _, DataReceivedEventArgs e)
		{
			HandleLine(e.Data);
		};
		_process.ErrorDataReceived += delegate(object _, DataReceivedEventArgs e)
		{
			if (!string.IsNullOrWhiteSpace(e.Data))
			{
				AppendLog("[stderr] " + e.Data);
				this.MessageReceived?.Invoke(new JsonObject
				{
					["event"] = "stderr",
					["message"] = e.Data
				});
			}
		};
		_process.Exited += delegate
		{
			int? num = _process?.ExitCode;
			AppendLog($"Python服务进程退出：exit_code={num}");
			this.MessageReceived?.Invoke(new JsonObject
			{
				["event"] = "process_exited",
				["exit_code"] = num
			});
			this.ProcessExited?.Invoke();
		};
		if (!_process.Start())
		{
			throw new InvalidOperationException("Python预览服务启动失败。");
		}
		_process.BeginOutputReadLine();
		_process.BeginErrorReadLine();
	}

	public void Send(string action, int? recipe = null, string? source = null)
	{
		if (!IsRunning)
		{
			throw new InvalidOperationException("Python预览服务尚未启动。");
		}
		JsonObject jsonObject = new JsonObject { ["action"] = action };
		if (recipe.HasValue)
		{
			jsonObject["recipe"] = recipe.Value;
		}
		if (!string.IsNullOrWhiteSpace(source))
		{
			jsonObject["source"] = source;
		}
		lock (_writeLock)
		{
			_process.StandardInput.WriteLine(jsonObject.ToJsonString());
			_process.StandardInput.Flush();
		}
	}

	public async Task<JsonArray> EnumerateCamerasAsync(string mvsImportDir)
	{
		if (!File.Exists(_pythonPath))
		{
			throw new FileNotFoundException("python_env.txt指向的Python未找到。", _pythonPath);
		}
		ProcessStartInfo processStartInfo = new ProcessStartInfo(_pythonPath)
		{
			WorkingDirectory = _softwareRoot,
			UseShellExecute = false,
			RedirectStandardOutput = true,
			RedirectStandardError = true,
			CreateNoWindow = true
		};
		processStartInfo.ArgumentList.Add("-m");
		processStartInfo.ArgumentList.Add("station3_app.main");
		processStartInfo.ArgumentList.Add("--config");
		processStartInfo.ArgumentList.Add(_configPath);
		processStartInfo.ArgumentList.Add("--enumerate-cameras");
		processStartInfo.ArgumentList.Add("--mvs-import-dir");
		processStartInfo.ArgumentList.Add(mvsImportDir);
		using Process process = new Process
		{
			StartInfo = processStartInfo
		};
		if (!process.Start())
		{
			throw new InvalidOperationException("相机枚举进程启动失败。");
		}
		Task<string> outputTask = process.StandardOutput.ReadToEndAsync();
		Task<string> errorTask = process.StandardError.ReadToEndAsync();
		using CancellationTokenSource timeout = new CancellationTokenSource(TimeSpan.FromSeconds(30L));
		try
		{
			await process.WaitForExitAsync(timeout.Token).ConfigureAwait(continueOnCapturedContext: false);
		}
		catch (OperationCanceledException)
		{
			if (!process.HasExited)
			{
				process.Kill(entireProcessTree: true);
			}
			throw new TimeoutException("相机枚举超过30秒，已停止枚举进程。");
		}
		string output = await outputTask.ConfigureAwait(continueOnCapturedContext: false);
		string text = await errorTask.ConfigureAwait(continueOnCapturedContext: false);
		if (process.ExitCode != 0)
		{
			throw new InvalidOperationException(string.IsNullOrWhiteSpace(text) ? "相机枚举失败。" : text.Trim());
		}
		return JsonNode.Parse(output)?.AsArray() ?? throw new InvalidDataException("相机枚举返回了无效数据。");
	}

	public async Task<(int ExitCode, string Output, string Error)> CheckConfigAsync()
	{
		if (!File.Exists(_pythonPath))
		{
			throw new FileNotFoundException("python_env.txt 指向的 Python 未找到。", _pythonPath);
		}
		ProcessStartInfo processStartInfo = new ProcessStartInfo(_pythonPath)
		{
			WorkingDirectory = _softwareRoot,
			UseShellExecute = false,
			RedirectStandardOutput = true,
			RedirectStandardError = true,
			CreateNoWindow = true
		};
		processStartInfo.ArgumentList.Add("-m");
		processStartInfo.ArgumentList.Add("station3_app.main");
		processStartInfo.ArgumentList.Add("--config");
		processStartInfo.ArgumentList.Add(_configPath);
		processStartInfo.ArgumentList.Add("--check-config");
		using Process process = new Process
		{
			StartInfo = processStartInfo
		};
		if (!process.Start())
		{
			throw new InvalidOperationException("配置预检进程启动失败。");
		}
		Task<string> outputTask = process.StandardOutput.ReadToEndAsync();
		Task<string> errorTask = process.StandardError.ReadToEndAsync();
		using CancellationTokenSource timeout = new CancellationTokenSource(TimeSpan.FromSeconds(20L));
		try
		{
			await process.WaitForExitAsync(timeout.Token).ConfigureAwait(continueOnCapturedContext: false);
		}
		catch (OperationCanceledException)
		{
			if (!process.HasExited)
			{
				process.Kill(entireProcessTree: true);
			}
			throw new TimeoutException("配置预检超过20秒，已停止预检进程。");
		}
		int exitCode = process.ExitCode;
		return (ExitCode: exitCode, Output: await outputTask.ConfigureAwait(continueOnCapturedContext: false), Error: await errorTask.ConfigureAwait(continueOnCapturedContext: false));
	}

	public async Task StopAsync()
	{
		Process process = _process;
		_process = null;
		if (process == null)
		{
			return;
		}
		try
		{
			if (process.HasExited)
			{
				return;
			}
			try
			{
				lock (_writeLock)
				{
					process.StandardInput.WriteLine("{\"action\":\"shutdown\"}");
					process.StandardInput.Flush();
				}
			}
			catch (IOException)
			{
			}
			using CancellationTokenSource timeout = new CancellationTokenSource(TimeSpan.FromSeconds(8L));
			try
			{
				await process.WaitForExitAsync(timeout.Token).ConfigureAwait(continueOnCapturedContext: false);
			}
			catch (OperationCanceledException)
			{
				if (!process.HasExited)
				{
					process.Kill(entireProcessTree: true);
				}
				await process.WaitForExitAsync().ConfigureAwait(continueOnCapturedContext: false);
			}
		}
		catch (InvalidOperationException)
		{
		}
		finally
		{
			process.Dispose();
		}
	}

	public void Dispose()
	{
		StopAsync();
	}

	private void HandleLine(string? line)
	{
		if (string.IsNullOrWhiteSpace(line))
		{
			return;
		}
		AppendLog(line);
		try
		{
			JsonObject jsonObject = JsonNode.Parse(line)?.AsObject();
			if (jsonObject != null)
			{
				this.MessageReceived?.Invoke(jsonObject);
			}
		}
		catch (JsonException)
		{
			this.MessageReceived?.Invoke(new JsonObject
			{
				["event"] = "stderr",
				["message"] = "收到无法解析的Python服务消息。"
			});
		}
	}

	private void AppendLog(string message)
	{
		try
		{
			Directory.CreateDirectory(_logDirectory);
			string path = Path.Combine(_logDirectory, $"python-backend-{DateTime.Now:yyyyMMdd}.log");
			lock (_logLock)
			{
				File.AppendAllText(path, $"{DateTime.Now:yyyy-MM-dd HH:mm:ss.fff} {message}{Environment.NewLine}", new UTF8Encoding(encoderShouldEmitUTF8Identifier: false));
			}
		}
		catch
		{
		}
	}
}

