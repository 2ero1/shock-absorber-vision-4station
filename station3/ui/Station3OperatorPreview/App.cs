using System;
using System.CodeDom.Compiler;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Threading;
using System.Windows;

namespace Station3OperatorPreview;

public class App : Application
{
	private const string InstanceMutexName = "Local\\Zhihui.Station3.OperatorPreview";

	private Mutex? _instanceMutex;

	private bool _ownsInstanceMutex;

	private bool _contentLoaded;

	[DllImport("user32.dll")]
	private static extern bool SetForegroundWindow(nint windowHandle);

	[DllImport("user32.dll")]
	private static extern bool ShowWindowAsync(nint windowHandle, int command);

	protected override void OnStartup(StartupEventArgs e)
	{
		_instanceMutex = new Mutex(initiallyOwned: true, "Local\\Zhihui.Station3.OperatorPreview", out _ownsInstanceMutex);
		if (!_ownsInstanceMutex)
		{
			if (!ActivateExistingInstance())
			{
				MessageBox.Show("工位3软件已在运行，可能以Python界面启动；请先关闭现有窗口。", "工位3软件", MessageBoxButton.OK, MessageBoxImage.Asterisk);
			}
			Shutdown();
		}
		else if (ActivateExistingInstance(showNotice: false))
		{
			_instanceMutex.ReleaseMutex();
			_ownsInstanceMutex = false;
			Shutdown();
		}
		else
		{
			base.OnStartup(e);
			MainWindow mainWindow = (MainWindow)(base.MainWindow = new MainWindow());
			mainWindow.Show();
		}
	}

	protected override void OnExit(ExitEventArgs e)
	{
		if (_ownsInstanceMutex)
		{
			_instanceMutex?.ReleaseMutex();
		}
		_instanceMutex?.Dispose();
		base.OnExit(e);
	}

	private static bool ActivateExistingInstance(bool showNotice = true)
	{
		int processId = Environment.ProcessId;
		string? processName = Path.GetFileNameWithoutExtension(Environment.ProcessPath) ?? "Station3OperatorPreview";
		bool flag = false;
		Process[] processesByName = Process.GetProcessesByName(processName);
		foreach (Process process in processesByName)
		{
			using (process)
			{
				if (process.Id != processId)
				{
					flag = true;
					process.Refresh();
					nint mainWindowHandle = process.MainWindowHandle;
					if (mainWindowHandle != IntPtr.Zero)
					{
						ShowWindowAsync(mainWindowHandle, 9);
						SetForegroundWindow(mainWindowHandle);
						return true;
					}
				}
			}
		}
		if (flag && showNotice)
		{
			MessageBox.Show("工位3软件已经运行，本次不会再打开一个实例。", "工位3软件", MessageBoxButton.OK, MessageBoxImage.Asterisk);
		}
		return flag;
	}

	[DebuggerNonUserCode]
	[GeneratedCode("PresentationBuildTasks", "9.0.20.0")]
	public void InitializeComponent()
	{
		if (!_contentLoaded)
		{
			_contentLoaded = true;
			Uri resourceLocator = new Uri("/Station3OperatorPreview;V2026.11.16.10;component/app.xaml", UriKind.Relative);
			Application.LoadComponent(this, resourceLocator);
		}
	}

	[STAThread]
	[DebuggerNonUserCode]
	[GeneratedCode("PresentationBuildTasks", "9.0.20.0")]
	public static void Main()
	{
		App app = new App();
		app.InitializeComponent();
		app.Run();
	}
}
