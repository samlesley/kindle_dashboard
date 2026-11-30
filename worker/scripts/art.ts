// Turns assets/birthday-cat.svg into assets/birthday-cat.bin, the greyscale
// picture the Worker draws on the birthday card. Run it after editing the SVG.
//
//   npm run art
//
// It needs Playwright with Chromium to draw the SVG. They aren't in this
// project's dependencies, as the picture rarely changes. If the script
// can't find them, run `npm install --no-save playwright` and then
// `npx playwright install chromium` first.

import { readFileSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { encodeArt } from "../src/render/art";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const svgFile = join(root, "assets", "birthday-cat.svg");
const binFile = join(root, "assets", "birthday-cat.bin");

// Only the parts of Playwright used here, so it needn't be a dependency.
interface Page {
  evaluate<T>(expression: string): Promise<T>;
}
interface Browser {
  newPage(): Promise<Page>;
  close(): Promise<void>;
}
const { chromium } = createRequire(import.meta.url)("playwright") as { chromium: { launch(): Promise<Browser> } };
const svg = readFileSync(svgFile, "utf8");
const [, w, h] = /<svg[^>]*\swidth="(\d+)"[^>]*\sheight="(\d+)"/.exec(svg) ?? [];
const width = Number(w);
const height = Number(h);

const browser = await chromium.launch();
try {
  const page = await browser.newPage();
  // Draw the SVG onto a canvas in the browser and read back its luminance.
  const grey = await page.evaluate<number[]>(`(async () => {
    const width = ${width}, height = ${height};
    const img = new Image();
    img.src = "data:image/svg+xml;base64,${Buffer.from(svg).toString("base64")}";
    await img.decode();
    const canvas = document.createElement("canvas");
    canvas.width = width;
    canvas.height = height;
    const ctx = canvas.getContext("2d");
    ctx.fillStyle = "#fff";
    ctx.fillRect(0, 0, width, height);
    ctx.drawImage(img, 0, 0, width, height);
    const rgba = ctx.getImageData(0, 0, width, height).data;
    const out = new Array(width * height);
    for (let i = 0; i < out.length; i++) {
      out[i] = Math.round(0.299 * rgba[i * 4] + 0.587 * rgba[i * 4 + 1] + 0.114 * rgba[i * 4 + 2]);
    }
    return out;
  })()`);
  const bin = encodeArt(width, height, Uint8Array.from(grey));
  writeFileSync(binFile, bin);
  console.log(`wrote ${binFile} (${width}x${height}, ${(bin.length / 1024).toFixed(0)} KB)`);
} finally {
  await browser.close();
}
