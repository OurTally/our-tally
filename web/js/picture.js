// A picture of a level, drawn on the phone: tall for a WhatsApp Status, wide for the preview of a link (made beforehand by
// ops/level_pictures.py). It holds the level and our address, never a name, a place, a candidate or a party.
import { t } from "./text.js";

const INK = "#111", GREEN = "#060", RED = "#b00", SOFT = "#484848";

/** The logo of this page as an image, always in its light colours. */
async function logo() {
  const mark = document.querySelector(".logo").cloneNode(true);
  const paint = (parts, look) => mark.querySelectorAll(parts).forEach((e) => Object.entries(look).forEach(([name, value]) => e.setAttribute(name, value)));
  paint(".letters", { fill: "none", stroke: INK, "stroke-width": 15.5, "stroke-linecap": "round", "stroke-linejoin": "round" });
  paint(".k1", { fill: INK });
  paint(".k2", { fill: RED });
  paint(".k3", { fill: GREEN });
  const [, , width, height] = mark.getAttribute("viewBox").split(" ").map(Number);
  mark.setAttribute("xmlns", "http://www.w3.org/2000/svg");
  mark.setAttribute("width", width * 2);
  mark.setAttribute("height", height * 2);
  const image = new Image(), url = URL.createObjectURL(new Blob([mark.outerHTML], { type: "image/svg+xml" }));
  try {
    await new Promise((done, failed) => { image.onload = done; image.onerror = failed; image.src = url; });
  } finally { URL.revokeObjectURL(url); }
  return { image, ratio: width / height };
}

/** `level` is { n, name, colour }. Gives a canvas. */
export async function levelPicture(level, tall) {
  const canvas = document.createElement("canvas"), draw = canvas.getContext("2d");
  [canvas.width, canvas.height] = tall ? [1080, 1920] : [1200, 630];
  const middle = canvas.width / 2, [mark] = await Promise.all([logo(), document.fonts.load('700 40px "Shantell Sans"'), document.fonts.load("700 40px Andika")]);
  const line = (text, y, size, colour = INK, font = "Andika", most = canvas.width - 120) => {
    draw.fillStyle = colour;
    draw.font = `700 ${size}px ${font}, sans-serif`;
    draw.font = `700 ${Math.floor(size * Math.min(1, most / draw.measureText(text).width))}px ${font}, sans-serif`; // it always fits
    draw.fillText(text, middle, y);
  };
  const top = (y, width) => draw.drawImage(mark.image, middle - width / 2, y, width, width / mark.ratio);
  const medal = (y, r) => { // `y` is the middle of the disc
    draw.strokeStyle = RED;
    draw.lineWidth = r / 3;
    draw.beginPath();
    for (const side of [-1, 1]) { draw.moveTo(middle + side * r * 0.5, y - r * 1.5); draw.lineTo(middle + side * r * 0.13, y - r * 0.85); }
    draw.stroke();
    draw.beginPath();
    draw.arc(middle, y, r, 0, 2 * Math.PI);
    draw.fillStyle = level.colour;
    draw.fill();
    draw.strokeStyle = INK;
    draw.lineWidth = r / 18;
    draw.stroke();
    line(String(level.n), y + r * 0.34, r, INK, '"Shantell Sans"');
  };
  draw.textAlign = "center";
  draw.fillStyle = "#fff";
  draw.fillRect(0, 0, canvas.width, canvas.height);
  const words = t("picture.level", { n: level.n, name: level.name });
  if (tall) { // WhatsApp lays its own bars over the top and the bottom
    top(230, 520);
    medal(780, 230);
    line(words, 1170, 100, INK, '"Shantell Sans"');
    line(t("picture.help"), 1310, 66);
    line(t("picture.open"), 1425, 48, SOFT);
    line(`${location.host}/help`, 1540, 96, GREEN);
    line(t("picture.official"), 1680, 44, SOFT);
  } else { // WhatsApp may cut the square in the middle, 630 wide
    top(34, 250);
    medal(292, 112);
    line(words, 488, 62, INK, '"Shantell Sans"', 590);
    line(t("picture.official"), 566, 34, SOFT, "Andika", 590);
  }
  return canvas;
}

/** Offer the tall picture to the phone's share menu. Without one that takes pictures, save it. */
export async function shareStatus(level) {
  const canvas = await levelPicture(level, true);
  const blob = await new Promise((done) => canvas.toBlob(done, "image/png"));
  const file = new File([blob], `level-${level.n}.png`, { type: "image/png" });
  if (navigator.canShare?.({ files: [file] })) {
    try { return await navigator.share({ files: [file] }); }
    catch (error) { if (error.name === "AbortError") return undefined; } // closed by the person; otherwise the tap was too long ago
  }
  const link = document.createElement("a"), url = URL.createObjectURL(blob);
  link.href = url;
  link.download = file.name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 60000);
}
