using System;
using System.IO;

namespace cartservice.cartstore
{
    internal static class Probe
    {
        public static string ActiveCase(string user)
        {
            var path = Environment.GetEnvironmentVariable("BOUTIQUE_PROBE_CONTROL");
            if (string.IsNullOrEmpty(path) || !user.StartsWith("b05e0001-", StringComparison.Ordinal))
                return "";
            try
            {
                var parts = File.ReadAllText(path).Split(' ');
                var now = DateTimeOffset.UtcNow.ToUnixTimeSeconds();
                if (parts.Length == 2 && long.TryParse(parts[1], out var start)
                    && start <= now && start > now - 60)
                    return parts[0];
            }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
            return "";
        }
    }
}
