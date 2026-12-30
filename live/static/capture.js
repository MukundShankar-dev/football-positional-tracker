// Runs in a worker, which browsers do not slow down when another tab is in front.
// Captured frames arrive directly in Chromium browsers. Elsewhere this worker
// keeps time and the page answers with pictures.
importScripts('/static/locate.js');
const W = 1280, H = 720, SEARCH_S = 6, SCAN_MS = 250;
let fps = 10;
const canvas = new OffscreenCanvas(W, H), context = canvas.getContext('2d', { alpha: false });
const tiny = new OffscreenCanvas(VideoFinder.W, VideoFinder.H), scan = tiny.getContext('2d', { alpha: false, willReadFrequently: true });
const finder = new VideoFinder();
let socket, reader, crop, auto = false, found = false, candidate = null, run = 0;
let deliver = bitmap => bitmap?.close();

function bitmaps(id) {
  let timer, waiting = false;
  return new ReadableStream({
    start(controller) {
      function tick() {
        if (id !== run) return;
        if (!waiting) { waiting = true; postMessage({ type: 'grab' }); }
        timer = setTimeout(tick, 1000 / fps);
      }
      tick();
      deliver = (bitmap, ts) => {
        waiting = false;
        if (!bitmap) return;
        if (controller.desiredSize <= 0) return bitmap.close();
        controller.enqueue({ source: bitmap, timestamp: ts * 1e6, displayWidth: bitmap.width, displayHeight: bitmap.height, close: () => bitmap.close() });
      };
    },
    cancel() { clearTimeout(timer); },
  }, { highWaterMark: 2 });
}

// The page may be scrolled or resized at any time, so keep looking.
function search(picture, aspect) {
  scan.drawImage(picture, 0, 0, tiny.width, tiny.height);
  const { data } = scan.getImageData(0, 0, tiny.width, tiny.height);
  const grey = new Uint8Array(tiny.width * tiny.height);
  for (let i = 0; i < grey.length; i++) grey[i] = (data[4 * i] * 77 + data[4 * i + 1] * 150 + data[4 * i + 2] * 29) >> 8;
  const seen = finder.add(grey), fit = seen && asBroadcast(seen, aspect), box = fit && settle(fit, seen, grey);
  if (!box) return;
  if (found && near(box, crop, .008)) { candidate = null; return; }
  // Quiet edges get missed, so a box that extends the current one is an improvement.
  const extends_ = found && box.w > crop.w && box.x < crop.x + .015 && box.y < crop.y + .015 &&
    box.x + box.w > crop.x + crop.w - .015 && box.y + box.h > crop.y + crop.h - .015;
  // Move an existing crop only when two separate looks agree.
  if (found && !extends_ && !(candidate && near(box, candidate))) { candidate = box; return; }
  crop = box; found = true; candidate = null;
  postMessage({ type: 'found', crop });
}

async function capture(readable, url, id) {
  const ws = new WebSocket(url);
  ws.binaryType = 'arraybuffer';
  socket = ws;
  await new Promise((ok, fail) => { ws.onopen = ok; ws.onerror = () => fail(new Error('Cannot reach the local server')); });
  ws.onclose = () => { if (id === run) postMessage({ type: 'closed' }); };
  // The server answers each picture. Unanswered ones are waiting in a buffer.
  let waiting = 0;
  ws.onmessage = () => { waiting--; };
  reader = readable.getReader();
  let sent = 0, encodingMs = 0, bytes = 0, mark = performance.now();
  let last = -Infinity, next = -Infinity, nextScan = 0, rate = fps;
  const began = mark;
  while (id === run) {
    const { value: frame, done } = await reader.read();
    if (done || id !== run) { frame?.close(); break; }
    const ts = frame.timestamp / 1e6, picture = frame.source || frame, now = performance.now();
    const fw = frame.displayWidth, fh = frame.displayHeight;
    // Check the whole picture before throttling JPEGs. Keep the schedule
    // anchored so non-divisible rates (e.g. 10 fps) still average 4 checks/s.
    if (auto && now >= nextScan) {
      nextScan = now - nextScan >= SCAN_MS ? now + SCAN_MS : nextScan + SCAN_MS;
      search(picture, fw / fh);
    }
    if (rate !== fps) {
      rate = fps;
      next = -Infinity;
      sent = encodingMs = bytes = 0;
      mark = now;
    }
    // Before the video is found, sending the whole page would only confuse the model.
    const searching = auto && !found && now - began < SEARCH_S * 1000;
    if (ts < last) next = -Infinity;    // source clock restarted after a seek
    if (searching || waiting >= 4 || ts === last || ts + .003 < next) { frame.close(); continue; }
    // Preserve source timestamps. Skip missed deadlines instead of encoding
    // a burst after a stall, and allow 3 ms of timestamp jitter.
    next = ts - next >= 1 / rate ? ts + 1 / rate : next + 1 / rate;
    last = ts;
    if (!sent) mark = now;
    const stamp = Date.now();
    context.drawImage(picture, crop.x * fw, crop.y * fh, crop.w * fw, crop.h * fh, 0, 0, W, H);
    frame.close();
    const started = performance.now();
    const blob = await canvas.convertToBlob({ type: 'image/jpeg', quality: .88 });
    if (id !== run) break;
    encodingMs += performance.now() - started;
    bytes += blob.size;
    const head = new ArrayBuffer(16), view = new DataView(head);
    view.setFloat64(0, ts, true);
    view.setFloat64(8, stamp, true);
    if (ws.readyState === 1) { waiting++; ws.send(new Blob([head, blob])); }
    sent++;
    if (now - mark >= 3000) {
      postMessage({ type: 'rate', fps: (sent - 1) * 1000 / (now - mark), jpegMs: encodingMs / sent, bytes: bytes / sent });
      sent = encodingMs = bytes = 0;
      mark = now;
    }
  }
  if (id === run) postMessage({ type: 'closed' });
}

function stop() {
  run++;
  reader?.cancel().catch(() => {});
  socket?.close();
  reader = socket = null;
}
function aim(data) {
  crop = data.crop; auto = data.auto; found = false; candidate = null;
  finder.clear();
}

onmessage = ({ data }) => {
  if ((data.type === 'start' || data.type === 'rate') && [7.5, 10, 15, 30].includes(data.fps)) fps = data.fps;
  if (data.type === 'start') {
    stop();
    aim(data);
    capture(data.readable || bitmaps(run), data.url, run).catch(e => postMessage({ type: 'error', detail: e.message }));
  } else if (data.type === 'crop') aim(data);
  else if (data.type === 'bitmap') deliver(data.bitmap, data.ts);
  else if (data.type === 'stop') stop();
};
