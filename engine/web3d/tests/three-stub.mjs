export const MeshoptDecoder = {};
export class GLTFLoader {
  setMeshoptDecoder() {}
}
export class Vector3 {
  set(x, y, z) { Object.assign(this, { x, y, z }); return this; }
  fromBufferAttribute(attr, i) { return this.set(...attr.array.slice(i * 3, i * 3 + 3)); }
  applyMatrix4() { return this; }
  setScalar(value) { this.set(value, value, value); }
}
export class Group {
  children = [];
  position = new Vector3();
  scale = new Vector3();
  rotation = {};
  add(...nodes) { this.children.push(...nodes); }
  updateMatrixWorld() {}
  traverse(fn) { fn(this); for (const child of this.children) child.traverse(fn); }
}
export class Bone extends Group { isBone = true; }
export class SkinnedMesh extends Group {
  constructor(geometry, material) { super(); Object.assign(this, { geometry, material }); }
  bind(skeleton) { this.skeleton = skeleton; }
}
export class Box3 {
  min = new Vector3().set(-0.5, 0, -0.5);
  setFromObject(model) { this.height = model.height; return this; }
  getSize(v) { return v.set(1, this.height, 1); }
  getCenter(v) { return v.set(0, this.height / 2, 0); }
}
export class Matrix4 {
  compose() { return this; }
  multiplyMatrices() { return this; }
}
export class Matrix3 { getNormalMatrix() {} }
export class Quaternion {}
export class Skeleton {}
export class BufferGeometry {
  attributes = {};
  setAttribute(key, attr) { this.attributes[key] = attr; }
  computeVertexNormals() {}
  computeBoundingSphere() {}
}
export class BufferAttribute {
  clone() { return new BufferAttribute(this.array.slice(), this.itemSize); }
  constructor(array, itemSize) { Object.assign(this, { array, itemSize, count: array.length / itemSize }); }
}
export { BufferAttribute as Uint16BufferAttribute, BufferAttribute as Float32BufferAttribute };
export class CanvasTexture {
  disposals = 0;
  dispose() { this.disposals++; }
}
export class MeshBasicMaterial extends EventTarget {
  constructor(options) { super(); Object.assign(this, options); }
  dispose() { this.dispatchEvent(new Event('dispose')); }
}
