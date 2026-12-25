import { mkdtempSync, rmSync } from "node:fs";
import { join } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { buildSync } from "esbuild";

const root = fileURLToPath(new URL("..", import.meta.url));

/** Собирает исходники TypeScript/React и отдаёт их экспорт. Файл — внутри node_modules, чтобы нашёлся react. */
export async function load(code) {
  const dir = mkdtempSync(join(root, "node_modules/.test-"));
  try {
    const outfile = join(dir, "bundle.mjs");
    buildSync({
      stdin: { contents: code, resolveDir: root, loader: "tsx" },
      outfile,
      bundle: true,
      format: "esm",
      platform: "node",
      packages: "external",
      jsx: "automatic",
      define: { "import.meta.env.VITE_API_BASE_URL": '"http://backend.test"' },
    });
    return await import(pathToFileURL(outfile).href);
  } finally {
    rmSync(dir, { recursive: true, force: true });
  }
}
