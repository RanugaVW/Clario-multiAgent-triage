import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  experimental: {
    // Turbopack persistent FS cache is on by default since v16.1.0 and grows
    // .next/ across sessions, adding to dev-server memory use. Off trades
    // slightly slower rebuilds for a smaller footprint.
    turbopackFileSystemCacheForDev: false,
    // Lower peak memory if the app ever falls back to webpack (`next dev --webpack`).
    webpackMemoryOptimizations: true,
  },
};

export default nextConfig;
