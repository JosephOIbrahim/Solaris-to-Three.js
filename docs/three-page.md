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
- Shadows from up to four sphere, spot or distant lights.

## What it does not show

The loss report lists these per stage, before you export.

- Shadows from area lights. three.js has none.
- Glass through glass, caustics, and the shadow of glass.
- MaterialX graphs. Constants and image maps travel; procedural nodes do not.
- Variants that change geometry. Only looks switch.
- Subdivision. The cage ships.
- Volumes, curves and skinning.
- A second dome, and a dome that moves.
- `.rat` skies and textures. Convert them first.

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

After changing the `three` version in `package.json`, run `npm ci`, then `python tools/vendor_three.py`.
