const fs = require("fs");
const path = require("path");

function readRootPublicGoogleClientId() {
  try {
    const envPath = path.resolve(__dirname, "../../.env");
    if (!fs.existsSync(envPath)) return "";
    const lines = fs.readFileSync(envPath, "utf-8").split(/\r?\n/);
    for (const raw of lines) {
      const line = raw.trim();
      if (!line || line.startsWith("#")) continue;
      if (line.startsWith("GOOGLE_CLIENT_ID=")) {
        return line.slice("GOOGLE_CLIENT_ID=".length).trim().replace(/^["']|["']$/g, "");
      }
    }
  } catch {
    return "";
  }
  return "";
}

/** @type {import('next').NextConfig} */
const nextConfig = {
  reactStrictMode: true,
  env: {
    // Only expose the intentionally public OAuth Client ID (never server secrets).
    NEXT_PUBLIC_GOOGLE_CLIENT_ID:
      process.env.NEXT_PUBLIC_GOOGLE_CLIENT_ID || readRootPublicGoogleClientId(),
  },

  // Proxy /api/* to BACKEND_URL when configured (optional in local dev or same-origin deployments)
  async rewrites() {
    const isDev = process.env.NODE_ENV !== "production";
    const backendUrl = (process.env.BACKEND_URL || (isDev ? "http://localhost:8000" : "")).replace(/\/+$/, "");
    if (!backendUrl) {
      return [];
    }
    return [
      {
        source: "/api/:path*",
        destination: `${backendUrl}/api/:path*`,
      },
    ];
  },

  async headers() {
    return [
      {
        source: "/(.*)",
        headers: [
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "X-Frame-Options", value: "DENY" },
          { key: "Referrer-Policy", value: "strict-origin-when-cross-origin" },
        ],
      },
    ];
  },

  webpack(config) {
    config.resolve.fallback = { ...config.resolve.fallback, punycode: false };
    return config;
  },
};

module.exports = nextConfig;
