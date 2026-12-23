// The page Export wrote for a scene that came out of Houdini, compared with that scene's own facts.
//   npm run test:scene -- DIR     DIR is what tests/hou/karma_scene.py wrote
//
// page.mjs knows the fixture by heart. This one knows nothing: every expectation is in
// DIR/expected.json, which hython read from the composed stage without using the exporter.
// It leaves DIR/web.png beside DIR/karma.png. How alike they look is for a person to judge.
import { readFile } from "node:fs/promises";
import { createServer } from "node:http";
import { createRequire } from "node:module";
import { extname, join, normalize, resolve } from "node:path";
import { launchOptions, renderer, rendererCheck } from "./gpu.mjs";
const { chromium } = createRequire(import.meta.url)("playwright");

if (!process.argv[2]) throw new Error("usage: npm run test:scene -- DIR");
const dir = resolve(process.argv[2]), folder = join(dir, "web");
const want = JSON.parse(await readFile(join(dir, "expected.json"), "utf8"));
const pageName = want.files.find((f) => f.endsWith(".html"));
if (!pageName) throw new Error("Export wrote no page");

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

const checks = [], problems = [], outside = [];
const browser = await chromium.launch(launchOptions);
try {
  checks.push(rendererCheck(await renderer(browser)));
  const page = await browser.newPage({ viewport: { width: 960, height: 540 } });
  await page.route("**/*", (route) => {
    const url = route.request().url();
    if (url.startsWith(origin) || url.startsWith("blob:") || url.startsWith("data:")) return route.continue();
    outside.push(url);
    return route.abort();
  });
  page.on("response", (r) => { if (r.status() >= 400 && !r.url().endsWith("/favicon.ico")) problems.push(`${r.status()} ${r.url()}`); });
  page.on("console", (m) => { if (["error", "warning"].includes(m.type()) && !/GPU stall due to ReadPixels/.test(m.text())) problems.push(m.text().slice(0, 300)); });
  page.on("pageerror", (e) => problems.push(e.message));

  await page.goto(`${origin}/${pageName}`);
  await page.waitForFunction(() => window.__page?.ready || window.__page?.error, null, { timeout: 120000 });
  const got = await page.evaluate(async () => {
    const THREE = await import("three");
    const p = window.__page;
    if (p.error) return { error: p.error };
    p.renderer.setAnimationLoop(null);
    const read = () => {
      const [w, h] = [320, 180], target = new THREE.WebGLRenderTarget(w, h), px = new Uint8Array(w * h * 4);
      p.renderer.setRenderTarget(target);
      p.renderer.render(p.stage.scene, p.camera);
      p.renderer.readRenderTargetPixels(target, 0, 0, w, h, px);
      p.renderer.setRenderTarget(null);
      target.dispose();
      return px;
    };
    const differ = (a, b) => { // the share of pixels that changed
      let n = 0;
      for (let i = 0; i < a.length; i += 4) if (Math.abs(a[i] - b[i]) + Math.abs(a[i + 1] - b[i + 1]) + Math.abs(a[i + 2] - b[i + 2]) > 6) n += 1;
      return n / (a.length / 4);
    };
    const meshes = [], maps = new Set();
    p.stage.gltf.scene.traverse((o) => {
      if (!o.isMesh) return;
      meshes.push(o);
      for (const m of [o.material].flat()) for (const k of ["map", "roughnessMap", "metalnessMap", "normalMap"]) if (m[k]) maps.add(m[k].uuid);
    });
    const full = read();
    for (const m of meshes) m.visible = false;
    const empty = read();
    for (const m of meshes) m.visible = true;
    const clips = p.stage.gltf.animations.length;
    p.stage.update(0.4);
    const later = read();
    p.renderer.render(p.stage.scene, p.camera);
    return { lights: p.lights, meshes: meshes.length, maps: maps.size, clips, geometry: differ(full, empty), motion: differ(full, later),
      camera: p.camera.getWorldPosition(new THREE.Vector3()).toArray() };
  });
  if (got.error) throw new Error(got.error);
  await page.screenshot({ path: join(dir, "web.png") });

  const scale = want.metersPerUnit;
  const [x, y, z] = want.camera?.position || [];
  const eye = want.camera && (want.upAxis === "Z" ? [x, z, -y] : [x, y, z]).map((v) => v * scale);
  const off = eye && Math.hypot(...eye.map((v, i) => v - got.camera[i]));
  checks.push(
    ["the exporter under test is this checkout", want.webexport === true],
    ["Check wrote no file", want.checkWroteFiles === false],
    [`no request leaves the folder (${outside.length})`, outside.length === 0],
    [`no errors or warnings ${problems.join(" | ")}`, problems.length === 0],
    [`the geometry is in the picture (${(got.geometry * 100).toFixed(1)}% of the frame)`, got.geometry > 0.01],
    [`meshes: ${want.meshes} in Houdini, ${got.meshes} on the page`, want.meshes === 0 || got.meshes > 0],
    [`lights: ${JSON.stringify(want.lights)} in Houdini, ${JSON.stringify(got.lights)} on the page`,
      got.lights.rect === want.lights.rect && got.lights.punctual === want.lights.punctual && got.lights.dome === want.lights.dome > 0],
  );
  if (eye) checks.push([`the camera is where Houdini has it (${off.toFixed(3)} m off)`, off < 0.01]);
  if (want.textures.length) {
    checks.push([`textures: ${want.textures.length} in Houdini, ${got.maps} on the page, or the report says why`,
      got.maps > 0 || /texture|uv/i.test(want.report)]);
  }
  if (want.moves) {
    checks.push([`Houdini animates this stage: the page moves (${got.clips} clips, ${(got.motion * 100).toFixed(1)}% of the frame), or the report says it does not`,
      (got.clips > 0 && got.motion > 0) || /not animated|one frame|single frame|time.?dependent/i.test(want.report)]);
  }
  if (want.karma) checks.push([`Karma rendered its own frame (${want.karma.errors.join(" ")})`, want.karma.written === true]);
} finally {
  await browser.close();
  server.close();
}
for (const [name, ok] of checks) console.log(`${ok ? "ok  " : "FAIL"}  ${name}`);
if (checks.some(([, ok]) => !ok)) process.exitCode = 1;
