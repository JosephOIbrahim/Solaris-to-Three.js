<p>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/logo-lockup-dark.png">
    <img src="docs/assets/logo-lockup-light.png" alt="Solaris to three.js, OpenUSD in the browser" width="440">
  </picture>
</p>

# Put your Solaris scene on the web.

One node at the end of your Houdini network writes files a browser can open, and warns you first about anything a format will lose.

<br>

<a href="https://github.com/JosephOIbrahim/Solaris-to-Three.js/releases/download/v1.0.0/solaris-to-three-v1.0.0-houdini22.zip"><img src="assets/readme/download-for-houdini-22.svg" alt="Download for Houdini 22" height="64"></a>

<sub>Version 1.0.1. Writes USD Folder, glTF, X3D and USDZ from Houdini 22.<br>The download is v1.0.0. Clone the repo for the newest fixes.</sub>

<br>

<a href="docs/media/explainer.mp4"><img src="docs/images/variants.png" width="360" alt="The test scene in the browser: one asset, three looks switched live"></a>

<sub>One asset, three looks, switched live in the browser. <a href="docs/media/explainer.mp4">Watch the explainer</a>.</sub>

<br>

> [!WARNING]
> **The default USD viewer is for local testing only.** It uses Needle's packages, which don't allow commercial use without Needle's agreement. The exporter, the glTF and X3D players, and the plain USD route (`?route=js`) don't use them.

<br>

| Go to | When you want to |
|:---|:---|
| **[01 Install](#01-install)** | Get the Web Export node into Houdini |
| **[02 Export](#02-export)** | Turn a stage into web files |
| **[03 See it in a browser](#03-see-it-in-a-browser)** | Run the viewer with the test scene |
| **[04 When you get stuck](#04-when-you-get-stuck)** | Fix something that isn't working |
| **[05 Reference](#05-reference)** | Read the docs, limits and licenses |

<img src="assets/readme/section-1.svg" alt="Section 1 of 5" width="100%" height="80">

## 01 Install

**1. Download and unzip**

Get [v1.0.0](https://github.com/JosephOIbrahim/Solaris-to-Three.js/releases/download/v1.0.0/solaris-to-three-v1.0.0-houdini22.zip). Unzip it somewhere permanent, because Houdini loads it from that folder.

<br>

**2. Run the installer**

You need Python 3. In that folder:

```bash
python scripts/install_package.py
python scripts/doctor.py
```

The second command checks your setup. Look for `READY FOR HOUDINI 22`.

<br>

**3. Restart Houdini**

You'll see a new **Web Export** menu.

<img src="assets/readme/section-2.svg" alt="Section 2 of 5" width="100%" height="80">

## 02 Export

**1. Add the node.** In `/stage`, press **Tab** and choose **Web Export**. Connect the end of your network to it.

**2. Click Check.** Read what each format keeps and loses. Nothing is written yet.

**3. Click Export.** A format with a blocking problem is skipped. The others still write.

**4. Click Preview** to open the USD version in your browser. First set the output folder to `stages/<name>/` inside the folder you unzipped, and run `npm ci` there. Exports saved elsewhere don't open by themselves.

<br>

```mermaid
flowchart TD
    accTitle: How an export works
    accDescr: You click Check. The node reads your stage and reports what each format will lose. You click Export and the node writes the files.
    A["You click<br/>Check"] --> B["Stage<br/>read"]
    B --> C["Losses<br/>reported"]
    C --> D["You click<br/>Export"]
    D --> E["Web files<br/>written"]
    classDef default fill:#CFCFCF,stroke:#0A0A0A,stroke-width:1.5px,color:#0A0A0A
    classDef software fill:#FF7759,stroke:#0A0A0A,stroke-width:2.5px,color:#0A0A0A
    class B,C,E software
    linkStyle default stroke:#808080,stroke-width:2px
```

<sub>Orange is Web Export. Gray is you.</sub>

<br>

| Format | Pick it when you want |
|:---|:---|
| **USD Folder** | The full stage, with variants and instancing |
| **glTF** | One file that most 3D web tools can open |
| **X3D** | An open, readable text format |
| **USDZ** | One archive for USD apps. Apple Quick Look is untested |

**[See what each format keeps](docs/guide.md#four-formats-from-one-node)** · **[Every node setting](docs/web-export.md)**

<img src="assets/readme/section-3.svg" alt="Section 3 of 5" width="100%" height="80">

## 03 See it in a browser

You need Node 22 or newer, and Chrome or Edge on a desktop.

```bash
git clone https://github.com/JosephOIbrahim/Solaris-to-Three.js.git
cd Solaris-to-Three.js
npm ci
npm start
```

Open `http://127.0.0.1:5180` to see the test scene.

<br>

**To open an export made elsewhere,** copy its folder to `stages/<name>/`, then go to `/?stage=/stages/<name>/<root>.usda`. Git ignores everything you put there.

**To put it on a website,** your host must send two security headers. [See which ones](docs/guide.md#the-browser-runtime).

<img src="assets/readme/section-4.svg" alt="Section 4 of 5" width="100%" height="80">

## 04 When you get stuck

| What you see | Try this first |
|:---|:---|
| **No Web Export menu** | Restart Houdini, then run `python scripts/doctor.py` |
| **`FIX FIRST` in the report** | Fix those items. That format won't write until you do |
| **Gray materials in the browser** | Read the status line. It names each one that fell back |
| **"Not cross-origin isolated"** | Use `npm start`, or add the two headers on your host |
| **Preview doesn't open** | Install Node 22, then run `npm ci` |

**[Known traps](docs/gotchas.md)** · **[Report a bug](https://github.com/JosephOIbrahim/Solaris-to-Three.js/issues)**

<img src="assets/readme/section-5.svg" alt="Section 5 of 5" width="100%" height="80">

## 05 Reference

| Page | What it holds |
|:---|:---|
| **[Full guide](docs/guide.md)** | The idea, both pipelines, every tool, the repo map and roadmap |
| **[Web Export node](docs/web-export.md)** | Install, settings and reports |
| **[Architecture](docs/architecture.md)** | How the browser side works |
| **[Beta testing](docs/beta-testing.md)** | What to try, and how to report it |
| **[Changelog](CHANGELOG.md)** | What changed in each version |

**Still untested:** a real production export from Karma, and Apple Quick Look.

<br>

### License

[MIT](LICENSE) for this repo's own code. © 2026 Joseph O. Ibrahim.

<details>
<summary><strong>Third-party licenses</strong></summary>

<br>

| Part | License |
|:---|:---|
| `@needle-tools/usd` and `@needle-tools/materialx` | **PolyForm Noncommercial 1.0.0.** Local evaluation only, until Needle agrees commercial terms (hi@needle.tools). Installed from npm, not included here |
| three.js | MIT |
| X_ITE, loaded from jsDelivr | MIT |
| OpenUSD | Its own license |

</details>
