/**
 * The Seed Web3D Engine — Zero-Lag World-Space Anti-Tiling Weathering & Contact AO
 *
 * Injects multi-scale world-coordinate macro weathering, vertical ground-contact Ambient Occlusion,
 * and subtle roughness wear directly into Three.js MeshStandardMaterial via onBeforeCompile.
 * Zero extra WebGL2 FBOs -> 60fps across integrated/mobile GPUs with zero white-screen lockups.
 */

import * as THREE from 'three';

export function injectWorldWeathering(mat, {
  isPlaza = false,
  groundAoH = 2.2,
  groundAoStr = 0.28,
  macroStr = 0.14
} = {}) {
  const key = JSON.stringify(['seed-weathering', !!isPlaza, groundAoH, groundAoStr, macroStr]);
  mat.customProgramCacheKey = () => key;
  mat.onBeforeCompile = (shader) => {
    shader.vertexShader = shader.vertexShader
      .replace('#include <common>', '#include <common>\nvarying vec3 vWorldP;')
      .replace(
        '#include <worldpos_vertex>',
        `#include <worldpos_vertex>
         vec4 weatherPosition = vec4(transformed, 1.0);
         #ifdef USE_INSTANCING
           weatherPosition = instanceMatrix * weatherPosition;
         #endif
         vWorldP = (modelMatrix * weatherPosition).xyz;`
      );

    const plazaExtra = isPlaza ? `
      float pr = length(vWorldP.xz);
      float pRing = smoothstep(0.92, 0.99, abs(sin(pr * 0.72))) * smoothstep(26.0, 6.2, pr);
      diffuseColor.rgb *= (1.0 - pRing * 0.10);
      float wallAo = smoothstep(14.0, 20.5, abs(vWorldP.x)) * 0.24;
      diffuseColor.rgb *= (1.0 - wallAo);
    ` : `
      float gAo = 1.0 - (1.0 - smoothstep(0.0, ${groundAoH.toFixed(2)}, vWorldP.y)) * ${groundAoStr.toFixed(2)};
      diffuseColor.rgb *= gAo;
    `;

    shader.fragmentShader = shader.fragmentShader
      .replace('#include <common>', '#include <common>\nvarying vec3 vWorldP;')
      .replace(
        '#include <map_fragment>',
        `#include <map_fragment>
         float wN1 = sin(vWorldP.x * 0.19 + sin(vWorldP.z * 0.17) * 1.4) * cos(vWorldP.z * 0.21 + vWorldP.y * 0.15);
         float wN2 = sin(vWorldP.x * 0.53 - vWorldP.z * 0.47 + vWorldP.y * 0.31);
         float macroVar = (wN1 * 0.65 + wN2 * 0.35) * ${macroStr.toFixed(3)};
         diffuseColor.rgb *= (1.0 + macroVar);
         ${plazaExtra}`
      )
      .replace(
        '#include <roughnessmap_fragment>',
        `#include <roughnessmap_fragment>
         float rWear = sin(vWorldP.x * 0.27 + vWorldP.z * 0.23) * cos(vWorldP.z * 0.39 - vWorldP.x * 0.18);
         roughnessFactor = clamp(roughnessFactor + rWear * 0.11, 0.18, 0.96);`
      );
  };
  mat.needsUpdate = true;
  return mat;
}

export function createContactShadowMaterial() {
  const c = document.createElement('canvas');
  c.width = 128;
  c.height = 128;
  const ctx = c.getContext('2d');
  const g = ctx.createRadialGradient(64, 64, 8, 64, 64, 62);
  g.addColorStop(0, 'rgba(6, 10, 18, 0.62)');
  g.addColorStop(0.55, 'rgba(6, 10, 18, 0.26)');
  g.addColorStop(1, 'rgba(6, 10, 18, 0.0)');
  ctx.fillStyle = g;
  ctx.fillRect(0, 0, 128, 128);
  const tex = new THREE.CanvasTexture(c);
  const material = new THREE.MeshBasicMaterial({
    map: tex,
    transparent: true,
    depthWrite: false,
    polygonOffset: true,
    polygonOffsetFactor: -1
  });
  function releaseTexture() {
    material.removeEventListener('dispose', releaseTexture);
    tex.dispose();
  }
  material.addEventListener('dispose', releaseTexture);
  return material;
}
