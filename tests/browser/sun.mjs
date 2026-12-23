// Dome orientation: find the sun of fixtures/stage/env/sky.hdr where USD says it is.
// The sky's writer (tools/make_stage.py) puts the sun at texel u = atan2(z, x) / 2pi, row = acos(y) / pi
// of SUN below. USD reads a latlong image with the OpenEXR convention (UsdLux DomeLight docs): latitude
// +pi/2 on the top row, longitude +pi at the left edge falling to -pi at the right, longitude 0 = +Z,
// longitude pi/2 = +X. Then the dome's rotateY places it in the world.
export const DOME_ROTATE_Y = 75; // must match dome.AddRotateYOp().Set(...) in tools/make_stage.py
export function sunDirection() {
  const [x, y, z] = [-0.55, 0.62, 0.56], n = Math.hypot(x, y, z);
  const u = ((Math.atan2(z / n, x / n) + 2 * Math.PI) % (2 * Math.PI)) / (2 * Math.PI);
  const lat = Math.PI / 2 - Math.acos(y / n), lon = Math.PI - 2 * Math.PI * u;
  const local = [Math.cos(lat) * Math.sin(lon), Math.sin(lat), Math.cos(lat) * Math.cos(lon)];
  const a = (DOME_ROTATE_Y * Math.PI) / 180, [lx, ly, lz] = local;
  const world = [lx * Math.cos(a) + lz * Math.sin(a), ly, -lx * Math.sin(a) + lz * Math.cos(a)];
  // Where the viewer drew the sun before this fix: three's own equirect frame, dome xform ignored.
  const alpha = 2 * Math.PI * (u - 0.5);
  const old = [Math.cos(lat) * Math.cos(alpha), Math.sin(lat), Math.cos(lat) * Math.sin(alpha)];
  return { world, unrotated: local, old };
}
