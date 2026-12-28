// The 3D object on the home page: one real file as cubes, with the bits of its checksum as the pattern.
// It only draws while something moves, so a page left open costs nothing.
import { AmbientLight, BoxGeometry, Color, DirectionalLight, Group, InstancedMesh, MathUtils, MeshLambertMaterial, Object3D,
  PerspectiveCamera, Scene, WebGLRenderer } from "/three.js";

const { clamp, lerp, smoothstep } = MathUtils;
const SIDE = 16;                 // 16 by 16 cubes show the 256 bits of a SHA-256
const FACE = SIDE * SIDE;
const FOV = 28;
const INTRO = 1500;              // milliseconds in which the cubes come together

// Where the object stands in each chapter: how far to the side, how it is turned, how far its layers are apart.
const POSES = [
  { side: 1, x: 0.38, y: -0.62, apart: 1 },
  { side: 1, x: 0.3, y: -0.98, apart: 5.2 },
  { side: -1, x: 0, y: 0.16, apart: 1 },
  { side: 1, x: 0.24, y: -0.42, apart: 1 },
];

export function start(canvas, { bits, cubes, onRow }) {
  const renderer = new WebGLRenderer({ canvas, alpha: true, antialias: true, powerPreference: "low-power" });
  renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
  renderer.shadowMap.enabled = true;
  const scene = new Scene();
  const camera = new PerspectiveCamera(FOV, 1, 1, 400);
  camera.position.z = 70;
  const sun = new DirectionalLight(0xffffff, 2.6);
  sun.position.set(-18, 26, 34);
  sun.castShadow = true;
  sun.shadow.mapSize.set(1024, 1024);
  sun.shadow.bias = -0.002;
  Object.assign(sun.shadow.camera, { left: -26, right: 26, top: 26, bottom: -26, near: 1, far: 110 });
  scene.add(new AmbientLight(0xffffff, 1.5), sun);

  const layers = Math.ceil(cubes / FACE);
  const shape = new BoxGeometry(0.88, 0.88, 0.88);
  const copy = new InstancedMesh(shape, new MeshLambertMaterial(), cubes);
  const original = new InstancedMesh(shape, new MeshLambertMaterial(), cubes);
  copy.castShadow = copy.receiveShadow = original.castShadow = original.receiveShadow = true;
  for (const mesh of [copy, original]) mesh.frustumCulled = false;       // the cubes travel outside the shape's own box
  const [group, twin] = [new Group(), new Group()];
  group.add(copy);
  twin.add(original);
  scene.add(group, twin);

  // Each cube's place, and the direction it flies in. The numbers only look random, so every visit is the same.
  const noise = (n) => { const s = Math.sin(n * 127.1) * 43758.5453; return s - Math.floor(s); };
  const places = Array.from({ length: cubes }, (_, i) => {
    const [layer, row, col] = [Math.floor(i / FACE), Math.floor((i % FACE) / SIDE), i % SIDE];
    return { layer, row, dark: bits[i % FACE] === 1, x: col - (SIDE - 1) / 2, y: (SIDE - 1) / 2 - row, z: (layers - 1) / 2 - layer,
      fly: [noise(i + 1) * 2 - 1, noise(i + 2.3) * 2 - 1, noise(i + 5.7) * 2 - 1], wait: noise(i + 9.1) };
  });

  const colours = {};
  function recolour() {
    const style = getComputedStyle(canvas);
    for (const name of ["one", "zero", "blank"]) colours[name] = new Color(style.getPropertyValue(`--cube-${name}`).trim());
    wake();
  }

  const helper = new Object3D();
  function place(mesh, { apart, rows, away, plain }) {
    places.forEach((c, i) => {
      // `rows` is how many rows were checked. A cube turns over as its row is reached, and shows its colour halfway.
      const turned = plain ? 1 : clamp(rows - c.row, 0, 1);
      const gone = clamp((away * 1.5 - c.wait * 0.5), 0, 1);
      const far = gone * gone * 46;
      helper.position.set(c.x + c.fly[0] * far, c.y + (c.fly[1] + 0.35) * far, c.z * apart + c.fly[2] * far
        + (c.dark && !plain && c.layer === 0 ? Math.sin(turned * Math.PI) * 1.4 : 0));
      helper.rotation.set(turned * Math.PI + c.fly[1] * gone * 5, c.fly[0] * gone * 5, 0);
      helper.scale.setScalar(Math.max(0.001, 1 - gone * gone));
      helper.updateMatrix();
      mesh.setMatrixAt(i, helper.matrix);
      mesh.setColorAt(i, turned < 0.5 ? colours.blank : c.dark ? colours.one : colours.zero);
    });
    mesh.instanceMatrix.needsUpdate = mesh.instanceColor.needsUpdate = true;
  }

  let [width, height] = [1, 1];
  let poses = POSES;
  /** `rooms` is how many pixels each chapter leaves free above its text. Narrow screens put the object there. */
  function resize(rooms) {
    [width, height] = [canvas.clientWidth || 1, canvas.clientHeight || 1];
    renderer.setSize(width, height, false);
    poses = POSES.map((pose, i) => ({ ...pose, room: clamp(rooms[i] / height, 0.1, 1) }));
    camera.aspect = width / height;
    camera.updateProjectionMatrix();
    wake();
  }

  function draw(p, intro) {
    const seenHeight = 2 * camera.position.z * Math.tan(MathUtils.degToRad(FOV / 2));
    const seenWidth = seenHeight * camera.aspect;
    const narrow = width < 960;
    const steps = [smoothstep(p, 0.08, 0.9), smoothstep(p, 1.35, 1.95), smoothstep(p, 2.55, 3)];
    const now = steps.reduce((pose, step, i) => Object.fromEntries(Object.entries(pose).map(([key, v]) => [key, lerp(v, poses[i + 1][key], step)])), poses[0]);
    const fit = narrow ? Math.min(seenWidth * 0.62, seenHeight * now.room * 0.7) : Math.min(seenWidth * 0.31, seenHeight * 0.58);
    const scale = fit / SIDE;
    group.scale.setScalar(scale);
    group.position.set(narrow ? 0 : now.side * seenWidth * 0.235, narrow ? seenHeight * (0.5 - now.room * 0.52) : 0, 0);
    group.rotation.set(now.x + pointer.y * 0.1, now.y + pointer.x * 0.16, 0);
    // Blank before the check, and filled in row by row during it.
    const blanked = smoothstep(p, 1.4, 1.9);
    const rows = p < 2 ? (1 - blanked) * (SIDE + 1) : clamp((p - 2) / 0.45, 0, 1) * (SIDE + 1);
    place(copy, { apart: now.apart, rows, away: 1 - intro, plain: false });
    onRow(p < 1.9 ? 0 : Math.floor(Math.min(rows, SIDE)));

    twin.visible = p > 2.55 && p < 3.75;
    if (twin.visible) {
      const out = smoothstep(p, 2.55, 2.95);
      const small = scale * (narrow ? 0.72 : 0.8);
      twin.scale.setScalar(small * out);
      group.scale.setScalar(lerp(scale, small, out));
      const step = small * SIDE * 0.66 * out;
      twin.position.set(group.position.x + step, group.position.y + step * 0.25, -8);
      group.position.x -= step * 0.8;
      twin.rotation.copy(group.rotation);
      place(original, { apart: 1, rows: SIDE + 1, away: smoothstep(p, 3.0, 3.6), plain: true });
    } else if (p >= 3.75) {
      const small = scale * (narrow ? 0.72 : 0.8);
      group.scale.setScalar(small);
      group.position.x -= small * SIDE * 0.66 * 0.8;
    }
    renderer.render(scene, camera);
  }

  const pointer = { x: 0, y: 0 };
  const aim = { p: 0, x: 0, y: 0 };
  let [shown, began, last, frame] = [null, null, 0, 0];

  function tick(time) {
    frame = 0;
    began ??= time;
    const pull = 1 - Math.exp(-Math.min(time - last, 60) / 110);
    last = time;
    shown = shown === null ? aim.p : lerp(shown, aim.p, pull);
    pointer.x = lerp(pointer.x, aim.x, pull * 0.6);
    pointer.y = lerp(pointer.y, aim.y, pull * 0.6);
    const intro = clamp((time - began) / INTRO, 0, 1);
    const still = Math.abs(shown - aim.p) < 0.0004 && Math.abs(pointer.x - aim.x) + Math.abs(pointer.y - aim.y) < 0.002;
    if (still) shown = aim.p;
    draw(shown, 1 - (1 - intro) ** 3);
    if (!still || intro < 1) wake();
  }
  function wake() {
    if (!frame) frame = requestAnimationFrame(tick);
  }

  recolour();
  return {
    recolour, resize,
    scrollTo(p) { aim.p = p; wake(); },
    pointAt(x, y) { [aim.x, aim.y] = [x, y]; wake(); },
    stop() {
      cancelAnimationFrame(frame);
      frame = -1;
      for (const mesh of [copy, original]) { mesh.material.dispose(); mesh.dispose(); }
      shape.dispose();
      renderer.dispose();
      renderer.forceContextLoss();
    },
  };
}
