using System;
using System.CodeDom.Compiler;
using System.Collections.Generic;
using System.Collections.ObjectModel;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Linq;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Input;
using System.Windows.Markup;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Shapes;
using System.Windows.Threading;
using Microsoft.Win32;
using Station3OperatorPreview.Services;

namespace Station3OperatorPreview;

public class MainWindow : Window, IComponentConnector
{
	private sealed record CameraChoice(string Serial, string Display);

	private const int MaxHistoryItems = 100;

	private const int MaxRecentResultImages = 20;

	private readonly PreviewConfigStore _store;

	private PreviewBackend _backend;

	private readonly ObservableCollection<HistoryRow> _history = new ObservableCollection<HistoryRow>();

	private readonly ObservableCollection<HistoryRow> _filteredHistory = new ObservableCollection<HistoryRow>();

	private readonly ObservableCollection<ResultImageItem> _resultImages = new ObservableCollection<ResultImageItem>();

	private static readonly string[] AllowedTypeNames = new string[5] { "top1大L", "top1大R", "top1小L", "top1小R", "top2" };

	private readonly Dictionary<string, CheckBox> _allowedTypeBoxes = new Dictionary<string, CheckBox>(StringComparer.Ordinal);

	private readonly Dictionary<string, TextBox> _confidenceBoxes = new Dictionary<string, TextBox>(StringComparer.Ordinal);

	private readonly Queue<string> _batchFiles = new Queue<string>();

	private double _zoom = 1.0;

	private int _fallbackRequest = 1;

	private string? _currentResultImage;

	private DispatcherTimer? _startupWatchdog;

	private bool _backendTransition;

	private bool _closing;

	private Task? _backendStartTask;

	private bool _serviceReady;

	private bool _runtimeReady;

	private bool _loadingSettings;

	private string _runningSourceMode = "folder";

	private bool _batchActive;

	private int _batchTotal;

	private int _batchCompleted;

	private int _activeRecipe = 1;

	private TextBox? _retentionDaysBox;

	private TextBox? _retentionMaxGbBox;

	private TextBox? _rawDirBox;

	private TextBox? _resultDirBox;

	private TextBox? _top1ZoneDxBox;

	private TextBox? _top1ZoneDyBox;

	private TextBox? _top1ZoneWidthBox;

	private TextBox? _top1ZoneHeightBox;

	private CheckBox? _autoStartBox;

	private CheckBox? _memoryCleanupBox;

	private TextBox? _memoryCleanupIntervalBox;

	private DispatcherTimer? _memoryCleanupTimer;

	private bool _memoryCleanupPending;

	private DateTime _nextMemoryCleanup;

	private MemoryCleanupResult? _lastMemoryCleanupResult;

	private bool _allowClose;

	private bool _closeInProgress;

	internal Ellipse BackendDot;

	internal TextBlock BackendBadge;

	internal TabControl NavigationTabs;

	internal Grid DashboardPage;

	internal TextBlock RuntimeState;

	internal Button StartBackendButton;

	internal Button StopBackendButton;

	internal TextBlock BackendStatusText;

	internal TextBlock ActionFeedbackText;

	internal RadioButton Top1Radio;

	internal RadioButton Top2Radio;

	internal TextBlock CurrentRecipeText;

	internal Button RunOnceButton;

	internal Button SoftTriggerButton;

	internal TextBlock SoftTriggerHintText;

	internal Button BatchDetectButton;

	internal TextBlock InputModeHint;

	internal TextBlock PythonState;

	internal TextBlock SourceState;

	internal TextBlock CameraState;

	internal TextBlock PlcState;

	internal TextBlock ImageSubtitle;

	internal ScrollViewer ImageScroll;

	internal Canvas ImageCanvas;

	internal Image PreviewImage;

	internal TextBlock ImageModeLabel;

	internal TextBlock ZoomText;

	internal ScrollViewer DashboardRightScroll;

	internal Border ResultBadgeBorder;

	internal TextBlock ResultBadge;

	internal TextBlock ResultNgReason;

	internal TextBlock ResultAngle;

	internal TextBlock ResultRecipe;

	internal TextBlock ResultClass;

	internal TextBlock ResultSupport;

	internal TextBlock ResultElapsed;

	internal TextBlock ResultRequest;

	internal TextBlock ResultReason;

	internal Border ResultVoteBorder;

	internal TextBlock ResultVoteSummary;

	internal TextBlock ResultSource;

	internal TextBlock ImageHistoryCount;

	internal ListBox ResultImagesList;

	internal TextBlock QueueState;

	internal TextBlock LastEvent;

	internal ListBox RecentEvents;

	internal Grid HistoryPage;

	internal DatePicker HistoryDatePicker;

	internal ComboBox HistoryStatus;

	internal ComboBox HistoryRecipe;

	internal TextBox HistorySearch;

	internal DataGrid HistoryGrid;

	internal Grid DiagnosticsPage;

	internal TextBlock BackendLogPathText;

	internal ListBox DiagnosticsList;

	internal Grid SettingsPage;

	internal ComboBox SourceModeBox;

	internal TextBox ReplayDirBox;

	internal TextBox ModelPathBox;

	internal TextBox ExposureBox;

	internal TextBox GainBox;

	internal TextBox ConfidenceBox;

	internal TextBox SerialBox;

	internal TextBox MvsDirBox;

	internal TextBlock CameraDiagnosticText;

	internal TextBox PlcHostBox;

	internal TextBox PlcPortBox;

	internal TextBox UnitIdBox;

	internal TextBlock SettingsPathText;

	internal TextBlock FooterText;

	internal TextBlock ClockText;

	private bool _contentLoaded;

	public MainWindow()
	{
		InitializeComponent();
        Title = "减震器工位3 · 检测控制台 · v2026.11.17.13";
		base.Closing += MainWindow_Closing;
		ResultBadge.Text = "待检测";
		ResultAngle.Text = "—";
		ResultRecipe.Text = (ResultClass.Text = (ResultSupport.Text = (ResultElapsed.Text = (ResultRequest.Text = "—"))));
		ResultReason.Text = "暂无检测结果";
		ResultSource.Text = "";
		_store = new PreviewConfigStore();
		_backend = CreateBackend();
		AddRetentionControls();
		AddAdmissionControls();
		AddTop1ZoneControls();
		AddSystemControls();
		AddProtocolNotice();
        ConfidenceBox.IsEnabled = false;
		LoadSettings();
		Top1Radio.IsEnabled = false;
		Top2Radio.IsEnabled = false;
		ResultImagesList.ItemsSource = _resultImages;
		LoadHistory();
		NavigationTabs.SelectedIndex = 0;
        ContentRendered += (_, _) => RefreshLabels();
        NavigationTabs.SelectionChanged += (_, _) => Dispatcher.BeginInvoke(new Action(RefreshLabels));
		SourceModeBox.SelectionChanged += SourceMode_SelectionChanged;
		HistoryStatus.SelectionChanged += HistoryFilter_SelectionChanged;
		HistoryRecipe.SelectionChanged += HistoryFilter_SelectionChanged;
		HistorySearch.TextChanged += HistorySearch_TextChanged;
		HistoryDatePicker.SelectedDateChanged += HistoryDatePicker_SelectedDateChanged;
		HistoryDatePicker.SelectedDate = DateTime.Today;
		BackendLogPathText.Text = "后端日志目录：" + _store.LogDirectory;
		if (SourceModeBox.Items.Count > 1 && SourceModeBox.Items[1] is ComboBoxItem comboBoxItem)
		{
			comboBoxItem.Content = "mvs · 真实相机";
		}
		SetTimer();
		base.ContentRendered += StartBackendOnFirstRender;
	}

    private void RefreshLabels()
    {
        bool oldConfidenceLabel = false;
        foreach (TextBlock text in Descendants<TextBlock>(this))
        {
            string value = text.Text;
            if (value.Contains("v2026.11.16.10"))
                text.Text = value.Replace("v2026.11.16.10", "v2026.11.17.13");
            else if (value.StartsWith("预览固定folder回放", StringComparison.Ordinal))
                text.Text = "选择离线回放或真实相机；保存配置后自动重启后端生效。";
            else if (!oldConfidenceLabel && value == "置信度")
            {
                text.Text = "旧算法置信度（当前OBB不使用）";
                oldConfidenceLabel = true;
            }
            else if (value == "模型文件")
                text.Text = "当前OBB模型（Top1 / Top2）";
            else if (value == "预览模式")
                text.Text = "运行配置";
            else if (value.StartsWith("生产配置只读", StringComparison.Ordinal))
                text.Text = "配置文件 · config.json";
            else if (value.StartsWith("输入模式和Modbus设置以正式配置为准", StringComparison.Ordinal))
                text.Text = "修改配置后保存，后端自动重启生效。";
        }
    }

	private void StartBackendOnFirstRender(object? sender, EventArgs e)
	{
		base.ContentRendered -= StartBackendOnFirstRender;
		if (!_closing)
		{
			StartBackend_Click(this, new RoutedEventArgs());
		}
	}

	private void AddRetentionControls()
	{
		if (((SettingsPage.Children.OfType<ScrollViewer>().FirstOrDefault()?.Content as Grid)?.Children.OfType<StackPanel>().FirstOrDefault((StackPanel item) => Grid.GetColumn(item) == 0))?.Children.OfType<Border>().FirstOrDefault()?.Child is StackPanel stackPanel)
		{
			stackPanel.Children.Add(new TextBlock
			{
				Text = "照片与记录留存",
				FontWeight = FontWeights.SemiBold,
				Margin = new Thickness(0.0, 12.0, 0.0, 4.0)
			});
			stackPanel.Children.Add(new TextBlock
			{
				Text = "照片和事件记录保留天数（含当天）",
				Margin = new Thickness(0.0, 4.0, 0.0, 2.0)
			});
			_retentionDaysBox = new TextBox
			{
				Text = "30",
				Padding = new Thickness(8.0, 6.0, 8.0, 6.0)
			};
			stackPanel.Children.Add(_retentionDaysBox);
			stackPanel.Children.Add(new TextBlock
			{
				Text = "数据容量告警阈值（GB）",
				Margin = new Thickness(0.0, 8.0, 0.0, 2.0)
			});
			_retentionMaxGbBox = new TextBox
			{
				Text = "20",
				Padding = new Thickness(8.0, 6.0, 8.0, 6.0)
			};
			stackPanel.Children.Add(_retentionMaxGbBox);
			stackPanel.Children.Add(new TextBlock
			{
				Text = "原图与结果图保存位置",
				FontWeight = FontWeights.SemiBold,
				Margin = new Thickness(0.0, 16.0, 0.0, 4.0)
			});
			stackPanel.Children.Add(new TextBlock
			{
				Text = "相机原图目录",
				Margin = new Thickness(0.0, 4.0, 0.0, 2.0)
			});
			_rawDirBox = new TextBox
			{
				Padding = new Thickness(8.0, 6.0, 8.0, 6.0)
			};
			stackPanel.Children.Add(_rawDirBox);
			Button button = new Button
			{
				Content = "选择原图目录",
				Margin = new Thickness(0.0, 4.0, 0.0, 0.0)
			};
			button.Click += delegate
			{
				ChooseSaveDirectory(_rawDirBox, "选择原图保存目录");
			};
			stackPanel.Children.Add(button);
			stackPanel.Children.Add(new TextBlock
			{
				Text = "结果图目录",
				Margin = new Thickness(0.0, 8.0, 0.0, 2.0)
			});
			_resultDirBox = new TextBox
			{
				Padding = new Thickness(8.0, 6.0, 8.0, 6.0)
			};
			stackPanel.Children.Add(_resultDirBox);
			Button button2 = new Button
			{
				Content = "选择结果图目录",
				Margin = new Thickness(0.0, 4.0, 0.0, 0.0)
			};
			button2.Click += delegate
			{
				ChooseSaveDirectory(_resultDirBox, "选择结果图保存目录");
			};
			stackPanel.Children.Add(button2);
			stackPanel.Children.Add(new TextBlock
			{
				Text = "保存配置后自动重启后端。启动时按天检查原图、结果图和事件记录；留存起始日期之前的数据与离线输入图片不清理。超容量仅告警，不提前删除保留期内的数据。",
				TextWrapping = TextWrapping.Wrap,
				Margin = new Thickness(0.0, 6.0, 0.0, 0.0),
				FontSize = 11.0
			});
		}
	}

	private void ChooseSaveDirectory(TextBox target, string title)
	{
		OpenFolderDialog openFolderDialog = new OpenFolderDialog
		{
			Title = title,
			Multiselect = false
		};
		if (openFolderDialog.ShowDialog(this) == true)
		{
			target.Text = openFolderDialog.FolderName;
		}
	}

	private void AddProtocolNotice()
	{
		StackPanel stackPanel = (SettingsPage.Children.OfType<ScrollViewer>().FirstOrDefault()?.Content as Grid)?.Children.OfType<StackPanel>().FirstOrDefault((StackPanel item) => Grid.GetColumn(item) == 2);
		if (stackPanel == null)
		{
			return;
		}
		foreach (TextBlock item in Descendants<TextBlock>(SettingsPage))
		{
			if (item.Text.StartsWith("预览固定folder回放", StringComparison.Ordinal))
			{
				item.Text = "选择folder离线回放或mvs真实相机；保存后重启Python后端生效。";
			}
			else if (item.Text.StartsWith("写入1=Top1", StringComparison.Ordinal))
			{
				item.Text = "写入1=Top1，写入2=Top2；写入即触发。40002返回状态，40003返回方向编码（Top1：0°=1、180°=2；Top2：区域1/2/3；NG=0）。";
			}
		}
		Grid grid = Descendants<Grid>(stackPanel).FirstOrDefault((Grid item) => Descendants<TextBox>(item).Any((TextBox box) => box.Text == "40001") && Descendants<TextBox>(item).Any((TextBox box) => box.Text == "40002"));
		if (grid != null)
		{
			grid.Visibility = Visibility.Collapsed;
		}
		Border element = new Border
		{
			Background = new SolidColorBrush(Color.FromRgb(242, 246, 245)),
			BorderBrush = new SolidColorBrush(Color.FromRgb(205, 218, 215)),
			BorderThickness = new Thickness(1.0),
			Padding = new Thickness(10.0),
			Margin = new Thickness(0.0, 0.0, 0.0, 12.0),
			Child = new TextBlock
			{
				Text = "当前三寄存器合同：40001 配方输入（1=Top1，2=Top2） · 40002 OK/NG状态 · 40003 方向编码（Top1：0°=1、180°=2；Top2：区域1/2/3；NG=0）",
				TextWrapping = TextWrapping.Wrap,
				FontSize = 11.0,
				Foreground = new SolidColorBrush(Color.FromRgb(38, 62, 70))
			}
		};
		stackPanel.Children.Insert(0, element);
	}

	private void AddSystemControls()
	{
		StackPanel stackPanel = (SettingsPage.Children.OfType<ScrollViewer>().FirstOrDefault()?.Content as Grid)?.Children.OfType<StackPanel>().FirstOrDefault((StackPanel item) => Grid.GetColumn(item) == 2);
		if (stackPanel == null)
		{
			return;
		}
		StackPanel stackPanel2 = new StackPanel();
		stackPanel2.Children.Add(new TextBlock
		{
			Text = "系统启动与内存整理",
			Style = (Style)FindResource("SectionTitle")
		});
		_autoStartBox = new CheckBox
		{
			Content = "当前用户登录后自动启动软件",
			Margin = new Thickness(0.0, 10.0, 0.0, 6.0)
		};
		stackPanel2.Children.Add(_autoStartBox);
		_memoryCleanupBox = new CheckBox
		{
			Content = "空闲时定时整理内存",
			Margin = new Thickness(0.0, 6.0, 0.0, 6.0)
		};
		stackPanel2.Children.Add(_memoryCleanupBox);
		Grid grid = new Grid
		{
			Margin = new Thickness(0.0, 4.0, 0.0, 4.0)
		};
		grid.ColumnDefinitions.Add(new ColumnDefinition
		{
			Width = new GridLength(1.0, GridUnitType.Star)
		});
		grid.ColumnDefinitions.Add(new ColumnDefinition
		{
			Width = new GridLength(82.0)
		});
		grid.Children.Add(new TextBlock
		{
			Text = "内存整理间隔（分钟）",
			FontSize = 11.0,
			Foreground = (Brush)FindResource("Muted"),
			VerticalAlignment = VerticalAlignment.Center
		});
		_memoryCleanupIntervalBox = new TextBox
		{
			Height = 28.0,
			FontSize = 12.0,
			TextAlignment = TextAlignment.Center,
			VerticalContentAlignment = VerticalAlignment.Center
		};
		Grid.SetColumn(_memoryCleanupIntervalBox, 1);
		grid.Children.Add(_memoryCleanupIntervalBox);
		stackPanel2.Children.Add(grid);
		stackPanel2.Children.Add(new TextBlock
		{
			Text = "范围5–1440分钟。仅空闲时整理内存，处理中跳过；与照片保留天数无关。",
			Style = (Style)FindResource("HintText"),
			TextWrapping = TextWrapping.Wrap,
			Margin = new Thickness(0.0, 6.0, 0.0, 0.0)
		});
		Button button = new Button
		{
			Content = "卸载工位3软件",
			Margin = new Thickness(0.0, 14.0, 0.0, 0.0),
			Padding = new Thickness(10.0, 7.0, 10.0, 7.0)
		};
		button.Click += UninstallButton_Click;
		stackPanel2.Children.Add(button);
		stackPanel2.Children.Add(new TextBlock
		{
			Text = "卸载会停止当前后端，程序文件移除；data与升级备份目录保留。",
			Style = (Style)FindResource("HintText"),
			TextWrapping = TextWrapping.Wrap,
			Margin = new Thickness(0.0, 6.0, 0.0, 0.0)
		});
		_memoryCleanupBox.Checked += delegate
		{
			if (_memoryCleanupIntervalBox != null)
			{
				_memoryCleanupIntervalBox.IsEnabled = true;
			}
		};
		_memoryCleanupBox.Unchecked += delegate
		{
			if (_memoryCleanupIntervalBox != null)
			{
				_memoryCleanupIntervalBox.IsEnabled = false;
			}
		};
		stackPanel.Children.Add(new Border
		{
			Style = (Style)FindResource("PanelBorder"),
			Padding = new Thickness(16.0),
			Margin = new Thickness(0.0, 0.0, 0.0, 12.0),
			Child = stackPanel2
		});
	}

	private async void UninstallButton_Click(object sender, RoutedEventArgs e)
	{
		if (MessageBox.Show(this, "确定卸载工位3软件吗？程序文件将移除，data与升级备份会保留。", "卸载确认", MessageBoxButton.YesNo, MessageBoxImage.Exclamation) != MessageBoxResult.Yes)
		{
			return;
		}
		string script = System.IO.Path.Combine(_store.SoftwareRoot, "uninstall.ps1");
		if (!File.Exists(script))
		{
			MessageBox.Show(this, "未找到卸载脚本：" + script, "卸载失败", MessageBoxButton.OK, MessageBoxImage.Hand);
			return;
		}
		try
		{
			_closing = true;
			await _backend.StopAsync();
			string text = System.IO.Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.System), "WindowsPowerShell", "v1.0", "powershell.exe");
			if (!File.Exists(text))
			{
				text = "powershell.exe";
			}
			Process.Start(new ProcessStartInfo(text)
			{
				WorkingDirectory = _store.SoftwareRoot,
				UseShellExecute = true,
				ArgumentList = { "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script }
			});
			_allowClose = true;
			Close();
		}
		catch (Exception ex)
		{
			_closing = false;
			MessageBox.Show(this, "启动卸载失败：" + ex.Message, "卸载失败", MessageBoxButton.OK, MessageBoxImage.Hand);
		}
	}

	private void AddAdmissionControls()
	{
		StackPanel stackPanel = (SettingsPage.Children.OfType<ScrollViewer>().FirstOrDefault()?.Content as Grid)?.Children.OfType<StackPanel>().FirstOrDefault((StackPanel item) => Grid.GetColumn(item) == 2);
		if (stackPanel != null)
		{
			StackPanel stackPanel2 = new StackPanel();
			stackPanel2.Children.Add(new TextBlock
			{
				Text = "允许准入类型",
				Style = (Style)FindResource("SectionTitle")
			});
			stackPanel2.Children.Add(new TextBlock
			{
				Text = "勾选的有效识别类型允许输出OK；未勾选类型按混料NG。当前OBB置信度使用对应模型配置，不使用旧版逐类别阈值。",
				Style = (Style)FindResource("HintText"),
				TextWrapping = TextWrapping.Wrap,
				Margin = new Thickness(0.0, 6.0, 0.0, 8.0)
			});
			string[] allowedTypeNames = AllowedTypeNames;
			foreach (string text in allowedTypeNames)
			{
				Grid grid = new Grid
				{
					Margin = new Thickness(0.0, 3.0, 0.0, 3.0)
				};
				grid.ColumnDefinitions.Add(new ColumnDefinition
				{
					Width = new GridLength(150.0)
				});
				grid.ColumnDefinitions.Add(new ColumnDefinition
				{
					Width = new GridLength(1.0, GridUnitType.Star)
				});
				grid.ColumnDefinitions.Add(new ColumnDefinition
				{
					Width = new GridLength(72.0)
				});
				CheckBox checkBox = new CheckBox
				{
					Content = text,
					Tag = text,
					IsChecked = false,
					FontSize = 12.0,
					Padding = new Thickness(4.0, 3.0, 4.0, 3.0)
				};
				Grid.SetColumn(checkBox, 0);
				grid.Children.Add(checkBox);
				TextBlock element = new TextBlock
				{
					Text = "置信度",
					FontSize = 11.0,
					Foreground = (Brush)FindResource("Muted"),
					VerticalAlignment = VerticalAlignment.Center,
					HorizontalAlignment = HorizontalAlignment.Right,
					Margin = new Thickness(0.0, 0.0, 6.0, 0.0)
				};
                element.Visibility = Visibility.Collapsed;
				Grid.SetColumn(element, 1);
				grid.Children.Add(element);
				TextBox textBox = new TextBox
				{
					Width = 68.0,
					Height = 28.0,
					FontSize = 12.0,
					TextAlignment = TextAlignment.Center,
					VerticalContentAlignment = VerticalAlignment.Center,
					ToolTip = text + "的独立模型置信度，范围0到1"
				};
                textBox.Visibility = Visibility.Collapsed;
				Grid.SetColumn(textBox, 2);
				grid.Children.Add(textBox);
				_allowedTypeBoxes[text] = checkBox;
				_confidenceBoxes[text] = textBox;
				stackPanel2.Children.Add(grid);
			}
			stackPanel.Children.Add(new Border
			{
				Style = (Style)FindResource("PanelBorder"),
				Padding = new Thickness(16.0),
				Margin = new Thickness(0.0, 0.0, 0.0, 12.0),
				Child = stackPanel2
			});
		}
	}

	private void AddTop1ZoneControls()
	{
		StackPanel stackPanel = (SettingsPage.Children.OfType<ScrollViewer>().FirstOrDefault()?.Content as Grid)?.Children.OfType<StackPanel>().FirstOrDefault((StackPanel item) => Grid.GetColumn(item) == 2);
		if (stackPanel != null)
		{
			StackPanel stackPanel2 = new StackPanel();
			stackPanel2.Children.Add(new TextBlock
			{
				Text = "Top1送模区域",
				Style = (Style)FindResource("SectionTitle")
			});
			stackPanel2.Children.Add(new TextBlock
			{
				Text = "当前OBB算法以定位圆心为基准，按模型配置确定矩形送模区域并将区域外补黑。旧版偏移和宽高设置不参与当前算法。",
				Style = (Style)FindResource("HintText"),
				TextWrapping = TextWrapping.Wrap,
				Margin = new Thickness(0.0, 6.0, 0.0, 10.0)
			});
            var legacy = new StackPanel { Visibility = Visibility.Collapsed };
            stackPanel2.Children.Add(legacy);
            _top1ZoneDxBox = AddZoneField(legacy, "中心X偏移 / R");
            _top1ZoneDyBox = AddZoneField(legacy, "中心Y偏移 / R");
            _top1ZoneWidthBox = AddZoneField(legacy, "送模宽度 / R");
            _top1ZoneHeightBox = AddZoneField(legacy, "送模高度 / R");
			stackPanel.Children.Add(new Border
			{
				Style = (Style)FindResource("PanelBorder"),
				Padding = new Thickness(16.0),
				Margin = new Thickness(0.0, 0.0, 0.0, 12.0),
				Child = stackPanel2
			});
		}
	}

	private TextBox AddZoneField(Panel parent, string label)
	{
		Grid grid = new Grid
		{
			Margin = new Thickness(0.0, 3.0, 0.0, 3.0)
		};
		grid.ColumnDefinitions.Add(new ColumnDefinition
		{
			Width = new GridLength(1.0, GridUnitType.Star)
		});
		grid.ColumnDefinitions.Add(new ColumnDefinition
		{
			Width = new GridLength(82.0)
		});
		grid.Children.Add(new TextBlock
		{
			Text = label,
			FontSize = 11.0,
			Foreground = (Brush)FindResource("Muted"),
			VerticalAlignment = VerticalAlignment.Center
		});
		TextBox textBox = new TextBox
		{
			Height = 28.0,
			FontSize = 12.0,
			TextAlignment = TextAlignment.Center,
			VerticalContentAlignment = VerticalAlignment.Center
		};
		Grid.SetColumn(textBox, 1);
		grid.Children.Add(textBox);
		parent.Children.Add(grid);
		return textBox;
	}

	private static IEnumerable<T> Descendants<T>(DependencyObject root) where T : DependencyObject
	{
		if (root is T val)
		{
			yield return val;
		}
		for (int index = 0; index < VisualTreeHelper.GetChildrenCount(root); index++)
		{
			foreach (T item in Descendants<T>(VisualTreeHelper.GetChild(root, index)))
			{
				yield return item;
			}
		}
	}

	private PreviewBackend CreateBackend()
	{
		PreviewBackend previewBackend = new PreviewBackend(_store);
		previewBackend.MessageReceived += OnBackendMessage;
		previewBackend.ProcessExited += delegate
		{
			base.Dispatcher.BeginInvoke((Action)delegate
			{
				_serviceReady = false;
				_runtimeReady = false;
				SetBackendButtons(busy: false);
			});
		};
		return previewBackend;
	}

	private void SetTimer()
	{
		DispatcherTimer dispatcherTimer = new DispatcherTimer();
		dispatcherTimer.Interval = TimeSpan.FromSeconds(1L);
		dispatcherTimer.Tick += delegate
		{
			ClockText.Text = $"{DateTime.Now:yyyy-MM-dd HH:mm:ss}  ·  工位3 · WPF + .NET";
		};
		dispatcherTimer.Start();
	}

	private void ConfigureMemoryCleanupTimer(bool enabled, int intervalMinutes)
	{
		_memoryCleanupTimer?.Stop();
		if (_memoryCleanupTimer == null)
		{
			_memoryCleanupTimer = new DispatcherTimer();
		}
		_memoryCleanupTimer.Tick -= MemoryCleanupTimer_Tick;
		_memoryCleanupTimer.Tick += MemoryCleanupTimer_Tick;
		_memoryCleanupTimer.Interval = TimeSpan.FromMinutes(intervalMinutes);
		_memoryCleanupPending = false;
		_nextMemoryCleanup = DateTime.Now.AddMinutes(intervalMinutes);
		if (enabled)
		{
			_memoryCleanupTimer.Start();
		}
	}

	private void MemoryCleanupTimer_Tick(object? sender, EventArgs e)
	{
		_nextMemoryCleanup = DateTime.Now.Add(_memoryCleanupTimer?.Interval ?? TimeSpan.FromMinutes(30L));
		if (_memoryCleanupPending)
		{
			AddDiagnostic("INFO", $"内存整理跳过：上一轮请求尚未返回；下次计划{_nextMemoryCleanup:HH:mm}。", isError: false);
			return;
		}
		if (!_backend.IsRunning || !_serviceReady || !_runtimeReady || _batchActive || _backendTransition)
		{
			AddDiagnostic("INFO", $"内存整理跳过：检测运行时当前非空闲READY；下次计划{_nextMemoryCleanup:HH:mm}。", isError: false);
			return;
		}
		try
		{
			_memoryCleanupPending = true;
			_lastMemoryCleanupResult = null;
			_backend.Send("cleanup_memory");
		}
		catch (Exception ex)
		{
			_memoryCleanupPending = false;
			AddDiagnostic("WARN", "内存整理请求发送失败：" + ex.Message, isError: true);
			return;
		}
		try
		{
			_lastMemoryCleanupResult = SystemIntegration.CleanupCurrentProcessMemory();
		}
		catch (Exception ex2)
		{
			AddDiagnostic("WARN", "WPF内存整理未完成：" + ex2.Message, isError: true);
		}
	}

	private void LoadSettings(bool applyDefaultRecipe = true)
	{
		PreviewSettings previewSettings = _store.Load();
		_loadingSettings = true;
		try
		{
			if (applyDefaultRecipe)
			{
				_activeRecipe = previewSettings.DefaultRecipe;
				Top1Radio.IsChecked = _activeRecipe == 1;
				Top2Radio.IsChecked = _activeRecipe == 2;
				CurrentRecipeText.Text = "当前配方：" + RecipeLabel(_activeRecipe);
				UpdateSoftTriggerLabel(_activeRecipe);
			}
			SerialBox.Text = previewSettings.CameraSerial;
			SourceModeBox.SelectedIndex = (previewSettings.SourceMode.Equals("mvs", StringComparison.OrdinalIgnoreCase) ? 1 : 0);
			MvsDirBox.Text = previewSettings.MvsImportDir;
			ExposureBox.Text = previewSettings.ExposureUs.ToString("0.###");
			GainBox.Text = previewSettings.Gain.ToString("0.###");
			ConfidenceBox.Text = previewSettings.Confidence.ToString("0.###");
			string[] allowedTypeNames = AllowedTypeNames;
			foreach (string text in allowedTypeNames)
			{
				_allowedTypeBoxes[text].IsChecked = previewSettings.AllowedTypes.Contains<string>(text, StringComparer.Ordinal);
				_confidenceBoxes[text].Text = (previewSettings.ClassConfidence.TryGetValue(text, out var value) ? value.ToString("0.###") : "0.500");
			}
			_top1ZoneDxBox.Text = previewSettings.Top1ZoneDxRatio.ToString("0.###");
			_top1ZoneDyBox.Text = previewSettings.Top1ZoneDyRatio.ToString("0.###");
			_top1ZoneWidthBox.Text = previewSettings.Top1ZoneWidthRatio.ToString("0.###");
			_top1ZoneHeightBox.Text = previewSettings.Top1ZoneHeightRatio.ToString("0.###");
			_retentionDaysBox.Text = previewSettings.RetentionDays.ToString();
			_retentionMaxGbBox.Text = previewSettings.RetentionMaxGb.ToString("0.##");
			_rawDirBox.Text = previewSettings.RawDir;
			_resultDirBox.Text = previewSettings.ResultDir;
			_autoStartBox.IsChecked = SystemIntegration.IsAutoStartEnabled();
			DesktopPreferences desktopPreferences = SystemIntegration.LoadPreferences(_store.DataRoot);
			_memoryCleanupBox.IsChecked = desktopPreferences.MemoryCleanupEnabled;
			_memoryCleanupIntervalBox.Text = desktopPreferences.MemoryCleanupIntervalMinutes.ToString();
			_memoryCleanupIntervalBox.IsEnabled = desktopPreferences.MemoryCleanupEnabled;
			ConfigureMemoryCleanupTimer(desktopPreferences.MemoryCleanupEnabled, desktopPreferences.MemoryCleanupIntervalMinutes);
			PlcHostBox.Text = previewSettings.PlcHost;
			PlcPortBox.Text = previewSettings.PlcPort.ToString();
			UnitIdBox.Text = previewSettings.UnitId.ToString();
			ReplayDirBox.Text = previewSettings.ReplayDir;
			ModelPathBox.Text = "Top1：s1_text_obb4.onnx / Top2：s3_text_obb.onnx";
            ModelPathBox.ToolTip = System.IO.Path.Combine(_store.SoftwareRoot, "models");
			SettingsPathText.Text = "运行副本：" + _store.ConfigPath + "；保存配置后自动重启后端。";
			foreach (TextBlock item in Descendants<TextBlock>(SettingsPage))
			{
				if (item.Text.StartsWith("当前三寄存器合同：", StringComparison.Ordinal))
				{
					item.Text = $"当前三寄存器合同：{PlcAddressLabel(previewSettings.RecipeAddress)} 配方输入（1=Top1，2=Top2） · {PlcAddressLabel(previewSettings.ResultAddress)} OK/NG状态 · {PlcAddressLabel(previewSettings.AngleAddress)} 方向编码（Top1：0°=1、180°=2；Top2：区域1/2/3；NG=0）";
				}
			}
		}
		finally
		{
			_loadingSettings = false;
		}
	}

	private void LoadHistory()
	{
		_history.Clear();
		_filteredHistory.Clear();
		_resultImages.Clear();
		HistoryGrid.ItemsSource = _filteredHistory;
		List<JsonObject> list = ReadHistoryRecords();
		foreach (JsonObject item in list)
		{
			_history.Add(HistoryRow.FromJson(item));
		}
		foreach (JsonObject item2 in Enumerable.Reverse(SelectRecentResultRecords(list)))
		{
			HistoryRow historyRow = HistoryRow.FromJson(item2);
			string text = item2["debug_path"]?.GetValue<string>();
			if (!string.IsNullOrWhiteSpace(text) && File.Exists(text))
			{
				AddResultImage(text, historyRow.Source, historyRow.Decision, historyRow.Angle, item2);
			}
		}
		ApplyHistoryFilter();
		ImageHistoryCount.Text = $"{_resultImages.Count} 张";
	}

	private static List<JsonObject> SelectRecentResultRecords(List<JsonObject> records)
	{
		List<JsonObject> list = records.Where(IsTodayRecord).Take(20).ToList();
		if (list.Count <= 0)
		{
			return records.Take(20).ToList();
		}
		return list;
	}

	private static bool IsTodayRecord(JsonObject data)
	{
		if (DateTimeOffset.TryParse(data["created_at"]?.GetValue<string>(), out var result))
		{
			return result.LocalDateTime.Date == DateTime.Today;
		}
		return false;
	}

	private List<JsonObject> ReadHistoryRecords()
	{
		List<JsonObject> list = new List<JsonObject>();
		string logDirectory = _store.LogDirectory;
		if (!Directory.Exists(logDirectory))
		{
			return list;
		}
		foreach (string item in Directory.EnumerateFiles(logDirectory, "events-*.jsonl").OrderByDescending(File.GetLastWriteTimeUtc))
		{
			foreach (string item2 in File.ReadLines(item).Reverse())
			{
				try
				{
					if (JsonNode.Parse(item2) is JsonObject jsonObject && jsonObject["type"]?.GetValue<string>() == "result")
					{
						list.Add(jsonObject);
					}
				}
				catch (JsonException)
				{
				}
				if (list.Count >= 100)
				{
					return list;
				}
			}
		}
		return list;
	}

	private void OnBackendMessage(JsonObject message)
	{
		base.Dispatcher.BeginInvoke((Action)delegate
		{
			HandleBackendMessage(message);
		});
	}

	private void HandleBackendMessage(JsonObject message)
	{
		string text = message["event"]?.GetValue<string>() ?? "";
		if (text == null)
		{
			return;
		}
		switch (text.Length)
		{
		case 14:
		{
			switch (text[8])
			{
			default:
				return;
			case 'e':
				break;
			case 'r':
			{
				if (!(text == "command_result"))
				{
					return;
				}
				string text2 = message["action"]?.GetValue<string>();
				bool flag;
				switch (text2)
				{
				case "start":
				{
					bool flag2 = message["accepted"]?.GetValue<bool>() ?? false;
					if (flag2 && message["status"]?.GetValue<string>() == "ready")
					{
						_runtimeReady = true;
						RunOnceButton.IsEnabled = _runningSourceMode == "folder";
						SoftTriggerButton.IsEnabled = true;
						BatchDetectButton.IsEnabled = _runningSourceMode == "folder";
						Top1Radio.IsEnabled = true;
						Top2Radio.IsEnabled = true;
						RuntimeState.Text = ReadyStateLabel();
						FooterText.Text = ((_runningSourceMode == "folder") ? ("运行状态：" + SourceModeLabel() + "已就绪 · 离线回放不设算法超时，显示完整处理耗时") : ("运行状态：" + SourceModeLabel() + "已就绪 · Modbus状态请查看运行日志"));
						_startupWatchdog?.Stop();
						AddDiagnostic("INFO", (_runningSourceMode == "folder") ? "ONNX模型已加载，离线回放已就绪；选图检测将显示完整处理耗时。" : ("ONNX模型已加载，" + SourceModeLabel() + "已就绪。"), isError: false);
					}
					else if (!flag2)
					{
						_runtimeReady = false;
						RunOnceButton.IsEnabled = false;
						SoftTriggerButton.IsEnabled = false;
						RuntimeState.Text = "错误";
						_startupWatchdog?.Stop();
						AddDiagnostic("ERROR", message["message"]?.GetValue<string>() ?? "离线运行时启动失败。", isError: true);
					}
					return;
				}
				case "stop":
					AddDiagnostic("INFO", message["message"]?.GetValue<string>() ?? "停止请求已处理。", isError: false);
					return;
				case "trigger":
				case "trigger_image":
					flag = true;
					break;
				default:
					flag = false;
					break;
				}
				if (flag)
				{
					bool flag3 = message["accepted"]?.GetValue<bool>() ?? false;
					QueueState.Text = (flag3 ? "处理中" : "未受理");
					if (!flag3)
					{
						AddDiagnostic("WARN", message["message"]?.GetValue<string>() ?? "后端当前未就绪，检测请求未受理。", isError: true);
					}
				}
				else if (text2 == "soft_trigger")
				{
					bool flag4 = message["accepted"]?.GetValue<bool>() ?? false;
					int value = message["recipe"]?.GetValue<int>() ?? _activeRecipe;
					QueueState.Text = (flag4 ? "处理中" : "未受理");
					ActionFeedbackText.Text = (flag4 ? $"已受理：本机等效 40001={value}，{((_runningSourceMode == "mvs") ? "相机软件触发" : "离线回放下一张图片")}。" : (message["message"]?.GetValue<string>() ?? "软触发未受理。"));
					if (!flag4)
					{
						SoftTriggerButton.IsEnabled = IsReadyState() && !_batchActive;
						AddDiagnostic("WARN", ActionFeedbackText.Text, isError: true);
					}
					else
					{
						AddDiagnostic("INFO", ActionFeedbackText.Text, isError: false);
					}
				}
				else if (text2 == "cleanup_memory")
				{
					_memoryCleanupPending = false;
					JsonNode? jsonNode2 = message["accepted"];
					if (jsonNode2 == null || !jsonNode2.GetValue<bool>())
					{
						AddDiagnostic("INFO", message["message"]?.GetValue<string>() ?? "内存整理已跳过：运行时当前非空闲READY。", isError: false);
						return;
					}
					int value2 = message["collected"]?.GetValue<int>() ?? 0;
					bool flag5 = message["working_set_trimmed"]?.GetValue<bool>() ?? false;
					MemoryCleanupResult lastMemoryCleanupResult = _lastMemoryCleanupResult;
					AddDiagnostic("INFO", $"空闲内存整理完成：Python回收{value2}个对象、工作集{(flag5 ? "已整理" : "未整理")}；WPF托管回收{lastMemoryCleanupResult?.ManagedCollections ?? 0}轮、工作集{(((object)lastMemoryCleanupResult != null && lastMemoryCleanupResult.WorkingSetTrimmed) ? "已整理" : "未整理")}。", isError: false);
					_lastMemoryCleanupResult = null;
				}
				return;
			}
			case 's':
				if (text == "command_status" && message["action"]?.GetValue<string>() == "start")
				{
					RuntimeState.Text = "加载ONNX中";
					FooterText.Text = "运行状态：正在初始化Python运行时 · " + SourceModeLabel();
					AddDiagnostic("INFO", message["message"]?.GetValue<string>() ?? "正在初始化离线运行时。", isError: false);
				}
				return;
			}
			if (!(text == "process_exited"))
			{
				break;
			}
			if (message["exit_code"] is JsonValue jsonValue && jsonValue.TryGetValue<int>(out var value3) && value3 != 0)
			{
				AddDiagnostic("ERROR", $"Python服务进程已退出，退出码={value3}；请打开运行日志查看启动阶段错误。", isError: true);
			}
			goto IL_0230;
		}
		case 15:
			switch (text[0])
			{
			default:
				return;
			case 's':
				break;
			case 'r':
				if (text == "recipe_selected")
				{
					JsonNode? jsonNode = message["accepted"];
					if (jsonNode != null && jsonNode.GetValue<bool>())
					{
						int recipe = message["recipe"]?.GetValue<int>() ?? 1;
						CurrentRecipeText.Text = "当前配方：" + RecipeLabel(recipe) + "（后端已确认）";
						AddDiagnostic("INFO", "离线预览配方已切换为" + RecipeLabel(recipe) + "。", isError: false);
					}
				}
				return;
			}
			if (!(text == "service_stopped"))
			{
				break;
			}
			goto IL_0230;
		case 13:
			if (text == "service_ready")
			{
				_serviceReady = true;
				_runtimeReady = false;
				string text3 = ((_runningSourceMode == "mvs") ? "相机" : "离线");
				SetBackendState(connected: true, "Python：服务已连接（" + text3 + "）");
				SetBackendButtons(busy: false);
				AddDiagnostic("INFO", "Python服务已连接，输入模式=" + SourceModeLabel() + "；Modbus状态请查看运行日志。", isError: false);
				_backend.Send("start");
			}
			break;
		case 7:
			if (text == "runtime" && message["data"] is JsonObject eventData)
			{
				HandleRuntimeEvent(eventData);
			}
			break;
		case 18:
			if (text == "camera_enumeration")
			{
				HandleCameraEnumeration(message);
			}
			break;
		case 5:
			if (text == "error")
			{
				AddDiagnostic("ERROR", message["message"]?.GetValue<string>() ?? "Python服务错误", isError: true);
			}
			break;
		case 6:
			{
				if (text == "stderr")
				{
					AddDiagnostic("WARN", message["message"]?.GetValue<string>() ?? "Python服务输出异常", isError: true);
				}
				break;
			}
			IL_0230:
			_serviceReady = false;
			_runtimeReady = false;
			_memoryCleanupPending = false;
			PlcState.Text = "未监听";
			CameraState.Text = "未连接";
			SetBackendState(connected: false, "Python：未连接");
			RuntimeState.Text = "已停止";
			Top1Radio.IsEnabled = false;
			Top2Radio.IsEnabled = false;
			break;
		}
	}

	private void HandleRuntimeEvent(JsonObject eventData)
	{
		switch (eventData["type"]?.GetValue<string>() ?? "")
		{
		case "state":
		{
			string text4 = eventData["state"]?.GetValue<string>() ?? "";
			_runtimeReady = text4 == "READY";
			RuntimeState.Text = TranslateState(text4);
			QueueState.Text = ((text4 == "PROCESSING") ? "处理中" : "空闲");
			Top1Radio.IsEnabled = text4 == "READY" && !_batchActive;
			Top2Radio.IsEnabled = text4 == "READY" && !_batchActive;
			BatchDetectButton.IsEnabled = text4 == "READY" && !_batchActive && _runningSourceMode == "folder";
			RunOnceButton.IsEnabled = text4 == "READY" && !_batchActive && _runningSourceMode == "folder";
			SoftTriggerButton.IsEnabled = text4 == "READY" && !_batchActive;
			FooterText.Text = "运行状态：Python后端" + TranslateState(text4) + " · " + SourceModeLabel();
			switch (text4)
			{
			case "READY":
				_startupWatchdog?.Stop();
				if (_batchActive && _batchFiles.Count > 0)
				{
					SendNextBatchImage();
				}
				else if (_batchActive && _batchCompleted >= _batchTotal)
				{
					FinishBatch();
				}
				else
				{
					AddDiagnostic("INFO", "ONNX模型已加载，" + SourceModeLabel() + "已就绪。", isError: false);
				}
				break;
			case "ERROR":
				RunOnceButton.IsEnabled = false;
				SoftTriggerButton.IsEnabled = false;
				Top1Radio.IsEnabled = false;
				Top2Radio.IsEnabled = false;
				_startupWatchdog?.Stop();
				AddDiagnostic("ERROR", "运行时初始化失败，请查看设备诊断中的具体原因。", isError: true);
				break;
			case "STOPPED":
				Top1Radio.IsEnabled = false;
				Top2Radio.IsEnabled = false;
				SoftTriggerButton.IsEnabled = false;
				break;
			}
			break;
		}
		case "recipe":
		{
			int num = (_activeRecipe = eventData["recipe"]?.GetValue<int>() ?? 1);
			Top1Radio.IsChecked = num == 1;
			Top2Radio.IsChecked = num == 2;
			CurrentRecipeText.Text = "当前配方：" + RecipeLabel(num);
			ResultRecipe.Text = RecipeLabel(num);
			UpdateSoftTriggerLabel(num);
			break;
		}
		case "result":
		{
			_currentResultImage = eventData["debug_path"]?.GetValue<string>();
			ApplyResult(eventData);
			if (_runningSourceMode == "folder" && eventData["elapsed_ms"] is JsonValue jsonValue && jsonValue.TryGetValue<double>(out var value))
			{
				AddDiagnostic("INFO", $"离线回放本次完整处理耗时：{value:0.0} ms。", isError: false);
			}
			break;
		}
		case "modbus":
		{
			string text = eventData["event"]?.GetValue<string>() ?? "";
			string text2 = eventData["client_host"]?.GetValue<string>() ?? "未知客户端";
			string text3 = eventData["client_port"]?.ToString() ?? "";
			if (text == "connected")
			{
				PlcState.Text = "已连接：" + text2 + ":" + text3;
				AddDiagnostic("INFO", eventData["message"]?.GetValue<string>() ?? ("Modbus客户端已连接：" + text2 + ":" + text3), isError: false);
			}
			else if (text == "disconnected")
			{
				PlcState.Text = "已监听（客户端已断开：" + text2 + "）";
				AddDiagnostic("WARN", eventData["message"]?.GetValue<string>() ?? ("Modbus客户端已断开：" + text2 + ":" + text3), isError: true);
			}
			else
			{
				AddDiagnostic("ERROR", eventData["message"]?.GetValue<string>() ?? "Modbus通讯异常", isError: true);
			}
			break;
		}
		}
		if (eventData["message"] is JsonValue jsonValue2)
		{
			string value2 = jsonValue2.GetValue<string>();
			if (value2.StartsWith("Modbus已监听", StringComparison.Ordinal))
			{
				PlcState.Text = "已监听（客户端状态未知）";
			}
			if (value2.StartsWith("相机已连接", StringComparison.Ordinal))
			{
				CameraState.Text = "已连接";
			}
			if (value2.StartsWith("离线回放：现场IP不可用", StringComparison.Ordinal))
                PlcState.Text = "未启动（离线无现场IP）";
            LastEvent.Text = value2;
            bool warning = eventData["type"]?.GetValue<string>() == "warning";
            AddDiagnostic(warning ? "WARN" : "EVENT", value2, isError: warning);
		}
	}

	private void ApplyResult(JsonObject data, bool addHistory = true)
	{
		bool flag = data["ok"]?.GetValue<bool>() ?? false;
		string text = (flag ? "OK" : "NG");
		string text2 = RecipeLabel(data["recipe"]?.GetValue<string>() ?? "top1");
		string text3 = data["class_name"]?.GetValue<string>() ?? "—";
		string text4 = data["angle"]?.ToString() ?? "";
		string text5 = FormatNgReason(data, text3);
		double num = data["elapsed_ms"]?.GetValue<double>() ?? 0.0;
		int value = data["request_id"]?.GetValue<int>() ?? 0;
		ResultBadge.Text = text;
		ResultBadge.Foreground = new SolidColorBrush((Color)ColorConverter.ConvertFromString(flag ? "#18794E" : "#B42318"));
		ResultBadgeBorder.Background = new SolidColorBrush((Color)ColorConverter.ConvertFromString(flag ? "#E5F4EB" : "#FDE8E7"));
		ResultNgReason.Text = (string.IsNullOrWhiteSpace(text5) ? "" : ("NG原因：" + text5));
		ResultNgReason.Visibility = Visibility.Visible;
		ResultAngle.Text = (string.IsNullOrWhiteSpace(text4) ? "—" : (text4 + "°"));
		ResultAngle.Foreground = new SolidColorBrush((Color)ColorConverter.ConvertFromString(flag ? "#18794E" : "#B42318"));
		ResultRecipe.Text = text2;
		ResultClass.Text = text3;
		ResultSupport.Text = data["circle_support"]?.ToString() ?? data["circle"]?["support"]?.ToString() ?? "—";
		ResultElapsed.Text = $"{num / 1000.0:0.00} s";
		ResultRequest.Text = $"#{value:000000}";
		ResultReason.Text = data["reason"]?.GetValue<string>() ?? "—";
		string text6 = FormatVoteSummary(data);
		ResultVoteSummary.Text = text6;
		ResultVoteBorder.Visibility = Visibility.Visible;
		ResultVoteBorder.Opacity = ((!string.IsNullOrWhiteSpace(text6)) ? 1 : 0);
		ResultSource.Text = (addHistory ? ("来源：" + SourceModeLabel()) : "来源：历史检测记录");
		if (addHistory)
		{
			QueueState.Text = "空闲";
		}
		ImageSubtitle.Text = System.IO.Path.GetFileName(data["source"]?.GetValue<string>() ?? "样图") + " · Python结果";
		string text7 = data["debug_path"]?.GetValue<string>();
		if (!string.IsNullOrWhiteSpace(text7) && File.Exists(text7))
		{
			PreviewImage.Source = LoadFrozenBitmap(text7);
			RefreshImageViewport();
			ImageSubtitle.Text = System.IO.Path.GetFileName(data["source"]?.GetValue<string>() ?? "样图") + " · 算法叠加结果";
		}
		if (addHistory)
		{
			LastEvent.Text = text + " · " + text3;
		}
		HistoryRow historyRow = HistoryRow.FromJson(data);
		if (addHistory)
		{
			_history.Insert(0, historyRow);
			while (_history.Count > 100)
			{
				_history.RemoveAt(_history.Count - 1);
			}
		}
		if (addHistory && data["timings_ms"] is JsonObject source)
		{
			Dictionary<string, string> labels = new Dictionary<string, string>
			{
				["image_decode"] = "读图",
				["circle_fit"] = "圆定位",
				["center_crop"] = "中心裁图",
				["roi_warp"] = "三框变换",
				["onnx_preprocess"] = "模型预处理",
				["onnx_forward"] = "模型前向",
				["onnx_postprocess"] = "模型后处理",
				["onnx_predict"] = "三框推理",
				["candidate_map"] = "候选映射",
				["decision"] = "判定",
				["overlay_save"] = "结果图",
				["adapter_overlay"] = "配方叠加",
				["adapter_total"] = "适配器总计"
			};
			string value2 = string.Join(" · ", source.Select<KeyValuePair<string, JsonNode>, string>((KeyValuePair<string, JsonNode> pair) => $"{labels.GetValueOrDefault(pair.Key, pair.Key)} {pair.Value} ms"));
			AddDiagnostic("INFO", $"单张耗时 {num:0} ms：{value2}", isError: false);
		}
		string text8 = data["debug_path"]?.GetValue<string>();
		if (!string.IsNullOrWhiteSpace(text8) && addHistory)
		{
			AddResultImage(text8, historyRow.Source, text, historyRow.Angle, data);
		}
		if (addHistory)
		{
			ApplyHistoryFilter();
		}
		if (addHistory)
		{
			AddDiagnostic(flag ? "INFO" : "ERROR", $"检测结果：{text} · {text2} · {text3} · 原因：{data["reason"]?.GetValue<string>() ?? "—"}", !flag);
		}
		if (addHistory && _batchActive)
		{
			_batchCompleted++;
			QueueState.Text = $"批量检测 {_batchCompleted}/{_batchTotal}";
		}
	}

	private static string FormatNgReason(JsonObject data, string className)
	{
		JsonNode? jsonNode = data["ok"];
		if (jsonNode != null && jsonNode.GetValue<bool>())
		{
			return "";
		}
		string text = data["reason"]?.ToString() ?? "";
		if (text.Contains("内圆定位异常", StringComparison.Ordinal))
		{
			return text;
		}
		if (text.Contains("当前配方", StringComparison.Ordinal) || text.Contains("不匹配", StringComparison.Ordinal))
		{
			return "混料（配方与识别物料不一致）";
		}
		bool flag;
		switch (className)
		{
		case "top1大L":
		case "top1大R":
		case "top1小L":
		case "top1小R":
			flag = true;
			break;
		default:
			flag = false;
			break;
		}
		if (flag)
		{
			return "混料（识别到" + className.Substring(4, className.Length - 4) + "）";
		}
		if (className.Equals("top2", StringComparison.OrdinalIgnoreCase))
		{
			return "";
		}
		if (text.Contains("未检出", StringComparison.Ordinal))
		{
			return "未检出目标";
		}
		if (text.Contains("不是允许的top1小r", StringComparison.OrdinalIgnoreCase))
		{
			return "混料（不是目标小R）";
		}
		if (text.Contains("容差内", StringComparison.Ordinal))
		{
			return "特征位于判定边界，无法确认";
		}
		if (!string.IsNullOrWhiteSpace(text))
		{
			return text;
		}
		return "未通过判定";
	}

	private static BitmapImage LoadFrozenBitmap(string path)
	{
		BitmapImage bitmapImage = new BitmapImage();
		bitmapImage.BeginInit();
		bitmapImage.UriSource = new Uri(System.IO.Path.GetFullPath(path));
		bitmapImage.CacheOption = BitmapCacheOption.OnLoad;
		bitmapImage.EndInit();
		bitmapImage.Freeze();
		return bitmapImage;
	}

	private static string FormatVoteSummary(JsonObject data)
	{
		if (!(data["candidate_central_count_by_sector"] is JsonObject node) || !(data["candidate_count_by_sector"] is JsonObject node2))
		{
			return "";
		}
		JsonObject jsonObject = data["candidate_vote_score_by_sector"] as JsonObject;
		JsonObject jsonObject2 = data["candidate_confidence_sum_by_sector"] as JsonObject;
		JsonObject jsonObject3 = jsonObject ?? jsonObject2;
		if (jsonObject3 == null)
		{
			return "";
		}
		Dictionary<int, int> dictionary = new Dictionary<int, int>();
		Dictionary<int, double> dictionary2 = new Dictionary<int, double>();
		for (int i = 1; i <= 3; i++)
		{
			dictionary[i] = ReadInt(node, i.ToString());
			dictionary2[i] = ReadDouble(jsonObject3, i.ToString());
		}
		double num = dictionary2.Values.DefaultIfEmpty(0.0).Max();
		int result;
		int num2 = (int.TryParse(data["final_sector"]?.ToString(), out result) ? result : 0);
		int num3 = dictionary.Values.OrderByDescending((int result2) => result2).Skip(1).FirstOrDefault();
		double num4 = dictionary2.Values.OrderByDescending((double result2) => result2).Skip(1).FirstOrDefault();
		JsonObject jsonObject4 = data["candidate_structure_score_by_sector"] as JsonObject;
		double value = data["structure_weight"]?.GetValue<double>() ?? 0.0;
		List<string> list = new List<string> { (jsonObject == null) ? "三区域投票：中部候选数/全部候选数 · 置信度和 · 距最高差" : $"三区域投票：中部候选数/全部候选数 · 综合值 · 距最高差（置信度和＋{value:0.###}×结构覆盖率）" };
		for (int num5 = 1; num5 <= 3; num5++)
		{
			string value2 = ((jsonObject4 == null) ? $"{dictionary2[num5]:0.000}" : $"{dictionary2[num5]:0.000}（结构{ReadDouble(jsonObject4, num5.ToString()):0.000}）");
			list.Add($"区域{num5}：{dictionary[num5]}/{ReadInt(node2, num5.ToString())} · {value2} · {num - dictionary2[num5]:0.000}");
		}
		if (num2 >= 1 && num2 <= 3)
		{
			list.Add($"最终区域：{num2}；中部票数差 {dictionary[num2] - num3}，综合分差 {dictionary2[num2] - num4:0.000}");
		}
		else
		{
			list.Add("最终区域：未命中");
		}
		return string.Join("\n", list);
		static double ReadDouble(JsonObject jsonObject5, string key)
		{
			return jsonObject5[key]?.GetValue<double>() ?? 0.0;
		}
		static int ReadInt(JsonObject jsonObject5, string key)
		{
			return jsonObject5[key]?.GetValue<int>() ?? 0;
		}
	}

	private void HandleCameraEnumeration(JsonObject message)
	{
		if (message["devices"] is JsonArray { Count: not 0 } jsonArray)
		{
			JsonObject jsonObject = jsonArray[0].AsObject();
			string text = jsonObject["serial"]?.GetValue<string>() ?? "";
			SerialBox.Text = text;
			CameraState.Text = $"已发现 {jsonArray.Count} 台";
			CameraDiagnosticText.Text = $"序列号：{text}\n型号：{jsonObject["model"]}\nIP：{jsonObject["ip"]}";
			AddDiagnostic("INFO", $"MVS发现{jsonArray.Count}台相机，已填入序列号{text}。", isError: false);
		}
		else
		{
			CameraState.Text = "未枚举到";
			CameraDiagnosticText.Text = "未枚举到GigE相机：请检查MVS运行库、网卡IP和相机网线。";
			AddDiagnostic("WARN", "MVS枚举结果为0台相机。", isError: true);
		}
	}

	private string TranslateState(string state)
	{
		return state switch
		{
			"READY" => ReadyStateLabel(), 
			"STARTING" => "启动中", 
			"PROCESSING" => "检测中", 
			"STOPPING" => "停止中", 
			"ERROR" => "错误", 
			"STOPPED" => "已停止", 
			_ => state, 
		};
	}

	private string ReadyStateLabel()
	{
		if (!(_runningSourceMode == "mvs"))
		{
			return "已就绪（离线）";
		}
		return "已就绪（相机）";
	}

	private bool IsReadyState()
	{
		string text = RuntimeState.Text;
		if (text == "已就绪（离线）" || text == "已就绪（相机）")
		{
			return true;
		}
		return false;
	}

	private void SetBackendState(bool connected, string text)
	{
		BackendBadge.Text = (connected ? "后端服务已连接" : "后端服务未启动");
		BackendBadge.Foreground = new SolidColorBrush((Color)ColorConverter.ConvertFromString(connected ? "#B8E4D0" : "#F7D9AE"));
		BackendDot.Fill = new SolidColorBrush((Color)ColorConverter.ConvertFromString(connected ? "#3AC28A" : "#F2B15C"));
		BackendStatusText.Text = text;
		BackendStatusText.Foreground = (connected ? ((Brush)FindResource("Green")) : ((Brush)FindResource("Amber")));
		PythonState.Text = (connected ? ("已连接（" + SourceModeLabel() + "）") : "未连接");
	}

	private async void StartBackend_Click(object sender, RoutedEventArgs e)
	{
		if (_backendTransition || _backend.IsRunning)
		{
			return;
		}
		try
		{
			LoadSettings();
			_store.Save(_store.Load());
			_runningSourceMode = _store.Load().SourceMode;
			UpdateRunningModeControls();
		}
		catch (Exception ex)
		{
			AddDiagnostic("ERROR", "读取配置失败：" + ex.Message, isError: true);
			return;
		}
		if (SourceModeBox.SelectedIndex == 1 && string.IsNullOrWhiteSpace(SerialBox.Text))
		{
			AddDiagnostic("WARN", "MVS模式尚未绑定相机；请先枚举相机并选择序列号，再保存配置。", isError: true);
			CameraDiagnosticText.Text = "请先枚举并选择相机序列号。";
			return;
		}
		SetBackendButtons(busy: true);
		Top1Radio.IsEnabled = false;
		Top2Radio.IsEnabled = false;
		RuntimeState.Text = "启动中";
		AddDiagnostic("INFO", "正在启动隔离Python预览服务。", isError: false);
		try
		{
			_backendStartTask = Task.Run((Action)_backend.Start);
			await _backendStartTask;
			if (_closing)
			{
				return;
			}
			_startupWatchdog?.Stop();
			_startupWatchdog = new DispatcherTimer
			{
				Interval = TimeSpan.FromSeconds(90L)
			};
			_startupWatchdog.Tick += delegate
			{
				_startupWatchdog.Stop();
				bool flag = _backend.IsRunning;
				if (flag)
				{
					string text = RuntimeState.Text;
					bool flag2 = ((text == "启动中" || text == "加载ONNX中") ? true : false);
					flag = flag2;
				}
				if (flag)
				{
					AddDiagnostic("WARN", "模型初始化已超过90秒，Python进程仍存活；请查看设备诊断，或点停止后检查模型/依赖。", isError: true);
				}
			};
			_startupWatchdog.Start();
		}
		catch (Exception ex2)
		{
			if (!_closing)
			{
				AddDiagnostic("ERROR", ex2.Message, isError: true);
				SetBackendButtons(busy: false);
			}
		}
		finally
		{
			_backendStartTask = null;
		}
	}

	private async void StopBackend_Click(object sender, RoutedEventArgs e)
	{
		if (_backendTransition)
		{
			return;
		}
		_batchFiles.Clear();
		_batchActive = false;
		SetBackendButtons(busy: true);
		RuntimeState.Text = "停止中";
		QueueState.Text = "空闲";
		_startupWatchdog?.Stop();
		try
		{
			await _backend.StopAsync();
			RuntimeState.Text = "已停止";
			SetBackendState(connected: false, "Python：未连接");
			AddDiagnostic("INFO", "Python预览服务已停止。", isError: false);
			_backend = CreateBackend();
		}
		catch (Exception ex)
		{
			AddDiagnostic("ERROR", "停止Python服务失败：" + ex.Message, isError: true);
		}
		finally
		{
			SetBackendButtons(busy: false);
		}
	}

	private async Task RestartBackendAfterConfigSaveAsync()
	{
		SetBackendButtons(busy: true);
		RuntimeState.Text = "重启中";
		QueueState.Text = "空闲";
		_startupWatchdog?.Stop();
		try
		{
			await _backend.StopAsync();
			_backend = CreateBackend();
			_serviceReady = false;
			_runtimeReady = false;
			RuntimeState.Text = "启动中";
			AddDiagnostic("INFO", "配置已保存，正在重启Python后端使新参数立即生效。", isError: false);
			_backendStartTask = Task.Run((Action)_backend.Start);
			await _backendStartTask;
			_startupWatchdog = new DispatcherTimer
			{
				Interval = TimeSpan.FromSeconds(90L)
			};
			_startupWatchdog.Tick += delegate
			{
				_startupWatchdog.Stop();
				bool flag = _backend.IsRunning;
				if (flag)
				{
					string text = RuntimeState.Text;
					bool flag2 = ((text == "启动中" || text == "加载ONNX中") ? true : false);
					flag = flag2;
				}
				if (flag)
				{
					AddDiagnostic("WARN", "模型初始化已超过90秒，Python进程仍存活；请查看设备诊断，或点停止后检查模型/依赖。", isError: true);
				}
			};
			_startupWatchdog.Start();
		}
		finally
		{
			_backendStartTask = null;
			SetBackendButtons(busy: false);
		}
	}

	private void Trigger_Click(object sender, RoutedEventArgs e)
	{
		try
		{
			if (!_backend.IsRunning)
			{
				AddDiagnostic("WARN", "请先启动Python后端，再运行一次检测。", isError: true);
				return;
			}
			if (!IsReadyState())
			{
				AddDiagnostic("WARN", "当前运行状态为“" + RuntimeState.Text + "”，后端就绪后才能检测。", isError: true);
				return;
			}
			OpenFileDialog openFileDialog = new OpenFileDialog
			{
				Title = "选择要检测的图片",
				Filter = "图片文件|*.bmp;*.jpg;*.jpeg;*.png;*.tif;*.tiff|所有文件|*.*",
				InitialDirectory = (Directory.Exists(ReplayDirBox.Text) ? ReplayDirBox.Text : _store.SoftwareRoot)
			};
			if (openFileDialog.ShowDialog(this) == true)
			{
				PreviewBackend backend = _backend;
				string fileName = openFileDialog.FileName;
				backend.Send("trigger_image", null, fileName);
				QueueState.Text = "处理中";
				AddDiagnostic("INFO", "已提交图片检测：" + System.IO.Path.GetFileName(openFileDialog.FileName) + "。", isError: false);
			}
		}
		catch (Exception ex)
		{
			AddDiagnostic("ERROR", ex.Message, isError: true);
		}
	}

	private void SoftTrigger_Click(object sender, RoutedEventArgs e)
	{
		int value = ((Top2Radio.IsChecked != true) ? 1 : 2);
		if (!_backend.IsRunning || !IsReadyState())
		{
			AddDiagnostic("WARN", "软触发未发送：请先启动后端并等待就绪。", isError: true);
			return;
		}
		try
		{
			SoftTriggerButton.IsEnabled = false;
			QueueState.Text = "提交软触发";
			ActionFeedbackText.Text = $"正在提交：本机等效 40001={value}。";
			_backend.Send("soft_trigger", value);
		}
		catch (Exception ex)
		{
			SoftTriggerButton.IsEnabled = IsReadyState() && !_batchActive;
			QueueState.Text = "未受理";
			ActionFeedbackText.Text = "软触发发送失败：" + ex.Message;
			AddDiagnostic("ERROR", ActionFeedbackText.Text, isError: true);
		}
	}

	private void Recipe_Click(object sender, RoutedEventArgs e)
	{
		int num = ((Top2Radio.IsChecked != true) ? 1 : 2);
		bool flag;
		switch (RuntimeState.Text)
		{
		case "检测中":
		case "启动中":
		case "停止中":
			flag = true;
			break;
		default:
			flag = false;
			break;
		}
		if (flag)
		{
			Top1Radio.IsChecked = _activeRecipe == 1;
			Top2Radio.IsChecked = _activeRecipe == 2;
			AddDiagnostic("WARN", "检测处理中不能切换配方，请等待当前图片完成。", isError: true);
			return;
		}
		CurrentRecipeText.Text = "当前配方：" + RecipeLabel(num);
		UpdateSoftTriggerLabel(num);
		try
		{
			if (_backend.IsRunning)
			{
				_backend.Send("recipe", num);
			}
			else
			{
				AddDiagnostic("INFO", "界面配方已切换为" + RecipeLabel(num) + "；启动离线后端后此配方会用于检测。", isError: false);
			}
			_activeRecipe = num;
		}
		catch (Exception ex)
		{
			AddDiagnostic("ERROR", ex.Message, isError: true);
		}
	}

	private void BatchDetect_Click(object sender, RoutedEventArgs e)
	{
		if (!_backend.IsRunning || !IsReadyState())
		{
			AddDiagnostic("WARN", "请先等待Python后端就绪，再开始批量检测。", isError: true);
			return;
		}
		OpenFolderDialog openFolderDialog = new OpenFolderDialog
		{
			Title = "选择要批量检测的图片文件夹",
			Multiselect = false
		};
		if (Directory.Exists(ReplayDirBox.Text))
		{
			openFolderDialog.FolderName = ReplayDirBox.Text;
		}
		if (openFolderDialog.ShowDialog(this) != true)
		{
			return;
		}
		string[] array = Directory.EnumerateFiles(openFolderDialog.FolderName).Where(IsImageFile).OrderBy<string, string>(System.IO.Path.GetFileName, StringComparer.OrdinalIgnoreCase)
			.ToArray();
		if (array.Length == 0)
		{
			AddDiagnostic("WARN", "所选文件夹没有支持的图片文件。", isError: true);
			return;
		}
		_batchFiles.Clear();
		string[] array2 = array;
		foreach (string item in array2)
		{
			_batchFiles.Enqueue(item);
		}
		_batchTotal = array.Length;
		_batchCompleted = 0;
		_batchActive = true;
		Top1Radio.IsEnabled = false;
		Top2Radio.IsEnabled = false;
		RunOnceButton.IsEnabled = false;
		SoftTriggerButton.IsEnabled = false;
		BatchDetectButton.IsEnabled = false;
		QueueState.Text = $"批量检测 0/{_batchTotal}";
		AddDiagnostic("INFO", $"批量任务已建立：{array.Length}张；按文件名顺序显示进度，不用于判断最新图片。", isError: false);
		SendNextBatchImage();
	}

	private void SendNextBatchImage()
	{
		if (!_batchActive || _batchFiles.Count == 0)
		{
			return;
		}
		string text = _batchFiles.Dequeue();
		try
		{
			PreviewBackend backend = _backend;
			string source = text;
			backend.Send("trigger_image", null, source);
			QueueState.Text = $"批量检测 {_batchCompleted + 1}/{_batchTotal}";
			LastEvent.Text = System.IO.Path.GetFileName(text);
		}
		catch (Exception ex)
		{
			_batchFiles.Clear();
			_batchActive = false;
			AddDiagnostic("ERROR", "提交批量图片失败：" + ex.Message, isError: true);
		}
	}

	private void FinishBatch()
	{
		_batchActive = false;
		Top1Radio.IsEnabled = IsReadyState();
		Top2Radio.IsEnabled = IsReadyState();
		RunOnceButton.IsEnabled = IsReadyState() && _runningSourceMode == "folder";
		SoftTriggerButton.IsEnabled = IsReadyState();
		BatchDetectButton.IsEnabled = IsReadyState() && _runningSourceMode == "folder";
		QueueState.Text = "空闲";
		AddDiagnostic("INFO", $"文件夹批量检测完成：{_batchCompleted}/{_batchTotal}张。", isError: false);
	}

	private void AddResultImage(string debugPath, string source, string decision, string angle, JsonObject? result = null)
	{
		if (!File.Exists(debugPath) || _resultImages.Any((ResultImageItem item) => item.Path.Equals(debugPath, StringComparison.OrdinalIgnoreCase)))
		{
			return;
		}
		try
		{
			BitmapImage bitmapImage = new BitmapImage();
			bitmapImage.BeginInit();
			bitmapImage.UriSource = new Uri(System.IO.Path.GetFullPath(debugPath));
			bitmapImage.DecodePixelWidth = 180;
			bitmapImage.CacheOption = BitmapCacheOption.OnLoad;
			bitmapImage.EndInit();
			bitmapImage.Freeze();
			_resultImages.Insert(0, new ResultImageItem(System.IO.Path.GetFileName(source), decision + " · " + angle, debugPath, bitmapImage, result?.DeepClone().AsObject()));
			while (_resultImages.Count > 100)
			{
				_resultImages.RemoveAt(_resultImages.Count - 1);
			}
			ImageHistoryCount.Text = $"{_resultImages.Count} 张";
		}
		catch (Exception ex)
		{
			AddDiagnostic("WARN", "结果缩略图无法载入：" + ex.Message, isError: true);
		}
	}

	private void ResultImagesList_SelectionChanged(object sender, SelectionChangedEventArgs e)
	{
		if (ResultImagesList.SelectedItem is ResultImageItem resultImageItem && File.Exists(resultImageItem.Path))
		{
			_currentResultImage = resultImageItem.Path;
			if (resultImageItem.Result != null)
			{
				ApplyResult(resultImageItem.Result.DeepClone().AsObject(), addHistory: false);
				QueueState.Text = "空闲";
				return;
			}
			PreviewImage.Source = LoadFrozenBitmap(resultImageItem.Path);
			RefreshImageViewport();
			ImageSubtitle.Text = resultImageItem.FileName + " · " + resultImageItem.Summary;
			ResultBadge.Text = "无记录";
			ResultBadge.Foreground = new SolidColorBrush((Color)ColorConverter.ConvertFromString("#9A6700"));
			ResultBadgeBorder.Background = new SolidColorBrush((Color)ColorConverter.ConvertFromString("#FFF4CE"));
			ResultNgReason.Text = "历史结果数据缺失";
			ResultNgReason.Visibility = Visibility.Visible;
			ResultAngle.Text = "—";
			TextBlock resultRecipe = ResultRecipe;
			TextBlock resultClass = ResultClass;
			TextBlock resultSupport = ResultSupport;
			TextBlock resultElapsed = ResultElapsed;
			string text = (ResultRequest.Text = "—");
			string text3 = (resultElapsed.Text = text);
			string text5 = (resultSupport.Text = text3);
			string text7 = (resultClass.Text = text5);
			resultRecipe.Text = text7;
			ResultReason.Text = "该历史图片没有对应的结果记录，无法回放检测详情";
			ResultVoteSummary.Text = "";
			ResultVoteBorder.Visibility = Visibility.Visible;
			ResultVoteBorder.Opacity = 0.0;
			ResultSource.Text = "来源：历史结果图，但结果数据缺失";
			QueueState.Text = "空闲";
		}
	}

	private void LoadSavedHistory_Click(object sender, RoutedEventArgs e)
	{
		try
		{
			LoadHistory();
			AddDiagnostic("INFO", $"已刷新历史结果图：{_resultImages.Count}张。", isError: false);
		}
		catch (Exception ex) when (((ex is IOException || ex is UnauthorizedAccessException) ? 1 : 0) != 0)
		{
			ShowActionFeedback("历史回放加载失败：" + ex.Message, isError: true);
			AddDiagnostic("ERROR", "历史回放加载失败：" + ex.Message, isError: true);
		}
	}

	private void ResultImagesList_MouseDoubleClick(object sender, MouseButtonEventArgs e)
	{
		if (ResultImagesList.SelectedItem is ResultImageItem resultImageItem)
		{
			OpenFileWithFeedback(resultImageItem.Path, "历史结果图");
		}
	}

	private void ReloadConfig_Click(object sender, RoutedEventArgs e)
	{
		try
		{
			LoadSettings(applyDefaultRecipe: false);
			int value = (Directory.Exists(ReplayDirBox.Text) ? Directory.EnumerateFiles(ReplayDirBox.Text).Count(IsImageFile) : 0);
			ShowActionFeedback($"配置已重载 · 回放图片 {value} 张 · {DateTime.Now:HH:mm:ss}", isError: false);
			AddDiagnostic("INFO", "已从正式config.json重读参数；重启后端后生效。", isError: false);
		}
		catch (Exception ex)
		{
			ShowActionFeedback("重载失败：" + ex.Message, isError: true);
			AddDiagnostic("ERROR", ex.Message, isError: true);
		}
	}

	private async void HealthCheck_Click(object sender, RoutedEventArgs e)
	{
		Button button = sender as Button;
		if (button != null)
		{
			button.IsEnabled = false;
		}
		try
		{
			(int, string, string) tuple = await _backend.CheckConfigAsync();
			bool flag = _backend.IsRunning && _serviceReady && _runtimeReady;
			bool flag2 = tuple.Item1 == 0;
			bool flag3 = flag2 && flag;
			string value = string.Join(" · ", (tuple.Item2 + " " + tuple.Item3).Split(new char[2] { '\r', '\n' }, StringSplitOptions.RemoveEmptyEntries));
			if (string.IsNullOrWhiteSpace(value))
			{
				value = (flag2 ? "配置预检通过" : "配置预检失败，未提供诊断文本");
			}
			string message = $"{(flag3 ? "运行健康" : "未就绪或未运行")} · 配置预检{(flag2 ? "通过" : "失败")} · Python后端{(flag ? "READY" : "未就绪")} · {value} · {DateTime.Now:HH:mm:ss}";
			ShowActionFeedback(message, !flag3);
			AddDiagnostic(flag3 ? "INFO" : "WARN", message, !flag3);
			FooterText.Text = "运行状态：配置预检" + (flag2 ? "通过" : "失败") + "，运行时" + (flag ? "已就绪" : "未就绪");
		}
		catch (Exception ex)
		{
			ShowActionFeedback("健康检查失败：" + ex.Message, isError: true);
			AddDiagnostic("ERROR", "健康检查失败：" + ex.Message, isError: true);
		}
		finally
		{
			if (button != null)
			{
				button.IsEnabled = true;
			}
		}
	}

	private async void EnumerateCamera_Click(object sender, RoutedEventArgs e)
	{
		Button button = sender as Button;
		if (button != null)
		{
			button.IsEnabled = false;
		}
		try
		{
			if (_runtimeReady && _runningSourceMode == "mvs")
			{
				throw new InvalidOperationException("运行时已连接相机；请先停止后端再重新枚举。");
			}
			AddDiagnostic("INFO", "正在通过独立预检进程枚举GigE相机，不启动检测运行时。", isError: false);
			JsonArray jsonArray = await _backend.EnumerateCamerasAsync(MvsDirBox.Text.Trim());
			if (jsonArray.Count == 0)
			{
				CameraDiagnosticText.Text = "未枚举到GigE相机；请检查MVS运行库、网卡IP和相机连接。";
				AddDiagnostic("WARN", CameraDiagnosticText.Text, isError: true);
				return;
			}
			List<CameraChoice> list = jsonArray.Select((JsonNode item) => new CameraChoice(item?["serial"]?.GetValue<string>() ?? "", $"{item?["model"]?.GetValue<string>()} · SN {item?["serial"]?.GetValue<string>()} · {item?["ip"]?.GetValue<string>()}")).ToList();
			CameraChoice cameraChoice = ChooseCamera(list);
			if ((object)cameraChoice == null)
			{
				CameraDiagnosticText.Text = $"发现{list.Count}台相机；未选择设备。";
				return;
			}
			SerialBox.Text = cameraChoice.Serial;
			CameraDiagnosticText.Text = "已选择：" + cameraChoice.Display + "。保存配置后再启动运行时。";
			AddDiagnostic("INFO", $"MVS发现{list.Count}台相机，已选择序列号{cameraChoice.Serial}。", isError: false);
		}
		catch (Exception ex)
		{
			CameraDiagnosticText.Text = "相机枚举失败：" + ex.Message;
			AddDiagnostic("ERROR", CameraDiagnosticText.Text, isError: true);
		}
		finally
		{
			if (button != null)
			{
				button.IsEnabled = true;
			}
		}
	}

	private CameraChoice? ChooseCamera(IReadOnlyList<CameraChoice> choices)
	{
		if (choices.Count == 1)
		{
			return choices[0];
		}
		ListBox list = new ListBox
		{
			ItemsSource = choices,
			DisplayMemberPath = "Display",
			SelectedIndex = 0,
			Margin = new Thickness(12.0)
		};
		Button button = new Button
		{
			Content = "使用所选相机",
			MinWidth = 120.0,
			Margin = new Thickness(12.0),
			IsDefault = true
		};
		Window dialog = new Window
		{
			Title = "选择工位3相机",
			Width = 560.0,
			Height = 360.0,
			Owner = this,
			WindowStartupLocation = WindowStartupLocation.CenterOwner,
			Content = new DockPanel
			{
				LastChildFill = true,
				Children = 
				{
					(UIElement)button,
					(UIElement)list
				}
			}
		};
		DockPanel.SetDock(button, Dock.Bottom);
		button.Click += delegate
		{
			dialog.DialogResult = list.SelectedItem != null;
		};
		if (dialog.ShowDialog() != true)
		{
			return null;
		}
		return list.SelectedItem as CameraChoice;
	}

	private void OpenData_Click(object sender, RoutedEventArgs e)
	{
		OpenPathWithFeedback(_store.DataRoot, "数据目录");
	}

	private void OpenLog_Click(object sender, RoutedEventArgs e)
	{
		OpenPathWithFeedback(_store.LogDirectory, "后端运行日志目录");
	}

	private void OpenDiagnostics_Click(object sender, RoutedEventArgs e)
	{
		NavigationTabs.SelectedIndex = 2;
	}

	private void OpenHistory_Click(object sender, RoutedEventArgs e)
	{
		NavigationTabs.SelectedIndex = 1;
	}

	private void CheckModbus_Click(object sender, RoutedEventArgs e)
	{
		PreviewSettings previewSettings = _store.Load();
		AddDiagnostic("INFO", $"正式配置：{previewSettings.PlcHost}:{previewSettings.PlcPort}，配方/状态/角度={PlcAddressLabel(previewSettings.RecipeAddress)}/{PlcAddressLabel(previewSettings.ResultAddress)}/{PlcAddressLabel(previewSettings.AngleAddress)}；后端日志：{_store.LogDirectory}。", isError: false);
	}

	private void ClearDiagnostics_Click(object sender, RoutedEventArgs e)
	{
		DiagnosticsList.Items.Clear();
		DiagnosticsList.Items.Add($"{DateTime.Now:HH:mm:ss}  INFO   诊断日志已清空。");
	}

	private void FitImage_Click(object sender, RoutedEventArgs e)
	{
		SetZoom(1.0);
	}

	private void ZoomOut_Click(object sender, RoutedEventArgs e)
	{
		SetZoom(Math.Max(0.5, _zoom - 0.1));
	}

	private void ZoomIn_Click(object sender, RoutedEventArgs e)
	{
		SetZoom(Math.Min(2.5, _zoom + 0.1));
	}

	private void ResetImage_Click(object sender, RoutedEventArgs e)
	{
		SetZoom(1.0);
	}

	private void SetZoom(double value)
	{
		_zoom = Math.Round(value, 1);
		RefreshImageViewport();
		if (Math.Abs(_zoom - 1.0) < 0.001)
		{
			ImageScroll.ScrollToHorizontalOffset(0.0);
			ImageScroll.ScrollToVerticalOffset(0.0);
		}
		ZoomText.Text = $"{_zoom:P0}";
		ImageSubtitle.Text = $"图像缩放：{_zoom:P0}";
	}

	private void ImageScroll_SizeChanged(object sender, SizeChangedEventArgs e)
	{
		RefreshImageViewport();
	}

	private void ImageScroll_PreviewMouseWheel(object sender, MouseWheelEventArgs e)
	{
		if ((Keyboard.Modifiers & ModifierKeys.Control) != ModifierKeys.None && PreviewImage.Source is BitmapSource && !(PreviewImage.Width <= 0.0) && !(PreviewImage.Height <= 0.0))
		{
			e.Handled = true;
			Point position = e.GetPosition(ImageScroll);
			double left = Canvas.GetLeft(PreviewImage);
			double top = Canvas.GetTop(PreviewImage);
			double num = (ImageScroll.HorizontalOffset + position.X - left) / PreviewImage.Width;
			double num2 = (ImageScroll.VerticalOffset + position.Y - top) / PreviewImage.Height;
			double value = Math.Clamp(_zoom + ((e.Delta > 0) ? 0.1 : (-0.1)), 0.5, 2.5);
			_zoom = Math.Round(value, 1);
			RefreshImageViewport();
			ImageScroll.UpdateLayout();
			double left2 = Canvas.GetLeft(PreviewImage);
			double top2 = Canvas.GetTop(PreviewImage);
			ImageScroll.ScrollToHorizontalOffset(left2 + num * PreviewImage.Width - position.X);
			ImageScroll.ScrollToVerticalOffset(top2 + num2 * PreviewImage.Height - position.Y);
			ZoomText.Text = $"{_zoom:P0}";
			ImageSubtitle.Text = $"图像缩放：{_zoom:P0} · Ctrl+滚轮以鼠标位置为中心";
		}
	}

	private void RefreshImageViewport()
	{
		if (PreviewImage.Source is BitmapSource bitmapSource)
		{
			double num = Math.Max(1.0, (ImageScroll.ViewportWidth > 0.0) ? ImageScroll.ViewportWidth : ImageScroll.ActualWidth);
			double num2 = Math.Max(1.0, (ImageScroll.ViewportHeight > 0.0) ? ImageScroll.ViewportHeight : ImageScroll.ActualHeight);
			double num3 = Math.Min(Math.Max(1.0, num - 16.0) / (double)bitmapSource.PixelWidth, Math.Max(1.0, num2 - 16.0) / (double)bitmapSource.PixelHeight);
			double num4 = Math.Max(1.0, (double)bitmapSource.PixelWidth * num3 * _zoom);
			double num5 = Math.Max(1.0, (double)bitmapSource.PixelHeight * num3 * _zoom);
			ImageCanvas.Width = Math.Max(num, num4 + 16.0);
			ImageCanvas.Height = Math.Max(num2, num5 + 16.0);
			PreviewImage.Width = num4;
			PreviewImage.Height = num5;
			Canvas.SetLeft(PreviewImage, Math.Max(0.0, (ImageCanvas.Width - num4) / 2.0));
			Canvas.SetTop(PreviewImage, Math.Max(0.0, (ImageCanvas.Height - num5) / 2.0));
		}
	}

	private void SetBackendButtons(bool busy)
	{
		_backendTransition = busy;
		StartBackendButton.IsEnabled = !busy && !_backend.IsRunning;
		StopBackendButton.IsEnabled = !busy && _backend.IsRunning;
		StartBackendButton.Content = ((busy && RuntimeState.Text == "启动中") ? "启动中…" : "启动后端");
		StopBackendButton.Content = ((busy && RuntimeState.Text == "停止中") ? "停止中…" : "停止");
		if (busy || !_backend.IsRunning)
		{
			RunOnceButton.IsEnabled = false;
			SoftTriggerButton.IsEnabled = false;
			BatchDetectButton.IsEnabled = false;
		}
	}

	private void UpdateSoftTriggerLabel(int recipe)
	{
		SoftTriggerButton.Content = $"软触发（40001 ← {recipe}）";
		SoftTriggerHintText.Text = $"当前触发值{recipe}：{RecipeLabel(recipe)}；40002回状态、40003回方向编码（Top1：0°=1、180°=2；Top2：区域1/2/3；NG=0）。按钮直接触发本机算法。";
	}

	private static string RecipeLabel(int recipe)
	{
		if (recipe != 2)
		{
			return "异形底座（Top1）";
		}
		return "圆形底座（Top2）";
	}

	private static string RecipeLabel(string? recipe)
	{
		switch (recipe?.Trim().ToLowerInvariant())
		{
		case "top2":
		case "2":
			return RecipeLabel(2);
		case "top1":
		case "1":
			return RecipeLabel(1);
		default:
			return recipe ?? "—";
		}
	}

	private void ExportImage_Click(object sender, RoutedEventArgs e)
	{
		string text = System.IO.Path.Combine(_store.DataRoot, $"导出结果图_{DateTime.Now:yyyyMMdd_HHmmss}.jpg");
		try
		{
			string currentResultImage = _currentResultImage;
			if (string.IsNullOrWhiteSpace(currentResultImage) || !File.Exists(currentResultImage))
			{
				throw new FileNotFoundException("当前还没有算法结果图，请先启动后端并运行一次离线检测。");
			}
			File.Copy(currentResultImage, text, overwrite: false);
			AddDiagnostic("INFO", "结果图已导出到：" + text, isError: false);
		}
		catch (Exception ex)
		{
			AddDiagnostic("ERROR", ex.Message, isError: true);
		}
	}

	private void NavigationTabs_SelectionChanged(object sender, SelectionChangedEventArgs e)
	{
		if (e.Source == NavigationTabs && DashboardPage != null && HistoryPage != null && DiagnosticsPage != null && SettingsPage != null)
		{
			int selectedIndex = NavigationTabs.SelectedIndex;
			DashboardPage.Visibility = ((selectedIndex != 0) ? Visibility.Collapsed : Visibility.Visible);
			HistoryPage.Visibility = ((selectedIndex != 1) ? Visibility.Collapsed : Visibility.Visible);
			DiagnosticsPage.Visibility = ((selectedIndex != 2) ? Visibility.Collapsed : Visibility.Visible);
			SettingsPage.Visibility = ((selectedIndex != 3) ? Visibility.Collapsed : Visibility.Visible);
		}
	}

	private void FilterHistory_Click(object sender, RoutedEventArgs e)
	{
		ApplyHistoryFilter();
		AddDiagnostic("INFO", $"筛选完成：显示{_filteredHistory.Count}条，共{_history.Count}条记录。", isError: false);
	}

	private void HistoryFilter_SelectionChanged(object sender, SelectionChangedEventArgs e)
	{
		if (e.Source is ComboBox)
		{
			ApplyHistoryFilter();
		}
	}

	private void HistorySearch_TextChanged(object sender, TextChangedEventArgs e)
	{
		ApplyHistoryFilter();
	}

	private void HistoryDatePicker_SelectedDateChanged(object? sender, SelectionChangedEventArgs e)
	{
		ApplyHistoryFilter();
	}

	private void ApplyHistoryFilter()
	{
		string text = (HistoryStatus.SelectedItem as ComboBoxItem)?.Content?.ToString() ?? "全部状态";
		string text2 = (HistoryRecipe.SelectedItem as ComboBoxItem)?.Content?.ToString() ?? "全部配方";
		string text3 = HistorySearch.Text.Trim();
		string text4 = HistoryDatePicker.SelectedDate?.ToString("yyyy-MM-dd");
		_filteredHistory.Clear();
		foreach (HistoryRow item in _history)
		{
			if ((string.IsNullOrWhiteSpace(text4) || !(item.Date != text4)) && (!(text != "全部状态") || !(item.Decision != text)) && (!(text2 != "全部配方") || !(item.Recipe != text2)) && (text3.Length <= 0 || item.ToSearchString().Contains(text3, StringComparison.OrdinalIgnoreCase)))
			{
				_filteredHistory.Add(item);
			}
		}
	}

	private void ExportHistory_Click(object sender, RoutedEventArgs e)
	{
		try
		{
			string text = System.IO.Path.Combine(_store.DataRoot, $"运行记录_{DateTime.Now:yyyyMMdd_HHmmss}.csv");
			List<string> list = new List<string> { "日期,时间,请求,配方,判定,类别,角度,耗时,原因,图片" };
			list.AddRange(_filteredHistory.Select((HistoryRow row) => row.ToCsv()));
			File.WriteAllLines(text, list, new UTF8Encoding(encoderShouldEmitUTF8Identifier: true));
			AddDiagnostic("INFO", $"已导出{_filteredHistory.Count}条运行记录：{text}", isError: false);
		}
		catch (Exception ex)
		{
			AddDiagnostic("ERROR", ex.Message, isError: true);
		}
	}

	private void ChooseReplay_Click(object sender, RoutedEventArgs e)
	{
		if (_backend.IsRunning)
		{
			AddDiagnostic("WARN", "更换回放目录前请先停止Python后端。", isError: true);
			return;
		}
		OpenFolderDialog openFolderDialog = new OpenFolderDialog
		{
			Title = "选择包含离线图片的文件夹",
			Multiselect = false
		};
		if (openFolderDialog.ShowDialog(this) != true)
		{
			AddDiagnostic("INFO", "已取消选择回放目录，当前设置未改变。", isError: false);
			return;
		}
		int num = Directory.EnumerateFiles(openFolderDialog.FolderName).Count((string path) => IsImageFile(path));
		if (num == 0)
		{
			AddDiagnostic("WARN", "所选目录中没有支持的图片（BMP/JPG/PNG/TIF），请选择有效图片目录。", isError: true);
			return;
		}
		ReplayDirBox.Text = openFolderDialog.FolderName;
		AddDiagnostic("INFO", $"已选择离线图片目录，检测到{num}张图片；每次运行依次回放一张。", isError: false);
	}

	private async void SaveSettings_Click(object sender, RoutedEventArgs e)
	{
		try
		{
			string fullPath = System.IO.Path.GetFullPath(ReplayDirBox.Text.Trim());
			if (SourceModeBox.SelectedIndex != 1)
			{
				if (!Directory.Exists(fullPath))
				{
					throw new DirectoryNotFoundException("回放目录不存在：" + fullPath);
				}
				if (!Directory.EnumerateFiles(fullPath).Any(IsImageFile))
				{
					throw new InvalidDataException("回放目录中没有支持的图片文件。");
				}
			}
			double num = ParseDouble(ExposureBox.Text, "曝光时间");
			double num2 = ParseDouble(GainBox.Text, "增益");
			double num3 = ParseDouble(ConfidenceBox.Text, "置信度");
			int num4 = ParseInt(_memoryCleanupIntervalBox.Text, "内存整理周期");
			if ((num4 < 5 || num4 > 1440) ? true : false)
			{
				throw new InvalidDataException("内存整理周期必须在5到1440分钟之间。");
			}
			bool valueOrDefault = _memoryCleanupBox.IsChecked == true;
			bool valueOrDefault2 = _autoStartBox.IsChecked == true;
			Dictionary<string, double> dictionary = AllowedTypeNames.ToDictionary<string, string, double>((string name) => name, (string name) => ParseDouble(_confidenceBoxes[name].Text, name + "置信度"), StringComparer.Ordinal);
			double num5 = ParseDouble(_top1ZoneDxBox.Text, "Top1中心X偏移");
			double num6 = ParseDouble(_top1ZoneDyBox.Text, "Top1中心Y偏移");
			double num7 = ParseDouble(_top1ZoneWidthBox.Text, "Top1送模宽度");
			double num8 = ParseDouble(_top1ZoneHeightBox.Text, "Top1送模高度");
			int num9 = ParseInt(PlcPortBox.Text, "端口");
			int num10 = ParseInt(UnitIdBox.Text, "站号");
			PreviewSettings previewSettings = _store.Load();
			bool flag = num <= 0.0 || num2 < 0.0;
			if (!flag)
			{
				bool flag2 = ((num3 <= 0.0 || num3 >= 1.0) ? true : false);
				flag = flag2;
			}
			bool flag3 = flag || dictionary.Values.Any((double value) => (value <= 0.0 || value >= 1.0) ? true : false);
			if (!flag3)
			{
				bool flag2 = ((num5 < 0.5 || num5 > 2.5) ? true : false);
				flag3 = flag2;
			}
			bool flag4 = flag3;
			if (!flag4)
			{
				bool flag2 = ((num6 < -2.0 || num6 > -0.1) ? true : false);
				flag4 = flag2;
			}
			bool flag5 = flag4;
			if (!flag5)
			{
				bool flag2 = ((num7 < 0.2 || num7 > 2.0) ? true : false);
				flag5 = flag2;
			}
			bool flag6 = flag5;
			if (!flag6)
			{
				bool flag2 = ((num8 < 0.2 || num8 > 2.0) ? true : false);
				flag6 = flag2;
			}
			bool flag7 = flag6;
			if (!flag7)
			{
				bool flag2 = ((num9 < 1 || num9 > 65535) ? true : false);
				flag7 = flag2;
			}
			bool flag8 = flag7;
			if (!flag8)
			{
				bool flag2 = ((num10 < 1 || num10 > 247) ? true : false);
				flag8 = flag2;
			}
			if (flag8)
			{
				throw new InvalidDataException("参数超出有效范围，请检查各类型置信度、Top1送模区域、曝光、增益、端口和站号。");
			}
			int num11 = ParseInt(_retentionDaysBox.Text, "保留天数");
			double num12 = ParseDouble(_retentionMaxGbBox.Text, "数据容量告警阈值");
			flag8 = ((num11 < 1 || num11 > 3650) ? true : false);
			flag7 = flag8;
			if (!flag7)
			{
				flag6 = ((num12 < 0.01 || num12 > 10000.0) ? true : false);
				flag7 = flag6;
			}
			if (flag7)
			{
				throw new InvalidDataException("留存范围无效：天数1-3650，容量0.01-10000 GB。");
			}
			if (string.IsNullOrWhiteSpace(_rawDirBox.Text) || string.IsNullOrWhiteSpace(_resultDirBox.Text))
			{
				throw new InvalidDataException("请选择原图和结果图保存目录。");
			}
			string fullPath2 = System.IO.Path.GetFullPath(_rawDirBox.Text.Trim());
			string fullPath3 = System.IO.Path.GetFullPath(_resultDirBox.Text.Trim());
			if (string.Equals(fullPath2, fullPath3, StringComparison.OrdinalIgnoreCase))
			{
				throw new InvalidDataException("原图和结果图保存目录必须分开。");
			}
			Directory.CreateDirectory(fullPath2);
			Directory.CreateDirectory(fullPath3);
			string[] allowedTypes = AllowedTypeNames.Where((string name) => _allowedTypeBoxes[name].IsChecked == true).ToArray();
			PreviewSettings settings = new PreviewSettings((SourceModeBox.SelectedIndex == 1) ? "mvs" : "folder", SerialBox.Text.Trim(), MvsDirBox.Text.Trim(), fullPath, fullPath2, fullPath3, num, num2, num3, dictionary, num5, num6, num7, num8, num11, num12, PlcHostBox.Text.Trim(), num9, num10, (Top2Radio.IsChecked != true) ? 1 : 2, previewSettings.RecipeAddress, previewSettings.ResultAddress, previewSettings.AngleAddress, TriggerOnWrite: false, allowedTypes);
			bool isRunning = _backend.IsRunning;
			_store.Save(settings, saveProduction: true);
			SystemIntegration.SetAutoStart(valueOrDefault2);
			SystemIntegration.SavePreferences(_store.DataRoot, new DesktopPreferences(valueOrDefault, num4));
			ConfigureMemoryCleanupTimer(valueOrDefault, num4);
			SettingsPathText.Text = (isRunning ? "配置已保存，正在重启后端使新设置立即生效。" : "配置已保存，启动后端后生效。");
			ShowActionFeedback(SettingsPathText.Text, isError: false);
			AddDiagnostic("INFO", $"{SettingsPathText.Text} 登录自启动{(valueOrDefault2 ? "已启用" : "已关闭")}；空闲内存整理{(valueOrDefault ? $"每{num4}分钟" : "已关闭")}。", isError: false);
			if (isRunning)
			{
				await RestartBackendAfterConfigSaveAsync();
			}
		}
		catch (Exception ex)
		{
			SettingsPathText.Text = "保存失败：" + ex.Message;
			ShowActionFeedback(SettingsPathText.Text, isError: true);
			AddDiagnostic("ERROR", ex.Message, isError: true);
		}
	}

	private async void SourceMode_SelectionChanged(object sender, SelectionChangedEventArgs e)
	{
		if (SourceModeBox == null || _loadingSettings || SourceModeBox.SelectedIndex < 0)
		{
			return;
		}
		string text = ((SourceModeBox.SelectedIndex == 1) ? "mvs" : "folder");
		try
		{
			_store.SaveSourceMode(text);
			_runningSourceMode = text;
			UpdateRunningModeControls();
			if (_backend.IsRunning)
			{
				if (_batchActive)
				{
					throw new InvalidOperationException("批量检测进行中不能切换输入模式，请先等待完成。");
				}
				SettingsPathText.Text = "已切换为" + ((text == "mvs") ? "真实相机" : "离线回放") + "，正在重启后端使模式立即生效。";
				ShowActionFeedback(SettingsPathText.Text, isError: false);
				AddDiagnostic("INFO", SettingsPathText.Text, isError: false);
				await RestartBackendAfterConfigSaveAsync();
			}
			else
			{
				SettingsPathText.Text = "输入模式已保存，启动后端后生效。";
				ShowActionFeedback(SettingsPathText.Text, isError: false);
				AddDiagnostic("INFO", SettingsPathText.Text, isError: false);
			}
		}
		catch (Exception ex)
		{
			SettingsPathText.Text = "输入模式保存失败：" + ex.Message;
			ShowActionFeedback(SettingsPathText.Text, isError: true);
			AddDiagnostic("ERROR", SettingsPathText.Text, isError: true);
			LoadSettings(applyDefaultRecipe: false);
		}
	}

	private string SourceModeLabel()
	{
		if (!(_runningSourceMode == "mvs"))
		{
			return "folder离线回放";
		}
		return "mvs真实相机";
	}

	private void UpdateRunningModeControls()
	{
		bool flag = _runningSourceMode == "mvs";
		SourceState.Text = (flag ? "mvs · 真实相机" : "folder · 离线");
		CameraState.Text = (flag ? "连接中" : "未连接");
		ImageModeLabel.Text = (flag ? "相机检测结果叠加 · 非实时画面" : "离线结果叠加 · 非实时画面");
		InputModeHint.Text = (flag ? "软触发按当前配方拍照并检测；离线选图和批量检测在离线模式下可用。" : "软触发按当前配方回放图片；可选择单张图片或批量检测文件夹。");
	}

	private static string PlcAddressLabel(int pduAddress)
	{
		return (40001 + pduAddress).ToString();
	}

	private static bool IsImageFile(string path)
	{
		return new string[6] { ".bmp", ".jpg", ".jpeg", ".png", ".tif", ".tiff" }.Contains<string>(System.IO.Path.GetExtension(path), StringComparer.OrdinalIgnoreCase);
	}

	private static double ParseDouble(string text, string name)
	{
		if (!double.TryParse(text, out var result))
		{
			throw new InvalidDataException(name + "不是有效数字。");
		}
		return result;
	}

	private static int ParseInt(string text, string name)
	{
		if (!int.TryParse(text, out var result))
		{
			throw new InvalidDataException(name + "不是有效整数。");
		}
		return result;
	}

	private void AddDiagnostic(string level, string message, bool isError)
	{
		DiagnosticsList.Items.Insert(0, $"{DateTime.Now:HH:mm:ss}  {level,-5}  {message}");
		RecentEvents.Items.Insert(0, $"{DateTime.Now:HH:mm:ss}  {message}");
		while (RecentEvents.Items.Count > 20)
		{
			RecentEvents.Items.RemoveAt(RecentEvents.Items.Count - 1);
		}
		if (isError)
		{
			FooterText.Text = "预览状态：存在待处理诊断信息 · 请查看设备诊断";
		}
	}

	private void ShowActionFeedback(string message, bool isError)
	{
		ActionFeedbackText.Text = message;
		ActionFeedbackText.Foreground = (Brush)FindResource(isError ? "Red" : "Green");
		LastEvent.Text = message;
	}

	private static void OpenPath(string path)
	{
		Directory.CreateDirectory(path);
		Process.Start(new ProcessStartInfo("explorer.exe", "\"" + path + "\"")
		{
			UseShellExecute = true
		});
	}

	private void OpenPathWithFeedback(string path, string label)
	{
		try
		{
			OpenPath(path);
			AddDiagnostic("INFO", "已打开" + label + "：" + path, isError: false);
		}
		catch (Exception ex)
		{
			AddDiagnostic("ERROR", "无法打开" + label + "：" + ex.Message, isError: true);
		}
	}

	private void OpenFileWithFeedback(string path, string label)
	{
		try
		{
			if (!File.Exists(path))
			{
				throw new FileNotFoundException("文件不存在", path);
			}
			Process.Start(new ProcessStartInfo("explorer.exe", "/select,\"" + System.IO.Path.GetFullPath(path) + "\"")
			{
				UseShellExecute = true
			});
			AddDiagnostic("INFO", "已在文件夹中定位" + label + "：" + path, isError: false);
		}
		catch (Exception ex)
		{
			AddDiagnostic("ERROR", "无法定位" + label + "：" + ex.Message, isError: true);
		}
	}

	private void AddFallbackPreviewResult()
	{
		JsonObject data = new JsonObject
		{
			["ok"] = true,
			["recipe"] = "top1",
			["class_name"] = "top1小R",
			["angle"] = "0",
			["elapsed_ms"] = 4970,
			["request_id"] = _fallbackRequest++,
			["reason"] = "实例中心在圆心竖线右侧",
			["source"] = "Top1小R.bmp"
		};
		ApplyResult(data);
	}

	private async void MainWindow_Closing(object? sender, CancelEventArgs e)
	{
		if (_allowClose)
		{
			return;
		}
		e.Cancel = true;
		if (_closeInProgress)
		{
			return;
		}
		_closeInProgress = true;
		_closing = true;
		_startupWatchdog?.Stop();
		_memoryCleanupTimer?.Stop();
		SetBackendButtons(busy: true);
		RuntimeState.Text = "正在关闭后端";
		ActionFeedbackText.Text = "正在停止 Python 服务并释放相机与通讯端口…";
		try
		{
			Task backendStartTask = _backendStartTask;
			if (backendStartTask != null)
			{
				try
				{
					await backendStartTask;
				}
				catch
				{
				}
			}
			await _backend.StopAsync();
		}
		catch (Exception ex)
		{
			AddDiagnostic("ERROR", "后端退出时发生异常：" + ex.Message, isError: true);
		}
		finally
		{
			_allowClose = true;
			base.Dispatcher.BeginInvoke(new Action(base.Close));
		}
	}

	[DebuggerNonUserCode]
	[GeneratedCode("PresentationBuildTasks", "9.0.20.0")]
	public void InitializeComponent()
	{
		if (!_contentLoaded)
		{
			_contentLoaded = true;
			Uri resourceLocator = new Uri("/Station3OperatorPreview;V2026.11.16.10;component/mainwindow.xaml", UriKind.Relative);
			Application.LoadComponent(this, resourceLocator);
		}
	}

	[DebuggerNonUserCode]
	[GeneratedCode("PresentationBuildTasks", "9.0.20.0")]
	[EditorBrowsable(EditorBrowsableState.Never)]
	void IComponentConnector.Connect(int connectionId, object target)
	{
		switch (connectionId)
		{
		case 1:
			BackendDot = (Ellipse)target;
			break;
		case 2:
			BackendBadge = (TextBlock)target;
			break;
		case 3:
			NavigationTabs = (TabControl)target;
			NavigationTabs.SelectionChanged += NavigationTabs_SelectionChanged;
			break;
		case 4:
			DashboardPage = (Grid)target;
			break;
		case 5:
			RuntimeState = (TextBlock)target;
			break;
		case 6:
			StartBackendButton = (Button)target;
			StartBackendButton.Click += StartBackend_Click;
			break;
		case 7:
			StopBackendButton = (Button)target;
			StopBackendButton.Click += StopBackend_Click;
			break;
		case 8:
			((Button)target).Click += ReloadConfig_Click;
			break;
		case 9:
			((Button)target).Click += HealthCheck_Click;
			break;
		case 10:
			BackendStatusText = (TextBlock)target;
			break;
		case 11:
			ActionFeedbackText = (TextBlock)target;
			break;
		case 12:
			Top1Radio = (RadioButton)target;
			Top1Radio.Click += Recipe_Click;
			break;
		case 13:
			Top2Radio = (RadioButton)target;
			Top2Radio.Click += Recipe_Click;
			break;
		case 14:
			CurrentRecipeText = (TextBlock)target;
			break;
		case 15:
			RunOnceButton = (Button)target;
			RunOnceButton.Click += Trigger_Click;
			break;
		case 16:
			((Button)target).Click += EnumerateCamera_Click;
			break;
		case 17:
			SoftTriggerButton = (Button)target;
			SoftTriggerButton.Click += SoftTrigger_Click;
			break;
		case 18:
			SoftTriggerHintText = (TextBlock)target;
			break;
		case 19:
			BatchDetectButton = (Button)target;
			BatchDetectButton.Click += BatchDetect_Click;
			break;
		case 20:
			((Button)target).Click += OpenData_Click;
			break;
		case 21:
			InputModeHint = (TextBlock)target;
			break;
		case 22:
			((Button)target).Click += OpenDiagnostics_Click;
			break;
		case 23:
			PythonState = (TextBlock)target;
			break;
		case 24:
			SourceState = (TextBlock)target;
			break;
		case 25:
			CameraState = (TextBlock)target;
			break;
		case 26:
			PlcState = (TextBlock)target;
			break;
		case 27:
			ImageSubtitle = (TextBlock)target;
			break;
		case 28:
			((Button)target).Click += FitImage_Click;
			break;
		case 29:
			((Button)target).Click += ZoomOut_Click;
			break;
		case 30:
			((Button)target).Click += ZoomIn_Click;
			break;
		case 31:
			((Button)target).Click += ResetImage_Click;
			break;
		case 32:
			((Button)target).Click += ExportImage_Click;
			break;
		case 33:
			ImageScroll = (ScrollViewer)target;
			ImageScroll.SizeChanged += ImageScroll_SizeChanged;
			ImageScroll.PreviewMouseWheel += ImageScroll_PreviewMouseWheel;
			break;
		case 34:
			ImageCanvas = (Canvas)target;
			break;
		case 35:
			PreviewImage = (Image)target;
			break;
		case 36:
			ImageModeLabel = (TextBlock)target;
			break;
		case 37:
			ZoomText = (TextBlock)target;
			break;
		case 38:
			DashboardRightScroll = (ScrollViewer)target;
			break;
		case 39:
			ResultBadgeBorder = (Border)target;
			break;
		case 40:
			ResultBadge = (TextBlock)target;
			break;
		case 41:
			ResultNgReason = (TextBlock)target;
			break;
		case 42:
			ResultAngle = (TextBlock)target;
			break;
		case 43:
			ResultRecipe = (TextBlock)target;
			break;
		case 44:
			ResultClass = (TextBlock)target;
			break;
		case 45:
			ResultSupport = (TextBlock)target;
			break;
		case 46:
			ResultElapsed = (TextBlock)target;
			break;
		case 47:
			ResultRequest = (TextBlock)target;
			break;
		case 48:
			ResultReason = (TextBlock)target;
			break;
		case 49:
			ResultVoteBorder = (Border)target;
			break;
		case 50:
			ResultVoteSummary = (TextBlock)target;
			break;
		case 51:
			ResultSource = (TextBlock)target;
			break;
		case 52:
			ImageHistoryCount = (TextBlock)target;
			break;
		case 53:
			ResultImagesList = (ListBox)target;
			ResultImagesList.SelectionChanged += ResultImagesList_SelectionChanged;
			ResultImagesList.MouseDoubleClick += ResultImagesList_MouseDoubleClick;
			break;
		case 54:
			((Button)target).Click += LoadSavedHistory_Click;
			break;
		case 55:
			QueueState = (TextBlock)target;
			break;
		case 56:
			LastEvent = (TextBlock)target;
			break;
		case 57:
			RecentEvents = (ListBox)target;
			break;
		case 58:
			HistoryPage = (Grid)target;
			break;
		case 59:
			HistoryDatePicker = (DatePicker)target;
			break;
		case 60:
			HistoryStatus = (ComboBox)target;
			break;
		case 61:
			HistoryRecipe = (ComboBox)target;
			break;
		case 62:
			HistorySearch = (TextBox)target;
			break;
		case 63:
			((Button)target).Click += FilterHistory_Click;
			break;
		case 64:
			((Button)target).Click += ExportHistory_Click;
			break;
		case 65:
			HistoryGrid = (DataGrid)target;
			break;
		case 66:
			DiagnosticsPage = (Grid)target;
			break;
		case 67:
			((Button)target).Click += HealthCheck_Click;
			break;
		case 68:
			((Button)target).Click += EnumerateCamera_Click;
			break;
		case 69:
			((Button)target).Click += CheckModbus_Click;
			break;
		case 70:
			((Button)target).Click += OpenLog_Click;
			break;
		case 71:
			BackendLogPathText = (TextBlock)target;
			break;
		case 72:
			((Button)target).Click += ClearDiagnostics_Click;
			break;
		case 73:
			DiagnosticsList = (ListBox)target;
			break;
		case 74:
			SettingsPage = (Grid)target;
			break;
		case 75:
			SourceModeBox = (ComboBox)target;
			break;
		case 76:
			ReplayDirBox = (TextBox)target;
			break;
		case 77:
			((Button)target).Click += ChooseReplay_Click;
			break;
		case 78:
			ModelPathBox = (TextBox)target;
			break;
		case 79:
			ExposureBox = (TextBox)target;
			break;
		case 80:
			GainBox = (TextBox)target;
			break;
		case 81:
			ConfidenceBox = (TextBox)target;
			break;
		case 82:
			SerialBox = (TextBox)target;
			break;
		case 83:
			MvsDirBox = (TextBox)target;
			break;
		case 84:
			((Button)target).Click += EnumerateCamera_Click;
			break;
		case 85:
			CameraDiagnosticText = (TextBlock)target;
			break;
		case 86:
			PlcHostBox = (TextBox)target;
			break;
		case 87:
			PlcPortBox = (TextBox)target;
			break;
		case 88:
			UnitIdBox = (TextBox)target;
			break;
		case 89:
			((Button)target).Click += SaveSettings_Click;
			break;
		case 90:
			((Button)target).Click += ReloadConfig_Click;
			break;
		case 91:
			SettingsPathText = (TextBlock)target;
			break;
		case 92:
			FooterText = (TextBlock)target;
			break;
		case 93:
			ClockText = (TextBlock)target;
			break;
		default:
			_contentLoaded = true;
			break;
		}
	}
}

