# RenderMan materials on the web

The glTF export reads a material's RenderMan surface and writes the closest material a browser can draw. It reads **PxrSurface**, **PxrLayerSurface** with nothing wired into its layer input, and **PxrDisneyBsdf**. Nothing is rendered or baked, so the result holds from every angle.

It is a translation, not a match. Compare it with your render before you publish.

## Which material wins

| The material has | The `.glb` gets |
|---|---|
| A RenderMan surface this page reads | The translation |
| The same, with a pattern on its main colour or roughness that no `.glb` can hold, and a stand-in | The stand-in. The report names the pattern |
| The same, with no stand-in, or only the plain grey preview Houdini adds by itself, such as `pxrsurface1_preview` | The translation. In place of the pattern, its image's average colour, UDIM tiles included, or else the flat value under the wire. The report says which, and says when that is flat grey |
| Any other renderer surface, Lama included, and a stand-in | The stand-in |

A stand-in is the UsdPreviewSurface or MaterialX surface beside the RenderMan one. USD Folder, USDZ and X3D always use it.

**To use the stand-in instead**, set `web:materials` to `standin`, on one material or on `/WebSettings` for all of them. In a Python Script LOP above the Web Export node:

```python
from pxr import Sdf
prim = hou.pwd().editableStage().OverridePrim("/materials/glass_sphere")  # or "/WebSettings"
prim.CreateAttribute("web:materials", Sdf.ValueTypeNames.Token).Set("standin")
```

A stand-in made by projecting a render will look closer than the translation from that one camera, and wrong from the others.

## PxrSurface

RenderMan adds its lobes together. glTF has one layered material. So the values are solved from what each lobe puts on screen, not copied across one by one. An input with no value uses RenderMan 28's default, because Houdini leaves out any value that equals it.

| RenderMan | Becomes | What is lost |
|---|---|---|
| `refractionGain` × `refractionColor` | Transmission and base colour | Only opaque things show through. Glass behind glass is missing. No caustics |
| `reflectionGain` | Specular amount | |
| `glassIor` | Index of refraction | Light bends once, by the average depth of the shape, not through its real back face |
| `glassRoughness` | Roughness | One roughness for reflection and refraction |
| `glassRefractionRoughness` | Roughness, with the sharper reflection moved to a clear coat | The coat reflects at an index of 1.5 |
| `glassRefraction2...`, `glassAnisotropy` | | All of it |
| `thinGlass` | Glass with no thickness | |
| The shape | Thickness: 4 × volume ÷ area, the mean path through a convex solid. An open mesh gets none | The real path of each ray |
| `extinction` | Attenuation colour and distance | `ssAlbedo` and `volumeGlow`: the fog tints but does not scatter or glow |
| `diffuseGain` × `diffuseColor` | Base colour | With glass, both share one colour |
| `diffuseRoughness` | Diffuse roughness | three.js reads it. Other viewers may not |
| `diffuseTransmitGain` | | Light through leaves and paper |
| Subsurface gain × colour | Added to the base colour | The soft bleed, and every distance |
| `singlescatterGain` | | All of it |
| Primary specular: face and edge colour, `specularRoughness` | Specular colour, amount and roughness | Edge tint, Fresnel exponent, anisotropy. Beckmann is drawn as GGX, with a softer tail |
| Primary specular in Physical mode: index, extinction, edge colour as amount | The same | The same |
| A strong coloured specular over black diffuse | Metal | The edge goes to white |
| Rough specular | A clear coat when it is the sharper of the two, else the main highlight when it is the stronger | The weaker lobe |
| Clear coat | Clear coat amount and roughness | Colour, absorption, and any facing reflection other than 4% |
| Iridescence, Physical | Thin film | It sits over the highlight instead of adding to it |
| Iridescence, Artistic | | All of it |
| Fuzz gain, colour, cone angle | Sheen | The falloff differs |
| `glowGain` × `glowColor` | Emission | It lights nothing else |
| `presence` | Opacity. A map becomes a cut-out at 0.5 | Soft edges |
| `bumpNormal` from PxrNormalMap | Normal map | Any strength other than 1. Bump from height, and the bump of a single lobe |
| Displacement | | All of it |

The report names each of these for the material it happens to. A lobe that is off is not mentioned.

**PxrLayerSurface** uses its own default for `glassRefractionRoughness`, 0.1, and has no second refraction.

### Images

A PNG or JPEG wired straight into the main colour, the roughness, the glow, presence or the normal goes into the file. `.tex` and `.exr` files, UDIM tiles and procedural patterns do not. Save them as one PNG to have them translated.

| On the pattern node | What happens |
|---|---|
| `swrap`, `twrap` | Periodic and clamp carry over. Black outside the image is lost |
| PxrManifold2D `name_uvSet` | The image uses that UV set. A file holds one set, so maps on a second one are left out. A mesh without that set uses its main UVs, and the report says so |
| PxrManifold2D transforms | A moved, tiled, turned or mirrored image is left out, unless `enableTransforms` is off |
| `randomize`, `warp`, `primvarS` | The image is left out. With `randomize` off or nothing in `warp`, their settings are ignored, as in RenderMan |
| `colorScale`, `colorOffset`, `saturation`, `firstChannel` | The image is left out. `alphaScale` and `alphaOffset` count only when the alpha is what is wired |
| `linearize` on a colour | The same as glTF, which always reads colour as sRGB. Off, the image looks darker than in RenderMan, and the report says so |
| `linearize` on any other input | Lost |
| `blur` | Lost |
| PxrNormalMap `orientation` DirectX, `flipX`, `flipY`, `invertBump`, `reverse` | The map is left out. Flip its green channel, save it, and set OpenGL |
| PxrNormalMap `bumpScale`, `adjustAmount`, `surfaceNormalMix` | The map goes in at full strength |
| PxrNormalMap `disable` | No map, as in RenderMan |

**Two things still to check with a RenderMan render:**

- `orientation` Custom with no flips, which is PxrNormalMap's default, is taken to mean OpenGL.
- `invertT` is on by default on the texture and on the manifold. Both on together is taken to mean the image is the right way up.

PxrDisneyBsdf is close to glTF already: base colour, metallic, roughness, index, transmission, coat, sheen and emission carry over. Anisotropy, diffuse transmission and soft subsurface are lost.

## Glass in the page

three.js shows objects through glass, but never lights, so a softbox behind a glass leaves it black. The exported page adds what a lighter expects to see:

- Every light is looked up along two paths: straight through the glass, and off the inside of its back.
- How far each path bends comes from the curve of the surface. A flat face passes light on like a slab, and a round one like a ball.
- Each path blurs by its own share of the roughness.
- Glass casts no shadow. RenderMan's would be tinted and bright in the middle.

This is in `viewer/page/solaris-three.js`. Another viewer, given only the `.glb`, shows the glass without it.

## Where it lives

| Path | Holds |
|---|---|
| `python/webexport/renderman.py` | The translation |
| `python/webexport/surfaces.py` | `read_look()`, which decides between the translation and the stand-in |
| `python/webexport/profiles/shared.py` | The report rows, made from the same values the file gets |
| `viewer/page/solaris-three.js` | Lights through glass |
| `tests/test_webexport_renderman.py` | One small stage per case |
