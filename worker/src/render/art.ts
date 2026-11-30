// Greyscale pictures bundled with the Worker (the birthday card's cat).
//
// File format: width and height as little-endian 16-bit numbers, then pairs
// of bytes (run length 1-255, grey value). Pictures are flat cartoons, so
// runs are long and the file stays small. Greys are rounded to the 16
// levels the Kindle shows.

export interface Picture {
  width: number;
  height: number;
  /** One byte per pixel, row by row, 0 = black, 255 = white. */
  data: Uint8Array;
}

/** Round to the nearest of 16 evenly spaced greys (0, 17, ... 255). */
const level = (v: number) => Math.round(v / 17) * 17;

export function encodeArt(width: number, height: number, grey: Uint8Array): Uint8Array {
  const out: number[] = [width & 0xff, width >> 8, height & 0xff, height >> 8];
  let i = 0;
  while (i < grey.length) {
    const v = level(grey[i]);
    let run = 1;
    while (run < 255 && i + run < grey.length && level(grey[i + run]) === v) run++;
    out.push(run, v);
    i += run;
  }
  return Uint8Array.from(out);
}

export function decodeArt(bytes: ArrayBuffer | Uint8Array): Picture {
  const b = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes);
  const width = b[0] | (b[1] << 8);
  const height = b[2] | (b[3] << 8);
  const data = new Uint8Array(width * height);
  let p = 0;
  for (let i = 4; i + 1 < b.length && p < data.length; i += 2) {
    const end = Math.min(p + b[i], data.length);
    data.fill(b[i + 1], p, end);
    p = end;
  }
  if (p !== data.length) throw new Error("picture data is cut short");
  return { width, height, data };
}

let birthdayPicture: Picture | null = null;

/** Called once at startup (and by the preview script and tests). */
export function setBirthdayPicture(bytes: ArrayBuffer | Uint8Array): void {
  birthdayPicture = decodeArt(bytes);
}

export function getBirthdayPicture(): Picture | null {
  return birthdayPicture;
}
