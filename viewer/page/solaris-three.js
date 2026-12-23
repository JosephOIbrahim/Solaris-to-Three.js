// Load a Solaris export (.glb) with plain three.js: no Hydra, no WebAssembly, no CDN.
// MIT License, Copyright (c) 2026 Joseph O. Ibrahim
//
//   import { loadSolaris } from "./solaris-three.js";
//   const stage = await loadSolaris("hero.glb", { renderer });
//   await stage.setLook("gold");
//   renderer.setAnimationLoop(() => { stage.update(seconds); renderer.render(stage.scene, camera); });
//
// GLTFLoader already reads the meshes, instances, cameras, animation and punctual lights. This adds
// what glTF has no place for, which the exporter leaves in each node's extras.web.light: rect lights
// and the dome. It also switches looks (KHR_materials_variants) and turns on shadows.
//
// "three" and "three/addons/" must resolve, by import map or bundler. Written for three r185 to r187.
import * as THREE from "three";
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";
import { HDRLoader } from "three/addons/loaders/HDRLoader.js";
import { EXRLoader } from "three/addons/loaders/EXRLoader.js";
import { RoomEnvironment } from "three/addons/environments/RoomEnvironment.js";
import { RectAreaLightUniformsLib } from "three/addons/lights/RectAreaLightUniformsLib.js";

const SHADOW_LIGHTS = 4; // each one costs a render of the scene (a point light, six)

// USD puts the middle of a latlong sky on +Z, three puts it on +X.
const SKY = new THREE.Quaternion().setFromAxisAngle(new THREE.Vector3(0, 1, 0), -Math.PI / 2);

/**
 * @param {string} url  the .glb; the sky beside it is found from the file
 * @param {{ renderer: THREE.WebGLRenderer, shadows?: boolean }} options
 */
export async function loadSolaris(url, { renderer, shadows = true }) {
  const gltf = await new GLTFLoader().loadAsync(url);
  const scene = new THREE.Scene();
  scene.background = new THREE.Color(0x101010);
  scene.add(gltf.scene);
  scene.updateMatrixWorld(true);

  const web = gltf.scene.userData.web || {};
  const bounds = new THREE.Box3().setFromObject(gltf.scene);
  const cameras = [], punctual = [], tagged = [];
  gltf.scene.traverse((o) => {
    if (o.isPerspectiveCamera) cameras.push(o);
    if (o.isLight) punctual.push(o);
    if (o.userData.web?.light) tagged.push([o, o.userData.web.light]);
  });

  let rects = 0, sky = null;
  for (const [node, light] of tagged) {
    if (light.type === "rect") {
      if (rects++ === 0) RectAreaLightUniformsLib.init();
      node.add(new THREE.RectAreaLight(new THREE.Color(...light.color), light.radiance, light.width, light.height));
    } else if (light.type === "dome" && !sky) {
      sky = light;
      await applySky(scene, renderer, node, light, new URL(url, document.baseURI));
      scene.backgroundBlurriness = web.backgroundBlur ?? 0;
    }
  }
  const lit = punctual.length + rects > 0 || sky !== null;
  if (!lit) applyStudio(scene, renderer);
  if (shadows) castShadows(renderer, gltf.scene, punctual, bounds);
  if (Number.isFinite(web.exposureOffset)) renderer.toneMappingExposure = 2 ** web.exposureOffset;

  const mixer = gltf.animations.length ? new THREE.AnimationMixer(gltf.scene) : null;
  for (const clip of gltf.animations) mixer.clipAction(clip).play();

  const looks = (gltf.parser.json.extensions?.KHR_materials_variants?.variants || []).map((v) => v.name);
  return {
    scene, gltf, web, cameras, looks, bounds,
    /** The looks the stage was saved with. With several variant sets each name is "set:option". */
    selected: web.looks || [],
    lights: { punctual: punctual.length, rect: rects, dome: sky !== null, studio: !lit },
    setLook: (name) => setLook(gltf, looks, name),
    update: (seconds) => mixer?.update(seconds),
  };
}

/** Show one look. Meshes it does not touch keep what they have. Resolves to the meshes changed. */
async function setLook(gltf, looks, name) {
  const index = looks.indexOf(name);
  if (index < 0) throw new Error(`no look called "${name}"; this file has ${looks.join(", ") || "none"}`);
  const jobs = [];
  gltf.scene.traverse((o) => {
    const mappings = o.userData.gltfExtensions?.KHR_materials_variants?.mappings;
    const hit = o.isMesh && mappings?.find((m) => m.variants.includes(index));
    if (hit) jobs.push([o, hit.material]);
  });
  const materials = await Promise.all(jobs.map(([, m]) => gltf.parser.getDependency("material", m)));
  jobs.forEach(([mesh], i) => { // together, so no frame shows half a look
    mesh.material = materials[i];
    gltf.parser.assignFinalMaterial(mesh);
  });
  return jobs.length;
}

async function applySky(scene, renderer, node, light, base) {
  const pmrem = new THREE.PMREMGenerator(renderer);
  if (!light.uri) { // a dome with no texture is one even colour
    const even = new THREE.Scene();
    even.background = new THREE.Color(...light.color).multiplyScalar(light.radiance);
    scene.environment = pmrem.fromScene(even).texture;
    scene.background = even.background;
    pmrem.dispose();
    return;
  }
  const file = new URL(light.uri, base).href;
  const kind = light.uri.split(".").pop().toLowerCase();
  const Loader = { hdr: HDRLoader, exr: EXRLoader }[kind] || THREE.TextureLoader;
  const image = await new Loader().loadAsync(file);
  if (Loader === THREE.TextureLoader) image.colorSpace = THREE.SRGBColorSpace;
  else tint(image, light.color);
  image.mapping = THREE.EquirectangularReflectionMapping;
  scene.environment = scene.background = pmrem.fromEquirectangular(image).texture;
  scene.environmentIntensity = scene.backgroundIntensity = light.radiance;
  const turn = node.getWorldQuaternion(new THREE.Quaternion()).multiply(SKY);
  scene.environmentRotation.setFromQuaternion(turn);
  scene.backgroundRotation.setFromQuaternion(turn);
  image.dispose();
  pmrem.dispose();
}

/** three has no colour on the environment, so the light's colour goes into the pixels. */
function tint(image, color) {
  if (color.every((c) => c === 1)) return;
  const { data } = image.image, half = image.type === THREE.HalfFloatType;
  const channels = data.length / (image.image.width * image.image.height);
  for (let i = 0; i < data.length; i += 1) {
    const c = i % channels;
    if (c > 2) continue;
    data[i] = half
      ? THREE.DataUtils.toHalfFloat(Math.min(65504, THREE.DataUtils.fromHalfFloat(data[i]) * color[c]))
      : data[i] * color[c];
  }
}

/** A stage with no lights at all would be black; show it in a neutral room instead. */
function applyStudio(scene, renderer) {
  const pmrem = new THREE.PMREMGenerator(renderer);
  scene.environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;
  pmrem.dispose();
}

function castShadows(renderer, root, lights, bounds) {
  const casters = lights.filter((l) => l.userData.web?.light?.shadow !== false
    && l.parent?.userData.web?.light?.shadow !== false).slice(0, SHADOW_LIGHTS);
  if (!casters.length || bounds.isEmpty()) return;
  const centre = bounds.getCenter(new THREE.Vector3()), radius = bounds.getSize(new THREE.Vector3()).length() / 2;
  renderer.shadowMap.enabled = true;
  root.traverse((o) => { if (o.isMesh) o.castShadow = o.receiveShadow = true; });
  for (const light of casters) {
    const reach = light.getWorldPosition(new THREE.Vector3()).distanceTo(centre) + radius;
    const { shadow } = light;
    if (light.isDirectionalLight) { // it has no place, so the box spans the scene from wherever it sits
      Object.assign(shadow.camera, { left: -reach, right: reach, top: reach, bottom: -reach, near: -reach, far: reach });
    } else {
      Object.assign(shadow.camera, { near: reach / 1000, far: reach });
    }
    shadow.camera.updateProjectionMatrix();
    shadow.mapSize.setScalar(light.isPointLight ? 1024 : 2048);
    shadow.normalBias = radius / 500;
    light.castShadow = true;
  }
}

/** Point a camera at the scene the way the stage's camera sees it, whole frame visible at any shape. */
export function matchCamera(camera, stage, aspect) {
  const source = stage.cameras[0];
  camera.aspect = aspect;
  if (source) {
    source.updateWorldMatrix(true, false);
    source.matrixWorld.decompose(camera.position, camera.quaternion, new THREE.Vector3());
    const tall = Math.tan(THREE.MathUtils.degToRad(source.fov) / 2);
    const authored = source.aspect > 0 ? source.aspect : aspect;
    camera.fov = aspect >= authored ? source.fov : THREE.MathUtils.radToDeg(2 * Math.atan(tall * authored / aspect));
    camera.near = source.near;
    camera.far = source.far;
  } else if (!stage.bounds.isEmpty()) {
    const size = stage.bounds.getSize(new THREE.Vector3()).length();
    const centre = stage.bounds.getCenter(new THREE.Vector3());
    camera.position.copy(centre).add(new THREE.Vector3(0.7, 0.5, 1).normalize().multiplyScalar(size * 0.9));
    camera.lookAt(centre);
    camera.near = size / 500;
    camera.far = size * 10;
  }
  camera.updateProjectionMatrix();
  return Boolean(source);
}

/** Where an orbit should turn: straight ahead of the camera, as deep as the scene's middle. */
export function orbitTarget(camera, stage) {
  if (stage.bounds.isEmpty()) return new THREE.Vector3();
  const centre = stage.bounds.getCenter(new THREE.Vector3());
  const ahead = new THREE.Vector3(0, 0, -1).applyQuaternion(camera.quaternion);
  const depth = Math.max(camera.near * 2, centre.clone().sub(camera.position).dot(ahead));
  return ahead.multiplyScalar(depth).add(camera.position);
}
