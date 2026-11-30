using System;
using System.IO;
using System.Linq;
using System.Text.Json.Nodes;

namespace Station3OperatorPreview;

public sealed record HistoryRow(string Date, string Time, string Request, string Recipe, string Decision, string ClassName, string Angle, string Elapsed, string Reason, string Source)
{
	private static string FormatRequest(JsonObject node)
	{
		if (!int.TryParse(node["request_id"]?.ToString(), out var result))
		{
			return "—";
		}
		return result.ToString("000000");
	}

	public static HistoryRow FromJson(JsonObject node)
	{
		string date = FormatDate(node["created_at"]?.GetValue<string>());
		string time = FormatTime(node["created_at"]?.GetValue<string>());
		string request = FormatRequest(node);
		string recipe = RecipeLabel(node["recipe"]?.GetValue<string>());
		object obj = node["result"]?.GetValue<string>();
		if (obj == null)
		{
			JsonNode? jsonNode = node["ok"];
			obj = ((jsonNode != null && jsonNode.GetValue<bool>()) ? "OK" : "NG");
		}
		return new HistoryRow(date, time, request, recipe, (string)obj, node["class_name"]?.GetValue<string>() ?? "—", string.IsNullOrWhiteSpace(node["angle"]?.ToString()) ? "—" : (node["angle"].ToString() + "°"), (node["elapsed_ms"] == null) ? "—" : $"{node["elapsed_ms"].GetValue<double>() / 1000.0:0.00} s", node["reason"]?.GetValue<string>() ?? "—", Path.GetFileName(node["source"]?.GetValue<string>() ?? node["image"]?.GetValue<string>() ?? "离线闭环日志"));
	}

	private static string RecipeLabel(string? value)
	{
		switch (value?.Trim().ToLowerInvariant())
		{
		case "top2":
		case "2":
			return "圆形底座（Top2）";
		case "top1":
		case "1":
			return "异形底座（Top1）";
		default:
			return value ?? "—";
		}
	}

	private static string FormatDate(string? value)
	{
		if (!string.IsNullOrWhiteSpace(value) && DateTimeOffset.TryParse(value, out var result))
		{
			return result.ToLocalTime().ToString("yyyy-MM-dd");
		}
		return DateTime.Today.ToString("yyyy-MM-dd");
	}

	private static string FormatTime(string? value)
	{
		if (!string.IsNullOrWhiteSpace(value) && DateTimeOffset.TryParse(value, out var result))
		{
			return result.ToLocalTime().ToString("HH:mm:ss");
		}
		return DateTime.Now.ToString("HH:mm:ss");
	}

	public string ToSearchString()
	{
		return $"{Date} {Time} {Request} {Recipe} {Decision} {ClassName} {Angle} {Elapsed} {Reason} {Source}";
	}

	public string ToCsv()
	{
		return string.Join(",", new string[10] { Date, Time, Request, Recipe, Decision, ClassName, Angle, Elapsed, Reason, Source }.Select(Escape));
	}

	private static string Escape(string value)
	{
		return "\"" + value.Replace("\"", "\"\"") + "\"";
	}
}
