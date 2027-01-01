import { createCanvas, GlobalFonts, loadImage, SvgExportFlag } from '@napi-rs/canvas';
import { createHash } from 'node:crypto';
import { existsSync, readdirSync } from 'node:fs';
import { join } from 'node:path';
import zlib from 'node:zlib';
import { normaliseTemplate, renderTemplate } from '../static/js/templates/engine.js';
import { paintSampleArt } from '../static/js/templates/sample-art.js';

const MAX_CANVAS_PIXELS = 2_500_000;
const MAX_OUTPUT_BYTES = 12 * 1024 * 1024;
const SAMPLE_ART_SIZE = 600;
const RENDER_FONT_DIR = './static/font/render';
const RENDER_FONT_FAMILIES = {
  ArchivoBlack: 'Archivo Black',
  BebasNeue: 'Bebas Neue',
  PlayfairDisplay: 'Playfair Display',
  SpaceGrotesk: 'Space Grotesk',
};

async function sampleArtImage() {
  const canvas = createCanvas(SAMPLE_ART_SIZE, SAMPLE_ART_SIZE);
  paintSampleArt(canvas.getContext('2d'), SAMPLE_ART_SIZE, 'Make a Wrapped');
  return loadImage(canvas.toBuffer('image/png'));
}

function downscale(canvas, width, height, outputWidth) {
  if (!Number.isInteger(outputWidth) || outputWidth < 1 || outputWidth >= width) {
    return canvas;
  }
  const outputHeight = Math.max(1, Math.round((height * outputWidth) / width));
  const scaled = createCanvas(outputWidth, outputHeight);
  const ctx = scaled.getContext('2d');
  ctx.imageSmoothingEnabled = true;
  ctx.imageSmoothingQuality = 'high';
  ctx.drawImage(canvas, 0, 0, outputWidth, outputHeight);
  return scaled;
}

const PNG_SIGNATURE = Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]);

function pngChunk(type, data) {
  const out = Buffer.alloc(12 + data.length);
  out.writeUInt32BE(data.length, 0);
  out.write(type, 4, 'latin1');
  data.copy(out, 8);
  out.writeUInt32BE(zlib.crc32(out.subarray(4, 8 + data.length)), 8 + data.length);
  return out;
}

// skia's png encoder takes ~400ms on a photo background. posters are almost always opaque,
// so write rgb with the "up" filter and fast deflate instead: same pixels, smaller file,
// about 6x faster. anything with transparency still goes through skia
function encodePng(canvas) {
  const { width, height } = canvas;
  const pixels = canvas.data();
  const stride = width * 3;
  const above = width * 4;
  const raw = Buffer.allocUnsafe((stride + 1) * height);
  for (let y = 0; y < height; y++) {
    let out = y * (stride + 1);
    raw[out++] = y ? 2 : 0;
    const row = y * above;
    for (let x = 0, at = row; x < width; x++, at += 4) {
      if (pixels[at + 3] !== 255) {
        return canvas.toBuffer('image/png');
      }
      if (y) {
        raw[out++] = pixels[at] - pixels[at - above];
        raw[out++] = pixels[at + 1] - pixels[at + 1 - above];
        raw[out++] = pixels[at + 2] - pixels[at + 2 - above];
      } else {
        raw[out++] = pixels[at];
        raw[out++] = pixels[at + 1];
        raw[out++] = pixels[at + 2];
      }
    }
  }
  const header = Buffer.alloc(13);
  header.writeUInt32BE(width, 0);
  header.writeUInt32BE(height, 4);
  header[8] = 8;
  header[9] = 2;
  return Buffer.concat([
    PNG_SIGNATURE,
    pngChunk('IHDR', header),
    pngChunk('IDAT', zlib.deflateSync(raw, { level: 2 })),
    pngChunk('IEND', Buffer.alloc(0)),
  ]);
}

// most posters use one of a few template backgrounds, so keep the decoded ones around
// in serve mode instead of decoding the same jpeg on every render
const backgrounds = new Map();
const BACKGROUND_CACHE_SIZE = 8;

async function loadBackground(base64) {
  const key = createHash('sha1').update(base64).digest('hex');
  const cached = backgrounds.get(key);
  if (cached) {
    backgrounds.delete(key);
    backgrounds.set(key, cached);
    return cached;
  }
  const image = await loadImage(Buffer.from(base64, 'base64'));
  backgrounds.set(key, image);
  if (backgrounds.size > BACKGROUND_CACHE_SIZE) {
    backgrounds.delete(backgrounds.keys().next().value);
  }
  return image;
}

async function readInput() {
  const chunks = [];
  for await (const chunk of process.stdin) {
    chunks.push(chunk);
  }
  return JSON.parse(Buffer.concat(chunks).toString('utf8'));
}

function registerFonts() {
  // canvas needs the weight of every file, otherwise the last one registered draws all of them
  GlobalFonts.registerFromPath('./static/font/Nunito-Regular.ttf', 'Nunito', { weight: 400 });
  GlobalFonts.registerFromPath('./static/font/Nunito-Bold.ttf', 'Nunito', { weight: 700 });
  // same fonts the editor offers, so api posters match what people see on the site
  for (const file of readdirSync(RENDER_FONT_DIR)) {
    if (file.endsWith('.ttf')) {
      const [name, weight] = file.slice(0, -4).split('-');
      GlobalFonts.registerFromPath(join(RENDER_FONT_DIR, file), RENDER_FONT_FAMILIES[name] || name, { weight: Number(weight) });
    }
  }
  const cjkFontPath = [
    '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc',
    '/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc',
  ].find(existsSync);
  if (cjkFontPath) {
    GlobalFonts.registerFromPath(cjkFontPath, 'Noto Sans CJK JP');
  }
}

async function render(input) {
  const template = normaliseTemplate(input.template);
  const { width, height } = template.canvas;
  if (
    !Number.isInteger(width)
    || !Number.isInteger(height)
    || width < 1
    || height < 1
    || width * height > MAX_CANVAS_PIXELS
  ) {
    throw new Error('Template canvas exceeds the render size limit.');
  }

  const assets = input.assets || {};
  const background = assets.background ? await loadBackground(assets.background) : null;
  let artwork = assets.artwork ? await loadImage(Buffer.from(assets.artwork, 'base64')) : null;
  if (!artwork && input.sampleArt) {
    artwork = await sampleArtImage();
  }
  if (background) {
    template.background._image = background;
  }

  const isSvg = input.format === 'svg';
  const canvas = isSvg
    ? createCanvas(width, height, SvgExportFlag.ConvertTextToPaths)
    : createCanvas(width, height);

  renderTemplate(canvas.getContext('2d'), template, {
    data: input.data,
    art: artwork,
    showElements: true,
    cobrand: input.cobrand,
  });

  const output = isSvg
    ? canvas.getContent()
    : encodePng(downscale(canvas, width, height, input.outputWidth));
  if (output.length > MAX_OUTPUT_BYTES) {
    throw new Error('Generated image exceeds the output size limit.');
  }
  return output;
}

// --serve keeps one process around and renders one request after another, so the app
// doesn't pay node startup and font loading on every poster. frames in: 4 byte length +
// json. frames out: 1 status byte (0 ok, 1 error) + 4 byte length + body
async function serve() {
  let chunks = [];
  let total = 0;
  let busy = false;
  const take = (size) => {
    const all = chunks.length === 1 ? chunks[0] : Buffer.concat(chunks, total);
    chunks = all.length > size ? [all.subarray(size)] : [];
    total = all.length - size;
    return all.subarray(0, size);
  };
  const peekSize = () => (chunks[0].length >= 4 ? chunks[0] : Buffer.concat(chunks, total)).readUInt32BE(0);
  const next = async () => {
    if (busy || total < 4 || total < 4 + peekSize()) {
      return;
    }
    busy = true;
    const frame = take(4 + peekSize()).subarray(4);
    let status = 0;
    let body;
    try {
      body = Buffer.from(await render(JSON.parse(frame.toString('utf8'))));
    } catch (error) {
      status = 1;
      body = Buffer.from(error.message || 'Rendering failed.');
    }
    const header = Buffer.alloc(5);
    header.writeUInt8(status, 0);
    header.writeUInt32BE(body.length, 1);
    process.stdout.write(Buffer.concat([header, body]));
    busy = false;
    next();
  };
  process.stdin.on('data', (chunk) => {
    chunks.push(chunk);
    total += chunk.length;
    next();
  });
  process.stdin.on('end', () => process.exit(0));
}

registerFonts();
if (process.argv.includes('--serve')) {
  serve();
} else {
  readInput()
    .then(render)
    .then((output) => process.stdout.write(output))
    .catch((error) => {
      process.stderr.write(`${error.message || 'Rendering failed.'}\n`);
      process.exitCode = 1;
    });
}
