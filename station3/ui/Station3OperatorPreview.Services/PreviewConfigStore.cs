using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text.Json;
using System.Text.Json.Nodes;

namespace Station3OperatorPreview.Services;

public sealed class PreviewConfigStore
{
	private readonly string _projectRoot;

	private readonly string _softwareRoot;

	private readonly string _dataRoot;

	private readonly string _configPath;

	private readonly string _productionConfigPath;

	private string _replayDir;

	public string ProjectRoot => _projectRoot;

	public string SoftwareRoot => _softwareRoot;

	public string DataRoot => _dataRoot;

	public string ConfigPath => _configPath;

	public string RuntimeOutputDirectory => ReadRuntimeOutputDirectory();

	public string LogDirectory => Path.Combine(RuntimeOutputDirectory, "logs");

	public PreviewConfigStore()
	{
		_projectRoot = Path.GetFullPath(AppContext.BaseDirectory);
		_softwareRoot = FindSoftwareRoot(_projectRoot);
		_dataRoot = Path.Combine(_softwareRoot, "data");
		_configPath = Path.Combine(_dataRoot, "runtime_config.json");
		_productionConfigPath = Path.Combine(_softwareRoot, "config.json");
		_replayDir = ReadReplayDirectory();
		Directory.CreateDirectory(_dataRoot);
		Save(Load());
	}

	private string ReadRuntimeOutputDirectory()
	{
		try
		{
			string text = (JsonNode.Parse(File.ReadAllText(_configPath))?.AsObject())?["output_dir"]?.GetValue<string>();
			if (!string.IsNullOrWhiteSpace(text))
			{
				return ToAbsolute(text, _dataRoot);
			}
		}
		catch (JsonException)
		{
		}
		return Path.Combine(_softwareRoot, "data");
	}

	private string ReadReplayDirectory()
	{
		if (!File.Exists(_configPath))
		{
			return Path.Combine(_softwareRoot, "samples");
		}
		try
		{
			string text = (JsonNode.Parse(File.ReadAllText(_configPath))?.AsObject())?["replay_dir"]?.GetValue<string>();
			if (!string.IsNullOrWhiteSpace(text))
			{
				return ToAbsolute(text, _dataRoot);
			}
		}
		catch (JsonException)
		{
		}
		return Path.Combine(_softwareRoot, "samples");
	}

	public PreviewSettings Load()
	{
		JsonObject jsonObject = JsonNode.Parse(File.ReadAllText(_productionConfigPath))?.AsObject() ?? throw new InvalidDataException("正式配置文件不是有效的JSON对象。");
		if (File.Exists(_configPath))
		{
			try
			{
				JsonNode.Parse(File.ReadAllText(_configPath))?.AsObject();
			}
			catch (JsonException)
			{
			}
		}
		JsonObject jsonObject2 = jsonObject["camera"]?.AsObject() ?? new JsonObject();
		JsonObject jsonObject3 = jsonObject["model"]?.AsObject() ?? new JsonObject();
		JsonObject jsonObject4 = jsonObject["plc"]?.AsObject() ?? new JsonObject();
		string[] allowedTypes = ((jsonObject["allowed_types"] is JsonArray source) ? (from item in source
			select item?.GetValue<string>() ?? "" into item
			where !string.IsNullOrWhiteSpace(item)
			select item).ToArray() : new string[2] { "top1小R", "top2" });
		double value = jsonObject3["algorithm1_target_confidence"]?.GetValue<double>() ?? jsonObject3["algorithm1_top1_confidence"]?.GetValue<double>() ?? 0.5;
		Dictionary<string, double> dictionary = new Dictionary<string, double>(StringComparer.Ordinal)
		{
			["top1大L"] = value,
			["top1大R"] = value,
			["top1小L"] = value,
			["top1小R"] = value,
			["top2"] = jsonObject3["algorithm1_top2_confidence"]?.GetValue<double>() ?? 0.6
		};
		if (jsonObject3["algorithm1_class_confidence"] is JsonObject jsonObject5)
		{
			string[] array = dictionary.Keys.ToArray();
			foreach (string text in array)
			{
				if (jsonObject5[text] is JsonValue jsonValue && jsonValue.TryGetValue<double>(out var value2))
				{
					dictionary[text] = value2;
				}
			}
		}
		return new PreviewSettings(jsonObject["source_mode"]?.GetValue<string>() ?? "folder", jsonObject2["serial"]?.GetValue<string>() ?? "", jsonObject2["mvs_import_dir"]?.GetValue<string>() ?? "vendor/MVS/MvImport", ToAbsolute(jsonObject["replay_dir"]?.GetValue<string>() ?? "samples", _softwareRoot), ToAbsolute(jsonObject["raw_dir"]?.GetValue<string>() ?? Path.Combine(_dataRoot, "runtime-output", "source"), _softwareRoot), ToAbsolute(jsonObject["result_dir"]?.GetValue<string>() ?? Path.Combine(_dataRoot, "runtime-output", "results"), _softwareRoot), jsonObject2["exposure_time_us"]?.GetValue<double>() ?? 4000.0, jsonObject2["gain"]?.GetValue<double>() ?? 6.0, jsonObject3["confidence"]?.GetValue<double>() ?? 0.25, dictionary, jsonObject3["algorithm1_candidate_zone_dx_ratio"]?.GetValue<double>() ?? 1.32, jsonObject3["algorithm1_candidate_zone_dy_ratio"]?.GetValue<double>() ?? (-0.94), jsonObject3["algorithm1_candidate_zone_width_ratio"]?.GetValue<double>() ?? 0.9, jsonObject3["algorithm1_candidate_zone_height_ratio"]?.GetValue<double>() ?? 0.7, jsonObject["retention_days"]?.GetValue<int>() ?? 30, jsonObject["retention_max_gb"]?.GetValue<double>() ?? 20.0, jsonObject4["bind_host"]?.GetValue<string>() ?? "192.168.6.103", jsonObject4["port"]?.GetValue<int>() ?? 2000, jsonObject4["unit_id"]?.GetValue<int>() ?? 1, jsonObject4["default_recipe"]?.GetValue<int>() ?? 2, jsonObject4["recipe_address"]?.GetValue<int>() ?? 0, jsonObject4["result_address"]?.GetValue<int>() ?? 1, jsonObject4["angle_address"]?.GetValue<int>() ?? 2, jsonObject4["trigger_on_write"]?.GetValue<bool>() ?? true, allowedTypes);
	}

	public void SaveSourceMode(string mode)
	{
		if ((!(mode == "folder") && !(mode == "mvs")) || 1 == 0)
		{
			throw new InvalidDataException("无效的输入模式。");
		}
		JsonObject jsonObject = JsonNode.Parse(File.ReadAllText(_productionConfigPath))?.AsObject() ?? throw new InvalidDataException("正式配置文件不是有效的JSON对象。");
		jsonObject["source_mode"] = mode;
		jsonObject["camera"].AsObject()["enabled"] = mode == "mvs";
		File.WriteAllText(_productionConfigPath, jsonObject.ToJsonString(new JsonSerializerOptions
		{
			WriteIndented = true
		}));
		Save(Load());
	}

	public void Save(PreviewSettings settings, bool saveProduction = false, bool writeRuntime = true)
	{
		JsonObject jsonObject = JsonNode.Parse(File.ReadAllText(_productionConfigPath))?.AsObject() ?? throw new InvalidDataException("正式配置文件不是有效的JSON对象。");
		jsonObject["source_mode"] = settings.SourceMode;
		_replayDir = ToAbsolute(settings.ReplayDir, _softwareRoot);
		jsonObject["replay_dir"] = ToStoredPath(_replayDir, _softwareRoot);
		jsonObject["raw_dir"] = ToStoredPath(settings.RawDir, _softwareRoot);
		jsonObject["result_dir"] = ToStoredPath(settings.ResultDir, _softwareRoot);
		int retentionDays = settings.RetentionDays;
		if ((retentionDays < 1 || retentionDays > 3650) ? true : false)
		{
			throw new InvalidDataException("数据与日志保留天数必须在1到3650天之间。");
		}
		double retentionMaxGb = settings.RetentionMaxGb;
		if ((retentionMaxGb < 0.01 || retentionMaxGb > 10000.0) ? true : false)
		{
			throw new InvalidDataException("数据目录最大容量必须在0.01到10000 GB之间。");
		}
		jsonObject["retention_days"] = settings.RetentionDays;
		jsonObject["retention_max_gb"] = settings.RetentionMaxGb;
		JsonObject jsonObject2 = jsonObject["camera"].AsObject();
		jsonObject2["enabled"] = settings.SourceMode == "mvs";
		jsonObject2["serial"] = settings.CameraSerial.Trim();
		jsonObject2["mvs_import_dir"] = ToStoredPath(settings.MvsImportDir, _softwareRoot);
		jsonObject2["exposure_time_us"] = settings.ExposureUs;
		jsonObject2["gain"] = settings.Gain;
		JsonObject jsonObject3 = jsonObject["model"].AsObject();
		jsonObject3["confidence"] = settings.Confidence;
		jsonObject3["algorithm1_class_confidence"] = JsonSerializer.SerializeToNode(settings.ClassConfidence);
		jsonObject3["algorithm1_candidate_zone_dx_ratio"] = settings.Top1ZoneDxRatio;
		jsonObject3["algorithm1_candidate_zone_dy_ratio"] = settings.Top1ZoneDyRatio;
		jsonObject3["algorithm1_candidate_zone_width_ratio"] = settings.Top1ZoneWidthRatio;
		jsonObject3["algorithm1_candidate_zone_height_ratio"] = settings.Top1ZoneHeightRatio;
		jsonObject["allowed_types"] = JsonSerializer.SerializeToNode(settings.AllowedTypes.ToArray());
		JsonObject jsonObject4 = jsonObject["plc"].AsObject();
		jsonObject4["bind_host"] = settings.PlcHost.Trim();
		jsonObject4["port"] = settings.PlcPort;
		jsonObject4["unit_id"] = settings.UnitId;
		jsonObject4["default_recipe"] = settings.DefaultRecipe;
		jsonObject4["recipe_address"] = settings.RecipeAddress;
		jsonObject4["result_address"] = settings.ResultAddress;
		jsonObject4["angle_address"] = settings.AngleAddress;
		if (saveProduction)
		{
			File.WriteAllText(_productionConfigPath, jsonObject.ToJsonString(new JsonSerializerOptions
			{
				WriteIndented = true
			}));
		}
		if (writeRuntime)
		{
			jsonObject["replay_dir"] = ToRelativePath(_replayDir, _dataRoot);
			jsonObject["output_dir"] = ".";
			jsonObject["raw_dir"] = ToRelativePath(settings.RawDir, _dataRoot);
			jsonObject["result_dir"] = ToRelativePath(settings.ResultDir, _dataRoot);
			jsonObject2["mvs_import_dir"] = ToRelativePath(ToAbsolute(settings.MvsImportDir, _softwareRoot), _dataRoot);
			jsonObject3["model_path"] = ToRelativePath(ToAbsolute(jsonObject3["model_path"]?.GetValue<string>() ?? "models/station3.onnx", _softwareRoot), _dataRoot);
			jsonObject3["script_path"] = ToRelativePath(ToAbsolute(jsonObject3["script_path"]?.GetValue<string>() ?? "station3_app/algorithm/entry.py", _softwareRoot), _dataRoot);
			File.WriteAllText(_configPath, jsonObject.ToJsonString(new JsonSerializerOptions
			{
				WriteIndented = true
			}));
		}
	}

	private static string ToAbsolute(string path, string basePath)
	{
		return Path.GetFullPath(Path.IsPathRooted(path) ? path : Path.Combine(basePath, path));
	}

	private static string ToStoredPath(string path, string basePath)
	{
		string text = ToAbsolute(path, basePath);
		string relativePath = Path.GetRelativePath(basePath, text);
		if (relativePath != ".." && !relativePath.StartsWith($"..{Path.DirectorySeparatorChar}", StringComparison.Ordinal))
		{
			return relativePath.Replace(Path.DirectorySeparatorChar, '/');
		}
		return text;
	}

	private static string ToRelativePath(string path, string basePath)
	{
		return Path.GetRelativePath(basePath, ToAbsolute(path, basePath)).Replace(Path.DirectorySeparatorChar, '/');
	}

	private static string FindSoftwareRoot(string startPath)
	{
		for (DirectoryInfo directoryInfo = new DirectoryInfo(startPath); directoryInfo != null; directoryInfo = directoryInfo.Parent)
		{
			if (File.Exists(Path.Combine(directoryInfo.FullName, "config.json")) && Directory.Exists(Path.Combine(directoryInfo.FullName, "station3_app")))
			{
				return directoryInfo.FullName;
			}
		}
		throw new DirectoryNotFoundException("未找到工位3软件根目录，请确认安装文件完整。 ");
	}
}
