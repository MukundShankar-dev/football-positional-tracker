// Find the playing video inside a shared page: it is the large patch that keeps changing.
class VideoFinder {
  static W = 320; static H = 180; static CELL = 5;
  constructor() { this.clear(); }
  clear() { this.last = null; this.count = new Uint8Array(VideoFinder.W * VideoFinder.H); this.n = 0; }

  // Grey values of the whole page, W x H. Returns a rectangle in page fractions once sure.
  add(grey) {
    const { W, H } = VideoFinder;
    if (this.last) {
      for (let i = 0; i < W * H; i++) if (Math.abs(grey[i] - this.last[i]) > 10) this.count[i]++;
      this.n++;
    }
    this.last = grey.slice();
    if (this.n < 8) return null;
    const box = this.measure();
    if (box || this.n >= 24) { this.count.fill(0); this.n = 0; }
    return box;
  }

  measure() {
    const { W, H, CELL } = VideoFinder, cw = W / CELL, ch = H / CELL;
    const moved = i => this.count[i] >= 2, on = new Uint8Array(cw * ch);
    for (let y = 0; y < ch; y++) for (let x = 0; x < cw; x++) {
      let n = 0;
      for (let j = 0; j < CELL; j++) for (let i = 0; i < CELL; i++) n += moved((y * CELL + j) * W + x * CELL + i);
      on[y * cw + x] = n >= CELL * CELL * .2;
    }
    // Largest connected patch, so a moving advert elsewhere is ignored.
    let best = null;
    for (let s = 0; s < on.length; s++) {
      if (!on[s]) continue;
      const stack = [s], b = { x0: cw, y0: ch, x1: 0, y1: 0, n: 0 };
      on[s] = 0;
      while (stack.length) {
        const c = stack.pop(), x = c % cw, y = (c - x) / cw;
        b.n++; b.x0 = Math.min(b.x0, x); b.x1 = Math.max(b.x1, x); b.y0 = Math.min(b.y0, y); b.y1 = Math.max(b.y1, y);
        for (const [i, j] of [[x - 1, y], [x + 1, y], [x, y - 1], [x, y + 1]])
          if (i >= 0 && j >= 0 && i < cw && j < ch && on[j * cw + i]) { on[j * cw + i] = 0; stack.push(j * cw + i); }
      }
      if (!best || b.n > best.n) best = b;
    }
    if (!best) return null;
    const spread = (best.x1 - best.x0 + 1) * (best.y1 - best.y0 + 1);
    if (spread < cw * ch * .06 || best.n < spread * .55) return null;
    // Sharpen the edges to single pixels.
    let x0 = best.x0 * CELL, x1 = (best.x1 + 1) * CELL, y0 = best.y0 * CELL, y1 = (best.y1 + 1) * CELL;
    const column = x => { let n = 0; for (let y = y0; y < y1; y++) n += moved(y * W + x); return n > (y1 - y0) * .1; };
    const row = y => { let n = 0; for (let x = x0; x < x1; x++) n += moved(y * W + x); return n > (x1 - x0) * .1; };
    while (x0 < x1 && !column(x0)) x0++; while (x1 > x0 && !column(x1 - 1)) x1--;
    while (y0 < y1 && !row(y0)) y0++; while (y1 > y0 && !row(y1 - 1)) y1--;
    return { x: x0 / W, y: y0 / H, w: (x1 - x0) / W, h: (y1 - y0) / H };
  }
}

// Broadcasts are 16:9. Refuse patches that cannot be one, then square up small errors.
function asBroadcast(box, pageAspect) {
  const shape = box.w * pageAspect / box.h;
  if (shape < 1.55 || shape > 2.05) return null;
  const w = Math.max(box.w, box.h * (16 / 9) / pageAspect), h = w * pageAspect / (16 / 9);
  if (w > .97 || h > .97) return { x: 0, y: 0, w: 1, h: 1 };
  return { x: Math.min(1 - w, Math.max(0, box.x + (box.w - w) / 2)), y: Math.min(1 - h, Math.max(0, box.y + (box.h - h) / 2)), w, h };
}
// Still grass or crowd hides an edge, so slide the box to where the picture really starts and ends.
function settle(box, seen, grey) {
  const { W, H } = VideoFinder, w = Math.round(box.w * W), h = Math.round(box.h * H);
  if (box.w === 1) return box;
  const at = (x, y) => grey[y * W + x];
  const step = (across, i, from, to) => {       // contrast across the line before row or column i
    if (i < 1 || i >= (across ? W : H)) return 0;
    let n = 0;
    for (let k = from; k < to; k++) n += Math.min(40, Math.abs(across ? at(i, k) - at(i - 1, k) : at(k, i) - at(k, i - 1)));
    return n / (to - from);
  };
  const slide = (across, size, start, end, from, to) => {
    const limit = across ? W : H;
    let best = null;
    for (let i = Math.max(0, Math.min(start, end - size) - 2); i <= Math.min(limit - size, Math.max(start, end - size) + 2); i++) {
      const score = step(across, i, from, to) + step(across, i + size, from, to);
      if (!best || score > best.score) best = { i, score };
    }
    return best && best.score > 8 ? best.i / limit : null;
  };
  const px = (v, n) => Math.min(n, Math.max(0, Math.round(v * n)));
  const x = slide(true, w, px(seen.x, W), px(seen.x + seen.w, W), px(seen.y, H), px(seen.y + seen.h, H)) ?? box.x;
  const y = slide(false, h, px(seen.y, H), px(seen.y + seen.h, H), px(seen.x, W), px(seen.x + seen.w, W)) ?? box.y;
  return { ...box, x: Math.min(x, 1 - box.w), y: Math.min(y, 1 - box.h) };
}
const near = (a, b, d = .02) => ['x', 'y', 'w', 'h'].every(k => Math.abs(a[k] - b[k]) < d);
if (typeof module !== 'undefined') module.exports = { VideoFinder, asBroadcast, settle, near };
