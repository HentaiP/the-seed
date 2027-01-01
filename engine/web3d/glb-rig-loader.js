/**
 * The Seed Web3D Engine — Native 360° PBR Meshopt GLB Loader + Real-Time GPU Procedural Auto-Skinning
 *
 * 1. Decodes Meshopt-compressed .glb models with embedded 360° WebP PBR maps
 *    (BaseColor + Normal + MetallicRoughness + Emissive) via Three.js MeshoptDecoder.
 * 2. If a character .glb is an unrigged A-pose mesh (`Skins: 0`), automatically converts it
 *    into a true 9-bone GPU `THREE.SkinnedMesh` (Hips, Spine, Head, Left/Right Arm & ForeArm,
 *    Left/Right Leg + RightHand socket) in canonical meter space while preserving 100% of UVs!
 *    -> Immediately relaxes stiff A-pose arms, enables natural striding walk/sprint cycles,
 *       and drives full-arm sword swings with zero floating weapons!
 * 3. If a future .glb already carries an external Tripo/Meshy/Mixamo skeleton (`hasSkin`),
 *    preserves its native skeleton & AnimationClips automatically.
 */

import * as THREE from 'three';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { MeshoptDecoder } from 'three/addons/libs/meshopt_decoder.module.js';

const ASSET_VER = '13';

let _sharedLoader = null;
let _manifestPromise = null;

export function getSmartGltfLoader() {
  if (!_sharedLoader) {
    _sharedLoader = new GLTFLoader();
    _sharedLoader.setMeshoptDecoder(MeshoptDecoder);
  }
  return _sharedLoader;
}

function isModelPath(name) {
  return typeof name === 'string' && !/[\u0000-\u001f\u007f\\:%?#]/.test(name)
    && name.split('/').every(part => part && part !== '.' && part !== '..');
}

export async function getEnabledModelSet() {
  if (!_manifestPromise) {
    _manifestPromise = fetch(`./models/manifest.json?v=${ASSET_VER}`, { cache: 'no-store' })
      .then(r => (r.ok ? r.json() : { enabled: [] }))
      .then(d => new Set(Array.isArray(d.enabled) ? d.enabled.filter(isModelPath) : []))
      .catch(() => new Set());
  }
  return _manifestPromise;
}

const ROLE_TUNE = {
  player:         { envMap: 1.25, normalScale: 1.05, isWeapon: false, autoRig: true,  armLineBase: 0.100, armSlope: 0.21, relaxZ: 0.44, shoulderY: 0.77 },
  ally:           { envMap: 1.28, normalScale: 1.05, isWeapon: false, autoRig: true,  armLineBase: 0.098, armSlope: 0.24, relaxZ: 0.48, shoulderY: 0.76 },
  boss:           { envMap: 1.18, normalScale: 1.15, isWeapon: false, autoRig: true,  armLineBase: 0.145, armSlope: 0.22, relaxZ: 0.20, shoulderY: 0.75, emissiveTint: 0xffcc55, emissiveIntensity: 4.6 },
  minion:         { envMap: 1.12, normalScale: 1.12, isWeapon: false, autoRig: true,  armLineBase: 0.140, armSlope: 0.22, relaxZ: 0.22, shoulderY: 0.75 },
  weapon_sword:   { envMap: 1.65, normalScale: 1.05, isWeapon: true,  autoRig: false },
  weapon_rapier:  { envMap: 1.70, normalScale: 1.05, isWeapon: true,  autoRig: false },
  weapon_axe:     { envMap: 1.38, normalScale: 1.15, isWeapon: true,  autoRig: false },
  weapon_nodachi: { envMap: 1.72, normalScale: 1.08, isWeapon: true,  autoRig: false, subtleEmissive: 0x6b1020, subtleEmissiveIntensity: 0.22 }
};

function smoothstep(edge0, edge1, x) {
  const t = Math.max(0, Math.min(1, (x - edge0) / (edge1 - edge0 || 1e-6)));
  return t * t * (3 - 2 * t);
}

function finiteFloat(value) {
  return Number.isFinite(value) && Number.isFinite(Math.fround(value));
}

function enhanceNativePbrMaterial(mat, cfg) {
  const maps = [mat.map, mat.normalMap, mat.roughnessMap, mat.metalnessMap, mat.emissiveMap, mat.aoMap];
  for (const tex of maps) {
    if (tex) {
      tex.anisotropy = 8;
      tex.needsUpdate = true;
    }
  }
  if (mat.map) mat.map.colorSpace = THREE.SRGBColorSpace;
  if (mat.normalMap && mat.normalScale) {
    mat.normalScale.set(cfg.normalScale, cfg.normalScale);
  }
  mat.envMapIntensity = cfg.envMap;

  if (mat.emissiveMap) {
    mat.emissiveMap.colorSpace = THREE.SRGBColorSpace;
    mat.emissive = new THREE.Color(cfg.emissiveTint || 0xffffff);
    mat.emissiveIntensity = cfg.emissiveIntensity || 3.2;
  } else if (cfg.subtleEmissive) {
    mat.emissive = new THREE.Color(cfg.subtleEmissive);
    mat.emissiveIntensity = cfg.subtleEmissiveIntensity || 0.2;
  }

  if (typeof mat.roughness === 'number' && !mat.roughnessMap) {
    mat.roughness = cfg.isWeapon ? 0.24 : 0.52;
  }
  mat.needsUpdate = true;
  return mat;
}

// Clones share their texture maps. Dispose each discarded resource only once,
// including a partly assembled rig when a later mesh cannot be converted.
function mapsOf(material) {
  return Object.values(material).filter(value => value?.isTexture);
}

function disposeObject(root, { resources = new Set(), keep } = {}) {
  const shared = new Set();
  keep?.traverse(node => {
    for (const material of [node.material].flat()) {
      if (material) for (const map of mapsOf(material)) shared.add(map);
    }
  });
  root.traverse(node => {
    if (node.geometry) resources.add(node.geometry);
    if (node.skeleton) resources.add(node.skeleton);
    for (const material of [node.material].flat()) {
      if (!material) continue;
      resources.add(material);
      for (const map of mapsOf(material)) {
        if (!shared.has(map)) resources.add(map);
      }
    }
  });
  for (const resource of resources) resource.dispose?.();
}

/**
 * Converts an unrigged A-pose humanoid model into a clean 9-bone GPU SkinnedMesh
 * in canonical meter coordinates (feet at y = 0, centered x/z = 0, height = H).
 *
 * Bone indices:
 *   0: hips          (0, 0.50*H, 0)
 *   1: spine         (0, 0.64*H, 0)
 *   2: head          (0, 0.83*H, 0)
 *   3: leftArm       (+sx, sy, 0)
 *   4: leftForeArm   (+ex, ey, 0)
 *   5: rightArm      (-sx, sy, 0)
 *   6: rightForeArm  (-ex, ey, 0)
 *   7: leftLeg       (+lx, 0.48*H, 0)
 *   8: rightLeg      (-lx, 0.48*H, 0)
 *   + rightHand (non-weighted socket child of rightForeArm)
 *   + backSocket (child of spine for snug back-slung scabbard!)
 */
function buildAutoSkinnedHumanoid(model, box, size, center, H, cfg, allocated) {
  const s = size.y > 0.001 ? H / size.y : 1.0;

  // Canonical transform matrix mapping raw mesh vertices into exact meters (min.y = 0, center x/z = 0)
  const normMat = new THREE.Matrix4().compose(
    new THREE.Vector3(-center.x * s, -box.min.y * s, -center.z * s),
    new THREE.Quaternion(),
    new THREE.Vector3(s, s, s)
  );

  // Build 9-bone anatomical skeleton in canonical meters
  const sx = cfg.armLineBase * H;
  const sy = cfg.shoulderY * H;
  const ex = (cfg.armLineBase + 0.068) * H;
  const ey = (cfg.shoulderY - 0.145) * H;
  const lx = 0.068 * H;

  const hips = new THREE.Bone();         hips.name = 'Hips';         hips.position.set(0, 0.50 * H, 0);
  const spine = new THREE.Bone();        spine.name = 'Spine';       spine.position.set(0, 0.14 * H, 0);
  const head = new THREE.Bone();         head.name = 'Head';         head.position.set(0, 0.19 * H, 0);
  const leftArm = new THREE.Bone();      leftArm.name = 'LeftArm';   leftArm.position.set(sx, sy - 0.64 * H, 0);
  const leftForeArm = new THREE.Bone();  leftForeArm.name = 'LeftForeArm'; leftForeArm.position.set(ex - sx, ey - sy, 0);
  const rightArm = new THREE.Bone();     rightArm.name = 'RightArm'; rightArm.position.set(-sx, sy - 0.64 * H, 0);
  const rightForeArm = new THREE.Bone(); rightForeArm.name = 'RightForeArm'; rightForeArm.position.set(-(ex - sx), ey - sy, 0);
  const leftLeg = new THREE.Bone();      leftLeg.name = 'LeftLeg';   leftLeg.position.set(lx, -0.02 * H, 0);
  const rightLeg = new THREE.Bone();     rightLeg.name = 'RightLeg'; rightLeg.position.set(-lx, -0.02 * H, 0);

  // Non-weighted attachment sockets that move 100% natively with Spine / RightHand!
  const rightHandSocket = new THREE.Group();
  rightHandSocket.name = 'RightHandSocket';
  rightHandSocket.position.set(-0.045 * H, -0.135 * H, 0.025 * H);
  rightForeArm.add(rightHandSocket);

  const backSocket = new THREE.Group();
  backSocket.name = 'BackSocket';
  backSocket.position.set(0, 0.04 * H, -0.075 * H);
  spine.add(backSocket);

  hips.add(spine, leftLeg, rightLeg);
  spine.add(head, leftArm, rightArm);
  leftArm.add(leftForeArm);
  rightArm.add(rightForeArm);

  const bones = [hips, spine, head, leftArm, leftForeArm, rightArm, rightForeArm, leftLeg, rightLeg];
  const rootGroup = new THREE.Group();
  rootGroup.add(hips);
  rootGroup.updateMatrixWorld(true);

  const skeleton = new THREE.Skeleton(bones);
  allocated.add(skeleton);
  const tmpPos = new THREE.Vector3();
  const tmpNorm = new THREE.Vector3();
  const normalMat = new THREE.Matrix3();
  let primaryMaterial = null;

  model.updateMatrixWorld(true);
  const sourceMeshes = [];
  model.traverse((n) => { if (n.isMesh) sourceMeshes.push(n); });

  for (const srcMesh of sourceMeshes) {
    const srcGeo = srcMesh.geometry;
    const posAttr = srcGeo?.attributes?.position;
    if (!posAttr || posAttr.itemSize !== 3 || !Number.isInteger(posAttr.count) || posAttr.count <= 0) return null;
    const mats = Array.isArray(srcMesh.material) ? srcMesh.material : [srcMesh.material];
    if (!mats.length || !mats.every(m => typeof m?.clone === 'function')) return null;

    // Bake mesh world matrix + canonical height scaling into crisp Float32 buffers
    // (Eliminates KHR_mesh_quantization skinning issues while keeping 100% of UVs & indices intact!)
    const bakeMat = new THREE.Matrix4().multiplyMatrices(normMat, srcMesh.matrixWorld);
    normalMat.getNormalMatrix(bakeMat);

    const vCount = posAttr.count;
    const newPos = new Float32Array(vCount * 3);
    const skinIndices = new Uint16Array(vCount * 4);
    const skinWeights = new Float32Array(vCount * 4);

    const srcNorm = srcGeo.attributes.normal;
    const newNorm = srcNorm ? new Float32Array(vCount * 3) : null;

    for (let i = 0; i < vCount; i++) {
      tmpPos.fromBufferAttribute(posAttr, i).applyMatrix4(bakeMat);
      const x = tmpPos.x;
      const y = tmpPos.y;
      const z = tmpPos.z;
      if (!finiteFloat(x) || !finiteFloat(y) || !finiteFloat(z)) return null;
      newPos[i * 3] = x;
      newPos[i * 3 + 1] = y;
      newPos[i * 3 + 2] = z;

      if (srcNorm && newNorm) {
        tmpNorm.fromBufferAttribute(srcNorm, i).applyMatrix3(normalMat).normalize();
        if (!finiteFloat(tmpNorm.x) || !finiteFloat(tmpNorm.y) || !finiteFloat(tmpNorm.z)) return null;
        newNorm[i * 3] = tmpNorm.x;
        newNorm[i * 3 + 1] = tmpNorm.y;
        newNorm[i * 3 + 2] = tmpNorm.z;
      }

      // Compute clean, smooth 4-bone anatomical skin weights
      const yn = y / H;
      const absX = Math.abs(x);

      // Arm boundary slopes outward below the shoulder (matches A-pose cleanly, never pinches coat waist!)
      // Lower cutoff 0.35 ensures fingertips (down to yn ~0.41) stay 100% bound to ForeArm with zero spikes!
      const armEdge = (cfg.armLineBase + Math.max(0, (cfg.shoulderY - 0.01) - yn) * cfg.armSlope) * H;
      const armMask = smoothstep(armEdge - 0.015 * H, armEdge + 0.030 * H, absX)
                    * smoothstep(0.35, 0.40, yn)
                    * (1.0 - smoothstep(0.81, 0.86, yn));

      let b0 = 0, b1 = 1, b2 = 0, b3 = 0;
      let w0 = 0, w1 = 0, w2 = 0, w3 = 0;

      if (armMask > 0.01) {
        const isLeft = x >= 0;
        const armBone = isLeft ? 3 : 5;
        const foreBone = isLeft ? 4 : 6;
        // Blend smoothly from upper arm to forearm below elbow height
        const foreBlend = smoothstep(cfg.shoulderY - 0.11, cfg.shoulderY - 0.21, yn);
        const wArm = armMask * (1.0 - foreBlend);
        const wFore = armMask * foreBlend;
        const wTorso = 1.0 - armMask;
        b0 = armBone;  w0 = wArm;
        b1 = foreBone; w1 = wFore;
        b2 = 1;        w2 = wTorso; // Spine
      } else if (yn >= 0.48) {
        // Upper body: Hips -> Spine -> Head
        const headW = smoothstep(0.80, 0.86, yn);
        const spineW = smoothstep(0.49, 0.59, yn) * (1.0 - headW);
        const hipsW = Math.max(0, 1.0 - spineW - headW);
        b0 = 0; w0 = hipsW;
        b1 = 1; w1 = spineW;
        b2 = 2; w2 = headW;
      } else {
        // Lower body: smooth Hips -> LeftLeg / RightLeg split (clean even on long split coats!)
        const legDepth = smoothstep(0.49, 0.37, yn);
        const leftRatio = smoothstep(-0.025 * H, 0.025 * H, x);
        const wL = legDepth * leftRatio;
        const wR = legDepth * (1.0 - leftRatio);
        const wH = 1.0 - legDepth;
        b0 = 0; w0 = wH;
        b1 = 7; w1 = wL;
        b2 = 8; w2 = wR;
      }

      const sum = w0 + w1 + w2 + w3;
      if (!Number.isFinite(sum) || sum <= 0) return null;
      skinIndices[i * 4]     = b0;
      skinIndices[i * 4 + 1] = b1;
      skinIndices[i * 4 + 2] = b2;
      skinIndices[i * 4 + 3] = b3;
      skinWeights[i * 4]     = w0 / sum;
      skinWeights[i * 4 + 1] = w1 / sum;
      skinWeights[i * 4 + 2] = w2 / sum;
      skinWeights[i * 4 + 3] = w3 / sum;
    }

    const skinnedGeo = new THREE.BufferGeometry();
    allocated.add(skinnedGeo);
    skinnedGeo.setAttribute('position', new THREE.BufferAttribute(newPos, 3));
    if (newNorm) skinnedGeo.setAttribute('normal', new THREE.BufferAttribute(newNorm, 3));
    for (const name of ['uv', 'uv1', 'uv2', 'uv3']) {
      const attr = srcGeo.attributes[name];
      if (attr) skinnedGeo.setAttribute(name, attr.clone());
    }
    if (srcGeo.attributes.tangent) skinnedGeo.setAttribute('tangent', srcGeo.attributes.tangent.clone());
    if (srcGeo.index) skinnedGeo.setIndex(srcGeo.index.clone());
    skinnedGeo.setAttribute('skinIndex', new THREE.Uint16BufferAttribute(skinIndices, 4));
    skinnedGeo.setAttribute('skinWeight', new THREE.Float32BufferAttribute(skinWeights, 4));
    if (!newNorm) skinnedGeo.computeVertexNormals();
    skinnedGeo.computeBoundingSphere();

    const clones = mats.map(m => {
      const clone = m.clone();
      allocated.add(clone);
      return enhanceNativePbrMaterial(clone, cfg);
    });
    const mat = Array.isArray(srcMesh.material) ? clones : clones[0];
    if (!primaryMaterial) primaryMaterial = clones[0];

    const skMesh = new THREE.SkinnedMesh(skinnedGeo, mat);
    skMesh.castShadow = true;
    skMesh.receiveShadow = true;
    skMesh.frustumCulled = false;
    skMesh.bind(skeleton);
    rootGroup.add(skMesh);
  }

  if (!primaryMaterial) return null;

  // Natural rest-pose & animation controller usable by BOTH Town World and Boss Arena!
  const baseHipsY = 0.50 * H;
  const relaxZ = cfg.relaxZ;

  function updatePose({
    speed = 0,        // 0 = idle, ~0.55 = walk, 1.0 = sprint
    walkPhase = 0,    // advancing gait phase in radians
    time = 0,         // elapsed seconds for breathing / idle micro-motion
    combatReady = false, // true in Boss Arena (raises right arm slightly to hold sword forward!)
    attackType = 'none', // 'none' | 'attack' | 'skill' | 'parry' | 'dodge'
    attackProg = 0    // 0..1 progress of current combat swing
  } = {}) {
    const moveBlend = Math.max(0, Math.min(1, speed));
    const stride = Math.sin(walkPhase) * moveBlend;
    const strideCos = Math.cos(walkPhase) * moveBlend;
    const bounce = Math.abs(Math.sin(walkPhase)) * 0.032 * H * moveBlend;
    const breath = Math.sin(time * 2.3) * 0.008;

    // 1. Hips vertical bounce & subtle sway
    hips.position.y = baseHipsY + bounce;
    hips.rotation.y = stride * 0.075;
    hips.rotation.z = -stride * 0.028;

    // 2. Spine forward sprint lean, breathing & counter-twist
    spine.rotation.x = 0.03 + moveBlend * 0.13 + breath;
    spine.rotation.y = -stride * 0.10;
    spine.rotation.z = 0;

    // 3. Head stays level & looks naturally alive
    head.rotation.x = -spine.rotation.x * 0.65 + Math.sin(time * 1.4) * 0.025;
    head.rotation.y = Math.sin(time * 0.75) * 0.06 * (1.0 - moveBlend);

    // 4. Legs stride smoothly forward & backward!
    leftLeg.rotation.x = stride * 0.44;
    rightLeg.rotation.x = -stride * 0.44;

    // 5. Arms relax down from stiff A-pose (goodbye zombie arms!) & swing naturally opposite the legs!
    leftArm.rotation.z = -relaxZ - Math.abs(stride) * 0.04;
    leftArm.rotation.x = -stride * 0.42 + (combatReady ? -0.18 : 0.04);
    leftArm.rotation.y = 0;
    leftForeArm.rotation.x = -(0.14 + moveBlend * 0.28 + Math.max(0, -strideCos) * 0.18);
    leftForeArm.rotation.z = 0.06;

    // Right arm: natural swing in Town, or combat-ready / full-arm sword slash in Boss Arena!
    if (attackType === 'attack' || attackType === 'skill') {
      const p = Math.max(0, Math.min(1, attackProg));
      const swing = Math.sin(p * Math.PI);
      const slashArc = -1.95 + p * 2.15;
      spine.rotation.y += (0.32 - p * 0.72) * (attackType === 'skill' ? 1.25 : 0.85);
      spine.rotation.x += 0.14 * swing;
      rightArm.rotation.z = relaxZ * 0.25 + swing * 0.22;
      rightArm.rotation.x = slashArc;
      rightArm.rotation.y = -0.35 + p * 0.78;
      rightForeArm.rotation.x = -0.34;
      rightForeArm.rotation.z = -0.10;
    } else if (attackType === 'parry') {
      spine.rotation.y -= 0.22;
      rightArm.rotation.z = relaxZ * 0.22;
      rightArm.rotation.x = -0.78;
      rightArm.rotation.y = 0.58;
      rightForeArm.rotation.x = -0.65;
      rightForeArm.rotation.z = -0.22;
    } else if (combatReady) {
      rightArm.rotation.z = relaxZ * 0.72;
      rightArm.rotation.x = -0.26 + stride * 0.24;
      rightArm.rotation.y = 0.10;
      rightForeArm.rotation.x = -0.32;
      rightForeArm.rotation.z = -0.06;
    } else {
      rightArm.rotation.z = relaxZ + Math.abs(stride) * 0.04;
      rightArm.rotation.x = stride * 0.42 + 0.04;
      rightArm.rotation.y = 0;
      rightForeArm.rotation.x = -(0.14 + moveBlend * 0.28 + Math.max(0, strideCos) * 0.18);
      rightForeArm.rotation.z = -0.06;
    }
  }

  // Apply relaxed natural idle pose immediately on frame 0!
  updatePose({ speed: 0, walkPhase: 0, time: 0, combatReady: false });

  return {
    group: rootGroup,
    material: primaryMaterial,
    skeleton,
    bones: { hips, spine, head, leftArm, leftForeArm, rightArm, rightForeArm, leftLeg, rightLeg },
    rightHandSocket,
    backSocket,
    updatePose
  };
}

/**
 * Loads a Meshopt 360° PBR .glb model, enhances its native PBR textures,
 * automatically upgrades unrigged A-pose humanoid characters into real GPU 9-bone
 * SkinnedMeshes (so they relax arms, walk/run naturally, and swing swords cleanly),
 * scales precisely to targetHeight, and grounds min.y = 0.
 */
export async function loadSmartGlb(filename, { targetHeight = 1.72, role = 'player', centerOrigin = false, enableAutoRig = true } = {}) {
  if (!isModelPath(filename) || !finiteFloat(targetHeight) || Math.fround(targetHeight) <= 0) return null;
  const enabled = await getEnabledModelSet();
  if (!enabled.has(filename)) return null;

  const loader = getSmartGltfLoader();
  const cfg = typeof role === 'string' && Object.hasOwn(ROLE_TUNE, role) ? ROLE_TUNE[role] : ROLE_TUNE.player;

  return new Promise((resolve) => {
    function onLoad(gltf) {
      const model = gltf.scene;
      // A clone or bind can throw before the mesh belongs to the rig.
      const allocated = new Set();
      try {
        const result = prepare();
        if (result) return resolve(result);
      } catch {
        // Treat malformed model data like any other failed conversion.
      }
      resolve(null);
      disposeObject(model, { resources: allocated });

      function prepare() {
        model.updateMatrixWorld(true);

        const box = new THREE.Box3().setFromObject(model);
        const size = new THREE.Vector3();
        const center = new THREE.Vector3();
        box.getSize(size);
        box.getCenter(center);
        if (![size.x, size.y, size.z, center.x, center.y, center.z, box.min.y].every(finiteFloat)) return null;

        let hasNativeSkin = false;
        let nativeRightHandBone = null;
        model.traverse((n) => {
          if (n.isSkinnedMesh) hasNativeSkin = true;
          if (n.isBone && !nativeRightHandBone && /righthand|hand_r|r_hand|mixamorigrighthand/i.test(n.name)) {
            nativeRightHandBone = n;
          }
        });

        // If this is an unrigged A-pose humanoid character, convert into a real 9-bone GPU SkinnedMesh!
        if (!hasNativeSkin && cfg.autoRig && enableAutoRig) {
          if (size.y <= 0.001) return null;
          const rigged = buildAutoSkinnedHumanoid(model, box, size, center, targetHeight, cfg, allocated);
          if (!rigged) return null;
          disposeObject(model, { keep: rigged.group });
          return {
            group: rigged.group,
            model: rigged.group,
            material: rigged.material,
            animations: gltf.animations || [],
            hasSkin: true,
            isProceduralRig: true,
            bones: rigged.bones,
            rightHandBone: rigged.rightHandSocket,
            backSocket: rigged.backSocket,
            updatePose: rigged.updatePose,
            aspect: size.x / Math.max(0.001, size.y)
          };
        }

        // Otherwise (weapons or already externally rigged .glb): preserve native hierarchy & enhance PBR
        let primaryMaterial = null;
        model.traverse((n) => {
          if (n.isMesh) {
            n.castShadow = true;
            n.receiveShadow = true;
            const mats = Array.isArray(n.material) ? n.material : [n.material];
            for (const m of mats) {
              if (!m) continue;
              enhanceNativePbrMaterial(m, cfg);
              if (!primaryMaterial) primaryMaterial = m;
            }
          }
        });

        const wrapper = new THREE.Group();
        if (size.y > 0.001) {
          const s = targetHeight / size.y;
          model.scale.setScalar(s);
          model.position.x = -center.x * s;
          model.position.z = -center.z * s;
          model.position.y = centerOrigin ? -center.y * s : -box.min.y * s;
        }
        wrapper.add(model);

        return {
          group: wrapper,
          model,
          material: primaryMaterial,
          animations: gltf.animations || [],
          hasSkin: hasNativeSkin,
          isProceduralRig: false,
          rightHandBone: nativeRightHandBone,
          backSocket: null,
          updatePose: null,
          aspect: size.x / Math.max(0.001, size.y)
        };
      }
    }
    loader.load(`./models/${filename}?v=${ASSET_VER}`, onLoad, undefined, () => resolve(null));
  });
}
