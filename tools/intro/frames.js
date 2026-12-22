// frames.js URL COUNT FPS FOLDER: photographs every frame of an intro/outro card (used by build.py)
const { chromium } = require("playwright");
const [url, count, fps, dir] = process.argv.slice(2);
(async () => {
  const b = await chromium.launch();
  await Promise.all([0, 1, 2].map(async (k) => {
    const p = await b.newPage({ viewport: { width: 1920, height: 1080 } });
    await p.goto(url);
    await p.evaluate(() => document.fonts.ready.then(() => Promise.all([...document.images].map((i) => i.decode()))));
    for (let n = k; n < +count; n += 3) {
      await p.evaluate((t) => window.seek(t), n / +fps);
      await p.screenshot({ path: `${dir}/${String(n).padStart(4, "0")}.jpg`, type: "jpeg", quality: 96 });
    }
  }));
  await b.close();
})();
