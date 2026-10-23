// The browser only talks to this Next server; /api/* is proxied to the FastAPI backend,
// so the backend stays bound to localhost and needs no CORS.
const api = process.env.API_URL || "http://127.0.0.1:8000";

/** @type {import('next').NextConfig} */
const nextConfig = {
  output: "standalone",
  async rewrites() {
    return [{ source: "/api/:path*", destination: `${api}/:path*` }];
  },
};

export default nextConfig;
