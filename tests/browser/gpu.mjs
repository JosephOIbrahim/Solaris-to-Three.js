// How the browser tests start Chromium, shared by smoke.mjs and page.mjs.
//   default      software rendering (SwiftShader), the same everywhere, CI included
//   GPU=1        the machine's own graphics card; the run fails if the browser fell back to software
//   CHROME=path  use this browser instead of Playwright's own download
export const GPU = process.env.GPU === "1";
export const launchOptions = {
  executablePath: process.env.CHROME || undefined,
  args: GPU
    ? ["--ignore-gpu-blocklist", "--enable-gpu"]
    : ["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"],
};

// What WebGL says it draws with. Read it, so a silent software fallback cannot pass as a GPU run.
export async function renderer(browser) {
  const page = await browser.newPage();
  const name = await page.evaluate(() => {
    const gl = document.createElement("canvas").getContext("webgl2");
    if (!gl) return "no WebGL2";
    const info = gl.getExtension("WEBGL_debug_renderer_info");
    return gl.getParameter(info ? info.UNMASKED_RENDERER_WEBGL : gl.RENDERER);
  });
  await page.close();
  return name;
}
export const softwareRenderer = (name) => /swiftshader|llvmpipe|software|basic render|no WebGL2/i.test(name);
export const rendererCheck = (name) => [`drawn by ${name}`, GPU ? !softwareRenderer(name) : name !== "no WebGL2"];
