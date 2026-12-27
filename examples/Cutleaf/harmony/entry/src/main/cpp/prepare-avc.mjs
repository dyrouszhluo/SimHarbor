// Build-only adjustments to the pinned CC0 encoder. No writes to the vendor tree.
import { createHash } from 'node:crypto';
import { readFileSync, writeFileSync } from 'node:fs';

const upstream = readFileSync(new URL('./vendor/minih264/minih264e.h', import.meta.url), 'utf8');
const sha256 = text => createHash('sha256').update(text).digest('hex');
if (sha256(upstream) !== '2e1741fd7eebd067d44410d089f7616f7283766fe79304d202a6ee94a4f7d365') {
  throw new Error('Unexpected minih264e.h. See vendor/minih264/README.md');
}

const header = upstream
  // Preserve absent chroma neighbours through all offsets (NEON, SSE2 and scalar).
  .replaceAll('((p) < (pix_t *)(uintptr_t)32)', '((p) == NULL)')
  .replaceAll('((p) < (pix_t *)32)', '((p) == NULL)')
  .replaceAll('left + 16, top + 16', 'left ? left + 16 : NULL, top ? top + 16 : NULL')
  .replaceAll('left + 4, top + 4', 'left ? left + 4 : NULL, top ? top + 4 : NULL')
  .replaceAll('left += 8;', 'if (left) left += 8;')
  .replaceAll('top += 8;', 'if (top) top += 8;')
  // NEON threshold tables have scalar alignment. Load without a 16-byte cast.
  .replace('*(int16x8_t *)thr', 'vreinterpretq_s16_u16(vld1q_u16(thr))')
  // Pixel replication and mask shifts need unsigned arithmetic, as in SSE2.
  .replace('U7*0x01010101', 'U7*0x01010101u')
  .replace('int tmp = vgetq_lane_u16', 'uint32_t tmp = vgetq_lane_u16')
  .replace('            mask <<= 1;', '            mask = (uint32_t)mask << 1;');

if (sha256(header) !== '7234cc3d71f4bc0ee79ecdab99ff547fd7e804cdf705361fd2d5ac9a11db6517') {
  throw new Error('Unexpected generated AVC header');
}
writeFileSync(process.argv[2], header);
