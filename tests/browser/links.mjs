// Light linking in the exported page: each object must look as it would if the lights it skips did not exist.
// Checked against three.js itself, by switching those lights off, and again after the lights change order.
//   npm run test:links           exports fixtures/stage-links/links.usda first (needs Python with usd-core)
import { spawnSync } from "node:child_process";
import { mkdir, mkdtemp, readFile, readdir } from "node:fs/promises";
import { createServer } from "node:http";
import { createRequire } from "node:module";
import { tmpdir } from "node:os";
import { extname, join, normalize } from "node:path";
import { fileURLToPath } from "node:url";
import { launchOptions, renderer, rendererCheck } from "./gpu.mjs";
const { chromium } = createRequire(import.meta.url)("playwright");

const ROOT = fileURLToPath(new URL("../../", import.meta.url));
const OUT = join(ROOT, "shots", "links");
await mkdir(OUT, { recursive: true });
const folder = await mkdtemp(join(tmpdir(), "solaris-links-"));
const code = `import sys; sys.path.insert(0, "python"); from pxr import Usd; from webexport import api; `
  + `r = api.export(Usd.Stage.Open("fixtures/stage-links/links.usda"), ["gltf"], sys.argv[1], jev_on=False)[0]; `
  + `sys.exit(0 if r.validated else 1)`;
const run = spawnSync(process.env.PYTHON || "python", ["-c", code, folder], { cwd: ROOT, stdio: "inherit" });
if (run.status !== 0) throw new Error("the export failed");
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

const browser = await chromium.launch(launchOptions);
const drawnBy = await renderer(browser);
const page = await browser.newPage({ viewport: { width: 960, height: 540 } });
const problems = [];
page.on("console", (m) => { if (["error", "warning"].includes(m.type()) && !/GPU stall due to ReadPixels|404/.test(m.text())) problems.push(m.text().slice(0, 300)); });
page.on("pageerror", (e) => problems.push(e.message));
await page.goto(`http://127.0.0.1:${server.address().port}/${pageName}`);
await page.waitForFunction(() => window.__page?.ready || window.__page?.error, null, { timeout: 240000, polling: 200 });
const error = await page.evaluate(() => window.__page.error);
if (error) throw new Error(error);

const found = await page.evaluate(async () => {
  const THREE = await import("three");
  const { renderer: gl, camera, stage } = window.__page;
  gl.setAnimationLoop(null);
  const scene = stage.scene, W = 480, H = 270;
  scene.background = new THREE.Color(0);
  const environment = scene.environment;

  const lights = [], meshes = [];
  scene.updateMatrixWorld(true);
  scene.traverse((o) => {
    if (o.isLight) lights.push({ light: o, link: o.userData.web?.light?.link ?? o.parent.userData.web?.light?.link });
    if (o.isMesh) meshes.push(o);
  });
  let dome;
  scene.traverse((o) => { if (o.userData.web?.light?.type === "dome") dome = o.userData.web.light.link; });

  const spots = meshes.map((mesh) => { // where each mesh is in the picture, by its own bounds
    mesh.geometry.computeBoundingBox();
    const at = mesh.geometry.boundingBox.getCenter(new THREE.Vector3());
    if (mesh.isInstancedMesh) { const m = new THREE.Matrix4(); mesh.getMatrixAt(0, m); at.applyMatrix4(m); }
    at.applyMatrix4(mesh.matrixWorld).project(camera);
    const skips = mesh.userData.web?.unlit ?? mesh.parent.userData.web?.unlit ?? [];
    return { mesh, name: mesh.userData.name || mesh.name, skips, x: Math.round((at.x + 1) * W / 2), y: Math.round((at.y + 1) * H / 2) };
  });

  const draw = () => {
    const target = new THREE.WebGLRenderTarget(W, H, { type: THREE.FloatType });
    gl.setRenderTarget(target);
    gl.render(scene, camera);
    const pixels = new Float32Array(W * H * 4);
    gl.readRenderTargetPixels(target, 0, 0, W, H, pixels);
    gl.setRenderTarget(null);
    target.dispose();
    return ({ x, y }) => [...pixels.slice((y * W + x) * 4, (y * W + x) * 4 + 3)];
  };
  const far = (a, b) => Math.max(...a.map((v, i) => Math.abs(v - b[i])));

  // The worst difference between the page and three.js with the skipped lights switched off, and the least that
  // any linked object changes by, so a link that does nothing can't pass.
  const compare = () => {
    const linked = draw(), wrong = [];
    let worst = 0, matters = Infinity;
    const stripped = new Map(spots.map((s) => [s.mesh, s.mesh.material]));
    for (const key of new Set(spots.map((s) => String(s.skips)))) {
      const group = spots.filter((s) => String(s.skips) === key), skips = group[0].skips;
      // Take the links off by drawing with plain copies, so three alone decides.
      for (const { mesh } of group) {
        const plain = mesh.material.clone();
        if (plain.transmission > 0) { plain.onBeforeCompile = mesh.material.onBeforeCompile; plain.customProgramCacheKey = mesh.material.customProgramCacheKey; }
        mesh.material = plain;
      }
      const every = draw();
      const was = lights.map(({ light }) => light.visible);
      lights.forEach(({ light, link }) => { if (skips.includes(link)) light.visible = false; });
      if (skips.includes(dome)) scene.environment = null;
      const truth = draw();
      lights.forEach(({ light }, i) => { light.visible = was[i]; });
      scene.environment = environment;
      for (const s of group) {
        const off = far(linked(s), truth(s));
        worst = Math.max(worst, off);
        if (skips.length) matters = Math.min(matters, far(every(s), truth(s)));
        if (off > 0.004) wrong.push(`${s.name}: ${linked(s).map((v) => v.toFixed(3))} should be ${truth(s).map((v) => v.toFixed(3))}`);
        s.mesh.material = stripped.get(s.mesh);
      }
    }
    return { worst, matters, wrong };
  };

  const states = {};
  draw();
  const program = (name) => gl.properties.get(spots.find((s) => s.name.endsWith(name)).mesh.material).currentProgram;
  const shared = program("no_rect") === program("no_point") && program("no_rect") === program("none");
  const glass = spots.find((s) => s.name.endsWith("glass")).mesh.material.transmission;
  states["as exported"] = compare();
  const points = lights.filter(({ light }) => light.isPointLight).map(({ light }) => light);
  points.at(-1).castShadow = !points.at(-1).castShadow;
  states["a light starts or stops casting a shadow"] = compare();
  lights.find(({ light }) => light.isRectAreaLight).light.visible = false;
  states["the first rect light is hidden"] = compare();
  lights.find(({ light }) => light.isRectAreaLight).light.visible = true;
  scene.add(new THREE.PointLight(0xffffff, 5));
  scene.children.at(-1).position.set(0, 0, 4);
  states["the app adds a light"] = compare();
  const before = draw()(spots.find((s) => /no_rect/.test(s.name)));
  await stage.setLook("red");
  for (const s of spots) if (!s.mesh.material) throw new Error("a mesh lost its material");
  const after = draw()(spots.find((s) => /no_rect/.test(s.name)));
  states["the look changes"] = compare();
  await stage.setLook("clay");
  states["the look changes back"] = compare();
  return { states, shared, glass, before, after, skips: Object.fromEntries(spots.map((s) => [s.name, s.skips])) };
});
await page.evaluate(() => window.__page.renderer.render(window.__page.stage.scene, window.__page.camera));
await page.screenshot({ path: join(OUT, "links.png"), timeout: 240000 });
await browser.close();
server.close();

const checks = [
  rendererCheck(drawnBy),
  [`no errors or warnings ${problems.join(" | ")}`, problems.length === 0],
  ["objects that differ only in their lights share one shader", found.shared],
  ["one of the objects is real glass", found.glass > 0],
  [`every link matters (without it each object is off by ${found.states["as exported"].matters.toFixed(3)} or more)`,
    found.states["as exported"].matters > 0.02],
  ["the look shows on a linked object", found.before[1] > found.after[1] * 1.5],
  ...Object.entries(found.states).map(([name, { worst, wrong }]) => [
    `${name}: every object takes only its own lights (off by ${worst.toFixed(4)}) ${wrong.join(" | ")}`,
    wrong.length === 0]),
];
for (const [name, ok] of checks) console.log(`${ok ? "ok  " : "FAIL"}  ${name}`);
if (checks.some(([, ok]) => !ok)) process.exitCode = 1;
