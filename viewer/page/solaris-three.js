// Load a Solaris export (.glb) with plain three.js: no Hydra, no WebAssembly, no CDN.
// MIT License, Copyright (c) 2026 Joseph O. Ibrahim
//
//   import { loadSolaris } from "./solaris-three.js";
//   const stage = await loadSolaris("hero.glb", { renderer });
//   await stage.setLook("gold");
//   renderer.setAnimationLoop(() => { stage.update(seconds); renderer.render(stage.scene, camera); });
//
// GLTFLoader already reads the meshes, instances, cameras, animation and punctual lights. This adds
// what glTF has no place for, which the exporter leaves in each node's extras.web: rect lights, the
// dome, and which objects a linked light skips. It also switches looks (KHR_materials_variants) and turns on shadows.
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
  const dress = linkLights(scene);
  gltf.scene.traverse(dress);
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
    setLook: (name) => setLook(gltf, looks, name, dress),
    update: (seconds) => mixer?.update(seconds),
  };
}

/** Show one look. Meshes it does not touch keep what they have. Resolves to the meshes changed. */
async function setLook(gltf, looks, name, dress) {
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
    dress(mesh);
    if (mesh.receiveShadow) mesh.castShadow = !isGlass(mesh);
  });
  return jobs.length;
}

/** Glass lets light by. three would give it the solid black shadow of a wall. */
const isGlass = (mesh) => [mesh.material].flat().every((m) => m.transmission >= 0.5);

const THROUGH = "#include <transmission_pars_fragment>", SHOWN = "#include <transmission_fragment>";
const PLACED = "#include <begin_vertex>";

/**
 * three's glass shows the objects behind it, never the lights, so a softbox behind a glass leaves it black.
 * This looks for each light along the bent ray, with the shader three already uses for its reflection.
 */
function lightThroughGlass(mesh) {
  if (!mesh.isMesh) return;
  for (const material of [mesh.material].flat()) {
    if (!(material.transmission > 0)) continue;
    measureRoundness(mesh.geometry, material.thickness);
    extend(material);
  }
}

const LINKS = new WeakMap(); // material -> the uniforms that say which lights it takes

/** One function for everything the page adds to a material, so materials that need the same share a program. */
function extend(material) {
  if (material.onBeforeCompile === addToShader) return;
  material.onBeforeCompile = addToShader;
  material.customProgramCacheKey = programKey;
  material.needsUpdate = true;
}

function programKey() {
  return `solaris-three ${this.transmission > 0 ? "glass" : ""} ${LINKS.has(this) ? "linked" : ""}`;
}

function addToShader(shader) {
  if (this.transmission > 0) addLightThrough(shader);
  if (LINKS.has(this)) addLinks(shader, LINKS.get(this));
}

const LIGHTS = "#include <lights_fragment_begin>", SKY_LIGHT = "#include <lights_fragment_maps>";
const LINKED = { POINT: "isPointLight", SPOT: "isSpotLight", DIR: "isDirectionalLight", RECT_AREA: "isRectAreaLight" };

/**
 * USD light linking. three lights everything with everything, so a mesh that some lights skip gets its own copy of
 * its material, and each light in the shader runs only where that copy says. Copies share one program, and a light
 * that is skipped costs nothing. Returns what to call on each mesh, now and whenever its material changes.
 */
function linkLights(scene) {
  const groups = new Map(), copies = new Map();
  const linkOf = (light) => light.userData.web?.light?.link ?? light.parent?.userData.web?.light?.link;
  let dome;
  scene.traverse((o) => { if (o.userData.web?.light?.type === "dome") dome ??= o.userData.web.light.link; });

  // The shader knows a light only by its place in a list, which three rebuilds every frame. Build the same one.
  scene.onBeforeRender = (_renderer, _scene, camera) => {
    if (!groups.size) return;
    const lights = [];
    scene.traverseVisible((o) => { if (o.isLight && o.layers.test(camera.layers)) lights.push(o); });
    const first = (light) => (light.castShadow ? 2 : 0) + (light.map ? 1 : 0);
    lights.sort((a, b) => first(b) - first(a));
    for (const { skips, uniforms } of groups.values()) {
      for (const [kind, is] of Object.entries(LINKED)) {
        uniforms[`solaris_${kind}`].value = lights.filter((l) => l[is]).map((l) => (skips.has(linkOf(l)) ? 0 : 1));
      }
    }
  };

  return (mesh) => {
    if (!mesh.isMesh) return;
    const skips = mesh.userData.web?.unlit ?? mesh.parent?.userData.web?.unlit;
    if (skips?.length) {
      const key = String(skips);
      if (!groups.has(key)) {
        const uniforms = { solaris_SKY: { value: skips.includes(dome) ? 0 : 1 } };
        for (const kind of Object.keys(LINKED)) uniforms[`solaris_${kind}`] = { value: [] };
        groups.set(key, { skips: new Set(skips), uniforms });
      }
      const own = (material) => {
        if (!material.isMeshStandardMaterial || LINKS.has(material)) return material;
        if (!copies.has(material)) copies.set(material, new Map());
        const made = copies.get(material);
        if (!made.has(key)) {
          const copy = material.clone();
          LINKS.set(copy, groups.get(key).uniforms);
          extend(copy);
          made.set(key, copy);
        }
        return made.get(key);
      };
      mesh.material = Array.isArray(mesh.material) ? mesh.material.map(own) : own(mesh.material);
    }
    lightThroughGlass(mesh);
  };
}

function addLinks(shader, uniforms) {
  let found = 0;
  const lights = THREE.ShaderChunk.lights_fragment_begin.replace(
    /(for \( int i = 0; i < NUM_(POINT|SPOT|DIR|RECT_AREA)_LIGHTS; i \+\+ \) \{)([\s\S]+?)(\}\s+#pragma unroll_loop_end)/g,
    (_all, start, kind, body, end) => { found += 1; return `${start}\nif ( solaris_${kind}[ i ] > 0.5 ) {${body}}\n${end}`; });
  if (found !== 4 || !shader.fragmentShader.includes(LIGHTS) || !shader.fragmentShader.includes(SKY_LIGHT)) {
    console.warn("solaris-three: this three.js lists its lights another way, so every light hits every object");
    return;
  }
  Object.assign(shader.uniforms, uniforms);
  const declared = Object.keys(LINKED).map((kind) => `#if NUM_${kind}_LIGHTS > 0\nuniform float solaris_${kind}[ NUM_${kind}_LIGHTS ];\n#endif`);
  shader.fragmentShader = `uniform float solaris_SKY;\n${declared.join("\n")}\n${shader.fragmentShader
    .replace(LIGHTS, () => lights)
    .replace(SKY_LIGHT, `${SKY_LIGHT}\n#ifdef RE_IndirectSpecular\niblIrradiance *= solaris_SKY; radiance *= solaris_SKY; clearcoatRadiance *= solaris_SKY;\n#endif`)}`;
}

/**
 * 1 where the surface curves like a ball as deep as this glass, 0 where it is flat like a slab. Measured on each
 * triangle, then shared out to the points by area, so a cube's small rounded edges don't bend its faces. Shared a
 * few times over, because a mesh made from a volume has a slightly different curve on every triangle.
 */
function measureRoundness(geometry, depth) {
  const { position, normal } = geometry.attributes;
  if (geometry.attributes.solarisBall || !normal) return;
  const index = geometry.index, count = Math.floor((index ? index.count : position.count) / 3);
  const corner = (t, k) => (index ? index.getX(3 * t + k) : 3 * t + k);
  const curve = new Float32Array(count), size = new Float32Array(count);
  const p = [0, 1, 2].map(() => new THREE.Vector3()), n = [0, 1, 2].map(() => new THREE.Vector3());
  const side = new THREE.Vector3(), other = new THREE.Vector3();
  for (let t = 0; t < count; t += 1) {
    let turn = 0, length = 0;
    for (let k = 0; k < 3; k += 1) {
      p[k].fromBufferAttribute(position, corner(t, k));
      n[k].fromBufferAttribute(normal, corner(t, k));
    }
    for (let k = 0; k < 3; k += 1) {
      turn += n[k].distanceToSquared(n[(k + 1) % 3]);
      length += p[k].distanceToSquared(p[(k + 1) % 3]);
    }
    // A ball's mean depth is 4/3 of its radius, and its curvature is 1 over the radius.
    curve[t] = length > 0 ? Math.min(1, 0.75 * depth * Math.sqrt(turn / length)) : 0;
    size[t] = side.subVectors(p[1], p[0]).cross(other.subVectors(p[2], p[0])).length();
  }
  const ball = new Float32Array(position.count), area = new Float32Array(position.count);
  for (let t = 0; t < count; t += 1) for (let k = 0; k < 3; k += 1) area[corner(t, k)] += size[t];
  for (let pass = 0; pass < 6; pass += 1) {
    ball.fill(0);
    for (let t = 0; t < count; t += 1) for (let k = 0; k < 3; k += 1) ball[corner(t, k)] += curve[t] * size[t];
    for (let v = 0; v < ball.length; v += 1) if (area[v] > 0) ball[v] /= area[v];
    for (let t = 0; t < count; t += 1) curve[t] = (ball[corner(t, 0)] + ball[corner(t, 1)] + ball[corner(t, 2)]) / 3;
  }
  geometry.setAttribute("solarisBall", new THREE.BufferAttribute(ball, 1));
}

function addLightThrough(shader) {
  const source = shader.fragmentShader;
  if (!source.includes(THROUGH) || !source.includes(SHOWN) || !shader.vertexShader.includes(PLACED)) {
    console.warn("solaris-three: this three.js has a different glass shader, so lights won't show through glass");
    return;
  }
  shader.vertexShader = `attribute float solarisBall;\nvarying float vSolarisBall;\n${
    shader.vertexShader.replace(PLACED, `${PLACED}\nvSolarisBall = solarisBall;`)}`;
  shader.fragmentShader = source.replace(THROUGH, `${THROUGH}\n${LIGHT_THROUGH}`).replace(SHOWN, `${SHOWN}\n${ADD_LIGHT}`);
}

// Two paths, each looked up as if in a mirror facing the way it leaves: straight out of the back of the glass, and
// off the inside of the back and out of the front, which is what fills the middle of a ball. Where the back is, is
// guessed from how curved the surface is: see measureRoundness.
// A bump that turns a reflection by 2 turns light through two faces by about 0.707 (ior - 1), and light off the
// inside by about 2 ior. three squares roughness, hence the square roots.
const LIGHT_THROUGH = `
#ifdef USE_TRANSMISSION
  varying float vSolarisBall;
  vec3 solarisThrough = vec3( 0.0 );
  struct SolarisPath { vec3 at; vec3 to; float roughness; vec3 weight; };
  void solarisPaths( const in vec3 position, const in vec3 normal, const in vec3 view, const in PhysicalMaterial material, out SolarisPath paths[ 2 ] ) {
    float ior = max( material.ior, 1.0001 ), depth = length( getVolumeTransmissionRay( normal, view, thickness, ior, modelMatrix ) ), ball = saturate( vSolarisBall );
    vec3 in1 = refract( - view, normal, 1.0 / ior );
    vec3 back = normalize( mix( - normal, normal - 2.0 * dot( normal, in1 ) * in1, ball ) );
    vec3 out1 = refract( in1, - back, ior );
    bool leaves = dot( out1, out1 ) > 0.5; // or the back is a perfect mirror from inside
    float f0 = pow2( ( ior - 1.0 ) / ( ior + 1.0 ) ), mirrored = leaves ? f0 + ( 1.0 - f0 ) * pow( 1.0 - saturate( dot( out1, back ) ), 5.0 ) : 1.0;
    paths[ 0 ] = SolarisPath( position + in1 * depth, leaves ? out1 : in1, material.roughness * sqrt( 0.3535 * ( ior - 1.0 ) ), vec3( 1.0 - mirrored ) );
    vec3 in2 = reflect( in1, back );
    vec3 front = normalize( mix( normal, back - 2.0 * dot( back, in2 ) * in2, ball ) );
    vec3 out2 = refract( in2, - front, ior );
    paths[ 1 ] = SolarisPath( position + ( in1 + in2 ) * depth, dot( out2, out2 ) > 0.5 ? out2 : in2, material.roughness * sqrt( ior ),
      mirrored * material.diffuseContribution * volumeAttenuation( depth, attenuationColor, attenuationDistance ) );
    for ( int i = 0; i < 2; i ++ ) paths[ i ].roughness = clamp( paths[ i ].roughness, 0.0525, 1.0 );
  }
  void solarisDirect( const in IncidentLight light, const in vec3 position, const in vec3 normal, const in vec3 view, const in vec3 coatNormal, const in PhysicalMaterial material, inout ReflectedLight reflected ) {
    RE_Direct_Physical( light, position, normal, view, coatNormal, material, reflected );
    SolarisPath paths[ 2 ];
    solarisPaths( position, normal, view, material, paths );
    for ( int i = 0; i < 2; i ++ ) {
      vec3 to = paths[ i ].to;
      float alpha = pow2( paths[ i ].roughness ), facing = saturate( dot( to, light.direction ) );
      solarisThrough += paths[ i ].weight * light.color * facing * D_GGX( alpha, saturate( dot( to, normalize( light.direction + to ) ) ) )
        * V_GGX_SmithCorrelated( alpha, facing, 1.0 );
    }
  }
  #undef RE_Direct
  #define RE_Direct solarisDirect
  #if NUM_RECT_AREA_LIGHTS > 0
    void solarisRect( const in RectAreaLight light, const in vec3 position, const in vec3 normal, const in vec3 view, const in vec3 coatNormal, const in PhysicalMaterial material, inout ReflectedLight reflected ) {
      RE_Direct_RectArea_Physical( light, position, normal, view, coatNormal, material, reflected );
      vec3 corners[ 4 ];
      corners[ 0 ] = light.position + light.halfWidth - light.halfHeight;
      corners[ 1 ] = light.position - light.halfWidth - light.halfHeight;
      corners[ 2 ] = light.position - light.halfWidth + light.halfHeight;
      corners[ 3 ] = light.position + light.halfWidth + light.halfHeight;
      SolarisPath paths[ 2 ];
      solarisPaths( position, normal, view, material, paths );
      for ( int i = 0; i < 2; i ++ ) {
        vec3 to = paths[ i ].to; // the eye sits a hair off it: LTC needs a side to call up
        vec3 eye = normalize( to + 0.01 * cross( to, abs( to.x ) < 0.9 ? vec3( 1, 0, 0 ) : vec3( 0, 1, 0 ) ) );
        vec4 t = texture2D( ltc_1, LTC_Uv( to, eye, paths[ i ].roughness ) );
        solarisThrough += paths[ i ].weight * light.color * LTC_Evaluate( to, eye, paths[ i ].at,
          mat3( vec3( t.x, 0, t.y ), vec3( 0, 1, 0 ), vec3( t.z, 0, t.w ) ), corners );
      }
    }
    #undef RE_Direct_RectArea
    #define RE_Direct_RectArea solarisRect
  #endif
#endif`;

const ADD_LIGHT = `
#ifdef USE_TRANSMISSION
  totalDiffuse += solarisThrough * material.transmission * material.diffuseContribution
    * ( 1.0 - EnvironmentBRDF( n, v, material.specularColorBlended, material.specularF90, material.roughness ) )
    * volumeAttenuation( length( getVolumeTransmissionRay( n, v, material.thickness, material.ior, modelMatrix ) ), material.attenuationColor, material.attenuationDistance );
#endif`;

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
  root.traverse((o) => { if (o.isMesh) { o.receiveShadow = true; o.castShadow = !isGlass(o); } });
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
