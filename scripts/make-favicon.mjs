#!/usr/bin/env node
/**
 * Rebuilds src/app/favicon.ico from src/app/icon.svg: `node scripts/make-favicon.mjs`.
 *
 * The browser tab uses the vector icon (app icon convention, src/app/icon.svg); the
 * .ico is the fallback for clients that only ask for /favicon.ico. The SVG is drawn
 * at 16, 32 and 48 px by the installed Google Chrome (Playwright, offline, nothing
 * loaded but the file itself) and the PNGs are packed into one ICO.
 */
import { readFileSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { chromium } from "@playwright/test";

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const svg = readFileSync(join(ROOT, "src", "app", "icon.svg"), "utf8");
const SIZES = [16, 32, 48];

const browser = await chromium.launch({ channel: "chrome" });
const pngs = [];
try {
  const page = await browser.newPage({ deviceScaleFactor: 1 });
  await page.route("**/*", (route) => route.abort());
  for (const size of SIZES) {
    await page.setViewportSize({ width: size, height: size });
    await page.setContent(
      `<html><body style="margin:0;background:transparent"><img alt="" style="display:block;width:${size}px;height:${size}px" src="data:image/svg+xml;base64,${Buffer.from(svg).toString("base64")}"></body></html>`,
    );
    pngs.push(await page.screenshot({ omitBackground: true, clip: { x: 0, y: 0, width: size, height: size } }));
  }
} finally {
  await browser.close();
}

// ICO: a 6-byte header, one 16-byte entry per image, then the PNG data.
const header = Buffer.alloc(6);
header.writeUInt16LE(0, 0);
header.writeUInt16LE(1, 2);
header.writeUInt16LE(pngs.length, 4);
let offset = 6 + 16 * pngs.length;
const entries = pngs.map((png, index) => {
  const entry = Buffer.alloc(16);
  const size = SIZES[index];
  entry.writeUInt8(size >= 256 ? 0 : size, 0);
  entry.writeUInt8(size >= 256 ? 0 : size, 1);
  entry.writeUInt8(0, 2);
  entry.writeUInt8(0, 3);
  entry.writeUInt16LE(1, 4);
  entry.writeUInt16LE(32, 6);
  entry.writeUInt32LE(png.length, 8);
  entry.writeUInt32LE(offset, 12);
  offset += png.length;
  return entry;
});
writeFileSync(join(ROOT, "src", "app", "favicon.ico"), Buffer.concat([header, ...entries, ...pngs]));
process.stdout.write(`wrote src/app/favicon.ico (${SIZES.join(", ")} px)\n`);
