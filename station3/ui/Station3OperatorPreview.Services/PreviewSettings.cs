using System.Collections.Generic;

namespace Station3OperatorPreview.Services;

public sealed record PreviewSettings(string SourceMode, string CameraSerial, string MvsImportDir, string ReplayDir, string RawDir, string ResultDir, double ExposureUs, double Gain, double Confidence, IReadOnlyDictionary<string, double> ClassConfidence, double Top1ZoneDxRatio, double Top1ZoneDyRatio, double Top1ZoneWidthRatio, double Top1ZoneHeightRatio, int RetentionDays, double RetentionMaxGb, string PlcHost, int PlcPort, int UnitId, int DefaultRecipe, int RecipeAddress, int ResultAddress, int AngleAddress, bool TriggerOnWrite, IReadOnlyList<string> AllowedTypes);
