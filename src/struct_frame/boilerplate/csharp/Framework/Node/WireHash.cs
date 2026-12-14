using System;
using System.Collections.Generic;
using System.Linq;

namespace StructFrame.Node
{
    /// <summary>A package for <see cref="WireHash.Combine"/>: its id (0 when it has none),
    /// name and WIRE_HASH.</summary>
    public readonly record struct WirePackage(byte PackageId, string Name, uint WireHash);

    /// <summary>Wire hashes of several packages together.</summary>
    public static class WireHash
    {
        /// <summary>The wire hash of several packages together, for a node whose schema spans
        /// them: FNV-1a-32 over each package's WIRE_HASH as a little-endian u32, in order of
        /// package id and then name; one package's combined hash is its own. The generated
        /// <c>StructFrame.AllPackages.WIRE_HASH</c> is this value over every package generated
        /// with it.</summary>
        public static uint Combine(IEnumerable<WirePackage> packages)
        {
            var list = packages.ToList();
            if (list.Count == 1) return list[0].WireHash;
            uint h = 0x811C9DC5;
            foreach (var p in list.OrderBy(p => p.PackageId).ThenBy(p => p.Name, StringComparer.Ordinal))
            {
                for (int i = 0; i < 4; i++)
                {
                    unchecked
                    {
                        h ^= (byte)(p.WireHash >> (8 * i));
                        h *= 0x01000193;
                    }
                }
            }
            return h;
        }
    }
}
