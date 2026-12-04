// Renders a VRM model with three.js and drives its face: blinking, idle motion,
// a mood expression that eases in and out, and a mouth value the speech player
// sets every frame.
import * as THREE from "three";
import { GLTFLoader } from "three/addons/loaders/GLTFLoader.js";
import { VRMLoaderPlugin, VRMUtils } from "@pixiv/three-vrm";

const MOODS = ["happy", "angry", "sad", "relaxed", "surprised"];
const VOWELS = ["aa", "ih", "ou", "ee", "oh"]; // VRM mouth shapes, driven by lip sync
const halve = (faces) => Object.fromEntries(Object.entries(faces).map(([k, w]) => [k, w / 2]));

export class Avatar {
  // idleFps: draw at most this many frames a second while she isn't talking
  // (0 = every frame). Lip sync always runs at full rate.
  constructor(canvas, { idleFps = 0 } = {}) {
    // alpha: true now so the later transparent desktop window needs no changes here.
    this.renderer = new THREE.WebGLRenderer({ canvas, antialias: true, alpha: true });
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    this.renderer.outputColorSpace = THREE.SRGBColorSpace;

    this.scene = new THREE.Scene();
    this.camera = new THREE.PerspectiveCamera(28, 1, 0.1, 20);
    this.camera.position.set(0, 1.35, 1.6);

    const key = new THREE.DirectionalLight(0xffffff, 2.2);
    key.position.set(0.6, 1.8, 2.0);
    this.scene.add(key, new THREE.AmbientLight(0xffffff, 0.9));

    this.timer = new THREE.Timer();
    this.vrm = null;
    this.mouth = 0; // 0..1, set by the speech player
    // Which vowel shape the mouth has (weights for aa, ih, ou, ee, oh), also
    // set by the speech player, and the face tuner's lip sync settings:
    // strength scales the opening, shapes blends between "aa" only (0) and
    // the full vowel shapes (1).
    this.mouthShape = { aa: 1 };
    this.lipSync = { strength: 1, shapes: 1, closed: 0, closed_talking: 0, closed_moods: 0.5 };
    this._closedNow = 0;
    this._nextBlink = 2;
    this._blinkT = -1;
    // Mood expressions: each preset's weight eases toward its target every frame.
    this._exprTarget = {};   // weight while quiet
    this._exprTalking = {};  // weight while speaking (usually lower)
    this.talking = false;    // set by the page while speech plays
    this._exprNow = {};
    this._warned = new Set();
    this.idleFps = idleFps;
    this._lastDraw = -Infinity;

    new ResizeObserver(() => this._resize()).observe(canvas);
    this._resize();
    this.renderer.setAnimationLoop(() => this._tick());
  }

  async load(url) {
    const loader = new GLTFLoader();
    loader.register((parser) => new VRMLoaderPlugin(parser));
    const gltf = await loader.loadAsync(url);
    const vrm = gltf.userData.vrm;
    if (!vrm) throw new Error(`${url} is not a VRM file`);

    VRMUtils.removeUnnecessaryVertices(gltf.scene);
    VRMUtils.combineSkeletons(gltf.scene);
    VRMUtils.rotateVRM0(vrm); // VRM 0.x models face the other way
    vrm.scene.traverse((o) => { o.frustumCulled = false; });

    // Many models' smiles open the mouth. Lip sync opening it again on top looks
    // wrong, so a mood expression scales the lip-sync mouth down by its own
    // weight (VRM's "blend" mouth override) instead of stacking with it.
    for (const preset of MOODS) {
      const ex = vrm.expressionManager?.getExpression(preset);
      if (ex && ex.overrideMouth === "none") ex.overrideMouth = "blend";
    }
    // "neutral" is used to close parted lips at rest (see _closeLips). It sits
    // under everything else, so it mustn't block blinking or lip sync.
    const neutral = vrm.expressionManager?.getExpression("neutral");
    if (neutral) { neutral.overrideBlink = "none"; neutral.overrideMouth = "none"; neutral.overrideLookAt = "none"; }

    this.scene.add(vrm.scene);
    this.vrm = vrm;
    this._restPose();
    this._frame();
  }

  // Show a face made of one or more presets, e.g. { relaxed: 0.5, happy: 0.15 },
  // and a (usually weaker) version while she's speaking. Whatever was showing
  // before eases out. An empty object relaxes the face to neutral.
  setFaces(faces = {}, talkFaces = halve(faces)) {
    for (const preset of MOODS) { this._exprTarget[preset] = 0; this._exprTalking[preset] = 0; }
    const clamp = (w) => (Number.isFinite(w) ? Math.max(0, Math.min(1, w)) : 0);
    for (const [name, weight] of Object.entries(faces)) {
      if (!MOODS.includes(name)) continue; // "neutral" and unknown names: nothing to show
      if (this.vrm && !this.vrm.expressionManager?.getExpression(name)) {
        // e.g. VRM 0.x models have no "surprised"; map that mood to another
        // preset in the persona file's expressions: section.
        if (!this._warned.has(name)) console.warn(`This avatar has no "${name}" expression.`);
        this._warned.add(name);
        continue;
      }
      this._exprTarget[name] = clamp(weight);
      this._exprTalking[name] = clamp(talkFaces[name] ?? 0);
    }
  }

  // One preset at `weight` (and `talkWeight` while speaking). "neutral" relaxes.
  setExpression(name, weight = 0.6, talkWeight = weight / 2) {
    this.setFaces({ [name]: weight }, { [name]: talkWeight });
  }

  // Which expressions this model has, for picking presets in the persona file.
  expressionNames() {
    return Object.keys(this.vrm?.expressionManager?.expressionMap ?? {});
  }

  // Lower the arms out of the T-pose. Normalized bones share one convention
  // across VRM 0.x and 1.0 models, so these angles work for any model.
  _restPose() {
    const bone = (n) => this.vrm.humanoid.getNormalizedBoneNode(n);
    bone("leftUpperArm")?.rotation.set(0, 0, -1.25);
    bone("rightUpperArm")?.rotation.set(0, 0, 1.25);
    bone("leftLowerArm")?.rotation.set(0, 0, -0.15);
    bone("rightLowerArm")?.rotation.set(0, 0, 0.15);
  }

  // Aim the camera at the head so any model height frames the same way.
  _frame() {
    this.vrm.update(0);
    const head = this.vrm.humanoid.getNormalizedBoneNode("head");
    const p = new THREE.Vector3();
    head.getWorldPosition(p);
    // Head and shoulders, with the eyes about a third of the way down the frame.
    this.camera.position.set(0, p.y - 0.05, p.z + 1.7);
    this.camera.lookAt(0, p.y - 0.12, p.z);
  }

  _resize() {
    const c = this.renderer.domElement;
    const w = c.clientWidth || 1, h = c.clientHeight || 1;
    this.renderer.setSize(w, h, false);
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
  }

  _tick() {
    // Idle cap: skip this display frame if the last one was drawn too recently.
    // The timer isn't updated on skipped frames, so motion speed is unchanged.
    if (this.idleFps > 0 && !this.talking && this.vrm) {
      const now = performance.now();
      // A little slack, so 30 fps on a 60 Hz screen keeps every other frame.
      if (now - this._lastDraw < 1000 / this.idleFps - 2) return;
      this._lastDraw = now;
    }
    this.timer.update();
    const dt = Math.min(this.timer.getDelta(), 0.1);
    const t = this.timer.getElapsed();
    if (this.vrm) {
      const em = this.vrm.expressionManager;
      this._setMouth(em);
      em?.setValue("blink", this._blink(dt));
      this._easeExpressions(em, dt);
      this._closeLips(em, dt);

      // Idle motion: slow breathing and a little head drift.
      const h = this.vrm.humanoid;
      h.getNormalizedBoneNode("chest")?.rotation.set(Math.sin(t * 1.6) * 0.015, 0, 0);
      h.getNormalizedBoneNode("neck")?.rotation.set(
        Math.sin(t * 0.7) * 0.03, Math.sin(t * 0.43) * 0.06, Math.sin(t * 0.31) * 0.02);
      this.vrm.update(dt);
    }
    this.renderer.render(this.scene, this.camera);
  }

  _setMouth(em) {
    if (!em) return;
    const { strength = 1, shapes = 1 } = this.lipSync;
    const open = Math.min(1, this.mouth * strength);
    for (const v of VOWELS) {
      const w = (this.mouthShape[v] ?? 0) * shapes + (v === "aa" ? 1 - shapes : 0);
      em.setValue(v, open * w);
    }
  }

  _easeExpressions(em, dt) {
    if (!em) return;
    for (const preset of MOODS) {
      const now = this._exprNow[preset] ?? 0;
      const target = (this.talking ? this._exprTalking : this._exprTarget)[preset] ?? 0;
      if (now === target) continue;
      // Ease in over about 0.3 s and out over about 0.6 s: faces light up
      // faster than they settle.
      const rate = target > now ? 10 : 5;
      let next = now + (target - now) * Math.min(1, rate * dt);
      if (Math.abs(target - next) < 0.005) next = target;
      this._exprNow[preset] = next;
      em.setValue(preset, next);
    }
  }

  // Many models rest with their lips parted, so teeth show while she's quiet
  // and between words. Their "neutral" expression usually closes them (VRoid's
  // does), so hold it underneath: lip_sync.closed while quiet, closed_talking
  // while speaking (letting go as the mouth opens, so words aren't muffled),
  // and only closed_moods of that while a mood is showing.
  _closeLips(em, dt) {
    if (!em?.getExpression("neutral")) return;
    const { closed = 0, closed_talking = 0, closed_moods = 0.5 } = this.lipSync;
    let mood = 0;
    for (const preset of MOODS) mood += this._exprNow[preset] ?? 0;
    const under = 1 - Math.min(1, mood) * (1 - closed_moods);
    const target = (this.talking ? closed_talking : closed) * under;
    this._closedNow += (target - this._closedNow) * Math.min(1, 8 * dt);
    const open = Math.min(1, this.mouth * (this.lipSync.strength ?? 1));
    em.setValue("neutral", this._closedNow * (1 - open));
  }

  _blink(dt) {
    this._nextBlink -= dt;
    if (this._blinkT < 0 && this._nextBlink <= 0) {
      this._blinkT = 0;
      this._nextBlink = 2 + Math.random() * 4;
    }
    if (this._blinkT < 0) return 0;
    this._blinkT += dt;
    const d = 0.15; // seconds for a full blink
    if (this._blinkT > d) { this._blinkT = -1; return 0; }
    return Math.sin((this._blinkT / d) * Math.PI);
  }
}
