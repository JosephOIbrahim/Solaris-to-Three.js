# The three.js page

A glTF export is a folder you can put on any web host. Nothing in it needs Node, npm, a CDN or Needle.

## Run it

01. On the Web Export LOP, tick **glTF** and press **Export**.
02. Press **Preview**. With **USD Folder** unticked it opens this page, when the output folder is under `stages/`.
03. To see it anywhere else, serve the folder: `python -m http.server` in it, then open `http://127.0.0.1:8000/<name>.html`.
04. To publish, upload the whole folder to any static host.

## What Export writes

| File | Holds |
|---|---|
| `<name>.glb` | Geometry, materials, textures, camera, animation, lights and looks |
| `<name>.html` | The page |
| `<name>_sky.hdr` | The dome's image, when there is one |
| `solaris-three/` | The module and its copy of three.js r187, about 2.8 MB before compression. The same in every export |

## What you see

- The stage through its own camera, whole frame visible at any window shape. Drag to orbit.
- The dome as sky and reflections, rect and disk lights as area lights, and sphere, spot and distant lights in the units of [lighting.md](lighting.md).
- The title and one word per look, set on the picture. The look you see is underlined. **Show Title and Look Buttons** off leaves the picture alone.
- RenderMan's PxrSurface and PxrDisneyBsdf, translated: see [renderman.md](renderman.md). Lights shine through glass.
- Light linking. An object skips the lights it skips in Houdini, the dome included.
- Shadows from up to four sphere, spot or distant lights.

## What it does not show

The loss report lists these per stage, before you export.

- Shadows from area lights. three.js has none.
- Shadow linking, and a light linked to some faces of a mesh. A light takes or skips the whole mesh.
- Glass through glass, caustics, and the shadow of glass.
- MaterialX graphs. Constants and image maps travel; procedural nodes do not.
- Variants that change geometry. Only looks switch.
- Subdivision. The cage ships.
- Volumes, curves and skinning.
- A second dome, and a dome that moves.
- `.rat` skies and textures. Convert them first.

## Light linking

three.js lights every object with every light. The `.glb` numbers each linked light (`extras.web.light.link`) and lists on each object the numbers it skips (`extras.web.unlit`). The page gives such an object its own copy of its material, and the shader steps over those lights. Another viewer ignores both and lights everything.

- Skipped lights are not computed, so linking makes a heavy scene faster. 35 rect lights on 82 materials, each object lit by 7 of them, drew in 49 ms instead of 170 ms with software rendering. The copies share one shader.
- An object seen through glass, or reflected in it, keeps its own lighting. A sky behind glass still shows through glass the dome skips.
- In your own app, render `stage.scene` itself. A material you put on an object by hand takes every light.

## In your own three.js app

Copy `solaris-three/solaris-three.js` next to your code. It imports `three` by name, so your bundler or import map supplies it.

```js
import { loadSolaris, matchCamera } from "./solaris-three.js";

const stage = await loadSolaris("hero.glb", { renderer });
matchCamera(camera, stage, innerWidth / innerHeight);
await stage.setLook("gold");
// each frame
stage.update(delta);
renderer.render(stage.scene, camera);
```

## When it breaks

| You see | Do |
|---|---|
| "This page needs a web server" | The file was opened from disk. Serve the folder |
| "Could not show this scene" | A file is missing from the host, usually the `.glb` or `<name>_sky.hdr`. The line under it says more, and so does the browser console |
| No look buttons | Looks come from variant sets that change material values. The report says what it did with each set |
| No packed roughness and metallic map | Those two files were not PNG. Install Pillow in Houdini's Python, or save them as PNG |

## Where it lives

| Path | Holds |
|---|---|
| `viewer/page/page.html` | The page template |
| `viewer/page/solaris-three.js` | The module |
| `viewer/page/three/` | three.js, copied by `tools/vendor_three.py`. Do not edit |
| `python/webexport/writers/page.py` | Writes the page beside the `.glb` |
| `tests/browser/page.mjs` | Opens an export in a browser and checks it: `npm run test:page` |
| `tests/browser/links.mjs` | Checks light linking against three.js with the skipped lights off: `npm run test:links` |

After changing the `three` version in `package.json`, run `npm ci`, then `python tools/vendor_three.py`.
