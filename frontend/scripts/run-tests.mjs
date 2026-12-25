// Bundles every tests/*.test.ts with esbuild and runs them with Node's built-in test runner (no extra dependencies).
import { createRequire } from "node:module";
import { spawnSync } from "node:child_process";
import { mkdtempSync, readdirSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const require = createRequire(import.meta.url);          // CommonJS resolution also honours NODE_PATH
const esbuild = require("esbuild");

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const testsDir = join(root, "tests");
const files = readdirSync(testsDir).filter((f) => f.endsWith(".test.ts")).map((f) => join(testsDir, f));
if (files.length === 0) { console.error("no tests found"); process.exit(1); }

const out = mkdtempSync(join(tmpdir(), "facescan-fe-tests-"));
try {
  await esbuild.build({
    entryPoints: files, outdir: out, bundle: true, platform: "node", format: "esm", target: "node18",
    outExtension: { ".js": ".mjs" }, logLevel: "warning", define: { "import.meta.dirname": JSON.stringify(testsDir) },
    banner: { js: "import { createRequire as __cr } from 'node:module'; const require = __cr(import.meta.url);" },
  });
  const built = readdirSync(out).filter((f) => f.endsWith(".mjs")).map((f) => join(out, f));
  const r = spawnSync(process.execPath, ["--test", ...(process.argv.slice(2).some((a) => a.startsWith("--test-reporter")) ? [] : ["--test-reporter=spec"]), ...process.argv.slice(2), ...built], { stdio: "inherit", env: { ...process.env, FACESCAN_TESTS_DIR: testsDir } });
  process.exitCode = r.status ?? 1;
} finally {
  rmSync(out, { recursive: true, force: true });
}
