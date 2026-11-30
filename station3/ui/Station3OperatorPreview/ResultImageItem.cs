using System.Text.Json.Nodes;
using System.Windows.Media;

namespace Station3OperatorPreview;

public sealed record ResultImageItem(string FileName, string Summary, string Path, ImageSource Thumbnail, JsonObject? Result);
