import test from 'node:test';
import assert from 'node:assert/strict';
import { BufferAttribute, BufferGeometry, Group } from './three-stub.mjs';
import { importWithThreeStub } from './import-stub.mjs';

const { getSmartGltfLoader, getEnabledModelSet, loadSmartGlb } = await importWithThreeStub('glb-rig-loader.js');
const valid = 'hero/旅人 1.glb';
const invalid = ['../a.glb', 'a/../b.glb', '/x.glb', 'a//b.glb', 'a/./b.glb', 'a\\b.glb', 'x?y.glb',
  'x#y.glb', 'C:/a.glb', 'https://example.invalid/a.glb', '%2e%2e/a.glb', 'a%2fb.glb', 'a\nb.glb', 1, null];
const oldFetch = globalThis.fetch;
globalThis.fetch = async () => ({ ok: true, json: () => ({ enabled: [...invalid, valid] }) });
const enabled = await getEnabledModelSet();
globalThis.fetch = oldFetch;

test('filter invalid manifest entries before exposing the set', () => {
  assert.deepEqual([...enabled], [valid]);
});

test('only relative model paths, even if the cached set is modified', async () => {
  const calls = [];
  getSmartGltfLoader().load = (url, done, progress, fail) => { calls.push(url); fail(); };
  for (const name of invalid) {
    enabled.add(name);
    await loadSmartGlb(name);
    enabled.delete(name);
  }
  assert.deepEqual(calls, []);
  await loadSmartGlb(valid);
  assert.match(calls[0], /^\.\/models\/hero\/旅人 1\.glb\?v=/);
});

function model() {
  const scene = new Group();
  const mesh = new Group();
  scene.height = 1;
  mesh.isMesh = true;
  mesh.geometry = new BufferGeometry();
  mesh.geometry.setAttribute('position', new BufferAttribute([0, 0, 0, 0.2, 0.62, 0, 0, 1, 0], 3));
  mesh.material = { clone() { return {}; } };
  scene.add(mesh);
  getSmartGltfLoader().load = (_, done) => done({ scene, animations: ['idle'] });
  return { mesh, scene };
}

test('unknown roles fall back to player and weights are normalized', async () => {
  model();
  const rig = await loadSmartGlb(valid, { role: 'constructor', targetHeight: 1 });
  assert.equal(rig.isProceduralRig, true);
  assert.equal(rig.material.envMapIntensity, 1.25);
  const weights = rig.group.children[1].geometry.attributes.skinWeight.array;
  for (let i = 0; i < weights.length; i += 4) {
    const sum = weights.slice(i, i + 4).reduce((a, b) => a + b);
    assert.ok(Math.abs(sum - 1) < 1e-6);
  }
});

test('refuse empty materials and invalid vertices instead of returning a broken rig', async () => {
  for (const material of [null, [], [null], {}]) {
    model().mesh.material = material;
    assert.equal(await loadSmartGlb(valid), null);
  }
  for (const value of [NaN, Infinity, 1e45]) {
    model().mesh.geometry.attributes.position.array[0] = value;
    assert.equal(await loadSmartGlb(valid), null);
  }
});

test('refuse invalid height and bounds', async () => {
  for (const targetHeight of [0, -1, NaN, Infinity]) {
    model();
    assert.equal(await loadSmartGlb(valid, { targetHeight }), null);
  }
  model().scene.height = NaN;
  assert.equal(await loadSmartGlb(valid), null);
});

test('keep native skin, hand and animations', async () => {
  const { scene, mesh } = model();
  mesh.isSkinnedMesh = true;
  const hand = new Group();
  Object.assign(hand, { isBone: true, name: 'RightHand' });
  scene.add(hand);
  const result = await loadSmartGlb(valid);
  assert.equal(result.model, scene);
  assert.equal(result.hasSkin, true);
  assert.equal(result.isProceduralRig, false);
  assert.equal(result.rightHandBone, hand);
  assert.deepEqual(result.animations, ['idle']);
});

test('auto-rig keeps separate base color and AO texture coordinates', async () => {
  const { mesh } = model();
  mesh.geometry.setAttribute('uv', new BufferAttribute([0, 0, 1, 0, 0, 1], 2));
  mesh.geometry.setAttribute('uv1', new BufferAttribute([1, 1, 0, 1, 1, 0], 2));
  mesh.material.clone = () => ({ aoMap: { channel: 1 } });
  const rig = await loadSmartGlb(valid);
  const { attributes } = rig.group.children[1].geometry;
  assert.equal(rig.material.aoMap.channel, 1);
  for (const name of ['uv', 'uv1']) {
    assert.deepEqual(attributes[name], mesh.geometry.attributes[name]);
    assert.notEqual(attributes[name].array, mesh.geometry.attributes[name].array);
  }
});

test('discarded meshes release shared resources once, including a partial rig', async () => {
  const { scene, mesh } = model();
  const disposed = [];
  const map = { isTexture: true, dispose() { disposed.push('texture'); } };
  mesh.geometry.dispose = () => disposed.push('geometry');
  mesh.material = {
    map, normalMap: map, dispose() { disposed.push('original'); },
    clone() { return { map, dispose() { disposed.push('clone'); } }; }
  };
  const invalid = Object.assign(new Group(), { isMesh: true, material: mesh.material });
  scene.add(invalid);
  assert.equal(await loadSmartGlb(valid), null);
  assert.deepEqual(disposed.sort(), ['clone', 'geometry', 'original', 'texture']);
});

test('on successful conversion the discarded material releases no live texture', async () => {
  const { mesh } = model();
  const disposed = [];
  const map = { isTexture: true, dispose() { disposed.push('texture'); } };
  mesh.geometry.dispose = () => disposed.push('geometry');
  mesh.material = { map, dispose() { disposed.push('material'); }, clone() { return { map }; } };
  const rig = await loadSmartGlb(valid);
  assert.equal(rig.material.map, map);
  assert.deepEqual(disposed.sort(), ['geometry', 'material']);
});

test('conversion only retains maps actually used in the new rig', async () => {
  const { scene, mesh } = model();
  const disposed = [];
  const keep = { isTexture: true, dispose() { disposed.push('keep'); } };
  const discard = { isTexture: true, dispose() { disposed.push('discard'); } };
  mesh.material = { map: keep, clone() { return { map: keep }; } };
  scene.add(Object.assign(new Group(), { isPoints: true, material: { map: discard, alphaMap: keep } }));
  const rig = await loadSmartGlb(valid);
  assert.equal(rig.material.map, keep);
  assert.deepEqual(disposed, ['discard']);
});

test('a throwing clone releases even the unfinished mesh and resolves null', async () => {
  const { mesh } = model();
  const disposed = [];
  mesh.geometry.dispose = () => disposed.push('geometry');
  mesh.material = [
    { clone() { return { dispose() { disposed.push('clone'); } }; } },
    { clone() { throw new Error('bad material'); }, dispose() { disposed.push('original'); } }
  ];
  assert.equal(await loadSmartGlb(valid), null);
  assert.deepEqual(disposed.sort(), ['clone', 'geometry', 'original']);
});

test('an exception before rigging discards the source and resolves null', async () => {
  const { mesh, scene } = model();
  let disposed = 0;
  mesh.geometry.dispose = () => disposed++;
  scene.updateMatrixWorld = () => { throw new Error('bad transform'); };
  assert.equal(await loadSmartGlb(valid), null);
  assert.equal(disposed, 1);
});
