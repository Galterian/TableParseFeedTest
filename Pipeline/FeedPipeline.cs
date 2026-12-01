using Com.Dowjones.CopyFlow.Helper;
using Com.Dowjones.Ucpp.DynamoDb;
using Com.Dowjones.Ucpp.JsonLogic.Net;
using Com.Dowjones.Ucpp.JsonLogic.Net.Feeds.ABM;
using Com.Dowjones.Ucpp.JsonLogic.Net.InterchangeStory.Configuration;
using Com.Dowjones.Ucpp.JsonLogic.Net.UcppEnricherOperations.Ada;
using Com.Dowjones.Ucpp.JsonLogic.Net.UcppStoryProducerOperations;
using Com.Dowjones.Ucpp.Logging;
using Com.Dowjones.Ucpp.Mesh.Service.Services;
using Com.Dowjones.Ucpp.Payloads.Payloads.ManifestPayloads.Normalizers;
using Com.Dowjones.Ucpp.ServiceConfiguration.Services;
using Grpc.Core;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;
using static Com.Dowjones.Ucpp.JsonLogic.Net.UcppStoryProducerOperations.StoryOperationConstants.JsonLogicInputKeys;
using TableParseUcppService = Com.Dowjones.Ucpp.TableParse.GRPC.UcppService;

namespace TableParseFeedTest.Pipeline;

public class PipelineResult
{
    public Dictionary<string, NormalizerValue> NormalizedData { get; set; } = new();
    public Dictionary<string, string> EnrichedData { get; set; } = new();
    public List<UcppStory> Stories { get; set; } = new();
    public List<TableParseCall> TableParseCalls { get; set; } = new();
    public List<string> Notes { get; } = new();
}

/// <summary>
/// Normalizer -> Enricher -> Story producer for one input file, with the real JsonLogic operation
/// managers and the real ucpp-enricher Processor. Only the transport between the hops is replaced.
/// </summary>
public class FeedPipeline
{
    private readonly UcppManifest _manifest;
    private readonly List<object> _storyRules;
    private readonly IReadOnlyDictionary<string, JObject> _lookupTables;
    private readonly string _databasePath;
    private readonly bool _managedEngine;
    private readonly string? _modulesDirectory;
    private readonly string? _compareConfigPath;
    private readonly string? _serviceManagedConfigPath;

    public FeedPipeline(UcppManifest manifest, List<object> storyRules, IReadOnlyDictionary<string, JObject> lookupTables, string databasePath,
        bool managedEngine = false, string? modulesDirectory = null, string? compareConfigPath = null,
        string? serviceManagedConfigPath = null)
    {
        _serviceManagedConfigPath = serviceManagedConfigPath;
        _compareConfigPath = compareConfigPath;
        _modulesDirectory = modulesDirectory;
        _manifest = manifest;
        _storyRules = storyRules;
        _lookupTables = lookupTables;
        _databasePath = databasePath;
        _managedEngine = managedEngine;
    }

    public async Task<PipelineResult> RunAsync(byte[] contents, Metadata headers)
    {
        var result = new PipelineResult();
        var logging = LogProxy.Create<ILogging<EvaluateOperators>>();
        var parserTableParse = _compareConfigPath != null
            ? LocalParserTableParse.Comparing(_databasePath, _compareConfigPath)
            : _serviceManagedConfigPath != null
                ? LocalParserTableParse.ServiceManaged(_databasePath, _serviceManagedConfigPath)
                : new LocalParserTableParse(_databasePath, _managedEngine);
        var router = new InProcessRouter(parserTableParse, LogProxy.Create<IScopedLogging<TableParseUcppService>>());

        var normalizerRoute = FindRoute(_manifest.Routes, "normalizer")
            ?? throw new InvalidOperationException($"Manifest '{_manifest.Id}' has no Normalizer route");
        var enricherRoute = FindRoute(normalizerRoute.Routes, "enricher")
            ?? throw new InvalidOperationException($"Manifest '{_manifest.Id}' has no Enricher route under the Normalizer");

        // --- ucpp-normalizer: Services/NomralizerService.ExecuteJsonLogic
        Console.WriteLine("[normalizer] manifest normalization rules (normalize-xml -> in-process xmlprocessor)");
        var normalizerOperations = new NormalizerOperationManager(router, logging, null!, null!, null!);
        var normalizerData = new JObject
        {
            { "content", contents },
            { "extractionFields", JsonConvert.SerializeObject(normalizerRoute.Normalization.ExtractionFields) }
        };
        var (normalizerPayload, _) = await new JsonLogicEvaluator(normalizerOperations)
            .JsonLogicProcessorAsync(normalizerData, normalizerRoute.Normalization.Rules, headers);
        result.NormalizedData = normalizerPayload.NormalizedData.ToDictionary(x => x.Key, x => x.Value);
        Console.WriteLine($"             {result.NormalizedData.Count} extraction fields");

        // --- ucpp-enricher: GRPC/UcppService.PerformProcessing -> Services/Processor.Process
        Console.WriteLine("[enricher]   manifest enrichment rules (tableparse -> ucpp-tableparse HtmlParser -> wrapper -> libTableParser.so)");
        var enricherOperations = CreateEnricherOperations(router, logging, _modulesDirectory);
        OfflineOperators.Register(enricherOperations, _lookupTables, result.Notes);
        var enrichment = await new Processor(new JsonLogicEvaluator(enricherOperations))
            .Process(result.NormalizedData, enricherRoute.Enrichment, headers);
        result.EnrichedData = new Dictionary<string, string>(enrichment.EnrichedData);
        // Compare: the managed runs are in the background; wait for them so their log lines are in services.log.
        if (parserTableParse.Comparison is { } comparison && !comparison.Drain(TimeSpan.FromMinutes(10)))
        {
            Console.WriteLine("             managed comparisons did not finish in 10 min");
        }
        result.TableParseCalls = router.TableParseCalls;
        Console.WriteLine($"             {router.TableParseCalls.Count} tableparse calls, {router.TableParseCalls.Count(c => c.Response.ContainsKey("error"))} failed");

        // --- ucpp-storyproducer: Services/PostEnrichmentProcessor.CreateData + Services/StoryEvaluator.Evaluate
        Console.WriteLine("[story]      story rules (parser-feedback-content -> NDF)");
        var storyData = CreateStoryData(result.EnrichedData, headers);
        var storyOperations = new StoryProducerOperationManager(null!, InterchangeStoryConfig, new Sha256HashService(), logging, new CopyflowSequenceGenerator(), null!);
        OfflineOperators.RegisterStory(storyOperations, result.Notes);
        result.Stories = (await new JsonLogicEvaluator(storyOperations).EvaluateAsync<UcppStory>(_storyRules, storyData, headers)).ToList();
        Console.WriteLine($"             {result.Stories.Count} stories");

        return result;
    }

    // ucpp-storyproducer's InterchangeStory:HeadlinePrefix (appsettings, not in this workspace); interchange-story
    // writes it as "<prefix> <headline> - <transmission time>". Value taken from the int regression outputs
    // (ucpp-files-test-automation Files/int/ftx/.../outputs/ucpp: "UCPP - RTN Interchange Message -  Fitch ...").
    private static readonly InterchangeStoryConfig InterchangeStoryConfig = new() { HeadlinePrefix = "UCPP - RTN Interchange Message -" };

    private static EnricherOperationManager CreateEnricherOperations(InProcessRouter router, ILogging<EvaluateOperators> logging, string? modulesDirectory)
        => new(
            router,
            new AbmEnricher(new OfflineCodeFilterCache()),                  // ABM; the other feed enrichers:
            null!, null!, null!, null!, null!, null!, null!, null!,         // ECB, SCOM, MOFPF, DGAP, DCE
            null!, null!, null!, null!,                                     // html-to-text, lookup, ISIN, WSJ executors
            null!,                                                          // Redis
            new OfflineModuleRulesCache(modulesDirectory),                  // use-module
            logging,
            null!, null!, null!,                                            // YOM/Giants
            NoopProxy.Create<IAlertService>(), NoopProxy.Create<ISlackNotificationService>(), // ADA validation failures
            null!, null!,                                                   // TDNet, DynamoDB
            null!, null!, null!, null!, null!,                              // INFG, comparison values, Korean earnings
            new Sha256HashService(),
            new CapiToHtmlConverter(), null!, new HtmlValidatorService(),   // generate-ada-content; HK earnings
            null!, null!,                                                   // S3, regional config
            new CopyflowSequenceGenerator(),
            null!);

    // ucpp-enricher UcppService builds a UcppDocument from these keys; the story producer then
    // folds it back into the data dictionary.
    private static Dictionary<string, string> CreateStoryData(Dictionary<string, string> enrichedData, Metadata headers)
    {
        var data = new Dictionary<string, string>(enrichedData);
        enrichedData.TryGetValue("headline", out var headline);
        enrichedData.TryGetValue("body", out var body);
        enrichedData.TryGetValue("codelines", out var codeLines);
        enrichedData.TryGetValue("routing", out var routing);

        if (!string.IsNullOrEmpty(headline)) data.SetStoryData(HEADLINE, headline);
        if (!string.IsNullOrEmpty(body)) data.SetStoryData(BODY, body);
        var codes = codeLines?.Split(" ").ToList() ?? new List<string>();
        if (codes.Any()) data.SetStoryData(CODE_LINES, string.Join(" ", codes));
        if (!string.IsNullOrEmpty(routing)) data.SetStoryData(ROUTING, routing);
        data.SetStoryData(PROVIDER, headers.GetValue("x-dj-ucpp-provider-symbol"));
        return data;
    }

    private static Route? FindRoute(IEnumerable<Route>? routes, string type)
        => routes?.FirstOrDefault(r => string.Equals(r.Type, type, StringComparison.OrdinalIgnoreCase));
}
