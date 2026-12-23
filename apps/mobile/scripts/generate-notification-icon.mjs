#!/usr/bin/env node
// Builds Android's notification small icon (#842) from the app icon: the mark alone, white on
// transparent. Android draws a small icon from its opacity only, so the app icon, opaque from
// edge to edge, came out as a plain square. No dependencies and no randomness: the same app icon
// always gives the same pixels.
//
//   node scripts/generate-notification-icon.mjs          writes assets/notification-icon.png
//   node scripts/generate-notification-icon.mjs --check  exits 1 when the committed file is out of date
//
// The app icon is the mark in one color on a plain background, so how far a pixel is from the
// background towards the mark's color (0 to 1, in between on the mark's smooth edge) is how much
// of the mark covers it: that share becomes its opacity.
import { Buffer } from "node:buffer";
import { readFileSync, writeFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import process from "node:process";
import { fileURLToPath } from "node:url";
import { crc32, deflateSync, inflateSync } from "node:zlib";

const root = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const SOURCE = resolve(root, "assets/icon.png");
const OUTPUT = resolve(root, "assets/notification-icon.png");

// A small icon is 24 dp square; the config plugins scale this file down for each screen density,
// so it is drawn at the densest one (4 pixels per dp).
const SIZE = 96;
// The mark's height: 20 dp of the 24, which leaves Android's 2 dp of clear space above and below.
const MARK_HEIGHT = 80;
// Android keeps only the opacity, and its guidelines ask for white.
const WHITE = 255;
// Coverage under this is the app icon's compression noise, not the mark's edge.
const NOISE = 0.02;

const PNG_SIGNATURE = Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]);
const RGB = 2;
const RGBA = 6;
const CHANNELS = { [RGB]: 3, [RGBA]: 4 };

/** The pixels of an 8-bit RGB or RGBA PNG without interlacing: all this script reads or writes. */
function decodePng(file) {
  if (!file.subarray(0, 8).equals(PNG_SIGNATURE)) throw new Error("not a PNG file");
  let header = null;
  const packed = [];
  for (let at = 8; at < file.length;) {
    const length = file.readUInt32BE(at);
    const kind = file.toString("latin1", at + 4, at + 8);
    const body = file.subarray(at + 8, at + 8 + length);
    if (kind === "IHDR") header = body;
    if (kind === "IDAT") packed.push(body);
    at += 12 + length;
  }
  const width = header.readUInt32BE(0);
  const height = header.readUInt32BE(4);
  const channels = CHANNELS[header[9]];
  if (header[8] !== 8 || channels === undefined || header[12] !== 0) {
    throw new Error("only 8-bit RGB or RGBA PNG files without interlacing are read");
  }
  const lines = inflateSync(Buffer.concat(packed));
  const stride = width * channels;
  const pixels = Buffer.alloc(height * stride);
  for (let y = 0; y < height; y += 1) {
    const filter = lines[y * (stride + 1)];
    for (let x = 0; x < stride; x += 1) {
      const left = x >= channels ? pixels[y * stride + x - channels] : 0;
      const up = y > 0 ? pixels[(y - 1) * stride + x] : 0;
      const upLeft = x >= channels && y > 0 ? pixels[(y - 1) * stride + x - channels] : 0;
      // PNG's five line filters: none, left, up, their mean, and Paeth's pick of the three.
      const nearest = () => {
        const [toLeft, toUp, toUpLeft] = [left, up, upLeft].map((v) =>
          Math.abs(left + up - upLeft - v),
        );
        if (toLeft <= toUp && toLeft <= toUpLeft) return left;
        return toUp <= toUpLeft ? up : upLeft;
      };
      const predicted = [0, left, up, (left + up) >> 1, nearest()][filter];
      if (predicted === undefined) throw new Error(`unknown PNG line filter ${filter}`);
      pixels[y * stride + x] = (lines[y * (stride + 1) + 1 + x] + predicted) & 0xff;
    }
  }
  return { width, height, channels, pixels };
}

function chunk(kind, body) {
  const length = Buffer.alloc(4);
  length.writeUInt32BE(body.length);
  const checked = Buffer.concat([Buffer.from(kind, "latin1"), body]);
  const sum = Buffer.alloc(4);
  sum.writeUInt32BE(crc32(checked));
  return Buffer.concat([length, checked, sum]);
}

/** An RGBA PNG, every line unfiltered. */
function encodePng(width, height, pixels) {
  const header = Buffer.alloc(13);
  header.writeUInt32BE(width, 0);
  header.writeUInt32BE(height, 4);
  header[8] = 8;
  header[9] = RGBA;
  const stride = width * 4;
  const lines = Buffer.alloc(height * (stride + 1));
  for (let y = 0; y < height; y += 1) {
    pixels.copy(lines, y * (stride + 1) + 1, y * stride, (y + 1) * stride);
  }
  return Buffer.concat([
    PNG_SIGNATURE,
    chunk("IHDR", header),
    chunk("IDAT", deflateSync(lines, { level: 9 })),
    chunk("IEND", Buffer.alloc(0)),
  ]);
}

/** How much of the mark covers each pixel of the app icon, 0 to 1, and the box the mark fills. */
function markCoverage({ width, height, channels, pixels }) {
  const color = (index) => [0, 1, 2].map((channel) => pixels[index * channels + channel]);
  const distance = (a, b) =>
    a.reduce((sum, value, channel) => sum + Math.abs(value - b[channel]), 0);
  // The background is the corner's color; the mark's is the color farthest from it.
  const background = color(0);
  let mark = background;
  for (let index = 0; index < width * height; index += 1) {
    if (distance(color(index), background) > distance(mark, background)) mark = color(index);
  }
  const towards = mark.map((value, channel) => value - background[channel]);
  const span = towards.reduce((sum, value) => sum + value * value, 0);
  if (span === 0) throw new Error("the app icon is one plain color: no mark to draw");

  const coverage = new Float64Array(width * height);
  const box = { left: width, top: height, right: 0, bottom: 0 };
  for (let index = 0; index < width * height; index += 1) {
    const along = color(index).reduce(
      (sum, value, channel) => sum + (value - background[channel]) * towards[channel],
      0,
    );
    const share = Math.min(1, Math.max(0, along / span));
    if (share < NOISE) continue;
    coverage[index] = share;
    const x = index % width;
    const y = (index - x) / width;
    box.left = Math.min(box.left, x);
    box.top = Math.min(box.top, y);
    box.right = Math.max(box.right, x + 1);
    box.bottom = Math.max(box.bottom, y + 1);
  }
  return { coverage, box };
}

/** The source pixels one output pixel spans along an axis, each with the length it overlaps. */
function overlaps(from, to, limit) {
  const spans = [];
  for (let at = Math.max(0, Math.floor(from)); at < Math.min(limit, to); at += 1) {
    const length = Math.min(to, at + 1) - Math.max(from, at);
    if (length > 0) spans.push([at, length]);
  }
  return spans;
}

/** The mark, MARK_HEIGHT tall and centered in the square: each pixel averages the area it covers. */
function drawIcon(source) {
  const { coverage, box } = markCoverage(source);
  const scale = (box.bottom - box.top) / MARK_HEIGHT;
  const markWidth = (box.right - box.left) / scale;
  const left = (SIZE - markWidth) / 2;
  const top = (SIZE - MARK_HEIGHT) / 2;
  const columns = Array.from({ length: SIZE }, (_, x) =>
    overlaps(box.left + (x - left) * scale, box.left + (x + 1 - left) * scale, source.width),
  );
  const rows = Array.from({ length: SIZE }, (_, y) =>
    overlaps(box.top + (y - top) * scale, box.top + (y + 1 - top) * scale, source.height),
  );
  const pixels = Buffer.alloc(SIZE * SIZE * 4, WHITE);
  for (let y = 0; y < SIZE; y += 1) {
    for (let x = 0; x < SIZE; x += 1) {
      let covered = 0;
      for (const [sourceY, tall] of rows[y]) {
        for (const [sourceX, wide] of columns[x]) {
          covered += coverage[sourceY * source.width + sourceX] * tall * wide;
        }
      }
      pixels[(y * SIZE + x) * 4 + 3] = Math.round((covered / (scale * scale)) * WHITE);
    }
  }
  return pixels;
}

const pixels = drawIcon(decodePng(readFileSync(SOURCE)));

if (process.argv.includes("--check")) {
  let committed = null;
  try {
    committed = decodePng(readFileSync(OUTPUT));
  } catch {
    // No file yet, or not one this script wrote: out of date.
  }
  // The pixels, not the bytes: another zlib may pack the same picture differently.
  const current =
    committed !== null &&
    committed.width === SIZE &&
    committed.height === SIZE &&
    committed.channels === 4 &&
    committed.pixels.equals(pixels);
  if (!current) {
    console.error(
      "assets/notification-icon.png is out of date: run node scripts/generate-notification-icon.mjs",
    );
    process.exit(1);
  }
} else {
  const png = encodePng(SIZE, SIZE, pixels);
  writeFileSync(OUTPUT, png);
  console.log(`notification-icon.png: ${SIZE}x${SIZE}, ${png.length} bytes`);
}
