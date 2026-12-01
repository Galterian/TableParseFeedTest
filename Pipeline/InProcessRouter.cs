using Com.Dowjones.Pib.UCPP.Protos;
using Com.Dowjones.Ucpp.Common.Extensions;
using Com.Dowjones.Ucpp.Logging;
using Com.Dowjones.Ucpp.Payloads.Payloads.BasePayloads;
using Com.Dowjones.Ucpp.Payloads.Payloads.BasicPayloads.HtmlToText;
using Com.Dowjones.Ucpp.Payloads.Payloads.BasicPayloads.JsonProcessor;
using Com.Dowjones.Ucpp.Payloads.Payloads.BasicPayloads.XmlProcessor;
using Com.Dowjones.Ucpp.Processors.Json;
using Com.Dowjones.Ucpp.Processors.Xml.Html;
using Com.Dowjones.Ucpp.Processors.Xml.Xml;
using Com.Dowjones.Ucpp.Processors.Xml.XmlV2;
using Com.Dowjones.Ucpp.Processors.Xml.Xsl;
using Com.Dowjones.Ucpp.Routing;
using Com.Dowjones.Ucpp.Routing.Transactions;
using Com.Dowjones.Ucpp.TableParse.Diagnostics;
using Com.Dowjones.Ucpp.TableParse.Html;
using Grpc.Core;
using ProtoBuf;
using TableParseUcppService = Com.Dowjones.Ucpp.TableParse.GRPC.UcppService;

namespace TableParseFeedTest.Pipeline;

public record TableParseCall(TableParsePayload Payload, Dictionary<string, string> Response, IReadOnlyList<string> NativeCalls,
    IReadOnlyList<CapturedStep> Steps);

/// <summary>
/// Stands in for the gRPC router of the normalizer and the enricher. Instead of calling the
/// ucpp-xmlprocessor / ucpp-jsonprocessor / ucpp-tableparse pods it answers in-process with their
/// code, with the same response shape (<c>x-response</c> protobuf for XmlProcessorOutput and
/// JsonProcessorOutput, the raw <c>text</c>/<c>ada</c>/<c>x2e</c> map for TableParse).
/// </summary>
public class InProcessRouter : IBasicRouter
{
    // ucpp-common CommonConstants: what every caller sees for a tableparse failure.
    private const string TableParseErrorCode = "1259000";
    private const string ResponseKey = "x-response";

    private readonly HtmlParser _htmlParser;
    private readonly LocalParserTableParse _parserTableParse;
    private readonly IScopedLogging<TableParseUcppService> _tableParseLogging;

    // The services' Startup registrations, without the DI container.
    private readonly XmlProcessorV2 _xmlProcessor = new(new SymbolService(), LogProxy.Create<IScopedLogging<XmlProcessorV2>>());
    private readonly HtmlProcessor _htmlProcessor = new(new SymbolService(), LogProxy.Create<IScopedLogging<HtmlProcessor>>());
    private readonly XslProcessor _xslProcessor = new(new XslTemplateService(LogProxy.Create<IScopedLogging<XslTemplateService>>()));

    public InProcessRouter(LocalParserTableParse parserTableParse, IScopedLogging<TableParseUcppService> tableParseLogging)
    {
        _parserTableParse = parserTableParse;
        // One instance, like the IHtmlParser singleton in ucpp-tableparse Startup: its lock is per instance.
        _htmlParser = new HtmlParser(parserTableParse, parserTableParse.Comparison);
        _tableParseLogging = tableParseLogging;
    }

    public List<TableParseCall> TableParseCalls { get; } = new();

    public Task<RoutingResponse> Route(IBasicPayload outputPayload, Metadata metadata, int timeoutMs = int.MaxValue)
        => PipelineRoute(outputPayload, metadata, timeoutMs);

    public async Task<RoutingResponse> PipelineRoute(IBasicPayload outputPayload, Metadata metadata, int timeoutMs = int.MaxValue)
    {
        return outputPayload switch
        {
            XmlProcessorPayload xml => XmlProcessor(xml, metadata),
            JsonProcessorPayload json => JsonProcessor(json),
            TableParsePayload tableParse => await TableParse(tableParse, metadata),
            _ => throw new NotSupportedException(
                $"No in-process handler for {outputPayload.GetType().Name} (ServiceType '{outputPayload.ServiceType}')")
        };
    }

    private RoutingResponse XmlProcessor(XmlProcessorPayload payload, Metadata metadata)
    {
        // ucpp-xmlprocessor GRPC/UcppService.PerformProcessing, after Validator.Validate. A throw fails the
        // pipeline here; the service would turn it into XmlDocumentParseError (1253150) on the reply.
        var sourceEncoding = metadata.TryGetSourceEncoding();
        XmlProcessorOutput output;
        if (payload.XmlQueries != null && payload.XmlQueries.Any())
        {
            var results = payload.UseHtmlParser
                ? _htmlProcessor.Process(payload.Contents, payload.XmlQueries, sourceEncoding)
                : _xmlProcessor.Process(payload.Contents, payload.XmlQueries, sourceEncoding);
            output = new XmlProcessorOutput(results.ToDictionary(x => x.Key, x => x.Value.ToList()));
        }
        else if (payload.XslTemplates != null && payload.XslTemplates.Any())
        {
            output = new XmlProcessorOutput(_xslProcessor.Process(payload.Contents, payload.XslTemplates, sourceEncoding));
        }
        else
        {
            throw new ArgumentNullException(string.Empty, "No XPathQueries or XSL templates found!");
        }
        return Response(output);
    }

    // ucpp-jsonprocessor GRPC/UcppService.PerformProcessing, after Validator.Validate.
    private static RoutingResponse JsonProcessor(JsonProcessorPayload payload)
        => Response(new JsonProcessorOutput(JsonHelper.ExtractData(payload)));

    private static RoutingResponse Response<T>(T output)
    {
        using var stream = new MemoryStream();
        Serializer.Serialize(stream, output);

        var response = new RoutingResponse(new(), new(), 0);
        response.Payload.Add(ResponseKey, Convert.ToBase64String(stream.ToArray()));
        return response;
    }

    private async Task<RoutingResponse> TableParse(TableParsePayload payload, Metadata metadata)
    {
        var response = new RoutingResponse(new(), new(), 0);
        var nativeCallsBefore = _parserTableParse.Calls.Count;
        var stepsBefore = _parserTableParse.Steps.Count;
        try
        {
            // Same call ucpp-tableparse GRPC/UcppService.PerformProcessing makes.
            var result = await _htmlParser.TableParseUsed(_tableParseLogging, metadata, payload, new TableParseMetrics());
            response.Payload.Add(result);
            TableParseCalls.Add(new(payload, result, _parserTableParse.Calls.Skip(nativeCallsBefore).ToList(),
                _parserTableParse.Steps.Skip(stepsBefore).ToList()));
        }
        catch (Exception ex)
        {
            // BaseUcppService turns the exception into an Error on the reply.
            response.Errors.Add(new Error { Code = TableParseErrorCode, Message = ex.ToString() });
            TableParseCalls.Add(new(payload, new() { ["error"] = ex.ToString() }, _parserTableParse.Calls.Skip(nativeCallsBefore).ToList(),
                _parserTableParse.Steps.Skip(stepsBefore).ToList()));
        }
        return response;
    }
}
