// Build WITHOUT Vite: esbuild (JS/TSX) + Tailwind's own compiler (CSS) -> frontend/dist
//
//   npm run build:esbuild
//
// Produces the same layout the backend serves: dist/index.html, dist/assets/*-<hash>.js|css, dist/favicon.svg.
// `three` is bundled (as a lazily loaded chunk) when it is installed; otherwise the 3D viewer silently uses its
// Canvas2D renderer. The normal production build is `npm run build` (Vite); this script exists so the project can be
// built and verified where Vite cannot be installed.
import { createRequire } from "node:module";
import { createHash } from "node:crypto";
import { cpSync, existsSync, mkdirSync, readdirSync, readFileSync, rmSync, statSync, writeFileSync } from "node:fs";
import { delimiter, dirname, join, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

const require = createRequire(import.meta.url);          // CommonJS resolution also honours NODE_PATH
const esbuild = require("esbuild");

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const src = join(root, "src");
const dist = join(root, "dist");
const production = !process.argv.includes("--dev");

const hash = (data) => createHash("sha256").update(data).digest("hex").slice(0, 10);
const kb = (n) => `${(n / 1024).toFixed(1)} KB`;

rmSync(dist, { recursive: true, force: true });
mkdirSync(join(dist, "assets"), { recursive: true });

// ------------------------------------------------------------------------------------------------ CSS (Tailwind v4 core)
function walk(dir, out = []) {
  for (const name of readdirSync(dir)) {
    const p = join(dir, name);
    if (statSync(p).isDirectory()) walk(p, out);
    else if (/\.(tsx?|html|css)$/.test(name)) out.push(p);
  }
  return out;
}

const twDir = dirname(require.resolve("tailwindcss/package.json"));
const { compile } = await import(pathToFileURL(join(twDir, "dist", "lib.mjs")).href);

const candidates = new Set();
for (const file of [...walk(src), join(root, "index.html")]) {
  for (const raw of readFileSync(file, "utf8").split(/[\s"'`]+/)) {
    if (!raw) continue;
    candidates.add(raw);
    const trimmed = raw.replace(/^[{}()<>;,:=]+|[{}()<>;,:=]+$/g, "");
    if (trimmed) candidates.add(trimmed);
  }
}

const stylesDir = join(src, "styles");
const compiler = await compile(readFileSync(join(stylesDir, "index.css"), "utf8"), {
  base: stylesDir,
  onDependency: () => {},
  loadStylesheet: async (id, base) => {
    let path;
    if (id === "tailwindcss") path = join(twDir, "index.css");
    else if (id.startsWith("tailwindcss/")) path = join(twDir, id.slice("tailwindcss/".length) + (id.endsWith(".css") ? "" : ".css"));
    else path = resolve(base, id);
    return { path, base: dirname(path), content: readFileSync(path, "utf8") };
  },
});
let css = compiler.build([...candidates]);
if (production) css = (await esbuild.transform(css, { loader: "css", minify: true })).code;
const cssName = `app-${hash(css)}.css`;
writeFileSync(join(dist, "assets", cssName), css);

// ------------------------------------------------------------------------------------------------ JS
let threeInstalled = true;
try { require.resolve("three/package.json"); } catch { threeInstalled = false; }

// main.tsx imports ./styles/index.css for Vite. Here the stylesheet is compiled above by Tailwind's own compiler and linked
// from index.html, so the import resolves to an empty module.
const stubCss = {
  name: "stub-css",
  setup(b) {
    b.onResolve({ filter: /\.css$/ }, (args) => ({ path: args.path, namespace: "stub-css" }));
    b.onLoad({ filter: /.*/, namespace: "stub-css" }, () => ({ contents: "", loader: "js" }));
  },
};

const result = await esbuild.build({
  plugins: [stubCss],
  nodePaths: (process.env.NODE_PATH ?? "").split(delimiter).filter(Boolean),   // esbuild's JS API does not read NODE_PATH by itself
  entryPoints: { main: join(src, "main.tsx") },
  outdir: join(dist, "assets"),
  entryNames: "[name]-[hash]",
  chunkNames: "chunk-[hash]",
  bundle: true,
  splitting: true,
  format: "esm",
  target: "es2022",
  jsx: "automatic",
  minify: production,
  sourcemap: false,
  metafile: true,
  logLevel: "warning",
  legalComments: "none",
  define: { "process.env.NODE_ENV": JSON.stringify(production ? "production" : "development") },
  external: threeInstalled ? [] : ["three"],
});

const mainOut = Object.keys(result.metafile.outputs).find((f) => /\/main-[^/]+\.js$/.test(f));
if (!mainOut) throw new Error("main bundle not found in the esbuild metafile");
const mainName = mainOut.split("/").pop();

// ------------------------------------------------------------------------------------------------ HTML + static files
const html = readFileSync(join(root, "index.html"), "utf8").replace(
  /<script type="module" src="\/src\/main\.tsx"><\/script>/,
  `<link rel="stylesheet" href="/assets/${cssName}" />\n    <script type="module" src="/assets/${mainName}"></script>`,
);
if (!html.includes(mainName)) throw new Error("could not inject the bundle into index.html");
writeFileSync(join(dist, "index.html"), html);
if (existsSync(join(root, "public"))) cpSync(join(root, "public"), dist, { recursive: true });

let total = 0;
for (const [file, info] of Object.entries(result.metafile.outputs)) { total += info.bytes; console.log(`  ${file.replace(/^.*dist\//, "dist/")}  ${kb(info.bytes)}`); }
console.log(`  dist/assets/${cssName}  ${kb(Buffer.byteLength(css))}`);
console.log(`built ${production ? "production" : "development"} bundle: ${kb(total + Buffer.byteLength(css))} total` +
  (threeInstalled ? " (three.js bundled as a lazy chunk)" : " (three.js not installed: Canvas2D viewer only)"));
