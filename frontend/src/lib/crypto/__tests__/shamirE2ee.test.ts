import { describe, expect, it } from 'vitest'
import { decryptE2eeFrame, recoverShamirSecret } from '../shamirE2ee'

describe('F4.16 Browser Shamir GF(256) and WebCrypto AES-GCM E2EE', () => {
  it('recovers deterministic 2-of-3 secret shares and rejects insufficient quorum', () => {
    // Secret [0x42, 0x99] with f(x) = s + 0x07 * x over GF(256) (poly 0x11b)
    // For byte 0x42: f(1)=0x45, f(2)=0x4c, f(3)=0x4b
    // For byte 0x99: f(1)=0x9e, f(2)=0x97, f(3)=0x90
    const s1 = { x: 1, threshold: 2, y: new Uint8Array([0x42 ^ 0x07, 0x99 ^ 0x07]) }
    const s2 = { x: 2, threshold: 2, y: new Uint8Array([0x42 ^ 0x0e, 0x99 ^ 0x0e]) }
    const s3 = { x: 3, threshold: 2, y: new Uint8Array([0x42 ^ 0x09, 0x99 ^ 0x09]) }

    expect(Array.from(recoverShamirSecret([s1, s2]))).toEqual([0x42, 0x99])
    expect(Array.from(recoverShamirSecret([s1, s3]))).toEqual([0x42, 0x99])
    expect(Array.from(recoverShamirSecret([s2, s3]))).toEqual([0x42, 0x99])
    expect(() => recoverShamirSecret([s1])).toThrow()
  })

  it('decrypts WebCrypto AES-GCM payload bound to cameraId|seq AAD', async () => {
    const dek = new Uint8Array(32).fill(0x2a)
    const nonce = new Uint8Array(12).fill(0x11)
    const aad = new TextEncoder().encode('sentinel-e2ee:v4|7|12')
    const key = await crypto.subtle.importKey('raw', dek, 'AES-GCM', false, ['encrypt'])
    const msg = new TextEncoder().encode('zero-knowledge-ok')
    const ct = new Uint8Array(await crypto.subtle.encrypt({ name: 'AES-GCM', iv: nonce, additionalData: aad }, key, msg))

    const plain = await decryptE2eeFrame(ct, nonce, dek, 7, 12)
    expect(new TextDecoder().decode(plain)).toBe('zero-knowledge-ok')
    await expect(decryptE2eeFrame(ct, nonce, dek, 8, 12)).rejects.toThrow()
  })
})
