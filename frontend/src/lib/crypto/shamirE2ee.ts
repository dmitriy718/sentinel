/**
 * Browser GF(256) Shamir secret recovery + WebCrypto AES-256-GCM decrypt (F4.16).
 * Matches sentinel/security/e2ee_relay.py bit-for-bit over polynomial 0x11b.
 */

const GF_EXP = new Uint8Array(512);
const GF_LOG = new Uint8Array(256);

(() => {
  let x = 1;
  for (let i = 0; i < 255; i++) {
    GF_EXP[i] = x;
    GF_EXP[i + 255] = x;
    GF_LOG[x] = i;
    x = (x << 1) ^ x;
    if (x & 0x100) x ^= 0x11b;
  }
})();

function gfMul(a: number, b: number): number {
  if (a === 0 || b === 0) return 0;
  return GF_EXP[(GF_LOG[a] + GF_LOG[b]) % 255];
}

function gfDiv(a: number, b: number): number {
  if (b === 0) throw new Error('GF(256) division by zero');
  if (a === 0) return 0;
  return GF_EXP[(GF_LOG[a] - GF_LOG[b] + 255) % 255];
}

export interface BrowserShamirShare {
  x: number;
  threshold: number;
  y: Uint8Array;
}

export function recoverShamirSecret(shares: readonly BrowserShamirShare[]): Uint8Array {
  if (shares.length === 0) throw new Error('No Shamir shares provided');
  const threshold = shares[0].threshold;
  if (shares.length < threshold) {
    throw new Error(`Need at least ${threshold} shares`);
  }
  const used = shares.slice(0, threshold);
  const xs = used.map((s) => s.x);
  if (new Set(xs).size !== xs.length) throw new Error('Duplicate share index');

  const nBytes = used[0].y.length;
  const out = new Uint8Array(nBytes);
  for (let b = 0; b < nBytes; b++) {
    let acc = 0;
    for (let i = 0; i < threshold; i++) {
      const xi = xs[i];
      const yi = used[i].y[b];
      let num = 1;
      let den = 1;
      for (let j = 0; j < threshold; j++) {
        if (i === j) continue;
        const xj = xs[j];
        num = gfMul(num, xj);
        den = gfMul(den, xi ^ xj);
      }
      acc ^= gfMul(yi, gfDiv(num, den));
    }
    out[b] = acc;
  }
  return out;
}

export async function decryptE2eeFrame(
  ciphertext: Uint8Array,
  nonce: Uint8Array,
  dekBytes: Uint8Array,
  cameraId: number,
  seq: number,
): Promise<Uint8Array> {
  const key = await crypto.subtle.importKey('raw', Uint8Array.from(dekBytes), 'AES-GCM', false, ['decrypt']);
  const aad = new TextEncoder().encode(`sentinel-e2ee:v4|${cameraId}|${seq}`);
  const plain = await crypto.subtle.decrypt(
    { name: 'AES-GCM', iv: Uint8Array.from(nonce), additionalData: aad },
    key,
    Uint8Array.from(ciphertext),
  );
  return new Uint8Array(plain);
}
