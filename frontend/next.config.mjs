export default {
  output: "export",
  devIndicators: false,
  // Pin the workspace root so stray lock files elsewhere on disk are ignored.
  outputFileTracingRoot: import.meta.dirname,
  experimental: { cpus: 2 },
};
