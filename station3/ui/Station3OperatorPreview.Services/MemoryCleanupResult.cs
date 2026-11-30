namespace Station3OperatorPreview.Services;

public sealed record MemoryCleanupResult(int ManagedCollections, bool WorkingSetTrimmed);
