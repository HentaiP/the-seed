import test from 'node:test';
import assert from 'node:assert/strict';
import { importWithThreeStub } from './import-stub.mjs';

const { injectWorldWeathering, createContactShadowMaterial } = await importWithThreeStub('pbr-weathering.js');

test('different baked weathering constants never reuse a program', () => {
  const mat = injectWorldWeathering({});
  const key = mat.customProgramCacheKey();
  for (const options of [{ isPlaza: true }, { groundAoH: 2 }, { groundAoStr: 0.5 }, { macroStr: 0.3 }]) {
    mat.needsUpdate = false;
    injectWorldWeathering(mat, options);
    assert.equal(mat.needsUpdate, true);
    assert.notEqual(mat.customProgramCacheKey(), key);
  }
  const shader = { vertexShader: '', fragmentShader: '#include <map_fragment>' };
  mat.onBeforeCompile(shader);
  assert.match(shader.fragmentShader, /0\.300/);
  assert.equal(injectWorldWeathering(mat).customProgramCacheKey(), key);
});

test('disposing a contact shadow releases only its own texture once', () => {
  globalThis.document = { createElement: () => ({ getContext: () => ({
    createRadialGradient: () => ({ addColorStop() {} }), fillRect() {}
  }) }) };
  for (let i = 0; i < 5; i++) {
    const mat = createContactShadowMaterial();
    const owned = mat.map;
    mat.map = { dispose() { assert.fail('replacement texture belongs to the caller'); } };
    mat.dispose();
    mat.dispose();
    assert.equal(owned.disposals, 1);
  }
});

test('weathering applies the instance transform before the model transform', () => {
  const shader = { vertexShader: '#include <common>\n#include <worldpos_vertex>', fragmentShader: '#include <map_fragment>' };
  injectWorldWeathering({}).onBeforeCompile(shader);
  const vertex = shader.vertexShader.replace(/\s+/g, ' ');
  assert.ok(vertex.includes(
    'vec4 weatherPosition = vec4(transformed, 1.0); ' +
    '#ifdef USE_INSTANCING weatherPosition = instanceMatrix * weatherPosition; #endif ' +
    'vWorldP = (modelMatrix * weatherPosition).xyz;'
  ));
  assert.match(shader.fragmentShader, /smoothstep\(0\.0, 2\.20, vWorldP\.y\)/);
});
