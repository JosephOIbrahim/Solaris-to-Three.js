// The exported three.js page, served the way a plain host would serve it: a copy of the folder, no
// special headers, no node_modules, and every request off the machine refused.
//   npm run test:page           exports fixtures/stage/shot.usda first (needs Python with usd-core)
//   npm run test:page -- DIR    tests a folder you already exported from that fixture
import { spawnSync } from "node:child_process";
import { mkdir, mkdtemp, readFile, readdir } from "node:fs/promises";
import { createServer } from "node:http";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { extname, join, normalize } from "node:path";
import { fileURLToPath } from "node:url";
const { chromium } = createRequire(import.meta.url)("playwright");

const ROOT = fileURLToPath(new URL("../../", import.meta.url));
const OUT = join(ROOT, "shots", "page");
await mkdir(OUT, { recursive: true });

let folder = process.argv[2];
if (!folder) {
  folder = await mkdtemp(join(tmpdir(), "solaris-page-"));
  const code = `import sys; sys.path.insert(0, "python"); from pxr import Usd; from webexport import api; `
    + `r = api.export(Usd.Stage.Open("fixtures/stage/shot.usda"), ["gltf"], sys.argv[1], jev_on=False)[0]; `
    + `sys.exit(0 if r.validated else 1)`;
  const run = spawnSync(process.env.PYTHON || "python", ["-c", code, folder], { cwd: ROOT, stdio: "inherit" });
  if (run.status !== 0) throw new Error("the export failed");
}
const pageName = (await readdir(folder)).find((f) => f.endsWith(".html"));

const TYPES = { ".html": "text/html", ".js": "text/javascript", ".glb": "model/gltf-binary" };
const server = createServer(async (req, res) => {
  try {
    const path = normalize(decodeURIComponent(new URL(req.url, "http://x").pathname));
    const body = await readFile(join(folder, path));
    res.writeHead(200, { "Content-Type": TYPES[extname(path)] || "application/octet-stream" }).end(body);
  } catch {
    res.writeHead(404).end();
  }
});
await new Promise((done) => server.listen(0, "127.0.0.1", done));
const origin = `http://127.0.0.1:${server.address().port}`;

const browser = await chromium.launch({
  executablePath: process.env.CHROME || undefined,
  args: ["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"],
});
const page = await browser.newPage({ viewport: { width: 960, height: 540 } });
const requests = [], problems = [];
await page.route("**/*", (route) => {
  const url = route.request().url();
  requests.push(url);
  return url.startsWith(origin) || url.startsWith("blob:") || url.startsWith("data:") ? route.continue() : route.abort();
});
page.on("response", (r) => { if (r.status() >= 400 && !r.url().endsWith("/favicon.ico")) problems.push(`${r.status()} ${r.url()}`); });
page.on("console", (m) => { if (["error", "warning"].includes(m.type()) && !/GPU stall due to ReadPixels/.test(m.text())) problems.push(m.text().slice(0, 300)); });
page.on("pageerror", (e) => problems.push(e.message));

await page.goto(`${origin}/${pageName}`);
await page.waitForFunction(() => window.__page?.ready || window.__page?.error, null, { timeout: 240000 });
const info = await page.evaluate(() => {
  const { error, looks, selected, lights } = window.__page;
  return { error, looks, selected, lights };
});
if (info.error) throw new Error(info.error);

// Draw by hand from here on, so software rendering spends its time only on the frames that are read.
await page.evaluate(async () => {
  const THREE = await import("three");
  const p = window.__page;
  p.renderer.setAnimationLoop(null);
  p.read = () => { // the mean colour of a small off-screen frame
    const target = new THREE.WebGLRenderTarget(160, 90);
    p.renderer.setRenderTarget(target);
    p.renderer.render(p.stage.scene, p.camera);
    const pixels = new Uint8Array(160 * 90 * 4);
    p.renderer.readRenderTargetPixels(target, 0, 0, 160, 90, pixels);
    p.renderer.setRenderTarget(null);
    target.dispose();
    const sum = [0, 0, 0];
    for (let i = 0; i < pixels.length; i += 4) for (let c = 0; c < 3; c += 1) sum[c] += pixels[i + c];
    return sum.map((v) => +(v / (160 * 90)).toFixed(2));
  };
  p.sky = (direction) => { // radiance of the sky along one world direction
    const target = new THREE.WebGLRenderTarget(8, 8, { type: THREE.FloatType });
    const eye = new THREE.PerspectiveCamera(3, 1, 0.1, 10);
    eye.lookAt(new THREE.Vector3(...direction));
    const blur = p.stage.scene.backgroundBlurriness;
    p.stage.scene.backgroundBlurriness = 0;
    p.stage.gltf.scene.visible = false;
    p.renderer.setRenderTarget(target);
    p.renderer.render(p.stage.scene, eye);
    const pixels = new Float32Array(8 * 8 * 4);
    p.renderer.readRenderTargetPixels(target, 0, 0, 8, 8, pixels);
    p.renderer.setRenderTarget(null);
    target.dispose();
    p.stage.scene.backgroundBlurriness = blur;
    p.stage.gltf.scene.visible = true;
    let sum = 0;
    for (let i = 0; i < pixels.length; i += 4) sum += pixels[i];
    return sum / 64;
  };
});

const shots = {};
for (const look of info.looks) {
  await page.getByRole("button", { name: look, exact: true }).click();
  await page.waitForFunction((l) => [...document.querySelectorAll("button")]
    .some((b) => b.textContent === l && b.getAttribute("aria-pressed") === "true"), look);
  shots[look] = await page.evaluate(() => window.__page.read());
  await page.evaluate(() => window.__page.renderer.render(window.__page.stage.scene, window.__page.camera));
  await page.screenshot({ path: join(OUT, `${look}.png`), timeout: 240000 });
}

const rect = await page.evaluate(() => {
  const p = window.__page, lamps = [];
  p.stage.scene.traverse((o) => { if (o.isRectAreaLight) lamps.push(o); });
  const on = p.read();
  for (const l of lamps) l.visible = false;
  const off = p.read();
  for (const l of lamps) l.visible = true;
  return { on, off };
});

// tools/make_stage.py paints the sun at this texel; the dome's rotateY then turns it (see smoke.mjs).
const { sunDirection } = await import("./sun.mjs");
const sun = await page.evaluate(({ world, unrotated }) => [window.__page.sky(world), window.__page.sky(unrotated)], sunDirection());

const landscape = await page.evaluate(() => window.__page.camera.fov);
await page.setViewportSize({ width: 390, height: 844 });
await page.waitForFunction(() => window.__page.camera.aspect < 1);
const portrait = await page.evaluate(() => window.__page.camera.fov);
await browser.close();
server.close();

const outside = requests.filter((u) => !u.startsWith(origin) && !u.startsWith("blob:") && !u.startsWith("data:"));
const distinct = new Set(Object.values(shots).map(String)).size;
const checks = [
  [`no request leaves the folder (${requests.length} requests, ${outside.length} outside)`, outside.length === 0],
  ["nothing from Needle is loaded", !requests.some((u) => /needle/i.test(u))],
  [`no errors or warnings ${problems.join(" | ")}`, problems.length === 0],
  [`the dome, the rect light and the sphere light are on ${JSON.stringify(info.lights)}`,
    info.lights.dome && info.lights.rect === 1 && info.lights.punctual === 1 && !info.lights.studio],
  [`the rect light lights the scene (${rect.off} -> ${rect.on})`, rect.on[0] > rect.off[0] + 2],
  [`three looks, each a different picture ${JSON.stringify(shots)}`, info.looks.length === 3 && distinct === 3],
  [`the saved look is marked (${info.selected})`, String(info.selected) === "ember"],
  [`the sun is where USD puts it (${sun.map((v) => v.toFixed(1))})`, sun[0] > 10 && sun[1] < 5],
  [`a portrait window keeps the frame (fov ${landscape.toFixed(1)} -> ${portrait.toFixed(1)})`,
    portrait > landscape],
];
for (const [name, ok] of checks) console.log(`${ok ? "ok  " : "FAIL"}  ${name}`);
if (checks.some(([, ok]) => !ok)) process.exitCode = 1;
