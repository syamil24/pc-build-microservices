// Normalizes downloaded product photos in raw/ into photos/ as uniform
// 1200x900 JPEGs on a white canvas so every catalog tile looks consistent.
const { execFileSync } = require("child_process");
const fs = require("fs");
const path = require("path");

const rawDir = path.join(__dirname, "raw");
const photosDir = path.join(__dirname, "photos");
fs.mkdirSync(photosDir, { recursive: true });

const files = fs.existsSync(rawDir)
  ? fs.readdirSync(rawDir).filter((f) => /\.(jpe?g|png|webp)$/i.test(f))
  : [];

let ok = 0;
const failed = [];
for (const file of files) {
  const sku = file.replace(/\.(jpe?g|png|webp)$/i, "");
  const src = path.join(rawDir, file);
  const dest = path.join(photosDir, sku + ".jpg");
  try {
    execFileSync(
      "magick",
      [
        src,
        "-background", "white", "-alpha", "remove", "-alpha", "off",
        "-fuzz", "8%", "-trim", "+repage",
        "-resize", "1140x870",
        "-gravity", "center", "-background", "white", "-extent", "1200x900",
        "-colorspace", "sRGB", "-quality", "82", "-strip",
        dest
      ],
      { stdio: ["ignore", "ignore", "pipe"] }
    );
    ok++;
  } catch {
    failed.push(sku);
  }
}

console.log(`Normalized ${ok} photos into photos/ as 1200x900 JPEG`);
if (failed.length) {
  console.log("Failed: " + failed.join(", "));
  process.exitCode = 1;
}
