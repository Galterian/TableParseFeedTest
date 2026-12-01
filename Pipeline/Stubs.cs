using System.Reflection;
using System.Security.Cryptography;
using System.Text;
using Com.Dowjones.Ucpp.DynamoDb;
using Com.Dowjones.Ucpp.DynamoDb.Entities;
using Com.Dowjones.Ucpp.JsonLogic.Net;
using Com.Dowjones.Ucpp.JsonLogic.Net.Services;
using Com.Dowjones.Ucpp.JsonLogic.Net.UcppEnricherExecutors;
using Newtonsoft.Json;
using Newtonsoft.Json.Linq;

namespace TableParseFeedTest.Pipeline;

/// <summary>
/// Implements any of the UCPP logging interfaces (ILogging&lt;T&gt;, IScopedLogging&lt;T&gt;) by forwarding
/// the message argument to a log file, and to the console for warnings and errors.
/// </summary>
public class LogProxy : DispatchProxy
{
    public static TextWriter? LogFile { get; set; }
    public static bool Verbose { get; set; }

    public static T Create<T>() where T : class => Create<T, LogProxy>();

    protected override object? Invoke(MethodInfo? targetMethod, object?[]? args)
    {
        if (targetMethod == null || !targetMethod.Name.StartsWith("Log", StringComparison.Ordinal))
        {
            return null;
        }

        var level = targetMethod.Name[3..];
        var message = args?.FirstOrDefault() as string ?? string.Empty;
        LogFile?.WriteLine($"[{level}] {message}");
        if (Verbose || level is "Error" or "Fatal")
        {
            var oneLine = message.Length > 400 ? message[..400] + "..." : message;
            Console.WriteLine($"  [{level}] {oneLine}");
        }
        return null;
    }
}

public class Sha256HashService : IHashService
{
    public string Create(string content)
        => Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(content ?? string.Empty))).ToLowerInvariant();

    public string GetEllipsis(string hash) => hash.Length > 8 ? hash[..8] + "..." : hash;
}

/// <summary>
/// Offline replacements for the enricher operators that need Redis/DynamoDB. They only feed codelines
/// and RTNS components, never the body that tableparse produces.
/// </summary>
public static class OfflineOperators
{
    public static void Register(EvaluateOperators operators, IReadOnlyDictionary<string, JObject> lookupTables, List<string> notes)
    {
        Replace(operators, "lookup", async (p, args, data, headers) =>
        {
            var (value, table, column) = await LookupArguments(p, args, data, headers);
            var found = TryLookup(lookupTables, table, value, column, out var result);
            if (!found)
            {
                notes.Add($"lookup '{value}' in {table}.{column}: not in the offline lookup file, returned \"\"");
            }
            return result;
        });

        Replace(operators, "lookup-exists", async (p, args, data, headers) =>
        {
            var (value, table, column) = await LookupArguments(p, args, data, headers);
            return TryLookup(lookupTables, table, value, column, out _);
        });

        // EnricherOperationManager's version allocates from a Redis INCRBY counter. The E/ codes it
        // produces are dropped by the regression comparison (RemoveDynamicCodes).
        Replace(operators, "chaining-code", async (p, args, data, headers) =>
        {
            var prefix = (await p.ApplyAsync(args[0], data, headers))?.ToString() ?? string.Empty;
            return $"{prefix}00000";
        });

        // RakeOperation.cs drops the codes listed in the provider's code filter (ucpp-codefilter, not in
        // git) and throws when that list is empty. Offline the list is empty, so the codes pass through.
        Replace(operators, "rake", async (p, args, data, headers) =>
        {
            var codes = (await p.ApplyAsync(args[0], data, headers))?.ToString() ?? string.Empty;
            notes.Add("rake: no offline code filter, codes left unfiltered");
            return string.Join(" ", codes.Split(" ", StringSplitOptions.RemoveEmptyEntries));
        });

        Replace(operators, "rake-list", async (p, args, data, headers) =>
        {
            var codeline = (await p.ApplyAsync(args[0], data, headers))?.ToString();
            if (string.IsNullOrEmpty(codeline)) return codeline!;
            List<string> codes;
            try { codes = System.Text.Json.JsonSerializer.Deserialize<List<string>>(codeline) ?? new(); }
            catch (Exception) { codes = new() { codeline }; }
            notes.Add("rake-list: no offline code filter, codes left unfiltered");
            return codes.AsEnumerable();
        });
    }

    /// <summary>Story producer operators that are not deterministic.</summary>
    public static void RegisterStory(EvaluateOperators operators, List<string> notes)
    {
        // RtnsChannelCodeOperation.cs appends a random channel 1..N to the routing code (UCPP_GBL -> UCPP_GBL1..8),
        // which would make two runs of the same input differ. Offline it is always channel 1.
        Replace(operators, "rtns-channel-code", async (p, args, data, headers) =>
        {
            var routingCode = await p.ApplyAsync(args[0], data, headers);
            if (args.Length > 1 && await p.ApplyAsync(args[1], data, headers) != null)
            {
                notes.Add("rtns-channel-code: random channel replaced by 1");
                return $"{routingCode}1";
            }
            return routingCode;
        });
    }

    private static void Replace(EvaluateOperators operators, string name,
        Func<IProcessJsonLogic, JToken[], object, object, Task<object>> operation)
    {
        operators.DeleteOperator(name);
        operators.AddOperator(name, operation);
    }

    private static async Task<(string Value, string Table, string Column)> LookupArguments(
        IProcessJsonLogic p, JToken[] args, object data, object headers)
    {
        var value = (await p.ApplyAsync(args[0], data, headers))?.ToString() ?? string.Empty;
        var table = args.Length > 1 ? (await p.ApplyAsync(args[1], data, headers))?.ToString() ?? string.Empty : string.Empty;
        var column = args.Length > 2 ? (await p.ApplyAsync(args[2], data, headers))?.ToString() ?? string.Empty : string.Empty;
        return (value, table, column);
    }

    private static bool TryLookup(IReadOnlyDictionary<string, JObject> tables, string table, string key, string column, out string result)
    {
        result = string.Empty;
        if (!tables.TryGetValue(table, out var rows) || rows[key] is not JObject row)
        {
            return false;
        }
        result = row[column]?.ToString() ?? string.Empty;
        return true;
    }
}

/// <summary>
/// Implements a service interface whose calls only report outward (alerts, Slack): every method is a
/// no-op returning a completed Task or the default value.
/// </summary>
public class NoopProxy : DispatchProxy
{
    public static T Create<T>() where T : class => Create<T, NoopProxy>();

    protected override object? Invoke(MethodInfo? targetMethod, object?[]? args)
    {
        var type = targetMethod?.ReturnType;
        if (type == null || type == typeof(void)) return null;
        if (type == typeof(Task)) return Task.CompletedTask;
        if (type.IsGenericType && type.GetGenericTypeDefinition() == typeof(Task<>))
        {
            var inner = type.GetGenericArguments()[0];
            return typeof(Task).GetMethod(nameof(Task.FromResult))!.MakeGenericMethod(inner)
                .Invoke(null, new[] { inner.IsValueType ? Activator.CreateInstance(inner) : null });
        }
        return type.IsValueType ? Activator.CreateInstance(type) : null;
    }
}

/// <summary>The IUcppCache side of the offline caches: always loaded, nothing to refresh.</summary>
public abstract class OfflineCache : Com.Dowjones.Ucpp.Common.Services.IUcppCache
{
    public bool IsLoaded() => true;
    public Task Refresh() => Task.CompletedTask;
    public Task RefreshFromRedis() => Task.CompletedTask;
}

/// <summary>
/// ModuleRulesCache (Redis <c>ucpp-module-rules</c>, filled from DynamoDB) read straight from the module
/// definitions it is deployed from: <c>ucpp-management/configs/int/us/modules/**/*.json</c>, keyed by "id".
/// </summary>
public class OfflineModuleRulesCache : OfflineCache, IModuleRulesCache
{
    private readonly Dictionary<string, UcppModuleRules> _modules = new();

    public OfflineModuleRulesCache(string? modulesDirectory)
    {
        if (string.IsNullOrEmpty(modulesDirectory) || !Directory.Exists(modulesDirectory)) return;
        foreach (var path in Directory.GetFiles(modulesDirectory, "*.json", SearchOption.AllDirectories))
        {
            var module = JsonConvert.DeserializeObject<UcppModuleRules>(File.ReadAllText(path));
            if (!string.IsNullOrEmpty(module?.Id)) _modules[module.Id] = module;
        }
    }

    public UcppModuleRules Get(string moduleName) => _modules.GetValueOrDefault(moduleName)!;
}

/// <summary>
/// ProviderCodeFilterRedisCache (Redis <c>ucpp-codefilter</c>, from DynamoDB). The table is not in git, so
/// it is empty here: ABM coding and <c>rake</c> filter nothing. Only codelines are affected.
/// </summary>
public class OfflineCodeFilterCache : OfflineCache, IProviderCodeFilterRedisCache
{
    public UcppProvidersCodeFilter Get(string providerSymbol, string exchange) => null!;
    public List<UcppProvidersCodeFilter> GetList(string providerSymbol) => new();
}
